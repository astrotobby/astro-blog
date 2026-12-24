"""Run an explicitly configured Hugging Face Gradio Space and record output provenance.

This generic adapter does not assume a particular Wan Space API schema. Inspect the
Space's "Use via API" panel, save positional inputs as a JSON array, then run it.
"""
from __future__ import annotations
import argparse, hashlib, json, os, shutil, subprocess
from pathlib import Path
from typing import Any

def _find_file(value: Any) -> Path | None:
    if isinstance(value, str):
        path = Path(value)
        return path if path.is_file() else None
    if isinstance(value, dict):
        for key in ("path", "name", "video", "value"):
            if key in value:
                found = _find_file(value[key])
                if found: return found
    if isinstance(value, (list, tuple)):
        for item in value:
            found = _find_file(item)
            if found: return found
    return None

def run_space(args_json: str | Path, output: str | Path, timeout: int = 900) -> dict[str, Any]:
    if os.getenv("WAN22_ENABLED", "").lower() not in {"1", "true", "yes"}:
        raise RuntimeError("Set WAN22_ENABLED=true to explicitly enable remote generation")
    space_id = os.getenv("WAN22_SPACE_ID", "").strip()
    api_name = os.getenv("WAN22_API_NAME", "").strip()
    if not space_id or not api_name:
        raise RuntimeError("WAN22_SPACE_ID and WAN22_API_NAME must match a verified Space and its API panel")
    if not 30 <= timeout <= 3600:
        raise ValueError("timeout must be between 30 and 3600 seconds")
    inputs = json.loads(Path(args_json).read_text(encoding="utf-8"))
    if not isinstance(inputs, list):
        raise ValueError("args-json must contain a JSON array of positional Gradio inputs")
    from gradio_client import Client
    client = Client(space_id, token=os.getenv("HF_TOKEN") or None)
    job = client.submit(*inputs, api_name=api_name)
    result = job.result(timeout=timeout)
    source = _find_file(result)
    if source is None:
        raise RuntimeError(f"Space completed but returned no local file path: {result!r}")
    target = Path(output).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() != target:
        shutil.copy2(source, target)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
        "format=duration:stream=codec_type,width,height", "-of", "json", str(target)],
        capture_output=True, text=True, check=True)
    media = json.loads(probe.stdout)
    streams = media.get("streams", [])
    if not any(s.get("codec_type") == "video" for s in streams):
        target.unlink(missing_ok=True)
        raise RuntimeError("Space output is not a valid video")
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    metadata = {"space_id": space_id, "api_name": api_name, "sha256": digest,
        "file": target.name, "synthetic": True, "strict_longform_eligible": False,
        "duration_seconds": float(media.get("format", {}).get("duration", 0)),
        "streams": streams}
    target.with_suffix(target.suffix + ".provenance.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return metadata

def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--args-json", required=True, help="JSON array matching the selected Space API endpoint")
    p.add_argument("--output", required=True); p.add_argument("--timeout", type=int, default=900)
    a = p.parse_args(); print(json.dumps(run_space(a.args_json, a.output, a.timeout), indent=2)); return 0
if __name__ == "__main__": raise SystemExit(main())
