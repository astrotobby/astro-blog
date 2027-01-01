"""Isolated F5-TTS CLI for the approved Astro Tobby master voice.

Invoked by scripts/tts_f5.py inside .venv-f5tts. Loads F5TTS_v1_Base once,
synthesizes sentence-boundary chunks with the approved parameters, and writes
one 24 kHz mono WAV. Never substitutes another TTS engine.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

APPROVED_SPEED = 1.12
APPROVED_NFE_STEP = 48
APPROVED_CFG_STRENGTH = 2.5
APPROVED_SEED = 42
APPROVED_REMOVE_SILENCE = True


def _log(msg: str) -> None:
    print(f"[f5-tts] {msg}", file=sys.stderr, flush=True)


def _configure_cpu_threads() -> int:
    """Use every available CPU thread on hosted runners without spawning extra models."""
    threads = max(1, int(os.cpu_count() or 1))
    os.environ.setdefault("OMP_NUM_THREADS", str(threads))
    os.environ.setdefault("MKL_NUM_THREADS", str(threads))
    try:
        import torch

        torch.set_num_threads(threads)
        interop = max(1, min(4, threads))
        try:
            torch.set_num_interop_threads(interop)
        except RuntimeError:
            pass
    except Exception:
        pass
    return threads


def _load_chunks(path: Path) -> list[str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list) or not payload:
        raise RuntimeError("F5-TTS chunk file must contain a non-empty JSON list of strings")
    chunks = []
    for item in payload:
        text = str(item or "").strip()
        if not text:
            raise RuntimeError("F5-TTS chunk file contains an empty chunk")
        chunks.append(text)
    return chunks


def synthesize_chunks(
    chunks: list[str],
    ref_audio: Path,
    ref_text: str,
    out_dir: Path,
    *,
    model: str,
    speed: float,
    nfe_step: int,
    cfg_strength: float,
    seed: int,
    remove_silence: bool,
) -> list[Path]:
    if not remove_silence:
        raise RuntimeError("Approved master voice requires remove_silence=True")
    if abs(float(speed) - APPROVED_SPEED) > 1e-9:
        raise RuntimeError(f"Approved master voice requires speed={APPROVED_SPEED}")
    if int(nfe_step) != APPROVED_NFE_STEP:
        raise RuntimeError(f"Approved master voice requires nfe_step={APPROVED_NFE_STEP}")
    if abs(float(cfg_strength) - APPROVED_CFG_STRENGTH) > 1e-9:
        raise RuntimeError(f"Approved master voice requires cfg_strength={APPROVED_CFG_STRENGTH}")
    if not ref_audio.is_file():
        raise RuntimeError(f"F5-TTS reference audio is missing: {ref_audio}")
    if not (ref_text or "").strip():
        raise RuntimeError("F5-TTS reference text is empty; refusing auto-transcription")

    from f5_tts.api import F5TTS

    threads = _configure_cpu_threads()
    _log(f"loading model={model} device=auto cpu_threads={threads}")
    engine = F5TTS(model=model)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for index, chunk in enumerate(chunks, start=1):
        out_wav = out_dir / f"chunk_{index:04d}.wav"
        _log(f"chunk {index}/{len(chunks)} chars={len(chunk)}")
        wav, _sr, _spec = engine.infer(
            ref_file=str(ref_audio),
            ref_text=ref_text,
            gen_text=chunk,
            speed=float(speed),
            nfe_step=int(nfe_step),
            cfg_strength=float(cfg_strength),
            seed=int(seed),
            remove_silence=True,
            file_wave=str(out_wav),
        )
        if wav is None or not out_wav.is_file() or out_wav.stat().st_size < 1024:
            raise RuntimeError(f"F5-TTS produced no usable audio for chunk {index}/{len(chunks)}")
        written.append(out_wav)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="F5-TTS master-voice chunk synthesizer")
    parser.add_argument("--chunks-json", required=True)
    parser.add_argument("--ref-audio", required=True)
    parser.add_argument("--ref-text", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--model", default="F5TTS_v1_Base")
    parser.add_argument("--speed", type=float, default=APPROVED_SPEED)
    parser.add_argument("--nfe-step", type=int, default=APPROVED_NFE_STEP)
    parser.add_argument("--cfg-strength", type=float, default=APPROVED_CFG_STRENGTH)
    parser.add_argument("--seed", type=int, default=APPROVED_SEED)
    parser.add_argument(
        "--remove-silence",
        action=argparse.BooleanOptionalAction,
        default=APPROVED_REMOVE_SILENCE,
    )
    args = parser.parse_args(argv)

    try:
        chunks = _load_chunks(Path(args.chunks_json))
        written = synthesize_chunks(
            chunks,
            Path(args.ref_audio),
            args.ref_text,
            Path(args.out_dir),
            model=args.model,
            speed=args.speed,
            nfe_step=args.nfe_step,
            cfg_strength=args.cfg_strength,
            seed=args.seed,
            remove_silence=bool(args.remove_silence),
        )
    except Exception as exc:
        _log(f"FAILED {type(exc).__name__}: {exc}")
        return 1
    print(json.dumps({"chunks": [str(path) for path in written]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
