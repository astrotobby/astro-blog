[... earlier output omitted: 5242 lines, 242684 characters dropped from the start ...]
            raise RuntimeError("Safety stop: uploaded video belongs to a different YouTube channel")
        if status.get("privacyStatus") != "private" or status.get("publishAt"):
            raise RuntimeError("Safety stop: new upload is not private and unscheduled before immediate publication")
        upload_status = str(status.get("uploadStatus") or "").casefold()
        processing_status = str(processing.get("processingStatus") or "").casefold()
        if upload_status in {"failed", "rejected", "deleted"} or processing_status in {"failed", "terminated"}:
            raise RuntimeError(
                f"YouTube processing failed (upload={upload_status or 'unknown'}, "
                f"processing={processing_status or 'unknown'}); video remains private"
            )
        if upload_status == "processed" and processing_status == "succeeded":
            break
        time_module.sleep(min(10, max(0, deadline - time_module.monotonic())))
    else:
        raise RuntimeError(
            "YouTube has not completed processing within 15 minutes; video remains private and unpublished"
        )

    # Only change the privacy setting after channel ownership, completed processing,
    # and the custom thumbnail have already been verified by the caller.
    preserved = {
        key: status[key]
        for key in ("selfDeclaredMadeForKids", "license", "embeddable", "publicStatsViewable")
        if key in status and status[key] is not None
    }
    if contains_synthetic_media is not None:
        preserved["containsSyntheticMedia"] = bool(contains_synthetic_media)
    preserved["privacyStatus"] = "public"
    yt.videos().update(
        part="status", body={"id": video_id, "status": preserved}
    ).execute()
    final_status = _wait_for_video_status(
        yt, video_id,
        lambda value: value.get("privacyStatus") == "public",
        attempts=12, interval_seconds=5,
    )
    final_rows = yt.videos().list(
        part="id,snippet,status,processingDetails", id=video_id
    ).execute(num_retries=2).get("items") or []
    if len(final_rows) != 1:
        raise RuntimeError("YouTube did not return the video after public visibility update")
    final_video = final_rows[0]
    final_snippet = final_video.get("snippet") or {}
    final_status = final_video.get("status") or final_status
    final_processing = final_video.get("processingDetails") or {}
    if final_snippet.get("channelId") != expected_channel_id:
        raise RuntimeError("Safety stop: video channel ownership changed during publication verification")
    if final_status.get("privacyStatus") != "public":
        raise RuntimeError(
            f"YouTube did not confirm public visibility (privacyStatus={final_status.get('privacyStatus')!r})"
        )
    if final_status.get("uploadStatus") != "processed" or final_processing.get("processingStatus") != "succeeded":
        raise RuntimeError("YouTube reports the video public but its processing state is no longer verified")
    return {
        "published_at": datetime.now(timezone.utc).isoformat(),
        "publication_mode": "immediate",
        "privacy_status_verified": "public",
    }


def apply_longform_motion_graphics(script, cfg, assets, stock_sources, channel, job_id):
    """Insert animated stat/key-point cards and register their moving MP4 frames."""
    if not cfg.get("motion_cards", {}).get("enabled"):
        return assets, stock_sources

    original_assets = list(assets)
    rendered_assets = renderer._with_motion_cards(script, cfg, assets, "horizontal")
    if len(rendered_assets) != len(original_assets):
        raise RuntimeError("Motion graphics changed the scene count; refusing the render")

    history = renderer._load_footage_history()
    sources = list(stock_sources)
    accepted = []
    for index, (original, rendered) in enumerate(zip(original_assets, rendered_assets)):
        original_path, _original_meta = original
        rendered_path, rendered_meta = rendered
        if Path(original_path) == Path(rendered_path) or not (rendered_meta or {}).get("motion_graphic_card"):
            continue

        try:
            motion_score = renderer._video_motion_score(Path(rendered_path))
            if motion_score < renderer.MIN_VISIBLE_MOTION_SCORE:
                log(
                    f"Motion graphic scene {index + 1} has insufficient pixel movement "
                    f"({motion_score:.2f}); retaining its live-action footage"
                )
                rendered_assets[index] = original
                continue
            hashes = renderer._visual_hashes(Path(rendered_path))
            duplicate = renderer._find_visual_duplicate(hashes, history + accepted)
            if duplicate:
                log(
                    f"Motion graphic scene {index + 1} matched prior visual "
                    f"{duplicate.get('id', 'unknown')}; keeping its live-action footage"
                )
                rendered_assets[index] = original
                continue

            record = {
                "id": f"motion-graphics:{job_id}:horizontal:{index}",
                "provider": "motion-graphics",
                "creator": "locally rendered",
                "source_url": "local:hyperframes-motion-graphics",
                "query": "animated statistical and key-point graphic",
                "scene": index,
                "variant": "horizontal",
                "media_type": "video",
                "motion_score": motion_score,
                "visual_hashes": hashes,
            }
            sources = [item for item in sources if int(item.get("scene", -1)) != index]
            sources.append(record)
            accepted.append(renderer._history_record(
                record["id"], record["provider"], hashes,
                slug=job_id, variant="horizontal",
            ))
            log(f"Motion graphic scene {index + 1} registered as a unique animated MP4")
        except Exception as exc:
            log(
                f"Motion graphic scene {index + 1} failed its visual audit "
                f"({type(exc).__name__}: {str(exc)[:180]}); retaining the original footage"
            )
            rendered_assets[index] = original

    if accepted:
        renderer._save_footage_history(history + accepted)
    return rendered_assets, sources


def validate_visual_manifest(channel, job_id, scene_count, stock_sources,
                             *, rendered_assets=None, pre_render_sources=None):
    """Fail closed unless every rendered scene has a unique, fingerprinted visual.

    The renderer's shared footage history performs cross-video/cross-channel
    duplicate rejection. This final gate independently verifies that the render
    returned a complete manifest and contains no repeated scene fingerprints.
    """
    if not isinstance(stock_sources, list) or len(stock_sources) < scene_count:
        raise RuntimeError(
            f"Visual integrity gate: expected at least {scene_count} scene records, "
            f"received {len(stock_sources) if isinstance(stock_sources, list) else 'invalid manifest'}"
        )
    if rendered_assets is not None:
        coverage = renderer._coverage_source_records(rendered_assets)
        if coverage:
            # Check every added occurrence against the original manifest. Credit
            # deduplication must never hide footage that was actually repeated.
            if not isinstance(pre_render_sources, list):
                raise RuntimeError("Visual integrity gate: original source manifest is missing for coverage clips")
            stock_sources = list(pre_render_sources) + coverage
    require_real_visuals = str(
        os.environ.get("AI_GEMS_LONGFORM_REQUIRE_REAL_VISUALS", "")
    ).strip().lower() in {"1", "true", "yes", "on"}
    require_motion = str(
        os.environ.get("AI_GEMS_LONGFORM_REQUIRE_MOTION", "")
    ).strip().lower() in {"1", "true", "yes", "on"}
    seen_ids = set()
    fingerprint_owner = {}
    accepted_visuals = []
    for index, asset in enumerate(stock_sources, 1):
        asset_id = str(asset.get("id") or "").strip()
        hashes = asset.get("visual_hashes") or []
        if not asset_id or not hashes:
            raise RuntimeError(f"Visual integrity gate: scene asset {index} has no stable ID or visual fingerprint")
        provider = str(asset.get("provider") or "").strip().casefold()
        media_type = str(asset.get("media_type") or "").strip().casefold()
        if require_motion and (provider not in {"coverr", "pexels", "pixabay", "wikimedia commons video", "nasa images video"} or media_type != "video"):
            raise RuntimeError(
                "Motion-quality gate: every scene must be unique real moving stock footage; "
                "AI-generated scenes, static images and motion-graphic substitutes are forbidden. "
                f"Scene {index} is {provider or 'unknown'} ({media_type or 'unclassified'})."
            )
        try:
            motion_score = float(asset.get("motion_score", 0.0))
        except (TypeError, ValueError):
            motion_score = 0.0
        if require_motion and motion_score < renderer.MIN_VISIBLE_MOTION_SCORE:
            raise RuntimeError(
                f"Motion-quality gate: scene {index} has insufficient visible frame-to-frame "
                f"movement (score={motion_score:.2f})."
            )
        if require_real_visuals and provider == "original editorial artwork":
            raise RuntimeError(
                f"Visual integrity gate: generic editorial template art is forbidden in production (asset {asset_id})"
            )
        if asset_id in seen_ids:
            raise RuntimeError(f"Visual integrity gate: asset {asset_id} appears more than once in this render")
        seen_ids.add(asset_id)
        near_match = renderer._find_visual_duplicate(hashes, accepted_visuals)
        if near_match:
            raise RuntimeError(
                f"Visual integrity gate: scene asset {asset_id} is perceptually repeated from "
                f"{near_match.get('id', 'an earlier scene')}"
            )
        for value in hashes:
            fingerprint = str(value).strip().lower()
            if not fingerprint:
                raise RuntimeError(f"Visual integrity gate: empty fingerprint in asset {asset_id}")
            owner = fingerprint_owner.get(fingerprint)
            if owner and owner != asset_id:
                raise RuntimeError(f"Visual integrity gate: repeated visual frame across assets {owner} and {asset_id}")
            fingerprint_owner[fingerprint] = asset_id
        accepted_visuals.append({"id": asset_id, "visual_hashes": hashes})
    seen_hashes = set(fingerprint_owner)
    log(f"Visual integrity gate passed: {channel}/{job_id}; {len(stock_sources)} visual assets fingerprinted")
    return {"channel": channel, "job_id": job_id, "asset_count": len(stock_sources),
            "fingerprint_count": len(seen_hashes), "policy": "global-zero-reuse"}


def _thumbnail_candidate_timestamps(duration, seed, attempts=8):
    """Return deterministic, well-spaced frames to try before rejecting a reused thumbnail."""
    if duration < 2:
        raise RuntimeError("Thumbnail generation requires a valid rendered video")
    if attempts < 1:
        raise ValueError("Thumbnail candidate attempts must be positive")
    start_fraction = 0.18 + (seed % 6000) / 10000
    minimum_fraction = 0.12
    fraction_span = 0.76
    timestamps = []
    for index in range(attempts):
        fraction = minimum_fraction + (
            (start_fraction - minimum_fraction + index * 0.11) % fraction_span
        )
        timestamp = max(0.5, min(duration - 0.5, duration * fraction))
        if not any(abs(timestamp - previous) < 0.05 for previous in timestamps):
            timestamps.append(timestamp)
    return timestamps


def _select_unique_thumbnail_candidate(candidate_timestamps, render_candidate, prior_video_history):
    """Keep the global no-repeat guard strict while trying alternate frames from this render."""
    last_duplicate = None
    for attempt, timestamp in enumerate(candidate_timestamps, 1):
        frame, thumb = render_candidate(timestamp)
        hashes = renderer._visual_hashes(thumb)
        duplicate = renderer._find_visual_duplicate(hashes, prior_video_history)
        if duplicate:
            last_duplicate = str(duplicate.get("id") or "unknown")
            log(
                f"Thumbnail candidate {attempt}/{len(candidate_timestamps)} at "
                f"{timestamp:.1f}s matched prior visual {last_duplicate}; trying another frame"
            )
            continue
        return timestamp, frame, thumb, hashes
    raise RuntimeError(
        f"All {len(candidate_timestamps)} thumbnail frame candidates matched previously "
        f"used visuals; refusing upload (last duplicate: {last_duplicate or 'unknown'})"
    )



def _thumbnail_display_title(title):
    """Return only the primary story idea, with no channel or project branding."""
    clean_title = strip_video_brand_names(title)
    primary_idea = re.split(r"\s+[—–|:]\s+", clean_title, maxsplit=1)[0].strip()
    return " ".join(re.findall(r"[A-Za-z0-9$%']+", primary_idea.upper())[:7])



def build_cinematic_thumbnail(video_path, title, job_id, channel, current_scene_sources):
    """Create a unique cinematic thumbnail, trying alternate frames without weakening no-repeat."""
    from PIL import Image, ImageDraw, ImageFont

    duration = renderer.ffprobe_duration(video_path)
    if duration < 2:
        raise RuntimeError("Thumbnail generation requires a valid rendered video")
    seed = int(hashlib.sha256(f"{channel}:{job_id}".encode()).hexdigest()[:8], 16)
    frame = OUT / f"thumb-frame-{job_id}.jpg"
    thumb = OUT / f"thumb-{job_id}.jpg"
    history = renderer._load_footage_history()
    # The thumbnail is a frame from this video's own footage, so the current
    # video's scene assets are allowed as its thumbnail source. All assets from
    # every earlier video, both channels, and all earlier thumbnails remain
    # excluded. Only the first non-duplicate candidate is added to the registry.
    current_ids = {str(item.get("id")) for item in current_scene_sources if item.get("id")}
    prior_video_history = [item for item in history if str(item.get("id") or "") not in current_ids]

    def render_candidate(timestamp):
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{timestamp:.3f}", "-i", str(video_path),
                "-frames:v", "1", "-vf",
                "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,setsar=1",
                "-q:v", "2", str(frame),
            ],
            check=True,
            timeout=120,
        )
        image = Image.open(frame).convert("RGB")
        if image.size != (1280, 720):
            raise RuntimeError("Thumbnail frame has unexpected dimensions")
        overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        for x in range(1280):
            alpha = int(190 * max(0, 1 - x / 1280) ** 0.72)
            draw.line((x, 0, x, 720), fill=(5, 9, 18, alpha))
        font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        # Thumbnails are deliberately unbranded: no channel name, logo,
        # project label, watermark, or publisher stamp.
        label = _thumbnail_display_title(title)
        font = ImageFont.truetype(font_path, 66)
        while draw.textbbox((0, 0), label, font=font, stroke_width=1)[2] > 900 and font.size > 38:
            font = ImageFont.truetype(font_path, font.size - 3)
        draw.text(
            (64, 475), label, font=font, fill=(255, 255, 255, 255),
            stroke_width=2, stroke_fill=(0, 0, 0, 220),
        )
        Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB").save(
            thumb, "JPEG", quality=91, optimize=True,
        )
        if thumb.stat().st_size > 2_000_000:
            raise RuntimeError("Generated thumbnail exceeds YouTube's 2 MB limit")
        return frame, thumb

    selected_timestamp, frame, thumb, hashes = _select_unique_thumbnail_candidate(
        _thumbnail_candidate_timestamps(duration, seed),
        render_candidate,
        prior_video_history,
    )
    log(f"Selected unique thumbnail frame at {selected_timestamp:.1f}s")
    record = renderer._history_record(
        f"thumbnail:{hashes[0]}", "youtube-custom-thumbnail", hashes,
        slug=job_id, variant="thumbnail",
    )
    renderer._save_footage_history(history + [record])
    return thumb, {"id": record["id"], "provider": record["provider"], "visual_hashes": hashes}

def set_and_verify_thumbnail(yt, video_id, thumbnail_path, contains_synthetic_media=None):
    from googleapiclient.http import MediaFileUpload
    try:
        yt.thumbnails().set(videoId=video_id, media_body=MediaFileUpload(
            str(thumbnail_path), mimetype="image/jpeg", resumable=False)).execute()
        rows = yt.videos().list(part="snippet", id=video_id).execute().get("items") or []
        thumbnails = ((rows[0].get("snippet") or {}).get("thumbnails") or {}) if rows else {}
        if not any(thumbnails.get(size, {}).get("url") for size in ("maxres", "standard", "high", "medium", "default")):
            raise RuntimeError("YouTube custom thumbnail upload could not be verified")
    except Exception:
        # Keep the upload private and explicitly remove publishAt before propagating
        # the error. Omit the property instead of sending null: videos.update replaces
        # mutable properties in the selected status part.
        check = yt.videos().list(part="status", id=video_id).execute().get("items") or []
        current_status = (check[0].get("status") or {}) if check else {}
        yt.videos().update(part="status", body={
            "id": video_id, "status": _private_unscheduled_status(current_status, contains_synthetic_media)
        }).execute()
        check = yt.videos().list(part="status", id=video_id).execute().get("items") or []
        status = (check[0].get("status") or {}) if check else {}
        if status.get("privacyStatus") != "private" or status.get("publishAt"):
            raise RuntimeError("Thumbnail failed and YouTube schedule cancellation could not be verified")
        raise




def verify_private_quality_check_upload(yt, video_id, expected_channel_id):
    """Verify a QA upload is owned by the expected channel and has no public release time."""
    rows = yt.videos().list(
        part="status,snippet", id=video_id
    ).execute().get("items") or []
    if len(rows) != 1:
        raise RuntimeError("YouTube did not return the exact quality-check video")
    remote = rows[0]
    status = remote.get("status") or {}
    snippet = remote.get("snippet") or {}
    if snippet.get("channelId") != expected_channel_id:
        raise RuntimeError("Quality-check upload belongs to a different YouTube channel")
    if status.get("privacyStatus") != "private" or status.get("publishAt"):
        raise RuntimeError("Quality-check upload must remain private with no scheduled publication")
    return {
        "video_id": video_id,
        "url": f"https://youtu.be/{video_id}",
        "privacy_status": "private",
        "publish_at": None,
        "channel_id": expected_channel_id,
    }



def load_private_quality_check_package(package_path, channel):
    """Load a source-grounded script only for an explicit private QA render."""
    path = Path(package_path).expanduser().resolve()
    if not path.is_file():
        raise RuntimeError(f"Private QA package file does not exist: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Private QA package is not readable JSON: {type(exc).__name__}") from exc
    if not isinstance(payload, dict) or payload.get("channel") != channel:
        raise RuntimeError("Private QA package channel does not match the selected YouTube destination")
    lead = payload.get("lead")
    sources = payload.get("sources")
    package = payload.get("package")
    if not isinstance(lead, dict) or not isinstance(sources, list) or not isinstance(package, dict):
        raise RuntimeError("Private QA package must contain lead, sources, and package objects")
    if not str(lead.get("title") or "").strip() or not str(lead.get("url") or "").startswith("https://"):
        raise RuntimeError("Private QA lead requires a title and HTTPS source URL")
    publishers = {
        re.sub(r"\s+", " ", str(row.get("publisher") or "")).strip().casefold()
        for row in sources if isinstance(row, dict)
    }
    publisher_urls = [
        str(row.get("url") or "").strip()
        for row in sources if isinstance(row, dict)
    ]
    if len(publishers - {""}) < 3 or len([url for url in publisher_urls if url.startswith("https://")]) < 3:
        raise RuntimeError("Private QA package requires at least three distinct publishers and HTTPS source URLs")
    title = str(package.get("title") or "").strip()
    description = str(package.get("description") or "").strip()
    narration = str(package.get("narration") or "").strip()
    integrity_issues = narration_integrity_issues(narration)
    if integrity_issues:
        raise RuntimeError("Private QA narration has incomplete sentence/continuation splice: " + "; ".join(integrity_issues[:3]))
    tags = package.get("tags")
    if not title or not description or not isinstance(tags, list) or len(tags) < 10:
        raise RuntimeError("Private QA package requires a title, description, and at least ten tags")
    if strip_video_brand_names(title) != title or strip_video_brand_names(description) != description:
        raise RuntimeError("Private QA title or description contains creator/channel branding")
    if VIDEO_BRAND_NAME_PATTERN.search(narration):
        raise RuntimeError("Private QA narration contains creator/channel branding")
    words = narration_word_count(narration)
    if not MIN_LONGFORM_WORDS <= words <= MAX_LONGFORM_WORDS:
        raise RuntimeError(
            f"Private QA narration has {words} words; expected {MIN_LONGFORM_WORDS:,}-{MAX_LONGFORM_WORDS:,}"
        )
    package = dict(package)
    package.update({
        "title": title[:95],
        "description": description,
        "tags": [re.sub(r"\s+", " ", str(tag)).strip()[:30] for tag in tags if str(tag).strip()][:15],
        "narration": narration,
        "word_count": words,
        "model": str(package.get("model") or "manual source-grounded QA package"),
        "promotion": None,
    })
    if len(package["tags"]) < 10:
        raise RuntimeError("Private QA package must retain at least ten valid tags")
    normalized_sources = []
    for row in sources:
        if not isinstance(row, dict):
            continue
        url = str(row.get("url") or "").strip()
        publisher = str(row.get("publisher") or "").strip()
        if not url.startswith("https://") or not publisher:
            raise RuntimeError("Every private QA source requires a publisher and HTTPS URL")
        normalized_sources.append({
            key: row.get(key)
            for key in ("title", "url", "summary", "publisher", "publisher_url", "published_at")
        })
    if len(normalized_sources) < 3:
        raise RuntimeError("Private QA package needs three or more usable source records")
    return lead, normalized_sources, package


def attach_contentstudio_draft(job, channel, package, ledger):
    """Create an optional ContentStudio draft after YouTube scheduling/publication.

    Draft handoff is non-blocking and can never change the already-verified
    YouTube publication state. It is not run for private QA videos.
    """
    if not env("CONTENTSTUDIO_DRAFTS_ENABLED", "false").strip().lower() == "true":
        return
    if job.get("contentstudio_draft"):
        return
    try:
        from external_providers import contentstudio_create_draft
        video_url = str(job.get("url") or "").strip()
        if not video_url and job.get("video_id"):
            video_url = f"https://youtu.be/{job['video_id']}"
        draft = contentstudio_create_draft(channel, package or {}, video_url)
        if draft:
            job["contentstudio_draft"] = draft
            job["contentstudio_draft_created_at"] = datetime.now(timezone.utc).isoformat()
            save_ledger(ledger)
            log(f"ContentStudio draft created for {channel}; no social post was published.")
    except Exception as exc:
        log(f"ContentStudio draft handoff unavailable ({type(exc).__name__}: {str(exc)[:180]}); YouTube result remains unchanged.")


def run_job(channel,slot,target_date=None,dry_run=False,skip_render=False,publish_now=False,quality_check_only=False):
    if publish_now and dry_run:
        raise ValueError("--publish-now cannot be combined with --dry-run")
    if quality_check_only and (dry_run or publish_now):
        raise ValueError("--quality-check-only requires upload mode and cannot be combined with --publish-now")
    allow_past = quality_check_only or os.environ.get("LONGFORM_ALLOW_PAST_SLOT", "").strip().lower() == "true"
    target=publish_time(channel,slot,target_date,allow_past=allow_past)
    current_run_id=os.environ.get("GITHUB_RUN_ID","")
    key=make_job_id(
        channel,slot,target,
        quality_check_only=quality_check_only,
        run_id=current_run_id,
    )
    ledger=load_ledger(); jobs=ledger.setdefault("jobs",{}); job=jobs.get(key)
    ledger["_active_job_id"] = key
    if publish_now and job and str(job.get("status") or "").lower() != "failed":
        if str(job.get("workflow_run_id") or "") != current_run_id or not current_run_id:
            raise RuntimeError(
                f"Immediate publication requires a fresh job created by this workflow run; "
                f"{key} belongs to a different or unknown run. No existing upload was changed."
            )
        if job.get("status") in ("scheduled","published","uploading"):
            raise RuntimeError(
                f"{key} already has an upload in state {job.get('status')!r}; "
                "refusing to expose or duplicate an existing video."
            )
    if job and job.get("status") == "quality_check_private":
        if not quality_check_only:
            raise RuntimeError(
                f"{key} is a private quality-check upload; it remains unscheduled until reviewed. "
                "Use a new slot for scheduled production."
            )
        yt, _, _, identity = yt_service(channel)
        verified = verify_private_quality_check_upload(yt, job.get("video_id"), identity["id"])
        job.update(verified)
        log(f"{key} verified as a private, unscheduled quality-check video: {job.get('url','')}")
        return job
    if job and job.get("status") in ("scheduled","published"):
        log(f"{key} already scheduled: {job.get('url','')}"); return job
    if job and job.get("status")=="uploading":
        yt,_,_,identity=yt_service(channel)
        if job.get("video_id"):
            rows=yt.videos().list(part="status,snippet",id=job["video_id"]).execute().get("items") or []
            if not rows:
                raise RuntimeError(f"Previous upload {job['video_id']} cannot be read; refusing to upload a duplicate.")
            existing=rows[0]; existing_status=existing.get("status") or {}; existing_snippet=existing.get("snippet") or {}
            if existing_snippet.get("channelId")!=CHANNELS[channel]["channel_id"]:
                raise RuntimeError("Previous upload ID belongs to a different YouTube channel; refusing retry.")
            expected=target.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00","Z")
            if existing_status.get("privacyStatus")=="private" and _same_youtube_time(existing_status.get("publishAt"),expected):
                job.update({"status":"scheduled","url":f"https://youtu.be/{job['video_id']}",
                            "publish_at":expected,"reconciled":True,"scheduled_at":datetime.now(timezone.utc).isoformat()})
                save_ledger(ledger,dry_run); return job
            if existing_status.get("privacyStatus")=="private" and not existing_status.get("publishAt"):
                if job.get("thumbnail_verified"):
                    if quality_check_only:
                        job.update({
                            "url": f"https://youtu.be/{job['video_id']}",
                            "status": "quality_check_private",
                            "quality_check_only": True,
                            "privacy_status": "private",
                            "reconciled": True,
                            "quality_check_verified_at": datetime.now(timezone.utc).isoformat(),
                        })
                        save_ledger(ledger, dry_run)
                        return job
                    scheduled=schedule_uploaded_video(yt,job["video_id"],target,bool((job.get("package") or {}).get("contains_synthetic_media")))
                    job.update({"url":f"https://youtu.be/{job['video_id']}",**scheduled,"status":"scheduled",
                                "reconciled":True,"scheduled_at":datetime.now(timezone.utc).isoformat()})
                    save_ledger(ledger,dry_run); return job
                raise RuntimeError(
                    f"Previous upload {job['video_id']} is private and unscheduled, but thumbnail verification "
                    "was not persisted; refusing to schedule it without QA. No duplicate upload was attempted."
                )
            raise RuntimeError(
                f"Previous upload {job['video_id']} exists but is not verified as private and scheduled for {expected}; "
                "it was not re-uploaded or made public."
            )
        found=find_existing(yt,job.get("title",""),target)
        if found:
            if found.get("existing_status")=="scheduled":
                if publish_now:
                    raise RuntimeError(
                        f"An existing scheduled upload already occupies {key}; refusing to make it public "
                        "as the new quality-test video."
                    )
                job.update(found,status="scheduled",reconciled=True,channel_id=identity["id"])
                save_ledger(ledger,dry_run); return job
            job.update({"video_id":found["video_id"],"url":found["url"],"status":"uploading",
                        "existing_private_upload":True,"upload_reconciled_at":datetime.now(timezone.utc).isoformat()})
            save_ledger(ledger,dry_run)
            raise RuntimeError(
                f"Found the existing private upload {found['video_id']} for this exact slot, but it has no "
                "verified publishAt or completed thumbnail QA. It remains private; no duplicate was attempted."
            )
        raise RuntimeError("Previous upload is ambiguous; no duplicate attempted. Inspect private videos before resetting the job.")
    # Persist the slot before the first research/model call. If a provider fails,
    # mark_job_failed must have a durable record for the scheduler to back off.
    attempt_now = datetime.now(timezone.utc).isoformat()
    current_run_attempt = str(os.environ.get("GITHUB_RUN_ATTEMPT", "1") or "1")
    if job is None:
        workflow_run_id = current_run_id
        job = {
            "job_id": key,
            "channel": channel,
            "channel_title": CHANNELS[channel]["title"],
            "owner_account": CHANNELS[channel]["owner"],
            "slot": slot,
            "publish_at": target.isoformat(),
            "workflow_run_id": workflow_run_id,
            "workflow_run_attempt": current_run_attempt,
            "artifact_name": f"longform-{channel}-{workflow_run_id}" if workflow_run_id else "",
            "title": "",
            "topic_title": "",
            "lead": None,
            "sources": [],
            "package": None,
            "status": "researching",
            "attempt_count": 1,
            "created_at": attempt_now,
            "updated_at": attempt_now,
        }
        jobs[key] = job
    else:
        previous_run_id = str(job.get("workflow_run_id") or "")
        previous_run_attempt = str(job.get("workflow_run_attempt") or "1")
        if current_run_id and (
            previous_run_id != current_run_id or previous_run_attempt != current_run_attempt
        ):
            job["attempt_count"] = max(1, int(job.get("attempt_count") or 1)) + 1
        else:
            job["attempt_count"] = max(1, int(job.get("attempt_count") or 1))
        previous_failure = job.pop("failure", None)
        if previous_failure:
            history = job.setdefault("attempt_history", [])
            history.append(previous_failure)
            job["attempt_history"] = history[-5:]
        job["workflow_run_id"] = current_run_id
        job["workflow_run_attempt"] = current_run_attempt
        job["artifact_name"] = f"longform-{channel}-{current_run_id}" if current_run_id else job.get("artifact_name", "")
        job["status"] = "scripted" if job.get("package") and job.get("lead") and job.get("sources") else "researching"
        job["updated_at"] = attempt_now
    save_ledger(ledger, dry_run)

    if job and job.get("package") and job.get("lead") and job.get("sources"):
        lead,sources,package=job["lead"],job["sources"],job["package"]
        log("Reusing stored topic and narration for this retry")
    else:
        qa_package_path = os.environ.get("LONGFORM_QA_PACKAGE_PATH", "").strip()
        if qa_package_path and not quality_check_only:
            raise RuntimeError("LONGFORM_QA_PACKAGE_PATH is accepted only with --quality-check-only")
        if quality_check_only and qa_package_path:
            lead,sources,package=load_private_quality_check_package(qa_package_path,channel)
            log(
                f"Loaded private QA package: {package['word_count']} words; "
                f"{len(sources)} independently attributed sources; no LLM generation requested."
            )
        else:
            previous=[x.get("title","") for x in ledger.get("recent_topics",[])]
            lead,sources,package=create_quality_checked_package(channel,previous)
        workflow_run_id = os.environ.get("GITHUB_RUN_ID", "")
        job.update({
            "workflow_run_id": workflow_run_id,
            "workflow_run_attempt": str(os.environ.get("GITHUB_RUN_ATTEMPT", "1") or "1"),
            "artifact_name": f"longform-{channel}-{workflow_run_id}" if workflow_run_id else "",
            "title": package["title"],
            "topic_title": lead["title"],
            "status": "scripted",
            "scripted_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        # Persist enough to resume script/render/upload, but do not put full scraped
        # article bodies into the long-lived git ledger.
        job["lead"] = {
            k: lead.get(k)
            for k in ("title", "url", "summary", "publisher", "publisher_url", "published_at")
        }
        job["sources"] = [
            {k: row.get(k) for k in ("title", "url", "summary", "publisher", "publisher_url", "published_at")}
            for row in sources
        ]
        job["package"] = package
        jobs[key] = job
        if not any(x.get("job_id") == key for x in ledger.get("recent_topics", [])):
            recent = ledger.setdefault("recent_topics", [])
            recent.append({"title": lead["title"], "job_id": key})
            ledger["recent_topics"] = recent[-120:]
        save_ledger(ledger, dry_run)
    if skip_render:
        job["status"]="script_ready"; save_ledger(ledger,dry_run); return job
    os.environ["LONGFORM_CHANNEL"]=str(channel or "")
    cfg=configure_reliable_longform_render(load_config())
    if channel and cfg.get("voice", {}).get("clone"):
        cfg["voice"]["channel"]=channel
    # Agnes Flash outputs max 12 seconds. More narration-matched scene windows keep
    # generated clips within one scene without looping, freezing, or replaying frames.
    cfg["visuals"]["scenes"]=84; cfg["video"]["fps"]=25; cfg["video"]["shot_seconds"]=2.8
    cfg["video"]["tail_seconds"]=0.8; cfg["video"]["music"]=False; cfg["video"]["captions"]=True
    cfg["video"]["max_duration_seconds"]=MAX_LONGFORM_DURATION_SECONDS
    narration = package.get("narration") or ""
    # Duration fitting only shortens scripts that already cleared the word gate.
    # Empty or short fixture packages must still reach the later visual gates.
    fitted = (
        fit_narration_to_duration_cap(narration)
        if narration_word_count(narration) >= MIN_LONGFORM_WORDS
        else narration
    )
    if fitted != narration.strip():
        log(
            "Trimmed narration at sentence boundaries to keep the estimated runtime "
            f"under {MAX_LONGFORM_DURATION_SECONDS}s "
            f"({narration_word_count(package.get('narration') or '')} -> {narration_word_count(fitted)} words)"
        )
        package["narration"] = fitted
        package["word_count"] = narration_word_count(fitted)
        job["package"] = package
        save_ledger(ledger, dry_run)
    cfg["influencer"]["enabled"]=False; cfg["influencer"]["require_lipsync"]=False; cfg["influencer"]["ltx"]=False
    # Voice selection (Chatterbox voice clone when configured, else Edge
    # en-US-AndrewNeural fallback) is managed by configure_reliable_longform_render().
    cfg["video"]["require_male_voice"]=True
    cfg["voice"]["name"]="en-US-AndrewNeural"
    cfg["voice"].setdefault("kokoro", {})["enabled"]=False
    cfg["voice"].setdefault("voicestudio", {})["enabled"]=False
    # Only real, actively moving footage is acceptable. Never substitute stills,
    # generated images, animated cards, or motion-graphic placeholders.
    cfg["motion_cards"]["enabled"]=False
    cfg["motion_cards"]["brand"]=""
    cfg["motion_cards"]["max_stat_cards"]=0
    cfg["motion_cards"]["key_points"]=False
    os.environ["AI_GEMS_LONGFORM_REQUIRE_MOTION"]="true"
    os.environ["AI_GEMS_LONGFORM_REQUIRE_REAL_VISUALS"]="true"
    # The hosted workflow installs edge-tts; the local Kokoro virtualenv is not present.
    cfg.get("voice",{}).get("kokoro",{})["enabled"] = False
    if cfg.get("voice",{}).get("elevenlabs"): cfg["voice"]["elevenlabs"]["speed"]=0.98
    script=build_render_script(key,lead,sources,package,cfg,channel=channel)
    write_json(f"out/longform_{key}.json",script)
    job["status"]="rendering"; save_ledger(ledger,dry_run)
    if os.environ.get("CHATTERBOX_PARALLEL_ENABLED", "").strip().lower() == "true":
        from voice_parallel import prefetch
        prefetch(script["narration"], cfg, channel)
    else:
        import voice_resume
        if voice_resume.production():
            voice_resume.prefetch(script["narration"], cfg, channel, dry_run=dry_run)
    assets,stock_sources=renderer.fetch_scene_assets(script,cfg,"horizontal")
    assets,stock_sources=apply_longform_motion_graphics(
        script,cfg,assets,stock_sources,channel,key
    )
    package = add_coverr_attribution(package, stock_sources)
    package["contains_synthetic_media"] = any(
        item.get("ai_generated") is True for item in stock_sources
    )
    job["package"] = package
    if any(str(item.get("provider") or "").strip().casefold() == "coverr" for item in stock_sources):
        log("Coverr footage used; required source credit added to the YouTube description")
        save_ledger(ledger, dry_run)
    pre_render_sources=list(stock_sources) if isinstance(stock_sources,list) else stock_sources
    video = None
    voice = None
    last_duration_error = None
    for duration_attempt in range(1, 4):
        try:
            video,_duration,_words,voice=renderer.render_variant("horizontal",script["narration"],script,cfg,assets,None)
            last_duration_error = None
            break
        except renderer.NarrationDurationCapError as exc:
            last_duration_error = exc
            measured = float(exc.duration) + float(exc.tail_seconds)
            words = narration_word_count(script["narration"])
            target_words = max(
                MIN_LONGFORM_WORDS,
                int(words * (MAX_LONGFORM_DURATION_SECONDS - DURATION_CAP_SAFETY_SECONDS) / measured) - 8,
            )
            trimmed = trim_narration_to_word_limit(script["narration"], target_words)
            if not trimmed or trimmed == script["narration"] or narration_word_count(trimmed) < MIN_LONGFORM_WORDS:
                raise RuntimeError(
                    f"Measured narration is {measured:.1f}s and cannot be trimmed at sentence "
                    "boundaries without breaking the 5-minute floor or cutting mid-sentence"
                ) from exc
            log(
                f"Measured narration exceeded the 10-minute cap on attempt {duration_attempt}; "
                "trimming whole sentences and re-synthesizing without speeding speech up"
            )
            package["narration"] = trimmed
            package["word_count"] = narration_word_count(trimmed)
            job["package"] = package
            script=build_render_script(key,lead,sources,package,cfg,channel=channel)
            write_json(f"out/longform_{key}.json", script)
            save_ledger(ledger, dry_run)
            assets,stock_sources=renderer.fetch_scene_assets(script,cfg,"horizontal")
            assets,stock_sources=apply_longform_motion_graphics(
                script,cfg,assets,stock_sources,channel,key
            )
    if last_duration_error is not None or not video:
        raise last_duration_error or RuntimeError("Long-form render did not produce a video")

    from voice_clone import clone_only_required, resolve_chatterbox_settings, voice_reference_fingerprint
    require_owner_clone = clone_only_required(cfg)
    job["voice_provider"] = str(voice or "").strip().lower()
    if require_owner_clone:
        if job["voice_provider"] != "chatterbox":
            raise RuntimeError(
                f"Clone-only production expected Chatterbox but renderer reported {job['voice_provider']!r}; "
                "refusing to validate, upload, schedule, or publish this video."
            )
        fingerprint = voice_reference_fingerprint(cfg, channel)
        if not fingerprint:
            raise RuntimeError(
                "Chatterbox rendered audio but the owner reference fingerprint is unavailable; "
                "refusing to publish without auditable voice provenance."
            )
        chatterbox_settings = resolve_chatterbox_settings(cfg)
        job["voice_clone"] = {
            "provider": "chatterbox",
            "channel": channel,
            "model": str(chatterbox_settings.get("model") or "standard"),
            "reference_fingerprint": f"sha256:{fingerprint}",
            "verified_at": datetime.now(timezone.utc).isoformat(),
        }
        log(
            f"VOICE_PROVENANCE verified provider=chatterbox channel={channel} "
            f"model={chatterbox_settings.get('model')} fingerprint=sha256:{fingerprint}"
        )
    else:
        job.pop("voice_clone", None)

    if renderer._coverage_source_records(assets):
        stock_sources=renderer._merge_coverage_sources(stock_sources,assets)
        package=add_coverr_attribution(package,stock_sources)
        package["contains_synthetic_media"]=any(
            item.get("ai_generated") is True for item in stock_sources
        )
        job["package"]=package
        if not any(str(item.get("provider") or "").strip().casefold()=="coverr" for item in (pre_render_sources or [])) and any(
            str(item.get("provider") or "").strip().casefold()=="coverr" for item in (stock_sources or [])
        ):
            log("Coverr footage used; required source credit added to the YouTube description")
            save_ledger(ledger,dry_run)
    media=check_media(Path(video))
    if renderer._coverage_source_records(assets):
        visual_audit=validate_visual_manifest(
            channel,key,len(script.get("scene_prompts") or []),stock_sources,
            rendered_assets=assets,pre_render_sources=pre_render_sources,
        )
    else:
        visual_audit=validate_visual_manifest(channel,key,len(script.get("scene_prompts") or []),stock_sources)
    thumbnail_path,thumbnail_record=build_cinematic_thumbnail(Path(video),package["title"],key,channel,stock_sources)
    stock_sources.append(thumbnail_record)
    job.update({"status":"rendered","media":media,"visual_audit":visual_audit,"thumbnail_path":str(thumbnail_path),"voice_provider":voice,"stock_sources":stock_sources,
                "rendered_at":datetime.now(timezone.utc).isoformat()})
    save_ledger(ledger,dry_run)
    yt,_target,_creds,identity=yt_service(channel)
    job["channel_id"]=identity["id"]; job["status"]="validated"
    job["validated_at"]=datetime.now(timezone.utc).isoformat(); save_ledger(ledger,dry_run)
    if dry_run:
        job["status"]="dry_run_complete"; job["dry_run"]={"media":media,"channel":identity,"publish_at":target.isoformat()}
        save_ledger(ledger,True); return job
    quota = production_quota_status(channel, slot)
    if quota is not None and not quota["allowed"]:
        mark_job_failed(
            channel, slot, target_date, dry_run,
            RuntimeError("quota exceeded: " + quota["reason"]),
        )
        return load_ledger()["jobs"][key]
    job["status"]="uploading"; job["upload_started_at"]=datetime.now(timezone.utc).isoformat()
    save_ledger(ledger)
    def persist_uploaded_video(record):
        job.update(record,status="uploading",upload_response_received_at=datetime.now(timezone.utc).isoformat())
        save_ledger(ledger)
    uploaded=upload_scheduled(yt,Path(video),package,channel,target,on_uploaded=persist_uploaded_video)
    set_and_verify_thumbnail(
        yt, uploaded["video_id"], thumbnail_path, bool(package.get("contains_synthetic_media"))
    )
    # Persist successful thumbnail QA before scheduling so a later schedule/API
    # mismatch can be repaired without re-rendering or creating another upload.
    job["thumbnail_verified"]=True
    job["thumbnail_verified_at"]=datetime.now(timezone.utc).isoformat()
    save_ledger(ledger)
    if quality_check_only:
        verified = verify_private_quality_check_upload(yt, uploaded["video_id"], identity["id"])
        job.update(
            {
                **uploaded,
                **verified,
                "status": "quality_check_private",
                "thumbnail_verified": True,
                "quality_check_only": True,
                "privacy_status": "private",
                "quality_check_verified_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        save_ledger(ledger)
        log(f"Quality-check upload verified PRIVATE and UNSCHEDULED: {uploaded['url']}")
        return job
    if publish_now:
        publication = publish_uploaded_video_now(
            yt, uploaded["video_id"], channel, bool(package.get("contains_synthetic_media"))
        )
        job.update(
            {**uploaded,**publication},
            status="published",
            thumbnail_verified=True,
            published_verified_at=datetime.now(timezone.utc).isoformat(),
        )
        save_ledger(ledger)
        attach_contentstudio_draft(job, channel, package, ledger)
        return job
    scheduled=schedule_uploaded_video(yt,uploaded["video_id"],target,bool(package.get("contains_synthetic_media")))
    job.update({**uploaded,**scheduled},status="scheduled",thumbnail_verified=True,scheduled_at=datetime.now(timezone.utc).isoformat())
    save_ledger(ledger)
    attach_contentstudio_draft(job, channel, package, ledger)
    return job


def production_quota_status(channel, slot):
    """Enforce the shared quota even when the calling workflow's shell check is broken."""
    if not (
        os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
        and os.environ.get("GITHUB_REPOSITORY") == "astrotobby/AI-GEMS"
        and os.environ.get("GITHUB_WORKFLOW") == "Daily long-form YouTube"
    ):
        return None
    workspace = os.environ.get("GITHUB_WORKSPACE", "")
    script_dir = Path(workspace) / ".github" / "scripts"
    if not workspace or not (script_dir / "youtube_quota.py").is_file():
        raise RuntimeError("YouTube quota checker is unavailable; refusing to render or upload")
    code = (
        "import json,sys; "
        "sys.path.insert(0,sys.argv[1]); "
        "from youtube_quota import slot_allowed,defer_until_iso; "
        "allowed,reason=slot_allowed('longform',sys.argv[2],sys.argv[3]); "
        "print(json.dumps({'allowed':bool(allowed),'reason':str(reason),'defer_until':defer_until_iso()}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, str(script_dir), channel, slot],
        capture_output=True, text=True, timeout=60,
    )
    if proc.returncode:
        raise RuntimeError(
            f"YouTube quota checker failed (rc={proc.returncode}); refusing to render or upload"
        )
    try:
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        if not isinstance(result["allowed"], bool):
            raise ValueError("allowed is not boolean")
        return result
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("YouTube quota checker returned an invalid result; refusing to render or upload") from exc


def defer_for_quota_if_needed(args):
    if args.dry_run or args.quality_check_only:
        return False
    result = production_quota_status(args.channel, args.slot)
    if result is None:
        return False
    log(f"LONGFORM_QUOTA_CHECK allowed={result['allowed']} {result['reason']}")
    if result["allowed"]:
        return False
    allow_past = os.environ.get("LONGFORM_ALLOW_PAST_SLOT", "").strip().lower() == "true"
    target = publish_time(args.channel, args.slot, args.target_date, allow_past=allow_past)
    key = make_job_id(args.channel, args.slot, target)
    ledger = load_ledger()
    jobs = ledger.setdefault("jobs", {})
    job = jobs.get(key)
    if job and (
        job.get("status") in {"scheduled", "published", "quality_check_private", "uploading"}
        or any(job.get(field) for field in ("video_id", "upload_started_at", "url"))
    ):
        # Leave existing publications and ambiguous uploads to the existing guards.
        return False
    if job is None:
        job = {"job_id": key, "channel": args.channel, "slot": args.slot,
               "publish_at": target.isoformat(), "attempt_count": 0}
        jobs[key] = job
    job.update({
        "status": "quota_deferred",
        "quota_deferred": True,
        "quota_defer_until": result["defer_until"],
        "quota_reason": result["reason"],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    })
    ledger["_active_job_id"] = key
    save_ledger(ledger, False)
    log(f"Long-form slot {key} deferred for quota; no upload was attempted.")
    return True


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--channel",required=True,choices=sorted(CHANNELS))
    ap.add_argument("--slot",required=True)
    ap.add_argument("--target-date",help="Kenya date YYYY-MM-DD")
    ap.add_argument("--dry-run",action="store_true",help="render, validate and verify channel, but never upload")
    ap.add_argument("--skip-render",action="store_true",help="research and script only")
    ap.add_argument("--publish-now",action="store_true",help="make this run's newly uploaded video public after processing and thumbnail QA")
    ap.add_argument("--quality-check-only",action="store_true",help="upload the completed QA video as private and unscheduled; never add a publication time")
    args=ap.parse_args()
    try:
        if defer_for_quota_if_needed(args):
            return 0
        job=run_job(args.channel,args.slot,args.target_date,args.dry_run,args.skip_render,args.publish_now,args.quality_check_only)
        print(json.dumps({"job_id":job.get("job_id"),"status":job.get("status"),"channel":job.get("channel_title"),
          "owner_account":job.get("owner_account"),"title":job.get("title"),"url":job.get("url"),
          "video_id":job.get("video_id"),"workflow_run_id":job.get("workflow_run_id"),
          "quality_check_only":job.get("quality_check_only",False),"privacy_status":job.get("privacy_status"),
          "publish_at":job.get("publish_at"),"published_at":job.get("published_at"),"media":job.get("media")},indent=2,ensure_ascii=False))
        return 0
    except Exception as exc:
        mark_job_failed(args.channel, args.slot, args.target_date, args.dry_run, exc)
        log(f"LONGFORM PIPELINE FAILED: {type(exc).__name__}: {_sanitize_persisted_text(exc)[:600]}")
        return 1
    finally:
        if "voice_resume" in sys.modules:
            sys.modules["voice_resume"].close()


if __name__=="__main__":
    raise SystemExit(main())
