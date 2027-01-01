# Subject-driven YouTube thumbnail generator.
# Composes a 1280x720 thumbnail from a real story/B-roll frame, with cinematic
# contrast grading, a subtle vignette, and a punchy 2-4 word hook. Falls back
# to a dark cinematic canvas only when no visual frame is available.
# Called by platforms.post_youtube and the long-form pipeline; upload failures
# stay non-fatal at the blog-to-video boundary.
from __future__ import annotations

import math
import os
import re
import subprocess
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps, ImageStat

from common import OUT, STATE, log

WIDTH, HEIGHT = 1280, 720
MAX_BYTES = 2_000_000
SAFE_INSET = 64
FONT_DIR = STATE / "fonts"
FURL = {
    "Anton": "https://github.com/google/fonts/raw/main/ofl/anton/Anton-Regular.ttf",
    "BebasNeue": "https://github.com/google/fonts/raw/main/ofl/bebasneue/BebasNeue-Regular.ttf",
    "Oswald": "https://github.com/google/fonts/raw/main/ofl/oswald/Oswald%5Bwght%5D.ttf",
    "ArchivoBlack": "https://github.com/google/fonts/raw/main/ofl/archivoblack/ArchivoBlack-Regular.ttf",
}
FONTS = ["Anton"]
_SYS = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
_VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
_BRAND = re.compile(
    r"(?i)\b(?:astro\s*tobby|astrotobby|astrosignal|dijitol\s+nomad|ai\s*-\s*gems)\b"
)
_HASHTAG = re.compile(r"#\w+")
_STOP = {
    "A", "AN", "THE", "AND", "OR", "OF", "IN", "ON", "TO", "FOR", "WITH", "FROM",
    "BY", "AT", "AS", "IS", "ARE", "WAS", "WERE", "BE", "THIS", "THAT", "ITS",
    "IT", "INTO", "OVER", "AFTER", "BEFORE", "ABOUT", "HOW", "WHAT", "WHY",
    "WHEN", "YOUR", "YOU", "OUR", "THEIR",
}
_CLICKBAIT_PHRASES = (
    "YOU WONT BELIEVE",
    "YOU WON'T BELIEVE",
    "MUST WATCH",
    "GONE WRONG",
    "SHOCKING TRUTH",
    "WILL SHOCK YOU",
    "DOCTORS HATE",
)
_CLICKBAIT_WORDS = {
    "SHOCKING", "UNBELIEVABLE", "INSANE", "VIRAL", "CLICKBAIT", "WOW", "OMG",
}


def _ensure_fonts():
    global FONTS
    FONT_DIR.mkdir(parents=True, exist_ok=True)
    ok = []
    for name, url in FURL.items():
        path = FONT_DIR / (name + ".ttf")
        if not path.exists():
            try:
                response = requests.get(url, timeout=45)
                if response.status_code == 200 and len(response.content) > 10000:
                    path.write_bytes(response.content)
            except Exception:
                pass
        if path.exists():
            ok.append(name)
    FONTS = ok or (["__sys__"] if os.path.exists(_SYS) else ["__def__"])


def F(name, size):
    try:
        if name not in ("__sys__", "__def__"):
            return ImageFont.truetype(str(FONT_DIR / (name + ".ttf")), size)
    except Exception:
        pass
    if os.path.exists(_SYS):
        return ImageFont.truetype(_SYS, size)
    return ImageFont.load_default()


def _clean_title(title):
    text = _HASHTAG.sub(" ", str(title or ""))
    text = _BRAND.sub(" ", text)
    text = re.sub(r"[^\w$%'+\- ]+", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def _title_words(title):
    return re.findall(r"[A-Za-z0-9$%']+", _clean_title(title).upper())


def hook_phrase(title):
    """Return a punchy 2-4 word visual hook that does not copy the full title."""
    words = _title_words(title)
    primary = re.split(r"\s+[—–|:]\s+", _clean_title(title), maxsplit=1)[0]
    primary_words = re.findall(r"[A-Za-z0-9$%']+", primary.upper()) or words
    content = [word for word in primary_words if word not in _STOP and word not in _CLICKBAIT_WORDS]
    if len(content) < 2:
        content = [word for word in words if word not in _STOP and word not in _CLICKBAIT_WORDS]
    if len(content) >= 3:
        chosen = content[:3]
    elif len(content) == 2:
        chosen = content
    elif len(primary_words) >= 2:
        chosen = primary_words[:2]
    elif len(words) >= 2:
        chosen = words[:2]
    elif words:
        chosen = [words[0], "STORY"] if words[0] != "STORY" else [words[0], "FOCUS"]
    else:
        chosen = ["UNTOLD", "STORY"]

    phrase = " ".join(chosen[:4])
    for banned in _CLICKBAIT_PHRASES:
        phrase = phrase.replace(banned, "").strip()
    phrase = re.sub(r"\s+", " ", phrase).strip()
    hook_words = phrase.split()
    if len(hook_words) > 4:
        hook_words = hook_words[:4]
    if len(hook_words) < 2:
        extras = [word for word in words if word not in hook_words]
        hook_words.extend(extras[: 2 - len(hook_words)])
    if len(hook_words) < 2:
        hook_words = (hook_words + ["STORY", "FOCUS"])[:2]

    full_title = " ".join(words)
    candidate = " ".join(hook_words[:4])
    if full_title and candidate == full_title and len(hook_words) > 2:
        hook_words = hook_words[:-1]
        candidate = " ".join(hook_words)
    elif full_title and candidate == full_title and len(words) >= 2:
        # Keep a 2-word hook, but do not reprint a 2-word title verbatim.
        hook_words = [words[-1], words[0]] if words[0] != words[-1] else [words[0], "FOCUS"]
        candidate = " ".join(hook_words)
    if len(candidate.split()) < 2:
        candidate = "UNTOLD STORY"
    return candidate


def _cover_resize(image):
    image = ImageOps.exif_transpose(image).convert("RGB")
    return ImageOps.fit(image, (WIDTH, HEIGHT), method=Image.Resampling.LANCZOS, centering=(0.5, 0.42))


def _vignette_mask(size, strength=150):
    width, height = size
    small = Image.new("L", (64, 36), 0)
    pixels = small.load()
    cx, cy = 31.5, 17.5
    max_d = math.hypot(cx, cy)
    for y in range(36):
        for x in range(64):
            distance = math.hypot(x - cx, y - cy) / max_d
            pixels[x, y] = int(min(255, (distance ** 1.7) * strength))
    return small.resize(size, Image.Resampling.BICUBIC)


def grade_cinematic(image):
    """Dark, high-contrast cinematic grade with a subtle vignette for text."""
    graded = _cover_resize(image)
    graded = ImageEnhance.Contrast(graded).enhance(1.22)
    graded = ImageEnhance.Color(graded).enhance(0.90)
    graded = ImageEnhance.Brightness(graded).enhance(0.84)
    graded = ImageEnhance.Sharpness(graded).enhance(1.08)
    dark = Image.new("RGB", graded.size, (4, 6, 10))
    graded = Image.composite(dark, graded, _vignette_mask(graded.size, 158))
    shade = Image.new("RGBA", graded.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(shade)
    for y in range(HEIGHT):
        if y < 250:
            continue
        alpha = int(175 * ((y - 250) / (HEIGHT - 250)) ** 1.15)
        draw.line([(0, y), (WIDTH, y)], fill=(3, 5, 10, alpha))
    return Image.alpha_composite(graded.convert("RGBA"), shade).convert("RGB")


def _fallback_canvas():
    canvas = Image.new("RGB", (WIDTH, HEIGHT), (8, 10, 16))
    draw = ImageDraw.Draw(canvas)
    for y in range(HEIGHT):
        tone = int(10 + 18 * (y / HEIGHT))
        draw.line([(0, y), (WIDTH, y)], fill=(tone, tone + 2, tone + 8))
    return grade_cinematic(canvas)


def _text_size(draw, text, font, stroke=0):
    box = draw.textbbox((0, 0), text, font=font, stroke_width=stroke)
    return box[2] - box[0], box[3] - box[1]


def _fit_hook_font(draw, lines, max_width, max_height):
    _ensure_fonts()
    font_name = "Anton" if "Anton" in FONTS else (FONTS[0] if FONTS else "__sys__")
    for size in range(118, 47, -4):
        font = F(font_name, size)
        widths = [_text_size(draw, line, font, 6)[0] for line in lines]
        heights = [_text_size(draw, line, font, 6)[1] for line in lines]
        line_gap = int(size * 0.92)
        total_h = line_gap * (len(lines) - 1) + max(heights or [0])
        if max(widths or [0]) <= max_width and total_h <= max_height:
            return font, line_gap
    font = F(font_name, 48)
    return font, 46


def _hook_lines(hook):
    words = hook.split()
    if len(words) <= 2:
        return [hook]
    if len(words) == 3:
        return [" ".join(words[:2]), words[2]]
    return [" ".join(words[:2]), " ".join(words[2:])]


def overlay_hook(image, hook):
    canvas = image.convert("RGBA")
    draw = ImageDraw.Draw(canvas)
    lines = _hook_lines(hook)
    max_width = WIDTH - (SAFE_INSET * 2) - 180  # keep clear of the duration badge
    font, line_gap = _fit_hook_font(draw, lines, max_width, 250)
    heights = [_text_size(draw, line, font, 6)[1] for line in lines]
    block_h = line_gap * (len(lines) - 1) + max(heights or [0])
    y = HEIGHT - SAFE_INSET - block_h - 18
    for index, line in enumerate(lines):
        draw.text(
            (SAFE_INSET, y + index * line_gap),
            line,
            font=font,
            fill=(255, 255, 255, 255),
            stroke_width=6,
            stroke_fill=(0, 0, 0, 235),
        )
    return canvas.convert("RGB")


def extract_video_frame(video_path, timestamp, out_path):
    video_path = Path(video_path)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{float(timestamp):.3f}", "-i", str(video_path),
            "-frames:v", "1", "-vf",
            "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,setsar=1",
            "-q:v", "2", str(out_path),
        ],
        check=True,
        timeout=120,
    )
    if not out_path.is_file() or out_path.stat().st_size < 32:
        raise RuntimeError(f"Could not extract a thumbnail frame from {video_path}")
    return out_path


def load_visual_frame(visual_path=None, video_path=None, timestamp=1.0, scratch_path=None):
    """Load a real story image or extract a frame from B-roll/master video."""
    candidates = []
    if visual_path:
        candidates.append(Path(visual_path))
    if video_path:
        candidates.append(Path(video_path))
    for path in candidates:
        if not path.is_file() or path.stat().st_size < 32:
            continue
        suffix = path.suffix.lower()
        try:
            if suffix in _IMAGE_SUFFIXES:
                with Image.open(path) as image:
                    image.load()
                    return _cover_resize(image), "story-frame"
            if suffix in _VIDEO_SUFFIXES:
                frame_path = Path(scratch_path) if scratch_path else (OUT / f"{path.stem}-thumb-frame.jpg")
                extract_video_frame(path, timestamp, frame_path)
                with Image.open(frame_path) as image:
                    image.load()
                    return _cover_resize(image), "video-frame"
        except Exception as exc:
            log(f"thumbnail visual load failed for {path.name}: {str(exc)[:180]}")
    return None, "fallback"


def _save_jpeg(image, out_path):
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    for quality in (90, 84, 78, 70):
        image.save(out_path, "JPEG", quality=quality, optimize=True, progressive=True)
        if out_path.stat().st_size <= MAX_BYTES:
            return out_path
    raise RuntimeError("Generated thumbnail exceeds YouTube's 2 MB limit")


def compose_thumbnail(title, visual_path=None, video_path=None, output_path=None,
                      timestamp=1.0, hook=None):
    """Compose a 1280x720 subject-driven thumbnail and return path plus metadata."""
    if hook:
        hook_text = " ".join(str(hook).replace("#", " ").upper().split())
        if not (2 <= len(hook_text.split()) <= 4):
            hook_text = hook_phrase(title)
    else:
        hook_text = hook_phrase(title)
    frame, source = load_visual_frame(
        visual_path=visual_path,
        video_path=video_path,
        timestamp=timestamp,
        scratch_path=(Path(output_path).with_suffix(".frame.jpg") if output_path else None),
    )
    base = grade_cinematic(frame) if frame is not None else _fallback_canvas()
    composed = overlay_hook(base, hook_text)
    if composed.size != (WIDTH, HEIGHT):
        raise RuntimeError(f"Thumbnail dimensions must be {WIDTH}x{HEIGHT}, got {composed.size}")
    out_path = Path(output_path) if output_path else (OUT / "thumb.jpg")
    _save_jpeg(composed, out_path)
    return out_path, {
        "ok": True,
        "headline": hook_text,
        "source": source,
        "width": WIDTH,
        "height": HEIGHT,
        "bytes": out_path.stat().st_size,
        "used_real_frame": source != "fallback",
    }


def frame_subject_score(image):
    """Score a candidate frame for contrast, mid-level exposure, and subject energy."""
    sample = _cover_resize(image).resize((160, 90), Image.Resampling.BILINEAR)
    gray = ImageOps.grayscale(sample)
    stats = ImageStat.Stat(gray)
    contrast = float(stats.stddev[0])
    brightness = float(stats.mean[0])
    exposure = 1.0 - min(1.0, abs(brightness - 112) / 112)
    edges = gray.filter(ImageFilter.FIND_EDGES)
    edge_energy = float(ImageStat.Stat(edges).mean[0])
    color = ImageStat.Stat(sample)
    colorfulness = sum(color.stddev) / 3.0
    return (contrast * 1.4) + (exposure * 28) + (edge_energy * 0.8) + (colorfulness * 0.35)


def render(ph, bdg=None, combo=None, visual_path=None, video_path=None):
    """Backward-compatible renderer used by older callers; always subject-driven."""
    path, _meta = compose_thumbnail(ph, visual_path=visual_path, video_path=video_path)
    with Image.open(path) as image:
        return image.convert("RGB")


def set_thumbnail_for(yt, video_id, title, visual_path=None, video_path=None):
    """Generate a unique thumbnail and set it on video_id. Returns a small status dict."""
    from googleapiclient.http import MediaFileUpload

    out_path = OUT / f"thumb_{video_id}.jpg"
    composed, meta = compose_thumbnail(
        title,
        visual_path=visual_path,
        video_path=video_path,
        output_path=out_path,
    )
    yt.thumbnails().set(
        videoId=video_id,
        media_body=MediaFileUpload(str(composed), mimetype="image/jpeg"),
    ).execute()
    return {
        "ok": True,
        "headline": meta["headline"],
        "source": meta["source"],
        "bytes": meta["bytes"],
        "width": meta["width"],
        "height": meta["height"],
    }
