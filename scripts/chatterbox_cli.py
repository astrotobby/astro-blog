"""Isolated CLI for Chatterbox (Resemble AI, MIT) CPU voice cloning.

Supports the full-size Chatterbox 0.5B model (``--model standard``, HF
``ResembleAI/chatterbox``, default) and Chatterbox-Turbo (``--model turbo``).

Invoked by scripts/voice_clone.py inside .venv-chatterbox (or the active Python
when chatterbox-tts is installed directly). Splits long narration into natural
sentence-boundary chunks, computes speaker conditionals once from the reference
clip, synthesizes each chunk on CPU, and writes a 24 kHz mono PCM16 WAV.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import wave
from pathlib import Path


def _log(msg: str) -> None:
    print(f"[chatterbox] {msg}", file=sys.stderr, flush=True)


def split_narration_chunks(text: str, max_chars: int = 240) -> list[tuple[str, float]]:
    """Split narration into sentence-aligned chunks with trailing pause seconds.

    Returns a list of (chunk_text, pause_after_seconds) tuples. Paragraph breaks
    get a slightly longer pause (0.30s) than within-paragraph sentence breaks
    (0.16s). Never drops words.
    """
    raw = (text or "").strip()
    if not raw:
        return []
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n+", raw) if p.strip()]
    chunks: list[tuple[str, float]] = []
    for p_idx, para in enumerate(paragraphs):
        para_clean = " ".join(para.split())
        sentences = [
            s.strip()
            for s in re.split(r'(?<=[.!?])(?:["\')\]]+)?\s+', para_clean)
            if s.strip()
        ]
        if not sentences:
            continue
        buf = ""
        para_chunks: list[str] = []
        for sent in sentences:
            if len(sent) > max_chars:
                if buf:
                    para_chunks.append(buf)
                    buf = ""
                # Split very long sentence on clauses, then words if needed.
                parts = [c.strip() for c in re.split(r"(?<=[,;:\u2014\-])\s+", sent) if c.strip()]
                sub = ""
                for part in parts:
                    if len(part) > max_chars:
                        if sub:
                            para_chunks.append(sub)
                            sub = ""
                        words = part.split()
                        wbuf = ""
                        for w in words:
                            cand = f"{wbuf} {w}".strip()
                            if wbuf and len(cand) > max_chars:
                                para_chunks.append(wbuf)
                                wbuf = w
                            else:
                                wbuf = cand
                        if wbuf:
                            para_chunks.append(wbuf)
                    elif sub and len(sub) + 1 + len(part) > max_chars:
                        para_chunks.append(sub)
                        sub = part
                    else:
                        sub = f"{sub} {part}".strip()
                if sub:
                    para_chunks.append(sub)
            elif buf and len(buf) + 1 + len(sent) > max_chars:
                para_chunks.append(buf)
                buf = sent
            else:
                buf = f"{buf} {sent}".strip()
        if buf:
            para_chunks.append(buf)
        is_last_para = p_idx == len(paragraphs) - 1
        for c_idx, chunk_text in enumerate(para_chunks):
            is_last_in_para = c_idx == len(para_chunks) - 1
            if is_last_para and is_last_in_para:
                pause = 0.0
            elif is_last_in_para:
                pause = 0.30
            else:
                pause = 0.16
            chunks.append((chunk_text, pause))
    return chunks


# Standard Chatterbox caps generation at 1000 speech tokens per call (~40s).
# ~200 characters is roughly 30-35 words (~12-15s), leaving a wide safety margin.
STANDARD_MAX_CHARS = 200


def normalized_settings(
    model_variant="standard", max_chars=None, temperature=None, cfg_weight=0.7,
    exaggeration=0.4, top_p=None, repetition_penalty=1.2,
) -> dict:
    model_variant = (model_variant or "standard").strip().lower()
    if max_chars is None or max_chars <= 0:
        max_chars = STANDARD_MAX_CHARS if model_variant == "standard" else 240
    if temperature is None:
        temperature = 0.6 if model_variant == "standard" else 0.8
    if top_p is None:
        top_p = 1.0 if model_variant == "standard" else 0.95
    return {
        "model": model_variant,
        "max_chars": int(max_chars),
        "temperature": float(temperature),
        "cfg_weight": float(cfg_weight),
        "exaggeration": float(exaggeration),
        "top_p": float(top_p),
        "repetition_penalty": float(repetition_penalty),
    }


def chunk_cache_name(chunk_text: str, settings: dict, voice_id: str) -> str:
    payload = json.dumps(
        {"version": 1, "text": chunk_text, "settings": settings, "voice": voice_id},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )
    return "chunk-" + hashlib.sha256(payload.encode("utf-8")).hexdigest() + ".wav"


def valid_cached_chunk(path: Path) -> bool:
    try:
        with wave.open(str(path), "rb") as wav:
            frames = wav.getnframes()
            if frames <= 0 or wav.getnchannels() != 1 or wav.getsampwidth() != 2 or wav.getframerate() != 24000:
                return False
            return len(wav.readframes(frames)) == frames * 2
    except (OSError, EOFError, wave.Error):
        return False


def save_cached_chunk(path: Path, wav, sr: int) -> None:
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    values = wav.detach().cpu().numpy().reshape(-1)
    if not np.isfinite(values).all():
        raise RuntimeError("Chatterbox produced non-finite audio")
    pcm = (np.clip(values, -1.0, 1.0) * 32767.0).astype("<i2")
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with wave.open(str(temp), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(sr)
            out.writeframes(pcm.tobytes())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def load_cached_chunk(path: Path):
    import numpy as np
    import torch

    with wave.open(str(path), "rb") as src:
        data = src.readframes(src.getnframes())
    values = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32767.0
    return torch.from_numpy(values.copy()).unsqueeze(0)


def _configure_cpu_threads(requested: int | None) -> int:
    import torch

    cpu_count = os.cpu_count() or 4
    threads = requested if requested and requested > 0 else min(cpu_count, 8)
    torch.set_num_threads(threads)
    return threads


def synthesize_file(
    text_path: Path,
    ref_wav: Path,
    out_wav: Path,
    *,
    model_variant: str = "standard",
    max_chars: int | None = None,
    temperature: float | None = None,
    cfg_weight: float = 0.7,
    exaggeration: float = 0.4,
    top_p: float | None = None,
    repetition_penalty: float = 1.2,
    threads: int | None = None,
) -> float:
    model_variant = (model_variant or "standard").strip().lower()
    if model_variant not in {"turbo", "standard"}:
        raise ValueError(f"Unknown Chatterbox model variant: {model_variant!r} (expected turbo or standard)")
    # The standard 0.5B model stops at max_new_tokens=1000 speech tokens (~40s of
    # audio), so keep chunks short enough that a chunk can never be truncated.
    if max_chars is None or max_chars <= 0:
        max_chars = STANDARD_MAX_CHARS if model_variant == "standard" else 240
    if temperature is None:
        temperature = 0.6 if model_variant == "standard" else 0.8
    if top_p is None:
        # Match the approved benchmark settings (library defaults per variant).
        top_p = 1.0 if model_variant == "standard" else 0.95

    text = text_path.read_text(encoding="utf-8").strip()
    chunks = split_narration_chunks(text, max_chars=max_chars)
    if not chunks:
        raise ValueError("Input narration text is empty")
    if not ref_wav.is_file() or ref_wav.stat().st_size < 1024:
        raise FileNotFoundError(f"Reference audio missing or too small: {ref_wav}")

    import torch
    import torchaudio

    cache_value = os.environ.get("CHATTERBOX_CHUNK_CACHE", "").strip()
    cache_dir = Path(cache_value) if cache_value else None
    shard_count = int(os.environ.get("CHATTERBOX_SHARD_COUNT", "1") or "1")
    shard_index = int(os.environ.get("CHATTERBOX_SHARD_INDEX", "0") or "0")
    sharded = "CHATTERBOX_SHARD_COUNT" in os.environ and bool(os.environ.get("CHATTERBOX_SHARD_COUNT"))
    cache_only = os.environ.get("CHATTERBOX_CACHE_ONLY", "") == "true"
    if sharded and (shard_count < 1 or not 0 <= shard_index < shard_count or cache_dir is None):
        raise ValueError("Invalid Chatterbox shard configuration")

    settings = normalized_settings(
        model_variant, max_chars, temperature, cfg_weight, exaggeration, top_p, repetition_penalty
    )
    voice_id = os.environ.get("CHATTERBOX_CACHE_VOICE_ID", "").strip()
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        if not voice_id:
            voice_id = hashlib.sha256(ref_wav.read_bytes()).hexdigest()
    cache_paths = [
        cache_dir / chunk_cache_name(chunk_text, settings, voice_id) if cache_dir is not None else None
        for chunk_text, _ in chunks
    ]
    selected = [
        i for i in range(len(chunks))
        if not sharded or i % shard_count == shard_index
    ]
    missing = [
        i for i in selected
        if cache_paths[i] is None or not valid_cached_chunk(cache_paths[i])
    ]
    if cache_dir is not None:
        _log(
            f"CHATTERBOX_CACHE restored={len(selected) - len(missing)}/{len(selected)} "
            f"missing={len(missing)}"
            + (f" shard={shard_index + 1}/{shard_count}" if sharded else "")
        )
    if cache_only and missing:
        raise RuntimeError(f"{len(missing)} Chatterbox chunks are missing; refusing to assemble incomplete narration")

    model = None
    use_precomputed = False
    sr = 24000
    if missing:
        used_threads = _configure_cpu_threads(threads)
        t_load = time.monotonic()
        if model_variant == "standard":
            from chatterbox.tts import ChatterboxTTS
            model = ChatterboxTTS.from_pretrained(device="cpu")
        else:
            from chatterbox.tts_turbo import ChatterboxTurboTTS
            model = ChatterboxTurboTTS.from_pretrained(device="cpu")
        _log(f"Loaded Chatterbox ({model_variant}) on CPU ({used_threads} threads) in {time.monotonic() - t_load:.1f}s")

        t_cond = time.monotonic()
        if hasattr(model, "prepare_conditionals"):
            if model_variant == "standard":
                # ChatterboxTTS.prepare_conditionals has no norm_loudness argument.
                model.prepare_conditionals(str(ref_wav), exaggeration=exaggeration)
            else:
                model.prepare_conditionals(str(ref_wav), norm_loudness=True)
            _log(f"Speaker conditionals prepared in {time.monotonic() - t_cond:.1f}s")
            use_precomputed = True
        sr = int(model.sr)

    wav_parts: list[torch.Tensor] = []
    total_audio_s = 0.0
    total_gen_s = 0.0
    for idx, (chunk_text, pause_s) in enumerate(chunks, 1):
        if idx - 1 not in selected:
            continue
        cache_path = cache_paths[idx - 1]
        if cache_path is not None and valid_cached_chunk(cache_path):
            wav_parts.append(load_cached_chunk(cache_path))
            if pause_s > 0:
                wav_parts.append(torch.zeros((1, int(sr * pause_s)), dtype=torch.float32))
            continue
        t0 = time.monotonic()
        kwargs = {
            "temperature": temperature,
            "top_p": top_p,
            "repetition_penalty": repetition_penalty,
        }
        if model_variant == "turbo":
            kwargs["norm_loudness"] = True
        else:
            kwargs["cfg_weight"] = cfg_weight
            kwargs["exaggeration"] = exaggeration
        if not use_precomputed:
            kwargs["audio_prompt_path"] = str(ref_wav)
        wav = model.generate(chunk_text, **kwargs)
        dt = time.monotonic() - t0
        if wav.dim() == 1:
            wav = wav.unsqueeze(0)
        wav = wav.detach().cpu().to(torch.float32)
        # Convert to mono if needed
        if wav.shape[0] > 1:
            wav = wav.mean(dim=0, keepdim=True)
        dur = wav.shape[-1] / sr
        total_audio_s += dur
        total_gen_s += dt
        if cache_path is not None:
            if wav.numel() == 0:
                raise RuntimeError(f"Chatterbox produced empty audio for chunk {idx}/{len(chunks)}")
            save_cached_chunk(cache_path, wav, sr)
        if cache_dir is not None or idx == 1 or idx == len(chunks) or idx % 5 == 0:
            _log(
                f"chunk {idx}/{len(chunks)}: {len(chunk_text.split())} words -> "
                f"{dur:.2f}s audio in {dt:.2f}s (RTF={dt / max(dur, 0.01):.2f}x)"
            )
        wav_parts.append(wav)
        if pause_s > 0:
            wav_parts.append(torch.zeros((1, int(sr * pause_s)), dtype=torch.float32))

    if sharded:
        _log(f"CHATTERBOX_SHARD_DONE shard={shard_index + 1}/{shard_count} chunks={len(selected)}")
        return 0.0

    full_wav = torch.cat(wav_parts, dim=-1)
    # Soft peak guard at -1 dBFS so downstream loudnorm receives clean PCM16.
    peak = float(full_wav.abs().max().item()) if full_wav.numel() else 0.0
    if peak > 0.89:
        full_wav = full_wav * (0.89 / peak)

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    torchaudio.save(str(out_wav), full_wav, sr, encoding="PCM_S", bits_per_sample=16)
    final_dur = full_wav.shape[-1] / sr
    avg_rtf = total_gen_s / max(total_audio_s, 0.01)
    _log(
        f"Synthesized {final_dur:.1f}s ({len(chunks)} chunks) in {total_gen_s:.1f}s "
        f"(avg RTF={avg_rtf:.2f}x) -> {out_wav.name}"
    )
    return final_dur


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chatterbox-Turbo CPU voice-cloning CLI")
    parser.add_argument("text_file", type=Path)
    parser.add_argument("reference_wav", type=Path)
    parser.add_argument("output_wav", type=Path)
    parser.add_argument("--model", choices=("turbo", "standard"), default="standard")
    parser.add_argument(
        "--max-chars",
        type=int,
        default=0,
        help="chunk size in characters; 0 = variant default (200 standard, 240 turbo)",
    )
    parser.add_argument(
        "--temperature", type=float, default=None, help="default 0.6 standard, 0.8 turbo"
    )
    parser.add_argument("--top-p", type=float, default=None, help="default 1.0 standard, 0.95 turbo")
    parser.add_argument("--cfg-weight", type=float, default=0.7, help="standard model only")
    parser.add_argument("--exaggeration", type=float, default=0.4, help="standard model only")
    parser.add_argument("--repetition-penalty", type=float, default=1.2)
    parser.add_argument("--threads", type=int, default=0)
    args = parser.parse_args(argv)
    synthesize_file(
        args.text_file,
        args.reference_wav,
        args.output_wav,
        model_variant=args.model,
        max_chars=args.max_chars,
        temperature=args.temperature,
        cfg_weight=args.cfg_weight,
        exaggeration=args.exaggeration,
        top_p=args.top_p,
        repetition_penalty=args.repetition_penalty,
        threads=args.threads or None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
