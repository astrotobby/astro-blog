"""YouTube narration with the approved F5-TTS v1 Base master voice.

Uses the committed reference slice assets/voice_reference/ref_66.70_76.95.wav
exactly as recorded: no pitch shift, EQ, cleanup, or other voice-identity
filters. Long-form scripts are split on sentence boundaries, joined with a
15ms crossfade, and internal dead-air pauses are compressed to 0.16s or less.
If F5-TTS fails, this module raises; it never falls back to Edge TTS,
Microsoft David, Chatterbox, or any other substitute voice.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from array import array
from pathlib import Path

from common import ROOT, env, log as _common_log

APPROVED_REF_TEXT = (
    "I want it to be as charismatic as I am right now, as the way you can hear it. "
    "This voice is so confident and so charismatic. So I want you to use this voice."
)
APPROVED_PARAMS = {
    "speed": 1.12,
    "nfe_step": 48,
    "cfg_strength": 2.5,
    "seed": 42,
    "remove_silence": True,
}
APPROVED_MODEL = "F5TTS_v1_Base"
APPROVED_ENGINE = "f5-tts"
REF_AUDIO_RELATIVE = Path("assets/voice_reference/ref_66.70_76.95.wav")
MASTER_CONFIG_RELATIVE = Path("assets/voice_reference/master_voice_config.json")
REF_AUDIO_SHA256 = "f9c2d900665dcbad114bea777d391c89433a5d9bfbf975d78cdecbd8c0b5c828"
SOURCE_SHA256 = "5a4024b20aeecf3f7b46c183b27b38d927f9fd7f9594c52b732224e669f2710c"
# Larger sentence-aligned chunks cut CPU-only runner wall-clock without changing
# the locked F5TTS_v1_Base identity, nfe_step, or cfg_strength.
DEFAULT_MAX_CHARS = 280
CROSSFADE_SECONDS = 0.015
MAX_INTERNAL_PAUSE_SECONDS = 0.16
SILENCE_RMS_THRESHOLD = 280
FORBIDDEN_VOICE_FILTERS = (
    "equalizer",
    "highpass",
    "lowpass",
    "asetrate",
    "rubberband",
    "atempo",
    "pitch",
    "deesser",
    "acompressor",
)
FORBIDDEN_FALLBACKS = (
    "edge-tts",
    "edge",
    "en-US-AndrewNeural",
    "en-US-DavidNeural",
    "Microsoft David",
    "chatterbox",
    "kokoro",
    "gTTS",
    "elevenlabs",
    "nvidia-magpie",
    "voicestudio",
)


class F5TTSNarrationError(RuntimeError):
    """Raised when approved F5-TTS master-voice synthesis cannot complete."""


def _log(msg: str) -> None:
    print(f"[f5-tts] {msg}", file=sys.stderr, flush=True)
    try:
        _common_log(f"[f5-tts] {msg}")
    except Exception:
        pass


def master_config_path() -> Path:
    return ROOT / MASTER_CONFIG_RELATIVE


def reference_audio_path() -> Path:
    return ROOT / REF_AUDIO_RELATIVE


def load_master_voice_config() -> dict:
    path = master_config_path()
    if not path.is_file():
        raise F5TTSNarrationError(f"Approved master voice config is missing: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise F5TTSNarrationError("Approved master voice config is not a JSON object")
    return data


def approved_settings() -> dict:
    """Return the locked F5-TTS master-voice settings after verifying the files."""
    cfg = load_master_voice_config()
    params = dict(cfg.get("params") or {})
    ref_text = str(cfg.get("ref_text") or "")
    model = str(cfg.get("model") or "")
    engine = str(cfg.get("engine") or "")
    if engine != APPROVED_ENGINE:
        raise F5TTSNarrationError(f"Master voice engine must be {APPROVED_ENGINE}, got {engine!r}")
    if model != APPROVED_MODEL:
        raise F5TTSNarrationError(f"Master voice model must be {APPROVED_MODEL}, got {model!r}")
    if ref_text != APPROVED_REF_TEXT:
        raise F5TTSNarrationError("Master voice reference text does not match the approved transcript")
    for key, expected in APPROVED_PARAMS.items():
        actual = params.get(key)
        if key == "remove_silence":
            if bool(actual) is not True:
                raise F5TTSNarrationError("Master voice requires remove_silence=True")
        elif key in {"nfe_step", "seed"}:
            if int(actual) != int(expected):
                raise F5TTSNarrationError(f"Master voice {key} must be {expected}, got {actual!r}")
        else:
            if abs(float(actual) - float(expected)) > 1e-9:
                raise F5TTSNarrationError(f"Master voice {key} must be {expected}, got {actual!r}")
    if str(cfg.get("audio_filters") or "").strip().lower() != "none":
        raise F5TTSNarrationError("Master voice reference must use audio_filters=none")
    pacing = dict(cfg.get("pacing") or {})
    crossfade = pacing.get("crossfade_seconds", CROSSFADE_SECONDS)
    max_pause = pacing.get("max_internal_pause_seconds", MAX_INTERNAL_PAUSE_SECONDS)
    if abs(float(crossfade) - CROSSFADE_SECONDS) > 1e-9:
        raise F5TTSNarrationError(
            f"Master voice crossfade_seconds must be {CROSSFADE_SECONDS}, got {crossfade!r}"
        )
    if abs(float(max_pause) - MAX_INTERNAL_PAUSE_SECONDS) > 1e-9:
        raise F5TTSNarrationError(
            "Master voice max_internal_pause_seconds must be "
            f"{MAX_INTERNAL_PAUSE_SECONDS}, got {max_pause!r}"
        )
    ref_path = reference_audio_path()
    if not ref_path.is_file():
        raise F5TTSNarrationError(f"Approved reference audio is missing: {ref_path}")
    digest = hashlib.sha256(ref_path.read_bytes()).hexdigest()
    if digest != REF_AUDIO_SHA256:
        raise F5TTSNarrationError(
            "Approved reference audio hash mismatch; the committed WAV must remain untouched"
        )
    source_sha = str(cfg.get("source_sha256") or "")
    if source_sha != SOURCE_SHA256:
        raise F5TTSNarrationError("Master voice source_sha256 does not match the approved recording")
    return {
        "engine": APPROVED_ENGINE,
        "model": APPROVED_MODEL,
        "ref_audio": ref_path,
        "ref_text": APPROVED_REF_TEXT,
        "ref_sha256": digest,
        "speed": float(APPROVED_PARAMS["speed"]),
        "nfe_step": int(APPROVED_PARAMS["nfe_step"]),
        "cfg_strength": float(APPROVED_PARAMS["cfg_strength"]),
        "seed": int(APPROVED_PARAMS["seed"]),
        "remove_silence": True,
        "max_chars": DEFAULT_MAX_CHARS,
        "crossfade_seconds": CROSSFADE_SECONDS,
        "max_internal_pause_seconds": MAX_INTERNAL_PAUSE_SECONDS,
        "audio_filters": "none",
    }


def reference_fingerprint() -> str:
    settings = approved_settings()
    return hashlib.sha256(settings["ref_audio"].read_bytes()).hexdigest()[:20]


def split_narration_chunks(text: str, max_chars: int = DEFAULT_MAX_CHARS) -> list[str]:
    """Split narration on sentence boundaries without dropping words.

    Chunks stay within max_chars when a sentence can fit. Over-long sentences
    split on clause punctuation, then on words. The original word sequence is
    preserved exactly.
    """
    raw = (text or "").strip()
    if not raw:
        return []
    max_chars = max(40, int(max_chars))
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n+", raw) if p.strip()]
    chunks: list[str] = []
    for para in paragraphs:
        para_clean = " ".join(para.split())
        sentences = [
            s.strip()
            for s in re.split(r'(?<=[.!?])(?:["\')\]]+)?\s+', para_clean)
            if s.strip()
        ]
        buf = ""
        for sent in sentences:
            pieces = _split_overlong_sentence(sent, max_chars)
            for piece in pieces:
                candidate = f"{buf} {piece}".strip()
                if buf and len(candidate) > max_chars:
                    chunks.append(buf)
                    buf = piece
                else:
                    buf = candidate
        if buf:
            chunks.append(buf)
    rejoined = " ".join(chunks)
    if rejoined.split() != raw.split():
        raise F5TTSNarrationError("Sentence chunking dropped or reordered narration words")
    return chunks


def _split_overlong_sentence(sentence: str, max_chars: int) -> list[str]:
    if len(sentence) <= max_chars:
        return [sentence]
    parts = [c.strip() for c in re.split(r"(?<=[,;:\u2014\-])\s+", sentence) if c.strip()]
    out: list[str] = []
    buf = ""
    for part in parts:
        if len(part) > max_chars:
            if buf:
                out.append(buf)
                buf = ""
            words = part.split()
            wbuf = ""
            for word in words:
                cand = f"{wbuf} {word}".strip()
                if wbuf and len(cand) > max_chars:
                    out.append(wbuf)
                    wbuf = word
                else:
                    wbuf = cand
            if wbuf:
                out.append(wbuf)
            continue
        candidate = f"{buf} {part}".strip()
        if buf and len(candidate) > max_chars:
            out.append(buf)
            buf = part
        else:
            buf = candidate
    if buf:
        out.append(buf)
    return out


def _read_wav_mono(path: Path) -> tuple[array, int]:
    with wave.open(str(path), "rb") as wav:
        channels = wav.getnchannels()
        sampwidth = wav.getsampwidth()
        rate = wav.getframerate()
        frames = wav.readframes(wav.getnframes())
    if sampwidth != 2:
        raise F5TTSNarrationError(f"F5-TTS chunk {path.name} is not 16-bit PCM")
    samples = array("h")
    samples.frombytes(frames)
    if channels == 1:
        return samples, rate
    if channels < 1:
        raise F5TTSNarrationError(f"F5-TTS chunk {path.name} has no audio channels")
    mono = array("h")
    for index in range(0, len(samples), channels):
        window = samples[index:index + channels]
        mono.append(int(sum(window) / len(window)))
    return mono, rate


def _write_wav_mono(path: Path, samples: array, rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples.tobytes())


def crossfade_wavs(paths: list[Path], out_path: Path, fade_seconds: float = CROSSFADE_SECONDS) -> Path:
    """Join chunk WAVs with a linear crossfade so sentence joins do not click."""
    if not paths:
        raise F5TTSNarrationError("F5-TTS produced no audio chunks to assemble")
    assembled, rate = _read_wav_mono(paths[0])
    fade_samples = max(0, int(round(float(fade_seconds) * rate)))
    for path in paths[1:]:
        nxt, nxt_rate = _read_wav_mono(path)
        if nxt_rate != rate:
            raise F5TTSNarrationError(
                f"F5-TTS chunk sample-rate mismatch: {rate} vs {nxt_rate} in {path.name}"
            )
        overlap = min(fade_samples, len(assembled), len(nxt))
        if overlap <= 0:
            assembled.extend(nxt)
            continue
        mixed = array("h")
        for i in range(overlap):
            fade_out = 1.0 - (i / overlap)
            fade_in = i / overlap
            value = int(round(assembled[-overlap + i] * fade_out + nxt[i] * fade_in))
            mixed.append(max(-32768, min(32767, value)))
        assembled = assembled[:-overlap]
        assembled.extend(mixed)
        assembled.extend(nxt[overlap:])
    if len(assembled) < int(0.25 * rate):
        raise F5TTSNarrationError("Assembled F5-TTS narration is shorter than 0.25s")
    _write_wav_mono(out_path, assembled, rate)
    return out_path


def _window_rms(samples: array, start: int, end: int) -> float:
    if end <= start:
        return 0.0
    total = 0.0
    for index in range(start, end):
        value = float(samples[index])
        total += value * value
    return (total / (end - start)) ** 0.5


def _silent_spans(samples: array, rate: int, threshold: float = SILENCE_RMS_THRESHOLD) -> list[tuple[int, int]]:
    window = max(1, int(round(0.01 * rate)))
    spans: list[tuple[int, int]] = []
    silent_start = None
    for start in range(0, len(samples), window):
        end = min(len(samples), start + window)
        silent = _window_rms(samples, start, end) < threshold
        if silent and silent_start is None:
            silent_start = start
        elif not silent and silent_start is not None:
            spans.append((silent_start, start))
            silent_start = None
    if silent_start is not None:
        spans.append((silent_start, len(samples)))
    return spans


def _crossfade_join(left: array, right: array, fade_samples: int) -> array:
    overlap = min(max(0, fade_samples), len(left), len(right))
    if overlap <= 0:
        joined = array("h")
        joined.extend(left)
        joined.extend(right)
        return joined
    mixed = array("h")
    for i in range(overlap):
        fade_out = 1.0 - (i / overlap)
        fade_in = i / overlap
        value = int(round(left[-overlap + i] * fade_out + right[i] * fade_in))
        mixed.append(max(-32768, min(32767, value)))
    joined = array("h")
    joined.extend(left[:-overlap])
    joined.extend(mixed)
    joined.extend(right[overlap:])
    return joined


def cap_internal_pauses(
    samples: array,
    rate: int,
    *,
    max_pause_seconds: float = MAX_INTERNAL_PAUSE_SECONDS,
    fade_seconds: float = CROSSFADE_SECONDS,
) -> array:
    """Compress internal dead-air pauses to max_pause_seconds with 15ms joins.

    This is silence compression only. It never applies pitch, EQ, loudness,
    or other voice-identity filters, and it never drops spoken samples.
    """
    if not samples:
        return samples
    max_pause = max(1, int(round(float(max_pause_seconds) * rate)))
    fade_samples = max(0, int(round(float(fade_seconds) * rate)))
    spans = [
        (start, end)
        for start, end in _silent_spans(samples, rate)
        if start > 0 and end < len(samples) and (end - start) > max_pause
    ]
    if not spans:
        return samples
    assembled = array("h")
    cursor = 0
    for start, end in spans:
        assembled.extend(samples[cursor:start])
        keep_head = max_pause // 2
        keep_tail = max_pause - keep_head
        pause = array("h")
        pause.extend(samples[start:start + keep_head])
        pause.extend(samples[end - keep_tail:end])
        assembled = _crossfade_join(assembled, pause, fade_samples)
        cursor = end
    assembled.extend(samples[cursor:])
    return assembled


def cap_internal_pauses_wav(
    path: Path,
    *,
    max_pause_seconds: float = MAX_INTERNAL_PAUSE_SECONDS,
    fade_seconds: float = CROSSFADE_SECONDS,
) -> Path:
    samples, rate = _read_wav_mono(path)
    compressed = cap_internal_pauses(
        samples,
        rate,
        max_pause_seconds=max_pause_seconds,
        fade_seconds=fade_seconds,
    )
    _write_wav_mono(path, compressed, rate)
    return path


def _f5_python() -> Path | None:
    custom = (env("F5_TTS_PYTHON") or "").strip()
    candidates: list[Path] = [Path(custom)] if custom else []
    candidates += [
        ROOT / ".venv-f5tts" / "bin" / "python",
        ROOT / ".venv-f5tts" / "Scripts" / "python.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    try:
        import importlib.util

        if importlib.util.find_spec("f5_tts") is not None:
            return Path(sys.executable)
    except Exception:
        pass
    return None


def _run_cli(chunks: list[str], settings: dict, work_dir: Path) -> list[Path]:
    python_bin = _f5_python()
    if python_bin is None:
        raise F5TTSNarrationError(
            "F5-TTS runtime is not installed (.venv-f5tts missing). "
            "Run scripts/setup_f5_tts.sh. Refusing every substitute voice."
        )
    chunks_json = work_dir / "chunks.json"
    chunks_json.write_text(json.dumps(chunks, ensure_ascii=False), encoding="utf-8")
    out_dir = work_dir / "chunks"
    cmd = [
        str(python_bin),
        str(ROOT / "scripts" / "f5_tts_cli.py"),
        "--chunks-json",
        str(chunks_json),
        "--ref-audio",
        str(settings["ref_audio"]),
        "--ref-text",
        settings["ref_text"],
        "--out-dir",
        str(out_dir),
        "--model",
        settings["model"],
        "--speed",
        str(settings["speed"]),
        "--nfe-step",
        str(settings["nfe_step"]),
        "--cfg-strength",
        str(settings["cfg_strength"]),
        "--seed",
        str(settings["seed"]),
    ]
    if settings.get("remove_silence"):
        cmd.append("--remove-silence")
    else:
        cmd.append("--no-remove-silence")
    timeout = int((env("F5_TTS_TIMEOUT") or "7200").strip() or "7200")
    _log(
        f"synthesizing chunks={len(chunks)} model={settings['model']} "
        f"speed={settings['speed']} nfe_step={settings['nfe_step']} "
        f"cfg_strength={settings['cfg_strength']} seed={settings['seed']} "
        f"remove_silence={settings['remove_silence']}"
    )
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.stderr:
        for line in proc.stderr.strip().splitlines()[-12:]:
            if line.strip():
                _log(line.strip())
    if proc.returncode != 0:
        raise F5TTSNarrationError(
            f"F5-TTS synthesis failed (rc={proc.returncode}); refusing every substitute voice"
        )
    written = [out_dir / f"chunk_{index:04d}.wav" for index in range(1, len(chunks) + 1)]
    missing = [path.name for path in written if not path.is_file() or path.stat().st_size < 1024]
    if missing:
        raise F5TTSNarrationError(
            "F5-TTS did not write every narration chunk: " + ", ".join(missing)
        )
    return written


def synthesize(
    text: str,
    out_path: str | Path,
    cfg: dict | None = None,
    channel: str | None = None,
    *,
    chunk_writer=None,
) -> Path:
    """Synthesize YouTube narration with the approved F5-TTS master voice.

    chunk_writer is an optional test hook: callable(chunks, settings, work_dir) -> list[Path].
    Production always uses the isolated F5-TTS runtime.
    """
    del cfg, channel  # approved settings are file-locked; channel does not change the voice
    narration = (text or "").strip()
    if not narration:
        raise F5TTSNarrationError("F5-TTS narration text is empty; refusing every substitute voice")
    settings = approved_settings()
    chunks = split_narration_chunks(narration, max_chars=int(settings["max_chars"]))
    if not chunks:
        raise F5TTSNarrationError("F5-TTS chunking produced no speakable text")
    out_wav = Path(out_path).with_suffix(".wav")
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    out_wav.unlink(missing_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="f5_tts_youtube_"))
    try:
        writer = chunk_writer or _run_cli
        chunk_paths = writer(chunks, settings, work_dir)
        if not chunk_paths:
            raise F5TTSNarrationError("F5-TTS returned no chunk audio")
        crossfade_wavs(chunk_paths, out_wav, fade_seconds=float(settings["crossfade_seconds"]))
        cap_internal_pauses_wav(
            out_wav,
            max_pause_seconds=float(settings["max_internal_pause_seconds"]),
            fade_seconds=float(settings["crossfade_seconds"]),
        )
        if not out_wav.is_file() or out_wav.stat().st_size < 2048:
            raise F5TTSNarrationError("F5-TTS assembled narration is missing or too small")
        _log(
            f"YOUTUBE_MASTER_VOICE provider=f5-tts model={settings['model']} "
            f"chunks={len(chunks)} fingerprint=sha256:{settings['ref_sha256'][:20]}"
        )
        return out_wav
    except F5TTSNarrationError:
        out_wav.unlink(missing_ok=True)
        raise
    except Exception as exc:
        out_wav.unlink(missing_ok=True)
        raise F5TTSNarrationError(
            f"F5-TTS master-voice synthesis failed: {type(exc).__name__}: {str(exc)[:240]}; "
            "refusing every substitute voice"
        ) from exc
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def assert_no_fallback_provider(provider: str | None) -> str:
    selected = str(provider or "").strip().lower()
    if selected != "f5-tts":
        raise F5TTSNarrationError(
            f"YouTube narration requires F5-TTS master voice, got {selected or 'unset'!r}; "
            "refusing Edge TTS, Chatterbox, and every other substitute voice"
        )
    return selected


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("usage: tts_f5.py <text> <out.wav>", file=sys.stderr)
        sys.exit(2)
    try:
        synthesize(sys.argv[1], sys.argv[2])
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
