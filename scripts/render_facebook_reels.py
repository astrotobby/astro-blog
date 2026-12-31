#!/usr/bin/env python3
"""Render Facebook Reels with the canonical owner clone and strict scene/footage matching."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common import load_config
from voice_clone import synthesize, voice_reference_fingerprint
from generate_video import _verify_scene_visual_match


def _sanitize_diagnostic(value):
    """Redact credential material before provider errors enter public Actions logs."""
    if isinstance(value, dict):
        return {key: _sanitize_diagnostic(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize_diagnostic(item) for item in value]
    if not isinstance(value, str):
        return value
    safe = re.sub(
        r"""(?i)([?&](?:key|api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|client[_-]?secret|token|password|secret|sig|signature)=)[^&#\s"'<>]+""",
        r"\1[REDACTED]",
        value,
    )
    safe = re.sub(
        r"""(?i)((?:x-goog-api-key|x-api-key|authorization|api[_-]?key|apikey|client[_-]?secret|access[_-]?token|refresh[_-]?token)\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;]+)""",
        r"\1[REDACTED]",
        safe,
    )
    safe = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer [REDACTED]", safe)
    safe = re.sub(r"\bAIza[0-9A-Za-z_-]{20,}\b", "[REDACTED_GCP_API_KEY]", safe)
    safe = re.sub(r"\bAQ\.[A-Za-z0-9._-]{16,}\b", "[REDACTED_GCP_API_KEY]", safe)
    safe = re.sub(r"\bya29\.[0-9A-Za-z_-]{20,}\b", "[REDACTED_OAUTH_TOKEN]", safe)
    return safe


def run(cmd: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd[:5])}\n{proc.stderr[-1600:]}")
    return proc


def duration_seconds(path: Path) -> float:
    out = run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path)
    ]).stdout.strip()
    return float(out)


def ass_time(value: float) -> str:
    value = max(0.0, float(value))
    hours = int(value // 3600)
    minutes = int((value % 3600) // 60)
    seconds = value % 60
    return f"{hours}:{minutes:02d}:{seconds:05.2f}"


def ass_escape(value: str) -> str:
    return (str(value).replace("\\", r"\\")
            .replace("{", r"\{").replace("}", r"\}")
            .replace("\n", r"\N"))


def wrap_hook(value: str, width: int = 24) -> str:
    """Wrap a short hook into safe mobile-width lines before ASS escaping."""
    clean = " ".join(str(value or "").split())
    if not clean:
        return ""
    return chr(10).join(textwrap.wrap(
        clean, width=width, break_long_words=False, break_on_hyphens=False
    ))


def video_file_options(video: dict) -> list[dict]:
    files = [
        f for f in (video.get("video_files") or [])
        if isinstance(f, dict)
        and "mp4" in str(f.get("file_type") or "").lower()
        and f.get("link")
    ]
    def score(f):
        w, h = int(f.get("width") or 0), int(f.get("height") or 0)
        ratio = w / h if h else 0
        portrait = 1 if 0.48 <= ratio <= 0.78 else 0
        return (portrait, h, w)
    return sorted(files, key=score, reverse=True)


def fetch_pexels_candidates(query: str, api_key: str, per_page: int = 18) -> list[dict]:
    response = requests.get(
        "https://api.pexels.com/videos/search",
        headers={"Authorization": api_key},
        params={"query": query, "per_page": per_page, "orientation": "portrait", "size": "medium"},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    return [v for v in (payload.get("videos") or []) if isinstance(v, dict)]


def download_candidate(url: str, out_path: Path, max_bytes: int = 90_000_000) -> None:
    with requests.get(url, stream=True, timeout=(20, 90)) as response:
        response.raise_for_status()
        length = int(response.headers.get("content-length") or 0)
        if length and length > max_bytes:
            raise RuntimeError("Stock clip exceeds the download size limit.")
        total = 0
        with out_path.open("wb") as output:
            for chunk in response.iter_content(1024 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise RuntimeError("Stock clip exceeded the download size limit.")
                output.write(chunk)
    if not out_path.is_file() or out_path.stat().st_size < 100_000:
        raise RuntimeError("Downloaded stock clip is empty or too small.")


def select_matching_clip(scene: dict, title: str, api_key: str, work_dir: Path, used_ids: set[str]) -> tuple[Path, dict]:
    query = str(scene["query"]).strip()
    beat = str(scene["beat"]).strip()
    candidates = fetch_pexels_candidates(query, api_key)
    failures = []
    checked = 0
    for video in candidates:
        video_id = str(video.get("id") or "")
        if not video_id or video_id in used_ids:
            continue
        for option in video_file_options(video):
            width, height = int(option.get("width") or 0), int(option.get("height") or 0)
            if height < 1280 or width < 650:
                continue
            ratio = width / height
            if not (0.48 <= ratio <= 0.80):
                continue
            checked += 1
            clip_path = work_dir / f"pexels-{video_id}-{checked}.mp4"
            try:
                download_candidate(str(option["link"]), clip_path)
                verdict = _verify_scene_visual_match(
                    clip_path,
                    {"beat": beat, "broll": query},
                    query,
                    title,
                )
                if verdict.get("passed") and verdict.get("status") == "matched":
                    used_ids.add(video_id)
                    return clip_path, {
                        "provider": "pexels",
                        "video_id": video_id,
                        "source_url": video.get("url"),
                        "width": width,
                        "height": height,
                        "query": query,
                        "beat": beat,
                        "visual_match": verdict,
                    }
                failures.append(_sanitize_diagnostic({
                    "video_id": video_id,
                    "score": verdict.get("score"),
                    "observed_subject": verdict.get("observed_subject"),
                    "reason": verdict.get("reason"),
                }))
            except Exception as exc:
                failures.append(_sanitize_diagnostic({
                    "video_id": video_id,
                    "error": f"{type(exc).__name__}: {str(exc)[:180]}",
                }))
            clip_path.unlink(missing_ok=True)
            break
    raise RuntimeError(
        f"No footage passed the narration-to-visual match for '{beat[:120]}'. "
        f"Candidates checked={checked}; rejected={json.dumps(failures[:8], ensure_ascii=False)}"
    )


def render_reel(job: dict, out_dir: Path, cfg: dict, pexels_key: str) -> dict:
    reel_id = str(job["id"])
    target = str(job["target"])
    title = str(job["title"])
    narration = " ".join(str(job["narration"]).split())
    scenes = job["scenes"]
    if len(scenes) < 4:
        raise RuntimeError(f"{reel_id}: at least four narration-matched scenes are required.")
    words = len(narration.split())
    if words < 120 or words > 180:
        raise RuntimeError(f"{reel_id}: narration must be 120–180 words; found {words}.")

    channel = str(job.get("voice_channel") or "astrotobby")
    fingerprint = voice_reference_fingerprint(cfg, channel)
    if not fingerprint:
        raise RuntimeError(f"{reel_id}: shared owner voice fingerprint is missing.")
    wav_path = out_dir / f"{reel_id}-voice.wav"
    result = synthesize(narration, wav_path, cfg, channel=channel)
    if result is None or not Path(result).is_file():
        raise RuntimeError(f"{reel_id}: owner voice-clone synthesis returned no audio.")
    audio_duration = duration_seconds(Path(result))
    if not (55.0 <= audio_duration <= 75.0):
        raise RuntimeError(
            f"{reel_id}: cloned narration duration is {audio_duration:.1f}s; expected 55–75s."
        )

    work_dir = out_dir / f"work-{reel_id}"
    work_dir.mkdir(parents=True, exist_ok=True)
    used_ids: set[str] = set()
    chosen = []
    for idx, scene in enumerate(scenes, 1):
        clip_path, provenance = select_matching_clip(scene, title, pexels_key, work_dir, used_ids)
        chosen.append((clip_path, scene, provenance))

    total_scene_words = sum(max(1, len(str(scene["narration"]).split())) for _, scene, _ in chosen)
    allocations = [audio_duration * max(1, len(str(scene["narration"]).split())) / total_scene_words
                   for _, scene, _ in chosen]
    # Keep every scene visible long enough for a meaningful action; adjust proportionally.
    if min(allocations) < 7.0:
        allocations = [max(7.0, x) for x in allocations]
        scale = audio_duration / sum(allocations)
        allocations = [x * scale for x in allocations]

    segment_paths = []
    cursor = 0.0
    subtitle_events = []
    for idx, ((source, scene, provenance), segment_duration) in enumerate(zip(chosen, allocations), 1):
        segment = work_dir / f"segment-{idx:02d}.mp4"
        run([
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", str(source),
            "-t", f"{segment_duration:.3f}",
            "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30,format=yuv420p",
            "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(segment),
        ], timeout=240)
        segment_paths.append(segment)
        caption = str(scene.get("caption") or scene["narration"]).strip()
        wrapped = r"\N".join(textwrap.wrap(caption, width=27))
        subtitle_events.append(
            f"Dialogue: 0,{ass_time(cursor)},{ass_time(cursor + segment_duration)},Default,,0,0,0,,{ass_escape(wrapped)}"
        )
        cursor += segment_duration

    hook = ass_escape(wrap_hook(str(job.get("hook") or title)))
    ass_path = work_dir / "captions.ass"
    ass_lines = [
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Default,Arial,66,&H00FFFFFF,&H0000D7FF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,4,1,2,72,72,270,1",
        "Style: Hook,Arial,70,&H0000D7FF,&H0000D7FF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,5,2,8,70,70,150,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        f"Dialogue: 1,0:00:00.00,0:00:03.00,Hook,,0,0,0,,{hook}",
        *subtitle_events,
    ]
    ass_path.write_text("\n".join(ass_lines) + "\n", encoding="utf-8")

    concat_path = work_dir / "concat.txt"
    concat_path.write_text("".join(f"file '{p.as_posix()}'\n" for p in segment_paths), encoding="utf-8")
    silent_video = work_dir / "silent.mp4"
    run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_path),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
        "-pix_fmt", "yuv420p", "-r", "30", str(silent_video),
    ], timeout=300)

    final_path = out_dir / f"{reel_id}.mp4"
    run([
        "ffmpeg", "-y", "-i", str(silent_video), "-i", str(result),
        "-vf", f"ass={ass_path.as_posix()}",
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-preset", "medium", "-crf", "19",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
        "-shortest", "-movflags", "+faststart", str(final_path),
    ], timeout=360)

    probe = json.loads(run([
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration:stream=codec_type,width,height",
        "-of", "json", str(final_path)
    ]).stdout)
    video = next(s for s in probe["streams"] if s["codec_type"] == "video")
    final_duration = float(probe["format"]["duration"])
    if (video.get("width"), video.get("height")) != (1080, 1920):
        raise RuntimeError(f"{reel_id}: final output is not 1080x1920.")
    if not (55.0 <= final_duration <= 75.0):
        raise RuntimeError(f"{reel_id}: final reel duration {final_duration:.1f}s is outside 55–75s.")

    digest = hashlib.sha256(final_path.read_bytes()).hexdigest()
    manifest = {
        "id": reel_id,
        "target": target,
        "title": title,
        "caption": str(job["caption"]),
        "voice_provider": "chatterbox",
        "voice_reference_fingerprint": fingerprint,
        "voice_channel_argument": channel,
        "visual_match_required": True,
        "scenes": [p for _, _, p in chosen],
        "duration_seconds": round(final_duration, 2),
        "width": 1080,
        "height": 1920,
        "video_sha256": digest,
        "media_path": str(final_path),
    }
    (out_dir / f"{reel_id}.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    request_path, output_dir = Path(args.request), Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)
    pexels_key = os.environ.get("PEXELS_API_KEY", "").strip()
    if not pexels_key:
        raise RuntimeError("PEXELS_API_KEY is not configured; real moving footage is required.")
    if os.environ.get("AI_GEMS_REQUIRE_SCENE_VISUAL_MATCH", "").lower() != "true":
        raise RuntimeError("AI_GEMS_REQUIRE_SCENE_VISUAL_MATCH must be true.")
    if os.environ.get("REQUIRE_CLONED_VOICE", "").lower() != "true":
        raise RuntimeError("REQUIRE_CLONED_VOICE must be true.")
    request = json.loads(request_path.read_text(encoding="utf-8"))
    cfg = load_config()
    results = []
    for job in request.get("reels", []):
        results.append(render_reel(job, output_dir, cfg, pexels_key))
    if not results:
        raise RuntimeError("No Reel requests were supplied.")
    fingerprints = {r["voice_reference_fingerprint"] for r in results}
    if len(fingerprints) != 1:
        raise RuntimeError("Reels used different owner voice references; refusing release.")
    (output_dir / "batch-manifest.json").write_text(
        json.dumps({"reels": results, "shared_voice_fingerprint": next(iter(fingerprints))},
                   indent=2),
        encoding="utf-8",
    )
    print(json.dumps({
        "rendered": len(results),
        "voice_reference_fingerprint": next(iter(fingerprints)),
        "files": [r["media_path"] for r in results],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
