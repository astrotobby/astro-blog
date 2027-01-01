[... earlier output omitted: 5238 lines, 239364 characters dropped from the start ...]
                    *_encoder_quality_args(encoder, "preview"),
                    "-f", "null", "-",
                ],
                capture_output=True,
                timeout=12,
                check=False,
            )
            if probe.returncode == 0:
                _VIDEO_ENCODER_CACHE["selected"] = encoder
                log(f"FFmpeg hardware encoder selected after live probe: {encoder}.")
                return encoder
            detail = (probe.stderr or b"").decode("utf-8", errors="replace")[-220:]
            log(f"FFmpeg encoder {encoder} unavailable on this runner; trying the next option. {detail}")
        except Exception as exc:
            log(f"FFmpeg encoder {encoder} probe failed ({type(exc).__name__}); trying the next option.")
    _VIDEO_ENCODER_CACHE["selected"] = "libx264"
    return "libx264"


def _video_encoder_args(profile="final"):
    encoder = _select_video_encoder()
    return _encoder_quality_args(encoder, profile)


def _encode_args(fps):
    return ["-r", str(fps), "-pix_fmt", "yuv420p", "-an",
            *_video_encoder_args("preview")]


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return float(default)
    try:
        return float(raw)
    except ValueError:
        return float(default)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return bool(default)
    return raw not in {"0", "false", "no", "off"}


def _lighting_config(cfg=None) -> dict:
    video_cfg = (cfg or {}).get("video", {}) if isinstance(cfg, dict) else {}
    return {
        "enabled": _env_bool("VIDEO_LIGHTING_ENABLED", bool(video_cfg.get("lighting_enabled", True))),
        "target_luma": _env_float("VIDEO_TARGET_LUMA", float(video_cfg.get("target_luma", 128.0))),
        "max_gamma_lift": _env_float("VIDEO_MAX_GAMMA_LIFT", float(video_cfg.get("max_gamma_lift", 1.38))),
        "max_brightness_lift": _env_float("VIDEO_MAX_BRIGHTNESS_LIFT", float(video_cfg.get("max_brightness_lift", 0.09))),
        "bright_luma_threshold": _env_float("VIDEO_BRIGHT_LUMA_THRESHOLD", float(video_cfg.get("bright_luma_threshold", 155.0))),
    }


def _measure_asset_luma(asset: Path, sample_offset: float = 0.0) -> float | None:
    """Measure mean luma (YAVG, 0-255) on a single downscaled frame of an asset."""
    path = Path(asset)
    if not path.is_file():
        return None
    cmd = ["ffmpeg", "-v", "error"]
    if path.suffix.lower() == ".mp4" and sample_offset > 0:
        cmd += ["-ss", f"{sample_offset:.3f}"]
    cmd += [
        "-i", str(path),
        "-frames:v", "1",
        "-vf", "scale=160:90:flags=area,signalstats,metadata=mode=print:key=lavfi.signalstats.YAVG:file=-",
        "-f", "null", "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
    except Exception:
        return None
    combined = f"{proc.stdout}\n{proc.stderr}"
    match = re.search(r"lavfi\.signalstats\.YAVG=([0-9]+(?:\.[0-9]+)?)", combined)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _adaptive_exposure_filter(mean_luma: float | None, cfg=None) -> str:
    """Return a per-clip FFmpeg eq filter that brightens dark clips without blowing out bright ones."""
    lc = _lighting_config(cfg)
    if not lc["enabled"]:
        return ""
    if mean_luma is None:
        return "eq=brightness=0.030:contrast=1.040:gamma=1.080:saturation=1.050"
    target = max(64.0, min(180.0, lc["target_luma"]))
    bright_threshold = max(target + 10.0, lc["bright_luma_threshold"])
    if mean_luma < target:
        deficit = min(0.75, max(0.0, (target - mean_luma) / target))
        gamma = min(lc["max_gamma_lift"], 1.0 + deficit * 0.58)
        brightness = min(lc["max_brightness_lift"], deficit * 0.11)
        contrast = 1.02 + min(0.05, deficit * 0.06)
        saturation = 1.04 + min(0.06, deficit * 0.08)
        return (f"eq=brightness={brightness:.3f}:contrast={contrast:.3f}:"
                f"gamma={gamma:.3f}:saturation={saturation:.3f}")
    if mean_luma < bright_threshold:
        return "eq=brightness=0.010:contrast=1.030:gamma=1.030:saturation=1.040"
    if mean_luma > 190.0:
        return "eq=brightness=-0.035:contrast=1.000:gamma=0.920:saturation=1.010"
    return "eq=brightness=-0.020:contrast=1.010:gamma=0.950:saturation=1.020"


def build_clip(scene_assets, windows, size, fps, out_path, cfg=None, total_duration=None):
    """Cut a montage whose shots change on the beat of the narration."""
    width, height = size["w"], size["h"]
    if not scene_assets:
        raise RuntimeError("No scene assets were created")
    total_duration = total_duration or windows[-1][1]
    total_frames = int(round(total_duration * fps))
    shots = _plan_shots(scene_assets, windows, fps, cfg or {}, total_frames)

    luma_cache: dict[tuple[str, float], float | None] = {}
    lighting_enabled = _lighting_config(cfg)["enabled"]

    def _shot_exposure(asset_path: Path, sample_offset: float = 0.0) -> str:
        if not lighting_enabled:
            return ""
        cache_key = (str(asset_path), round(sample_offset, 1))
        if cache_key not in luma_cache:
            luma_cache[cache_key] = _measure_asset_luma(asset_path, sample_offset)
        return _adaptive_exposure_filter(luma_cache[cache_key], cfg)

    segment_files = []
    for number, shot in enumerate(shots):
        asset, frames = shot["asset"], shot["frames"]
        seconds = frames / fps
        segment = OUT / f"_shot_{width}x{height}_{number:03d}.mp4"
        if asset.suffix.lower() == ".mp4":
            source_duration = ffprobe_duration(asset)
            cmd = ["ffmpeg", "-y", "-v", "error"]
            sample_offset = 0.0
            if _longform_motion_required():
                source_offset = float(shot.get("source_offset", 0.0))
                if source_duration <= 0 or source_offset + seconds > source_duration + 0.05:
                    raise RuntimeError(
                        f"Real-footage gate: shot {number + 1} would exceed its source clip; "
                        "refusing to loop or replay footage."
                    )
                sample_offset = source_offset
                cmd += ["-ss", f"{source_offset:.3f}", "-i", str(asset)]
            elif shot.get("card"):
                source_offset = float(shot.get("source_offset", 0.0))
                available = max(source_duration - seconds - 0.05, 0.0)
                if available > 0:
                    source_offset = source_offset % available
                    sample_offset = source_offset
                    cmd += ["-ss", f"{source_offset:.3f}", "-i", str(asset)]
                else:
                    cmd += ["-stream_loop", "-1", "-i", str(asset)]
            elif source_duration > seconds + 0.3:
                available = max(source_duration - seconds - 0.1, 0.01)
                offset = (shot["scene"] * 1.618 + shot["shot"] * 2.35) % available
                sample_offset = offset
                cmd += ["-ss", f"{offset:.3f}", "-i", str(asset)]
            else:
                cmd += ["-stream_loop", "-1", "-i", str(asset)]
            exposure = _shot_exposure(asset, sample_offset)
            filter_parts = [f"fps={fps}", _motion_filter(shot["motion"], width, height, seconds)]
            if exposure:
                filter_parts.append(exposure)
            filter_parts.extend(["setsar=1", "format=yuv420p"])
            video_filter = ",".join(filter_parts)
            run(cmd + ["-vf", video_filter, "-frames:v", str(frames), *_encode_args(fps), str(segment)])
        else:
            zoom = ("z='min(1.04+0.0009*on,1.18)'" if shot["shot"] % 2 == 0
                    else "z='max(1.18-0.0009*on,1.04)'")
            exposure = _shot_exposure(asset, 0.0)
            filter_parts = [
                f"scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase",
                f"crop={width * 2}:{height * 2}",
                "setsar=1",
                f"zoompan={zoom}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps}",
            ]
            if exposure:
                filter_parts.append(exposure)
            filter_parts.append("format=yuv420p")
            video_filter = ",".join(filter_parts)
            run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(asset), "-vf", video_filter,
                 "-frames:v", str(frames), *_encode_args(fps), str(segment)])
        segment_files.append(segment)

    concat_list = OUT / f"_concat_{width}x{height}.txt"
    concat_list.write_text("".join(f"file '{seg.resolve().as_posix()}'\n" for seg in segment_files),
                           encoding="utf-8")
    run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(concat_list),
         "-c", "copy", str(out_path)])
    log(f"montage {width}x{height}: {len(shots)} shots over {len(scene_assets)} scenes")
    return out_path


# ---------- 4. Captions, music, and overlays ----------

def _srt_timestamp(seconds: float) -> str:
    milliseconds = max(0, int(round(seconds * 1000)))
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    seconds, milliseconds = divmod(milliseconds, 1_000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{milliseconds:03}"


def sanitize_word_timings(words, duration=None):
    """Coerce ASR/TTS word timings into a strictly ordered, non-degenerate list.

    Whisper legitimately emits zero-length words at VAD segment boundaries and
    occasionally restarts a segment at an earlier timestamp. Those are not
    missing captions, but the strict validator rejects them; repair them here so
    a long-form master is not blocked by one bad token.
    """
    if not isinstance(words, list):
        return []
    cleaned = []
    for item in words:
        if not isinstance(item, dict):
            continue
        label = str(item.get("text") or "").strip()
        if not label:
            continue
        try:
            start = float(item.get("start"))
            end = float(item.get("end"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(start) or not math.isfinite(end):
            continue
        start = max(0.0, start)
        if duration:
            if start >= duration:
                continue
            end = min(end, duration)
        if end <= start:
            end = start + 0.02
        cleaned.append({"text": label, "start": start, "end": end})
    cleaned.sort(key=lambda word: word["start"])
    previous = -1.0
    for word in cleaned:
        if word["start"] < previous:
            word["start"] = previous
        if word["end"] <= word["start"]:
            word["end"] = word["start"] + 0.02
        previous = word["start"]
    return cleaned


def synthesize_word_timings(narration, duration):
    """Last-resort captions: spread narration words across the measured speech.

    Used only when the TTS and ASR word timings are both unusable in a long-form
    render. Proportional pacing keeps a captioned master shippable instead of
    aborting the whole upload; even-paced TTS voices track this closely.
    """
    tokens = re.findall(r"\S+", narration or "")
    try:
        duration = float(duration)
    except (TypeError, ValueError):
        return []
    if not tokens or not math.isfinite(duration) or duration <= 0:
        return []
    weights = [max(1, len(re.sub(r"[^\w'-]", "", token))) for token in tokens]
    total = float(sum(weights))
    cursor = 0.0
    words = []
    for token, weight in zip(tokens, weights):
        span = duration * weight / total
        words.append({"text": token, "start": cursor, "end": cursor + span})
        cursor += span
    return sanitize_word_timings(words, duration)


def word_timings_valid(words, narration):
    """Reject missing, sparse, or malformed word timing before a master can ship."""
    if not isinstance(words, list) or not words:
        return False
    expected = re.findall(r"\b[\w'-]+\b", narration or "")
    if not expected:
        return False
    # ASR can omit punctuation and occasionally merge a token; require broad coverage.
    if len(words) < max(4, int(len(expected) * 0.65)):
        return False
    previous_start = -1.0
    for item in words:
        try:
            label = str(item.get("text") or "").strip()
            start = float(item["start"])
            end = float(item["end"])
        except (AttributeError, KeyError, TypeError, ValueError):
            return False
        if not label or start < 0 or end <= start or start < previous_start:
            return False
        previous_start = start
    return True


def transcribe_words(audio_path):
    """Transcribe the voiceover and return word-level timing data.

    Returns a list of dicts: [{"text": "word", "start": 1.23, "end": 1.45}, ...]
    or None on failure (non-fatal — caller renders without captions).
    """
    # Optional WhisperX forced alignment improves caption timing on supported runtimes.
    # It is deliberately opt-in; any setup/model/alignment failure falls through to
    # the existing lightweight faster-whisper implementation below.
    if env("WHISPERX_ENABLED").lower() in {"1", "true", "yes", "on"}:
        try:
            from video_toolchain import transcribe_with_whisperx

            aligned_words = transcribe_with_whisperx(audio_path)
            if aligned_words:
                aligned_words = sanitize_word_timings(aligned_words)
                if aligned_words:
                    log(f"WhisperX forced alignment: {len(aligned_words)} words")
                    return aligned_words
            log("WhisperX returned no valid word timings; falling back to faster-whisper")
        except Exception as exc:
            log(f"WhisperX unavailable ({exc}); falling back to faster-whisper")

    try:
        from faster_whisper import WhisperModel

        model_name = env("WHISPER_MODEL") or "base"
        import numpy as np

        model = WhisperModel(model_name, device="cpu", compute_type="int8")
        # Decode with the system FFmpeg rather than PyAV so a PyAV/FFmpeg version
        # mismatch can't silently drop the captions.
        pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", str(audio_path), "-f", "s16le",
                              "-ac", "1", "-ar", "16000", "-"], capture_output=True, check=True).stdout
        audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _info = model.transcribe(audio, beam_size=4, vad_filter=True,
                                           word_timestamps=True)
        words = []
        for segment in segments:
            if segment.words:
                for w in segment.words:
                    text = w.word.strip()
                    # Whisper splits "GPT-5.5" / "80%" into "GPT-5" + ".5" / "80" + "%".
                    if words and text and text[0] in ".%," and w.start - words[-1]["end"] < 0.15:
                        words[-1]["text"] += text
                        words[-1]["end"] = float(w.end)
                        continue
                    if text:
                        words.append({
                            "text": text,
                            "start": float(w.start),
                            "end": float(w.end),
                        })
        if words:
            words = sanitize_word_timings(words)
            log(f"word-level transcription: {len(words)} words")
            return words
        log("caption model returned no speech segments; continuing without captions")
    except Exception as exc:
        log(f"caption generation skipped ({exc})")
    return None


def make_captions(audio_path, tag=""):
    """Backwards-compatible: create an SRT from the rendered voice.

    NOTE: the new pipeline uses `transcribe_words` instead for word-by-word
    captions. This function is kept for any legacy callers.
    """
    output = OUT / f"captions{tag}.srt"
    output.unlink(missing_ok=True)
    try:
        from faster_whisper import WhisperModel

        model_name = env("WHISPER_MODEL") or "base"
        model = WhisperModel(model_name, device="cpu", compute_type="int8")
        segments, _info = model.transcribe(str(audio_path), beam_size=4, vad_filter=True)
        rows = []
        for index, segment in enumerate(segments, 1):
            text = " ".join(segment.text.split())
            if text:
                rows.append(f"{index}\n{_srt_timestamp(segment.start)} --> {_srt_timestamp(segment.end)}\n{text}\n")
        if rows:
            output.write_text("\n".join(rows), encoding="utf-8")
            log(f"captions -> {output.name}")
            return output
        log("caption model returned no speech segments; continuing without captions")
    except Exception as exc:
        log(f"caption generation skipped ({exc})")
    return None


def choose_music(script):
    music_dir = ROOT / "assets" / "music"
    tracks = sorted(path for path in music_dir.glob("*")
                    if path.is_file() and path.suffix.lower() in MUSIC_EXTENSIONS)
    if not tracks:
        log("no royalty-free music tracks found; rendering voiceover only")
        return None
    key = f"{script['post'].get('slug', '')}:{dt.date.today().isoformat()}"
    index = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) % len(tracks)
    log(f"music bed -> {tracks[index].name}")
    return tracks[index]


def _source_credits(sources):
    seen, credits = set(), []
    for source in sources:
        source_id = source.get("id")
        if not source_id or source_id in seen:
            continue
        seen.add(source_id)
        provider = source.get("provider", "Stock footage")
        if provider == "sd.cpp-local":
            credits.append("Locally generated image (sd.cpp; no external source)")
            continue
        creator = source.get("creator", "contributor")
        source_url = source.get("source_url") or ("https://www.pexels.com/" if provider == "Pexels" else "https://pixabay.com/")
        if provider in {"Openverse", "Wikimedia Commons", "Wikimedia Commons Video", "NASA Images Video"}:
            is_video = provider in {"Wikimedia Commons Video", "NASA Images Video"}
            title = (source.get("title") or ("Untitled video" if is_video else "Untitled image")).strip()[:120]
            license_id = (source.get("license") or "cc0").lower()
            license_label = source.get("license_version") or ("CC BY" if license_id == "by" else license_id.upper())
            license_url = source.get("license_url") or ""
            creator_url = source.get("creator_url") or ""
            creator_credit = f"{creator} ({creator_url})" if creator_url else creator
            media_label = "video" if is_video else "image"
            provider_label = "Wikimedia Commons" if provider == "Wikimedia Commons Video" else provider
            credits.append(
                f"{provider_label} {media_label}: {title} - {creator_credit}; source: {source_url}; "
                f"license: {license_label} {license_url}".strip()
            )
        else:
            credits.append(f"{provider}: {creator} - {source_url}")
    return credits


def _with_attribution(platform, sources):
    """Preserve provenance and publish required attribution for CC BY adaptations."""
    output = dict(platform)
    output["footage_credits"] = _source_credits(sources)
    required = [
        source for source in sources
        if str(source.get("license") or "").lower() == "by"
        and source.get("provider") in {"Openverse", "Wikimedia Commons", "Wikimedia Commons Video"}
    ]
    if required:
        lines = []
        for source in required:
            title = (source.get("title") or "Untitled image").strip()[:120]
            creator = source.get("creator") or "Unknown creator"
            source_url = source.get("source_url") or ""
            license_label = source.get("license_version") or "CC BY"
            license_url = source.get("license_url") or ""
            lines.append(
                f"- {title} - {creator}; source: {source_url}; "
                f"licence: {license_label} {license_url}".strip()
            )
        description = str(output.get("yt_desc") or "").rstrip()
        has_video = any(source.get("provider") == "Wikimedia Commons Video" for source in required)
        attribution_label = "Video attribution (CC BY):" if has_video else "Image attribution (CC BY):"
        changes = (
            "Changes: trimmed and converted for this video."
            if has_video else "Changes: cropped, resized and animated for this video."
        )
        attribution = attribution_label + "\n" + "\n".join(lines) + "\n" + changes
        output["yt_desc"] = (description + "\n\n" + attribution).strip()
    return output


FONT_DIR = ROOT / "assets" / "fonts"
DEFAULT_GRADE = (
    "eq=brightness=0.03:contrast=1.06:saturation=1.08:gamma=1.08,"
    "unsharp=5:5:0.45:5:5:0.0"
)

_EMPHASIS_WORDS = {
    "AI", "ALERT", "BANNED", "BILLION", "BILLIONS", "BREAKING", "BREAKTHROUGH",
    "CRITICAL", "DANGER", "EXPOSED", "FAST", "FIRST", "FREE", "FUTURE",
    "HIDDEN", "HUGE", "INSTANT", "KEY", "LAWSUIT", "MASSIVE", "MILLION",
    "MILLIONS", "MISTAKE", "NEVER", "NOW", "PROOF", "REAL", "REVEALED",
    "RISK", "SECRET", "SHOCKING", "STOP", "TRILLION", "TRUTH", "URGENT",
    "WARNING", "WHY", "ZERO",
}

_CALLOUT_STOPWORDS = {
    "cinematic", "documentary", "editorial", "footage", "high", "resolution",
    "shot", "scene", "style", "ultra", "detailed", "dramatic", "lighting",
    "volumetric", "photography", "camera", "angle", "close", "wide", "medium",
    "aerial", "view", "with", "from", "into", "over", "that", "this", "their",
    "there", "about", "after", "before", "under", "through", "using", "showing",
    "person", "people", "modern", "realistic", "natural", "professional",
}


def _resolve_video_grade(grade, cfg=None) -> str:
    """Resolve the global finishing grade with env/config override support."""
    env_grade = os.environ.get("VIDEO_GRADE", "").strip()
    if env_grade:
        return env_grade
    video_cfg = (cfg or {}).get("video", {}) if isinstance(cfg, dict) else {}
    cfg_grade = str(video_cfg.get("grade") or "").strip()
    if cfg_grade:
        return cfg_grade
    return str(grade or "").strip() or DEFAULT_GRADE


def _ass_time(seconds: float) -> str:
    centis = max(0, int(round(seconds * 100)))
    hours, centis = divmod(centis, 360000)
    minutes, centis = divmod(centis, 6000)
    secs, centis = divmod(centis, 100)
    return f"{hours}:{minutes:02}:{secs:02}.{centis:02}"


def _ass_clean(text: str) -> str:
    return re.sub(r"[{}\\]", "", text or "").strip()


def _is_emphasis_word(text: str) -> bool:
    token = re.sub(r"^[^A-Za-z0-9$%]+|[^A-Za-z0-9$%]+$", "", text or "")
    if not token:
        return False
    if any(ch.isdigit() for ch in token) or "$" in token or "%" in token:
        return True
    return token.upper() in _EMPHASIS_WORDS


def _format_hook_banner(hook_text: str, max_words: int = 9, max_chars: int = 54) -> str:
    cleaned = _ass_clean(_strip_video_brand_names(hook_text or ""))
    if not cleaned:
        return ""
    words = cleaned.split()
    kept = []
    for word in words:
        candidate = " ".join(kept + [word])
        if len(kept) >= max_words or (kept and len(candidate) > max_chars):
            break
        kept.append(word)
    result = " ".join(kept).strip(" -—|,:;")
    if len(result) > max_chars:
        result = result[:max_chars].rsplit(" ", 1)[0].strip()
    return result.upper()


def _extract_section_callouts(scene_prompts, scene_windows, min_gap_seconds: float = 45.0,
                              max_callouts: int = 6) -> list[tuple[float, float, str]]:
    """Derive concise, spaced top-left section callouts from scene prompts and windows."""
    if not scene_prompts or not scene_windows:
        return []
    callouts = []
    last_start = -min_gap_seconds
    seen_labels = set()
    for prompt, window in zip(scene_prompts, scene_windows):
        try:
            start, end = float(window[0]), float(window[1])
        except (TypeError, ValueError, IndexError):
            continue
        if start < 15.0 or (end - start) < 3.5 or (start - last_start) < min_gap_seconds:
            continue
        raw = prompt.get("prompt", "") if isinstance(prompt, dict) else str(prompt or "")
        # Strip structured prefixes like "[EXPLAIN] " or "SECTION: "
        raw = re.sub(r"^\[[^\]]+\]\s*", "", raw)
        raw = _strip_video_brand_names(raw)
        clause = re.split(r"[,.;:|\n]", raw)[0]
        tokens = []
        for token in re.findall(r"[A-Za-z0-9$%'-]+", clause):
            low = token.lower()
            if len(low) <= 2 and not any(ch.isdigit() for ch in low) and low not in {"ai", "us", "uk"}:
                continue
            if low in _CALLOUT_STOPWORDS:
                continue
            tokens.append(token)
            if len(tokens) >= 3:
                break
        if len(tokens) < 2:
            continue
        label = _ass_clean(" ".join(tokens)).upper()
        if not label or label in seen_labels or len(label) > 28:
            continue
        seen_labels.add(label)
        callouts.append((start, min(end, start + 3.2), label))
        last_start = start
        if len(callouts) >= max_callouts:
            break
    return callouts


def _caption_chunks(words, max_words, max_chars):
    """Group words into 1-3 word punches that break on punctuation and pauses."""
    chunks, current = [], []
    for i, word in enumerate(words):
        current.append(word)
        text_len = len(" ".join(w["text"] for w in current))
        nxt = words[i + 1] if i + 1 < len(words) else None
        pause = nxt is not None and nxt["start"] - word["end"] > 0.35
        punct = word["text"][-1:] in ".,!?;:"
        too_long = nxt is not None and text_len + 1 + len(nxt["text"]) > max_chars
        if len(current) >= max_words or pause or punct or too_long or nxt is None:
            chunks.append(current)
            current = []
    return chunks


def write_ass_captions(words, size, out_path, cfg=None, hook_text=None,
                       scene_prompts=None, scene_windows=None, style_profile=None):
    """Animated retention captions: bold condensed type, backing pill, karaoke + keyword accents, hook & section callouts."""
    width, height = int(size["w"]), int(size["h"])
    vertical = height > width
    video_cfg = (cfg or {}).get("video", {}) if isinstance(cfg, dict) else {}
    font = video_cfg.get("caption_font", "Anton")
    raw_font_size = int(video_cfg.get("caption_size_v" if vertical else "caption_size_h",
                                      114 if vertical else 92))
    # Keep small smoke-test resolutions (e.g. 640x360) legible without clipping.
    font_size = min(raw_font_size, max(28, int(height * 0.14)))
    margin_v = int(video_cfg.get("caption_margin_v" if vertical else "caption_margin_h",
                                 540 if vertical else 108))
    if height < 720 and margin_v > int(height * 0.3):
        margin_v = max(18, int(height * 0.10))
    highlight = video_cfg.get("caption_highlight", "&H0035E1FF")  # ASS BGR: #FFE135 (bright gold)
    keyword_accent = video_cfg.get("caption_keyword_accent", "&H00FFF040")  # ASS BGR: #40F0FF (electric cyan)
    use_box = _env_bool("VIDEO_CAPTION_BOX", bool(video_cfg.get("caption_box", True)))
    outline = 7.0 if vertical else 5.5
    if height < 720:
        outline = max(2.0, round(outline * (height / 1080.0), 1))
    shadow = 4.0 if vertical else 3.5
    box_pad = 20 if vertical else 16
    if height < 720:
        box_pad = max(6, int(box_pad * (height / 1080.0)))
    hook_size = max(22, int(round(font_size * 0.68)))
    hook_margin_v = 170 if vertical else max(20, int(round(height * 0.062)))
    callout_size = max(18, int(round(font_size * 0.46)))
    callout_margin_v = 130 if vertical else max(18, int(round(height * 0.052)))
    callout_margin_l = 54 if vertical else max(24, int(round(width * 0.034)))

    header = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\nPlayResY: {height}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: CapBox,{font},{font_size},&HFF000000,&HFF000000,&H88000000,&H88000000,"
        f"-1,0,0,0,100,100,1,0,3,{box_pad},0,2,64,64,{margin_v},1\n"
        f"Style: Cap,{font},{font_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&HB0000000,"
        f"-1,0,0,0,100,100,1,0,1,{outline},{shadow},2,64,64,{margin_v},1\n"
        f"Style: Hook,{font},{hook_size},&H0035E1FF,&H0035E1FF,&H99000000,&H99000000,"
        f"-1,0,0,0,100,100,1,0,3,{max(8, int(box_pad * 0.85))},0,8,72,72,{hook_margin_v},1\n"
        f"Style: Callout,{font},{callout_size},&H00FFFFFF,&H00FFFFFF,&H99101418,&H99101418,"
        f"-1,0,0,0,100,100,1,0,3,{max(6, int(box_pad * 0.65))},0,7,{callout_margin_l},64,{callout_margin_v},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = []
    clean = [dict(w, text=_ass_clean(w["text"]).upper()) for w in words if _ass_clean(w["text"])]
    max_words = int(video_cfg.get("caption_max_words", 3))
    max_chars = int(video_cfg.get("caption_max_chars_v" if vertical else "caption_max_chars_h",
                                  16 if vertical else 22))
    chunks = _caption_chunks(clean, max_words, max_chars)
    for c_index, chunk in enumerate(chunks):
        next_start = chunks[c_index + 1][0]["start"] if c_index + 1 < len(chunks) else None
        chunk_end = chunk[-1]["end"] + 0.35
        if next_start is not None:
            chunk_end = min(chunk_end, next_start)
        plain_chunk = " ".join(other["text"] for other in chunk)
        for w_index, word in enumerate(chunk):
            start = word["start"] if w_index else chunk[0]["start"]
            end = chunk[w_index + 1]["start"] if w_index + 1 < len(chunk) else chunk_end
            if end <= start:
                continue
            parts = []
            for k, other in enumerate(chunk):
                emph = _is_emphasis_word(other["text"])
                if k == w_index:
                    scale = 118 if emph else 114
                    parts.append(f"{{\\c{highlight}&\\fscx{scale}\\fscy{scale}}}{other['text']}"
                                 f"{{\\c&H00FFFFFF&\\fscx100\\fscy100}}")
                elif emph:
                    parts.append(f"{{\\c{keyword_accent}&}}{other['text']}{{\\c&H00FFFFFF&}}")
                else:
                    parts.append(other["text"])
            pop = "{\\fad(55,35)\\fscx84\\fscy84\\t(0,85,\\fscx100\\fscy100)}" if w_index == 0 else ""
            if use_box:
                lines.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},CapBox,,0,0,0,,"
                             f"{pop}{plain_chunk}")
            lines.append(f"Dialogue: 1,{_ass_time(start)},{_ass_time(end)},Cap,,0,0,0,,"
                         f"{pop}{' '.join(parts)}")

    hook_enabled = _env_bool(
        "VIDEO_HOOK_OVERLAY",
        bool(video_cfg.get("hook_overlay", True)) and video_cfg.get("hook_card") is not False,
    )
    if hook_enabled and hook_text:
        banner = _format_hook_banner(hook_text)
        if banner:
            hook_end = 3.6
            if clean:
                hook_end = min(hook_end, max(1.8, clean[-1]["end"]))
            lines.append(
                f"Dialogue: 2,{_ass_time(0.15)},{_ass_time(hook_end)},Hook,,0,0,0,,"
                f"{{\\fad(160,240)\\fscx92\\fscy92\\t(0,140,\\fscx100\\fscy100)}}{banner}"
            )

    callouts_enabled = _env_bool(
        "VIDEO_SECTION_CALLOUTS",
        bool(video_cfg.get("section_callouts", True)),
    )
    if (callouts_enabled
            and style_profile != "dijitol_nomad_animated_tech_explainer"
            and scene_prompts and scene_windows):
        for c_start, c_end, label in _extract_section_callouts(scene_prompts, scene_windows):
            lines.append(
                f"Dialogue: 2,{_ass_time(c_start)},{_ass_time(c_end)},Callout,,0,0,0,,"
                f"{{\\fad(180,220)}}{{\\c{highlight}&}}▸ {{\\c&H00FFFFFF&}}{label}"
            )

    out_path = Path(out_path)
    out_path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def master_voice(voice_path, tag=""):
    """Broadcast-style voice chain: rumble cut, de-ess, glue compression, -16 LUFS."""
    out = OUT / f"voice_master{tag}.wav"
    chain = ("highpass=f=80,deesser=i=0.35,"
             "acompressor=threshold=-18dB:ratio=3:attack=8:release=160:makeup=2,"
             "equalizer=f=3200:t=q:w=1.2:g=2,"
             "loudnorm=I=-16:TP=-1.5:LRA=9,aresample=48000")
    try:
        run(["ffmpeg", "-y", "-v", "error", "-i", str(voice_path), "-af", chain,
             "-ac", "1", str(out)])
        if out.exists() and out.stat().st_size > 1024:
            return out
    except subprocess.CalledProcessError as exc:
        log(f"voice mastering skipped ({exc})")
    return voice_path


def finalize(video_path, voice_path, word_timings, music, size, out_path, cfg, scene_assets,
             hook_text, total_duration, grade=None, style_profile=None,
             scene_prompts=None, scene_windows=None):
    """Grade the montage, burn animated captions, then mix and master the audio."""
    fps = cfg.get("video", {}).get("fps", 30)
    inputs = ["-i", str(Path(video_path).resolve()), "-i", str(Path(voice_path).resolve())]
    if music:
        inputs += ["-stream_loop", "-1", "-i", str(Path(music).resolve())]

    video_chain = [_resolve_video_grade(grade, cfg)]
    if word_timings:
        ass = write_ass_captions(
            word_timings,
            size,
            OUT / f"captions_{size['w']}x{size['h']}.ass",
            cfg,
            hook_text=hook_text,
            scene_prompts=scene_prompts,
            scene_windows=scene_windows,
            style_profile=style_profile,
        )
        fonts = Path(os.path.relpath(FONT_DIR, OUT)).as_posix()
        video_chain.append(f"subtitles={ass.name}:fontsdir={fonts}")
    if style_profile == "dijitol_nomad_animated_tech_explainer":
        try:
            from digital_nomad_style import build_overlay_filters
            overlays = build_overlay_filters(
                list(scene_prompts or []),
                list(scene_windows or []),
                int(size["w"]),
                int(size["h"]),
                OUT,
                enabled=True,
                max_overlays=8,
            )
            video_chain.extend(overlays)
            log(f"DIJITOL NOMAD animated explainer callouts enabled: {len(overlays) // 4} timed annotations.")
        except Exception as style_error:
            raise RuntimeError(
                f"DIJITOL NOMAD style overlays failed; refusing an inconsistent style render: "
                f"{type(style_error).__name__}: {str(style_error)[:180]}"
            ) from style_error
    filters = [f"[0:v]{','.join(video_chain)},format=yuv420p[vout]"]

    total = f"{total_duration:.3f}"
    if music:
        volume = cfg.get("video", {}).get("music_volume", 0.12)
        fade_out = max(total_duration - 2.5, 0)
        filters += [
            f"[1:a]aresample=48000,apad,atrim=0:{total},asplit=2[vmain][vkey]",
            f"[2:a]aresample=48000,atrim=0:{total},highpass=f=50,"
            f"equalizer=f=3000:t=q:w=1.5:g=-5,volume={volume},"
            f"afade=t=in:d=1.2,afade=t=out:st={fade_out:.3f}:d=2.5[bg]",
            "[bg][vkey]sidechaincompress=threshold=0.02:ratio=6:attack=20:release=400[duck]",
            "[vmain][duck]amix=inputs=2:duration=first:normalize=0,"
            "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]",
        ]
    else:
        filters.append(f"[1:a]aresample=48000,apad,atrim=0:{total},"
                       "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]")

    cmd = ["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", ";".join(filters),
           "-map", "[vout]", "-map", "[aout]",
           # Efficient high-quality 1080p master: slower x264 encoding improves
           # compression at the same visual quality. CRF controls quality while
           # maxrate/bufsize prevent unusually complex scenes bloating the upload.
           *_video_encoder_args("final"), "-maxrate", "12M",
           "-bufsize", "24M", "-profile:v", "high",
           "-pix_fmt", "yuv420p", "-r", str(fps), "-g", str(fps * 2),
           "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
           "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
           "-movflags", "+faststart", "-t", total, str(Path(out_path).resolve())]
    # libass resolves the caption file and font folder relative to OUT.
    run(cmd, cwd=str(OUT))
    return out_path


# ---------- 5. Master variants ----------

def render_variant(name, narration, script, cfg, scene_assets, music):
    tag = "" if name == "vertical" else "_yt"
    render_started = time.monotonic()
    voice, duration, word_timings, provider = make_voice(narration, cfg, tag)
    # VEED Clean Audio is an explicitly enabled, credit-consuming optional pass.
    # It is accepted only when the duration remains aligned with the original Edge
    # TTS word boundaries; otherwise the untouched source narration stays in use.
    try:
        from external_providers import clean_audio_with_veed
        cleaned_voice = clean_audio_with_veed(voice)
        if cleaned_voice:
            cleaned_duration = ffprobe_duration(cleaned_voice)
            if cleaned_duration > 0.25 and abs(cleaned_duration - duration) <= 0.25:
                voice = cleaned_voice
                duration = cleaned_duration
                log("VEED cleaned narration accepted; original Edge TTS word timings retained.")
            else:
                log("VEED audio duration changed or failed validation; preserving original Edge TTS narration.")
    except Exception as exc:
        log(f"VEED audio cleanup skipped ({type(exc).__name__}); preserving original Edge TTS narration.")
    log(f"Narration synthesis completed in {time.monotonic() - render_started:.1f}s ({provider}, {duration:.1f}s speech)")
    tail_seconds = float(cfg["video"].get("tail_seconds", 0.6))
    max_duration = float(cfg["video"].get("max_duration_seconds") or 0)
    if max_duration and duration + tail_seconds > max_duration:
        raise NarrationDurationCapError(duration, tail_seconds, max_duration)
    if cfg["video"].get("captions"):
        if not word_timings_valid(word_timings, narration):
            if word_timings:
                log("TTS word timings failed validation; falling back to audio transcription")
            word_timings = transcribe_words(voice)
        if not word_timings_valid(word_timings, narration):
            word_timings = synthesize_word_timings(narration, duration)
            if word_timings:
                log("caption timings derived from measured speech duration "
                    f"({len(word_timings)} words); ASR timings were unusable")
        if not word_timings_valid(word_timings, narration):
            raise RuntimeError("Word-level caption timing is missing or incomplete; refusing to render an uncaptioned long-form master")
        log(f"Caption timing validated: {len(word_timings)} word boundaries")
    voiced = master_voice(voice, tag)
    total = duration + float(cfg["video"].get("tail_seconds", 0.6))
    size = cfg["video"][name]
    montage = OUT / f"montage_{name}.mp4"
    final_path = OUT / ("video_9x16.mp4" if name == "vertical" else "video_16x9.mp4")
    windows = scene_windows(word_timings, narration, len(scene_assets), total)
    if _longform_motion_required():
        caller_scene_assets = scene_assets
        scene_assets = _replace_unusable_strict_scene_clips(
            scene_assets, script, cfg, name
        )
        scene_assets = _cover_short_strict_scenes_with_distinct_footage(
            scene_assets, windows, script, cfg, name
        )
        # Coverage is selected during rendering, after the caller built its
        # source manifest. Expose it so upload credits and final checks include it.
        for index, ((asset, meta), caller_scene) in enumerate(
            zip(scene_assets, caller_scene_assets)
        ):
            if not isinstance(meta, dict):
                continue
            caller_asset, caller_meta = caller_scene
            replaced_primary = Path(caller_asset) != Path(asset)
            if not meta.get("coverage_sources") and not replaced_primary:
                continue
            if isinstance(caller_meta, dict):
                if caller_meta is not meta:
                    caller_meta.update(meta)
                if isinstance(caller_scene_assets, list) and replaced_primary:
                    caller_scene_assets[index] = (asset, caller_meta)
            elif isinstance(caller_scene_assets, list):
                caller_scene_assets[index] = (asset, meta)
    montage_started = time.monotonic()
    build_clip(scene_assets, windows, size, cfg["video"]["fps"], montage, cfg, total)
    log(f"Montage render completed in {time.monotonic() - montage_started:.1f}s")
    if cfg.get("influencer", {}).get("enabled"):
        # The same on-camera narrator must be present and lip-synced in production.
        # A generic stock montage is not an acceptable silent fallback for this project.
        from influencer import compose
        presented = compose(montage, voiced, word_timings, total, size, cfg["video"]["fps"],
                            cfg, script["post"]["slug"], name,
                            OUT / f"presented_{name}.mp4")
        if presented is None or not Path(presented).is_file() or Path(presented).stat().st_size < 1000:
            raise RuntimeError("Required influencer presenter render did not produce a valid video")
        montage = presented
    captions = word_timings if cfg["video"].get("captions") else None
    final_started = time.monotonic()
    finalize(
        montage, voiced, captions, music, size, final_path, cfg, scene_assets,
        script.get("hook"), total, grade=script.get("grade"),
        style_profile=script.get("style_profile"),
        scene_prompts=script.get("scene_prompts"),
        scene_windows=windows,
    )
    log(f"Final video encode completed in {time.monotonic() - final_started:.1f}s")
    log(f"Total {name} render time: {time.monotonic() - render_started:.1f}s")
    return final_path, total, word_timings, provider


STORY_MAX_SECONDS = 58.0


def make_story_cut(vertical, duration):
    """Instagram/Facebook Stories reject clips over 60s; trim the vertical master
    to 58s with a short picture and sound fade so the cut doesn't end mid-word abruptly."""
    if duration <= STORY_MAX_SECONDS:
        return vertical
    out = OUT / "video_story.mp4"
    fade_start = STORY_MAX_SECONDS - 1.2
    run(["ffmpeg", "-y", "-v", "error", "-i", str(vertical), "-t", f"{STORY_MAX_SECONDS}",
         "-vf", f"fade=t=out:st={fade_start}:d=1.2",
         "-af", f"afade=t=out:st={fade_start}:d=1.2",
         *_video_encoder_args("story"), "-maxrate", "12M",
         "-bufsize", "24M", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
         "-movflags", "+faststart", str(out)])
    log(f"story cut {STORY_MAX_SECONDS:.0f}s -> {out.name}")
    return out


def _with_motion_cards(script, cfg, assets, variant):
    """Swap a few scenes for HyperFrames stat/key-point cards (motion_cards.py)."""
    if not cfg.get("motion_cards", {}).get("enabled"):
        return assets
    try:
        from motion_cards import apply_cards
        return apply_cards(script, cfg, assets, variant)
    except Exception as exc:  # noqa  cards must never break the render
        log(f"motion cards skipped ({exc})")
        return assets


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("script_json")
    args = parser.parse_args()
    cfg = load_config()
    if os.environ.get("BLOG2VIDEO_SHORTFORM_ONLY", "").strip().lower() == "true":
        # The blog-to-video workflow is vertical-only and must not depend on a
        # free GPU presenter session. Other workflows keep the shared defaults.
        cfg["video"]["make_horizontal"] = False
        cfg.setdefault("influencer", {})["enabled"] = False
    script = read_json(args.script_json)

    vertical_assets, vertical_sources = fetch_scene_assets(script, cfg, "vertical")
    vertical_assets = _with_motion_cards(script, cfg, vertical_assets, "vertical")
    music = choose_music(script) if cfg["video"].get("music") else None

    vertical, vertical_duration, _vertical_words, provider = render_variant(
        "vertical", script["narration"], script, cfg, vertical_assets, music)
    vertical_sources = _merge_coverage_sources(vertical_sources, vertical_assets)
    videos = {"vertical": str(vertical), "story": str(make_story_cut(vertical, vertical_duration))}
    asset_sources = {"vertical": vertical_sources}
    youtube_sources = vertical_sources

    if cfg["video"].get("make_horizontal"):
        yt_script = dict(script)
        if "scene_prompts_yt" in script:
            yt_script["scene_prompts"] = script["scene_prompts_yt"]
        yt_script["narration"] = script.get("narration_yt") or script["narration"]
        horizontal_assets, horizontal_sources = fetch_scene_assets(yt_script, cfg, "horizontal")
        horizontal_assets = _with_motion_cards(yt_script, cfg, horizontal_assets, "horizontal")
        horizontal, horizontal_duration, _horizontal_words, _ = render_variant(
            "horizontal", yt_script["narration"], yt_script,
            cfg, horizontal_assets, music)
        horizontal_sources = _merge_coverage_sources(horizontal_sources, horizontal_assets)
        videos["horizontal"] = str(horizontal)
        asset_sources["horizontal"] = horizontal_sources
        youtube_sources = horizontal_sources
    else:
        horizontal_duration = None

    output = {
        "post": script["post"],
        "platform": _with_attribution(script["platform"], youtube_sources),
        "videos": videos,
        "duration": vertical_duration,
        "horizontal_duration": horizontal_duration,
        "assets": asset_sources,
        "voice_provider": provider,
    }
    write_json("render.json", output)
    log(f"Render complete (voice: {provider}).")


if __name__ == "__main__":
    main()
