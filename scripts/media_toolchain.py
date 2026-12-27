"""Optional local media utilities used by the video-toolchain profiles.

Strict long-form can inspect footage with PySceneDetect and use WhisperX /
faster-whisper for captions. Auto-Editor, Demucs, Piper and Concat remain
explicit short-form, audio-repair, or workstation lanes so they never silently
change the locked long-form narrator or replace real stock footage.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def _which(*names: str) -> str | None:
    for name in names:
        path = shutil.which(name)
        if path:
            return path
    return None


def detect_scene_boundaries(video_path: str | Path, *, threshold: float = 27.0) -> list[dict[str, float]]:
    """Return cut boundaries from PySceneDetect without changing the source file."""
    from scenedetect import SceneManager, open_video
    from scenedetect.detectors import ContentDetector

    source = Path(video_path)
    if not source.is_file():
        raise FileNotFoundError(source)
    video = open_video(str(source))
    manager = SceneManager()
    manager.add_detector(ContentDetector(threshold=float(threshold)))
    manager.detect_scenes(video, show_progress=False)
    scenes = manager.get_scene_list()
    return [
        {
            "start": float(start.get_seconds()),
            "end": float(end.get_seconds()),
        }
        for start, end in scenes
        if end.get_seconds() > start.get_seconds()
    ]


def auto_edit_silence(
    input_path: str | Path,
    output_path: str | Path,
    *,
    margin_seconds: float = 0.18,
) -> Path:
    """Create an edited copy with Auto-Editor; never overwrite the source."""
    executable = _which("auto-editor", "auto_editor")
    if not executable:
        raise RuntimeError("Auto-Editor CLI is not installed")
    source = Path(input_path).resolve()
    destination = Path(output_path).resolve()
    if not source.is_file():
        raise FileNotFoundError(source)
    if source == destination:
        raise ValueError("Auto-Editor output must be a separate file")
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = [
        executable,
        str(source),
        "--output",
        str(destination),
        "--margin",
        f"{max(0.0, min(float(margin_seconds), 2.0))}sec",
    ]
    subprocess.run(command, check=True, capture_output=True, text=True, timeout=1800)
    if not destination.is_file() or destination.stat().st_size < 1024:
        raise RuntimeError("Auto-Editor did not produce a valid output file")
    return destination


def separate_audio_stems(input_path: str | Path, output_dir: str | Path, *, model: str = "htdemucs") -> Path:
    """Run optional Demucs stem separation into a separate output directory."""
    executable = _which("demucs")
    source = Path(input_path).resolve()
    destination = Path(output_dir).resolve()
    if not executable:
        raise RuntimeError("Demucs CLI is not installed")
    if not source.is_file():
        raise FileNotFoundError(source)
    destination.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [executable, "-n", model, "--out", str(destination), str(source)],
        check=True,
        capture_output=True,
        text=True,
        timeout=3600,
    )
    return destination


def piper_synthesize(
    text: str,
    model_path: str | Path,
    output_path: str | Path,
) -> Path:
    """Run local Piper TTS for previews/optional profiles, never as strict-longform voice."""
    executable = _which("piper")
    model = Path(model_path).resolve()
    destination = Path(output_path).resolve()
    if not executable:
        raise RuntimeError("Piper CLI is not installed")
    if not model.is_file():
        raise FileNotFoundError(model)
    if not str(text or "").strip():
        raise ValueError("Piper input text is empty")
    destination.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [executable, "--model", str(model), "--output_file", str(destination)],
        input=str(text),
        check=True,
        capture_output=True,
        text=True,
        timeout=600,
    )
    if not destination.is_file() or destination.stat().st_size < 1024:
        raise RuntimeError("Piper did not produce a valid audio file")
    return destination


def whisper_cpp_transcribe(
    audio_path: str | Path,
    *,
    model_path: str | Path | None = None,
) -> dict[str, Any]:
    """Transcribe with whisper.cpp and return its JSON document.

    This is an optional CPU-friendly independent transcript route. Callers must
    not treat segment-level timestamps as word alignment; use WhisperX or
    faster-whisper word timestamps for karaoke captions.
    """
    executable = _which("whisper-cli", "main")
    if not executable:
        raise RuntimeError("whisper.cpp CLI (whisper-cli) is not installed")
    model = Path(model_path or os.environ.get("WHISPER_CPP_MODEL", "")).expanduser()
    if not str(model) or not model.is_file():
        raise RuntimeError("Set WHISPER_CPP_MODEL to an installed ggml model file")
    source = Path(audio_path).resolve()
    if not source.is_file():
        raise FileNotFoundError(source)
    output_base = source.with_suffix("")
    json_path = output_base.with_name(output_base.name + "_whispercpp.json")
    subprocess.run(
        [
            executable,
            "-m", str(model),
            "-f", str(source),
            "-ojf",
            "-of", str(output_base.with_name(output_base.name + "_whispercpp")),
            "-np",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if not json_path.is_file():
        raise RuntimeError("whisper.cpp completed without writing its JSON output")
    with json_path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise RuntimeError("whisper.cpp JSON response was not an object")
    return payload


def concat_available() -> bool:
    """Check for the optional Concat desktop editor CLI; absence is non-fatal."""
    return _which("concat") is not None


def optional_tool_report() -> dict[str, bool]:
    """Report optional CLI availability without installing heavyweight packages."""
    return {
        "auto_editor": _which("auto-editor", "auto_editor") is not None,
        "whisper_cpp": _which("whisper-cli", "main") is not None,
        "demucs": _which("demucs") is not None,
        "piper": _which("piper") is not None,
        "concat": concat_available(),
    }


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Inspect optional local media tools.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = optional_tool_report()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for name, available in report.items():
            print(f"{name:16} {'available' if available else 'not installed (optional)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
