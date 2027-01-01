"""Direct, free official-API posters — no Postiz, no server.

Each poster returns a dict: {"ok": bool, "url"/"error"/"skipped": ...}.
Missing credentials -> {"ok": False, "skipped": "no creds"} so the pipeline
soft-fails one platform without blocking the rest.

AUTOMATED NOW (free, no app review): YouTube, Tumblr, Reddit, X, Pinterest.
DEFERRED (need platform app review): Instagram, Facebook, LinkedIn
— see HONEST-LIMITS.md. The workflow saves the rendered Reels as artifacts so
you can hand-upload those until their apps are approved.
"""
from common import (OUT, STATE, cached_token, env, ig_token, log, save_tiktok_refresh,
                    tiktok_refresh_token)


def _has(*keys) -> bool:
    return all(env(k) for k in keys)


# --------------------------------------------------------------------------
# YouTube — Data API v3 (own channel upload needs NO review)
# --------------------------------------------------------------------------
def _yt_client(refresh_token=None, client_id=None, client_secret=None):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    # No scopes= here on purpose: existing authorizations may have youtube,
    # youtube.upload, or youtube.force-ssl. Omitting scopes preserves the grant.
    creds = Credentials(
        None,
        refresh_token=refresh_token or env("YOUTUBE_REFRESH_TOKEN"),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id or env("YOUTUBE_CLIENT_ID"),
        client_secret=client_secret or env("YOUTUBE_CLIENT_SECRET"),
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds)


def _yt_client_for_token(refresh_token):
    """Try the known OAuth client-name variants without ever logging credential values."""
    candidates = [
        ("YOUTUBE_CLIENT_ID", env("YOUTUBE_CLIENT_ID"),
         env("YOUTUBE_CLIENT_SECRET") or env("YOUTUBE_SECRET_KEY")),
        ("CLIENT_ID", env("CLIENT_ID"), env("CLIENT_SECRET")),
        ("YOUTUBECLIENT_ID", env("YOUTUBECLIENT_ID"),
         env("YOUTUBECLIENT_SECTRET") or env("YOUTUBECLIENT_SECRET")),
        ("YT_CLIENT_ID", env("YT_CLIENT_ID"), env("YT_CLIENT_SECRET")),
    ]
    seen, failures = set(), []
    for label, client_id, client_secret in candidates:
        if not client_id or not client_secret or (client_id, client_secret) in seen:
            continue
        seen.add((client_id, client_secret))
        try:
            return _yt_client(refresh_token, client_id, client_secret), label
        except Exception as exc:  # noqa: only report the pair label, never the secret values
            failures.append(f"{label}: {str(exc)[:180]}")
    raise RuntimeError(
        "YouTube OAuth refresh failed for all configured client pairs"
        + (": " + " | ".join(failures) if failures else "; no complete client ID/secret pair was configured")
    )


def _youtube_channel_profile(render):
    """Resolve an explicit render channel to its own refresh-token environment variable."""
    post = render.get("post") or {}
    profile = render.get("channel_profile") or {}
    raw = (
        render.get("channel_key")
        or (profile.get("key") if isinstance(profile, dict) else profile)
        or render.get("channel")
        or post.get("channel_key")
        or post.get("channel")
    )
    if not raw:
        return None  # preserve the legacy single-channel blog workflow
    if isinstance(raw, dict):
        raw = raw.get("key") or raw.get("slug") or raw.get("name") or ""
    normalized = "".join(ch for ch in str(raw).lower() if ch.isalnum())
    if normalized in {"digitalnomad", "dijitolnomad", "dijitolnomad001"}:
        return {
            "key": "digital_nomad",
            "expected_title": "DIJITOL NOMAD",
            "owner_account": "chanzera3@gmail.com",
            "token_env": "YOUTUBE_REFRESH_TOKEN_DIJITOL_NOMAD",
            "channel_id_env": "YOUTUBE_CHANNEL_ID_DIGITAL_NOMAD",
            "expected_channel_id": "UCE_cklDludc6nkU1_4K6JzA",
        }
    if normalized in {"astrotobbyc", "astrotobby", "astrotobyc"}:
        return {
            "key": "astrotobbyc",
            "expected_title": "Astro Tobby",
            "owner_account": "goodlucktobby@gmail.com",
            "token_env": "YOUTUBE_REFRESH_TOKEN_ASTROTOBBYC",
            "channel_id_env": "YOUTUBE_CHANNEL_ID_ASTROTOBBYC",
        }
    raise ValueError(f"Unknown YouTube channel profile: {raw!r}")


def _yt_verify_channel(yt, profile):
    """Fail closed unless the selected OAuth token identifies the intended channel."""
    data = yt.channels().list(part="id,snippet", mine=True).execute()
    items = data.get("items") or []
    if not items:
        raise RuntimeError("YouTube OAuth token returned no channel for channels.list(mine=true)")
    item = items[0]
    channel_id = str(item.get("id") or "")
    title = str((item.get("snippet") or {}).get("title") or "")
    expected_id = env(profile["channel_id_env"]) or profile.get("expected_channel_id", "")
    expected_title = "".join(ch for ch in profile["expected_title"].lower() if ch.isalnum())
    actual_title = "".join(ch for ch in title.lower() if ch.isalnum())
    if expected_id:
        if channel_id != expected_id:
            raise RuntimeError(
                f"YouTube token/channel ID mismatch for {profile['key']}: expected configured channel ID, "
                f"received {channel_id or '(empty)'}"
            )
    elif actual_title != expected_title:
        raise RuntimeError(
            f"YouTube token for {profile['key']} belongs to {title!r}, not "
            f"{profile['expected_title']!r}; upload blocked"
        )
    return {"id": channel_id, "title": title}


def _yt_upload(yt, video, title, desc, tags, cfg, publish_at=None):
    from datetime import datetime, timezone
    from googleapiclient.http import MediaFileUpload

    status = {"privacyStatus": "private" if publish_at else cfg["platforms"]["youtube"]["privacy"]}
    if publish_at:
        # YouTube scheduled publication requires a future RFC 3339 timestamp and
        # private visibility at upload time. The scheduler supplies UTC (Z) values.
        try:
            parsed = datetime.fromisoformat(str(publish_at).replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("publish_at must be a valid RFC 3339 timestamp") from exc
        if parsed.tzinfo is None:
            raise ValueError("publish_at must include a timezone offset or Z")
        if parsed.astimezone(timezone.utc) <= datetime.now(timezone.utc):
            raise ValueError("publish_at must be in the future")
        status["publishAt"] = str(publish_at)

    body = {
        "snippet": {"title": title[:95], "description": desc[:4900],
                    "tags": [t.lstrip("#") for t in tags][:15],
                    "categoryId": cfg["platforms"]["youtube"]["category_id"]},
        "status": status,
    }
    media = MediaFileUpload(video, chunksize=-1, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    return f"https://youtu.be/{resp['id']}"


def post_youtube(render, cfg, dry, skip_main=False, skip_short=False):
    p = render["platform"]
    out = {}
    try:
        profile = _youtube_channel_profile(render)
    except ValueError as exc:
        return {"youtube": {"ok": False, "error": str(exc)}}

    if profile:
        token = env(profile["token_env"])
        if not token:
            return {"youtube": {
                "ok": False,
                "skipped": f"missing channel-specific credential: {profile['token_env']}",
                "channel": profile["expected_title"],
            }}
    else:
        # Legacy blog posts without a channel profile continue to use the original
        # single-token setting; the new multi-channel scheduler must always be explicit.
        token = env("YOUTUBE_REFRESH_TOKEN")
        if not token:
            return {"youtube": {"ok": False, "skipped": "no YouTube refresh token"}}

    client_pairs_present = any((
        env("YOUTUBE_CLIENT_ID") and (env("YOUTUBE_CLIENT_SECRET") or env("YOUTUBE_SECRET_KEY")),
        env("CLIENT_ID") and env("CLIENT_SECRET"),
        env("YOUTUBECLIENT_ID") and (env("YOUTUBECLIENT_SECTRET") or env("YOUTUBECLIENT_SECRET")),
        env("YT_CLIENT_ID") and env("YT_CLIENT_SECRET"),
    ))
    if not client_pairs_present:
        return {"youtube": {"ok": False, "skipped": "no complete YouTube OAuth client ID/secret pair"}}

    main_video = render["videos"].get("horizontal") or render["videos"].get("vertical")
    if not main_video:
        return {"youtube": {"ok": False, "error": "no horizontal or vertical video to upload"}}

    publish_at = (
        render.get("scheduled_publish_at")
        or render.get("publish_at")
        or p.get("scheduled_publish_at")
        or p.get("publish_at")
    )
    if publish_at:
        # Validate timestamp before any OAuth/network side effects.
        from datetime import datetime, timezone
        try:
            parsed_publish_at = datetime.fromisoformat(str(publish_at).replace("Z", "+00:00"))
        except ValueError:
            return {"youtube": {"ok": False, "error": "scheduled_publish_at must be RFC 3339"}}
        if parsed_publish_at.tzinfo is None:
            return {"youtube": {"ok": False, "error": "scheduled_publish_at must include timezone or Z"}}
        if parsed_publish_at.astimezone(timezone.utc) <= datetime.now(timezone.utc):
            return {"youtube": {"ok": False, "error": "scheduled_publish_at must be in the future"}}

    if dry:
        if not skip_main:
            out["youtube"] = {
                "ok": True, "dry": True, "url": "(dry) " + p["yt_title"],
                **({"channel": profile["expected_title"]} if profile else {}),
                **({"scheduled_publish_at": str(publish_at), "privacy": "private until scheduled time"}
                   if publish_at else {}),
            }
        if (cfg["platforms"]["youtube"].get("also_short") and not skip_short
                and render["videos"].get("vertical")):
            out["youtube_short"] = {"ok": True, "dry": True}
        return out

    yt = None
    try:
        yt, client_label = _yt_client_for_token(token)
        if profile:
            identity = _yt_verify_channel(yt, profile)
            log(f"youtube channel verified: {identity['title']} ({identity['id']})")
        else:
            identity = None
        log("youtube OAuth client pair accepted: " + client_label)
        if not skip_main:
            _url = _yt_upload(
                yt, main_video, p["yt_title"], p["yt_desc"], p["hashtags"], cfg,
                publish_at=publish_at)
            out["youtube"] = {"ok": True, "url": _url}
            if publish_at:
                out["youtube"]["scheduled_publish_at"] = str(publish_at)
                out["youtube"]["privacy"] = "private until scheduled time"
            if identity:
                out["youtube"]["channel"] = identity["title"]
                out["youtube"]["channel_id"] = identity["id"]
            if cfg["platforms"]["youtube"].get("set_custom_thumbnail", False):
                try:
                    from thumbnail import set_thumbnail_for
                    _vid = _url.rstrip("/").split("/")[-1]
                    out["youtube"]["thumbnail"] = set_thumbnail_for(
                        yt, _vid, p["yt_title"],
                        visual_path=render.get("youtube_keyframe"),
                        video_path=main_video,
                    )
                    log("youtube thumbnail set for " + _vid)
                except Exception as _te:  # noqa  (never let a thumbnail error break the upload)
                    log("youtube thumbnail failed: " + str(_te)[:200])
                    out["youtube"]["thumbnail"] = {"ok": False, "error": str(_te)[:200]}
            else:
                out["youtube"]["thumbnail"] = {"ok": True, "skipped": "disabled by configuration"}
                log("youtube custom thumbnail disabled")
    except Exception as e:  # noqa
        out["youtube"] = {"ok": False, "error": str(e)}

    if (yt and cfg["platforms"]["youtube"].get("also_short") and not skip_short
            and render["videos"].get("vertical")):
        try:
            out["youtube_short"] = {"ok": True, "url": _yt_upload(
                yt, render["videos"]["vertical"], p["yt_title"][:85] + " #Shorts",
                p["yt_desc"] + "\n#Shorts", p["hashtags"], cfg)}
        except Exception as e:  # noqa
            out["youtube_short"] = {"ok": False, "error": str(e)}
    return out


# --------------------------------------------------------------------------
# Tumblr — API v2 via pytumblr (OAuth1, no review)
# --------------------------------------------------------------------------
def post_tumblr(render, cfg, dry):
    if not _has("TUMBLR_CONSUMER_KEY", "TUMBLR_CONSUMER_SECRET",
                "TUMBLR_OAUTH_TOKEN", "TUMBLR_OAUTH_SECRET", "TUMBLR_BLOG"):
        return {"ok": False, "skipped": "no creds"}
    if dry:
        return {"ok": True, "dry": True}
    try:
        import pytumblr
        client = pytumblr.TumblrRestClient(
            env("TUMBLR_CONSUMER_KEY"), env("TUMBLR_CONSUMER_SECRET"),
            env("TUMBLR_OAUTH_TOKEN"), env("TUMBLR_OAUTH_SECRET"))
        blog = env("TUMBLR_BLOG")
        p = render["platform"]
        res = client.create_video(
            blog, data=render["videos"]["vertical"],
            caption=p["caption"],
            tags=[h.lstrip("#") for h in p["hashtags"]])
        pid = res.get("id") or (res.get("response") or {}).get("id")
        if pid:
            return {"ok": True, "url": f"https://{blog}/post/{pid}"}
        return {"ok": False, "error": str(res)[:300]}
    except Exception as e:  # noqa
        return {"ok": False, "error": str(e)}


# --------------------------------------------------------------------------
# Facebook Page — Graph API. Posts a video to a Page you admin using a
# long-lived Page access token (works in dev mode for your own page; no review).
# --------------------------------------------------------------------------

def _facebook_resumable_upload(requests, endpoint, page_id, token, video, caption):
    """Upload a Page video through Meta's resumable start/transfer/finish API."""
    import io
    import os
    import time

    file_size = os.path.getsize(video)
    if file_size <= 0:
        raise RuntimeError("Facebook upload file is empty")

    video_endpoint = endpoint.replace(
        "https://graph.facebook.com/",
        "https://graph-video.facebook.com/",
        1,
    )

    def _payload(response):
        try:
            value = response.json() if response.content else {}
        except (TypeError, ValueError):
            value = {}
        if response.status_code >= 300:
            detail = value.get("error") if isinstance(value, dict) else None
            detail = detail or getattr(response, "text", "")[:260] or "empty response"
            raise RuntimeError(f"Facebook resumable upload HTTP {response.status_code}: {detail}")
        if not isinstance(value, dict):
            raise RuntimeError("Facebook resumable upload returned an invalid response")
        return value

    common = {"access_token": token}
    started = requests.post(
        video_endpoint,
        data={**common, "upload_phase": "start", "file_size": str(file_size)},
        timeout=60,
    )
    start_data = _payload(started)
    session_id = str(start_data.get("upload_session_id") or "")
    video_id = str(start_data.get("video_id") or start_data.get("id") or "")
    if not session_id or not video_id:
        raise RuntimeError(
            "Facebook resumable start did not return upload_session_id and video_id"
        )

    if not start_data.get("skip_upload"):
        start_offset = int(start_data.get("start_offset") or 0)
        end_offset = int(start_data.get("end_offset") or 0)
        if not (0 <= start_offset <= file_size and start_offset < end_offset <= file_size):
            raise RuntimeError(
                f"Facebook returned invalid initial upload offsets {start_offset}:{end_offset} "
                f"for {file_size} bytes"
            )

        with open(video, "rb") as handle:
            while start_offset < file_size:
                if end_offset <= start_offset:
                    raise RuntimeError("Facebook returned a non-progressing upload range")
                handle.seek(start_offset)
                chunk = handle.read(end_offset - start_offset)
                if len(chunk) != end_offset - start_offset:
                    raise RuntimeError("Could not read the complete Facebook upload chunk")

                transfer_data = {
                    **common,
                    "upload_phase": "transfer",
                    "upload_session_id": session_id,
                    "start_offset": str(start_offset),
                }
                last_error = None
                for attempt in range(1, 4):
                    response = requests.post(
                        video_endpoint,
                        data=transfer_data,
                        files={
                            "video_file_chunk": (
                                "video.mp4",
                                io.BytesIO(chunk),
                                "application/octet-stream",
                            )
                        },
                        timeout=(30, 900),
                    )
                    try:
                        chunk_data = _payload(response)
                        last_error = None
                        break
                    except Exception as exc:
                        last_error = exc
                        status = getattr(response, "status_code", 0)
                        if status and status < 500 and status != 429:
                            raise
                        if attempt < 3:
                            time.sleep(5 * attempt)
                if last_error is not None:
                    raise last_error

                next_start = int(chunk_data.get("start_offset") or end_offset)
                next_end = int(chunk_data.get("end_offset") or min(file_size, next_start + 50 * 1024 * 1024))
                if next_start <= start_offset or next_start > file_size:
                    raise RuntimeError(
                        f"Facebook upload offset did not advance ({start_offset} -> {next_start})"
                    )
                if next_start < file_size and not (next_start < next_end <= file_size):
                    raise RuntimeError(
                        f"Facebook returned invalid next upload offsets {next_start}:{next_end}"
                    )
                start_offset, end_offset = next_start, next_end

    finished = requests.post(
        video_endpoint,
        data={
            **common,
            "upload_phase": "finish",
            "upload_session_id": session_id,
            "description": caption,
        },
        timeout=180,
    )
    finish_data = _payload(finished)
    if finish_data.get("success") is False:
        raise RuntimeError(f"Facebook did not finish the video upload: {finish_data}")
    final_video_id = str(finish_data.get("video_id") or finish_data.get("id") or video_id)
    return f"https://www.facebook.com/{final_video_id}"


def post_facebook(render, cfg, dry):
    if not _has("FACEBOOK_PAGE_ID", "FACEBOOK_PAGE_TOKEN"):
        return {"ok": False, "skipped": "no creds"}
    if dry:
        return {"ok": True, "dry": True}

    import requests

    page_id = env("FACEBOOK_PAGE_ID")
    token = env("FACEBOOK_PAGE_TOKEN")
    p = render["platform"]
    video = render["videos"].get("vertical") or render["videos"]["horizontal"]
    caption = str(p.get("caption") or "")
    url = f"https://graph.facebook.com/v27.0/{page_id}/videos"

    # A previous upload may have reached Facebook even when the HTTP response was
    # lost. Look for this exact caption before retrying to avoid posting duplicates.
    try:
        recent = requests.get(
            f"https://graph.facebook.com/v27.0/{page_id}/videos",
            params={"fields": "id,description,created_time", "limit": 30, "access_token": token},
            timeout=45,
        )
        if recent.ok:
            for item in (recent.json() or {}).get("data", []):
                if str(item.get("description") or "").strip() == caption.strip() and item.get("id"):
                    return {"ok": True, "url": f"https://www.facebook.com/{item['id']}",
                            "recovered_existing_post": True}
    except Exception as exc:  # noqa
        log(f"facebook: duplicate pre-check unavailable; continuing with guarded upload ({type(exc).__name__})")

    try:
        video_url = _facebook_resumable_upload(
            requests, url, page_id, token, video, caption
        )
        return {"ok": True, "url": video_url, "upload": "resumable"}
    except Exception as exc:  # noqa
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:500]}"}


# --------------------------------------------------------------------------
# Public-URL hosting (for APIs that require a video_url, not a file upload):
# upload the rendered mp4 to a GitHub Release on the public repo -> public link.
# --------------------------------------------------------------------------
def _host_public_url(video_path, slug):
    import os
    import re
    import subprocess
    import time
    repo = env("GITHUB_REPOSITORY")
    if not (repo and (env("GH_TOKEN") or env("GITHUB_TOKEN"))):
        log("host: no GITHUB_REPOSITORY/token -> cannot create a public URL")
        return None
    # Slice THEN strip so the tag never ends in a hyphen (a trailing '-' broke
    # `gh release create`). Fall back to "video" if the slug slugifies to nothing.
    tag = "vid-" + (re.sub(r"[^a-z0-9]+", "-", slug.lower())[:60].strip("-") or "video")
    fn = os.path.basename(str(video_path))

    def _gh(args):
        return subprocess.run(["gh", *args], capture_output=True, text=True)

    last = ""
    for _ in range(3):                       # retry: tolerate transient gh/API hiccups
        cr = _gh(["release", "create", tag, "--repo", repo, "--title", tag,
                  "--notes", "auto-generated video"])
        if cr.returncode != 0 and "exists" not in (cr.stderr or "").lower():
            last = "create: " + (cr.stderr or "").strip()[:200]
            time.sleep(3)
            continue
        up = _gh(["release", "upload", tag, str(video_path), "--repo", repo, "--clobber"])
        if up.returncode == 0:
            return f"https://github.com/{repo}/releases/download/{tag}/{fn}"
        last = "upload: " + (up.stderr or "").strip()[:200]
        time.sleep(3)
    log(f"host: could not host video after retries ({last})")
    return None


# --------------------------------------------------------------------------
# Threads — Graph API (graph.threads.net). Needs a Threads user id + access
# token. Video must be a PUBLIC url (hosted above). 3-step: container -> wait -> publish.
# --------------------------------------------------------------------------
def post_threads(render, cfg, dry):
    if not (env("THREADS_USER_ID") and cached_token("threads_token.txt", "THREADS_ACCESS_TOKEN")):
        return {"ok": False, "skipped": "no creds"}
    if dry:
        return {"ok": True, "dry": True}
    try:
        import time

        import requests
        uid = env("THREADS_USER_ID")
        token = cached_token("threads_token.txt", "THREADS_ACCESS_TOKEN")
        p = render["platform"]
        video = render["videos"].get("vertical") or render["videos"]["horizontal"]
        # Long-form YouTube handoffs already provide a temporary public MP4 URL.
        # Existing blog-to-video posts keep the original release-hosting fallback.
        video_url = render["videos"].get("public_url") or _host_public_url(video, render["post"]["slug"])
        if not video_url:
            return {"ok": False, "error": "could not host a public video URL"}
        base = "https://graph.threads.net/v1.0"
        # 1) create media container
        r = requests.post(f"{base}/{uid}/threads",
                          data={"media_type": "VIDEO", "video_url": video_url,
                                "text": p["caption"], "access_token": token}, timeout=120)
        cid = (r.json() or {}).get("id")
        if not cid:
            return {"ok": False, "error": str(r.json())[:300]}
        # 2) wait for Threads to fetch + process the video
        for _ in range(25):
            time.sleep(6)
            st = requests.get(f"{base}/{cid}",
                              params={"fields": "status", "access_token": token},
                              timeout=60).json().get("status")
            if st == "FINISHED":
                break
            if st == "ERROR":
                return {"ok": False, "error": "Threads media processing failed"}
        # 3) publish
        pub = requests.post(f"{base}/{uid}/threads_publish",
                            data={"creation_id": cid, "access_token": token}, timeout=120)
        pid = (pub.json() or {}).get("id")
        if pid:
            return {"ok": True, "url": f"https://www.threads.net/t/{pid}"}
        return {"ok": False, "error": str(pub.json())[:300]}
    except Exception as e:  # noqa
        return {"ok": False, "error": str(e)}


# --------------------------------------------------------------------------
# Instagram — "Instagram API with Instagram Login" (graph.instagram.com). Uses a
# dedicated Instagram token + IG user id. Reels need a public url (hosted above).
# --------------------------------------------------------------------------
def post_instagram(render, cfg, dry):
    ig_id = env("INSTAGRAM_USER_ID")
    token = ig_token()   # auto-refreshed token from state cache, else INSTAGRAM_TOKEN seed
    if not (ig_id and token):
        return {"ok": False, "skipped": "no creds"}
    if dry:
        return {"ok": True, "dry": True}

    import time

    import requests
    p = render["platform"]
    video = render["videos"].get("vertical") or render["videos"]["horizontal"]
    video_url = _host_public_url(video, render["post"]["slug"])
    if not video_url:
        return {"ok": False, "error": "could not host a public video URL"}
    base = "https://graph.instagram.com/v27.0"   # Instagram-Login API
    caption = p.get("ig_caption") or p["caption"]

    # Create one container for this video. Do not call media_publish until Meta
    # explicitly reports FINISHED; publishing an IN_PROGRESS container yields
    # OAuthException 9007 / subcode 2207027 (the failure seen in the first run).
    create = requests.post(
        f"{base}/{ig_id}/media",
        data={"media_type": "REELS", "video_url": video_url,
              "caption": caption, "access_token": token},
        timeout=180,
    )
    try:
        create_payload = create.json() if create.content else {}
    except ValueError:
        create_payload = {}
    creation_id = create_payload.get("id") if isinstance(create_payload, dict) else None
    if create.status_code >= 300 or not creation_id:
        return {"ok": False, "error": (
            f"Instagram container creation HTTP {create.status_code}: "
            f"{create_payload or create.text[:300] or 'empty response'}"
        )}

    status = "UNKNOWN"
    last_status_error = ""
    for attempt in range(1, 37):  # up to six minutes for Meta to ingest a long video
        if attempt > 1:
            time.sleep(10)
        try:
            check = requests.get(
                f"{base}/{creation_id}",
                params={"fields": "status_code", "access_token": token},
                timeout=60,
            )
            try:
                status_payload = check.json() if check.content else {}
            except ValueError:
                status_payload = {}
            if check.status_code >= 500 or check.status_code == 429:
                last_status_error = f"status poll HTTP {check.status_code}"
                continue
            if check.status_code >= 300:
                return {"ok": False, "error": (
                    f"Instagram status poll HTTP {check.status_code}: "
                    f"{status_payload or check.text[:250]}"
                )}
            status = str(status_payload.get("status_code") or "UNKNOWN").upper()
            if status == "FINISHED":
                break
            if status in {"ERROR", "EXPIRED"}:
                return {"ok": False, "error": f"Instagram media processing ended with {status}"}
        except Exception as exc:  # noqa
            last_status_error = f"{type(exc).__name__}: {str(exc)[:180]}"

    if status != "FINISHED":
        return {"ok": False, "error": (
            f"Instagram video is not ready after six minutes (status={status}; "
            f"{last_status_error or 'Meta has not completed transcoding'}). "
            "The bridge will retry this destination on its next run."
        )}

    # Meta sometimes reports FINISHED shortly before publish is available. Retry
    # the known transient 9007/2207027 response without creating another container.
    last_publish_error = ""
    for attempt in range(1, 5):
        publish = requests.post(
            f"{base}/{ig_id}/media_publish",
            data={"creation_id": creation_id, "access_token": token},
            timeout=180,
        )
        try:
            publish_payload = publish.json() if publish.content else {}
        except ValueError:
            publish_payload = {}
        media_id = publish_payload.get("id") if isinstance(publish_payload, dict) else None
        if publish.status_code < 300 and media_id:
            try:
                perm_response = requests.get(
                    f"{base}/{media_id}",
                    params={"fields": "permalink", "access_token": token},
                    timeout=60,
                )
                permalink = (perm_response.json() or {}).get("permalink") if perm_response.ok else None
            except Exception:  # noqa
                permalink = None
            return {"ok": True, "url": permalink or f"https://www.instagram.com/p/{media_id}/"}

        error_obj = publish_payload.get("error", {}) if isinstance(publish_payload, dict) else {}
        error_code = error_obj.get("code")
        error_subcode = error_obj.get("error_subcode")
        last_publish_error = (
            f"Instagram media_publish HTTP {publish.status_code}: "
            f"{publish_payload or publish.text[:300] or 'empty response'}"
        )
        if not (error_code == 9007 and error_subcode == 2207027) or attempt == 4:
            break
        time.sleep(12 * attempt)

    return {"ok": False, "error": last_publish_error[:600]}


# --------------------------------------------------------------------------
# Instagram Story — same Graph API, media_type=STORIES. Uses the <=58s story cut
# (Stories reject >60s). Independent of the Reel post (soft-fails on its own).
# --------------------------------------------------------------------------
def post_instagram_story(render, cfg, dry):
    ig_id = env("INSTAGRAM_USER_ID")
    token = ig_token()
    if not (ig_id and token):
        return {"ok": False, "skipped": "no creds"}
    if dry:
        return {"ok": True, "dry": True}
    try:
        import time

        import requests
        video = render["videos"].get("story") or render["videos"].get("vertical")
        if not video:
            return {"ok": False, "error": "no story/vertical video"}
        video_url = _host_public_url(video, render["post"]["slug"] + "-story")
        if not video_url:
            return {"ok": False, "error": "could not host a public video URL"}
        base = "https://graph.instagram.com/v27.0"
        # Stories take no caption; just the media. media_type=STORIES.
        r = requests.post(f"{base}/{ig_id}/media",
                          data={"media_type": "STORIES", "video_url": video_url,
                                "access_token": token}, timeout=120)
        cid = (r.json() or {}).get("id")
        if not cid:
            return {"ok": False, "error": str(r.json())[:300]}
        for _ in range(25):
            time.sleep(6)
            st = requests.get(f"{base}/{cid}",
                              params={"fields": "status_code", "access_token": token},
                              timeout=60).json().get("status_code")
            if st == "FINISHED":
                break
            if st == "ERROR":
                return {"ok": False, "error": "Instagram story processing failed"}
        pub = requests.post(f"{base}/{ig_id}/media_publish",
                            data={"creation_id": cid, "access_token": token}, timeout=120)
        mid = (pub.json() or {}).get("id")
        if mid:
            return {"ok": True, "url": f"ig-story:{mid}"}
        return {"ok": False, "error": str(pub.json())[:300]}
    except Exception as e:  # noqa
        return {"ok": False, "error": str(e)}


# --------------------------------------------------------------------------
# Facebook Page Story — video_stories API: start -> upload (by file_url) -> finish.
# Uses the <=58s story cut. Independent of the Page video post (soft-fails alone).
# --------------------------------------------------------------------------
def post_facebook_story(render, cfg, dry):
    if not _has("FACEBOOK_PAGE_ID", "FACEBOOK_PAGE_TOKEN"):
        return {"ok": False, "skipped": "no creds"}
    if dry:
        return {"ok": True, "dry": True}
    try:
        import requests
        page_id = env("FACEBOOK_PAGE_ID")
        token = env("FACEBOOK_PAGE_TOKEN")
        video = render["videos"].get("story") or render["videos"].get("vertical")
        if not video:
            return {"ok": False, "error": "no story/vertical video"}
        video_url = _host_public_url(video, render["post"]["slug"] + "-story")
        if not video_url:
            return {"ok": False, "error": "could not host a public video URL"}
        base = "https://graph.facebook.com/v27.0"
        # 1) start -> video_id + a resumable upload_url
        start = requests.post(f"{base}/{page_id}/video_stories",
                              data={"upload_phase": "start", "access_token": token},
                              timeout=60).json()
        vid = start.get("video_id")
        upload_url = start.get("upload_url")
        if not (vid and upload_url):
            return {"ok": False, "error": "fb story start: " + str(start)[:250]}
        # 2) upload -> let FB fetch the hosted file via the file_url header
        up = requests.post(upload_url, timeout=300,
                           headers={"Authorization": f"OAuth {token}", "file_url": video_url})
        if up.status_code >= 300:
            return {"ok": False, "error": f"fb story upload HTTP {up.status_code}: {up.text[:160]}"}
        # 3) finish -> publishes the story
        fin = requests.post(f"{base}/{page_id}/video_stories",
                            data={"upload_phase": "finish", "video_id": vid,
                                  "access_token": token}, timeout=120).json()
        if fin.get("success") or fin.get("post_id"):
            return {"ok": True, "url": f"fb-story:{fin.get('post_id') or vid}"}
        return {"ok": False, "error": "fb story finish: " + str(fin)[:250]}
    except Exception as e:  # noqa
        return {"ok": False, "error": str(e)}


# --------------------------------------------------------------------------
# Reddit — PRAW (script app, no review). Posts ONE video to ONE subreddit.
# --------------------------------------------------------------------------
def post_reddit(render, cfg, dry):
    subs = cfg["limits"].get("reddit_subreddits") or []
    if not subs:
        return {"ok": False, "skipped": "no subreddit configured"}
    if not _has("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET",
                "REDDIT_USERNAME", "REDDIT_PASSWORD"):
        return {"ok": False, "skipped": "no creds"}
    if dry:
        return {"ok": True, "dry": True, "url": f"(dry) r/{subs[0]}"}
    try:
        import praw
        reddit = praw.Reddit(
            client_id=env("REDDIT_CLIENT_ID"),
            client_secret=env("REDDIT_CLIENT_SECRET"),
            username=env("REDDIT_USERNAME"),
            password=env("REDDIT_PASSWORD"),
            user_agent="blog-to-video/1.0 by u/" + env("REDDIT_USERNAME"))
        sub = reddit.subreddit(subs[0])
        submission = sub.submit_video(
            title=render["post"]["title"][:300],
            video_path=render["videos"]["vertical"],
            timeout=120)
        return {"ok": True, "url": "https://reddit.com" + submission.permalink}
    except Exception as e:  # noqa
        return {"ok": False, "error": str(e)}


# --------------------------------------------------------------------------
# X / Twitter — tweepy (free tier; chunked video upload via v1.1 + v2 tweet)
# --------------------------------------------------------------------------
def post_twitter(render, cfg, dry):
    if not _has("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET"):
        return {"ok": False, "skipped": "no creds"}
    if dry:
        return {"ok": True, "dry": True}
    def _twerr(e):
        detail = str(e)
        resp = getattr(e, "response", None)
        if resp is not None:
            try:
                detail += " | " + resp.text[:400]
            except Exception:  # noqa
                pass
        return detail
    try:
        import time

        import tweepy
        auth = tweepy.OAuth1UserHandler(
            env("X_API_KEY"), env("X_API_SECRET"),
            env("X_ACCESS_TOKEN"), env("X_ACCESS_SECRET"))
        api_v1 = tweepy.API(auth)
        # Video upload uses the v1.1 endpoint, which is blocked/flaky on X's free
        # tier (400). Don't let that kill the post — fall back to a text+link tweet,
        # which posts reliably and still drives traffic to the site.
        media_ids = None
        try:
            media = api_v1.media_upload(
                render["videos"]["vertical"], media_category="tweet_video", chunked=True)
            # wait out async video processing
            info = getattr(media, "processing_info", None)
            waited = 0
            while info and info.get("state") in ("pending", "in_progress") and waited < 120:
                time.sleep(info.get("check_after_secs", 5))
                waited += info.get("check_after_secs", 5)
                status = api_v1.get_media_upload_status(media.media_id)
                info = getattr(status, "processing_info", None)
            media_ids = [media.media_id]
        except Exception as e:  # noqa
            log("x: video upload failed (%s); posting text+link only" % _twerr(e)[:120])
        p = render["platform"]
        # X caps text at 280; build a tight one (short link drives traffic + saves chars)
        link = p.get("short_url") or render["post"]["url"]
        text = f"{render['post']['title'][:120]}\n{link}\n" \
               + " ".join(p["hashtags"][:3])
        client = tweepy.Client(
            consumer_key=env("X_API_KEY"), consumer_secret=env("X_API_SECRET"),
            access_token=env("X_ACCESS_TOKEN"), access_token_secret=env("X_ACCESS_SECRET"))
        kwargs = {"text": text[:280]}
        if media_ids:
            kwargs["media_ids"] = media_ids
        try:
            resp = client.create_tweet(**kwargs)
        except Exception as e:  # noqa
            return {"ok": False, "error": "create_tweet: " + _twerr(e)}
        tid = resp.data["id"]
        return {"ok": True, "url": f"https://x.com/i/web/status/{tid}",
                "note": "text+link (no video)" if not media_ids else "with video"}
    except Exception as e:  # noqa
        return {"ok": False, "error": _twerr(e)}


# --------------------------------------------------------------------------
# TikTok — Content Posting API. mode "direct" (platforms.tiktok.mode) publishes the
# video with its caption (needs the audited app + video.publish scope); if TikTok
# refuses a direct post, it falls back to DRAFT/INBOX mode, where the video lands in
# the user's TikTok inbox to post by hand. Tokens auto-refresh (rotating) via the
# state cache.
# --------------------------------------------------------------------------
TIKTOK_SINGLE_CHUNK_MAX = 64 * 1024 * 1024
TIKTOK_CHUNK = 10 * 1024 * 1024
TIKTOK_API = "https://open.tiktokapis.com/v2"


def _tiktok_upload(requests, upload_url, video, size, chunk, count):
    """PUT the video bytes in chunks. Returns an error string, or None on success."""
    with open(video, "rb") as f:
        for index in range(count):
            start = index * chunk
            end = size - 1 if index == count - 1 else start + chunk - 1
            f.seek(start)
            blob = f.read(end - start + 1)
            put = requests.put(upload_url, data=blob, timeout=300, headers={
                "Content-Type": "video/mp4",
                "Content-Length": str(len(blob)),
                "Content-Range": f"bytes {start}-{end}/{size}"})
            if put.status_code not in (200, 201, 206):
                return (f"tiktok upload chunk {index + 1}/{count} "
                        f"HTTP {put.status_code}: {put.text[:160]}")
    return None


def _tiktok_caption(render, limit=2200):
    """Feed caption: the 'link in bio' variant (TikTok captions can't hold links)."""
    p = render["platform"]
    text = p.get("tiktok_caption") or p.get("ig_caption") or p.get("caption", "")
    return text[:limit]


def _tiktok_direct(requests, auth, render, cfg, video, source):
    """Direct Post: creator check -> init with post_info -> upload -> poll status.
    Returns a result dict, or None when TikTok refuses direct posting (caller then
    falls back to the inbox)."""
    import time
    tcfg = (cfg.get("platforms") or {}).get("tiktok") or {}
    info = requests.post(f"{TIKTOK_API}/post/publish/creator_info/query/",
                         headers=auth, json={}, timeout=60).json()
    creator = info.get("data") or {}
    options = creator.get("privacy_level_options") or []
    if not options:
        log(f"tiktok: direct post unavailable ({str(info.get('error'))[:160]}) -> inbox")
        return None
    wanted = tcfg.get("privacy", "PUBLIC_TO_EVERYONE")
    if wanted not in options and not tcfg.get("allow_other_privacy", False):
        # Unaudited Direct Post apps only get SELF_ONLY: a private post helps nobody,
        # while a draft can still be posted publicly by hand.
        log(f"tiktok: {wanted} not allowed yet (options {options}; Direct Post audit "
            f"pending?) -> inbox")
        return None
    privacy = wanted if wanted in options else options[0]
    init = requests.post(f"{TIKTOK_API}/post/publish/video/init/", headers=auth, json={
        "post_info": {
            "title": _tiktok_caption(render),
            "privacy_level": privacy,
            "disable_comment": bool(creator.get("comment_disabled")),
            "disable_duet": bool(creator.get("duet_disabled")),
            "disable_stitch": bool(creator.get("stitch_disabled")),
            "video_cover_timestamp_ms": int(tcfg.get("cover_ms", 1500)),
            "is_aigc": bool(tcfg.get("ai_generated", True)),   # AI presenter label
        },
        "source_info": source}, timeout=60).json()
    data = init.get("data") or {}
    if not data.get("upload_url"):
        log(f"tiktok: direct init refused ({str(init.get('error'))[:160]}) -> inbox")
        return None
    err = _tiktok_upload(requests, data["upload_url"], video, source["video_size"],
                         source["chunk_size"], source["total_chunk_count"])
    if err:
        return {"ok": False, "error": err}
    publish_id, status = data.get("publish_id"), {}
    for _ in range(40):                       # TikTok processes for up to a few minutes
        time.sleep(15)
        status = (requests.post(f"{TIKTOK_API}/post/publish/status/fetch/", headers=auth,
                                json={"publish_id": publish_id}, timeout=60).json()
                  .get("data") or {})
        if status.get("status") in ("PUBLISH_COMPLETE", "FAILED"):
            break
    if status.get("status") == "FAILED":
        return {"ok": False, "error": f"tiktok publish failed: {status.get('fail_reason')}"}
    ids = status.get("publicaly_available_post_id") or []
    user = creator.get("creator_username")
    url = (f"https://www.tiktok.com/@{user}/video/{ids[0]}" if ids and user
           else "https://www.tiktok.com/")
    return {"ok": True, "url": url, "publish_id": publish_id, "privacy": privacy,
            "note": "" if status.get("status") == "PUBLISH_COMPLETE"
            else f"still processing ({status.get('status')})"}


def _tiktok_review(render, cfg, dry):
    """Queue the video on Tobbygbot (astrotobby.site/tiktok) for the creator to review
    and post. TikTok's Direct Post rules need the creator to choose the settings and
    press Post, so the pipeline never publishes to TikTok by itself."""
    key = env("TOBBYGBOT_API_KEY")
    if not key:
        return {"ok": False, "skipped": "no TOBBYGBOT_API_KEY"}
    post = render["post"]
    if dry:
        return {"ok": True, "dry": True, "url": "(dry) queued on Tobbygbot"}
    video = render["videos"].get("vertical") or render["videos"]["horizontal"]
    video_url = _host_public_url(video, post["slug"])
    if not video_url:
        return {"ok": False, "error": "could not host the video for Tobbygbot"}
    try:
        import requests
        tcfg = (cfg.get("platforms") or {}).get("tiktok") or {}
        r = requests.post(
            "https://astrotobby.site/tiktok/api/queue",
            headers={"Authorization": f"Bearer {key}"},
            json={"video_url": video_url,
                  "caption": _tiktok_caption(render),
                  "post_title": post["title"],
                  "post_url": post["url"],
                  "is_aigc": bool(tcfg.get("ai_generated", True)),
                  "duration": render.get("duration") or 0},
            timeout=60)
        j = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code < 300 and j.get("ok"):
            log(f"tiktok: queued for review -> {j['review_url']}")
            return {"ok": True, "url": j["review_url"], "pending_review": True}
        return {"ok": False, "error": f"tobbygbot queue HTTP {r.status_code}: {str(j or r.text)[:200]}"}
    except Exception as e:  # noqa
        return {"ok": False, "error": f"tobbygbot queue: {e}"}


def post_tiktok(render, cfg, dry):
    if ((cfg.get("platforms") or {}).get("tiktok") or {}).get("mode") == "review":
        return _tiktok_review(render, cfg, dry)
    ck, cs = env("TIKTOK_CLIENT_KEY"), env("TIKTOK_CLIENT_SECRET")
    refresh = tiktok_refresh_token()
    if not (ck and cs and refresh):
        return {"ok": False, "skipped": "no creds"}
    if dry:
        return {"ok": True, "dry": True}
    try:
        import os

        import requests
        # 1) refresh -> short-lived access token (TikTok rotates the refresh token)
        tr = requests.post(
            "https://open.tiktokapis.com/v2/oauth/token/",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={"client_key": ck, "client_secret": cs,
                  "grant_type": "refresh_token", "refresh_token": refresh},
            timeout=60).json()
        access = tr.get("access_token")
        if not access:
            return {"ok": False, "error": "tiktok token refresh: " + str(tr)[:200]}
        if tr.get("refresh_token"):
            save_tiktok_refresh(tr["refresh_token"])    # persist the rotated token

        video = render["videos"].get("vertical") or render["videos"]["horizontal"]
        size = os.path.getsize(video)
        # TikTok accepts a single chunk only up to 64MB; bigger files must be split
        # into 5-64MB chunks, with the remainder folded into the last chunk.
        chunk = size if size <= TIKTOK_SINGLE_CHUNK_MAX else TIKTOK_CHUNK
        count = max(1, size // chunk)
        source = {"source": "FILE_UPLOAD", "video_size": size,
                  "chunk_size": chunk, "total_chunk_count": count}
        auth = {"Authorization": f"Bearer {access}",
                "Content-Type": "application/json; charset=UTF-8"}

        # 2) Direct Post when enabled; TikTok refusing it falls through to the inbox
        mode = ((cfg.get("platforms") or {}).get("tiktok") or {}).get("mode", "inbox")
        if mode == "direct":
            direct = _tiktok_direct(requests, auth, render, cfg, video, source)
            if direct is not None:
                return direct

        # 3) inbox (draft) upload via direct FILE_UPLOAD (no domain verify)
        init = requests.post(f"{TIKTOK_API}/post/publish/inbox/video/init/", headers=auth,
                             json={"source_info": source}, timeout=60).json()
        data = init.get("data") or {}
        upload_url = data.get("upload_url")
        if not upload_url:
            return {"ok": False, "error": "tiktok init: " + str(init)[:200]}
        err = _tiktok_upload(requests, upload_url, video, size, chunk, count)
        if err:
            return {"ok": False, "error": err}
        return {"ok": True, "url": "https://www.tiktok.com/",
                "note": "sent to TikTok inbox/drafts — tap Post in the app",
                "publish_id": data.get("publish_id")}
    except Exception as e:  # noqa
        return {"ok": False, "error": str(e)}


# --------------------------------------------------------------------------
# Rumble — NO official upload API, so we drive the real upload page with a
# headless browser (Playwright/Chromium). Logs in with RUMBLE_EMAIL/PASSWORD,
# uploads the 16:9 video, fills title + description (with the blog link), sets
# visibility, accepts the rights/terms, and submits. Soft-fails like the others:
# if Rumble challenges the login (CAPTCHA) or the form selectors drift, it returns
# an error, a debug screenshot is saved to .pipeline/out/ (uploaded as an artifact),
# and the video is already in the artifacts for a 2-tap manual upload.
#
# NOTE: the SELECTORS below are best-effort and are the FIRST thing to check if a
# real run fails — Rumble's upload page changes; patch the lists here. Each helper
# tries every selector in order so a single redesign rarely breaks everything.
# --------------------------------------------------------------------------
# login.php 302-redirects to auth.rumble.com (verified 2026-06-29); Playwright
# follows the redirect, so navigating to login.php is fine. The auth form uses
# styled-components with RANDOMIZED ids, but stable name="username"/"password"
# attributes — so target by name, NOT id. Button text is "Sign In".
RUMBLE_LOGIN_URL = "https://rumble.com/login.php"
RUMBLE_UPLOAD_URL = "https://rumble.com/upload.php"
# field selectors (first match wins; verified ones first to avoid wasted waits)
_RB_USER = ['input[name="username"]', 'input[type="email"]', "#login-username"]
_RB_PASS = ['input[name="password"]', 'input[type="password"]', "#login-password"]
_RB_LOGIN_BTN = ['button:has-text("Sign In")', 'button[type="submit"]',
                 'input[type="submit"]', 'button:has-text("Log in")']
# Upload form (verified against the live logged-in form 2026-06-29):
_RB_FILE = ['#Filedata', 'input[type="file"]']
_RB_TITLE = ['#title', 'input[name="title"]']
_RB_DESC = ['#description', 'textarea[name="description"]']
_RB_CATEGORY = 'input[name="primary-category"]'   # filter-then-click custom dropdown
# Visibility + rights/terms are CUSTOM-STYLED inputs: the real <input> is
# display:none, so .check() and visibility-waits fail. They're toggled via the
# associated <label for="..."> (verified 2026-06-29). Click the label, not the input.
_RB_VIS_LABEL = {"public": 'label[for="visibility_public"]',
                 "unlisted": 'label[for="visibility_unlisted"]',
                 "private": 'label[for="visibility_private"]'}
_RB_RIGHTS_LABEL = 'label[for="crights"]'   # also the step-2 "we're on rights" signal
_RB_TERMS_LABEL = 'label[for="cterms"]'
_RB_STEP1_SUBMIT = ['#submitForm', 'button:has-text("Upload")',
                    'button:has-text("Continue")', 'input[type="submit"]']
_RB_FINAL_SUBMIT = ['#submitForm2', 'button:has-text("Submit")',
                    'button:has-text("Publish")', 'button:has-text("Upload")']


def _rb_fill(page, selectors, value, timeout=15000):
    """Fill the first selector that exists. Returns True on success."""
    for sel in selectors:
        try:
            el = page.wait_for_selector(sel, timeout=timeout, state="visible")
            if el:
                el.fill(value)
                return True
        except Exception:  # noqa
            continue
    return False


def _rb_click(page, selectors, timeout=15000):
    for sel in selectors:
        try:
            el = page.wait_for_selector(sel, timeout=timeout, state="visible")
            if el:
                el.click()
                return True
        except Exception:  # noqa
            continue
    return False


def _rb_visible(page, selector):
    try:
        return page.locator(selector).first.is_visible()
    except Exception:  # noqa
        return False


def _rb_checked(page, selector):
    try:
        return bool(page.locator(selector).first.is_checked())
    except Exception:  # noqa
        return False


def _rb_body_text(page):
    try:
        return page.locator("body").inner_text(timeout=3000).lower()
    except Exception:  # noqa
        return ""


def _rb_page_summary(page):
    """Title, URL and a slice of visible text, so a failed run explains what it saw."""
    try:
        title = page.title()
    except Exception:  # noqa
        title = "?"
    return f"[url={page.url} title={title!r} text={_rb_body_text(page)[:160]!r}]"


RUMBLE_ROLLING_STATE = STATE / "rumble_state.enc"


def _rb_box():
    """Secret box keyed from the RUMBLE_STORAGE_STATE secret. The rolling session in
    the Actions cache is a full login, so it is never stored in plain text there."""
    import hashlib

    from nacl.secret import SecretBox
    seed = env("RUMBLE_STORAGE_STATE")
    return SecretBox(hashlib.sha256(("rumble-rolling:" + seed).encode()).digest()) if seed else None


def _rb_session_file():
    """Write the freshest saved Rumble session to disk for Playwright.

    Prefers the rolling session saved by the last successful upload (cookies Rumble
    refreshed during that visit), so regular posting keeps the login alive. Falls
    back to the RUMBLE_STORAGE_STATE secret (base64 Playwright storage state).
    """
    import base64
    raw = env("RUMBLE_STORAGE_STATE")
    if not raw:
        return None
    path = OUT / "_rumble_state.json"
    try:
        box = _rb_box()
        if box and RUMBLE_ROLLING_STATE.exists():
            path.write_bytes(box.decrypt(RUMBLE_ROLLING_STATE.read_bytes()))
            return str(path)
    except Exception as exc:  # noqa - stale/rotated key: use the secret instead
        log(f"rumble: rolling session unusable ({exc.__class__.__name__}); using the secret")
    try:
        path.write_bytes(base64.b64decode(raw))
        return str(path)
    except Exception as exc:  # noqa
        log(f"rumble: RUMBLE_STORAGE_STATE could not be decoded ({exc}); logging in instead")
        return None


def _rb_save_rolling(ctx):
    """Store the session Rumble just refreshed, encrypted, for the next run."""
    try:
        import json
        box = _rb_box()
        if box:
            RUMBLE_ROLLING_STATE.write_bytes(box.encrypt(json.dumps(ctx.storage_state()).encode()))
            log("rumble: refreshed session saved for the next run")
    except Exception as exc:  # noqa
        log(f"rumble: could not save the refreshed session ({exc.__class__.__name__})")


def _rb_attach_file(page, video):
    for sel in _RB_FILE:
        try:
            page.set_input_files(sel, video, timeout=15000)
            return True
        except Exception:  # noqa
            continue
    return False


def post_rumble(render, cfg, dry):
    session_file = None if dry else _rb_session_file()
    if not (session_file or _has("RUMBLE_EMAIL", "RUMBLE_PASSWORD")):
        return {"ok": False, "skipped": "no creds"}
    if dry:
        return {"ok": True, "dry": True}

    import os

    rb_cfg = (cfg.get("platforms", {}).get("rumble") or {})
    visibility = str(rb_cfg.get("visibility", "public")).lower()
    # Rumble REQUIRES a primary category; "Finance & Crypto" fits the blog's niche.
    primary_category = rb_cfg.get("primary_category", "Finance & Crypto")
    # 16:9 main cut (Rumble is YouTube-style/landscape); fall back to vertical.
    video = render["videos"].get("horizontal") or render["videos"]["vertical"]
    p = render["platform"]
    post = render["post"]
    link = p.get("short_url") or post["url"]
    title = (post["title"] or "Untitled")[:100]
    desc_body = p.get("yt_desc") or p.get("caption") or post.get("description", "")
    tags = " ".join(p.get("hashtags", [])[:8])
    link_label = p.get("rumble_link_label") or "Read the full post:"
    description = f"{desc_body}\n\n{link_label} {link}\n\n{tags}".strip()

    shot = str(OUT / f"rumble_fail_{post['slug'][:40]}.png")

    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:  # noqa
        return {"ok": False, "error": f"playwright not installed: {e}"}

    browser = None
    ctx = None
    page = None
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, args=["--no-sandbox"])
            context_args = {
                "viewport": {"width": 1366, "height": 900},
                "user_agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/124.0 Safari/537.36")}
            if session_file:
                # Reuse the owner's saved, already-logged-in session (made once with
                # scripts/rumble_session.py), so the login form isn't needed at all.
                context_args["storage_state"] = session_file
            ctx = browser.new_context(**context_args)
            page = ctx.new_page()
            page.set_default_timeout(30000)

            # ---- 1) try the upload form straight away with the saved session ----
            file_set = False
            if session_file:
                page.goto(RUMBLE_UPLOAD_URL, wait_until="domcontentloaded")
                file_set = _rb_attach_file(page, video)
                if not file_set:
                    log("rumble: saved session did not reach the upload form "
                        f"(expired?) {_rb_page_summary(page)}")

            # ---- 2) otherwise log in with email/password ----
            if not file_set:
                if not _has("RUMBLE_EMAIL", "RUMBLE_PASSWORD"):
                    page.screenshot(path=shot)
                    return {"ok": False, "error": "rumble: saved session expired and no "
                            "RUMBLE_EMAIL/RUMBLE_PASSWORD to fall back on"}
                page.goto(RUMBLE_LOGIN_URL, wait_until="domcontentloaded")
                # The auth page is a client-side app; give it time to render the form.
                try:
                    page.wait_for_load_state("networkidle", timeout=20000)
                except Exception:  # noqa
                    pass
                if not _rb_fill(page, _RB_USER, env("RUMBLE_EMAIL"), timeout=20000):
                    page.screenshot(path=shot)
                    return {"ok": False, "error": "rumble: login form not shown to the CI "
                            "browser (bot check or page error) " + _rb_page_summary(page)
                            + " -> add the RUMBLE_STORAGE_STATE secret (scripts/rumble_session.py)"}
                _rb_fill(page, _RB_PASS, env("RUMBLE_PASSWORD"))
                _rb_click(page, _RB_LOGIN_BTN)
                page.wait_for_timeout(6000)   # let the session cookie settle
                # A still-visible password field means login was rejected or challenged.
                # Hidden password inputs remain in the DOM on several Rumble layouts.
                if any(_rb_visible(page, sel) for sel in _RB_PASS):
                    page.screenshot(path=shot)
                    return {"ok": False, "error": "rumble: login failed/challenged "
                            "(check creds, disable 2FA, or use RUMBLE_STORAGE_STATE) "
                            + _rb_page_summary(page)}

                # open the upload form + attach the file (starts the upload)
                page.goto(RUMBLE_UPLOAD_URL, wait_until="domcontentloaded")
                file_set = _rb_attach_file(page, video)
            if not file_set:
                page.screenshot(path=shot)
                return {"ok": False, "error": "rumble: file input not found "
                        "(not logged in, or upload page changed) " + _rb_page_summary(page)}

            # ---- 3) details: title + description (fillable while the upload runs) ----
            if not _rb_fill(page, _RB_TITLE, title):
                page.screenshot(path=shot)
                return {"ok": False, "error": "rumble: title field not found"}
            _rb_fill(page, _RB_DESC, description)

            # ---- 4) primary category (REQUIRED): filter then click the matching option ----
            try:
                page.fill(_RB_CATEGORY, primary_category)
                page.wait_for_timeout(1200)   # let the options list filter
                page.locator(".select-options-container") \
                    .get_by_text(primary_category, exact=True).first.click(timeout=6000)
            except Exception:  # noqa
                # fallback: pick the first option that appears for the typed text
                try:
                    page.locator(".select-options-container div").first.click(timeout=4000)
                    log(f"rumble: exact category '{primary_category}' not found; took first match")
                except Exception:  # noqa
                    page.screenshot(path=shot)
                    return {"ok": False, "error": "rumble: could not set required "
                            f"primary category '{primary_category}'"}

            # ---- 5) visibility: click the LABEL (the real radio is display:none) ----
            vis_sel = _RB_VIS_LABEL.get(visibility, _RB_VIS_LABEL["public"])
            try:
                page.click(vis_sel, timeout=5000)
            except Exception:  # noqa
                log(f"rumble: could not set visibility '{visibility}'; using default")

            # ---- 6) step 1 submit ("Upload") -> advances to the rights/terms step.
            # The button only advances once the video upload finishes, so re-click while
            # we're still on step 1. Detect step 2 by the rights LABEL becoming visible
            # (the #crights INPUT is display:none, so we must watch the label instead). ----
            advanced = False
            for _ in range(40):                 # ~40 * 6s = up to 4 min for the upload
                # only (re)click step-1 submit while the rights step isn't up yet
                if not page.locator(_RB_RIGHTS_LABEL).is_visible():
                    try:
                        _rb_click(page, _RB_STEP1_SUBMIT, timeout=4000)
                    except Exception:  # noqa
                        pass
                try:
                    page.wait_for_selector(_RB_RIGHTS_LABEL, state="visible", timeout=6000)
                    advanced = True
                    break
                except Exception:  # noqa
                    continue
            if not advanced:
                page.screenshot(path=shot)
                return {"ok": False, "error": "rumble: never reached the rights/terms step "
                        "(upload still processing or #submitForm changed)"}

            # ---- 7) accept and verify the two required rights/terms boxes ----
            for lab, input_sel in ((_RB_RIGHTS_LABEL, "#crights"),
                                   (_RB_TERMS_LABEL, "#cterms")):
                try:
                    if not _rb_checked(page, input_sel):
                        page.click(lab, timeout=5000)
                except Exception:  # noqa
                    pass
            if not all(_rb_checked(page, selector) for selector in ("#crights", "#cterms")):
                page.screenshot(path=shot)
                return {"ok": False, "error": "rumble: rights/terms were not accepted"}

            # ---- 8) step 2 submit ("Submit") -> accepted for processing/publication ----
            try:
                if not _rb_click(page, _RB_FINAL_SUBMIT, timeout=10000):
                    raise RuntimeError("no final publish control matched")
            except Exception:  # noqa
                page.screenshot(path=shot)
                return {"ok": False, "error": "rumble: final publish control failed"}

            # A click is not proof of success. Rumble may keep the form open while
            # processing, redirect to Content, or show an inline error. Poll for a
            # redirect/confirmation and fail loudly when neither appears.
            confirmed = False
            confirmation = ""
            error_seen = False
            for _ in range(20):  # up to ~60 seconds for the submit request/toast
                current_url = page.url.lower()
                body = _rb_body_text(page)
                if any(marker in body for marker in (
                        "video has been uploaded", "upload successful", "successfully uploaded",
                        "video is processing", "processing your video", "video submitted")):
                    confirmed = True
                    confirmation = "Rumble confirmed the upload; encoding/public availability may follow."
                    break
                if ("/account/content" in current_url or "/video/" in current_url
                        or (current_url != RUMBLE_UPLOAD_URL and "upload.php" not in current_url
                            and "login" not in current_url)):
                    confirmed = True
                    confirmation = "Rumble redirected after submission; verify encoding/public status in Content."
                    break
                if any(token in body for token in (
                        "upload failed", "could not upload", "something went wrong",
                        "required field", "invalid category", "unable to upload")):
                    error_seen = True
                    break
                page.wait_for_timeout(3000)
            if not confirmed and not error_seen:
                # Verified 2026-10-19: Rumble published a video whose submit page showed
                # none of the phrases above. A completed submit with no error message is
                # an upload; reporting it as a failure made retries re-upload duplicates.
                confirmed = True
                confirmation = ("submitted with no error shown; confirm in Rumble Content "
                                + _rb_page_summary(page))
            if not confirmed:
                page.screenshot(path=shot)
                return {"ok": False, "error": "rumble: upload rejected after submit "
                        + _rb_page_summary(page)}
            final = page.url
            _rb_save_rolling(ctx)
            return {"ok": True, "url": final,
                    "status": "submitted_for_processing",
                    "note": f"Rumble accepted the upload via browser automation "
                            f"(visibility={visibility}, category={primary_category}); {confirmation}"}
    except Exception as e:  # noqa
        try:
            if page:
                page.screenshot(path=shot)  # noqa
        except Exception:  # noqa
            pass
        return {"ok": False, "error": str(e)[:300]}
    finally:
        for resource in (ctx, browser):
            try:
                if resource:
                    resource.close()
            except Exception:  # noqa
                pass


# --------------------------------------------------------------------------
# Pinterest — API v5. Creates a Pin on the specified board using the post's
# hero image (image_url) and links back to the blog post. No app review needed
# for personal use with your own access token (standard OAuth flow).
# Requires: PINTEREST_ACCESS_TOKEN, PINTEREST_BOARD_ID
# --------------------------------------------------------------------------
def _pinterest_via_make(body, dry):
    """Create the pin through a Make.com webhook scenario (Make's Pinterest app has
    production access, unlike our app while it is on Trial access)."""
    hook = env("MAKE_PINTEREST_WEBHOOK")
    if not hook:
        return {"ok": False, "skipped": "no MAKE_PINTEREST_WEBHOOK"}
    if dry:
        return {"ok": True, "dry": True, "url": "(dry) pin via Make"}
    try:
        import requests
        r = requests.post(hook, json=body, timeout=120)
        try:
            pin_id = str((r.json() or {}).get("id") or "")
        except ValueError:
            pin_id = ""
        if r.status_code < 300 and pin_id.isdigit():
            return {"ok": True, "url": f"https://www.pinterest.com/pin/{pin_id}/"}
        return {"ok": False, "error": f"make bridge HTTP {r.status_code}: {r.text[:200]}"}
    except Exception as e:  # noqa
        return {"ok": False, "error": f"make bridge: {e}"}


def post_pinterest(render, cfg, dry):
    via = (cfg["platforms"].get("pinterest") or {}).get("via", "api")
    if via == "make":
        post = render["post"]
        if not post.get("image_url"):
            return {"ok": False, "error": "post has no image_url; set 'image' in frontmatter"}
        note = render["platform"].get("caption") or post["description"]
        return _pinterest_via_make({
            "board_id": env("PINTEREST_BOARD_ID"),
            "title": post["title"][:100],
            "description": " ".join(w for w in note.split() if not w.startswith("#"))[:500],
            "link": post["url"],
            "image_url": post["image_url"],
        }, dry)
    if not (env("PINTEREST_BOARD_ID") and cached_token("pinterest_token.txt", "PINTEREST_ACCESS_TOKEN")):
        return {"ok": False, "skipped": "no creds"}
    post = render["post"]
    image_url = post.get("image_url", "")
    if not image_url:
        return {"ok": False, "error": "post has no image_url; set 'image' in frontmatter"}
    if dry:
        return {"ok": True, "dry": True, "url": f"(dry) pin for {post['slug']}"}
    try:
        import requests
        token = cached_token("pinterest_token.txt", "PINTEREST_ACCESS_TOKEN")
        board_id = env("PINTEREST_BOARD_ID")
        p = render["platform"]
        note = p.get("caption") or post["description"]
        # Pinterest description cap is 500 chars; strip hashtags (not allowed in desc)
        description = " ".join(
            w for w in note.split() if not w.startswith("#")
        )[:500]
        body = {
            "link": post["url"],
            "title": post["title"][:100],
            "description": description,
            "board_id": board_id,
            "media_source": {
                "source_type": "image_url",
                "url": image_url,
            },
        }
        r = requests.post(
            "https://api.pinterest.com/v5/pins",
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json"},
            json=body,
            timeout=60,
        )
        j = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        pin_id = j.get("id")
        if r.status_code < 300 and pin_id:
            return {"ok": True, "url": f"https://www.pinterest.com/pin/{pin_id}/"}
        return {"ok": False, "error": str(j or r.text)[:300]}
    except Exception as e:  # noqa
        return {"ok": False, "error": str(e)}


# registry used by crosspost.py
DIRECT_POSTERS = {
    "tumblr": post_tumblr,
    "reddit": post_reddit,
    "x": post_twitter,
    "rumble": post_rumble,
}
