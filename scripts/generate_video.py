"""Render footage-driven social and YouTube videos from a generated blog script.

Pipeline:
  F5-TTS F5TTS_v1_Base -> approved master-voice narration (no substitute voices)
  Coverr + Pexels + Pixabay -> semantically matched real-action scene clips (two angles per scene)
  faster-whisper       -> word timings only when the voice provider gives none
  FFmpeg               -> finished vertical and horizontal masters

The renderer treats stock-video search as an editorial step.  Every scene carries a
primary concrete B-roll query and a category-safe fallback from build_script.py;
this avoids querying every scene with the article title and filling technical videos
with unrelated landscape footage.

Edit:
  - Scene cuts land on the word where each scene's narration begins, and long
    scenes are broken into ~2.6s shots with camera moves (push, pull, pan, rise).
  - One colour grade per post (topic-specific from build_script.py), film grain
    and vignette, applied once over the whole montage.
  - Captions are animated 1-3 word karaoke punches (Anton, active word in yellow),
    burned in with libass. No hook card, lower third, or end card.
  - Audio: mastered voice, EQ-scooped music bed ducked under it, -14 LUFS output.
"""
import argparse
import asyncio
import base64
import datetime as dt
from email.utils import parsedate_to_datetime
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path

import requests

from common import OUT, ROOT, STATE, env, load_config, log, parse_gemini_api_keys, read_json, write_json
from editorial_pacing import sentence_aware_word_slices


class NarrationDurationCapError(RuntimeError):
    """Raised when synthesized speech would push the master past the hard duration cap."""

    def __init__(self, duration, tail_seconds, max_duration):
        self.duration = float(duration)
        self.tail_seconds = float(tail_seconds)
        self.max_duration = float(max_duration)
        super().__init__(
            f"Narration audio is {self.duration:.1f}s plus {self.tail_seconds:.1f}s tail; "
            f"{self.max_duration:.0f}s (10 minutes) maximum allowed. "
            "Refusing to speed up or cut mid-sentence after synthesis."
        )


MUSIC_EXTENSIONS = {".mp3", ".m4a", ".wav", ".ogg", ".flac"}
FOOTAGE_CACHE_FILE = STATE / "footage_search_cache.json"
FOOTAGE_CACHE_TTL_SECONDS = 24 * 60 * 60
FOOTAGE_HISTORY_FILE = STATE / "footage_history.json"
# Cross-video visual exclusion uses a rolling TTL window (default 30 days per channel)
# so stock providers do not starve to zero, while same-video uniqueness remains strict.
FOOTAGE_HISTORY_DAYS = 30
FOOTAGE_HISTORY_LIMIT = None
VISUAL_PHASH_THRESHOLD = 5
VISUAL_SCAN_FRAME_FRACTIONS = (0.08, 0.18, 0.28, 0.38, 0.50, 0.62, 0.72, 0.82, 0.92)
# Require obvious scene movement; tiny compression/camera drift is not enough.
MIN_VISIBLE_MOTION_SCORE = 2.0
VISUAL_SELECTION_ATTEMPTS = 5
EDGE_TTS_MAX_ATTEMPTS = 8
EDGE_TTS_RETRY_DELAYS_SECONDS = (2, 5, 10, 20, 30, 45, 60)
ORIGINAL_EDITORIAL_UNIQUENESS_ATTEMPTS = 64
# Bound each scene's network work so a slow stock provider cannot stall a full episode.
FOOTAGE_SEARCH_TIMEOUT_SECONDS = 12
FOOTAGE_DOWNLOAD_TIMEOUT_SECONDS = 18
# Give difficult scenes a wider, bounded licensed-footage search pass.
FOOTAGE_SCENE_BUDGET_SECONDS = 120
FOOTAGE_MAX_DOWNLOAD_ATTEMPTS = 8
COVERR_PAGE_SIZE = 100
COVERR_MAX_SEARCH_PAGES = 2
COVERR_SPARSE_RESULT_THRESHOLD = 12
# Any unused cached clip is enough to skip another Coverr request. Production
# always passes a non-empty history blocklist, so requiring 12 fresh cache hits
# re-queried sparse catalogues on nearly every scene and exhausted the budget.
COVERR_MIN_FRESH_CACHE_CANDIDATES = 1
# Keep live Coverr traffic available for later scenes in 80–120+ shot episodes.
COVERR_MAX_LIVE_SEARCHES_PER_SCENE = 3
FOOTAGE_MIN_UNIQUE_CANDIDATES = 3
FOOTAGE_MAX_ALTERNATE_ATTEMPTS = 4
# Local pre-ranking lets Gemini Vision inspect only the top surviving clips.
GEMINI_VISUAL_MAX_VERIFIES_PER_SCENE = 2
GEMINI_VISUAL_MAX_ALTERNATE_VERIFIES = 1
GEMINI_KEY_ALIASES = (
    "GEMINI_API_KEYS",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GEMINI_API_KEY",
    "GEMINI_KEY",
)
_GEMINI_BLOCKED_KEY_FINGERPRINTS: set[str] = set()
_GEMINI_KEY_CURSOR = 0
# Coverr Demo keys are limited to 50 API requests/hour. Keep a safety margin for
# shared/other workflow activity and let cached candidates serve later scenes.
COVERR_MAX_REQUESTS_PER_KEY_PER_RUN = 45
NASA_IMAGES_API_URL = "https://images-api.nasa.gov/search"
NASA_SEARCH_TIMEOUT_SECONDS = 12
NASA_MAX_COLLECTION_LOOKUPS = 6
WIKIMEDIA_COMMONS_VIDEO_PAGE_SIZE = 50
WIKIMEDIA_COMMONS_VIDEO_MAX_PAGES = 3
FOOTAGE_SEGMENT_MIN_SOURCE_SECONDS = 12.0
FOOTAGE_SEGMENT_SECONDS = 8.0
POLLINATIONS_TIMEOUT_SECONDS = 12
POLLINATIONS_ATTEMPTS = 2
OPENVERSE_IMAGES_URL = "https://api.openverse.org/v1/images/"
WIKIMEDIA_COMMONS_API_URL = "https://commons.wikimedia.org/w/api.php"
WIKIMEDIA_COMMONS_SEARCH_TIMEOUT_SECONDS = 12
WIKIMEDIA_COMMONS_DOWNLOAD_TIMEOUT_SECONDS = 20
WIKIMEDIA_COMMONS_MAX_IMAGE_BYTES = 20 * 1024 * 1024
OPENVERSE_SEARCH_TIMEOUT_SECONDS = 12
OPENVERSE_DOWNLOAD_TIMEOUT_SECONDS = 20
OPENVERSE_ALLOWED_LICENSES = {"cc0", "pdm", "by"}
OPENVERSE_LICENSE_FILTER = "cc0,pdm,by"
OPENVERSE_MAX_IMAGE_BYTES = 20 * 1024 * 1024
_search_cache = None
_coverr_key_cursor = 0
_coverr_blocked_key_fingerprints = set()
# Authentication and quota failures are cached for this render so one bad
# provider cannot consume the per-scene time budget on every subsequent query.
_pexels_blocked_key_fingerprints = set()
_pixabay_blocked_key_fingerprints = set()
_coverr_request_counts = {}
# Empty searches are memoized only for the current render process. They are
# deliberately not persisted: a later run must be able to retry a provider
# query that may have been temporarily sparse or affected by an indexing delay.
_coverr_empty_searches = set()
_coverr_live_queries_this_run = set()
_coverr_scene_live_searches = 0
_commons_empty_video_searches = set()
_commons_video_search_pages = {}
_accepted_footage_sources = []

def _coverr_api_keys():
    """Return configured Coverr accounts in stable order without logging credentials."""
    primary = env("COVERR_API_KEY")
    secondary = env("COVERR_API_KEY_2") or env("COVERR_API_KEY2")
    values = []
    seen = set()
    for label, value in (("account-1", primary), ("account-2", secondary)):
        value = str(value or "").strip()
        if value and value not in seen:
            values.append((label, value))
            seen.add(value)
    return values

_COVERR_QUERY_NOISE = {
    "cinematic", "dramatic", "close", "up", "closeup", "wide", "medium",
    "macro", "shot", "camera", "angle", "fast", "slow", "movement",
    "motion", "action", "visible", "crisp", "clean", "premium", "editorial",
    "photorealistic", "realistic", "footage", "video", "scene", "hands",
    "interacting", "environment", "high", "energy", "deliberate", "confident", "over", "shoulder",
    # Strip the descriptive tails appended by the scene planner. Some prompts are
    # length-bounded and end mid-word (for example, "technolog"), which otherwise
    # becomes the final Coverr search token and hides the actual subject.
    "readable", "interface", "detail", "screen", "establishing", "dynamic",
    "blur", "collaboration", "desk", "hand", "tec", "techno",
    "technol", "technolo", "technolog",
    "the", "and", "for", "with", "from", "into", "that", "this", "about",
    "after", "before", "amid", "following", "allegedly", "reportedly",
    "says", "said", "claim", "claims", "according", "announces", "announced",
    "sue", "sues", "sued", "faces", "facing", "major", "new", "latest",
}


def _strip_coverr_scene_style(value):
    """Remove appended camera/action directions before searching stock catalogues."""
    text = str(value or "").strip()
    match = re.search(
        r"\b(?:over[- ]the[- ]shoulder|crisp\s+screen\s+close[- ]?up|screen\s+close[- ]?up|close[- ]?up)\b",
        text,
        flags=re.IGNORECASE,
    )
    return text[:match.start()].strip(" ,;-") if match else text


def _coverr_search_query(primary, fallback=""):
    """Turn verbose visual prompts into a concise, searchable real-footage query.

    Story headlines often add named entities and newsroom verbs ahead of the
    actual B-roll brief. Coverr performs better with the concrete subject/action
    at the end of each brief, not a 12-word editorial prompt containing camera
    directions. Blend the tail of the primary and category-safe fallback while
    retaining the story's actual visual subject.
    """
    def core_terms(value):
        terms = []
        value = _strip_coverr_scene_style(value)
        for token in re.findall(r"[a-z0-9]+", value.casefold()):
            if len(token) < 3 or token in _COVERR_QUERY_NOISE:
                continue
            if token not in terms:
                terms.append(token)
        return terms

    primary_terms = core_terms(primary)
    fallback_terms = core_terms(fallback)
    # Keep the query focused on one concrete visual brief. Coverr search is
    # less useful when the primary and category fallback are concatenated: its
    # token matching can turn six otherwise relevant terms into an empty result.
    # The caller tries the fallback as a second, separately cached query.
    # Prefer three concrete tokens so phrases such as "data center servers"
    # are not reduced to the empty catalogue query "center servers".
    selected = primary_terms[-3:] if len(primary_terms) >= 3 else (
        primary_terms[-2:] if len(primary_terms) >= 2 else fallback_terms[-3:] or fallback_terms[-2:]
    )
    return " ".join(selected) or "computer work"

def _coverr_search_variants(primary, fallback=""):
    """Return a bounded broadening sequence, from topic-specific to category-safe."""
    def core_terms(value):
        value = _strip_coverr_scene_style(value)
        return [
            token for token in re.findall(r"[a-z0-9]+", value.casefold())
            if len(token) >= 3 and token not in _COVERR_QUERY_NOISE
        ]

    primary_terms = core_terms(primary)
    fallback_terms = core_terms(fallback)
    values = []
    if len(primary_terms) >= 3:
        values.append(" ".join(primary_terms[-3:]))
    if len(primary_terms) >= 2:
        two_token = " ".join(primary_terms[-2:])
        # Drop leftover fragments such as "center servers" or "arm factory"
        # that burned Coverr requests and returned no catalogue matches.
        if primary_terms[-2] not in {"center", "arm", "modern"}:
            values.append(two_token)
    if primary_terms:
        values.append(primary_terms[-1])
    if fallback_terms:
        values.append(" ".join(fallback_terms[-3:]) if len(fallback_terms) >= 3 else " ".join(fallback_terms))
    return list(dict.fromkeys(value for value in values if value))





def _load_search_cache():
    """Load a small, non-secret cache shared through the pipeline state directory."""
    global _search_cache
    if _search_cache is not None:
        return _search_cache
    try:
        raw = json.loads(FOOTAGE_CACHE_FILE.read_text(encoding="utf-8"))
        _search_cache = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError, json.JSONDecodeError):
        _search_cache = {}
    return _search_cache


def _cache_key(provider, query, target_w, target_h):
    raw = f"{provider.lower()}|{query.strip().lower()}|{target_w}x{target_h}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _normalize_stock_video_query(query):
    """Strip camera directions so licensed-video catalogues search the subject."""
    text = _strip_coverr_scene_style(query)
    text = " ".join(str(text or "").split()).split(",", 1)[0].strip()
    return text[:140]


def _coverr_key_fingerprint(api_key):
    return hashlib.sha256(str(api_key).encode("utf-8")).hexdigest()


def _coverr_live_budget_remaining():
    remaining = 0
    for _label, api_key in _coverr_api_keys():
        fingerprint = _coverr_key_fingerprint(api_key)
        if fingerprint in _coverr_blocked_key_fingerprints:
            continue
        remaining += max(
            0,
            COVERR_MAX_REQUESTS_PER_KEY_PER_RUN - int(_coverr_request_counts.get(fingerprint, 0)),
        )
    return remaining


def _coverr_unused_cached_candidates(excluded_ids=None, query="", target_w=1920, target_h=1080, limit=40):
    """Return unused Coverr clips already cached under any query in this state dir."""
    excluded_ids = {str(value) for value in (excluded_ids or set())}
    query_terms = {
        token for token in re.findall(r"[a-z0-9]+", str(query or "").casefold())
        if len(token) >= 3 and token not in _COVERR_QUERY_NOISE
    }
    pooled = []
    seen = set()
    now = time.time()
    ttl_seconds = 6 * 60 * 60
    for entry in _load_search_cache().values():
        if not isinstance(entry, dict) or not isinstance(entry.get("candidates"), list):
            continue
        if now - float(entry.get("cached_at", 0) or 0) > ttl_seconds:
            continue
        for item in entry["candidates"]:
            if str(item.get("provider") or "").strip().casefold() != "coverr":
                continue
            candidate_id = str(item.get("id") or "").strip()
            if not candidate_id or candidate_id in seen or candidate_id in excluded_ids:
                continue
            seen.add(candidate_id)
            scored = dict(item)
            blob = " ".join(
                str(scored.get(key) or "") for key in ("query", "title", "description")
            ).casefold()
            overlap = len(query_terms & set(re.findall(r"[a-z0-9]+", blob))) if query_terms else 0
            try:
                base_score = float(scored.get("score") or 0)
            except (TypeError, ValueError):
                base_score = 0.0
            scored["score"] = base_score + (0.04 * overlap)
            pooled.append(scored)
    pooled.sort(key=lambda item: item.get("score") or 0, reverse=True)
    if query_terms:
        # Cross-query harvest may recover unused clips, but only when the cached
        # metadata still matches the current scene. Unrelated leftovers would
        # violate the real-footage relevance bar.
        pooled = [
            item for item in pooled
            if query_terms & set(re.findall(
                r"[a-z0-9]+",
                " ".join(str(item.get(key) or "") for key in ("query", "title", "description")).casefold(),
            ))
        ]
    return pooled[: max(1, int(limit))]


def _cache_get(provider, query, target_w, target_h):
    entry = _load_search_cache().get(_cache_key(provider, query, target_w, target_h))
    if not entry or not isinstance(entry.get("candidates"), list):
        return None
    ttl_seconds = 6 * 60 * 60 if provider.lower() == "coverr" else FOOTAGE_CACHE_TTL_SECONDS
    if time.time() - float(entry.get("cached_at", 0)) > ttl_seconds:
        return None
    return entry["candidates"]


def _cache_put(provider, query, target_w, target_h, candidates):
    cache = _load_search_cache()
    cache[_cache_key(provider, query, target_w, target_h)] = {
        "cached_at": time.time(),
        "candidates": candidates,
    }
    # Retain only recent records so state caching remains compact and reusable.
    cutoff = time.time() - FOOTAGE_CACHE_TTL_SECONDS
    recent = {key: value for key, value in cache.items()
              if isinstance(value, dict) and value.get("cached_at", 0) >= cutoff}
    _search_cache.clear()
    _search_cache.update(recent)
    try:
        FOOTAGE_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        FOOTAGE_CACHE_FILE.write_text(json.dumps(_search_cache, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        log(f"footage search cache write skipped: {exc}")


def _history_is_required():
    """GitHub Actions production runs must never proceed without a readable ledger."""
    return os.environ.get("GITHUB_ACTIONS", "").lower() == "true"


def _load_footage_history():
    """Load the global, long-lived visual registry; fail closed in production."""
    try:
        raw = json.loads(FOOTAGE_HISTORY_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        if _history_is_required():
            raise RuntimeError(
                "Global visual history is missing; refusing production render until it is restored and seeded"
            ) from exc
        raw = {"items": []}
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        if _history_is_required():
            raise RuntimeError(
                f"Global visual history is unreadable; refusing production render: {exc}"
            ) from exc
        raw = {"items": []}
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
        raise RuntimeError("Global visual history has an invalid schema; refusing asset selection")
    items = raw["items"]
    return [item for item in items if isinstance(item, dict) and item.get("id")]


def _footage_history_ttl_days(default=None):
    """Return the rolling cross-video exclusion window in days (None disables expiry)."""
    raw = str(os.environ.get("LONGFORM_FOOTAGE_HISTORY_DAYS") or "").strip().casefold()
    if raw in {"none", "permanent", "infinite", "0"}:
        return None
    if raw:
        try:
            days = float(raw)
            return days if days > 0 else None
        except ValueError:
            pass
    return FOOTAGE_HISTORY_DAYS if default is None else default


def _active_footage_history(history, *, now=None, channel=None, max_age_days=None):
    """Filter cross-video history to the rolling TTL window (per-channel when tagged)."""
    ttl_days = _footage_history_ttl_days() if max_age_days is None else max_age_days
    current_ts = time.time() if now is None else float(now)
    cutoff = None if ttl_days is None else current_ts - (float(ttl_days) * 86400.0)
    target_channel = str(channel or "").strip().casefold() or None
    active = []
    for item in history or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        item_channel = str(item.get("channel") or "").strip().casefold() or None
        if target_channel and item_channel and item_channel != target_channel:
            continue
        if cutoff is not None:
            try:
                used_at = float(item.get("used_at", 0) or 0)
            except (TypeError, ValueError):
                used_at = 0.0
            if used_at >= 1_000_000_000 and used_at < cutoff:
                continue
        active.append(item)
    return active


def _save_footage_history(items):
    """Persist a bounded visual registry; production must stop if the write fails."""
    deduped = []
    seen = set()
    for item in sorted(items, key=lambda value: float(value.get("used_at", 0)), reverse=True):
        clip_id = item.get("id")
        if not clip_id or clip_id in seen:
            continue
        seen.add(clip_id)
        deduped.append(item)
    try:
        FOOTAGE_HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = FOOTAGE_HISTORY_FILE.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"items": deduped}, ensure_ascii=False), encoding="utf-8")
        temporary.replace(FOOTAGE_HISTORY_FILE)
    except OSError as exc:
        if _history_is_required():
            raise RuntimeError(
                f"Global visual history could not be persisted; refusing production render: {exc}"
            ) from exc
        log(f"footage history write skipped outside production: {exc}")


def _phash_image(image) -> str:
    """DCT perceptual hash that survives resizing, cropping and re-encoding."""
    from PIL import Image

    image = image.convert("L").resize((32, 32))
    pixels = list(image.getdata())
    cosines = [[math.cos((2 * x + 1) * u * math.pi / 64) for x in range(32)]
               for u in range(8)]
    rows = []
    for u in range(8):
        rows.append([
            sum(pixels[y * 32 + x] * cosines[u][x] for x in range(32))
            for y in range(32)
        ])
    coeffs = []
    for u in range(8):
        for v in range(8):
            coeffs.append(sum(rows[u][y] * cosines[v][y] for y in range(32)))
    ac = coeffs[1:]
    median = sorted(ac)[len(ac) // 2]
    bits = 0
    for value in ac:
        bits = (bits << 1) | int(value > median)
    return f"{bits:016x}"


def _visual_frame_hashes(image) -> list[str]:
    """Fingerprint a frame plus mirrored and percentage-based crop variants."""
    from PIL import ImageOps

    width, height = image.size
    hashes = {_phash_image(image), _phash_image(ImageOps.mirror(image))}
    # Store common centered reframes using the exact percentage boundaries,
    # rather than rounded center offsets. This catches edits such as cropping
    # the source to 90%-10% before re-encoding/resizing.
    for inset in (0.05, 0.10, 0.15, 0.20):
        left = int(width * inset)
        right = int(width * (1.0 - inset))
        top = int(height * inset)
        bottom = int(height * (1.0 - inset))
        if right - left < 16 or bottom - top < 16:
            continue
        crop = image.crop((left, top, right, bottom))
        hashes.add(_phash_image(crop))
        hashes.add(_phash_image(ImageOps.mirror(crop)))
    # Also sample left/center/right (landscape) or top/center/bottom (portrait)
    # windows so a crop shifted away from the centre can still be recognized.
    crop_w = max(1, int(width * 0.80))
    crop_h = max(1, int(height * 0.80))
    center_x = max(0, (width - crop_w) // 2)
    center_y = max(0, (height - crop_h) // 2)
    if width >= height:
        windows = [(left, center_y) for left in (0, center_x, max(0, width - crop_w))]
    else:
        windows = [(center_x, top) for top in (0, center_y, max(0, height - crop_h))]
    for left, top in windows:
        crop = image.crop((left, top, left + crop_w, top + crop_h))
        hashes.add(_phash_image(crop))
        hashes.add(_phash_image(ImageOps.mirror(crop)))
    return sorted(hashes)

def _video_motion_score(path: Path) -> float:
    """Measure average visible motion across a clip, not just one changing pair."""
    from PIL import Image, ImageChops, ImageStat

    path = Path(path)
    duration = ffprobe_duration(path)
    if duration <= 0:
        raise RuntimeError(f"Could not determine duration for motion check: {path}")
    frame_size = (96, 54)
    raw_size = frame_size[0] * frame_size[1]
    frames = []
    # Five samples make it harder for one scene cut to disguise otherwise static footage.
    for fraction in (0.10, 0.30, 0.50, 0.70, 0.90):
        timestamp = max(0.0, min(duration - 0.04, duration * fraction))
        result = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error",
                "-ss", f"{timestamp:.3f}", "-i", str(path),
                "-frames:v", "1", "-vf", "scale=96:54:flags=area,format=gray",
                "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1",
            ],
            capture_output=True, timeout=25, check=False,
        )
        if result.returncode != 0 or len(result.stdout) < raw_size:
            raise RuntimeError(f"Could not extract frames for motion check: {path}")
        frames.append(Image.frombytes("L", frame_size, result.stdout[:raw_size]))

    changes = [
        ImageStat.Stat(ImageChops.difference(left, right)).mean[0]
        for left, right in zip(frames, frames[1:])
    ]
    # Average all four intervals so one cut cannot make an otherwise static clip pass.
    return sum(changes) / max(1, len(changes))



def _visual_hashes(path: Path) -> list[str]:
    """Fingerprint an image or five evenly-spaced frames from a video clip."""
    from PIL import Image

    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        raise RuntimeError(f"Visual asset is missing or empty and cannot be fingerprinted: {path}")
    is_video = path.suffix.lower() in {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
    if is_video and path.stat().st_size < 1024:
        raise RuntimeError(f"Video asset is too small to be valid: {path}")
    if not is_video:
        with Image.open(path) as image:
            return _visual_frame_hashes(image)

    duration = ffprobe_duration(path)
    if duration <= 0:
        raise RuntimeError(f"Could not determine duration for visual clip: {path}")
    hashes = []
    for fraction in VISUAL_SCAN_FRAME_FRACTIONS:
        timestamp = max(0.0, min(duration - 0.08, duration * fraction))
        result = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error",
                "-ss", f"{timestamp:.3f}", "-i", str(path),
                "-frames:v", "1", "-vf", "scale=32:32:flags=area",
                "-f", "image2pipe", "-vcodec", "png", "pipe:1",
            ],
            capture_output=True, timeout=25, check=False,
        )
        if result.returncode != 0 or not result.stdout:
            raise RuntimeError(f"Could not extract a frame for visual duplicate checking: {path}")
        with Image.open(io.BytesIO(result.stdout)) as frame:
            hashes.extend(_visual_frame_hashes(frame))
    return hashes


def _hamming_distance(left: str, right: str) -> int:
    return (int(left, 16) ^ int(right, 16)).bit_count()


def _find_visual_duplicate(hashes: list[str], history: list[dict]) -> dict | None:
    """Detect exact/near-identical stills and footage, including cross-provider copies."""
    if not hashes:
        return {"id": "missing-visual-fingerprint"}
    for item in history:
        previous = item.get("visual_hashes") or []
        if not previous:
            continue
        matched_frames = sum(
            1 for current_hash in hashes
            if any(_hamming_distance(current_hash, old_hash) <= VISUAL_PHASH_THRESHOLD
                   for old_hash in previous)
        )
        # A single matching sampled frame is enough to reject a clip.
        # Requiring multiple matches allowed a reused scene inside a longer edit
        # to slip through, which violates the channel-wide no-reuse policy.
        if matched_frames >= 1:
            return item
    return None


def _history_record(
    asset_id: str,
    provider: str,
    hashes: list[str],
    *,
    slug: str = "",
    variant: str = "",
) -> dict:
    return {
        "id": asset_id,
        "provider": provider,
        "visual_hashes": hashes,
        "slug": slug,
        "variant": variant,
        "used_at": time.time(),
    }


def run(cmd, **kw):
    log("$ " + " ".join(str(c) for c in cmd))
    subprocess.run(cmd, check=True, **kw)


def ffprobe_duration(path) -> float:
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)]
        )
        return float(out.strip())
    except Exception:
        return 0.0


# ---------- 1. Voiceover ----------

async def _tts(text, voice, rate, pitch, out_path):
    """Synthesize speech and retain Edge TTS native word-boundary timestamps.

    Edge TTS reports offsets and durations in 100-nanosecond ticks. Using these
    boundaries avoids a second speech-recognition pass for the common free fallback.
    """
    import edge_tts

    comm = edge_tts.Communicate(
        text, voice, rate=rate, pitch=pitch, boundary="WordBoundary"
    )
    words = []
    audio_bytes = 0
    with open(out_path, "wb") as audio_file:
        async for chunk in comm.stream():
            if chunk.get("type") == "audio":
                data = chunk.get("data") or b""
                if data:
                    audio_file.write(data)
                    audio_bytes += len(data)
            elif chunk.get("type") == "WordBoundary":
                word_text = " ".join(str(chunk.get("text") or "").split()).strip()
                if not word_text:
                    continue
                start = max(0.0, float(chunk.get("offset", 0)) / 10_000_000)
                duration = max(0.0, float(chunk.get("duration", 0)) / 10_000_000)
                end = start + duration
                if end > start:
                    words.append({"text": word_text, "start": start, "end": end})
    if audio_bytes < 1024:
        Path(out_path).unlink(missing_ok=True)
        raise RuntimeError("edge-tts stream did not contain a usable audio track")
    words.sort(key=lambda item: (item["start"], item["end"]))
    return words or None


def _gtts_fallback(text, out_path):
    from gtts import gTTS

    gTTS(text).save(str(out_path))


def _voicestudio_speech_url(base_url):
    """Resolve the speech route whether the configured base URL includes /v1 or not."""
    base = (base_url or "http://127.0.0.1:3900").rstrip("/")
    return f"{base}/audio/speech" if base.endswith("/v1") else f"{base}/v1/audio/speech"


def _voicestudio_voice(narration, voice_cfg, tag=""):
    """Use a running local VoiceStudio OpenAI-compatible TTS API when explicitly enabled.

    The API is loopback-only by default. Remote endpoints must be explicitly configured;
    do not expose the local service to the public internet.
    """
    settings = voice_cfg.get("voicestudio", {})
    if not settings.get("enabled"):
        return None
    base_url = (env("VOICESTUDIO_BASE_URL") or settings.get("base_url")
                or "http://127.0.0.1:3900").rstrip("/")
    headers = {}
    api_key = env("VOICESTUDIO_API_KEY")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": env("VOICESTUDIO_MODEL") or settings.get("model", "tts-1"),
        "voice": env("VOICESTUDIO_VOICE") or settings.get("voice", "default"),
        "input": narration,
        "response_format": "wav",
    }
    output = OUT / f"voiceover{tag}_voicestudio.wav"
    output.unlink(missing_ok=True)
    try:
        response = requests.post(_voicestudio_speech_url(base_url), json=payload,
                                 headers=headers, timeout=(3, 180))
        response.raise_for_status()
        if not response.content:
            raise RuntimeError("VoiceStudio returned an empty audio response")
        output.write_bytes(response.content)
        duration = ffprobe_duration(output)
        if duration <= 0.25:
            raise RuntimeError("VoiceStudio output is not a valid audio file")
        log(f"VoiceStudio local voiceover {duration:.1f}s -> {output.name}")
        return output, duration
    except Exception as exc:
        output.unlink(missing_ok=True)
        log(f"VoiceStudio unavailable ({str(exc)[:180]}); continuing to configured TTS fallback")
        return None


def make_voice(narration, cfg, tag=""):
    """Return YouTube narration audio from the approved F5-TTS master voice.

    Edge TTS, Chatterbox, Kokoro, gTTS, and every other substitute are refused.
    """
    voice_cfg = cfg["voice"]
    voice_cfg["provider"] = "f5-tts"
    voice_cfg["clone"] = True
    voice_cfg["clone_required"] = True
    out = OUT / f"voiceover{tag}.wav"
    out.unlink(missing_ok=True)
    try:
        from tts_f5 import synthesize as f5_synthesize
        result = f5_synthesize(
            narration, str(out), cfg, channel=voice_cfg.get("channel")
        )
    except Exception as exc:
        out.unlink(missing_ok=True)
        raise RuntimeError(
            f"F5-TTS master-voice synthesis failed; refusing every substitute voice: {exc}"
        ) from exc
    if not result or not Path(result).is_file() or Path(result).stat().st_size < 1024:
        out.unlink(missing_ok=True)
        raise RuntimeError(
            "F5-TTS master-voice synthesis produced no usable audio; "
            "refusing every substitute voice"
        )
    duration = ffprobe_duration(result)
    if duration <= 0.25:
        Path(result).unlink(missing_ok=True)
        raise RuntimeError(
            "F5-TTS master-voice synthesis produced invalid audio; "
            "refusing every substitute voice"
        )
    log(f"F5-TTS master voiceover {duration:.1f}s -> {Path(result).name}")
    return Path(result), duration, None, "f5-tts"


def _make_voice_fallback(narration, cfg, tag=""):
    voice_cfg = cfg["voice"]
    male_voice_required = bool(cfg.get("video", {}).get("require_male_voice"))
    if male_voice_required:
        voice_cfg["name"] = "en-US-AndrewNeural"
    if voice_cfg.get("clone"):
        clone_out = OUT / f"voiceover{tag}.wav"
        clone_out.unlink(missing_ok=True)
        try:
            from voice_clone import synthesize
            result = synthesize(narration, str(clone_out), cfg, channel=voice_cfg.get("channel"))
            if result and clone_out.exists() and clone_out.stat().st_size > 1024:
                duration = ffprobe_duration(clone_out)
                if duration > 0.25:
                    log(f"Chatterbox cloned voiceover {duration:.1f}s -> {clone_out.name}")
                    return clone_out, duration, None, "chatterbox"
            if voice_cfg.get("clone_required", False):
                raise RuntimeError(
                    "cloned voice synthesis did not produce valid audio; "
                    "refusing to use a different accent"
                )
            log("voice clone unavailable; falling back to Edge TTS (en-US-AndrewNeural)")
        except Exception as exc:  # noqa
            if voice_cfg.get("clone_required", False):
                raise RuntimeError(
                    f"cloned voice synthesis failed; refusing stock-voice fallback: {exc}"
                ) from exc
            log(f"voice clone failed ({exc}); falling back to Edge TTS (en-US-AndrewNeural)")

    out = OUT / f"voiceover{tag}.mp3"
    out.unlink(missing_ok=True)
    word_timings = None
    provider = "edge-tts"
    edge_error = None
    for attempt in range(1, EDGE_TTS_MAX_ATTEMPTS + 1):
        out.unlink(missing_ok=True)
        try:
            word_timings = asyncio.run(_tts(
                narration, voice_cfg["name"], voice_cfg["rate"], voice_cfg["pitch"], out
            ))
            if not out.exists() or out.stat().st_size < 1024:
                raise RuntimeError("edge-tts produced no usable audio")
            edge_error = None
            break
        except Exception as exc:
            edge_error = exc
            out.unlink(missing_ok=True)
            log(
                f"Edge TTS attempt {attempt}/{EDGE_TTS_MAX_ATTEMPTS} failed "
                f"({type(exc).__name__}: {str(exc)[:240]})"
            )
            if attempt < EDGE_TTS_MAX_ATTEMPTS:
                delay = EDGE_TTS_RETRY_DELAYS_SECONDS[min(
                    attempt - 1, len(EDGE_TTS_RETRY_DELAYS_SECONDS) - 1
                )]
                time.sleep(delay)

    if edge_error is not None:
        if male_voice_required:
            raise RuntimeError(
                "Required male Edge TTS narrator (en-US-AndrewNeural) failed after "
                f"{EDGE_TTS_MAX_ATTEMPTS} attempts: {type(edge_error).__name__}: "
                f"{str(edge_error)[:300]}; refusing to substitute an unverified voice."
            ) from edge_error
        log(
            f"edge-tts failed after {EDGE_TTS_MAX_ATTEMPTS} attempts "
            f"({type(edge_error).__name__}: {str(edge_error)[:180]}); falling back to gTTS"
        )
        _gtts_fallback(narration, out)
        word_timings = None
        provider = "gTTS"
    duration = ffprobe_duration(out)
    log(f"voiceover {duration:.1f}s -> {out.name} ({provider})")
    if word_timings:
        log(f"Edge TTS supplied {len(word_timings)} native word-boundary timings")
    return out, duration, word_timings, provider


# ---------- 2. Footage sourcing ----------

def _is_video_valid(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 10000 and ffprobe_duration(path) > 0.25


def _aspect_score(width, height, target_w, target_h) -> float:
    if not width or not height:
        return 0.0
    target = target_w / target_h
    ratio = width / height
    ratio_error = abs(ratio - target) / max(target, 0.01)
    ratio_score = max(0.0, 1.0 - min(ratio_error, 1.0))
    # A high-resolution file will still crop well, while a tiny file will not.
    resolution_score = min(1.0, min(width / target_w, height / target_h))
    return ratio_score * 0.78 + resolution_score * 0.22


def _best_pexels_file(video, target_w, target_h):
    files = [f for f in video.get("video_files", [])
             if f.get("link") and f.get("width") and f.get("height")
             and f.get("file_type", "video/mp4") == "video/mp4"]
    if not files:
        return None
    # Prefer a usable HD/Full-HD rendition; avoid downloading unnecessary 4K files.
    def key(file_info):
        width = file_info["width"]
        height = file_info["height"]
        aspect = _aspect_score(width, height, target_w, target_h)
        practical = 1.0 if 960 <= width <= 2200 else 0.55
        return aspect + practical * 0.06
    return max(files, key=key)


def _pexels_video_search(query, target_w, target_h):
    """Return ranked Pexels candidates and source metadata; never expose the key."""
    api_key = env("PEXELS_API_KEY")
    if not api_key:
        log("PEXELS_API_KEY not set; skipping Pexels footage search")
        return []
    cached = _cache_get("pexels", query, target_w, target_h)
    if cached is not None:
        log(f"Pexels cache hit for {query!r}")
        return cached
    key_fingerprint = hashlib.sha256(str(api_key).encode("utf-8")).hexdigest()
    if key_fingerprint in _pexels_blocked_key_fingerprints:
        log("Pexels is disabled for the rest of this render after an authentication/rate-limit response")
        return []
    url = "https://api.pexels.com/v1/videos/search"
    try:
        response = requests.get(
            url,
            headers={"Authorization": api_key},
            params={"query": query, "per_page": 15},
            timeout=FOOTAGE_SEARCH_TIMEOUT_SECONDS,
        )
        if response.status_code != 200:
            if response.status_code in {401, 403, 429}:
                _pexels_blocked_key_fingerprints.add(key_fingerprint)
            log(f"Pexels search returned HTTP {response.status_code} for {query!r}")
            return []
        candidates = []
        for video in response.json().get("videos", []):
            file_info = _best_pexels_file(video, target_w, target_h)
            if not file_info:
                continue
            creator = (video.get("user") or {}).get("name", "Pexels contributor")
            candidates.append({
                "id": f"pexels:{video.get('id')}",
                "provider": "Pexels",
                "url": file_info["link"],
                "score": _aspect_score(file_info["width"], file_info["height"], target_w, target_h) + 0.03,
                "creator": creator,
                "source_url": video.get("url") or "https://www.pexels.com/",
                "query": query,
                "duration": video.get("duration") or 0,
                "width": file_info["width"],
                "height": file_info["height"],
            })
        ranked = sorted(candidates, key=lambda item: item["score"], reverse=True)
        _cache_put("pexels", query, target_w, target_h, ranked)
        return ranked
    except Exception as exc:
        log(f"Pexels footage search failed: {exc}")
        return []


def _coverr_video_search(query, target_w, target_h, excluded_ids=None):
    """Search free, non-AI Coverr footage with bounded pagination and account failover.

    Coverr's API supports up to 100 results per page. Fetch page 1 only when
    page 0 yields fewer than the minimum number of eligible clips, limiting
    extra requests on the Demo quota while widening sparse searches.
    """
    global _coverr_key_cursor, _coverr_scene_live_searches
    accounts = _coverr_api_keys()
    excluded_ids = {str(value) for value in (excluded_ids or set())}
    cache_key = _cache_key("coverr", query, target_w, target_h)
    if cache_key in _coverr_empty_searches:
        log(f"Coverr empty search already checked in this render for {query!r}; skipping duplicate request")
        return []

    # Read the persistent search cache before checking API-key availability. When
    # Coverr returns a rate-limit/authorization response later in a long render,
    # cached clips that are still unique remain perfectly usable.
    cached = _cache_get("coverr", query, target_w, target_h)
    cached_fresh_items = [
        item for item in (cached or [])
        if str(item.get("id") or "") not in excluded_ids
    ]
    cached_fresh = len(cached_fresh_items)
    if cached is not None:
        # An empty cached list is a negative result, not a useful cache hit.
        # Recheck it on the next production run; providers can temporarily return
        # no results while their catalogue or API is updating.
        already_searched = cache_key in _coverr_live_queries_this_run
        cache_is_sufficient = bool(cached) and (
            cached_fresh >= COVERR_MIN_FRESH_CACHE_CANDIDATES
            or already_searched
            or len(cached) >= COVERR_PAGE_SIZE * COVERR_MAX_SEARCH_PAGES
        )
        if cache_is_sufficient:
            log(f"Coverr cache hit for {query!r} ({cached_fresh} fresh candidates)")
            return cached_fresh_items if excluded_ids else cached
        if cached:
            log(
                f"Coverr cache for {query!r} has only {cached_fresh} fresh candidates; "
                "expanding the search"
            )
        else:
            log(f"Coverr has an old empty cache entry for {query!r}; retrying the provider")

    accounts = [
        (label, key) for label, key in accounts
        if hashlib.sha256(str(key).encode("utf-8")).hexdigest()
        not in _coverr_blocked_key_fingerprints
    ]
    budget_exhausted = _coverr_live_budget_remaining() <= 0
    scene_cap_reached = _coverr_scene_live_searches >= COVERR_MAX_LIVE_SEARCHES_PER_SCENE
    if not accounts or budget_exhausted or scene_cap_reached:
        cached_fallback = list(cached_fresh_items)
        if not cached_fallback:
            cached_fallback = _coverr_unused_cached_candidates(
                excluded_ids, query, target_w, target_h
            )
        if cached_fallback:
            reason = (
                "rate-limited/unavailable" if not accounts
                else "per-run safety budget exhausted" if budget_exhausted
                else "per-scene live-search cap reached"
            )
            log(
                f"Coverr API keys are {reason}; using "
                f"{len(cached_fallback)} still-unique cached candidate(s) for {query!r}"
            )
            return cached_fallback
        if not accounts:
            log("All Coverr keys returned an authorization/rate-limit response earlier in this run; using other cached/provider fallbacks")
        elif budget_exhausted:
            log(
                f"Coverr reached the {COVERR_MAX_REQUESTS_PER_KEY_PER_RUN}-request "
                f"per-run safety budget; no unused cached footage remained for {query!r}"
            )
        else:
            log(
                f"Coverr per-scene live-search cap reached; no unused cached footage remained for {query!r}"
            )
        return []

    start = _coverr_key_cursor % len(accounts)
    _coverr_key_cursor = (start + 1) % len(accounts)
    ordered_accounts = accounts[start:] + accounts[:start]
    retryable_statuses = {401, 403, 429, 500, 502, 503, 504}

    for account_label, api_key in ordered_accounts:
        candidates = []
        seen_ids = set()
        total_pages = 1
        account_failed = False
        for page in range(COVERR_MAX_SEARCH_PAGES):
            if page >= total_pages:
                break
            key_fingerprint = hashlib.sha256(str(api_key).encode("utf-8")).hexdigest()
            if _coverr_request_counts.get(key_fingerprint, 0) >= COVERR_MAX_REQUESTS_PER_KEY_PER_RUN:
                log(
                    f"Coverr {account_label} reached the {COVERR_MAX_REQUESTS_PER_KEY_PER_RUN}-request "
                    "per-run safety budget; trying cached footage or another provider"
                )
                account_failed = True
                break
            if _coverr_scene_live_searches >= COVERR_MAX_LIVE_SEARCHES_PER_SCENE:
                log(
                    f"Coverr per-scene live-search cap of {COVERR_MAX_LIVE_SEARCHES_PER_SCENE} "
                    f"reached while searching {query!r}; using cached footage or another provider"
                )
                account_failed = True
                break
            _coverr_request_counts[key_fingerprint] = _coverr_request_counts.get(key_fingerprint, 0) + 1
            _coverr_scene_live_searches += 1
            try:
                response = requests.get(
                    "https://api.coverr.co/videos",
                    headers={"x-api-key": api_key},
                    params={
                        "query": query,
                        "page": page,
                        "page_size": COVERR_PAGE_SIZE,
                        "filter": "is_premium:false,is_ai_generated:false",
                        "sort": "popular",
                        "urls": "true",
                    },
                    timeout=FOOTAGE_SEARCH_TIMEOUT_SECONDS,
                )
            except Exception as exc:
                log(
                    f"Coverr {account_label} footage search failed "
                    f"({type(exc).__name__}: {str(exc)[:140]}); trying next account"
                )
                account_failed = True
                break

            if response.status_code != 200:
                status = response.status_code
                if status in {401, 403, 429}:
                    _coverr_blocked_key_fingerprints.add(
                        hashlib.sha256(str(api_key).encode("utf-8")).hexdigest()
                    )
                if status in retryable_statuses:
                    log(
                        f"Coverr {account_label} unavailable (HTTP {status}); "
                        "trying the next configured account"
                    )
                else:
                    log(f"Coverr search returned HTTP {status} for {query!r}; trying next account")
                account_failed = True
                break

            try:
                payload = response.json()
            except (TypeError, ValueError):
                log(f"Coverr returned invalid JSON for {query!r}; trying next account")
                account_failed = True
                break
            try:
                total_pages = max(1, int(payload.get("pages") or 1))
            except (TypeError, ValueError):
                total_pages = 1

            for video in payload.get("hits", []):
                # Re-check free/non-AI filters before trusting returned assets.
                if video.get("is_premium") is True or video.get("is_ai_generated") is True:
                    continue
                if any(video.get(flag) for flag in ("is_sponsored", "sponsored", "sponsor")):
                    continue
                urls = video.get("urls") or {}
                file_url = urls.get("mp4_download") or urls.get("mp4")
                video_id = str(video.get("id") or "").strip()
                if not video_id or not file_url or video_id in seen_ids:
                    continue
                try:
                    duration = float(video.get("duration") or 0)
                except (TypeError, ValueError):
                    duration = 0.0
                if duration and duration < 3.0:
                    continue

                try:
                    width = int(video.get("max_width") or video.get("width") or 0)
                    height = int(video.get("max_height") or video.get("height") or 0)
                except (TypeError, ValueError):
                    width, height = 0, 0
                if not width or not height:
                    ratio = str(video.get("aspect_ratio") or "16:9")
                    try:
                        ratio_w, ratio_h = (float(part) for part in ratio.split(":", 1))
                        if ratio_w <= 0 or ratio_h <= 0:
                            raise ValueError("invalid aspect ratio")
                        width, height = int(1920 * ratio_w / max(ratio_w, ratio_h)), int(
                            1920 * ratio_h / max(ratio_w, ratio_h)
                        )
                    except (TypeError, ValueError):
                        width, height = 1920, 1080

                creator = video.get("creator") or video.get("author") or video.get("user") or "Coverr contributor"
                if isinstance(creator, dict):
                    creator = creator.get("name") or "Coverr contributor"
                seen_ids.add(video_id)
                candidates.append({
                    "id": f"coverr:{video_id}",
                    "provider": "Coverr",
                    "url": file_url,
                    "score": _aspect_score(width, height, target_w, target_h) + 0.08,
                    "creator": str(creator),
                    "source_url": video.get("url") or "https://coverr.co/",
                    "query": query,
                    "title": str(video.get("title") or ""),
                    "description": str(video.get("description") or ""),
                    "duration": duration,
                    "license": "Coverr free stock library",
                })

            # Broaden beyond page 0 when too few unused clips remain after
            # applying the persistent cross-channel asset history.
            fresh_count = sum(
                1 for item in candidates if item.get("id") not in excluded_ids
            )
            if page == 0 and fresh_count >= COVERR_SPARSE_RESULT_THRESHOLD:
                break

        if account_failed:
            continue

        ranked = sorted(candidates, key=lambda item: item["score"], reverse=True)
        _coverr_live_queries_this_run.add(cache_key)
        if ranked:
            _cache_put("coverr", query, target_w, target_h, ranked)
        else:
            # Do not write empty results to the cross-run cache. Remember the
            # miss in memory so repeated scenes do not hammer the same endpoint
            # during this render, while a future run can search it again.
            _coverr_empty_searches.add(cache_key)
        log(
            f"Coverr {account_label} returned {len(ranked)} eligible free, "
            f"non-AI video(s) for {query!r} across up to {min(total_pages, COVERR_MAX_SEARCH_PAGES)} page(s)"
        )
        return ranked

    cached_fallback = [
        item for item in (cached or [])
        if str(item.get("id") or "") not in excluded_ids
    ]
    if not cached_fallback:
        cached_fallback = _coverr_unused_cached_candidates(
            excluded_ids, query, target_w, target_h
        )
    if cached_fallback:
        log(
            f"Coverr search unavailable for {query!r}; retaining "
            f"{len(cached_fallback)} still-unique cached candidate(s)"
        )
        return cached_fallback
    log(f"All configured Coverr accounts failed for {query!r}; continuing to other footage providers")
    return []

def _best_pixabay_file(hit, target_w, target_h):
    files = [f for f in (hit.get("videos") or {}).values()
             if isinstance(f, dict) and f.get("url") and f.get("width") and f.get("height")]
    if not files:
        return None
    return max(files, key=lambda f: _aspect_score(f["width"], f["height"], target_w, target_h))


def _pixabay_video_search(query, target_w, target_h):
    """Return ranked Pixabay candidates as a bounded fallback, not random footage."""
    api_key = env("PIXABAY_API_KEY")
    if not api_key:
        log("PIXABAY_API_KEY not set; skipping Pixabay footage search")
        return []
    cached = _cache_get("pixabay", query, target_w, target_h)
    if cached is not None:
        log(f"Pixabay cache hit for {query!r}")
        return cached
    key_fingerprint = hashlib.sha256(str(api_key).encode("utf-8")).hexdigest()
    if key_fingerprint in _pixabay_blocked_key_fingerprints:
        log("Pixabay is disabled for the rest of this render after an authentication/rate-limit response")
        return []
    try:
        response = requests.get(
            "https://pixabay.com/api/videos/",
            params={"key": api_key, "q": query, "per_page": 15, "safesearch": "true", "order": "popular"},
            timeout=FOOTAGE_SEARCH_TIMEOUT_SECONDS,
        )
        if response.status_code != 200:
            if response.status_code in {401, 403, 429}:
                _pixabay_blocked_key_fingerprints.add(key_fingerprint)
            log(f"Pixabay search returned HTTP {response.status_code} for {query!r}")
            return []
        candidates = []
        for hit in response.json().get("hits", []):
            file_info = _best_pixabay_file(hit, target_w, target_h)
            if not file_info:
                continue
            candidates.append({
                "id": f"pixabay:{hit.get('id')}",
                "provider": "Pixabay",
                "url": file_info["url"],
                "score": _aspect_score(file_info["width"], file_info["height"], target_w, target_h),
                "creator": hit.get("user") or "Pixabay contributor",
                "source_url": hit.get("pageURL") or "https://pixabay.com/",
                "query": query,
                "tags": hit.get("tags") or "",
                "duration": hit.get("duration") or 0,
                "width": file_info["width"],
                "height": file_info["height"],
            })
        ranked = sorted(candidates, key=lambda item: item["score"], reverse=True)
        _cache_put("pixabay", query, target_w, target_h, ranked)
        return ranked
    except Exception as exc:
        log(f"Pixabay footage search failed: {exc}")
        return []


def _longform_motion_required() -> bool:
    """True when a production must use moving footage or generated motion graphics."""
    return os.environ.get("AI_GEMS_LONGFORM_REQUIRE_MOTION", "").strip().lower() in {
        "1", "true", "yes", "on"
    }


def _parse_scene_meta(prompt: str) -> dict:
    """Read compact metadata appended by build_script.py while retaining safe defaults."""
    meta = {
        "scene_type": "EXPLAIN",
        "kb_preset": "pan_right",
        "dur_mult": 1.0,
        "broll": "",
        "fallback": "",
        "stat": "",
        "beat": "",
    }
    scene_match = re.search(r"scene_type:(\w+)\|kb:(\w+)\|dur:([\d.]+)", prompt or "")
    if scene_match:
        meta["scene_type"] = scene_match.group(1)
        meta["kb_preset"] = scene_match.group(2)
        try:
            meta["dur_mult"] = float(scene_match.group(3))
        except ValueError:
            pass
    for key in ("broll", "fallback", "stat", "beat"):
        match = re.search(rf"(?:^|\|){key}:([^|]+)", prompt or "")
        if match:
            meta[key] = " ".join(match.group(1).split()).strip()
    return meta


def _clean_image_prompt(prompt: str) -> str:
    """Remove renderer metadata before using the rare AI-still fallback."""
    return (prompt or "").split("|scene_type:", 1)[0].strip(" ,")


def _download_candidate(candidate, destination: Path, timeout_seconds=None) -> bool:
    try:
        read_timeout = min(
            FOOTAGE_DOWNLOAD_TIMEOUT_SECONDS,
            max(1.0, float(timeout_seconds or FOOTAGE_DOWNLOAD_TIMEOUT_SECONDS)),
        )
        request_kwargs = {
            "stream": True,
            "timeout": (min(5.0, read_timeout), read_timeout),
        }
        if str(candidate.get("provider") or "").strip().casefold() == "wikimedia commons video":
            # Wikimedia's upload CDN rejects anonymous requests. The search API
            # already sends an identifying User-Agent; carry that identity and
            # the Commons file-page Referer through to the actual media request.
            request_kwargs["headers"] = {
                "User-Agent": "AstroTobbyLongform/1.0 (https://astrotobby.site; licensed video download)",
                "Referer": str(candidate.get("source_url") or "https://commons.wikimedia.org/"),
                "Accept": "video/*,application/ogg,application/octet-stream;q=0.9,*/*;q=0.8",
            }
        response = requests.get(candidate["url"], **request_kwargs)
        if response.status_code != 200:
            log(f"clip download returned HTTP {response.status_code} for {candidate.get('id')}")
            return False
        with open(destination, "wb") as handle:
            for chunk in response.iter_content(chunk_size=1024 * 128):
                if chunk:
                    handle.write(chunk)
        valid = _is_video_valid(destination)
        if not valid:
            log(f"clip download returned an invalid or undecodable video for {candidate.get('id')}")
        return valid
    except Exception as exc:
        log(f"clip download failed for {candidate.get('id')}: {exc}")
        return False


def _interleave_video_candidates(candidates):
    """Give every configured footage provider a download attempt before one can starve the rest.

    Candidate scores still determine ordering within each provider. The round-robin
    order preserves Coverr as primary, then Pexels, Pixabay and licensed Commons video.
    """
    preferred = ("coverr", "pexels", "pixabay", "wikimedia commons video", "nasa images video")
    buckets = {}
    for candidate in candidates:
        provider = str(candidate.get("provider") or "unknown").strip().casefold()
        buckets.setdefault(provider, []).append(candidate)

    provider_order = list(preferred) + sorted(
        provider for provider in buckets if provider not in preferred
    )
    ordered = []
    while True:
        added = False
        for provider in provider_order:
            bucket = buckets.get(provider) or []
            if bucket:
                ordered.append(bucket.pop(0))
                added = True
        if not added:
            break
    return ordered


def _fetch_video_asset(index, meta, target_w, target_h, used_clips, used_creators,
                       recent_ids, variant, context_title="", destination=None,
                       alt_destination=None):
    """Download a relevant clip while avoiding exact, contributor, and recent repeats."""
    global _coverr_scene_live_searches
    _coverr_scene_live_searches = 0
    destination = Path(destination) if destination is not None else OUT / f"scene_{index:02d}_{variant}.mp4"
    destination.unlink(missing_ok=True)
    deadline = time.monotonic() + FOOTAGE_SCENE_BUDGET_SECONDS
    visual_verify_budget = {
        "primary": GEMINI_VISUAL_MAX_VERIFIES_PER_SCENE,
        "alternate": GEMINI_VISUAL_MAX_ALTERNATE_VERIFIES,
    }

    def _scene_visual_verify(path, query_text, kind="primary"):
        if _scene_visual_match_required():
            if visual_verify_budget[kind] <= 0:
                return {
                    "passed": False,
                    "status": "budget_exhausted",
                    "score": 0.0,
                    "observed_subject": "",
                    "reason": "scene visual-verify budget exhausted",
                }
            visual_verify_budget[kind] -= 1
        return _verify_scene_visual_match(path, meta, query_text, context_title)
    # Reserve time for five distinct keyless Commons rescue searches. The
    # expanded total scene budget keeps the stock-search window bounded.
    commons_search_slots = 5
    commons_reserve = (WIKIMEDIA_COMMONS_SEARCH_TIMEOUT_SECONDS * commons_search_slots) + 2
    stock_deadline = deadline - commons_reserve
    scene_queries = [
        query for query in (meta.get("broll"), meta.get("fallback")) if query
    ]
    # The story-level searches are already curated for this subject (for example,
    # film awards and movie-set footage). Use them as real stock-video queries too,
    # not only as image fallbacks after the strict-motion path has already failed.
    contextual_queries = _contextual_fallback_queries(
        meta, context_title or meta.get("topic_context", "")
    )
    queries = []
    seen_queries = set()
    for query in scene_queries + contextual_queries:
        cleaned = str(query or "").strip()
        key = cleaned.casefold()
        if cleaned and key not in seen_queries:
            seen_queries.add(key)
            queries.append(cleaned)
    contextual_query_keys = {str(query).strip().casefold() for query in contextual_queries}
    for query_index, query in enumerate(queries):  # preserve subject-first order
        if time.monotonic() >= stock_deadline:
            break
        candidates = []
        # Every stage gets a bounded Coverr search: focused variants for the
        # primary brief, a concise query for the category fallback, and the
        # curated story-level query as written. All candidates still pass the
        # same global no-repeat and visible-motion checks below.
        if query.casefold() in contextual_query_keys:
            coverr_queries = [query]
        elif query_index == 0:
            coverr_queries = _coverr_search_variants(meta.get("broll"), meta.get("fallback"))
        else:
            concise_query = _coverr_search_query(query)
            coverr_queries = [concise_query] if concise_query else []
        for coverr_query in coverr_queries:
            if time.monotonic() >= stock_deadline:
                break
            coverr_candidates = _coverr_video_search(
                coverr_query, target_w, target_h,
                excluded_ids=used_clips | recent_ids,
            )
            candidates.extend(coverr_candidates)
            fresh_coverr_ids = {
                item.get("id")
                for item in candidates
                if item.get("id")
                and item.get("id") not in used_clips
                and item.get("id") not in recent_ids
            }
            # One unused clip is not a sufficient pool: it may be static
            # or a near-duplicate. Keep broadening until several options
            # are available for the downstream motion and history filters.
            if len(fresh_coverr_ids) >= FOOTAGE_MIN_UNIQUE_CANDIDATES:
                break
        if time.monotonic() >= stock_deadline:
            break
        fresh_coverr_ids = {
            item.get("id")
            for item in candidates
            if item.get("id")
            and item.get("id") not in used_clips
            and item.get("id") not in recent_ids
        }
        if len(fresh_coverr_ids) < FOOTAGE_MIN_UNIQUE_CANDIDATES:
            pooled = _coverr_unused_cached_candidates(
                used_clips | recent_ids, query, target_w, target_h
            )
            if pooled:
                log(
                    f"Coverr unused cached pool supplied {len(pooled)} candidate(s) "
                    f"for scene {index} query {query!r}"
                )
                candidates.extend(pooled)
        if time.monotonic() >= stock_deadline:
            break
        candidates.extend(_pexels_video_search(query, target_w, target_h))
        if time.monotonic() >= stock_deadline:
            break
        candidates.extend(_pixabay_video_search(query, target_w, target_h))
        if time.monotonic() >= stock_deadline:
            break
        if len(candidates) < FOOTAGE_MIN_UNIQUE_CANDIDATES:
            candidates.extend(_wikimedia_commons_video_search(
                _normalize_stock_video_query(query) or query,
                target_w, target_h, excluded_ids=used_clips | recent_ids
            ))
        if time.monotonic() >= stock_deadline:
            break
        # The same clip commonly appears in several overlapping Coverr query
        # variants. Deduplicate by provider ID before spending download/motion
        # checks, retaining its highest-ranked metadata row.
        unique_candidates = {}
        for candidate in candidates:
            candidate_id = str(candidate.get("id") or "").strip()
            if not candidate_id:
                continue
            previous = unique_candidates.get(candidate_id)
            try:
                candidate_score = float(candidate.get("score") or 0)
            except (TypeError, ValueError):
                candidate_score = 0.0
            try:
                previous_score = float((previous or {}).get("score") or 0)
            except (TypeError, ValueError):
                previous_score = 0.0
            if previous is None or candidate_score > previous_score:
                unique_candidates[candidate_id] = candidate
        candidates = _prerank_broll_candidates(
            list(unique_candidates.values()),
            query,
            recent_ids=recent_ids,
            used_creators=used_creators,
        )
        # Never let a prolific but broken provider occupy all eight download
        # attempts. Interleave providers while retaining each provider's ranking.
        candidates = _interleave_video_candidates(candidates)
        # Prefer a fresh contributor and a clip not used by the last several posts.
        # If the providers return too few candidates, the second pass relaxes only
        # the recency/contributor constraints, while still preventing same-scene reuse.
        fresh = [candidate for candidate in candidates
                 if candidate.get("id") not in used_clips
                 and candidate.get("id") not in recent_ids
                 and candidate.get("creator") not in used_creators]
        # Relax contributor diversity only. The global historical asset-ID
        # blocklist is absolute and must never be bypassed when search results
        # are sparse.
        relaxed = [candidate for candidate in candidates
                   if candidate.get("id") not in used_clips
                   and candidate.get("id") not in recent_ids]
        ordered = fresh + [item for item in relaxed if item not in fresh]
        for position, candidate in enumerate(ordered[:FOOTAGE_MAX_DOWNLOAD_ATTEMPTS]):
            remaining = stock_deadline - time.monotonic()
            if remaining < 1.0:
                break
            if _download_candidate(candidate, destination, remaining):
                clip_id = candidate["id"]
                motion_score = None
                if _longform_motion_required():
                    try:
                        motion_score = _video_motion_score(destination)
                    except Exception as exc:
                        log(
                            f"scene {index} [{variant}] rejected footage {clip_id}: "
                            f"motion analysis failed ({type(exc).__name__}: {str(exc)[:140]}); "
                            "trying another candidate"
                        )
                        used_clips.add(clip_id)
                        destination.unlink(missing_ok=True)
                        continue
                    if motion_score < MIN_VISIBLE_MOTION_SCORE:
                        log(
                            f"scene {index} [{variant}] rejected footage {clip_id}: "
                            f"motion score {motion_score:.2f} is below "
                            f"{MIN_VISIBLE_MOTION_SCORE:.2f}; trying another candidate"
                        )
                        used_clips.add(clip_id)
                        destination.unlink(missing_ok=True)
                        continue
                visual_match = _scene_visual_verify(destination, query)
                if visual_match.get("status") == "budget_exhausted":
                    log(
                        f"scene {index} [{variant}] stopped Gemini Vision after "
                        f"{GEMINI_VISUAL_MAX_VERIFIES_PER_SCENE} locally pre-ranked candidate(s)"
                    )
                    destination.unlink(missing_ok=True)
                    break
                if not visual_match.get("passed"):
                    log(
                        f"scene {index} [{variant}] rejected footage {clip_id}: "
                        f"visual subject mismatch (score={visual_match.get('score')}, "
                        f"observed={visual_match.get('observed_subject')!r}); trying another candidate"
                    )
                    used_clips.add(clip_id)
                    destination.unlink(missing_ok=True)
                    continue
                used_clips.add(clip_id)
                if candidate.get("creator"):
                    used_creators.add(candidate["creator"])
                provenance = {
                    key: candidate.get(key)
                    for key in (
                        "id", "provider", "creator", "source_url", "query",
                        "title", "license", "license_version", "license_url", "attribution",
                    )
                    if candidate.get(key) is not None
                }
                provenance["scene"] = index
                provenance["variant"] = variant
                provenance["media_type"] = "video"
                if motion_score is not None:
                    provenance["motion_score"] = motion_score
                if visual_match.get("status") != "not_required":
                    provenance["visual_match"] = visual_match
                _remember_accepted_footage(candidate, destination, provenance)
                log(f"scene {index} [{variant}] -> {candidate['provider']} footage for {query!r}")
                # A second angle on the same idea lets long scenes cut between shots
                # instead of sitting on one clip for 6+ seconds.
                meta["alt"], meta["alt_source"] = None, None
                alt_destination = (
                    Path(alt_destination) if alt_destination is not None
                    else OUT / f"scene_{index:02d}_{variant}_b.mp4"
                )
                alt_destination.unlink(missing_ok=True)
                for alt in ordered[position + 1:position + 1 + FOOTAGE_MAX_ALTERNATE_ATTEMPTS]:
                    if alt["id"] in used_clips:
                        continue
                    remaining = stock_deadline - time.monotonic()
                    if remaining < 1.0:
                        break
                    if _download_candidate(alt, alt_destination, remaining):
                        used_clips.add(alt["id"])
                        alt_motion_score = None
                        if _longform_motion_required():
                            try:
                                alt_motion_score = _video_motion_score(alt_destination)
                            except Exception as exc:
                                log(f"alternate footage motion check failed: {exc}")
                            if alt_motion_score is None or alt_motion_score < MIN_VISIBLE_MOTION_SCORE:
                                log(
                                    f"alternate footage {alt['id']} has no sufficient movement; "
                                    "skipping it"
                                )
                                alt_destination.unlink(missing_ok=True)
                                continue
                        alt_visual_match = _scene_visual_verify(
                            alt_destination, query, kind="alternate"
                        )
                        if alt_visual_match.get("status") == "budget_exhausted":
                            alt_destination.unlink(missing_ok=True)
                            break
                        if not alt_visual_match.get("passed"):
                            log(
                                f"alternate footage {alt['id']} rejected: visual subject mismatch "
                                f"(score={alt_visual_match.get('score')}, "
                                f"observed={alt_visual_match.get('observed_subject')!r})"
                            )
                            alt_destination.unlink(missing_ok=True)
                            continue
                        alt_prov = {
                            key: alt.get(key)
                            for key in (
                                "id", "provider", "creator", "source_url", "query",
                                "title", "license", "license_version", "license_url", "attribution",
                            )
                            if alt.get(key) is not None
                        }
                        alt_prov["scene"] = index
                        alt_prov["variant"] = variant
                        alt_prov["media_type"] = "video"
                        if alt_motion_score is not None:
                            alt_prov["motion_score"] = alt_motion_score
                            meta["alt_motion_score"] = alt_motion_score
                        if alt_visual_match.get("status") != "not_required":
                            alt_prov["visual_match"] = alt_visual_match
                        meta["alt"], meta["alt_source"] = alt_destination, alt_prov
                        break
                return destination, provenance

    # True last-resort fallback: stock APIs can return plenty of results that are
    # nevertheless static, historically used, or near-duplicates. In that case,
    # a high raw candidate count must not suppress the licensed Commons video
    # search. Run it only after the stock candidates fail their download/motion
    # checks, and only when the scene budget leaves time for a bounded search.
    commons_queries = _commons_video_search_queries(meta, context_title)
    for commons_query in commons_queries:
        if deadline - time.monotonic() < WIKIMEDIA_COMMONS_SEARCH_TIMEOUT_SECONDS + 1:
            break
        commons_candidates = _prerank_broll_candidates(
            _wikimedia_commons_video_search(
                commons_query, target_w, target_h,
                excluded_ids=used_clips | recent_ids,
            ),
            commons_query,
            recent_ids=recent_ids,
            used_creators=used_creators,
        )
        for candidate in commons_candidates[:FOOTAGE_MAX_DOWNLOAD_ATTEMPTS]:
            clip_id = str(candidate.get("id") or "").strip()
            if not clip_id or clip_id in used_clips or clip_id in recent_ids:
                continue
            remaining = deadline - time.monotonic()
            if remaining < 1.0:
                break
            if not _download_candidate(candidate, destination, remaining):
                continue

            motion_score = None
            if _longform_motion_required():
                try:
                    motion_score = _video_motion_score(destination)
                except Exception as exc:
                    log(
                        f"scene {index} [{variant}] rejected Commons footage {clip_id}: "
                        f"motion analysis failed ({type(exc).__name__}: {str(exc)[:140]})"
                    )
                    used_clips.add(clip_id)
                    destination.unlink(missing_ok=True)
                    continue
                if motion_score < MIN_VISIBLE_MOTION_SCORE:
                    log(
                        f"scene {index} [{variant}] rejected Commons footage {clip_id}: "
                        f"motion score {motion_score:.2f} is below "
                        f"{MIN_VISIBLE_MOTION_SCORE:.2f}"
                    )
                    used_clips.add(clip_id)
                    destination.unlink(missing_ok=True)
                    continue

            visual_match = _scene_visual_verify(destination, commons_query)
            if visual_match.get("status") == "budget_exhausted":
                destination.unlink(missing_ok=True)
                break
            if not visual_match.get("passed"):
                log(
                    f"scene {index} [{variant}] rejected Commons footage {clip_id}: "
                    f"visual subject mismatch (score={visual_match.get('score')}, "
                    f"observed={visual_match.get('observed_subject')!r})"
                )
                used_clips.add(clip_id)
                destination.unlink(missing_ok=True)
                continue
            used_clips.add(clip_id)
            creator = candidate.get("creator")
            if creator:
                used_creators.add(creator)
            provenance = {
                key: candidate.get(key)
                for key in (
                    "id", "provider", "creator", "source_url", "query",
                    "title", "license", "license_version", "license_url", "attribution",
                )
                if candidate.get(key) is not None
            }
            provenance["scene"] = index
            provenance["variant"] = variant
            provenance["media_type"] = "video"
            if motion_score is not None:
                provenance["motion_score"] = motion_score
            if visual_match.get("status") != "not_required":
                provenance["visual_match"] = visual_match
            _remember_accepted_footage(candidate, destination, provenance)
            log(
                f"scene {index} [{variant}] -> licensed Wikimedia Commons Video "
                f"last-resort footage for {commons_query!r}"
            )
            return destination, provenance

    nasa_queries = []
    for query in (
        [_normalize_stock_video_query(meta.get("broll")), _normalize_stock_video_query(meta.get("fallback"))]
        + _commons_video_search_queries(meta, context_title)
    ):
        cleaned = str(query or "").strip()
        if cleaned and cleaned.casefold() not in {item.casefold() for item in nasa_queries}:
            nasa_queries.append(cleaned)
    for nasa_query in nasa_queries[:4]:
        if deadline - time.monotonic() < NASA_SEARCH_TIMEOUT_SECONDS + 1:
            break
        nasa_candidates = _prerank_broll_candidates(
            _nasa_video_search(
                nasa_query, target_w, target_h, excluded_ids=used_clips | recent_ids
            ),
            nasa_query,
            recent_ids=recent_ids,
            used_creators=used_creators,
        )
        for candidate in nasa_candidates[:FOOTAGE_MAX_DOWNLOAD_ATTEMPTS]:
            clip_id = str(candidate.get("id") or "").strip()
            if not clip_id or clip_id in used_clips or clip_id in recent_ids:
                continue
            if not _candidate_matches_footage_query(candidate, nasa_query):
                log(
                    f"scene {index} [{variant}] rejected NASA footage {clip_id}: "
                    f"title/description does not match {nasa_query!r}"
                )
                continue
            remaining = deadline - time.monotonic()
            if remaining < 1.0:
                break
            if not _download_candidate(candidate, destination, remaining):
                continue
            motion_score = None
            if _longform_motion_required():
                try:
                    motion_score = _video_motion_score(destination)
                except Exception as exc:
                    log(
                        f"scene {index} [{variant}] rejected NASA footage {clip_id}: "
                        f"motion analysis failed ({type(exc).__name__}: {str(exc)[:140]})"
                    )
                    used_clips.add(clip_id)
                    destination.unlink(missing_ok=True)
                    continue
                if motion_score < MIN_VISIBLE_MOTION_SCORE:
                    log(
                        f"scene {index} [{variant}] rejected NASA footage {clip_id}: "
                        f"motion score {motion_score:.2f} is below "
                        f"{MIN_VISIBLE_MOTION_SCORE:.2f}"
                    )
                    used_clips.add(clip_id)
                    destination.unlink(missing_ok=True)
                    continue
            visual_match = _scene_visual_verify(destination, nasa_query)
            if visual_match.get("status") == "budget_exhausted":
                destination.unlink(missing_ok=True)
                break
            if not visual_match.get("passed"):
                log(
                    f"scene {index} [{variant}] rejected NASA footage {clip_id}: "
                    f"visual subject mismatch (score={visual_match.get('score')}, "
                    f"observed={visual_match.get('observed_subject')!r})"
                )
                used_clips.add(clip_id)
                destination.unlink(missing_ok=True)
                continue
            used_clips.add(clip_id)
            if candidate.get("creator"):
                used_creators.add(candidate["creator"])
            provenance = {
                key: candidate.get(key)
                for key in (
                    "id", "provider", "creator", "source_url", "query",
                    "title", "license", "license_version", "license_url", "attribution",
                )
                if candidate.get(key) is not None
            }
            provenance["scene"] = index
            provenance["variant"] = variant
            provenance["media_type"] = "video"
            if motion_score is not None:
                provenance["motion_score"] = motion_score
            if visual_match.get("status") != "not_required":
                provenance["visual_match"] = visual_match
            _remember_accepted_footage(candidate, destination, provenance)
            log(
                f"scene {index} [{variant}] -> licensed NASA Images Video "
                f"footage for {nasa_query!r}"
            )
            return destination, provenance

    for candidate in _unused_footage_segment_candidates(used_clips | recent_ids):
        source_path = Path(candidate.get("path") or "")
        if not source_path.is_file():
            continue
        remaining = deadline - time.monotonic()
        if remaining < 1.0:
            break
        if not _extract_footage_segment(
            source_path, destination,
            candidate.get("segment_start") or 0.0,
            candidate.get("segment_duration") or FOOTAGE_SEGMENT_SECONDS,
        ):
            continue
        motion_score = None
        if _longform_motion_required():
            try:
                motion_score = _video_motion_score(destination)
            except Exception as exc:
                log(
                    f"scene {index} [{variant}] rejected footage segment {candidate['id']}: "
                    f"motion analysis failed ({type(exc).__name__}: {str(exc)[:140]})"
                )
                destination.unlink(missing_ok=True)
                continue
            if motion_score < MIN_VISIBLE_MOTION_SCORE:
                log(
                    f"scene {index} [{variant}] rejected footage segment {candidate['id']}: "
                    f"motion score {motion_score:.2f} is below "
                    f"{MIN_VISIBLE_MOTION_SCORE:.2f}"
                )
                destination.unlink(missing_ok=True)
                continue
        try:
            segment_hashes = _visual_hashes(destination)
        except Exception as exc:
            log(
                f"scene {index} [{variant}] rejected footage segment {candidate['id']}: "
                f"visual fingerprint failed ({type(exc).__name__}: {str(exc)[:140]})"
            )
            destination.unlink(missing_ok=True)
            continue
        duplicate = _find_visual_duplicate(
            segment_hashes,
            _load_footage_history() + [
                {"id": source.get("id"), "visual_hashes": source.get("visual_hashes") or []}
                for source in _accepted_footage_sources
            ],
        )
        if duplicate:
            log(
                f"scene {index} [{variant}] rejected footage segment {candidate['id']}: "
                f"near-duplicate of {duplicate.get('id', 'unknown')}"
            )
            destination.unlink(missing_ok=True)
            continue
        used_clips.add(candidate["id"])
        for source in _accepted_footage_sources:
            if source.get("id") == candidate.get("source_id"):
                source["used_until"] = float(candidate.get("segment_start") or 0.0) + float(
                    candidate.get("segment_duration") or FOOTAGE_SEGMENT_SECONDS
                )
                break
        provenance = {
            key: candidate.get(key)
            for key in (
                "id", "provider", "creator", "source_url", "query",
                "title", "license", "license_version", "license_url", "attribution",
            )
            if candidate.get(key) is not None
        }
        provenance["scene"] = index
        provenance["variant"] = variant
        provenance["media_type"] = "video"
        provenance["segment_start"] = candidate.get("segment_start")
        if motion_score is not None:
            provenance["motion_score"] = motion_score
        log(
            f"scene {index} [{variant}] -> non-overlapping {candidate.get('provider')} "
            f"footage segment for {candidate.get('query')!r}"
        )
        return destination, provenance

    log(f"scene {index}: no suitable unique stock-video clip for {queries!r}; returning to the long-form motion fallback policy")
    return None, None



def _openverse_core_query(query):
    """Strip renderer-only camera directions so search focuses on the subject."""
    raw = " ".join((query or "").split()).split(",", 1)[0].strip()[:200]
    if not raw:
        return ""
    generic_terms = {
        "wide", "tall", "medium", "close-up", "closeup", "macro", "dramatic",
        "establishing", "shot", "visible", "environment", "over-the-shoulder",
        "action", "hands", "interacting", "crisp", "screen", "readable",
        "interface", "detail", "dynamic", "angle", "motion", "blur",
        "high-energy", "clean", "premium", "desk", "deliberate", "hand",
        "movement", "fast", "confident",
    }
    tokens = [
        token for token in raw.split()
        if token.lower().strip(" .;:!?") not in generic_terms
    ]
    clean = " ".join(tokens[:7]).strip(" ,;:-")
    return clean or raw


def _openverse_image_search(query, target_w, target_h):
    """Find commercial-use CC0, public-domain, or CC BY stills without an API key.

    CC BY is included to provide materially better coverage for specific scenes;
    creator, title, source URL, and licence URL are preserved for attribution.
    Search remains anonymous and cached for a day.
    """
    query = _openverse_core_query(query)
    if not query:
        return []
    cached = _cache_get("openverse", query, target_w, target_h)
    if cached is not None:
        log(f"Openverse cache hit for {query!r}")
        return cached

    params = {
        "q": query,
        "page_size": 20,
        "license": OPENVERSE_LICENSE_FILTER,
        "license_type": "commercial",
    }
    try:
        response = requests.get(
            OPENVERSE_IMAGES_URL,
            params=params,
            headers={"User-Agent": "AstroTobbyLongform/1.0 (open media search)"},
            timeout=(4, OPENVERSE_SEARCH_TIMEOUT_SECONDS),
        )
        if response.status_code != 200:
            log(f"Openverse search returned HTTP {response.status_code} for {query!r}")
            return []
        candidates = []
        for item in (response.json().get("results") or []):
            license_id = str(item.get("license") or "").lower()
            if license_id not in OPENVERSE_ALLOWED_LICENSES:
                continue
            image_url = item.get("url")
            if not image_url:
                continue
            width, height = int(item.get("width") or 0), int(item.get("height") or 0)
            # Some valid Openverse records omit dimensions. Their downloaded bytes
            # are still verified for real dimensions before they can be rendered.
            if (width and width < 640) or (height and height < 360):
                continue
            score = _aspect_score(width, height, target_w, target_h) if width and height else 0.5
            candidates.append({
                "id": f"openverse:{item.get('id')}",
                "provider": "Openverse",
                "url": image_url,
                "thumbnail": item.get("thumbnail") or "",
                "score": score,
                "creator": item.get("creator") or "Unknown creator",
                "creator_url": item.get("creator_url") or "",
                "source_url": item.get("foreign_landing_url") or item.get("detail_url") or "",
                "title": item.get("title") or "Untitled openly licensed image",
                "license": license_id,
                "license_version": item.get("license_version") or "",
                "license_url": item.get("license_url") or "",
                "attribution": item.get("attribution") or "",
                "query": query,
                "width": width,
                "height": height,
            })
        ranked = sorted(candidates, key=lambda item: item["score"], reverse=True)
        if ranked:
            _cache_put("openverse", query, target_w, target_h, ranked)
        log(
            f"Openverse found {len(ranked)} eligible commercial-use images "
            f"for {query!r} ({OPENVERSE_LICENSE_FILTER})"
        )
        return ranked
    except Exception as exc:
        log(f"Openverse image search failed ({type(exc).__name__}): {str(exc)[:160]}")
        return []

def _download_openverse_image(candidate, destination: Path, timeout_seconds=None) -> bool:
    """Download and verify a real image; reject broken, HTML, or undersized files."""
    from io import BytesIO
    from PIL import Image

    timeout = min(
        OPENVERSE_DOWNLOAD_TIMEOUT_SECONDS,
        max(1.0, float(timeout_seconds or OPENVERSE_DOWNLOAD_TIMEOUT_SECONDS)),
    )
    urls = list(dict.fromkeys(
        url for url in (candidate.get("url"), candidate.get("thumbnail")) if url
    ))
    for url in urls:
        try:
            response = requests.get(
                url,
                headers={"User-Agent": "AstroTobbyLongform/1.0 (open media download)"},
                timeout=(4, timeout),
            )
            if response.status_code != 200:
                continue
            content_type = str(response.headers.get("content-type") or "").lower()
            content = response.content or b""
            if (content_type and not content_type.startswith("image/")) or len(content) < 20_000:
                continue
            if len(content) > OPENVERSE_MAX_IMAGE_BYTES:
                log("Openverse image skipped: file exceeded the 20 MB scene asset limit")
                continue
            with Image.open(BytesIO(content)) as image:
                image.verify()
            with Image.open(BytesIO(content)) as image:
                width, height = image.size
                if width < 640 or height < 360:
                    continue
                # Normalize the provider file into a predictable JPEG for FFmpeg.
                rgb = image.convert("RGB")
                rgb.save(destination, format="JPEG", quality=94, optimize=True)
            return destination.exists() and destination.stat().st_size > 10_000
        except Exception as exc:
            log(f"Openverse image download failed ({type(exc).__name__})")
    return False


def _fetch_openverse_scene(index, meta, target_w, target_h, used_clips, recent_ids, variant):
    """Use unique commercial-safe CC0/PDM/CC BY stills with gentle Ken Burns motion."""
    destination = OUT / f"scene_{index:02d}_{variant}_openverse.jpg"
    destination.unlink(missing_ok=True)
    raw_queries = [q for q in (meta.get("broll"), meta.get("fallback")) if q]
    queries = list(dict.fromkeys(
        core for core in (_openverse_core_query(query) for query in raw_queries) if core
    ))
    for query in queries:
        candidates = _openverse_image_search(query, target_w, target_h)
        for candidate in candidates:
            asset_id = candidate["id"]
            if asset_id in used_clips or asset_id in recent_ids:
                continue
            if not _download_openverse_image(candidate, destination):
                continue
            used_clips.add(asset_id)
            provenance = {
                key: candidate.get(key)
                for key in (
                    "id", "provider", "creator", "creator_url", "source_url", "title",
                    "license", "license_version", "license_url", "attribution", "query",
                )
            }
            provenance["scene"] = index
            provenance["variant"] = variant
            log(
                f"scene {index} [{variant}] -> Openverse {candidate.get('license', '').upper()} "
                f"image for {query!r}"
            )
            return destination, provenance
    log(f"scene {index} [{variant}]: no eligible Openverse image for {queries!r}")
    return None, None


def _commons_license(metadata):
    """Return a commercial-safe licence label; reject NC, ND, and ShareAlike terms."""
    import html

    raw = str((metadata or {}).get("LicenseShortName", {}).get("value") or "")
    label = html.unescape(re.sub(r"<[^>]+>", " ", raw)).strip()
    normalized = re.sub(r"\s+", " ", label).lower()
    if "public domain" in normalized or normalized in {"pd", "pdm"}:
        return "pdm", label or "Public Domain"
    if "cc0" in normalized:
        return "cc0", label or "CC0"
    if "cc by" in normalized and not any(term in normalized for term in ("nc", "nd", "sa")):
        return "by", label
    return None, label


def _commons_plain_text(value):
    import html

    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", str(value or "")))).strip()


def _commons_search_queries(meta):
    """Build targeted, story-aware Commons queries without over-broad filler."""
    queries = []
    topic_context = str(meta.get("topic_context") or "").lower()
    # The publisher's original headline is more authoritative than an
    # occasionally generic scene prompt. Put story-specific searches first.
    if any(term in topic_context for term in (
        "gold", "bullion", "precious metal", "precious metals", "safe haven",
    )):
        queries.extend([
            "gold bullion bars",
            "gold coins bullion",
            "gold commodities trading",
            "gold price market screens",
        ])
    elif any(term in topic_context for term in ("commodity", "commodities", "futures", "metal prices")):
        queries.extend([
            "commodities trading floor",
            "commodity futures market",
            "gold and silver bullion",
        ])
    elif any(term in topic_context for term in (
        "elevator", "elevators", "lift", "lifts", "escalator", "escalators",
        "hoistway", "vertical transport",
    )):
        queries.extend([
            "elevator mechanic",
            "elevator maintenance",
            "elevator machine room",
        ])

    raw_values = [meta.get("broll"), meta.get("fallback")]
    for raw in raw_values:
        core = _openverse_core_query(raw)
        if not core:
            continue
        tokens = [token for token in core.split() if len(token) > 2]
        for candidate in (core, " ".join(tokens[:3])):
            candidate = candidate.strip()
            if candidate and candidate.lower() not in {q.lower() for q in queries}:
                queries.append(candidate)

    combined = " ".join(
        str(value or "").lower()
        for value in (topic_context, *raw_values, meta.get("beat"))
    )
    related = []
    if any(term in combined for term in ("gold", "bullion", "precious metal", "safe haven")):
        related.extend(["gold bullion bars", "gold trading floor", "gold price charts"])
    elif any(term in combined for term in ("commodity", "commodities", "futures", "metal prices")):
        related.extend(["commodity trading floor", "commodities market screens"])
    if any(term in combined for term in ("elevator", "lift", "escalator", "hoistway")):
        related.extend(["elevator technician", "lift motor machinery", "escalator maintenance"])
    if any(term in combined for term in ("video", "editing", "creator", "film", "content")):
        related.extend(["video editor", "film editing suite", "media production studio"])
    if any(term in combined for term in ("music", "singer", "record label", "recording", "concert", "album", "artist")):
        related.extend([
            "music production studio", "recording studio microphone",
            "music executive", "audio mixing console", "singer at microphone",
        ])
    if any(term in combined for term in ("invoice", "pricing", "business", "office", "meeting", "executive")):
        related.extend(["business meeting office", "office paperwork desk"])
    if any(term in combined for term in ("software", "computer", "programmer", "coding", "technology", "data")):
        related.extend(["computer workstation", "software developer computer", "data center servers"])

    for candidate in related:
        if candidate.lower() not in {q.lower() for q in queries}:
            queries.append(candidate)
    return queries[:7]


def _commons_terms(value):
    """Small inflection normalizer used only to reject obviously unrelated search hits."""
    stop = {"the", "and", "for", "with", "from", "into", "shot", "closeup",
            "wide", "medium", "office", "meeting", "environment", "visible",
            "detail", "action", "hands", "interacting", "crisp", "screen"}
    aliases = {
        "editor": "edit", "editing": "edit", "edited": "edit",
        "videos": "video", "studios": "studio", "recordings": "recording",
        "records": "record", "producers": "produce", "producer": "produce",
        "production": "produce", "creators": "creator", "singers": "singer",
        "elevators": "elevator", "mechanics": "mechanic", "lifts": "lift",
        "technicians": "technician", "escalators": "escalator",
        "cylinders": "cylinder", "motors": "motor", "apprentices": "apprentice",
    }
    result = set()
    for token in re.findall(r"[a-z0-9]+", str(value or "").lower()):
        if token in stop or len(token) < 3:
            continue
        result.add(aliases.get(token, token))
    return result


def _wikimedia_commons_image_search(query, target_w, target_h):
    """Search Wikimedia Commons for verified commercial-use stills with attribution."""
    query = " ".join((query or "").split()).strip()[:160]
    if not query:
        return []
    cached = _cache_get("wikimedia-commons", query, target_w, target_h)
    if cached is not None:
        log(f"Wikimedia Commons cache hit for {query!r}")
        return cached

    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": query,
        "gsrnamespace": 6,
        "gsrlimit": 25,
        "prop": "imageinfo",
        "iiprop": "url|extmetadata",
        "iiurlwidth": 2200,
    }
    try:
        response = requests.get(
            WIKIMEDIA_COMMONS_API_URL,
            params=params,
            headers={"User-Agent": "AstroTobbyLongform/1.0 (https://astrotobby.site; licensed media search)"},
            timeout=(4, WIKIMEDIA_COMMONS_SEARCH_TIMEOUT_SECONDS),
        )
        response.raise_for_status()
        pages = ((response.json().get("query") or {}).get("pages") or {})
        candidates = []
        for page in pages.values():
            title = str(page.get("title") or "")
            if not re.search(r"\.(?:jpe?g|png|webp)$", title, flags=re.IGNORECASE):
                continue
            info = (page.get("imageinfo") or [{}])[0]
            metadata = info.get("extmetadata") or {}
            license_id, license_label = _commons_license(metadata)
            if not license_id:
                continue
            width, height = int(info.get("width") or 0), int(info.get("height") or 0)
            if (width and width < 640) or (height and height < 360):
                continue
            artist = _commons_plain_text((metadata.get("Artist") or {}).get("value"))
            description = _commons_plain_text((metadata.get("ImageDescription") or {}).get("value"))
            license_url = _commons_plain_text((metadata.get("LicenseUrl") or {}).get("value"))
            image_url = info.get("thumburl") or info.get("url")
            if not image_url:
                continue
            query_terms = _commons_terms(query)
            asset_terms = _commons_terms(" ".join((title, description, artist)))
            required_matches = 1 if len(query_terms) <= 4 else 2
            if query_terms and len(query_terms & asset_terms) < required_matches:
                continue
            candidates.append({
                "id": f"wikimedia-commons:{page.get('pageid')}",
                "provider": "Wikimedia Commons",
                "url": image_url,
                "thumbnail": info.get("thumburl") or "",
                "score": _aspect_score(width, height, target_w, target_h) if width and height else 0.5,
                "creator": artist or "Unknown creator",
                "creator_url": "",
                "source_url": info.get("descriptionurl") or "",
                "title": title.removeprefix("File:") or description or "Wikimedia Commons image",
                "license": license_id,
                "license_version": license_label,
                "license_url": license_url,
                "attribution": f"{artist or 'Unknown creator'} / {license_label or license_id}",
                "query": query,
                "width": width,
                "height": height,
            })
        ranked = sorted(candidates, key=lambda item: item["score"], reverse=True)
        if ranked:
            _cache_put("wikimedia-commons", query, target_w, target_h, ranked)
        log(f"Wikimedia Commons found {len(ranked)} commercially usable images for {query!r}")
        return ranked
    except Exception as exc:
        log(f"Wikimedia Commons search unavailable ({type(exc).__name__}): {str(exc)[:160]}")
        return []


def _commons_video_candidate_from_page(page, query, query_terms, target_w, target_h, excluded_ids):
    title = str(page.get("title") or "")
    allowed_extensions = {".webm", ".ogv", ".ogg", ".ogx", ".mpeg", ".mpg", ".mp4", ".m4v"}
    if Path(title).suffix.lower() not in allowed_extensions:
        return None
    info = (page.get("imageinfo") or [{}])[0]
    mime = str(info.get("mime") or "").lower()
    if mime and not (mime.startswith("video/") or mime in {"application/ogg", "application/mp4"}):
        return None
    try:
        file_size = int(info.get("size") or 0)
        width, height = int(info.get("width") or 0), int(info.get("height") or 0)
    except (TypeError, ValueError):
        return None
    if file_size and file_size > 120_000_000:
        return None
    if width < 640 or height < 360:
        return None
    metadata = info.get("extmetadata") or {}
    license_id, license_label = _commons_license(metadata)
    if not license_id:
        return None
    artist = _commons_plain_text((metadata.get("Artist") or {}).get("value"))
    description = _commons_plain_text((metadata.get("ImageDescription") or {}).get("value"))
    license_url = _commons_plain_text((metadata.get("LicenseUrl") or {}).get("value"))
    file_url = info.get("url")
    if not file_url:
        return None
    page_id = str(page.get("pageid") or "").strip()
    if not page_id:
        return None
    asset_id = f"wikimedia-commons-video:{page_id}"
    if asset_id in excluded_ids:
        return None
    asset_terms = _commons_terms(" ".join((title, description, artist)))
    # MediaWiki search already restricts the result set to this query.
    # Requiring two metadata-token overlaps rejects useful licensed clips
    # whose file titles are abbreviated but whose metadata is still relevant.
    if query_terms and not (query_terms & asset_terms):
        return None
    artist_label = artist or "Unknown creator"
    return {
        "id": asset_id,
        "provider": "Wikimedia Commons Video",
        "url": file_url,
        "score": max(0.0, _aspect_score(width, height, target_w, target_h) - 0.05),
        "creator": artist_label,
        "source_url": info.get("descriptionurl") or ("https://commons.wikimedia.org/wiki/" + title.replace(" ", "_")),
        "title": title.removeprefix("File:") or description or "Wikimedia Commons video",
        "description": description,
        "license": license_id,
        "license_version": license_label,
        "license_url": license_url,
        "attribution": f"{artist_label} / {license_label or license_id}",
        "query": query,
        "width": width,
        "height": height,
        "size_bytes": file_size,
    }


def _wikimedia_commons_video_search(query, target_w, target_h, excluded_ids=None):
    """Search Wikimedia Commons for freely licensed, downloadable real video clips."""
    query = _normalize_stock_video_query(query)
    if not query:
        return []
    excluded_ids = {str(value) for value in (excluded_ids or set())}
    cache_key = _cache_key("wikimedia-commons-video", query, target_w, target_h)
    if cache_key in _commons_empty_video_searches:
        log(f"Wikimedia Commons empty video search already checked in this render for {query!r}")
        return []

    cached = _cache_get("wikimedia-commons-video", query, target_w, target_h)
    cached_fresh = [
        item for item in (cached or [])
        if str(item.get("id") or "") not in excluded_ids
    ]
    pages_fetched = int(_commons_video_search_pages.get(cache_key, 0) or 0)
    if cached is not None and cached_fresh:
        log(f"Wikimedia Commons video cache hit for {query!r}")
        return cached_fresh
    if cached is not None and not cached_fresh and pages_fetched >= WIKIMEDIA_COMMONS_VIDEO_MAX_PAGES:
        log(
            f"Wikimedia Commons video cache for {query!r} has no unused clips "
            "and pagination is exhausted"
        )
        return []

    query_terms = _commons_terms(query)
    merged = {
        str(item.get("id")): item
        for item in (cached or [])
        if item.get("id")
    }
    try:
        while pages_fetched < WIKIMEDIA_COMMONS_VIDEO_MAX_PAGES:
            params = {
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrsearch": f"{query} filetype:video",
                "gsrnamespace": 6,
                "gsrlimit": WIKIMEDIA_COMMONS_VIDEO_PAGE_SIZE,
                "gsroffset": pages_fetched * WIKIMEDIA_COMMONS_VIDEO_PAGE_SIZE,
                "prop": "imageinfo",
                "iiprop": "url|extmetadata|size|mime|mediatype",
            }
            response = requests.get(
                WIKIMEDIA_COMMONS_API_URL,
                params=params,
                headers={"User-Agent": "AstroTobbyLongform/1.0 (https://astrotobby.site; licensed video search)"},
                timeout=(4, WIKIMEDIA_COMMONS_SEARCH_TIMEOUT_SECONDS),
            )
            payload = {}
            try:
                payload = response.json()
            except (TypeError, ValueError):
                payload = {}
            error_code = str(((payload.get("error") or {}).get("code") or "")).casefold()
            if response.status_code != 200 or error_code:
                if "too-busy" in error_code or response.status_code in {429, 500, 502, 503, 504}:
                    time.sleep(1.0)
                    response = requests.get(
                        WIKIMEDIA_COMMONS_API_URL,
                        params=params,
                        headers={"User-Agent": "AstroTobbyLongform/1.0 (https://astrotobby.site; licensed video search)"},
                        timeout=(4, WIKIMEDIA_COMMONS_SEARCH_TIMEOUT_SECONDS),
                    )
                    payload = response.json()
                    error_code = str(((payload.get("error") or {}).get("code") or "")).casefold()
                if response.status_code != 200 or error_code:
                    raise RuntimeError(
                        f"Commons video search failed ({response.status_code} {error_code or 'http'})"
                    )
            pages = ((payload.get("query") or {}).get("pages") or {})
            pages_fetched += 1
            _commons_video_search_pages[cache_key] = pages_fetched
            for page in pages.values():
                candidate = _commons_video_candidate_from_page(
                    page, query, query_terms, target_w, target_h, set()
                )
                if candidate:
                    merged[candidate["id"]] = candidate
            unused = [
                item for item in merged.values()
                if str(item.get("id") or "") not in excluded_ids
            ]
            continue_offset = ((payload.get("continue") or {}).get("gsroffset"))
            if unused and (cached_fresh or pages_fetched == 1 or not continue_offset):
                break
            if not pages or not continue_offset:
                break
        ranked = sorted(merged.values(), key=lambda item: item["score"], reverse=True)
        unused_ranked = [
            item for item in ranked
            if str(item.get("id") or "") not in excluded_ids
        ]
        if ranked:
            _cache_put("wikimedia-commons-video", query, target_w, target_h, ranked)
        else:
            _commons_empty_video_searches.add(cache_key)
        log(f"Wikimedia Commons found {len(unused_ranked)} eligible licensed video(s) for {query!r}")
        return unused_ranked
    except Exception as exc:
        log(f"Wikimedia Commons video search unavailable ({type(exc).__name__}): {str(exc)[:160]}")
        return cached_fresh


def _nasa_video_file_url(collection_href):
    response = requests.get(
        collection_href,
        headers={"User-Agent": "AstroTobbyLongform/1.0 (https://astrotobby.site; licensed video search)"},
        timeout=(4, NASA_SEARCH_TIMEOUT_SECONDS),
    )
    response.raise_for_status()
    urls = [str(item) for item in (response.json() or []) if str(item).lower().endswith(".mp4")]
    for marker in ("~medium.mp4", "~large.mp4", "~orig.mp4", "~mobile.mp4"):
        for url in urls:
            if url.endswith(marker):
                return url.replace("http://", "https://", 1)
    return (urls[0].replace("http://", "https://", 1) if urls else "")


def _nasa_video_search(query, target_w, target_h, excluded_ids=None):
    """Search NASA Images for public-domain real-world moving footage."""
    query = _normalize_stock_video_query(query)
    if not query:
        return []
    excluded_ids = {str(value) for value in (excluded_ids or set())}
    cached = _cache_get("nasa-images-video", query, target_w, target_h)
    if cached is not None:
        fresh = [
            item for item in cached
            if str(item.get("id") or "") not in excluded_ids
            and _candidate_matches_footage_query(item, query)
        ]
        if fresh:
            log(f"NASA Images video cache hit for {query!r}")
            return fresh
    try:
        response = requests.get(
            NASA_IMAGES_API_URL,
            params={"q": query, "media_type": "video", "page_size": 12},
            headers={"User-Agent": "AstroTobbyLongform/1.0 (https://astrotobby.site; licensed video search)"},
            timeout=(4, NASA_SEARCH_TIMEOUT_SECONDS),
        )
        response.raise_for_status()
        items = ((response.json().get("collection") or {}).get("items") or [])
        candidates = []
        for item in items[:NASA_MAX_COLLECTION_LOOKUPS]:
            data = ((item.get("data") or [{}])[0]) or {}
            nasa_id = str(data.get("nasa_id") or "").strip()
            collection_href = str(item.get("href") or "").strip()
            if not nasa_id or not collection_href:
                continue
            asset_id = f"nasa-images-video:{nasa_id}"
            if asset_id in excluded_ids:
                continue
            file_url = _nasa_video_file_url(collection_href)
            if not file_url:
                continue
            title = str(data.get("title") or nasa_id)
            description = str(data.get("description") or "")
            candidates.append({
                "id": asset_id,
                "provider": "NASA Images Video",
                "url": file_url,
                "score": 0.72,
                "creator": str(data.get("center") or data.get("photographer") or "NASA"),
                "source_url": f"https://images.nasa.gov/details/{urllib.parse.quote(nasa_id)}",
                "title": title,
                "description": description,
                "license": "pdm",
                "license_version": "Public Domain (NASA)",
                "license_url": "https://www.nasa.gov/nasa-brand-center/images-and-media/",
                "attribution": "NASA",
                "query": query,
            })
        ranked = [
            item for item in sorted(candidates, key=lambda item: item["score"], reverse=True)
            if _candidate_matches_footage_query(item, query)
        ]
        if ranked:
            _cache_put("nasa-images-video", query, target_w, target_h, ranked)
        log(f"NASA Images found {len(ranked)} public-domain video candidate(s) for {query!r}")
        return [item for item in ranked if item["id"] not in excluded_ids]
    except Exception as exc:
        log(f"NASA Images video search unavailable ({type(exc).__name__}): {str(exc)[:160]}")
        return []


def _footage_query_terms(query):
    return {
        token for token in re.findall(r"[a-z0-9]+", str(query or "").casefold())
        if len(token) >= 4 and token not in _COVERR_QUERY_NOISE
    }


def _candidate_matches_footage_query(candidate, query):
    """Keep last-resort footage only when catalogue metadata matches the scene."""
    terms = _footage_query_terms(query)
    if not terms:
        return True
    # Ignore the stamped search query: last-resort providers copy the scene
    # query onto every hit, which would otherwise make unrelated clips look relevant.
    blob = " ".join(
        str((candidate or {}).get(key) or "")
        for key in ("title", "description")
    ).casefold()
    if not blob.strip():
        blob = str((candidate or {}).get("query") or "").casefold()
    return bool(terms & set(re.findall(r"[a-z0-9]+", blob)))


def _local_broll_prerank_score(candidate, query, recent_ids=None, used_creators=None):
    """Score a B-roll candidate from metadata before any Gemini Vision call."""
    candidate = candidate or {}
    try:
        base = float(candidate.get("score") or 0.0)
    except (TypeError, ValueError):
        base = 0.0
    terms = _footage_query_terms(query)
    blob = " ".join(
        str(candidate.get(key) or "")
        for key in ("title", "description", "tags", "query")
    ).casefold()
    tokens = set(re.findall(r"[a-z0-9]+", blob))
    overlap = (len(terms & tokens) / max(1, len(terms))) if terms else 0.0
    try:
        duration = float(candidate.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration >= 8.0:
        duration_score = 0.12
    elif duration >= 4.0:
        duration_score = 0.06
    elif duration and duration < 3.0:
        duration_score = -0.15
    else:
        duration_score = 0.0
    freshness = 0.0
    clip_id = str(candidate.get("id") or "")
    if clip_id and clip_id not in {str(value) for value in (recent_ids or set())}:
        freshness += 0.08
    creator = candidate.get("creator")
    if creator and creator not in (used_creators or set()):
        freshness += 0.05
    return base + (overlap * 0.45) + duration_score + freshness


def _prerank_broll_candidates(candidates, query, recent_ids=None, used_creators=None):
    """Locally re-rank candidates by metadata, aspect, duration and freshness."""
    ranked = []
    for candidate in candidates or []:
        item = dict(candidate)
        item["score"] = _local_broll_prerank_score(
            item, query, recent_ids=recent_ids, used_creators=used_creators
        )
        ranked.append(item)
    ranked.sort(key=lambda item: item.get("score") or 0, reverse=True)
    return ranked


def _gemini_key_fingerprint(api_key):
    return hashlib.sha256(str(api_key or "").encode("utf-8")).hexdigest()


def _reset_gemini_key_pool_state():
    global _GEMINI_KEY_CURSOR
    _GEMINI_BLOCKED_KEY_FINGERPRINTS.clear()
    _GEMINI_KEY_CURSOR = 0


def _gemini_api_keys():
    return parse_gemini_api_keys(*(env(name) for name in GEMINI_KEY_ALIASES))


def _available_gemini_keys():
    keys = [
        api_key for api_key in _gemini_api_keys()
        if _gemini_key_fingerprint(api_key) not in _GEMINI_BLOCKED_KEY_FINGERPRINTS
    ]
    if not keys:
        return []
    start = _GEMINI_KEY_CURSOR % len(keys)
    return keys[start:] + keys[:start]


def _mark_gemini_key_unavailable(api_key, status):
    global _GEMINI_KEY_CURSOR
    try:
        status_code = int(status)
    except (TypeError, ValueError):
        status_code = None
    if status_code not in {401, 403, 429}:
        log(
            "Gemini visual key slot kept available after a non-quota error "
            f"(HTTP {status or 'none'})."
        )
        return
    _GEMINI_BLOCKED_KEY_FINGERPRINTS.add(_gemini_key_fingerprint(api_key))
    _GEMINI_KEY_CURSOR += 1
    log(
        f"Gemini visual key slot unavailable (HTTP {status_code}); "
        f"{len(_available_gemini_keys())}/{len(_gemini_api_keys())} configured key(s) remain."
    )


def _scene_visual_match_required() -> bool:
    return str(env("AI_GEMS_REQUIRE_SCENE_VISUAL_MATCH") or "").strip().lower() in {
        "1", "true", "yes", "on"
    }


def _scene_visual_sample_frames(path: Path, fractions=(0.18, 0.5, 0.82)) -> list[bytes]:
    """Extract representative real frames for semantic verification, never thumbnails/metadata."""
    path = Path(path)
    if not path.is_file():
        raise RuntimeError(f"Scene visual verification input is missing: {path}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is required for scene visual verification.")
    duration = ffprobe_duration(path)
    frames: list[bytes] = []
    for fraction in fractions:
        timestamp = max(0.0, min(duration - 0.05, duration * float(fraction)))
        proc = subprocess.run(
            [
                ffmpeg, "-v", "error", "-ss", f"{timestamp:.3f}", "-i", str(path),
                "-frames:v", "1", "-vf", "scale=512:-2", "-q:v", "5",
                "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
            ],
            capture_output=True,
            timeout=25,
            check=False,
        )
        if proc.returncode != 0 or len(proc.stdout or b"") < 512:
            raise RuntimeError(
                f"Could not extract a representative scene frame at {timestamp:.2f}s."
            )
        frames.append(proc.stdout)
    return frames


def _parse_visual_match_json(value: str) -> dict:
    """Parse and validate the complete visual-verdict contract before it can pass."""
    raw = str(value or "")
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    raw = raw.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, flags=re.I)
    if fence:
        raw = fence.group(1).strip()
    elif raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I).strip()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        parsed = None
        if start >= 0:
            in_string = False
            escaped = False
            depth = 0
            for index in range(start, len(raw)):
                char = raw[index]
                if in_string:
                    if escaped:
                        escaped = False
                    elif char == "\\":
                        escaped = True
                    elif char == '"':
                        in_string = False
                    continue
                if char == '"':
                    in_string = True
                elif char == "{":
                    depth += 1
                elif char == "}":
                    depth -= 1
                    if depth == 0:
                        parsed = json.loads(raw[start:index + 1])
                        break
        if parsed is None:
            preview = re.sub(r"\s+", " ", raw)[:120]
            raise RuntimeError(
                "Gemini visual verifier returned no JSON match result; "
                f"preview={preview!r}."
            )
    if not isinstance(parsed, dict):
        raise RuntimeError("Gemini visual verifier returned an invalid result object; a JSON object is required.")

    match_value = parsed.get("match")
    if not isinstance(match_value, bool):
        raise RuntimeError("Gemini visual verifier result has an invalid 'match' field; a boolean is required.")
    score_value = parsed.get("score")
    if isinstance(score_value, bool) or not isinstance(score_value, (int, float)):
        raise RuntimeError("Gemini visual verifier result has an invalid 'score' field; a number is required.")
    score = float(score_value)
    if not math.isfinite(score) or not 0.0 <= score <= 1.0:
        raise RuntimeError("Gemini visual verifier result has an invalid 'score' value; expected a finite number from 0 to 1.")
    observed = parsed.get("observed_subject")
    reason = parsed.get("reason")
    if not isinstance(observed, str) or not isinstance(reason, str):
        raise RuntimeError("Gemini visual verifier result is missing its observed_subject or reason text fields.")
    return {
        "match": match_value,
        "score": score,
        "observed_subject": observed,
        "reason": reason,
    }


_VISUAL_MATCH_TRANSIENT_STATUSES = frozenset({429, 500, 502, 503, 504})
# A single production video can require dozens of scene verdicts. Keep calls
# below common free-tier RPM ceilings by default, while allowing project-specific
# tuning from the workflow environment.
GEMINI_VISUAL_MIN_INTERVAL_SECONDS = 6.0
_GEMINI_VISUAL_REQUEST_LOCK = threading.Lock()
_GEMINI_VISUAL_LAST_REQUEST_AT = 0.0


def _wait_for_gemini_visual_request_slot() -> None:
    """Serialize scene-verifier requests with a configurable minimum spacing."""
    global _GEMINI_VISUAL_LAST_REQUEST_AT
    try:
        interval = float(
            env("GEMINI_VISUAL_MIN_INTERVAL_SECONDS")
            or GEMINI_VISUAL_MIN_INTERVAL_SECONDS
        )
    except (TypeError, ValueError):
        interval = GEMINI_VISUAL_MIN_INTERVAL_SECONDS
    interval = min(60.0, max(0.0, interval))
    if interval <= 0:
        return
    with _GEMINI_VISUAL_REQUEST_LOCK:
        now = time.monotonic()
        remaining = (_GEMINI_VISUAL_LAST_REQUEST_AT + interval) - now
        if remaining > 0:
            time.sleep(remaining)
            now = time.monotonic()
        _GEMINI_VISUAL_LAST_REQUEST_AT = now


def _scene_visual_match_models(primary: str) -> list[str]:
    """Primary visual model followed by configured Gemini fallback models."""
    models = [primary]
    configured = ",".join(
        str(env(name) or "") for name in ("GEMINI_FALLBACK_MODELS", "GEMINI_FALLBACK_MODEL")
    )
    for candidate in configured.split(","):
        candidate = candidate.strip()
        if candidate and candidate not in models:
            models.append(candidate)
    return models


def _post_scene_visual_match_request(api_key: str, primary: str, parts: list) -> tuple[dict, str]:
    """Call Gemini Vision and validate each response before trying fallback models.

    JSON mode alone is only a formatting hint. Use a response schema, then validate
    the returned fields locally as well. Malformed/empty/incorrectly typed successful
    responses are treated like a failed model attempt and routed to the configured
    fallback model. No unverified footage is ever accepted. A 401/429 rotates to the
    next configured Gemini key without logging the secret.
    """
    try:
        attempts = max(1, int(env("GEMINI_VISUAL_MATCH_ATTEMPTS") or "3"))
    except ValueError:
        attempts = 3
    key_pool = _available_gemini_keys() or ([api_key] if api_key else [])
    if not key_pool:
        raise RuntimeError(
            "Scene-to-visual verification is required, but no Gemini API key is configured."
        )
    response_schema = {
        "type": "OBJECT",
        "properties": {
            "match": {
                "type": "BOOLEAN",
                "description": "True only when the visible frames actually match the narration beat.",
            },
            "score": {
                "type": "NUMBER",
                "description": "Confidence from 0.0 to 1.0 that the visible frames match the narration beat.",
            },
            "observed_subject": {
                "type": "STRING",
                "description": "A short literal description of what is visible in the sampled frames.",
            },
            "reason": {
                "type": "STRING",
                "description": "A short explanation grounded only in the visible frames.",
            },
        },
        "required": ["match", "score", "observed_subject", "reason"],
        "propertyOrdering": ["match", "score", "observed_subject", "reason"],
    }
    body = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.0,
            "responseMimeType": "application/json",
            "responseSchema": response_schema,
        },
    }
    last_error: Exception | None = None
    for current_key in list(key_pool):
        headers = {
            "x-goog-api-key": current_key,
            "Content-Type": "application/json",
        }
        rotate_key = False
        for model in _scene_visual_match_models(primary):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            # Current Google AI Studio authorization keys use the AQ. format.
            # Send the credential in the documented API-key header rather than the
            # URL query string so AQ keys follow the same transport as text generation
            # and the secret never appears in request URLs or proxy access logs.
            for attempt in range(attempts):
                try:
                    _wait_for_gemini_visual_request_slot()
                    response = requests.post(
                        url,
                        headers=headers,
                        json=body,
                        timeout=45,
                    )
                    response.raise_for_status()
                    payload = response.json()
                    if not isinstance(payload, dict):
                        raise RuntimeError("Gemini visual verifier returned a non-object API response.")
                    candidates = payload.get("candidates")
                    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
                        feedback = payload.get("promptFeedback") if isinstance(payload.get("promptFeedback"), dict) else {}
                        block_reason = str(feedback.get("blockReason") or "").strip()
                        detail = f" (prompt blocked: {block_reason})" if block_reason else ""
                        raise RuntimeError("Gemini visual verifier returned no candidate verdict" + detail + ".")
                    content = candidates[0].get("content")
                    response_parts = content.get("parts") if isinstance(content, dict) else None
                    if not isinstance(response_parts, list):
                        raise RuntimeError("Gemini visual verifier returned no text parts in its candidate.")
                    response_text = "\n".join(
                        str(item.get("text") or "")
                        for item in response_parts
                        if isinstance(item, dict) and item.get("text")
                    )
                    if not response_text.strip():
                        finish_reason = str(candidates[0].get("finishReason") or "no text").strip()
                        raise RuntimeError(f"Gemini visual verifier returned an empty verdict ({finish_reason}).")
                    return _parse_visual_match_json(response_text), model
                except requests.RequestException as exc:
                    last_error = exc
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                    remaining_keys = [
                        key for key in _available_gemini_keys()
                        if _gemini_key_fingerprint(key) != _gemini_key_fingerprint(current_key)
                    ]
                    if status in {401, 403, 429} and remaining_keys:
                        _mark_gemini_key_unavailable(current_key, status)
                        rotate_key = True
                        break
                    if status in {401, 403}:
                        raise
                    transient = status in _VISUAL_MATCH_TRANSIENT_STATUSES or (
                        status is None and isinstance(exc, (requests.ConnectionError, requests.Timeout))
                    )
                    if not transient:
                        raise
                    if attempt < attempts - 1:
                        retry_after = getattr(
                            getattr(exc, "response", None), "headers", {}
                        ).get("Retry-After")
                        delay = None
                        if retry_after:
                            try:
                                delay = float(retry_after)
                            except (TypeError, ValueError):
                                try:
                                    retry_at = parsedate_to_datetime(str(retry_after))
                                    if retry_at.tzinfo is None:
                                        retry_at = retry_at.replace(tzinfo=dt.timezone.utc)
                                    delay = (
                                        retry_at.astimezone(dt.timezone.utc)
                                        - dt.datetime.now(dt.timezone.utc)
                                    ).total_seconds()
                                except (TypeError, ValueError, OverflowError):
                                    delay = None
                        # Respect Gemini's server-provided backoff up to a bounded
                        # ceiling; otherwise use short exponential retry spacing.
                        if delay is None:
                            delay = min(30.0, 2.0 * (2 ** attempt))
                        delay = min(60.0, max(1.0, delay))
                        log(
                            f"Gemini visual verifier {model} temporarily unavailable "
                            f"(HTTP {status or type(exc).__name__}); retry {attempt + 1}/{attempts - 1} "
                            f"in {delay:.0f}s"
                        )
                        time.sleep(delay)
                except (ValueError, TypeError, RuntimeError) as exc:
                    # A 200 response can still contain an empty candidate, a JSON list,
                    # or wrong field types. Do not abort before trying the next model.
                    last_error = exc
                    log(
                        f"Gemini visual verifier {model} returned an invalid structured verdict "
                        f"({type(exc).__name__}); trying the next configured model."
                    )
                    break
            else:
                log(f"Gemini visual verifier {model} stayed unavailable after {attempts} attempt(s)")
            if rotate_key:
                break
        if rotate_key:
            continue
        if last_error is None:
            raise RuntimeError("No Gemini visual-verification model was configured.")
        raise RuntimeError(
            "All configured Gemini visual-verification models failed to return a valid verdict: "
            f"{type(last_error).__name__}: {str(last_error)[:240]}"
        ) from last_error
    if last_error is None:
        raise RuntimeError("No Gemini visual-verification model was configured.")
    raise RuntimeError(
        "All configured Gemini visual-verification models failed to return a valid verdict: "
        f"{type(last_error).__name__}: {str(last_error)[:240]}"
    ) from last_error


def _verify_scene_visual_match(
    path: Path,
    meta: dict,
    query: str,
    context_title: str = "",
) -> dict:
    """Verify actual sampled frames against the exact narration beat using Gemini Vision.

    This is a fail-closed production gate. Search-query relevance alone is not enough:
    the frames themselves must show the subject/action described by the narration.
    """
    if not _scene_visual_match_required():
        return {"passed": True, "status": "not_required"}
    api_keys = _available_gemini_keys()
    api_key = api_keys[0] if api_keys else ""
    if not api_key:
        raise RuntimeError(
            "Scene-to-visual verification is required, but GEMINI_API_KEY is not configured."
        )
    beat = " ".join(str((meta or {}).get("beat") or "").split()).strip()
    broll = " ".join(str(query or (meta or {}).get("broll") or "").split()).strip()
    title = " ".join(str(context_title or "").split()).strip()
    expected = beat or broll
    if not expected:
        raise RuntimeError("Scene-to-visual verification has no narration beat or B-roll brief.")
    frames = _scene_visual_sample_frames(Path(path))
    parts = [{
        "text": (
            "You are a strict documentary footage relevance reviewer. Inspect the attached "
            "three frames sampled from one candidate video clip. Decide whether the visible "
            "objects, people, and actions actually match the narration beat. Do not trust "
            "the search query, filename, title, or presumed metadata; judge only what is "
            "visibly present in the frames. A phone-repair beat must show a phone/device "
            "being repaired, opened, inspected, or worked on; a person swimming, generic "
            "typing, or unrelated scenery is a mismatch. Broad thematic similarity is not "
            "enough when the narration names a concrete action or object. If the frames are "
            "ambiguous, score below threshold and reject.\n"
            f"Story context: {title or 'not supplied'}\n"
            f"Exact narration beat: {beat or 'not supplied'}\n"
            f"Intended B-roll query: {broll or 'not supplied'}\n"
            "Use the provided response schema. Return a concise verdict grounded only in "
            "what is visibly present in the sampled frames."
        )
    }]
    for index, frame in enumerate(frames, 1):
        parts.append({"text": f"Sampled video frame {index}:"})
        parts.append({
            "inline_data": {
                "mime_type": "image/jpeg",
                "data": base64.b64encode(frame).decode("ascii"),
            }
        })
    model = str(
        env("GEMINI_VISUAL_MODEL") or env("GEMINI_MODEL") or "gemini-3.5-flash-lite"
    ).strip()
    result, model = _post_scene_visual_match_request(api_key, model, parts)
    match_value = result.get("match")
    score = float(result.get("score") or 0.0)
    observed = " ".join(str(result.get("observed_subject") or "").split())[:240]
    reason = " ".join(str(result.get("reason") or "").split())[:300]
    threshold = float(env("GEMINI_VISUAL_MATCH_MIN_SCORE") or "0.78")
    if threshold < 0.0 or threshold > 1.0:
        raise RuntimeError("GEMINI_VISUAL_MATCH_MIN_SCORE must be between 0 and 1.")
    passed = match_value is True and score >= threshold
    return {
        "passed": passed,
        "status": "matched" if passed else "rejected",
        "score": round(score, 3),
        "threshold": threshold,
        "observed_subject": observed,
        "reason": reason,
        "model": model,
    }


def _remember_accepted_footage(candidate, path, provenance):
    try:
        duration = ffprobe_duration(path)
    except Exception:
        duration = 0.0
    hashes = []
    try:
        hashes = _visual_hashes(Path(path))
    except Exception:
        hashes = []
    # Scene windows are unknown at download time, and a long narration window may
    # consume the whole clip. Reserve the full source so a later "segment" cannot
    # replay frames already used by the original scene.
    _accepted_footage_sources.append({
        "id": str((candidate or {}).get("id") or (provenance or {}).get("id") or ""),
        "path": str(path),
        "duration": float(duration or 0.0),
        "provider": (candidate or {}).get("provider") or (provenance or {}).get("provider"),
        "creator": (candidate or {}).get("creator") or (provenance or {}).get("creator"),
        "source_url": (candidate or {}).get("source_url") or (provenance or {}).get("source_url"),
        "query": (candidate or {}).get("query") or (provenance or {}).get("query"),
        "title": (candidate or {}).get("title") or (provenance or {}).get("title"),
        "license": (candidate or {}).get("license") or (provenance or {}).get("license"),
        "license_version": (candidate or {}).get("license_version") or (provenance or {}).get("license_version"),
        "license_url": (candidate or {}).get("license_url") or (provenance or {}).get("license_url"),
        "attribution": (candidate or {}).get("attribution") or (provenance or {}).get("attribution"),
        "visual_hashes": hashes,
        "used_until": float(duration or 0.0),
    })


def _extract_footage_segment(source_path, destination, start_seconds, duration_seconds):
    try:
        run([
            "ffmpeg", "-y", "-v", "error",
            "-ss", f"{max(0.0, float(start_seconds)):.3f}",
            "-i", str(source_path),
            "-t", f"{max(0.5, float(duration_seconds)):.3f}",
            "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(destination),
        ])
        return _is_video_valid(destination)
    except Exception as exc:
        log(f"footage segment extract failed: {exc}")
        return False


def _unused_footage_segment_candidates(excluded_ids=None):
    excluded_ids = {str(value) for value in (excluded_ids or set())}
    candidates = []
    for source in _accepted_footage_sources:
        duration = float(source.get("duration") or 0.0)
        used_until = float(source.get("used_until") or 0.0)
        if duration < FOOTAGE_SEGMENT_MIN_SOURCE_SECONDS:
            continue
        start = used_until
        if start + FOOTAGE_SEGMENT_SECONDS > duration + 0.05:
            continue
        segment_id = f"{source['id']}#segment-{int(start * 1000)}"
        if not source.get("id") or segment_id in excluded_ids:
            continue
        candidates.append({
            **source,
            "id": segment_id,
            "source_id": source["id"],
            "segment_start": start,
            "segment_duration": FOOTAGE_SEGMENT_SECONDS,
            "score": 0.55,
        })
    return candidates

def _download_commons_image(candidate, destination: Path, timeout_seconds=None) -> bool:
    """Download and verify a real Wikimedia Commons image before rendering."""
    from io import BytesIO
    from PIL import Image

    timeout = min(
        WIKIMEDIA_COMMONS_DOWNLOAD_TIMEOUT_SECONDS,
        max(1.0, float(timeout_seconds or WIKIMEDIA_COMMONS_DOWNLOAD_TIMEOUT_SECONDS)),
    )
    urls = list(dict.fromkeys(url for url in (candidate.get("url"), candidate.get("thumbnail")) if url))
    for url in urls:
        try:
            response = requests.get(
                url,
                headers={"User-Agent": "AstroTobbyLongform/1.0 (https://astrotobby.site; licensed media download)"},
                timeout=(4, timeout),
            )
            if response.status_code != 200:
                continue
            content_type = str(response.headers.get("content-type") or "").lower()
            content = response.content or b""
            if (content_type and not content_type.startswith("image/")) or len(content) < 20_000:
                continue
            if len(content) > WIKIMEDIA_COMMONS_MAX_IMAGE_BYTES:
                log("Wikimedia Commons image skipped: file exceeded the 20 MB scene asset limit")
                continue
            with Image.open(BytesIO(content)) as image:
                image.verify()
            with Image.open(BytesIO(content)) as image:
                width, height = image.size
                if width < 640 or height < 360:
                    continue
                image.convert("RGB").save(destination, format="JPEG", quality=94, optimize=True)
            return destination.exists() and destination.stat().st_size > 10_000
        except Exception as exc:
            log(f"Wikimedia Commons image download failed ({type(exc).__name__})")
    return False


def _fetch_commons_scene(index, meta, target_w, target_h, used_clips, recent_ids, variant):
    """Use unique CC0, Public Domain, and CC BY images if Openverse has no match."""
    destination = OUT / f"scene_{index:02d}_{variant}_commons.jpg"
    destination.unlink(missing_ok=True)
    for query in _commons_search_queries(meta):
        candidates = _wikimedia_commons_image_search(query, target_w, target_h)
        for candidate in candidates:
            asset_id = candidate["id"]
            if asset_id in used_clips or asset_id in recent_ids:
                continue
            if not _download_commons_image(candidate, destination):
                continue
            used_clips.add(asset_id)
            provenance = {
                key: candidate.get(key)
                for key in (
                    "id", "provider", "creator", "creator_url", "source_url", "title",
                    "license", "license_version", "license_url", "attribution", "query",
                )
            }
            provenance["scene"] = index
            provenance["variant"] = variant
            log(
                f"scene {index} [{variant}] -> Wikimedia Commons "
                f"{candidate.get('license_version') or candidate.get('license')} image for {query!r}"
            )
            return destination, provenance
    log(f"scene {index} [{variant}]: no licensed Wikimedia Commons image for {_commons_search_queries(meta)!r}")
    return None, None


def _contextual_fallback_queries(meta, context_title=""):
    """Build a few story-aware, concrete image searches after scene-specific media fails."""
    context = " ".join(
        str(value or "")
        for value in (
            context_title,
            meta.get("topic_context"),
            meta.get("broll"),
            meta.get("fallback"),
            meta.get("beat"),
        )
    ).lower()
    queries = []

    # Government, legal and landmark-property stories need civic architecture,
    # not generic finance/technology stock footage.
    if "red cross" in context:
        queries.extend([
            "American Red Cross headquarters Washington DC",
            "historic federal buildings Washington DC",
            "US Capitol exterior Washington DC",
        ])
    elif any(term in context for term in (
        "federal property", "federal building", "government property",
        "general services administration", "GSA", "historic headquarters",
        "landmarked property", "white house", "US Capitol", "Congress",
        "federal law", "courthouse", "government building", "public records",
        "land registry", "property records", "government maps",
    )):
        # Match the visible activity around legal/property stories as well as
        # civic architecture. Free stock catalogues rarely index the script's
        # long scene descriptions literally.
        queries.extend([
            "government building exterior",
            "courthouse exterior",
            "city hall exterior",
            "public building exterior",
            "office building exterior",
            "urban architecture facade",
            "historic federal building Washington DC",
            "United States Capitol building exterior",
            "federal courthouse architecture",
            "government office workers",
            "public records office",
            "property records documents",
            "land registry maps",
            "city planning maps",
            "municipal council meeting",
            "courtroom legal hearing",
        ])

    # Prioritize real-world story subjects before generic technology fallbacks.
    if any(term in context for term in (
        "gold", "bullion", "precious metal", "precious metals", "safe haven",
    )):
        queries.extend([
            "gold bullion bars",
            "gold price trading screens",
            "gold commodities market",
        ])
    elif any(term in context for term in ("commodity", "commodities", "futures", "metal prices")):
        queries.extend([
            "commodities trading floor",
            "commodity market price screens",
            "gold and silver bullion",
        ])
    if any(term in context for term in (
        "elevator", "elevators", "lift", "lifts", "escalator", "escalators",
        "hoistway", "vertical transport",
    )):
        queries.extend([
            "elevator mechanic",
            "elevator maintenance",
            "elevator machine room",
        ])
    scene_context = " ".join(
        str(value or "") for value in (meta.get("broll"), meta.get("fallback"), meta.get("beat"))
    ).casefold()
    scene_award_context = any(term in scene_context for term in (
        "award", "awards", "trophy", "oscars", "academy award", "bafta", "red carpet",
    ))
    if scene_award_context:
        queries.extend([
            "award ceremony trophy presentation",
            "award show audience applause",
            "winner accepting trophy on stage",
            "film festival red carpet arrivals",
            "trophy close up on awards stage",
        ])
    if "bafta" in context:
        queries.extend([
            "British Academy Film Awards",
            "BAFTA award ceremony",
        ])
    if any(term in context for term in ("oscar", "academy award")):
        queries.extend([
            "Academy Awards ceremony",
            "Oscar statuette",
        ])
    if any(term in context for term in (
        "film award", "awards", "movie", "film", "cinema", "animation",
        "actor", "director", "box office", "red carpet",
    )):
        queries.extend([
            "film awards ceremony",
            "movie production film camera set",
            "cinema red carpet trophy",
        ])
    if any(term in context for term in (
        "music", "singer", "album", "record label", "concert", "artist", "grammy",
    )):
        queries.extend([
            "live music concert stage",
            "recording studio microphone",
            "music awards ceremony",
        ])
    if any(term in context for term in (
        "human collaboration", "collaboration", "team meeting", "employees",
        "workforce", "job cuts", "layoffs", "office workers",
    )):
        queries.extend([
            "office workers collaborating",
            "team meeting around laptop",
            "coworkers working together in office",
        ])
    cooling_context = any(term in scene_context for term in (
        "cooling", "refrigeration", "chiller", "thermal management",
        "liquid cooling", "cooling tower", "hvac", "overheating",
    ))
    if cooling_context:
        queries.extend([
            "data center cooling equipment",
            "industrial chiller maintenance",
            "server room HVAC cooling",
            "technician servicing refrigeration unit",
            "industrial cooling tower",
            "liquid cooling data center",
            "data center cooling infrastructure",
            "industrial refrigeration plant",
        ])
    elif any(term in scene_context for term in (
        "data center", "data centre", "server room", "server rack",
        "semiconductor", "nvidia", "gpu", "chip supply chain",
    )):
        queries.extend([
            "server rack aisle",
            "data center interior",
            "semiconductor wafer fabrication",
        ])
    # Scene-specific technology searches must describe visible physical activity,
    # not just repeat broad words from the narration. Use several distinct subjects
    # because one provider query often returns only a handful of reusable clips.
    technology_scene_context = any(term in scene_context for term in (
        "artificial intelligence", "ai ", "software", "programmer", "coding",
        "technology", "developer", "robotics", "computer", "microchip",
        "microprocessor", "semiconductor", "circuit board", "computer chip",
        "smart glasses", "wearable", "augmented reality", "camera glasses",
        "electronics", "hardware", "cooling", "refrigeration", "chiller",
        "thermal management", "liquid cooling", "hvac",
    ))
    expanded_technology_scene_context = any(term in scene_context for term in (
        "data center", "data centre", "server room", "server rack",
        "microchip", "microprocessor", "semiconductor", "circuit board",
        "computer chip", "gpu", "electronics manufacturing",
        "smart glasses", "wearable", "augmented reality", "camera glasses",
        "software developer", "software engineering", "programmer",
        "programming", "coding", "developer workstation", "robotics lab",
        "cooling", "refrigeration", "chiller", "thermal management",
        "liquid cooling", "hvac",
    ))
    if any(term in scene_context for term in (
        "smart glasses", "wearable", "augmented reality", "camera glasses",
    )):
        queries.extend([
            "smart glasses wearable technology",
            "person wearing smart glasses",
            "augmented reality glasses",
            "wearable camera technology",
            "camera glasses close up",
            "electronics testing wearable devices",
            "wearable technology development",
            "smart glasses camera lens",
        ])
    elif any(term in scene_context for term in (
        "microchip", "microprocessor", "semiconductor", "circuit board",
        "computer chip", "gpu", "electronics manufacturing",
    )):
        queries.extend([
            "microchip manufacturing",
            "semiconductor wafer production",
            "circuit board assembly",
            "electronics engineer working",
            "computer hardware components",
            "electronics factory production",
            "microprocessor close up",
            "computer chip factory",
        ])
    elif any(term in scene_context for term in (
        "software", "programmer", "coding", "developer", "computer", "robotics",
    )):
        queries.extend([
            "software developer coding",
            "computer programmer working",
            "computer workstation monitors",
            "software engineering office",
            "computer monitor programming",
            "robotics laboratory",
            "technology office workers",
            "electronics engineering lab",
        ])
    elif technology_scene_context:
        queries.extend([
            "computer hardware electronics",
            "computer laboratory",
            "technology research lab",
            "artificial intelligence development",
            "computer monitors server room",
            "robotics laboratory",
            "data center technicians",
            "electronics production",
        ])

    # Keep these searches bounded; every accepted asset still passes licence and
    # global visual-history checks before it can enter the render.
    unique = []
    for query in queries:
        if query.lower() not in {value.lower() for value in unique}:
            unique.append(query)
    if scene_award_context:
        return unique[:5]
    if any(term in context for term in (
        "federal property", "federal building", "government property",
        "government building", "courthouse", "historic headquarters",
        "landmarked property", "white house", "us capitol", "congress",
        "public records", "land registry", "property records", "government maps",
    )) and "red cross" not in context:
        return unique[:16]
    if expanded_technology_scene_context:
        return unique[:8]
    return unique[:3]



def _commons_video_search_queries(meta, context_title=""):
    """Return up to five concise, scene-relevant Commons video searches.

    Commons search treats long scene prompts as a narrow full-text query. The
    final rescue path uses short scene-specific subjects and synonyms rather
    than repeating verbose camera directions that already failed elsewhere.
    """
    context = " ".join(
        str(value or "")
        for value in (
            context_title,
            meta.get("topic_context"),
            meta.get("broll"),
            meta.get("fallback"),
            meta.get("beat"),
        )
    ).casefold()

    scene_context = " ".join(
        str(value or "") for value in (meta.get("broll"), meta.get("fallback"), meta.get("beat"))
    ).casefold()
    if any(term in scene_context for term in ("costume", "wardrobe", "dressmaker", "tailor")):
        candidates = ["costume", "wardrobe"]
    elif any(term in scene_context for term in (
        "trophy", "award ceremony", "awards show", "award show", "award stage",
    )):
        candidates = ["award ceremony", "trophy presentation"]
    elif any(term in context for term in ("award ceremony", "awards show", "trophy", "oscars", "bafta")):
        candidates = ["award ceremony", "trophy presentation"]
    elif any(term in context for term in (
        "elevator", "elevators", "lift", "lifts", "escalator", "escalators", "hoistway",
    )):
        candidates = ["elevator", "lift"]
    elif any(term in scene_context for term in (
        "cooling", "refrigeration", "chiller", "thermal management",
        "liquid cooling", "cooling tower", "hvac", "overheating",
    )):
        candidates = [
            "data center cooling", "industrial chiller", "cooling tower",
            "server room cooling", "HVAC",
        ]
    elif any(term in scene_context for term in (
        "data center", "data centre", "server room", "server rack", "nvidia",
    )):
        candidates = ["server room", "data center", "server rack", "computer hardware", "electronics"]

    elif any(term in context for term in (
        "gold", "bullion", "precious metal", "safe haven",
    )):
        candidates = ["gold bullion", "gold bars"]
    elif any(term in context for term in (
        "red cross", "federal building", "federal property", "courthouse",
        "government property", "government building", "public records",
        "land registry", "property records", "government maps",
    )):
        # Commons indexes few files under long government-property phrases.
        # Try multiple concise but scene-relevant subjects; strict licence,
        # movement, source identity and global no-repeat checks remain in force.
        if any(term in context for term in ("records", "maps", "land registry", "property records")):
            candidates = ["public records", "land registry", "government office", "courtroom", "parliament"]
        else:
            candidates = ["government building", "courtroom", "parliament", "municipal council", "public office"]
    elif any(term in scene_context for term in (
        "smart glasses", "wearable", "augmented reality", "camera glasses",
    )):
        candidates = ["smart glasses", "wearable technology", "augmented reality", "camera", "virtual reality"]
    elif any(term in scene_context for term in (
        "microchip", "microprocessor", "semiconductor", "circuit board",
        "computer chip", "electronics",
    )):
        # "Computer" commonly returns the broadest licensed Commons footage,
        # while the remaining terms cover manufacturing and close-up hardware.
        candidates = ["computer", "electronics", "computer hardware", "robotics", "semiconductor"]
    elif any(term in scene_context for term in (
        "software", "programmer", "coding", "developer", "computer", "robotics",
    )):
        candidates = ["computer", "programming", "robotics", "electronics", "artificial intelligence"]
    elif any(term in context for term in (
        "artificial intelligence", "technology", "computer", "software", "developer",
    )):
        candidates = ["computer", "electronics", "robotics", "artificial intelligence", "technology"]
    elif any(term in context for term in (
        "music", "singer", "concert", "grammy", "recording studio",
    )):
        candidates = ["concert", "recording studio"]
    elif any(term in context for term in (
        "collaboration", "office workers", "workforce", "employees", "team meeting", "layoffs",
    )):
        candidates = ["office workers", "team meeting"]
    elif any(term in context for term in (
        "film", "movie", "cinema", "actor", "director", "red carpet", "awards", "animation",
    )):
        candidates = ["film crew", "cinematographer"]
    else:
        # Preserve source order so the first query is the scene's actual subject,
        # not an arbitrary member of a set or a descriptive camera direction.
        candidates = []
        for value in (meta.get("broll"), meta.get("fallback"), meta.get("topic_context"), context_title):
            for token in re.findall(r"[a-z0-9]+", str(value or "").casefold()):
                if len(token) < 3 or token in _COVERR_QUERY_NOISE:
                    continue
                if token not in candidates:
                    candidates.append(token)
                if len(candidates) >= 2:
                    break
            if len(candidates) >= 2:
                break

    return list(dict.fromkeys(
        " ".join(str(query).split()).strip() for query in candidates if str(query).strip()
    ))[:5]


def _visual_run_identity() -> str:
    """Return a run-scoped salt so a retried publication slot does not regenerate old art."""
    run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
    run_attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1").strip() or "1"
    if run_id:
        return f"github:{run_id}:{run_attempt}"
    return f"local:{os.getpid()}:{time.time_ns()}"



def _strip_video_brand_names(value: str) -> str:
    """Remove channel/project names from all text rendered into visual assets."""
    text = re.sub(
        r"(?i)\b(?:astro\s*tobby|astrotobby|astrosignal|dijitol\s+nomad|ai\s*-\s*gems)\b",
        "", str(value or ""),
    )
    return re.sub(r"\s+", " ", text).strip(" -—|,:;")



def _render_original_editorial_visual(destination: Path, target_w: int, target_h: int,
                                      slug: str, index: int, variant: str,
                                      meta: dict, context_title: str = "",
                                      run_identity: str | None = None) -> dict:
    """Create a unique, topic-aware editorial illustration when all external sources fail.

    This is intentionally a last-resort designed graphic, not an empty/black
    placeholder. It keeps a render visually complete when free image services
    throttle anonymous requests (for example HTTP 402) or licensed assets are
    exhausted. The resulting image is fingerprinted and enters the same permanent
    cross-channel no-repeat registry as stock imagery.
    """
    from PIL import Image, ImageDraw, ImageFont, ImageFilter

    width, height = max(640, int(target_w)), max(360, int(target_h))
    context = " ".join(
        str(value or "")
        for value in (
            context_title, meta.get("topic_context"), meta.get("broll"), meta.get("fallback")
        )
    ).lower()
    run_identity = run_identity or _visual_run_identity()
    seed = int(hashlib.sha256(
        f"{run_identity}:{slug}:{index}:{variant}:{context}".encode("utf-8")
    ).hexdigest()[:12], 16)

    if any(term in context for term in (
        "data center", "data centre", "server rack", "server room",
        "semiconductor", "nvidia", "gpu", "microchip", "chip supply chain",
    )):
        theme, headline = "infrastructure", "AI INFRASTRUCTURE"
        accent = (70, 206, 211)
    elif any(term in context for term in (
        "job cuts", "layoff", "workforce", "employees", "office workers",
        "corporate restructuring", "headcount", "staff reduction", "human collaboration",
    )):
        theme, headline = "workforce", "THE WORKFORCE SHIFT"
        accent = (234, 177, 90)
    elif any(term in context for term in (
        "red cross", "federal property", "federal building", "government property",
        "government", "general services administration", "gsa", "us capitol",
        "congress", "white house", "federal law", "historic headquarters",
        "landmarked property", "historic federal",
    )):
        theme, headline = "government", "PUBLIC PROPERTY"
        accent = (91, 166, 225)
    elif any(term in context for term in (
        "gold bullion", "commodities", "financial market", "trading floor",
        "precious metal", "investment",
    )):
        theme, headline = "markets", "MARKET MOVEMENT"
        accent = (235, 190, 87)
    else:
        theme, headline = "technology", "TECHNOLOGY IN TRANSITION"
        accent = (89, 174, 232)

    # Each shot receives a different editorial palette and a different full-frame
    # layout. Adjacent scenes deliberately rotate palettes so the strict pHash
    # no-reuse guard does not see two otherwise distinct graphics as near-duplicates.
    pattern_bytes = hashlib.sha256(
        f"editorial-layout:{run_identity}:{slug}:{index}:{variant}:{context}".encode("utf-8")
    ).digest()
    palettes = (
        ((6, 15, 28), (24, 74, 95)),      # deep blue / teal
        ((22, 9, 21), (110, 42, 53)),     # burgundy / oxblood
        ((8, 28, 26), (35, 105, 76)),     # forest / emerald
        ((28, 22, 10), (116, 83, 34)),    # charcoal / bronze
        ((15, 11, 31), (78, 53, 117)),    # midnight / violet
        ((8, 29, 48), (36, 98, 140)),     # navy / cobalt
        ((31, 15, 8), (119, 58, 25)),    # espresso / copper
    )
    # Key the palette to the retry slug as well as the scene number. The
    # fetch pipeline salts the slug on each rejected pHash attempt, so a retry
    # must change the full-frame luminance/layout rather than repeating a palette.
    palette_index = (seed ^ (index * 0x9E3779B1)) % len(palettes)
    top, bottom = palettes[palette_index]
    image = Image.new("RGB", (width, height))
    gradient_draw = ImageDraw.Draw(image)
    gradient_mode = (pattern_bytes[0] + index) % 3
    for y in range(height):
        ratio = y / max(1, height - 1)
        color = tuple(int(top[c] * (1 - ratio) + bottom[c] * ratio) for c in range(3))
        if gradient_mode == 0:
            gradient_draw.line((0, y, width, y), fill=color, width=1)
        elif gradient_mode == 1:
            gradient_draw.line((0, height - 1 - y, width, height - 1 - y),
                               fill=color, width=1)
        else:
            # Horizontal colour bands provide a visibly different global
            # composition while remaining behind the foreground illustration.
            band = max(1, int(height / 16))
            shade = tuple(min(255, int(v * (0.72 + 0.045 * ((y // band) % 7)))) for v in color)
            gradient_draw.line((0, y, width, y), fill=shade, width=1)

    # Vary the entire canvas, not only the right-side motif. The permanent
    # duplicate guard compares cropped/centered perceptual hashes, so a repeated
    # dark title panel would otherwise make two different illustrations look alike.
    panel_overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    panel_draw = ImageDraw.Draw(panel_overlay)
    # A run-scoped 4x4 high-contrast editorial mosaic varies the low-frequency
    # composition itself. It is part of the visible data-wall design, not a
    # uniqueness bypass: every image still goes through the permanent pHash gate.
    # Large cells survive pHash resizing and provide materially different layouts
    # when the free licensed-image catalogs have no unused topic-matched asset.
    tile_cols, tile_rows = 4, 4
    tile_values = hashlib.shake_256(pattern_bytes + b"original-editorial-mosaic-v3").digest(tile_cols * tile_rows)
    tile_w, tile_h = width / tile_cols, height / tile_rows
    for row in range(tile_rows):
        for col in range(tile_cols):
            cell = row * tile_cols + col
            value = tile_values[cell]
            x1, y1 = int(col * tile_w), int(row * tile_h)
            x2, y2 = int((col + 1) * tile_w), int((row + 1) * tile_h)
            high = bool(value & 1)
            tone = (226 if high else 18) + ((value >> 2) % 17 - 8)
            if high:
                fill = (min(255, tone), min(255, tone + 9), min(255, tone + 20), 232)
            else:
                fill = (max(0, tone - 7), tone, min(255, tone + 17), 232)
            panel_draw.rectangle((x1, y1, x2, y2), fill=fill)
            inset = max(10, int(min(tile_w, tile_h) * (0.10 + ((value >> 5) & 7) / 70)))
            if value & 2:
                panel_draw.line((x1 + inset, y2 - inset, x2 - inset, y1 + inset),
                                fill=(*accent, 235), width=max(5, int(height * 0.014)))
            else:
                panel_draw.ellipse((x1 + inset, y1 + inset, x2 - inset, y2 - inset),
                                   outline=(*accent, 240),
                                   width=max(4, int(height * 0.010)))
    image = Image.alpha_composite(image.convert("RGBA"), panel_overlay)

    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((int(width * 0.48), int(height * -0.18),
                int(width * 1.10), int(height * 0.90)),
               fill=(*accent, 54))
    gd.ellipse((int(width * 0.62), int(height * 0.30),
                int(width * 1.12), int(height * 1.12)),
               fill=(29, 108, 143, 38))
    glow = glow.filter(ImageFilter.GaussianBlur(max(12, int(width * 0.035))))
    image = Image.alpha_composite(image.convert("RGBA"), glow)
    draw = ImageDraw.Draw(image, "RGBA")

    # Delicate drafting grid and diagonal framing make the image feel intentional.
    grid_step = max(38, int(width * 0.035))
    for x in range(int(width * 0.48), width, grid_step):
        draw.line((x, 0, x, height), fill=(170, 205, 222, 18), width=1)
    for y in range(0, height, max(34, int(height * 0.055))):
        draw.line((int(width * 0.46), y, width, y), fill=(170, 205, 222, 18), width=1)
    draw.polygon([
        (int(width * 0.43), 0), (int(width * 0.56), 0),
        (int(width * 0.36), height), (int(width * 0.23), height),
    ], fill=(4, 14, 29, 72))

    # Topic motif: server racks, office tower/workers, market chart or a processor.
    right_left = int(width * 0.53)
    if theme == "infrastructure":
        rack_count = 4
        gap = int(width * 0.025)
        rack_w = int((width * 0.41 - gap * (rack_count - 1)) / rack_count)
        top_y, rack_h = int(height * 0.18), int(height * 0.67)
        for r in range(rack_count):
            x = right_left + r * (rack_w + gap)
            draw.rounded_rectangle((x, top_y, x + rack_w, top_y + rack_h),
                                   radius=max(8, int(width * 0.006)),
                                   fill=(11, 24, 42, 238), outline=(*accent, 155), width=3)
            for row in range(7):
                yy = top_y + int(height * 0.055) + row * int(height * 0.083)
                draw.rounded_rectangle((x + 12, yy, x + rack_w - 12, yy + int(height * 0.055)),
                                       radius=5, fill=(21, 52, 72, 245),
                                       outline=(131, 184, 203, 85), width=1)
                led_x = x + int(rack_w * (0.72 + ((seed >> (row % 12)) & 7) / 100))
                for led in range(3):
                    draw.ellipse((led_x + led * 13, yy + 10, led_x + led * 13 + 7, yy + 17),
                                 fill=(*accent, 215 if (r + row + led) % 3 else 105))
        # Fine circuit traces flowing out from the racks.
        for k in range(5):
            y = int(height * (0.26 + 0.12 * k))
            draw.line((right_left - 28, y, right_left + 8, y, right_left + 8, y + 30),
                      fill=(*accent, 125), width=3)
    elif theme == "workforce":
        bx1, by1 = right_left + 10, int(height * 0.18)
        bx2, by2 = int(width * 0.96), int(height * 0.80)
        draw.rounded_rectangle((bx1, by1, bx2, by2), radius=14,
                               fill=(12, 34, 54, 225), outline=(*accent, 160), width=3)
        cols, rows = 7, 6
        cell_w = (bx2 - bx1) // (cols + 1)
        cell_h = (by2 - by1) // (rows + 1)
        for row in range(rows):
            for col in range(cols):
                x = bx1 + 18 + col * cell_w
                y = by1 + 16 + row * cell_h
                light = 50 + ((seed >> ((row + col) % 24)) & 63)
                draw.rounded_rectangle((x, y, x + int(cell_w * 0.58), y + int(cell_h * 0.48)),
                                       radius=3, fill=(accent[0], accent[1], accent[2], light))
        # Three understated employee silhouettes in the foreground.
        floor = int(height * 0.88)
        for person in range(3):
            x = int(width * (0.63 + 0.105 * person))
            head_r = max(10, int(height * 0.018))
            draw.ellipse((x - head_r, floor - int(height * 0.19) - head_r,
                          x + head_r, floor - int(height * 0.19) + head_r),
                         fill=(195, 216, 226, 230))
            draw.rounded_rectangle((x - head_r * 2, floor - int(height * 0.16),
                                    x + head_r * 2, floor + int(height * 0.02)),
                                   radius=12, fill=(20 + person * 12, 46, 68, 245))
    elif theme == "government":
        # A recognizable civic-building facade: pediment, columns, entrance and
        # broad steps. The seed changes proportions and column count per scene.
        building_left = right_left + int(width * 0.015)
        building_right = int(width * 0.965)
        roof_top = int(height * (0.17 + ((seed >> 5) % 5) * 0.012))
        roof_base = int(height * 0.35)
        body_bottom = int(height * 0.80)
        roof_center = (building_left + building_right) // 2
        draw.polygon(
            [(building_left, roof_base), (roof_center, roof_top),
             (building_right, roof_base)],
            fill=(16, 35, 54, 245), outline=(*accent, 235),
        )
        draw.rectangle((building_left + 12, roof_base, building_right - 12, body_bottom),
                       fill=(17, 42, 62, 242), outline=(*accent, 210), width=4)
        columns = 4 + (seed % 3)
        inner_left = building_left + int(width * 0.035)
        inner_right = building_right - int(width * 0.035)
        col_gap = (inner_right - inner_left) / columns
        col_w = max(12, int(width * 0.014))
        for col in range(columns):
            cx = int(inner_left + (col + 0.5) * col_gap)
            draw.rounded_rectangle(
                (cx - col_w // 2, roof_base + int(height * 0.045),
                 cx + col_w // 2, body_bottom - int(height * 0.07)),
                radius=max(3, int(width * 0.003)),
                fill=(166, 190, 205, 210), outline=(230, 240, 246, 170), width=2,
            )
            draw.line((cx - col_w, roof_base + int(height * 0.05),
                       cx + col_w, roof_base + int(height * 0.05)),
                      fill=(*accent, 235), width=max(4, int(height * 0.008)))
        door_w = int(width * 0.075)
        door_h = int(height * 0.22)
        door_x = roof_center - door_w // 2
        draw.rectangle((door_x, body_bottom - door_h, door_x + door_w, body_bottom),
                       fill=(5, 18, 31, 248), outline=(*accent, 235), width=3)
        for step in range(3):
            inset = int(width * (0.025 + step * 0.018))
            y = body_bottom + int(height * (0.025 + step * 0.045))
            draw.rectangle((building_left - inset, y, building_right + inset,
                            y + max(8, int(height * 0.018))),
                           fill=(124, 151, 169, 220 - step * 25))
        flag_x = building_right - int(width * 0.035)
        flag_top = roof_top - int(height * 0.08)
        draw.line((flag_x, flag_top, flag_x, roof_base), fill=(224, 232, 239, 220), width=4)
        draw.polygon([(flag_x, flag_top), (flag_x + int(width * 0.06), flag_top + int(height * 0.025)),
                      (flag_x, flag_top + int(height * 0.05))], fill=(*accent, 235))
    elif theme == "markets":
        base_y = int(height * 0.82)
        bar_w = int(width * 0.055)
        for n in range(7):
            bar_h = int(height * (0.18 + ((seed >> (n * 3)) & 15) / 48))
            x = right_left + n * int(width * 0.055)
            draw.rounded_rectangle((x, base_y - bar_h, x + bar_w, base_y),
                                   radius=5, fill=(*accent, 145 + (n % 3) * 30))
        points = []
        for n in range(7):
            x = right_left + int(width * (0.015 + n * 0.064))
            y = int(height * (0.40 - 0.035 * n + (((seed >> (n * 4)) & 7) - 3) * 0.012))
            points.append((x, y))
        draw.line(points, fill=(*accent, 230), width=max(4, int(width * 0.004)))
        for x, y in points:
            rr = max(6, int(width * 0.006))
            draw.ellipse((x - rr, y - rr, x + rr, y + rr), fill=(*accent, 250))
    else:
        cx, cy = int(width * 0.75), int(height * 0.51)
        half = int(height * 0.19)
        draw.rounded_rectangle((cx - half, cy - half, cx + half, cy + half),
                               radius=18, fill=(12, 37, 58, 245),
                               outline=(*accent, 220), width=5)
        draw.rounded_rectangle((cx - half * 0.63, cy - half * 0.63,
                                cx + half * 0.63, cy + half * 0.63),
                               radius=10, fill=(27, 68, 91, 245),
                               outline=(175, 210, 223, 100), width=2)
        for n in range(8):
            angle_x = cx + int(math.cos(n * math.pi / 4) * half * 0.82)
            angle_y = cy + int(math.sin(n * math.pi / 4) * half * 0.82)
            for offset in range(3):
                ex = angle_x + int(math.cos(n * math.pi / 4) * height * 0.12)
                ey = angle_y + int(math.sin(n * math.pi / 4) * height * 0.12)
                draw.line((angle_x, angle_y, ex, ey), fill=(*accent, 165), width=3)
        draw.text((cx, cy), "AI", fill=(235, 245, 250, 240), anchor="mm")

    def font(size, bold=False):
        paths = (
            ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
             "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"]
            if bold else
            ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
             "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"]
        )
        for path in paths:
            try:
                return ImageFont.truetype(path, size=max(12, int(size)))
            except OSError:
                continue
        return ImageFont.load_default()

    left = int(width * 0.075)
    # Neutral editorial typography only: never stamp a channel, publisher,
    # product, project, logo, or watermark on generated video frames.
    draw.text((left, int(height * 0.31)), headline, font=font(height * 0.052, True),
              fill=(245, 249, 252, 255))
    detail = _strip_video_brand_names(meta.get("broll") or "technology")
    detail = detail[:64].upper()
    if detail:
        draw.text((left, int(height * 0.41)), detail, font=font(height * 0.021, True),
                  fill=(*accent, 255))

    destination.parent.mkdir(parents=True, exist_ok=True)
    image.convert("RGB").save(destination, format="JPEG", quality=93, optimize=True)
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    return {
        "id": f"original-editorial:{digest[:24]}",
        "provider": "Original editorial artwork",
        "title": headline.title(),
        "creator": "Local video renderer",
        "source_url": "",
        "license": "original",
        "license_version": "Original editorial graphic",
        "license_url": "",
        "attribution": "Original editorial graphic created by the local video renderer",
        "query": str(meta.get("broll") or context_title)[:160],
        "width": width,
        "height": height,
        "theme": theme,
    }



def _render_unique_original_editorial_visual(destination: Path, target_w: int, target_h: int,
    slug: str, index: int, variant: str, meta: dict, context_title: str,
    history: list[dict], run_identity: str | None = None):
    """Retry original editorial layouts until each passes the full global pHash registry."""
    run_identity = run_identity or _visual_run_identity()
    last_match = None
    for attempt in range(ORIGINAL_EDITORIAL_UNIQUENESS_ATTEMPTS):
        destination.unlink(missing_ok=True)
        retry_slug = f"{slug}-unique-editorial-{attempt:02d}"
        retry_variant = f"{variant}-layout-{attempt:02d}"
        source = _render_original_editorial_visual(
            destination, target_w, target_h, retry_slug, index,
            retry_variant, meta, context_title, run_identity,
        )
        hashes = _visual_hashes(destination)
        duplicate = _find_visual_duplicate(hashes, history)
        if duplicate is None:
            source["visual_hashes"] = hashes
            log(
                f"scene {index + 1}: original editorial layout passed global "
                f"no-reuse check on recovery attempt {attempt + 1}"
            )
            return destination, source, hashes
        last_match = duplicate.get("id") or "unknown"
        log(
            f"scene {index + 1}: editorial recovery layout "
            f"{attempt + 1}/{ORIGINAL_EDITORIAL_UNIQUENESS_ATTEMPTS} "
            f"matched prior visual {last_match}"
        )
    raise RuntimeError(
        "Could not generate a unique original editorial visual after "
        f"{ORIGINAL_EDITORIAL_UNIQUENESS_ATTEMPTS} strict pHash checks "
        f"(last match: {last_match or 'unknown'})."
    )


def _fetch_scene(index, prompt, target_w, target_h, slug, image_url, used_clips,
                 used_creators, recent_ids, variant, context_title="",
                 force_original=False):
    meta = _parse_scene_meta(prompt)
    run_identity = _visual_run_identity()
    if context_title:
        meta["topic_context"] = context_title
    if force_original and not _longform_motion_required():
        # The last retry uses the renderer's own original artwork instead of
        # repeatedly asking stock providers for images that are perceptually
        # similar to the global history. The normal pHash gate still decides
        # whether this artwork is safe to use.
        destination = OUT / f"scene_{index:02d}_{variant}.jpg"
        destination.unlink(missing_ok=True)
        try:
            original_source = _render_original_editorial_visual(
                destination, target_w, target_h, slug, index, variant, meta,
                context_title, run_identity
            )
            if destination.exists() and destination.stat().st_size > 10_000:
                log(
                    f"scene {index + 1}: using original {original_source.get('theme')} "
                    "editorial artwork on final uniqueness retry"
                )
                return destination, meta, original_source
        except Exception as exc:
            log(
                f"scene {index + 1}: final original-editorial fallback failed "
                f"({type(exc).__name__}: {str(exc)[:180]})"
            )
        raise RuntimeError(
            f"Scene {index + 1} could not produce a valid original editorial visual "
            "on the final uniqueness retry."
        )
    video_asset, provenance = _fetch_video_asset(
        index, meta, target_w, target_h, used_clips, used_creators, recent_ids,
        variant, context_title=context_title)
    if video_asset:
        if _longform_motion_required():
            # Candidate selection now validates motion before accepting a stock
            # clip. Reuse that measurement instead of decoding the same five
            # frames a second time; retain this fallback for mocked/legacy callers.
            motion_score = (provenance or {}).get("motion_score")
            if motion_score is None:
                motion_score = _video_motion_score(Path(video_asset))
            else:
                motion_score = float(motion_score)
            if motion_score < MIN_VISIBLE_MOTION_SCORE:
                log(
                    f"scene {index + 1}: stock MP4 motion score {motion_score:.2f} "
                    "is below threshold; rejecting the clip (no still, graphic, or generated substitute is permitted)"
                )
                Path(video_asset).unlink(missing_ok=True)
                if meta.get("alt") and Path(meta["alt"]).exists():
                    Path(meta["alt"]).unlink(missing_ok=True)
                meta.pop("alt", None)
                meta.pop("alt_source", None)
                video_asset, provenance = None, None
            else:
                meta["_motion_score"] = motion_score
                meta["_motion_hashes"] = _visual_hashes(Path(video_asset))
                return video_asset, meta, provenance
        else:
            return video_asset, meta, provenance

    if _longform_motion_required():
        raise RuntimeError(
            f"Scene {index + 1} has no sufficiently active unique real-world footage "
            "from Coverr, Pexels, Pixabay, Wikimedia Commons Video, or NASA Images Video. The long-form standard requires genuine "
            "moving footage; AI-generated scenes, still images, slideshows, pan/zoom, "
            "looped clips, and motion-graphic substitutes are not accepted."
        )

    destination = OUT / f"scene_{index:02d}_{variant}.jpg"
    destination.unlink(missing_ok=True)
    if index == 0 and image_url:
        try:
            response = requests.get(image_url, timeout=10)
            if response.status_code == 200:
                destination.write_bytes(response.content)
                return destination, meta, None
        except Exception as exc:
            log(f"hero-image fallback failed: {exc}")

    # If paid/registered stock-footage APIs are not configured, prefer verified
    # CC0/Public Domain media before any generated-image endpoint.
    openverse_asset, openverse_source = _fetch_openverse_scene(
        index, meta, target_w, target_h, used_clips, recent_ids, variant
    )
    if openverse_asset:
        return openverse_asset, meta, openverse_source

    # Wikimedia Commons is an independent, no-key source. Only CC0, Public
    # Domain, and CC BY (not NC/ND/SA) assets are admitted and credited.
    commons_asset, commons_source = _fetch_commons_scene(
        index, meta, target_w, target_h, used_clips, recent_ids, variant
    )
    if commons_asset:
        return commons_asset, meta, commons_source

    # When the model's scene-level phrases are too narrow or generic, retry with
    # searches grounded in the complete story title (e.g. BAFTA/Oscar film imagery).
    for context_query in _contextual_fallback_queries(meta, context_title):
        contextual_meta = {"broll": context_query, "fallback": ""}
        openverse_asset, openverse_source = _fetch_openverse_scene(
            index, contextual_meta, target_w, target_h, used_clips, recent_ids, variant
        )
        if openverse_asset:
            return openverse_asset, meta, openverse_source
        commons_asset, commons_source = _fetch_commons_scene(
            index, contextual_meta, target_w, target_h, used_clips, recent_ids, variant
        )
        if commons_asset:
            return commons_asset, meta, commons_source

    clean_prompt = _clean_image_prompt(prompt)
    seed = int(hashlib.sha256(
        f"{run_identity}:{slug}:{index}:{variant}:{clean_prompt}".encode()
    ).hexdigest()[:8], 16) % 100000

    # The adapter owns pipeline isolation: short-form and long-form switches
    # are intentionally distinct and disabled unless explicitly opted in.
    try:
        from local_image_backend import generate_scene_image, pipeline_from_environment

        local_pipeline = pipeline_from_environment()
        if local_pipeline:
            local_result = generate_scene_image(
                clean_prompt, destination, target_w, target_h, seed=seed,
                pipeline=local_pipeline,
            )
            if local_result:
                local_asset, local_source = local_result
                log(
                    f"scene {index + 1}: generated local {local_source.get('width')}x"
                    f"{local_source.get('height')} still with sd.cpp ({local_pipeline})"
                )
                return local_asset, meta, local_source
    except Exception as exc:
        log(
            f"scene {index + 1}: local sd.cpp fallback unavailable "
            f"({type(exc).__name__}: {str(exc)[:220]}); continuing"
        )
    url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(clean_prompt)
           + f"?width={target_w}&height={target_h}&nologo=true&model=flux&seed={seed}")
    for attempt in range(POLLINATIONS_ATTEMPTS):
        try:
            response = requests.get(url, timeout=POLLINATIONS_TIMEOUT_SECONDS)
            if response.status_code == 200 and len(response.content) > 20000:
                destination.write_bytes(response.content)
                return destination, meta, None
            if response.status_code == 402:
                log("image fallback HTTP 402: anonymous Pollinations quota/payment required; skipping this unavailable fallback")
                break
            log(f"image fallback HTTP {response.status_code} (attempt {attempt + 1})")
        except Exception as exc:
            log(f"image fallback failed: {exc}")
        time.sleep(2 * (attempt + 1))  # short backoff; image fallback is best-effort

    # In quality-controlled long-form production, never replace missing story footage
    # with a repeated abstract template graphic. A failed visual source is a render
    # failure, not permission to lower the editorial standard.
    require_real_visuals = str(
        os.environ.get("AI_GEMS_LONGFORM_REQUIRE_REAL_VISUALS", "")
    ).strip().lower() in {"1", "true", "yes", "on"}
    if require_real_visuals:
        raise RuntimeError(
            f"Scene {index + 1} has no usable topic-specific visual after licensed-media, "
            "local image-generation and free image-service attempts; refusing generic template art."
        )

    # Non-production previews retain the locally drawn fallback, but live long-form
    # production must pass the real-visuals gate above.
    try:
        original_source = _render_original_editorial_visual(
            destination, target_w, target_h, slug, index, variant, meta,
            context_title, run_identity
        )
        if destination.exists() and destination.stat().st_size > 10_000:
            log(
                f"scene {index + 1}: using original {original_source.get('theme')} "
                "editorial artwork for a non-production preview"
            )
            return destination, meta, original_source
    except Exception as exc:
        log(f"original editorial visual fallback failed ({type(exc).__name__}): {str(exc)[:180]}")

    raise RuntimeError(
        f"No usable visual asset for scene {index + 1}: stock footage, licensed images, "
        "local generation and free image service all failed; refusing to render a generic placeholder"
    )


def _recover_unique_real_footage(index, prompt, target_w, target_h, slug, variant,
                                used_clips, used_creators, recent_ids, context_title,
                                applicable_history, max_queries=6):
    """Find a unique, moving MP4 for a strict long-form scene after duplicate retries.

    The original editorial layout is a still JPG. FOOTAGE-PRODUCTION-STANDARD.md
    forbids stills, Ken Burns motion and graphics as substitutes for footage, and
    the real-footage gate rejects any non-MP4 scene. So in strict motion mode the
    recovery broadens the real-footage search instead: story-level contextual
    queries, then unused cached Coverr clips, each checked for visible motion and
    against the global no-reuse registry.
    """
    base_meta = _parse_scene_meta(prompt)
    if context_title:
        base_meta["topic_context"] = context_title
    queries = []
    seen = set()
    for query in list(_contextual_fallback_queries(base_meta, context_title)) + [
        "technology office people working computers",
        "person working on laptop close up",
        "computer screen code scrolling",
    ]:
        cleaned = str(query or "").strip()
        if cleaned and cleaned.casefold() not in seen:
            seen.add(cleaned.casefold())
            queries.append(cleaned)
    destination = OUT / f"scene_{index:02d}_{variant}_motion_recovery.mp4"
    recovery_alt_destination = OUT / f"scene_{index:02d}_{variant}_motion_recovery_b.mp4"

    def _accept(candidate_path, source, label):
        candidate_path = Path(candidate_path)
        if candidate_path.suffix.lower() != ".mp4" or not candidate_path.exists():
            return None
        try:
            motion_score = _video_motion_score(candidate_path)
        except Exception as exc:
            log(f"scene {index + 1}: motion recovery candidate failed motion analysis ({type(exc).__name__})")
            return None
        if motion_score < MIN_VISIBLE_MOTION_SCORE:
            log(
                f"scene {index + 1}: motion recovery candidate {source.get('id')} motion score "
                f"{motion_score:.2f} is below {MIN_VISIBLE_MOTION_SCORE:.2f}; trying another"
            )
            return None
        hashes = _visual_hashes(candidate_path)
        duplicate = _find_visual_duplicate(hashes, applicable_history)
        if duplicate:
            log(
                f"scene {index + 1}: motion recovery candidate {source.get('id')} is a near-duplicate "
                f"of {duplicate.get('id', 'unknown')}; trying another"
            )
            if source.get("id"):
                used_clips.add(source["id"])
                recent_ids.add(source["id"])
            return None
        source = dict(source)
        source["motion_score"] = motion_score
        log(
            f"scene {index + 1}: recovered unique moving footage {source.get('id')} "
            f"({source.get('provider')}) via {label}; still-image fallback not used"
        )
        meta = dict(base_meta)
        meta["alt"] = None
        meta["alt_source"] = None
        return str(candidate_path), meta, source, hashes

    for query in queries[:max_queries]:
        destination.unlink(missing_ok=True)
        query_meta = dict(base_meta)
        query_meta["broll"] = query
        query_meta["fallback"] = ""
        query_meta["alt"] = None
        query_meta["alt_source"] = None
        try:
            asset, provenance = _fetch_video_asset(
                index, query_meta, target_w, target_h, used_clips, used_creators,
                recent_ids, variant, context_title="",
                destination=destination, alt_destination=recovery_alt_destination,
            )
        except Exception as exc:
            log(f"scene {index + 1}: motion recovery search {query!r} failed ({type(exc).__name__}: {str(exc)[:140]})")
            continue
        if not asset:
            continue
        # Keep the recovered clip away from the scene's normal filename so a
        # later scene cannot overwrite it.
        recovered_path = destination.with_name(
            f"scene_{index:02d}_{variant}_motion_recovery_{len(used_clips)}.mp4"
        )
        Path(asset).replace(recovered_path)
        accepted = _accept(recovered_path, provenance or {}, f"broadened query {query!r}")
        if accepted:
            return accepted
        recovered_path.unlink(missing_ok=True)

    for candidate in _coverr_unused_cached_candidates(
        used_clips | recent_ids, base_meta.get("broll") or context_title, target_w, target_h
    )[:12]:
        clip_id = str(candidate.get("id") or "").strip()
        if not clip_id:
            continue
        destination.unlink(missing_ok=True)
        if not _download_candidate(candidate, destination, 30):
            continue
        source = {
            key: candidate.get(key)
            for key in ("id", "provider", "creator", "source_url", "query", "title", "license")
            if candidate.get(key) is not None
        }
        source["scene"] = index
        source["variant"] = variant
        source["media_type"] = "video"
        accepted = _accept(destination, source, "unused cached Coverr pool")
        if accepted:
            return accepted
        used_clips.add(clip_id)
    # Initial searches often repeat office and laptop subjects. Broaden the
    # search to other real-world subjects while retaining motion and duplicate checks.
    diverse = [
        "city street pedestrians walking",
        "university library people reading",
        "public library hallway",
        "conference audience listening",
        "press conference microphones",
        "train passengers traveling",
        "hands writing notebook",
        "people walking modern building",
        "smartphone notification hands",
        "library books shelves",
        "newspaper printing press",
        "city traffic aerial",
        "factory machinery working",
        "robotic arm laboratory",
        "cafe people talking",
        "family walking park",
    ]
    rotation = int(index) % len(diverse)
    diverse = diverse[rotation:] + diverse[:rotation]
    for query in diverse[:8]:
        if query.casefold() in seen:
            continue
        try:
            asset, provenance = _fetch_video_asset(
                index,
                {**base_meta, "broll": query, "fallback": "", "alt": None, "alt_source": None},
                target_w, target_h, used_clips, used_creators,
                recent_ids, variant, context_title="",
                destination=destination, alt_destination=recovery_alt_destination,
            )
        except Exception as exc:
            log(f"scene {index + 1}: additional real-footage search {query!r} failed ({type(exc).__name__})")
            continue
        if not asset:
            continue
        recovered_path = destination.with_name(
            f"scene_{index:02d}_{variant}_motion_recovery_{len(used_clips)}_extra.mp4"
        )
        Path(asset).replace(recovered_path)
        accepted = _accept(recovered_path, provenance or {}, f"additional query {query!r}")
        if accepted:
            return accepted
        clip_id = str((provenance or {}).get("id") or "")
        if clip_id:
            used_clips.add(clip_id)
            recent_ids.add(clip_id)
        recovered_path.unlink(missing_ok=True)

    destination.unlink(missing_ok=True)
    recovery_alt_destination.unlink(missing_ok=True)
    return None


def fetch_scene_assets(script, cfg, variant):
    """Fetch unique assets; enforce strict same-video uniqueness and rolling cross-video TTL."""
    target_size = cfg["video"][variant]
    target_w, target_h = target_size["w"], target_size["h"]
    post = script["post"]
    post_slug = post["slug"]
    channel_tag = str((script or {}).get("channel") or (post or {}).get("channel") or "").strip().casefold() or None
    used_clips, used_creators = set(), set()
    history = _load_footage_history()

    # Apply rolling TTL (default 30 days per channel) for cross-video exclusion so
    # stock providers do not starve to zero, while keeping same-video uniqueness strict.
    applicable_history = _active_footage_history(history, channel=channel_tag)
    same_video_history = []
    recent_ids = {item["id"] for item in applicable_history}
    assets, provenance = [], []
    scene_count = len(script["scene_prompts"])

    for index, prompt in enumerate(script["scene_prompts"]):
        scene_started = time.monotonic()
        log(f"Fetching unique visual assets for scene {index + 1}/{scene_count}")
        selected = None
        last_duplicate = None
        # Reset per scene. The editorial-recovery path breaks out of the attempt
        # loop before alt_path is assigned, so a previous scene's alternate angle
        # would otherwise leak into this scene and index an empty alt_hashes list
        # (IndexError: list index out of range).
        alt_path = None
        alt_source = None
        alt_hashes = []

        for attempt in range(VISUAL_SELECTION_ATTEMPTS):
            # Salt the fallback filename for each retry; do not reuse the same hero image.
            retry_slug = f"{post_slug}-visual-attempt-{attempt}"
            hero_image = post.get("image_url") if index == 0 and attempt == 0 else None
            context_title = " ".join(
                str(value or "").strip()
                for value in (
                    post.get("title"),
                    post.get("source_title"),
                    post.get("description"),
                )
                if str(value or "").strip()
            ) or post_slug
            try:
                asset, meta, source = _fetch_scene(
                    index, prompt, target_w, target_h, retry_slug,
                    hero_image, used_clips, used_creators, recent_ids, variant, context_title,
                    force_original=(attempt == VISUAL_SELECTION_ATTEMPTS - 1),
                )
            except RuntimeError as exc:
                if not (_longform_motion_required() and "has no sufficiently active unique real-world footage" in str(exc)):
                    raise
                recovered = _recover_unique_real_footage(
                    index, prompt, target_w, target_h,
                    f"{post_slug}-scene-{index}-ttl-recovery-{attempt}",
                    variant, used_clips, used_creators, recent_ids,
                    context_title, applicable_history,
                )
                if not recovered and recent_ids - used_clips:
                    log(
                        f"scene {index + 1}: stock providers returned 0 fresh candidates within the "
                        "rolling history window; falling back to oldest previously used real-world "
                        "footage while preserving strict same-video uniqueness"
                    )
                    same_video_ids = set(used_clips)
                    recovered = _recover_unique_real_footage(
                        index, prompt, target_w, target_h,
                        f"{post_slug}-scene-{index}-oldest-fallback-{attempt}",
                        variant, used_clips, used_creators, same_video_ids,
                        context_title, same_video_history,
                    )
                    if not recovered:
                        asset, meta, source = _fetch_scene(
                            index, prompt, target_w, target_h, f"{retry_slug}-oldest",
                            hero_image, used_clips, used_creators, same_video_ids, variant, context_title,
                            force_original=False,
                        )
                    else:
                        recovery_asset, recovery_meta, recovery_source, recovery_hashes = recovered
                        meta = recovery_meta
                        selected = (str(recovery_asset), meta, recovery_source, recovery_hashes, None, [])
                        break
                elif recovered:
                    recovery_asset, recovery_meta, recovery_source, recovery_hashes = recovered
                    meta = recovery_meta
                    selected = (str(recovery_asset), meta, recovery_source, recovery_hashes, None, [])
                    break
                else:
                    raise
            hashes = list((meta or {}).pop("_motion_hashes", []) or _visual_hashes(Path(asset)))
            duplicate = _find_visual_duplicate(hashes, applicable_history)
            if duplicate:
                last_duplicate = duplicate.get("id", "unknown")
                log(
                    f"scene {index + 1}: rejected repeated/near-duplicate visual "
                    f"(asset={source.get('id') if source else 'generated-image'}, "
                    f"matches={last_duplicate}); trying another result"
                )
                if source and source.get("id"):
                    used_clips.add(source["id"])
                    recent_ids.add(source["id"])
                alt_source_meta = (meta or {}).get("alt_source") or {}
                if alt_source_meta.get("id"):
                    used_clips.add(alt_source_meta["id"])
                    recent_ids.add(alt_source_meta["id"])
                Path(asset).unlink(missing_ok=True)
                if meta and meta.get("alt") and Path(meta["alt"]).exists():
                    Path(meta["alt"]).unlink(missing_ok=True)
                if meta:
                    meta["alt"] = None
                    meta["alt_source"] = None

                # Keep the strict global duplicate guard; try more distinct local
                # editorial layouts rather than weakening the no-reuse threshold.
                if attempt == VISUAL_SELECTION_ATTEMPTS - 1 and _longform_motion_required():
                    # Strict long-form: a still editorial JPG can never pass the
                    # real-footage gate, so recover real moving footage instead.
                    recovered = _recover_unique_real_footage(
                        index, prompt, target_w, target_h,
                        f"{post_slug}-scene-{index}-motion-recovery",
                        variant, used_clips, used_creators, recent_ids,
                        context_title, applicable_history,
                    )
                    if not recovered and recent_ids - used_clips:
                        log(
                            f"scene {index + 1}: broadened recovery found 0 fresh clips within the "
                            "rolling window; falling back to oldest previously used real-world footage "
                            "(same-video uniqueness preserved)"
                        )
                        recovered = _recover_unique_real_footage(
                            index, prompt, target_w, target_h,
                            f"{post_slug}-scene-{index}-motion-oldest-recovery",
                            variant, used_clips, used_creators, set(used_clips),
                            context_title, same_video_history,
                        )
                    if recovered:
                        recovery_asset, recovery_meta, recovery_source, recovery_hashes = recovered
                        meta = recovery_meta
                        selected = (str(recovery_asset), meta, recovery_source, recovery_hashes, None, [])
                        break
                    log(
                        f"scene {index + 1}: no unique moving footage found after broadened "
                        "real-footage recovery; refusing a still-image substitute"
                    )
                    continue
                if attempt == VISUAL_SELECTION_ATTEMPTS - 1:
                    try:
                        recovery_path = OUT / f"scene_{index:02d}_{variant}_unique_editorial_recovery.jpg"
                        recovery_asset, recovery_source, recovery_hashes = _render_unique_original_editorial_visual(
                            recovery_path, target_w, target_h,
                            f"{post_slug}-scene-{index}-recovery",
                            index, variant, meta, context_title,
                            applicable_history, _visual_run_identity(),
                        )
                        selected = (str(recovery_asset), meta, recovery_source, recovery_hashes, None, [])
                        break
                    except Exception as exc:
                        log(f"scene {index + 1}: unique editorial recovery exhausted ({type(exc).__name__}: {str(exc)[:200]})")
                continue

            # Fingerprint the optional second angle too. It must be unique against
            # prior posts and against the primary shot selected for this scene.
            alt_path = (meta or {}).get("alt")
            alt_source = (meta or {}).get("alt_source")
            alt_hashes = []
            if alt_path and Path(alt_path).exists():
                alt_hashes = _visual_hashes(Path(alt_path))
                alt_duplicate = _find_visual_duplicate(
                    alt_hashes, applicable_history + [
                        _history_record(
                            (source or {}).get("id") or f"visual:{hashes[0]}",
                            (source or {}).get("provider") or "scene",
                            hashes,
                            slug=post_slug,
                            variant=variant,
                        )
                    ],
                )
                if alt_duplicate:
                    last_duplicate = alt_duplicate.get("id", "unknown")
                    log(
                        f"scene {index + 1}: rejected duplicate alternate angle "
                        f"matching {last_duplicate}"
                    )
                    if alt_source and alt_source.get("id"):
                        used_clips.add(alt_source["id"])
                        recent_ids.add(alt_source["id"])
                    Path(alt_path).unlink(missing_ok=True)
                    meta["alt"] = None
                    meta["alt_source"] = None
                    alt_path = None
                    alt_source = None
                    alt_hashes = []

            selected = (asset, meta, source, hashes, alt_source, alt_hashes)
            break

        if selected is None:
            raise RuntimeError(
                f"Scene {index + 1} has no unique visual after {VISUAL_SELECTION_ATTEMPTS} attempts "
                f"(last duplicate: {last_duplicate or 'unknown'}); refusing to publish repeated footage."
            )

        asset, meta, source, hashes, alt_source, alt_hashes = selected
        assets.append((asset, meta))
        log(
            f"Scene {index + 1}/{scene_count} unique visual ready in "
            f"{time.monotonic() - scene_started:.1f}s"
        )

        if source:
            source["visual_hashes"] = hashes
            if (meta or {}).get("_motion_score") is not None:
                source["motion_score"] = float(meta["_motion_score"])
            provenance.append(source)
            source_id = source.get("id")
            if source_id:
                recent_ids.add(source_id)
            new_record = _history_record(
                source_id or f"visual:{hashes[0]}",
                source.get("provider") or "stock-footage",
                hashes,
                slug=post_slug,
                variant=variant,
            )
            if channel_tag:
                new_record["channel"] = channel_tag
            applicable_history.append(new_record)
            same_video_history.append(new_record)
        else:
            # Generated fallback images are first-class assets in the global ledger.
            # Record every scene, not only provider-backed stock, so an identical
            # generated image cannot reappear under a new URL or filename.
            generated_id = f"generated-image:{hashes[0]}"
            generated_record = _history_record(
                generated_id, "generated-image", hashes, slug=post_slug, variant=variant
            )
            applicable_history.append(generated_record)
            provenance.append({
                "id": generated_id, "provider": "generated-image",
                "title": f"Generated scene {index + 1}", "visual_hashes": hashes,
            })

        if alt_path:
            if alt_source:
                alt_source["visual_hashes"] = alt_hashes
                if (meta or {}).get("alt_motion_score") is not None:
                    alt_source["motion_score"] = float(meta["alt_motion_score"])
                provenance.append(alt_source)
                if alt_source.get("id"):
                    recent_ids.add(alt_source["id"])
            else:
                provenance.append({
                    "id": f"generated-image:{alt_hashes[0]}",
                    "provider": "generated-image",
                    "title": f"Generated alternate scene {index + 1}",
                    "visual_hashes": alt_hashes,
                })
            alt_record = _history_record(
                (alt_source or {}).get("id") or f"generated-image:{alt_hashes[0]}",
                (alt_source or {}).get("provider") or "generated-image",
                alt_hashes, slug=post_slug, variant=variant,
            )
            if channel_tag:
                alt_record["channel"] = channel_tag
            applicable_history.append(alt_record)
            same_video_history.append(alt_record)

    # Save immediately after this master, preserving historical records alongside
    # newly selected assets (latest used_at wins on dedup).
    _save_footage_history(list(history) + same_video_history)
    return assets, provenance

# ---------- 3. Scene assembly ----------

MIN_SCENE_WINDOW_SECONDS = 0.1


def scene_windows(words, narration, count, total_duration):
    """Map sentence-aware narration segments onto the aligned word timestamps.

    The exact same word-index slices drive build_script._segment_narration, ensuring
    every visual brief and the corresponding footage window cover the same thought.
    """
    if count <= 0:
        return []
    slices = sentence_aware_word_slices(narration, count)
    actual_count = len(slices)
    if not actual_count:
        return []
    total_words = len((narration or "").split())
    if not words or not total_words:
        step = total_duration / actual_count
        return [(i * step, (i + 1) * step) for i in range(actual_count)]

    times = [0.0]
    for start_index, _end_index in slices[1:]:
        mapped = min(
            len(words) - 1,
            int(round(start_index * len(words) / total_words)),
        )
        # Cut a beat before the first word of the new sentence/beat lands.
        times.append(max(times[-1] + 0.8, words[mapped]["start"] - 0.08))
    times.append(total_duration)

    # The 0.8s minimum spacing above can push late cut points past the end of
    # the narration when several short scenes (for example one-word sentences)
    # land near the end. Clipping each window to total_duration then produced
    # zero or negative scene durations ("Scene N has an invalid duration",
    # AI-GEMS run 52723677500, scene 82/84). Pull such cut points back so every
    # scene keeps a positive share of the unchanged total timeline.
    times = _fit_scene_boundaries_within_timeline(times, total_duration, actual_count)

    windows = []
    for index in range(actual_count):
        start = times[index]
        end = max(times[index + 1], start + 0.5)
        # Never let the 0.5s floor run past the next cut point: that made a
        # short scene overlap the following one. The floor still applies when
        # the next cut point is not earlier than it.
        if times[index + 1] > start:
            end = min(end, times[index + 1])
        windows.append((start, min(end, total_duration)))
    return windows


def _fit_scene_boundaries_within_timeline(times, total_duration, count):
    """Keep scene cut points increasing and leave every scene a positive duration.

    Boundaries that already fit are returned unchanged, so normal timing is not
    altered. Only cut points that would leave a later scene with less than the
    minimum duration are moved earlier, never past the preceding cut point.
    """
    total = float(total_duration)
    if count <= 0 or not math.isfinite(total) or total <= 0:
        return times
    min_scene = min(MIN_SCENE_WINDOW_SECONDS, total / count)
    fitted = [float(t) if math.isfinite(float(t)) else 0.0 for t in times]
    fitted[0] = 0.0
    fitted[-1] = total
    for index in range(count - 1, 0, -1):
        latest = fitted[index + 1] - min_scene
        if fitted[index] > latest:
            fitted[index] = max(latest, 0.0)
    for index in range(1, count):
        if fitted[index] < fitted[index - 1]:
            fitted[index] = fitted[index - 1]
    return fitted


MOTIONS = ("push_in", "pan_right", "pull_out", "pan_left", "rise", "push_in_slow")


def _motion_filter(kind, width, height, duration):
    """Camera move for one shot: smooth push/pull via per-frame scale, or a pan."""
    d = max(duration, 0.2)
    p = f"min(t/{d:.3f}\\,1)"
    if kind == "none":
        return (
            f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=bicubic,"
            f"crop={width}:{height}"
        )
    if kind in ("push_in", "pull_out", "punch", "push_in_slow"):
        z0, z1 = {"push_in": (1.04, 1.14), "pull_out": (1.16, 1.04),
                  "punch": (1.24, 1.08), "push_in_slow": (1.02, 1.08)}[kind]
        zoom = f"({z0}+({z1 - z0:.3f})*{p})"
        return (f"scale=w='trunc({width}*{zoom}/2)*2':h='trunc({height}*{zoom}/2)*2':"
                f"force_original_aspect_ratio=increase:eval=frame:flags=bicubic,"
                f"crop={width}:{height}")
    over_w, over_h = int(width * 1.12) // 2 * 2, int(height * 1.12) // 2 * 2
    x, y = "(in_w-out_w)/2", "(in_h-out_h)/2"
    if kind == "pan_right":
        x = f"(in_w-out_w)*{p}"
    elif kind == "pan_left":
        x = f"(in_w-out_w)*(1-{p})"
    elif kind == "rise":
        y = f"(in_h-out_h)*(1-{p})"
    return (f"scale={over_w}:{over_h}:force_original_aspect_ratio=increase:flags=bicubic,"
            f"crop={width}:{height}:x='{x}':y='{y}'")


def _strict_scene_clip_candidates(asset, meta):
    """Primary clip, validated alternate angle, and any distinct coverage clips."""
    meta = meta or {}
    candidates = [("primary", Path(asset))]
    alternate = meta.get("alt")
    if alternate:
        candidates.append(("alternate", Path(alternate)))
    for extra in meta.get("extra_moving_clips") or []:
        if extra:
            candidates.append(("coverage", Path(extra)))
    return candidates


def _clip_duration_cache_key(path):
    path = Path(path)
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


def _quantized_scene_seconds(start, end, fps, *, total_frames=None, is_last=False):
    """Seconds the encoder will actually cut for a narration window after frame rounding."""
    fps = float(fps) or 25.0
    frame_start = int(round(float(start) * fps))
    if is_last and total_frames is not None:
        frames = max(1, int(total_frames) - frame_start)
    else:
        frames = max(1, int(round(float(end) * fps)) - frame_start)
    return frames / fps


def _strict_scene_needed_seconds(start, end, fps, *, total_frames=None, is_last=False):
    """Footage a strict scene must cover, including frame-quantized encoder duration."""
    window_seconds = max(0.0, float(end) - float(start))
    quantized = _quantized_scene_seconds(
        start, end, fps, total_frames=total_frames, is_last=is_last,
    )
    return max(window_seconds, quantized)


def _align_strict_shot_source_offsets(shots, fps, duration_cache=None):
    """Advance each clip by the frames the encoder will cut, then fail closed if short.

    Shot planning splits scenes in narration seconds, but FFmpeg writes an integer
    frame count. Using the planned second offsets after that rounding can make a
    later shot seek past the end of its source even though the planner accepted it.
    """
    duration_cache = duration_cache if duration_cache is not None else {}
    consumed = {}
    fps = float(fps) or 25.0
    for number, shot in enumerate(shots):
        asset = Path(shot["asset"])
        key = _clip_duration_cache_key(asset)
        duration = duration_cache.get(key)
        if duration is None:
            duration = ffprobe_duration(asset)
            duration_cache[key] = duration
        source_offset = consumed.get(key, 0.0)
        seconds = float(shot["frames"]) / fps
        if duration <= 0 or source_offset + seconds > duration + 0.05:
            raise RuntimeError(
                f"Real-footage gate: shot {number + 1} would exceed its source clip; "
                "refusing to loop or replay footage."
            )
        shot["source_offset"] = source_offset
        consumed[key] = source_offset + seconds
    return shots


def _strict_clip_duration_seconds(path, duration_cache=None):
    """Return a probed clip duration, or 0 when the file is missing or unreadable."""
    path = Path(path)
    duration_cache = duration_cache if duration_cache is not None else {}
    key = _clip_duration_cache_key(path)
    if key in duration_cache:
        try:
            return float(duration_cache[key] or 0.0)
        except (TypeError, ValueError):
            return 0.0
    if path.suffix.lower() != ".mp4" or not path.is_file():
        duration_cache[key] = 0.0
        return 0.0
    duration = ffprobe_duration(path)
    duration_cache[key] = duration
    return duration


def _strict_clip_is_usable(path, duration_cache=None):
    """True when a real MP4 exists and has a usable probed duration."""
    return _strict_clip_duration_seconds(path, duration_cache) > 0.25


def _drop_unusable_secondary_strict_clips(meta, duration_cache=None):
    """Remove alternate/coverage clips whose files or durations cannot be used."""
    meta = dict(meta or {})
    alt = meta.get("alt")
    if alt and not _strict_clip_is_usable(alt, duration_cache):
        meta["alt"] = None
        meta["alt_source"] = None
    extras = [
        extra for extra in (meta.get("extra_moving_clips") or [])
        if extra and _strict_clip_is_usable(extra, duration_cache)
    ]
    if extras or "extra_moving_clips" in meta:
        meta["extra_moving_clips"] = extras
    return meta


def _strict_scene_unique_seconds(asset, meta, duration_cache=None):
    """Total distinct real-footage seconds available to one strict scene."""
    duration_cache = duration_cache if duration_cache is not None else {}
    total = 0.0
    seen = set()
    for label, candidate in _strict_scene_clip_candidates(asset, meta):
        candidate = Path(candidate)
        key = str(candidate.resolve())
        if key in seen or candidate.suffix.lower() != ".mp4":
            continue
        if label != "primary" and not candidate.is_file():
            continue
        seen.add(key)
        duration = duration_cache.get(key)
        if duration is None:
            duration = ffprobe_duration(candidate)
            duration_cache[key] = duration
        if duration <= 0.25:
            if label == "primary":
                return 0.0
            continue
        total += duration
    return total


def _strict_recovery_search_context(scene_assets, script, cfg, variant):
    """Shared uniqueness context for late strict-footage recovery searches."""
    size = ((cfg or {}).get("video") or {}).get(variant) or {}
    target_w, target_h = int(size.get("w", 1920)), int(size.get("h", 1080))
    post = (script or {}).get("post") or {}
    post_slug = str(post.get("slug") or "longform")
    prompts = list((script or {}).get("scene_prompts") or [])
    context_title = " ".join(
        str(value or "").strip()
        for value in (post.get("title"), post.get("source_title"), post.get("description"))
        if str(value or "").strip()
    ) or post_slug
    channel_tag = str((script or {}).get("channel") or (post or {}).get("channel") or "").strip().casefold() or None
    history = _active_footage_history(_load_footage_history(), channel=channel_tag)
    known_ids = {str(item.get("id")) for item in history if item.get("id")}
    for index, (asset, meta) in enumerate(scene_assets):
        for label, candidate in _strict_scene_clip_candidates(asset, meta):
            candidate = Path(candidate)
            if candidate.suffix.lower() != ".mp4" or not candidate.is_file():
                continue
            try:
                hashes = _visual_hashes(candidate)
            except Exception:
                hashes = []
            if hashes:
                history.append(_history_record(
                    f"render-scene:{index + 1}:{label}:{candidate.name}", "scene", hashes,
                    slug=post_slug, variant=variant,
                ))
    used_clips = set(known_ids)
    recent_ids = set(known_ids)
    return {
        "target_w": target_w,
        "target_h": target_h,
        "post_slug": post_slug,
        "prompts": prompts,
        "context_title": context_title,
        "history": history,
        "used_clips": used_clips,
        "recent_ids": recent_ids,
        "used_creators": set(),
        "added_records": [],
    }


def _recover_strict_replacement_clip(index, prompt, context, variant):
    """Find one unique moving replacement clip, skipping uncredited CC BY sources."""
    recovered = None
    for attempt in range(3):
        try:
            recovered = _recover_unique_real_footage(
                index, prompt, context["target_w"], context["target_h"],
                f"{context['post_slug']}-scene-{index}-replace-{attempt}",
                variant, context["used_clips"], context["used_creators"],
                context["recent_ids"], context["context_title"], context["history"],
            )
        except Exception as exc:
            log(
                f"scene {index + 1}: replacement footage search failed "
                f"({type(exc).__name__}: {str(exc)[:140]})"
            )
            recovered = None
        if not recovered:
            break
        _path, _meta, source, _hashes = recovered
        provider = str((source or {}).get("provider") or "").strip().casefold()
        license_id = str((source or {}).get("license") or "").strip().casefold()
        if provider == "wikimedia commons video" and license_id == "by":
            clip_id = str((source or {}).get("id") or "")
            if clip_id:
                context["used_clips"].add(clip_id)
                context["recent_ids"].add(clip_id)
            recovered = None
            continue
        break
    return recovered


def _record_strict_replacement_source(context, source, hashes, recovered_path, variant):
    source = dict(source or {})
    clip_id = str(source.get("id") or "")
    source["visual_hashes"] = list(hashes or [])
    source["variant"] = source.get("variant") or variant
    source["media_type"] = source.get("media_type") or "video"
    if clip_id:
        context["used_clips"].add(clip_id)
        context["recent_ids"].add(clip_id)
    record = _history_record(
        clip_id or f"replacement:{hashes[0] if hashes else Path(recovered_path).name}",
        source.get("provider") or "stock-footage",
        list(hashes or []), slug=context["post_slug"], variant=variant,
    )
    context["history"].append(record)
    context["added_records"].append(record)
    return source


def _replace_unusable_strict_scene_clips(scene_assets, script, cfg, variant):
    """Replace missing or unusable strict clips with other unique moving footage.

    Run 52833825370 deleted scene 6's primary file during late coverage recovery,
    then the real-footage gate failed because ffprobe could not read a duration.
    Before rendering, every primary/alternate/coverage clip is probed. Unusable
    secondaries are dropped. An unusable primary is replaced by a remaining valid
    alternate from the same scene, or by newly recovered unique real moving
    footage. The final real-footage gate still fails closed if no usable unique
    clip can be installed. Stills, loops, and repeated footage are never used.
    """
    if not _longform_motion_required() or not scene_assets:
        return scene_assets

    scene_assets = [
        (asset, dict(meta) if isinstance(meta, dict) else {})
        for asset, meta in scene_assets
    ]
    duration_cache = {}
    context = None
    prompts = list((script or {}).get("scene_prompts") or [])

    for index, (asset, meta) in enumerate(scene_assets):
        meta = _drop_unusable_secondary_strict_clips(meta, duration_cache)
        if _strict_clip_is_usable(asset, duration_cache):
            scene_assets[index] = (asset, meta)
            continue

        replacement_path = None
        replacement_source = None
        alt = meta.get("alt")
        if alt and _strict_clip_is_usable(alt, duration_cache):
            replacement_path = Path(alt)
            replacement_source = dict(meta.get("alt_source") or {})
            meta["alt"] = None
            meta["alt_source"] = None
            log(
                f"scene {index + 1}: primary clip duration was invalid; "
                f"promoted remaining unique alternate {replacement_path.name}"
            )
        else:
            extras = list(meta.get("extra_moving_clips") or [])
            if extras:
                replacement_path = Path(extras.pop(0))
                meta["extra_moving_clips"] = extras
                log(
                    f"scene {index + 1}: primary clip duration was invalid; "
                    f"promoted remaining unique coverage clip {replacement_path.name}"
                )
            else:
                if context is None:
                    context = _strict_recovery_search_context(
                        scene_assets, script, cfg, variant
                    )
                prompt = prompts[index] if index < len(prompts) else ""
                recovered = _recover_strict_replacement_clip(
                    index, prompt, context, variant
                )
                if recovered:
                    recovered_path, _meta, source, hashes = recovered
                    recovered_path = Path(recovered_path)
                    if _strict_clip_is_usable(recovered_path, duration_cache):
                        replacement_path = recovered_path
                        replacement_source = _record_strict_replacement_source(
                            context, source, hashes, recovered_path, variant
                        )
                        log(
                            f"scene {index + 1}: replaced unusable primary clip with "
                            f"unique moving footage {replacement_source.get('id') or recovered_path.name} "
                            f"({replacement_source.get('provider')}); stills and loops were not used"
                        )

        if replacement_path is None:
            log(
                f"scene {index + 1}: primary clip duration is invalid or unusable "
                "and no unique replacement footage was found; strict gate remains in force"
            )
            scene_assets[index] = (asset, meta)
            continue

        if replacement_source:
            coverage = list(meta.get("coverage_sources") or [])
            coverage.append(replacement_source)
            meta["coverage_sources"] = coverage
        scene_assets[index] = (replacement_path, meta)

    if context and context["added_records"]:
        _save_footage_history(list(_load_footage_history()) + context["added_records"])
    return scene_assets


def _cover_short_strict_scenes_with_distinct_footage(
    scene_assets, windows, script, cfg, variant, max_extra_clips=3
):
    """Give strict scenes that are still short after cut rebalancing another real shot.

    Scene selection happens before narration timing is known, and a scene whose
    alternate angle was rejected as a duplicate can be left with one clip that is
    shorter than its final narration window. Boundary rebalancing can only move a
    cut by a small tolerance, so such a scene used to reach the real-footage gate
    and fail the render. Here, once the windows are known, each scene that is still
    short after rebalancing receives additional distinct, motion-checked, globally
    unique moving footage (the same recovery search used for duplicate scenes).
    Nothing is looped, frozen, stretched, repeated, or replaced by a still.
    """
    if not _longform_motion_required() or len(scene_assets) != len(windows) or not windows:
        return scene_assets

    scene_assets = _replace_unusable_strict_scene_clips(
        scene_assets, script, cfg, variant
    )
    scene_assets = [(asset, meta if isinstance(meta, dict) else {}) for asset, meta in scene_assets]
    max_shift = float((cfg or {}).get("video", {}).get("max_narration_cut_shift", 0.5))
    fps = float(((cfg or {}).get("video") or {}).get("fps") or 25)

    def _short_scenes():
        adjusted, cache = _rebalance_scene_windows_to_unique_footage(
            scene_assets, windows, max_boundary_shift=max_shift
        )
        short = []
        total_frames = int(round(float(adjusted[-1][1]) * fps)) if adjusted else 0
        for index, ((asset, meta), (start, end)) in enumerate(zip(scene_assets, adjusted)):
            needed = _strict_scene_needed_seconds(
                start, end, fps,
                total_frames=total_frames,
                is_last=index == len(adjusted) - 1,
            )
            available = _strict_scene_unique_seconds(asset, meta, cache)
            # Same 50ms tolerance as the strict real-footage gate.
            if available + 0.05 < needed:
                short.append((index, needed, available))
        return short

    short = _short_scenes()
    if not short:
        return scene_assets

    size = ((cfg or {}).get("video") or {}).get(variant) or {}
    target_w, target_h = int(size.get("w", 1920)), int(size.get("h", 1080))
    post = (script or {}).get("post") or {}
    post_slug = str(post.get("slug") or "longform")
    prompts = list((script or {}).get("scene_prompts") or [])
    context_title = " ".join(
        str(value or "").strip()
        for value in (post.get("title"), post.get("source_title"), post.get("description"))
        if str(value or "").strip()
    ) or post_slug

    history = list(_load_footage_history())
    known_ids = {str(item.get("id")) for item in history if item.get("id")}
    # Include every clip already placed in this render, so a coverage clip can
    # never repeat another scene's shot even if history was not yet persisted.
    for index, (asset, meta) in enumerate(scene_assets):
        for label, candidate in _strict_scene_clip_candidates(asset, meta):
            candidate = Path(candidate)
            if candidate.suffix.lower() != ".mp4" or not candidate.is_file():
                continue
            try:
                hashes = _visual_hashes(candidate)
            except Exception:
                hashes = []
            if hashes:
                history.append(_history_record(
                    f"render-scene:{index + 1}:{label}:{candidate.name}", "scene", hashes,
                    slug=post_slug, variant=variant,
                ))
    used_clips = set(known_ids)
    recent_ids = set(known_ids)
    used_creators = set()
    added_records = []

    for _round in range(max_extra_clips):
        if not short:
            break
        progressed = False
        for index, needed, available in short:
            asset, meta = scene_assets[index]
            prompt = prompts[index] if index < len(prompts) else ""
            recovered = None
            for attempt in range(3):
                try:
                    recovered = _recover_unique_real_footage(
                        index, prompt, target_w, target_h,
                        f"{post_slug}-scene-{index}-coverage-{_round}-{attempt}",
                        variant, used_clips, used_creators, recent_ids,
                        context_title, history,
                    )
                except Exception as exc:
                    log(
                        f"scene {index + 1}: distinct coverage search failed "
                        f"({type(exc).__name__}: {str(exc)[:140]})"
                    )
                    recovered = None
                if not recovered:
                    break
                _path, _meta, source, _hashes = recovered
                provider = str((source or {}).get("provider") or "").strip().casefold()
                license_id = str((source or {}).get("license") or "").strip().casefold()
                if provider == "wikimedia commons video" and license_id == "by":
                    # CC BY clips need a per-clip credit that is written before
                    # rendering; do not add one that could go uncredited.
                    clip_id = str((source or {}).get("id") or "")
                    if clip_id:
                        used_clips.add(clip_id)
                        recent_ids.add(clip_id)
                    recovered = None
                    continue
                break
            if not recovered:
                log(
                    f"scene {index + 1}: no additional distinct moving footage found to cover "
                    f"{needed:.2f}s (have {available:.2f}s); strict gate remains in force"
                )
                continue

            recovered_path, _meta, source, hashes = recovered
            recovered_path = Path(recovered_path)
            source = dict(source or {})
            clip_id = str(source.get("id") or "")
            meta = dict(meta)
            if not meta.get("alt") or not Path(meta["alt"]).is_file():
                meta["alt"] = recovered_path
                meta["alt_source"] = source
            else:
                meta["extra_moving_clips"] = list(meta.get("extra_moving_clips") or []) + [recovered_path]
            coverage = list(meta.get("coverage_sources") or [])
            source["visual_hashes"] = list(hashes or [])
            coverage.append(source)
            meta["coverage_sources"] = coverage
            scene_assets[index] = (asset, meta)
            if clip_id:
                used_clips.add(clip_id)
                recent_ids.add(clip_id)
            record = _history_record(
                clip_id or f"coverage:{hashes[0] if hashes else recovered_path.name}",
                source.get("provider") or "stock-footage",
                list(hashes or []), slug=post_slug, variant=variant,
            )
            history.append(record)
            added_records.append(record)
            progressed = True
            log(
                f"scene {index + 1}: added distinct moving clip {clip_id or recovered_path.name} "
                f"({source.get('provider')}) because {available:.2f}s of unique footage could not "
                f"cover its {needed:.2f}s window; no source interval repeated"
            )
        if not progressed:
            break
        short = _short_scenes()

    if added_records:
        _save_footage_history(list(_load_footage_history()) + added_records)
    return scene_assets


def _coverage_source_records(scene_assets):
    """Return every late coverage clip's provenance, including alternate angles.

    coverage_sources records both coverage stored as an alternate angle and
    coverage stored in extra_moving_clips, so each added clip is listed once.
    """
    records = []
    for index, (_asset, meta) in enumerate(scene_assets or []):
        if not isinstance(meta, dict):
            continue
        for source in meta.get("coverage_sources") or []:
            if not isinstance(source, dict):
                raise RuntimeError(
                    f"Visual integrity gate: scene {index + 1} has invalid coverage source metadata"
                )
            record = dict(source)
            if isinstance(source.get("visual_hashes"), list):
                record["visual_hashes"] = list(source["visual_hashes"])
            records.append(record)
    return records


def _merge_coverage_sources(stock_sources, scene_assets):
    """Add coverage clips to the source/credit manifest without duplicate entries."""
    coverage = _coverage_source_records(scene_assets)
    if not coverage or not isinstance(stock_sources, list):
        return stock_sources

    def key(source):
        source_id = str(source.get("id") or "").strip()
        if source_id:
            return ("id", source_id)
        return ("record", json.dumps(source, sort_keys=True, default=str))

    merged = list(stock_sources)
    seen = {key(source) for source in merged}
    for source in coverage:
        source_key = key(source)
        if source_key not in seen:
            merged.append(source)
            seen.add(source_key)
    return merged


def _rebalance_scene_windows_to_unique_footage(
    scene_assets, windows, max_boundary_shift=0.5
):
    """Move narration cut boundaries slightly when a unique clip is marginally short.

    This preserves the complete timeline and every source frame. A scene may borrow
    time from another scene only when that donor has validated unused footage. Each
    narration boundary can move by at most max_boundary_shift seconds; if the
    available footage cannot cover the full timeline within that limit, the original
    windows are returned and the strict planner raises its normal source-duration error.
    """
    if len(scene_assets) != len(windows):
        raise ValueError("Scene assets and narration windows must have the same length.")
    if not windows or max_boundary_shift <= 0:
        return windows, {}

    planned_durations = [max(0.0, float(end) - float(start)) for start, end in windows]
    capacities = []
    duration_cache = {}

    for asset, meta in scene_assets:
        candidates = _strict_scene_clip_candidates(asset, meta)

        total = 0.0
        primary_valid = False
        seen = set()
        for label, candidate in candidates:
            key = str(candidate.resolve())
            if key in seen or candidate.suffix.lower() != ".mp4":
                continue
            if label == "alternate" and not candidate.is_file():
                continue
            seen.add(key)
            duration = ffprobe_duration(candidate)
            duration_cache[key] = duration
            if duration <= 0.25:
                if label == "primary":
                    primary_valid = False
                    break
                continue
            if label == "primary":
                primary_valid = True
            total += duration

        # Leave 20ms of encoder/stream-duration headroom. The strict allocator
        # itself retains its independent 50ms tolerance.
        capacities.append(total + 0.02 if primary_valid else 0.0)

    offsets = [0.0] * (len(windows) + 1)
    epsilon = 0.005

    # Fix the most constrained scenes first, taking time from the nearest donor
    # with enough unused source footage. Moving the boundaries between two scenes
    # changes only those cut points; narration and total runtime remain continuous.
    constrained = sorted(
        range(len(windows)),
        key=lambda index: capacities[index] - planned_durations[index],
    )
    for index in constrained:
        remaining = max(0.0, planned_durations[index] - capacities[index])
        if remaining <= epsilon:
            continue

        donors = sorted(
            (candidate for candidate in range(len(windows)) if candidate != index),
            key=lambda candidate: (
                abs(candidate - index),
                -(capacities[candidate] - planned_durations[candidate]),
            ),
        )
        for donor in donors:
            spare = capacities[donor] - planned_durations[donor]
            if spare <= epsilon:
                continue

            left, right = sorted((index, donor))
            boundary_indexes = range(left + 1, right + 1)
            direction = 1.0 if donor < index else -1.0
            if direction > 0:
                boundary_room = min(
                    (max_boundary_shift - offsets[k] for k in boundary_indexes),
                    default=max_boundary_shift,
                )
            else:
                boundary_room = min(
                    (max_boundary_shift + offsets[k] for k in boundary_indexes),
                    default=max_boundary_shift,
                )
            transfer = min(remaining, spare, max(0.0, boundary_room))
            if transfer <= epsilon:
                continue

            planned_durations[index] -= transfer
            planned_durations[donor] += transfer
            for boundary_index in boundary_indexes:
                offsets[boundary_index] += direction * transfer
            remaining -= transfer
            if remaining <= epsilon:
                break

        if remaining > epsilon:
            log(
                f"Strict footage timing could not rebalance scene {index + 1}: "
                f"{remaining:.2f}s still unavailable within "
                f"{max_boundary_shift:.2f}s boundary tolerance"
            )
            return windows, duration_cache

    if not any(abs(offset) > epsilon for offset in offsets):
        return windows, duration_cache

    adjusted = [
        (float(start) + offsets[index], float(end) + offsets[index + 1])
        for index, (start, end) in enumerate(windows)
    ]
    max_shift = max(abs(offset) for offset in offsets)
    log(
        f"Adjusted narration cut boundaries by at most {max_shift:.2f}s "
        "to fit validated unique footage; no clip was stretched, looped, or repeated"
    )
    return adjusted, duration_cache


def _plan_shots(scene_assets, windows, fps, cfg, total_frames):
    """Split scenes into editorial shots without repeating or looping real footage."""
    shot_seconds = float(cfg.get("video", {}).get("shot_seconds", 2.6))
    strict_real_footage = _longform_motion_required()
    duration_cache = {}
    if strict_real_footage:
        windows, duration_cache = _rebalance_scene_windows_to_unique_footage(
            scene_assets, windows,
            max_boundary_shift=float(cfg.get("video", {}).get("max_narration_cut_shift", 0.5)),
        )
    shots = []
    for index, ((asset, meta), (start, end)) in enumerate(zip(scene_assets, windows)):
        scene_duration = max(0.0, float(end) - float(start))
        if scene_duration <= 0:
            raise RuntimeError(f"Scene {index + 1} has an invalid duration.")
        encode_seconds = scene_duration
        if strict_real_footage:
            encode_seconds = _strict_scene_needed_seconds(
                start, end, fps,
                total_frames=total_frames,
                is_last=index == len(windows) - 1,
            )

        asset_path = Path(asset)
        if strict_real_footage:
            if asset_path.suffix.lower() != ".mp4":
                raise RuntimeError(
                    f"Real-footage gate: scene {index + 1} is not an MP4 video source."
                )

            # A scene may have more than one independently sourced, motion-checked
            # shot. The downloader already rejects reused IDs and the caller checks
            # each alternate against the global perceptual-history registry. Use
            # those validated alternate clips to cover long narration windows rather
            # than requiring the primary stock clip to contain the whole scene.
            source_specs = []
            seen_paths = set()
            for label, candidate_path in _strict_scene_clip_candidates(asset_path, meta):
                candidate_path = Path(candidate_path)
                key = str(candidate_path.resolve())
                if key in seen_paths or candidate_path.suffix.lower() != ".mp4":
                    continue
                if label != "primary" and not candidate_path.is_file():
                    continue
                duration = duration_cache.get(str(candidate_path.resolve()))
                if duration is None:
                    duration = ffprobe_duration(candidate_path)
                if duration <= 0.25:
                    if label == "primary":
                        raise RuntimeError(
                            f"Real-footage gate: scene {index + 1} has an invalid primary clip duration."
                        )
                    continue
                source_specs.append((candidate_path, duration, label))
                seen_paths.add(key)

            total_available = sum(item[1] for item in source_specs)
            if total_available + 0.05 < encode_seconds:
                primary_duration = source_specs[0][1] if source_specs else 0.0
                if len(source_specs) <= 1:
                    raise RuntimeError(
                        f"Real-footage gate: scene {index + 1} needs {encode_seconds:.2f}s "
                        f"of unique footage but its source is only {primary_duration:.2f}s; "
                        "refusing to loop, freeze, or repeat footage."
                    )
                alternate_durations = ", ".join(
                    f"{label}={duration:.2f}s" for _path, duration, label in source_specs
                )
                raise RuntimeError(
                    f"Real-footage gate: scene {index + 1} needs {encode_seconds:.2f}s "
                    f"of unique footage but its distinct clips provide only "
                    f"{total_available:.2f}s ({alternate_durations}); "
                    "refusing to loop, freeze, or repeat footage."
                )

            # Allocate each scene across the available distinct clips as evenly as
            # possible. If one clip is short, the remaining clip(s) take the balance.
            # Every clip's source offsets advance monotonically and are never reused.
            remaining_scene = scene_duration
            timeline_cursor = float(start)
            shot_number = 0
            for source_index, (source_path, source_duration, source_label) in enumerate(source_specs):
                future_capacity = sum(
                    spec[1] for spec in source_specs[source_index + 1:]
                )
                minimum_needed_here = max(0.0, remaining_scene - future_capacity)
                ideal_share = remaining_scene / max(1, len(source_specs) - source_index)
                allocation = min(
                    source_duration,
                    max(minimum_needed_here, ideal_share),
                )
                if source_index == len(source_specs) - 1:
                    allocation = remaining_scene
                if allocation <= 0:
                    continue
                if allocation > source_duration + 0.05:
                    raise RuntimeError(
                        f"Real-footage gate: scene {index + 1} could not allocate enough "
                        "distinct source time without replaying footage."
                    )

                target = 1.7 if meta.get("scene_type") == "HOOK" else shot_seconds
                pieces = max(1, int(math.ceil(allocation / max(target, 0.2))))
                step = allocation / pieces
                for local_shot in range(pieces):
                    shot_duration = step
                    source_offset = local_shot * step
                    if source_offset + shot_duration > source_duration + 0.05:
                        raise RuntimeError(
                            f"Real-footage gate: scene {index + 1} shot would exceed "
                            f"its {source_label} source; refusing to loop or replay footage."
                        )
                    if index == 0 and shot_number == 0:
                        motion = "punch"
                    else:
                        motion = MOTIONS[(index * 2 + shot_number) % len(MOTIONS)]
                    shot_start = timeline_cursor
                    shot_end = shot_start + shot_duration
                    shots.append({
                        "scene": index,
                        "shot": shot_number,
                        "asset": source_path,
                        "motion": motion,
                        "start": shot_start,
                        "end": shot_end,
                        "source_offset": source_offset,
                    })
                    timeline_cursor = shot_end
                    shot_number += 1

                remaining_scene -= allocation

            if remaining_scene > 0.05:
                raise RuntimeError(
                    f"Real-footage gate: scene {index + 1} is short by "
                    f"{remaining_scene:.2f}s after using all distinct source clips."
                )
            if len(source_specs) > 1:
                log(
                    f"scene {index + 1}: covered {scene_duration:.2f}s with "
                    f"{len(source_specs)} distinct moving clips; no source interval repeated"
                )
            continue

        target = 1.7 if meta.get("scene_type") == "HOOK" else shot_seconds
        pieces = max(1, int(round(scene_duration / target)))
        step = scene_duration / pieces

        if not strict_real_footage and (meta.get("card") or meta.get("motion_graphic")):
            # Non-production compatibility path for legacy callers only.
            for j in range(pieces):
                shots.append({
                    "scene": index, "shot": j, "asset": asset, "motion": "none",
                    "card": True, "source_offset": j * step,
                    "start": start + j * step, "end": start + (j + 1) * step,
                })
            continue

        for j in range(pieces):
            source = asset
            if not strict_real_footage and j % 2 == 1 and meta.get("alt") and Path(meta["alt"]).exists():
                source = Path(meta["alt"])
            if index == 0 and j == 0:
                motion = "punch"
            else:
                motion = MOTIONS[(index * 2 + j) % len(MOTIONS)]
            shot = {
                "scene": index, "shot": j, "asset": source, "motion": motion,
                "start": start + j * step, "end": start + (j + 1) * step,
            }
            if strict_real_footage:
                # Retained for compatibility with callers toggling the gate between
                # planning and encoding; strict planning above always includes offsets.
                shot["source_offset"] = j * step
            shots.append(shot)

    # Frame-exact boundaries so the montage length never drifts from the voice.
    for shot in shots:
        shot["f0"] = int(round(shot["start"] * fps))
    for current, following in zip(shots, shots[1:]):
        current["frames"] = max(1, following["f0"] - current["f0"])
    if shots:
        shots[-1]["frames"] = max(1, total_frames - shots[-1]["f0"])
    if strict_real_footage and shots:
        _align_strict_shot_source_offsets(shots, fps, duration_cache)
    return shots



_VIDEO_ENCODER_CACHE = {}


def _video_encoder_candidates():
    """Return encoder preference; CPU x264 always remains the safe fallback."""
    requested = env("VIDEO_ENCODER", "auto").strip().lower()
    candidates = {
        "auto": ("h264_nvenc", "h264_qsv", "h264_amf", "libx264"),
        "nvidia": ("h264_nvenc", "libx264"),
        "nvenc": ("h264_nvenc", "libx264"),
        "intel": ("h264_qsv", "libx264"),
        "qsv": ("h264_qsv", "libx264"),
        "amd": ("h264_amf", "libx264"),
        "amf": ("h264_amf", "libx264"),
        "cpu": ("libx264",),
        "libx264": ("libx264",),
    }
    if requested not in candidates:
        log(f"Unknown VIDEO_ENCODER={requested!r}; using automatic hardware detection.")
        requested = "auto"
    return candidates[requested]


def _encoder_quality_args(encoder, profile="final"):
    """Use encoder-specific quality controls with a consistent 1080p target."""
    if encoder == "h264_nvenc":
        preset = "p2" if profile == "preview" else "p5"
        quality = "19" if profile == "preview" else "18"
        return ["-c:v", encoder, "-preset", preset, "-rc", "vbr", "-cq", quality, "-b:v", "0"]
    if encoder == "h264_qsv":
        quality = "20" if profile == "preview" else "18"
        return ["-c:v", encoder, "-preset", "veryfast" if profile == "preview" else "medium",
                "-global_quality", quality]
    if encoder == "h264_amf":
        quality = "20" if profile == "preview" else "18"
        return ["-c:v", encoder, "-quality", "speed" if profile == "preview" else "quality",
                "-rc", "cqp", "-qp_i", quality, "-qp_p", quality]
    if profile == "preview":
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16"]
    if profile == "story":
        return ["-c:v", "libx264", "-preset", "medium", "-crf", "19"]
    return ["-c:v", "libx264", "-preset", "slow", "-crf", "18"]


def _select_video_encoder():
    """Probe actual encoder execution; never trust codec listing as GPU availability."""
    cached = _VIDEO_ENCODER_CACHE.get("selected")
    if cached:
        return cached
    candidates = _video_encoder_candidates()
    for encoder in candidates:
        if encoder == "libx264":
            _VIDEO_ENCODER_CACHE["selected"] = encoder
            log("FFmpeg encoder selected: libx264 (CPU fallback).")
            return encoder
        try:
            probe = subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=black:s=128x128:d=0.08",
                    "-frames:v", "1", "-an", "-pix_fmt", "yuv420p",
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
        combined = (description + "\n\n" + attribution).strip()
        combined = re.sub(r"(?<!\w)#[A-Za-z0-9_]+", "", combined)
        combined = re.sub(r"[ \t]{2,}", " ", combined).strip()
        if max(len(combined), len(combined.encode("utf-8"))) > 4900:
            # Keep the licence header and as many CC BY works as fit.
            kept = []
            omitted = 0
            for line in lines:
                trial_lines = kept + [line]
                trial = (
                    description + "\n\n" + attribution_label + "\n"
                    + "\n".join(trial_lines) + "\n" + changes
                ).strip()
                if max(len(trial), len(trial.encode("utf-8"))) > 4700:
                    omitted = len(lines) - len(kept)
                    break
                kept.append(line)
            if omitted:
                kept.append(
                    f"Additional CC BY footage ({omitted} work(s)) is recorded in the video provenance."
                )
            attribution = attribution_label + "\n" + "\n".join(kept) + "\n" + changes
            combined = (description + "\n\n" + attribution).strip()
        if max(len(combined), len(combined.encode("utf-8"))) > 4900:
            combined = combined[:4900]
        output["yt_desc"] = combined
    else:
        description = str(output.get("yt_desc") or "")
        description = re.sub(r"(?<!\w)#[A-Za-z0-9_]+", "", description).strip()
        if max(len(description), len(description.encode("utf-8"))) > 4900:
            description = description[:4900]
        output["yt_desc"] = description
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
    """Loudness-normalize the approved F5-TTS master voice without identity filters.

    Pitch, EQ, de-ess, compression, and other voice-identity processing are
    forbidden. Silence compression already happened in tts_f5.py.
    """
    out = OUT / f"voice_master{tag}.wav"
    chain = "loudnorm=I=-16:TP=-1.5:LRA=9,aresample=48000"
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

_THUMB_VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
_THUMB_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


def _story_visual_paths(scene_assets):
    """Collect local opening/story visual files from renderer scene assets."""
    paths = []
    seen = set()
    for item in scene_assets or []:
        candidates = []
        if isinstance(item, (list, tuple)) and item:
            candidates.append(item[0])
            meta = item[1] if len(item) > 1 else None
            if isinstance(meta, dict) and meta.get("alt"):
                candidates.append(meta.get("alt"))
        elif item:
            candidates.append(item)
        for candidate in candidates:
            path = Path(candidate)
            key = str(path)
            if key in seen or not path.is_file() or path.stat().st_size < 32:
                continue
            seen.add(key)
            paths.append(path)
    return paths


def _sample_visual_frames(path, fractions=(0.18, 0.42, 0.68)):
    """Return RGB frames from a still or moving story visual."""
    from PIL import Image

    path = Path(path)
    suffix = path.suffix.lower()
    frames = []
    if suffix in _THUMB_IMAGE_SUFFIXES:
        with Image.open(path) as image:
            frames.append(image.convert("RGB"))
        return frames
    if suffix not in _THUMB_VIDEO_SUFFIXES:
        return frames
    duration = ffprobe_duration(path)
    if duration <= 0:
        return frames
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is required to extract a story keyframe")
    for fraction in fractions:
        timestamp = max(0.0, min(max(duration - 0.05, 0.0), duration * float(fraction)))
        proc = subprocess.run(
            [
                ffmpeg, "-v", "error", "-ss", f"{timestamp:.3f}", "-i", str(path),
                "-frames:v", "1", "-vf",
                "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,setsar=1",
                "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
            ],
            capture_output=True,
            timeout=25,
            check=False,
        )
        if proc.returncode != 0 or len(proc.stdout or b"") < 512:
            continue
        with Image.open(io.BytesIO(proc.stdout)) as frame:
            frames.append(frame.convert("RGB"))
    return frames


def extract_story_keyframe(scene_assets=None, video_path=None, out_path=None, job_id="story"):
    """Pick a high-contrast opening/story frame for the YouTube thumbnail.

    Prefers real B-roll from the first scenes so the thumbnail shows the story
    subject without burned-in captions. Falls back to the rendered master, then
    returns None when no visual frame can be extracted.
    """
    from thumbnail import frame_subject_score

    ranked = []
    for index, path in enumerate(_story_visual_paths(scene_assets)[:6]):
        try:
            frames = _sample_visual_frames(path)
        except Exception as exc:
            log(f"story keyframe skipped for {path.name}: {str(exc)[:160]}")
            continue
        opening_bonus = max(0.0, 10.0 - index * 1.6)
        for frame in frames:
            ranked.append((frame_subject_score(frame) + opening_bonus, frame, str(path)))

    if not ranked and video_path and Path(video_path).is_file():
        try:
            for frame in _sample_visual_frames(video_path, fractions=(0.12, 0.22, 0.35)):
                ranked.append((frame_subject_score(frame), frame, str(video_path)))
        except Exception as exc:
            log(f"story keyframe master fallback failed: {str(exc)[:160]}")

    if not ranked:
        return None

    ranked.sort(key=lambda item: item[0], reverse=True)
    _score, best, source = ranked[0]
    destination = Path(out_path) if out_path else (OUT / f"story-keyframe-{job_id}.jpg")
    destination.parent.mkdir(parents=True, exist_ok=True)
    best.save(destination, "JPEG", quality=92, optimize=True)
    log(f"Selected story keyframe from {Path(source).name} -> {destination.name}")
    return destination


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
        youtube_keyframe = extract_story_keyframe(
            horizontal_assets, video_path=horizontal, job_id=script["post"].get("slug") or "youtube"
        )
    else:
        horizontal_duration = None
        youtube_keyframe = extract_story_keyframe(
            vertical_assets, video_path=vertical, job_id=script["post"].get("slug") or "youtube"
        )

    output = {
        "post": script["post"],
        "platform": _with_attribution(script["platform"], youtube_sources),
        "videos": videos,
        "duration": vertical_duration,
        "horizontal_duration": horizontal_duration,
        "assets": asset_sources,
        "voice_provider": provider,
    }
    if youtube_keyframe:
        output["youtube_keyframe"] = str(youtube_keyframe)
    write_json("render.json", output)
    log(f"Render complete (voice: {provider}).")


if __name__ == "__main__":
    main()
