"""Video toolchain registry, runtime preflight, and optional WhisperX alignment.

The production renderer remains FFmpeg-first. WhisperX is opt-in and falls back
to the already-installed faster-whisper path when disabled or unavailable.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "video-tools.json"
CORE_COMMANDS = ("ffmpeg", "ffprobe")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def load_registry() -> dict[str, Any]:
    with REGISTRY_PATH.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value.get("tools"), list):
        raise ValueError("video-tools.json must contain a tools array")
    return value


def _module_available(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return module_name in sys.modules


def _probe(entry: dict[str, Any]) -> bool | None:
    probe = str(entry.get("probe") or "none")
    if probe == "none":
        return None
    kind, _, value = probe.partition(":")
    if kind == "command":
        return shutil.which(value) is not None
    if kind == "python":
        return _module_available(value)
    if kind == "path":
        return (ROOT / value).exists()
    raise ValueError(f"Unsupported probe type for {entry.get('id')}: {probe}")


def runtime_report() -> dict[str, Any]:
    registry = load_registry()
    rows = []
    for entry in registry["tools"]:
        available = _probe(entry)
        rows.append({
            "id": entry["id"],
            "repository": entry["repository"],
            "stage": entry.get("stage", []),
            "route": entry.get("route", "optional"),
            "probe": entry.get("probe", "none"),
            "available": available,
            "status": (
                "available" if available is True
                else "missing" if available is False
                else "agent-or-human"
            ),
        })
    missing_core = [name for name in CORE_COMMANDS if shutil.which(name) is None]
    return {
        "schema_version": 1,
        "registry": str(REGISTRY_PATH.relative_to(ROOT)),
        "core_ready": not missing_core,
        "missing_core": missing_core,
        "tools": rows,
    }


def transcribe_with_whisperx(audio_path: str | Path) -> list[dict[str, Any]]:
    """Return aligned word timings from WhisperX without enabling diarization.

    The caller owns fallback behavior. This function raises on missing models,
    unsupported languages, or alignment failures so faster-whisper can take over.
    """
    import whisperx  # type: ignore[import-not-found]

    device = _env("WHISPERX_DEVICE", "cpu").lower()
    if device not in {"cpu", "cuda"} and not device.startswith("cuda:"):
        raise ValueError("WHISPERX_DEVICE must be 'cpu' or 'cuda[:index]'")
    default_compute = "float16" if device.startswith("cuda") else "int8"
    compute_type = _env("WHISPERX_COMPUTE_TYPE", default_compute)
    model_name = _env("WHISPERX_MODEL", "base")
    language = _env("WHISPERX_LANGUAGE", "en") or "en"
    try:
        batch_size = int(_env("WHISPERX_BATCH_SIZE", "4"))
    except ValueError as exc:
        raise ValueError("WHISPERX_BATCH_SIZE must be an integer") from exc
    if not 1 <= batch_size <= 32:
        raise ValueError("WHISPERX_BATCH_SIZE must be between 1 and 32")

    audio = whisperx.load_audio(str(Path(audio_path)))
    model = whisperx.load_model(model_name, device=device, compute_type=compute_type)
    result = model.transcribe(audio, batch_size=batch_size, language=language)
    detected_language = str(result.get("language") or language)
    segments = result.get("segments") or []
    if not segments:
        return []

    align_model, metadata = whisperx.load_align_model(
        language_code=detected_language,
        device=device,
    )
    aligned = whisperx.align(
        segments,
        align_model,
        metadata,
        audio,
        device,
        return_char_alignments=False,
    )

    words: list[dict[str, Any]] = []
    for segment in aligned.get("segments") or []:
        for item in segment.get("words") or []:
            label = str(item.get("word") or "").strip()
            start, end = item.get("start"), item.get("end")
            if not label or start is None or end is None:
                continue
            try:
                start_value, end_value = float(start), float(end)
            except (TypeError, ValueError):
                continue
            if start_value < 0 or end_value <= start_value:
                continue
            if words and label[0] in ".,%:;!?" and start_value - words[-1]["end"] < 0.15:
                words[-1]["text"] += label
                words[-1]["end"] = end_value
            else:
                words.append({"text": label, "start": start_value, "end": end_value})
    return words


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect the configured video production toolchain.")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON.")
    parser.add_argument("--require-core", action="store_true", help="Require FFmpeg and ffprobe.")
    args = parser.parse_args(argv)

    report = runtime_report()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("Video toolchain")
        for row in report["tools"]:
            print(f"- {row['id']:<18} {row['status']:<14} {row['route']}")
        print("Core renderer: " + ("ready" if report["core_ready"] else "missing " + ", ".join(report["missing_core"])))
        print("Optional tools are reported, not installed automatically.")
    return 2 if args.require_core and not report["core_ready"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
