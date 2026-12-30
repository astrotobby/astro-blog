"""Resumable local Chatterbox narration for the existing long-form workflow.

Synthesis starts while footage is collected. Completed generated chunks are
encrypted and checkpointed to a dedicated Git branch through the repository's
existing Git configuration. The reference recording is never stored remotely.
"""
from __future__ import annotations

import atexit
import base64
import hashlib
import hmac
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path

import chatterbox_cli

CHUNK_RE = re.compile(r"^chunk-[0-9a-f]{64}\.wav$")
MAGIC = b"VCR1"
CHECKPOINT_SECONDS = 300
STALL_SECONDS = 1200
MAX_RETAINED_BYTES = 80 * 1024 * 1024
_ACTIVE = False
_DRY_RUN = False
_DEADLINE = 0.0
_ROOT: Path | None = None
_TASKS: dict[str, "Task"] = {}
_LOCK = threading.RLock()
_STARTED = time.time()


def log(message: str) -> None:
    print(f"[voice-resume] {message}", file=sys.stderr, flush=True)


def production() -> bool:
    return (
        os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
        and os.environ.get("GITHUB_REPOSITORY") == "astrotobby/AI-GEMS"
        and os.environ.get("GITHUB_WORKFLOW") == "Daily long-form YouTube"
        and os.environ.get("CHATTERBOX_PARALLEL_ENABLED", "").strip().lower() != "true"
        and os.environ.get("CHATTERBOX_RESUME_ENABLED", "true").strip().lower() != "false"
    )


def enabled() -> bool:
    return _ACTIVE and os.environ.get("CHATTERBOX_PARALLEL_ENABLED", "").strip().lower() != "true"


def _job_started() -> float:
    """Find the GitHub runner worker's start time, including workflow setup."""
    try:
        pid = os.getpid()
        ticks = os.sysconf("SC_CLK_TCK")
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        for _ in range(30):
            if pid <= 1:
                break
            data = Path(f"/proc/{pid}/stat").read_text()
            end = data.rfind(")")
            name = data[data.find("(") + 1:end]
            fields = data[end + 2:].split()
            if name.startswith("Runner.Worker"):
                return time.time() - (uptime - int(fields[19]) / ticks)
            pid = int(fields[1])
    except (OSError, ValueError, IndexError):
        pass
    # Conservative allowance for setup if the runner process cannot be found.
    return _STARTED - 10 * 60


def activate(dry_run: bool = False) -> None:
    global _ACTIVE, _DRY_RUN, _DEADLINE, _ROOT
    with _LOCK:
        if not _ACTIVE:
            _ACTIVE = True
            _ROOT = Path(tempfile.mkdtemp(prefix="voice_resume_"))
            os.chmod(_ROOT, 0o700)
            # Leave 25 minutes of the existing 210-minute job for rendering/upload.
            _DEADLINE = _job_started() + 185 * 60
        _DRY_RUN = bool(dry_run)


def cache_dir() -> Path:
    if _ROOT is None:
        raise RuntimeError("Resumable narration is not active")
    path = _ROOT / "cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def reference_key(cfg: dict | None, channel: str | None) -> bytes:
    import voice_clone

    encoded = voice_clone._get_b64_secret(channel)
    if encoded:
        raw = base64.b64decode("".join(encoded.split()), validate=True)
    else:
        path = voice_clone._get_reference_path(cfg, channel)
        if path is None:
            raise RuntimeError("No owner voice reference is available for checkpoint encryption")
        raw = path.read_bytes()
    return hmac.new(raw, b"astro-blog chatterbox checkpoint v1", hashlib.sha256).digest()


def _openssl(data: bytes, key: bytes, decrypt: bool = False) -> bytes:
    env = dict(os.environ)
    env["VOICE_CHECKPOINT_KEY"] = hmac.new(key, b"encryption", hashlib.sha256).hexdigest()
    cmd = [
        "openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "1000", "-salt",
        "-pass", "env:VOICE_CHECKPOINT_KEY",
    ]
    if decrypt:
        cmd.append("-d")
    proc = subprocess.run(cmd, input=data, capture_output=True, env=env, timeout=30)
    if proc.returncode:
        raise RuntimeError("Voice checkpoint encryption or decryption failed")
    return proc.stdout


def encrypt(name: str, data: bytes, key: bytes) -> bytes:
    cipher = _openssl(zlib.compress(data, 3), key)
    auth = hmac.new(key, b"authentication", hashlib.sha256).digest()
    tag = hmac.new(auth, name.encode() + b"\0" + cipher, hashlib.sha256).digest()
    return MAGIC + tag + cipher


def decrypt(name: str, payload: bytes, key: bytes) -> bytes:
    if not payload.startswith(MAGIC) or len(payload) <= len(MAGIC) + 32:
        raise ValueError("Invalid voice checkpoint")
    tag = payload[len(MAGIC):len(MAGIC) + 32]
    cipher = payload[len(MAGIC) + 32:]
    auth = hmac.new(key, b"authentication", hashlib.sha256).digest()
    expected = hmac.new(auth, name.encode() + b"\0" + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("Voice checkpoint authentication failed")
    return zlib.decompress(_openssl(cipher, key, decrypt=True))


class GitStore:
    """Store encrypted generated chunks without changing the checkout or its index."""

    def __init__(self, workspace: Path, channel: str | None, key: bytes, directory: Path):
        self.workspace = Path(workspace)
        self.key = key
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        safe_channel = re.sub(r"[^a-z0-9_-]", "", (channel or "default").lower()) or "default"
        self.ref = f"refs/heads/voice-checkpoints/{safe_channel}"
        self._config_path = self._workspace_git("rev-parse", "--git-path", "config").strip()
        config = Path(self._config_path)
        if not config.is_absolute():
            config = self.workspace / config
        self.config = config.resolve()
        self.remote = self._workspace_git("config", "--get", "remote.origin.url").strip()
        if not self.remote:
            raise RuntimeError("Voice checkpoint remote is unavailable")
        subprocess.run(["git", "init", "--quiet", "--bare", str(self.dir)], check=True, capture_output=True)
        self.head = ""
        self.entries: dict[str, tuple[str, int]] = {}
        self.loaded = False

    def _workspace_git(self, *args: str) -> str:
        p = subprocess.run(
            ["git", "-C", str(self.workspace), *args],
            capture_output=True, text=True, timeout=30,
        )
        if p.returncode:
            raise RuntimeError(f"Voice checkpoint Git setup failed ({args[0]})")
        return p.stdout

    def git(self, *args: str, data: bytes | None = None, check: bool = True) -> bytes:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        count = int(env.get("GIT_CONFIG_COUNT", "0") or 0)
        # Inherit the checkout's existing Git transport configuration without
        # reading or printing any credential.
        env[f"GIT_CONFIG_KEY_{count}"] = "include.path"
        env[f"GIT_CONFIG_VALUE_{count}"] = str(self.config)
        env["GIT_CONFIG_COUNT"] = str(count + 1)
        env.update({
            "GIT_AUTHOR_NAME": "longform-publisher[bot]",
            "GIT_AUTHOR_EMAIL": "longform-publisher@users.noreply.github.com",
            "GIT_COMMITTER_NAME": "longform-publisher[bot]",
            "GIT_COMMITTER_EMAIL": "longform-publisher@users.noreply.github.com",
        })
        p = subprocess.run(
            ["git", "--git-dir", str(self.dir), *args],
            input=data, capture_output=True, env=env, timeout=120,
        )
        if check and p.returncode:
            raise RuntimeError(f"Voice checkpoint Git operation {args[0]} failed (rc={p.returncode})")
        if p.returncode:
            raise GitConflict(args[0])
        return p.stdout

    def fetch(self) -> None:
        listing = self.git("ls-remote", "--refs", self.remote, self.ref).decode().strip()
        head = ""
        for line in listing.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] == self.ref:
                head = parts[0]
        if self.loaded and head == self.head:
            return
        entries: dict[str, tuple[str, int]] = {}
        if head:
            self.git("fetch", "--quiet", "--no-tags", "--depth=1", self.remote,
                     f"+{self.ref}:refs/voice-checkpoint")
            head = self.git("rev-parse", "refs/voice-checkpoint").decode().strip()
            listing_tree = self.git("ls-tree", "-l", "refs/voice-checkpoint").decode()
            for line in listing_tree.splitlines():
                meta, name = line.split("\t", 1)
                mode, kind, oid, size = meta.split()
                if kind == "blob" and CHUNK_RE.fullmatch(name):
                    entries[name] = (oid, int(size))
        self.head = head
        self.entries = entries
        self.loaded = True

    def restore(self, names: list[str], directory: Path) -> int:
        self.fetch()
        count = 0
        for name in dict.fromkeys(names):
            target = directory / name
            if chatterbox_cli.valid_cached_chunk(target):
                count += 1
                continue
            if name not in self.entries:
                continue
            try:
                payload = self.git("cat-file", "blob", self.entries[name][0])
                data = decrypt(name, payload, self.key)
                temp = target.with_name(target.name + ".restore")
                temp.write_bytes(data)
                if not chatterbox_cli.valid_cached_chunk(temp):
                    raise ValueError("Invalid checkpoint audio")
                os.replace(temp, target)
                count += 1
            except (RuntimeError, ValueError, zlib.error, OSError):
                target.with_name(target.name + ".restore").unlink(missing_ok=True)
                log("Ignoring an unreadable voice checkpoint; that chunk will be synthesized again")
        return count

    def save(self, names: list[str], directory: Path) -> int:
        unique = list(dict.fromkeys(names))
        available = [n for n in unique if chatterbox_cli.valid_cached_chunk(directory / n)]
        if not available:
            return 0
        for attempt in range(3):
            self.fetch()
            entries = dict(self.entries)
            changed = False
            for name in available:
                if name in entries:
                    # Replace a corrupt remote entry if local audio had to be regenerated.
                    try:
                        oid = entries[name][0]
                        if oid not in self.verified:
                            decrypt(name, self._blob(oid), self.key)
                            self.verified[oid] = True
                        continue
                    except (RuntimeError, ValueError, zlib.error):
                        self.verified.pop(entries[name][0], None)
                payload = encrypt(name, (directory / name).read_bytes(), self.key)
                oid = self.git("hash-object", "-w", "--stdin", data=payload).decode().strip()
                self.verified[oid] = True
                entries[name] = (oid, len(payload))
                changed = True
            if not changed:
                return len(available)

            selected: dict[str, tuple[str, int]] = {}
            total = 0
            for name in available + [n for n in entries if n not in set(available)]:
                entry = entries[name]
                if name not in available and total + entry[1] > MAX_RETAINED_BYTES:
                    continue
                selected[name] = entry
                total += entry[1]
            tree_input = "".join(
                f"100644 blob {oid}\t{name}\n" for name, (oid, _) in sorted(selected.items())
            ).encode()
            tree = self.git("mktree", data=tree_input).decode().strip()
            # A parentless snapshot keeps binary checkpoint history from growing.
            commit = self.git(
                "commit-tree", tree, "-m", "Checkpoint encrypted cloned-voice narration [skip ci]"
            ).decode().strip()
            try:
                self.git("push", "--quiet", f"--force-with-lease={self.ref}:{self.head}",
                         self.remote, f"{commit}:{self.ref}", check=False)
            except GitConflict:
                self.loaded = False
                if attempt == 2:
                    raise RuntimeError("Could not persist voice checkpoints after three attempts")
                continue
            self.head = commit
            self.entries = selected
            return len(available)
        return 0

    @property
    def verified(self) -> dict[str, bool]:
        if not hasattr(self, "_verified"):
            self._verified = {}
        return self._verified

    def _blob(self, oid: str) -> bytes:
        return self.git("cat-file", "blob", oid)


class GitConflict(RuntimeError):
    pass


def command(text_file: Path, ref_wav: Path, output: Path, cfg: dict | None) -> list[str]:
    import voice_clone
    from common import ROOT

    python_bin = voice_clone._chatterbox_python()
    if python_bin is None:
        raise RuntimeError("Chatterbox runtime not installed (.venv-chatterbox missing)")
    c = voice_clone.resolve_chatterbox_settings(cfg)
    cmd = [
        str(python_bin), str(ROOT / "scripts" / "chatterbox_cli.py"),
        str(text_file), str(ref_wav), str(output),
        "--model", str(c["model"]),
        "--max-chars", str(int(c["max_chars"])),
        "--temperature", str(float(c["temperature"])),
        "--cfg-weight", str(float(c["cfg_weight"])),
        "--exaggeration", str(float(c["exaggeration"])),
    ]
    if c.get("top_p") is not None:
        cmd += ["--top-p", str(float(c["top_p"]))]
    cmd += [
        "--repetition-penalty", str(float(c["repetition_penalty"])),
        "--threads", str(voice_clone.env("CHATTERBOX_CPU_THREADS") or c.get("threads") or "0"),
    ]
    return cmd


class Task:
    def __init__(self, text: str, cfg: dict | None, channel: str | None):
        import voice_parallel

        self.text = text
        self.cfg = cfg
        self.channel = channel
        self.manifest = voice_parallel.manifest_for(text, cfg, channel)
        self.directory = cache_dir()
        self.stop = threading.Event()
        self.error: Exception | None = None
        self.proc: subprocess.Popen | None = None
        self.store: GitStore | None = None
        self.saved: set[str] = set()
        self.thread = threading.Thread(target=self.run, name="chatterbox-resume", daemon=True)

    def completed(self) -> set[str]:
        return {
            n for n in self.manifest["chunks"]
            if chatterbox_cli.valid_cached_chunk(self.directory / n)
        }

    def checkpoint(self) -> None:
        done = self.completed()
        if _DRY_RUN or self.store is None or not done or done.issubset(self.saved):
            return
        try:
            self.store.save(self.manifest["chunks"], self.directory)
            self.saved = set(done)
            log(f"VOICE_CHECKPOINT saved={len(done)}/{len(set(self.manifest['chunks']))}")
        except Exception as exc:
            log(f"Voice checkpoint could not be saved; local chunks remain available ({type(exc).__name__})")

    def terminate(self) -> None:
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    def run(self) -> None:
        import voice_clone

        work = Path(tempfile.mkdtemp(prefix="private_voice_clone_"))
        os.chmod(work, 0o700)
        try:
            names = list(dict.fromkeys(self.manifest["chunks"]))
            try:
                workspace = Path(os.environ["GITHUB_WORKSPACE"])
                store_dir = Path(tempfile.mkdtemp(prefix="git-", dir=str(_ROOT)))
                self.store = GitStore(
                    workspace, self.channel, reference_key(self.cfg, self.channel), store_dir
                )
                restored = self.store.restore(names, self.directory)
                # Cache entries restored from another task in this process may not
                # yet have been persisted; compare against the remote entries.
                self.saved = {
                    n for n in self.completed()
                    if n in self.store.entries
                }
                log(f"VOICE_RESUME restored={restored}/{len(names)} chunks")
            except Exception as exc:
                log(f"Could not restore voice checkpoints ({type(exc).__name__}); continuing with local cache")

            if len(self.completed()) == len(names):
                self.checkpoint()
                return

            ref = voice_clone._prepare_reference_wav(self.cfg, self.channel, work)
            if ref is None:
                raise RuntimeError("No owner voice-clone reference configured or readable")
            text_file = work / "narration.txt"
            text_file.write_text(self.text, encoding="utf-8")
            cmd = command(text_file, ref, work / "narration.wav", self.cfg)
            child = dict(os.environ)
            child.pop("CHATTERBOX_GITHUB_TOKEN", None)
            child.update({
                "CHATTERBOX_CHUNK_CACHE": str(self.directory),
                "CHATTERBOX_CACHE_VOICE_ID": self.manifest["fingerprint"],
                "CHATTERBOX_CACHE_ONLY": "false",
                "CHATTERBOX_SHARD_COUNT": "",
                "CHATTERBOX_SHARD_INDEX": "0",
                "PYTHONUNBUFFERED": "1",
            })
            deadline = _DEADLINE
            explicit = os.environ.get("CHATTERBOX_TIMEOUT", "").strip()
            if explicit:
                deadline = min(deadline, time.time() + int(explicit))

            log(
                f"OWNER_VOICE_CLONE provider=chatterbox model={self.manifest['settings']['model']} "
                f"channel={voice_clone._channel_suffix(self.channel) or 'default'} "
                f"fingerprint=sha256:{self.manifest['fingerprint']}"
            )
            log(
                f"VOICE_RESUME started chunks={len(names)} "
                f"remaining_budget_minutes={max(0, int((deadline - time.time()) / 60))}"
            )
            for attempt in (1, 2):
                if self.stop.is_set():
                    raise RuntimeError("Cloned voice synthesis was stopped")
                if time.time() >= deadline:
                    raise RuntimeError("Cloned voice synthesis reached the workflow time budget; completed chunks remain cached for retry")
                self.proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, errors="replace", bufsize=1, env=child,
                )
                proc = self.proc

                def pump() -> None:
                    assert proc.stdout is not None
                    for line in proc.stdout:
                        if line.strip().startswith("[chatterbox]"):
                            from common import log as common_log
                            common_log(line.strip())

                reader = threading.Thread(target=pump, daemon=True)
                reader.start()
                last_progress = time.monotonic()
                last_checkpoint = time.monotonic()
                previous = len(self.completed())
                stalled = False
                timed_out = False
                try:
                    while proc.poll() is None:
                        time.sleep(2)
                        now = time.monotonic()
                        current = sum((self.directory / n).is_file() for n in names)
                        if current != previous:
                            previous = current
                            last_progress = now
                        if self.stop.is_set():
                            self.terminate()
                            break
                        if time.time() >= deadline:
                            timed_out = True
                            self.terminate()
                            break
                        if now - last_progress >= STALL_SECONDS:
                            stalled = True
                            log("Chatterbox made no chunk progress; restarting from saved chunks")
                            self.terminate()
                            break
                        if now - last_checkpoint >= CHECKPOINT_SECONDS:
                            self.checkpoint()
                            last_checkpoint = time.monotonic()
                finally:
                    self.terminate()
                    reader.join(timeout=5)
                    if proc.stdout is not None and not reader.is_alive():
                        proc.stdout.close()

                self.checkpoint()
                if self.stop.is_set():
                    raise RuntimeError("Cloned voice synthesis was stopped")
                if timed_out:
                    raise RuntimeError("Cloned voice synthesis reached the workflow time budget; completed chunks remain cached for retry")
                if proc.returncode == 0 and len(self.completed()) == len(names):
                    return
                log(
                    f"Chatterbox attempt {attempt}/2 ended before all chunks completed "
                    f"(rc={proc.returncode}, stalled={stalled})"
                )
                if attempt == 2:
                    raise RuntimeError(
                        "Chatterbox clone synthesis failed after two attempts; "
                        "completed chunks remain cached for retry; refusing every stock or generic voice fallback"
                    )
        except Exception as exc:
            self.error = exc
        finally:
            self.terminate()
            self.checkpoint()
            shutil.rmtree(work, ignore_errors=True)

    def wait(self) -> None:
        self.thread.join()
        if self.error is not None:
            raise RuntimeError(str(self.error)) from self.error

    def cancel(self) -> None:
        if self.thread.is_alive():
            self.stop.set()
            self.terminate()
            self.thread.join(timeout=150)


def start(text: str, cfg: dict | None, channel: str | None) -> Task:
    import voice_clone
    import voice_parallel

    channel = channel or (cfg or {}).get("voice", {}).get("channel") or voice_clone.env("LONGFORM_CHANNEL") or None
    manifest = voice_parallel.manifest_for(text, cfg, channel)
    with _LOCK:
        existing = _TASKS.get(manifest["id"])
        if existing is not None:
            return existing
        # Only one full-size model should use the runner's CPU at a time.
        for other in _TASKS.values():
            other.cancel()
        task = Task(text, cfg, channel)
        _TASKS[manifest["id"]] = task
        task.thread.start()
        return task


def prefetch(text: str, cfg: dict | None, channel: str | None, dry_run: bool = False) -> None:
    import voice_clone

    mode, _ = voice_clone.resolve_narrator_mode(channel)
    if mode != "voice_clone":
        voice_cfg = (cfg or {}).get("voice", {})
        if not voice_cfg.get("clone"):
            return
    activate(dry_run)
    try:
        start(text, cfg, channel)
        log("VOICE_RESUME prefetching cloned narration while collecting footage")
    except Exception as exc:
        log(f"Could not prefetch cloned narration ({type(exc).__name__}); final synthesis will try again")


def ensure(text: str, cfg: dict | None, channel: str | None) -> dict:
    task = start(text, cfg, channel)
    task.wait()
    missing = [
        n for n in task.manifest["chunks"]
        if not chatterbox_cli.valid_cached_chunk(task.directory / n)
    ]
    if missing:
        raise RuntimeError(f"{len(missing)} Chatterbox chunks are missing; refusing stock-voice fallback")
    return task.manifest


def close() -> None:
    global _ACTIVE, _ROOT
    with _LOCK:
        tasks = list(_TASKS.values())
        _TASKS.clear()
    for task in tasks:
        task.cancel()
    if _ROOT is not None:
        shutil.rmtree(_ROOT, ignore_errors=True)
    _ROOT = None
    _ACTIVE = False


atexit.register(close)
