"""Optional, zero-API-cost sd.cpp image generation for isolated render pipelines.

The adapter is deliberately opt-in. It never downloads model weights or installs
an engine; both must already exist on the machine executing the render.
"""
from __future__ import annotations

import hashlib
import math
import os
import shutil
import subprocess
from pathlib import Path


PIPELINE_PREFIXES = {
    "blog2video": "BLOG2VIDEO",
    "ai_gems_longform": "AI_GEMS_LONGFORM",
}


def _enabled(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def pipeline_from_environment() -> str | None:
    """Return the one explicitly enabled pipeline, never infer from shared defaults."""
    if _enabled(os.environ.get("BLOG2VIDEO_SHORTFORM_ONLY")):
        return "blog2video" if _enabled(os.environ.get("BLOG2VIDEO_SDCPP_ENABLED")) else None
    if _enabled(os.environ.get("AI_GEMS_LONGFORM_SDCPP_ENABLED")):
        return "ai_gems_longform"
    return None


def _integer_setting(prefix: str, name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(f"{prefix}_SDCPP_{name}", "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError as exc:
        raise ValueError(f"{prefix}_SDCPP_{name} must be an integer") from exc
    return max(low, min(high, value))


def _float_setting(prefix: str, name: str, default: float) -> float:
    raw = os.environ.get(f"{prefix}_SDCPP_{name}", "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError as exc:
        raise ValueError(f"{prefix}_SDCPP_{name} must be numeric") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{prefix}_SDCPP_{name} must be a finite positive number")
    return value


def generation_dimensions(target_width: int, target_height: int, maximum: int = 768) -> tuple[int, int]:
    """Fit an aspect ratio inside a memory-conscious square bound, aligned to 64px."""
    if target_width <= 0 or target_height <= 0:
        raise ValueError("Target dimensions must be positive")
    maximum = max(256, min(1024, (int(maximum) // 64) * 64))
    ratio = target_width / target_height
    if ratio >= 1:
        width = maximum
        height = max(256, int(round((width / ratio) / 64)) * 64)
    else:
        height = maximum
        width = max(256, int(round((height * ratio) / 64)) * 64)
    return width, height


def _resolve_binary(raw_path: str) -> Path:
    candidate = Path(raw_path).expanduser()
    if candidate.is_file():
        return candidate.resolve()
    found = shutil.which(raw_path)
    if found:
        return Path(found).resolve()
    raise FileNotFoundError(f"sd.cpp executable was not found: {raw_path}")


def _runtime_environment(binary: Path) -> dict[str, str]:
    env = os.environ.copy()
    binary_dir = str(binary.parent)
    env["PATH"] = binary_dir + os.pathsep + env.get("PATH", "")
    for name in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        env[name] = binary_dir + os.pathsep + env.get(name, "")
    return env


def generate_scene_image(
    prompt: str,
    destination: str | Path,
    target_width: int,
    target_height: int,
    seed: int,
    pipeline: str,
) -> tuple[Path, dict] | None:
    """Generate one PNG through a preinstalled sd-cli; return None when disabled."""
    prefix = PIPELINE_PREFIXES.get(pipeline)
    if not prefix:
        raise ValueError(f"Unsupported render pipeline: {pipeline}")
    if not _enabled(os.environ.get(f"{prefix}_SDCPP_ENABLED")):
        return None

    raw_binary = os.environ.get(f"{prefix}_SDCPP_BINARY", "").strip()
    raw_model = os.environ.get(f"{prefix}_SDCPP_MODEL", "").strip()
    if not raw_binary or not raw_model:
        raise RuntimeError(
            f"{prefix} sd.cpp is enabled but {prefix}_SDCPP_BINARY or "
            f"{prefix}_SDCPP_MODEL is missing"
        )

    binary = _resolve_binary(raw_binary)
    model = Path(raw_model).expanduser()
    if not model.is_file():
        raise FileNotFoundError(f"sd.cpp model file was not found: {model}")

    maximum = _integer_setting(prefix, "MAX_DIMENSION", 768, 256, 1024)
    width, height = generation_dimensions(target_width, target_height, maximum)
    steps = _integer_setting(prefix, "STEPS", 15, 4, 50)
    timeout = _integer_setting(prefix, "TIMEOUT_SECONDS", 300, 60, 1200)
    cfg_scale = _float_setting(prefix, "CFG_SCALE", 7.0)
    sampling = os.environ.get(f"{prefix}_SDCPP_SAMPLING_METHOD", "euler_a").strip() or "euler_a"
    scheduler = os.environ.get(f"{prefix}_SDCPP_SCHEDULER", "").strip()

    output = Path(destination).with_suffix(".png")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)

    command = [
        str(binary),
        "-m", str(model.resolve()),
        "-p", " ".join(str(prompt).split()),
        "-n", os.environ.get(
            f"{prefix}_SDCPP_NEGATIVE_PROMPT",
            "text, letters, captions, watermark, logo, brand mark, signature, collage, "
            "infographic, vector art, flat illustration, repeated template, abstract shapes, "
            "distorted faces, extra fingers, low resolution, blurry, malformed",
        ),
        "-o", str(output.resolve()),
        "--steps", str(steps),
        "-H", str(height),
        "-W", str(width),
        "--cfg-scale", str(cfg_scale),
        "--seed", str(int(seed)),
        "--sampling-method", sampling,
    ]
    if scheduler:
        command.extend(["--scheduler", scheduler])
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=_runtime_environment(binary),
        )
    except subprocess.TimeoutExpired as exc:
        output.unlink(missing_ok=True)
        raise RuntimeError(f"sd.cpp exceeded its {timeout}s scene timeout") from exc
    except OSError as exc:
        output.unlink(missing_ok=True)
        raise RuntimeError(f"sd.cpp could not be launched: {exc}") from exc

    if result.returncode != 0:
        output.unlink(missing_ok=True)
        detail = (result.stderr or result.stdout or "no engine output").strip()
        raise RuntimeError(f"sd.cpp exited {result.returncode}: {detail[-1800:]}")
    if not output.is_file() or output.stat().st_size < 1024:
        output.unlink(missing_ok=True)
        raise RuntimeError("sd.cpp reported success but did not create a usable image")

    try:
        from PIL import Image
        with Image.open(output) as image:
            if image.format != "PNG":
                raise RuntimeError(f"sd.cpp output is {image.format or 'unknown'}, not PNG")
            image.verify()
    except Exception as exc:
        output.unlink(missing_ok=True)
        raise RuntimeError(f"sd.cpp output failed image validation: {exc}") from exc

    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    source = {
        "id": f"sd.cpp:{digest[:24]}",
        "provider": "sd.cpp-local",
        "pipeline": pipeline,
        "sha256": digest,
        "width": width,
        "height": height,
        "steps": steps,
        "seed": int(seed),
    }
    return output, source
