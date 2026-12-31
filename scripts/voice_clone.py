"""Free in-runner voice cloning with Chatterbox (Resemble AI, MIT).

Default model: full-size Chatterbox 0.5B (HF ResembleAI/chatterbox). Set
CHATTERBOX_MODEL=turbo to use Chatterbox-Turbo instead.

synthesize(text, out_path, cfg, channel=None) -> out_path on success, else None
(caller falls back to Edge TTS en-US-AndrewNeural so publishing NEVER breaks).

Privacy: both astro-blog and AI-GEMS are public repositories, so the owner's
voice recording is NEVER committed in plaintext. At runtime the reference clip
is provided via an encrypted GitHub Actions repository secret
(VOICE_CLONE_REF_B64, or split VOICE_CLONE_REF_B64_1 + _2 [+ _3 ...],
or per-channel VOICE_CLONE_REF_B64_<CHANNEL>) or a private local path
(VOICE_CLONE_REFERENCE_PATH), decoded into a temporary private directory, and
deleted immediately after synthesis.
"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from common import OUT, ROOT, env, log as _common_log

# Approved narrator: full-size Chatterbox 0.5B (HF ResembleAI/chatterbox, MIT).
CHATTERBOX_DEFAULTS = {
    "model": "standard",
    "max_chars": 0,  # 0 = variant default in chatterbox_cli (200 standard, 240 turbo)
    "temperature": 0.6,
    "cfg_weight": 0.7,
    "exaggeration": 0.4,
    "top_p": None,  # None = library default for the variant (1.0 standard, 0.95 turbo)
    "repetition_penalty": 1.2,
    "timeout": 2400,
}

# Environment overrides (take precedence over config.yaml so the workflow can
# select the model without editing the checked-out config).
CHATTERBOX_ENV_OVERRIDES = {
    "CHATTERBOX_MODEL": ("model", str),
    "CHATTERBOX_CFG_WEIGHT": ("cfg_weight", float),
    "CHATTERBOX_EXAGGERATION": ("exaggeration", float),
    "CHATTERBOX_TEMPERATURE": ("temperature", float),
    "CHATTERBOX_MAX_CHARS": ("max_chars", int),
    "CHATTERBOX_TIMEOUT": ("timeout", int),
}


def resolve_chatterbox_settings(cfg: dict | None = None) -> dict:
    """Merge defaults, config.yaml voice.chatterbox, then CHATTERBOX_* env vars."""
    settings = dict(CHATTERBOX_DEFAULTS)
    file_cfg = dict(_voice_cfg(cfg).get("chatterbox") or {})
    settings.update(file_cfg)
    for env_name, (key, caster) in CHATTERBOX_ENV_OVERRIDES.items():
        raw = (env(env_name) or "").strip()
        if not raw:
            continue
        try:
            settings[key] = caster(raw.lower() if key == "model" else raw)
        except ValueError:
            _log(f"ignoring invalid {env_name}={raw!r}")
    model = str(settings.get("model") or "standard").strip().lower()
    if model not in {"standard", "turbo"}:
        _log(f"unknown Chatterbox model {model!r}; using standard")
        model = "standard"
    settings["model"] = model
    return settings


def _log(msg: str) -> None:
    print(f"[voice-clone] {msg}", file=sys.stderr, flush=True)


def _voice_cfg(cfg: dict | None) -> dict:
    return (cfg or {}).get("voice") or {}


def _channel_suffix(channel: str | None) -> str:
    if not channel:
        return ""
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in str(channel).strip().upper())
    return cleaned.strip("_")


def _reference_key(cfg: dict | None) -> str:
    """Stable hash key for the configured reference source (never logs secrets)."""
    voice = _voice_cfg(cfg)
    ref = (
        env("VOICE_CLONE_REFERENCE_PATH")
        or env("VOICE_REFERENCE_URL")
        or voice.get("reference_url")
        or voice.get("reference_path")
    )
    if not ref and (env("VOICE_CLONE_REF_B64") or env("VOICE_CLONE_REF_B64_1")):
        ref = "env:VOICE_CLONE_REF_B64"
    return hashlib.sha256(str(ref or "legacy").encode("utf-8")).hexdigest()[:16]


# A 20s Opus reference at 40-48 kbps is ~135-160 KB of base64, so it needs more
# than two <48 KB GitHub secrets. Parts are read in order until one is missing.
MAX_REF_B64_PARTS = 8


def _join_b64_parts(prefix: str) -> str:
    """Concatenate prefix_1, prefix_2, ... in order (stops at the first missing part)."""
    parts: list[str] = []
    for idx in range(1, MAX_REF_B64_PARTS + 1):
        value = "".join((env(f"{prefix}_{idx}") or "").split())
        if not value:
            break
        parts.append(value)
    return "".join(parts)


def _get_b64_secret(channel: str | None = None) -> str:
    """Return raw base64 reference audio from env secrets without logging it."""
    channel = channel or (env("LONGFORM_CHANNEL") or "").strip() or None
    suffix = _channel_suffix(channel)
    if suffix:
        per_ch = (env(f"VOICE_CLONE_REF_B64_{suffix}") or "").strip()
        if per_ch:
            return per_ch
        per_ch_parts = _join_b64_parts(f"VOICE_CLONE_REF_B64_{suffix}")
        if per_ch_parts:
            return per_ch_parts
    global_b64 = (env("VOICE_CLONE_REF_B64") or "").strip()
    if global_b64:
        return global_b64
    return _join_b64_parts("VOICE_CLONE_REF_B64")


def _get_reference_path(cfg: dict | None = None, channel: str | None = None) -> Path | None:
    """Return an existing local reference audio file path if configured."""
    suffix = _channel_suffix(channel)
    candidates: list[str] = []
    if suffix:
        ch_path = (env(f"VOICE_CLONE_REFERENCE_PATH_{suffix}") or "").strip()
        if ch_path:
            candidates.append(ch_path)
    env_path = (env("VOICE_CLONE_REFERENCE_PATH") or "").strip()
    if env_path:
        candidates.append(env_path)
    cfg_path = str(_voice_cfg(cfg).get("reference_path") or "").strip()
    if cfg_path:
        candidates.append(cfg_path)
    for raw in candidates:
        p = Path(raw)
        if not p.is_absolute():
            p = ROOT / p
        if p.is_file() and p.stat().st_size > 1024:
            return p
    return None


def has_voice_reference(cfg: dict | None = None, channel: str | None = None) -> bool:
    """Return True when a voice-clone reference secret or local file is available."""
    if _get_b64_secret(channel):
        return True
    if _get_reference_path(cfg, channel) is not None:
        return True
    return False


def clone_only_required(cfg: dict | None = None) -> bool:
    """Return True when production must use the owner's cloned voice exclusively."""
    env_value = (env("REQUIRE_CLONED_VOICE") or "").strip().lower()
    configured = bool(_voice_cfg(cfg).get("clone_required"))
    return configured or env_value in {"1", "true", "yes", "on"}


def voice_reference_fingerprint(cfg: dict | None = None, channel: str | None = None) -> str:
    """Return a short non-secret SHA-256 fingerprint of the selected reference."""
    encoded = _get_b64_secret(channel)
    if encoded:
        raw = base64.b64decode(encoded)
    else:
        path = _get_reference_path(cfg, channel)
        if path is None:
            return ""
        raw = path.read_bytes()
    return hashlib.sha256(raw).hexdigest()[:20]


def resolve_narrator_mode(channel: str | None = None, cfg: dict | None = None) -> tuple[str, str]:
    """Resolve the narrator mode while enforcing clone-only production when requested."""
    suffix = _channel_suffix(channel)
    required = clone_only_required(cfg)
    explicit = ""
    source = ""
    if suffix:
        val = (env(f"NARRATOR_{suffix}") or "").strip().lower()
        if val:
            explicit = val
            source = f"NARRATOR_{suffix}"
    if not explicit:
        val = (env("NARRATOR") or "").strip().lower()
        if val:
            explicit = val
            source = "NARRATOR"

    if explicit in {"edge", "edge-tts", "stock", "gtts", "kokoro", "voicestudio"}:
        if required:
            raise RuntimeError(
                f"Clone-only narration is required; {source} selects a non-cloned provider."
            )
        return "edge", f"{source}={explicit}"
    if explicit in {"voice_clone", "clone", "chatterbox"}:
        if required and not has_voice_reference(cfg, channel):
            label = suffix or "selected channel"
            raise RuntimeError(
                f"Clone-only narration is required, but no owner voice reference is configured for {label}."
            )
        return "voice_clone", f"{source}={explicit}"

    if has_voice_reference(cfg, channel):
        return "voice_clone", "owner voice reference configured"
    if required:
        label = suffix or "selected channel"
        raise RuntimeError(
            f"Clone-only narration is required, but no owner voice reference is configured for {label}."
        )
    return "edge", "optional clone mode: no voice reference configured"


def _chatterbox_python() -> Path | None:
    custom = (env("CHATTERBOX_PYTHON") or "").strip()
    candidates: list[Path] = [Path(custom)] if custom else []
    candidates += [
        ROOT / ".venv-chatterbox" / "bin" / "python",
        ROOT / ".venv-chatterbox" / "Scripts" / "python.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    if importlib.util.find_spec("chatterbox") is not None:
        return Path(sys.executable)
    return None


def _prepare_reference_wav(
    cfg: dict | None,
    channel: str | None,
    work_dir: Path,
) -> Path | None:
    """Materialize a clean 24 kHz mono PCM16 WAV reference in work_dir."""
    source_file: Path | None = None
    b64_payload = _get_b64_secret(channel)
    if b64_payload:
        try:
            raw_bytes = base64.b64decode("".join(b64_payload.split()), validate=True)
        except Exception as exc:
            _log(f"invalid base64 in VOICE_CLONE_REF_B64 ({type(exc).__name__})")
            return None
        if len(raw_bytes) < 1024:
            _log("VOICE_CLONE_REF_B64 decoded to fewer than 1024 bytes; ignoring")
            return None
        source_file = work_dir / "ref_decoded.bin"
        source_file.write_bytes(raw_bytes)
        try:
            os.chmod(source_file, 0o600)
        except OSError:
            pass
    else:
        source_file = _get_reference_path(cfg, channel)
        if source_file is None:
            return None

    ref_wav = work_dir / "ref_24k_mono.wav"
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        if source_file.suffix.lower() == ".wav":
            shutil.copyfile(source_file, ref_wav)
            return ref_wav
        _log("ffmpeg not found; cannot decode non-WAV voice reference")
        return None
    proc = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-i",
            str(source_file),
            "-ac",
            "1",
            "-ar",
            "24000",
            "-c:a",
            "pcm_s16le",
            str(ref_wav),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0 or not ref_wav.is_file() or ref_wav.stat().st_size < 2048:
        _log(f"ffmpeg failed to normalize voice reference (rc={proc.returncode})")
        return None
    return ref_wav


def _resume_enabled() -> bool:
    import voice_resume

    return voice_resume.enabled()


def _run_voice_process(cmd: list[str], timeout: int, child_env: dict | None = None):
    """Stream progress to Actions logs instead of hiding it until synthesis ends."""
    import collections
    import threading

    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        bufsize=1, env=child_env,
    )
    tail = collections.deque(maxlen=40)

    def pump():
        assert proc.stdout is not None
        for line in proc.stdout:
            tail.append(line)
            if line.strip().startswith("[chatterbox]"):
                _common_log(line.strip())

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        reader.join(timeout=5)
        raise RuntimeError(
            f"Chatterbox synthesis exceeded {timeout}s; completed chunks remain cached for retry"
        )
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    reader.join(timeout=5)
    if proc.stdout is not None:
        proc.stdout.close()
    return subprocess.CompletedProcess(cmd, proc.returncode, "", "")


def synthesize(
    text: str,
    out_path: str | Path,
    cfg: dict | None = None,
    channel: str | None = None,
) -> Path | None:
    """Synthesize with the owner's Chatterbox clone, failing closed when required."""
    required = clone_only_required(cfg)
    if not (text or "").strip():
        if required:
            raise RuntimeError("Clone-only narration is required, but narration text is empty.")
        _log("empty narration text; skipping voice clone")
        return None

    python_bin = _chatterbox_python()
    if python_bin is None:
        message = "Chatterbox runtime not installed (.venv-chatterbox missing)"
        if required:
            raise RuntimeError(f"{message}; clone-only narration is required.")
        _log(f"{message}; optional clone attempt skipped")
        return None

    voice_cfg = _voice_cfg(cfg)
    cb_cfg = resolve_chatterbox_settings(cfg)
    channel = channel or voice_cfg.get("channel") or env("LONGFORM_CHANNEL") or None
    out_wav = Path(out_path).with_suffix(".wav")
    out_wav.unlink(missing_ok=True)

    work_dir = Path(tempfile.mkdtemp(prefix="private_voice_clone_"))
    try:
        try:
            os.chmod(work_dir, 0o700)
        except OSError:
            pass
        ref_wav = _prepare_reference_wav(cfg, channel, work_dir)
        if ref_wav is None:
            message = "no owner voice-clone reference configured or readable"
            if required:
                raise RuntimeError(f"{message}; refusing every stock or generic voice fallback.")
            _log(f"{message}; optional clone attempt skipped")
            return None

        fingerprint = voice_reference_fingerprint(cfg, channel)
        _log(
            f"OWNER_VOICE_CLONE provider=chatterbox model={cb_cfg['model']} "
            f"channel={_channel_suffix(channel) or 'default'} fingerprint=sha256:{fingerprint}"
        )
        text_file = work_dir / "narration.txt"
        text_file.write_text(text, encoding="utf-8")

        threads = str(env("CHATTERBOX_CPU_THREADS") or cb_cfg.get("threads") or "0")
        cmd = [
            str(python_bin),
            str(ROOT / "scripts" / "chatterbox_cli.py"),
            str(text_file),
            str(ref_wav),
            str(out_wav),
            "--model",
            str(cb_cfg["model"]),
            "--max-chars",
            str(int(cb_cfg["max_chars"])),
            "--temperature",
            str(float(cb_cfg["temperature"])),
            "--cfg-weight",
            str(float(cb_cfg["cfg_weight"])),
            "--exaggeration",
            str(float(cb_cfg["exaggeration"])),
        ]
        if cb_cfg.get("top_p") is not None:
            cmd += ["--top-p", str(float(cb_cfg["top_p"]))]
        cmd += [
            "--repetition-penalty",
            str(float(cb_cfg["repetition_penalty"])),
            "--threads",
            threads,
        ]
        _log(f"Starting Chatterbox ({cb_cfg['model']}) synthesis for {len(text.split())} words...")
        import voice_parallel

        if voice_parallel.enabled():
            cache_only = True
            assemble_timeout = 300
            try:
                manifest = voice_parallel.ensure(text, cfg, channel)
            except Exception as exc:
                _log(
                    "VOICE_PARALLEL_FALLBACK in-process Chatterbox clone after "
                    f"parallel worker failure: {type(exc).__name__}: {str(exc)[:180]}"
                )
                manifest = voice_parallel.manifest_for(text, cfg, channel)
                voice_parallel.restore_available_cache(manifest)
                remaining = voice_parallel.fallback_timeout_seconds()
                missing = voice_parallel.missing_chunks(manifest, voice_parallel.cache_dir())
                if remaining < voice_parallel.MIN_FALLBACK_SECONDS:
                    raise RuntimeError(
                        "Not enough workflow time remains for in-process Chatterbox clone "
                        "synthesis after parallel workers failed; refusing every stock or "
                        "generic voice fallback."
                    )
                cache_only = False
                assemble_timeout = remaining
                _log(
                    f"VOICE_PARALLEL_LOCAL_CLONE missing={len(missing)}/"
                    f"{len(set(manifest['chunks']))} timeout={assemble_timeout}s "
                    f"fingerprint=sha256:{manifest['fingerprint']}"
                )
            child_env = dict(os.environ)
            child_env.pop("CHATTERBOX_GITHUB_TOKEN", None)
            child_env.update({
                "CHATTERBOX_CHUNK_CACHE": str(voice_parallel.cache_dir()),
                "CHATTERBOX_CACHE_VOICE_ID": manifest["fingerprint"],
                "CHATTERBOX_CACHE_ONLY": "true" if cache_only else "false",
                "CHATTERBOX_SHARD_COUNT": "",
                "CHATTERBOX_SHARD_INDEX": "0",
            })
            if cache_only:
                _log(
                    f"VOICE_PARALLEL_ASSEMBLING chunks={len(manifest['chunks'])} "
                    f"fingerprint=sha256:{manifest['fingerprint']}"
                )
            proc = _run_voice_process(cmd, assemble_timeout, child_env)
        elif _resume_enabled():
            import voice_resume

            manifest = voice_resume.ensure(text, cfg, channel)
            child_env = dict(os.environ)
            child_env.pop("CHATTERBOX_GITHUB_TOKEN", None)
            child_env.update({
                "CHATTERBOX_CHUNK_CACHE": str(voice_resume.cache_dir()),
                "CHATTERBOX_CACHE_VOICE_ID": manifest["fingerprint"],
                "CHATTERBOX_CACHE_ONLY": "true",
                "CHATTERBOX_SHARD_COUNT": "",
                "CHATTERBOX_SHARD_INDEX": "0",
            })
            proc = _run_voice_process(cmd, 300, child_env)
        elif os.environ.get("CHATTERBOX_CHUNK_CACHE", "").strip():
            child_env = dict(os.environ)
            child_env["CHATTERBOX_CACHE_VOICE_ID"] = fingerprint
            proc = _run_voice_process(cmd, int(cb_cfg["timeout"]), child_env)
        else:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=int(cb_cfg["timeout"]),
            )
        if proc.stderr:
            for line in proc.stderr.strip().splitlines()[-8:]:
                if line.strip():
                    _common_log(line.strip())
        if proc.returncode != 0 or not out_wav.is_file() or out_wav.stat().st_size < 2048:
            out_wav.unlink(missing_ok=True)
            message = f"Chatterbox failed or produced invalid audio (rc={proc.returncode})"
            if required:
                raise RuntimeError(f"{message}; refusing every stock or generic voice fallback.")
            _log(message)
            return None
        return out_wav
    except Exception as exc:
        out_wav.unlink(missing_ok=True)
        if required:
            raise RuntimeError(
                f"Chatterbox clone synthesis failed; clone-only production is required: "
                f"{type(exc).__name__}: {str(exc)[:180]}"
            ) from exc
        _log(f"Chatterbox error ({type(exc).__name__}: {str(exc)[:200]}); optional clone attempt failed")
        return None
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    from common import load_config

    if len(sys.argv) < 3:
        print("usage: voice_clone.py <text> <out.wav>", file=sys.stderr)
        sys.exit(2)
    result = synthesize(sys.argv[1], sys.argv[2], load_config())
    sys.exit(0 if result else 1)
