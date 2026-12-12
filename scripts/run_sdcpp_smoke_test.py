"""Generate one real local sd.cpp image for a non-publishing CI smoke test."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from local_image_backend import generate_scene_image, pipeline_from_environment  # noqa: E402


def main() -> int:
    pipeline = pipeline_from_environment()
    if pipeline != "blog2video":
        raise RuntimeError(
            "Smoke test must be isolated to blog2video; "
            "set BLOG2VIDEO_SHORTFORM_ONLY=true and BLOG2VIDEO_SDCPP_ENABLED=true"
        )

    output_dir = Path(os.environ.get("SDCPP_SMOKE_OUTPUT_DIR", "artifacts"))
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / "sd-cpp-smoke.tmp"

    result = generate_scene_image(
        prompt=(
            "cinematic editorial photograph of a small independent technology workshop "
            "in Nairobi, a developer working at a wooden desk with a laptop, warm morning "
            "window light, realistic documentary photography, natural composition, "
            "fine detail, no text, no watermark"
        ),
        destination=destination,
        target_width=512,
        target_height=512,
        seed=314159,
        pipeline="blog2video",
    )
    if result is None:
        raise RuntimeError("The short-form local image backend unexpectedly returned disabled")

    image_path, source = result
    metadata = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "engine": "stable-diffusion.cpp",
        "model": "darkmaniac7/TokForge-DreamShaper-LCM-GGUF-q4",
        "model_file": "dreamshaper-7-lcm-q4_0.gguf",
        "model_sha256": os.environ.get("SDCPP_MODEL_SHA256"),
        "pipeline": pipeline,
        "sampler": os.environ.get("BLOG2VIDEO_SDCPP_SAMPLING_METHOD"),
        "scheduler": os.environ.get("BLOG2VIDEO_SDCPP_SCHEDULER"),
        "source": source,
        "image_path": str(image_path),
        "image_bytes": image_path.stat().st_size,
    }
    metadata_path = image_path.with_suffix(".json")
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print(json.dumps(metadata, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
