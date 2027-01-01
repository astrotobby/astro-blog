"""Distribute cloned-voice narration across free GitHub-hosted CPU runners.

Draft release assets hold completed narration chunks for the parent run and later
retries. Draft releases are visible only to repository writers. Reference audio and
credentials are never uploaded.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

import chatterbox_cli

WORKFLOW = "parallel-voice-clone.yml"
PREFIX = "voice-cache-"
CHUNK_RE = re.compile(r"^chunk-[0-9a-f]{64}\.wav$")
# Match the Daily long-form YouTube job timeout and keep a render/upload reserve.
JOB_TIMEOUT_MINUTES = 350
RENDER_RESERVE_MINUTES = 45
MIN_FALLBACK_SECONDS = 180
_TASKS: dict[str, "_Task"] = {}
_LOCK = threading.Lock()
_STARTED = time.time()


def log(message: str) -> None:
    print(f"[voice-parallel] {message}", file=sys.stderr, flush=True)


def enabled() -> bool:
    return os.environ.get("CHATTERBOX_PARALLEL_ENABLED", "").strip().lower() == "true"


def settings_from_config(cfg: dict | None) -> dict:
    from voice_clone import resolve_chatterbox_settings

    c = resolve_chatterbox_settings(cfg)
    return chatterbox_cli.normalized_settings(
        c["model"], int(c["max_chars"]), float(c["temperature"]),
        float(c["cfg_weight"]), float(c["exaggeration"]),
        float(c["top_p"]) if c.get("top_p") is not None else None,
        float(c["repetition_penalty"]),
    )


def manifest_for(text: str, cfg: dict | None, channel: str | None) -> dict:
    from voice_clone import voice_reference_fingerprint

    fingerprint = voice_reference_fingerprint(cfg, channel)
    if not fingerprint:
        raise RuntimeError("Cannot synthesize distributed narration without the owner voice reference")
    settings = settings_from_config(cfg)
    chunks = chatterbox_cli.split_narration_chunks(text.strip(), max_chars=settings["max_chars"])
    names = [chatterbox_cli.chunk_cache_name(t, settings, fingerprint) for t, _ in chunks]
    data = {
        "version": 1,
        "text": text.strip(),
        "channel": channel or "",
        "fingerprint": fingerprint,
        "settings": settings,
        "chunks": names,
    }
    identity = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    data["id"] = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return data


def cache_dir() -> Path:
    value = os.environ.get("CHATTERBOX_CHUNK_CACHE", "").strip()
    if not value:
        raise RuntimeError("CHATTERBOX_CHUNK_CACHE is required for distributed narration")
    path = Path(value)
    path.mkdir(parents=True, exist_ok=True)
    return path


def missing_chunks(manifest: dict, directory: Path) -> list[str]:
    return [
        name for name in dict.fromkeys(manifest["chunks"])
        if not chatterbox_cli.valid_cached_chunk(directory / name)
    ]


def job_started() -> float:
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
    return _STARTED - 10 * 60


def fallback_timeout_seconds() -> int:
    """Seconds remaining for in-process clone synthesis before render/upload."""
    timeout_minutes = int(os.environ.get("CHATTERBOX_JOB_TIMEOUT_MINUTES", str(JOB_TIMEOUT_MINUTES)))
    reserve_minutes = int(os.environ.get("CHATTERBOX_RENDER_RESERVE_MINUTES", str(RENDER_RESERVE_MINUTES)))
    deadline = job_started() + max(1, timeout_minutes - reserve_minutes) * 60
    remaining = int(deadline - time.time())
    explicit = os.environ.get("CHATTERBOX_FALLBACK_TIMEOUT", "").strip()
    if explicit:
        remaining = min(remaining, int(explicit))
    chatterbox_timeout = os.environ.get("CHATTERBOX_TIMEOUT", "").strip()
    if chatterbox_timeout:
        remaining = min(remaining, int(chatterbox_timeout))
    return remaining


def restore_available_cache(manifest: dict, store: Store | None = None) -> None:
    """Best-effort restore of any chunks already uploaded by parallel workers."""
    directory = cache_dir()
    if not missing_chunks(manifest, directory):
        return
    try:
        store = store or Store()
        releases = store.releases()
        tag = PREFIX + manifest["id"]
        for release in releases:
            if release.get("tag_name") == tag and release.get("draft"):
                store.restore(int(release["id"]), manifest, directory)
                return
    except Exception as exc:
        log(f"Could not restore parallel voice cache for local clone fallback ({type(exc).__name__})")


class Store:
    def __init__(self, repo: str | None = None, token: str | None = None):
        self.repo = repo or os.environ.get("GITHUB_REPOSITORY", "")
        self.token = token or os.environ.get("CHATTERBOX_GITHUB_TOKEN", "")
        if not self.repo or not self.token:
            raise RuntimeError("Distributed Chatterbox synthesis requires GitHub Actions credentials")
        self.base = f"https://api.github.com/repos/{self.repo}"
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })

    def request(self, method: str, url: str, *, ok=(200, 201, 204), retry=True, **kwargs):
        if not url.startswith("https://"):
            url = self.base + url
        last = None
        attempts = 4 if retry else 1
        for attempt in range(attempts):
            try:
                response = self.session.request(method, url, timeout=(15, 120), **kwargs)
                if response.status_code in ok:
                    return response
                if response.status_code not in {429, 500, 502, 503, 504}:
                    raise RuntimeError(
                        f"GitHub {method} {url.split('?')[0]} returned HTTP {response.status_code}: "
                        f"{response.text[:250]}"
                    )
                last = RuntimeError(f"GitHub {method} returned HTTP {response.status_code}")
            except requests.RequestException as exc:
                last = RuntimeError(f"GitHub {method} request failed: {type(exc).__name__}")
            if attempt + 1 < attempts:
                time.sleep(2 ** (attempt + 1))
        raise last or RuntimeError("GitHub request failed")

    def releases(self) -> list[dict]:
        result = []
        for page in range(1, 21):
            rows = self.request("GET", f"/releases?per_page=100&page={page}").json()
            result.extend(rows)
            if len(rows) < 100:
                break
        return result

    def find_or_create(self, manifest: dict) -> int:
        tag = PREFIX + manifest["id"]
        releases = self.releases()
        self.cleanup(releases, tag)
        for release in releases:
            if release.get("tag_name") == tag:
                if not release.get("draft"):
                    raise RuntimeError("Voice cache release is unexpectedly public; refusing to use it")
                rid = int(release["id"])
                assets = self.assets(rid)
                if "manifest.json" not in assets:
                    self.upload(rid, "manifest.json", json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
                return rid
        release = self.request("POST", "/releases", retry=False, json={
            "tag_name": tag,
            "target_commitish": "main",
            "name": tag,
            "body": "Temporary private cache of Chatterbox narration chunks. No reference audio.",
            "draft": True,
            "prerelease": True,
        }).json()
        if not release.get("draft"):
            raise RuntimeError("GitHub did not create a draft voice cache release")
        rid = int(release["id"])
        self.upload(rid, "manifest.json", json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
        return rid

    def cleanup(self, releases: list[dict], current_tag: str) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=7)
        for release in releases:
            tag = str(release.get("tag_name") or "")
            if not tag.startswith(PREFIX) or tag == current_tag or not release.get("draft"):
                continue
            try:
                created = datetime.fromisoformat(str(release.get("created_at")).replace("Z", "+00:00"))
                if created < cutoff:
                    self.request("DELETE", f"/releases/{int(release['id'])}", ok=(204, 404))
            except Exception as exc:
                log(f"Could not remove expired voice cache: {type(exc).__name__}")

    def assets(self, rid: int) -> dict[str, dict]:
        result = {}
        for page in range(1, 21):
            rows = self.request("GET", f"/releases/{rid}/assets?per_page=100&page={page}").json()
            for row in rows:
                if row.get("state", "uploaded") == "uploaded":
                    result[row["name"]] = row
            if len(rows) < 100:
                break
        return result

    def upload(self, rid: int, name: str, data: bytes) -> None:
        url = f"https://uploads.github.com/repos/{self.repo}/releases/{rid}/assets"
        for attempt in range(4):
            try:
                response = self.session.post(
                    url, params={"name": name}, data=data,
                    headers={"Content-Type": "application/octet-stream"},
                    timeout=(15, 120),
                )
                if response.status_code == 201:
                    return
                if response.status_code == 422:
                    # A previous request may have succeeded, or another attempt
                    # uploaded the same content-addressed chunk.
                    assets = self.assets(rid)
                    if name in assets:
                        return
                if response.status_code not in {422, 429, 500, 502, 503, 504}:
                    raise RuntimeError(f"Voice cache upload {name} returned HTTP {response.status_code}")
            except requests.RequestException:
                pass
            assets = self.assets(rid)
            if name in assets:
                return
            time.sleep(2 ** (attempt + 1))
        raise RuntimeError(f"Could not upload voice cache asset {name}")

    def download(self, asset: dict) -> bytes:
        return self.request(
            "GET", f"/releases/assets/{int(asset['id'])}",
            headers={"Accept": "application/octet-stream"},
        ).content

    def restore(self, rid: int, manifest: dict, directory: Path, assets: dict | None = None) -> None:
        assets = self.assets(rid) if assets is None else assets
        # Workers replace cumulative checkpoint ZIPs and delete superseded assets.
        # A parent may hold a just-stale asset ID from its previous API listing.
        # On 404, refresh the release listing and continue with the current ZIPs.
        wanted = set(missing_chunks(manifest, directory))
        if not wanted:
            return
        attempted: set[int] = set()
        while wanted:
            checkpoints = sorted(
                (
                    asset for name, asset in assets.items()
                    if name.startswith("checkpoint-") and name.endswith(".zip")
                    and int(asset.get("id") or 0) not in attempted
                ),
                key=lambda asset: int(asset["id"]),
                reverse=True,
            )
            if not checkpoints:
                break
            asset = checkpoints[0]
            asset_id = int(asset["id"])
            attempted.add(asset_id)
            try:
                payload = self.download(asset)
            except RuntimeError as exc:
                if "HTTP 404" not in str(exc):
                    raise
                log(
                    f"Voice checkpoint asset {asset_id} was replaced during restore; "
                    "refreshing the release asset list"
                )
                assets = self.assets(rid)
                continue
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                for name in archive.namelist():
                    if name not in wanted or not CHUNK_RE.fullmatch(name):
                        continue
                    target = directory / name
                    temp = directory / (name + f".{uuid.uuid4().hex}.download")
                    try:
                        temp.write_bytes(archive.read(name))
                        if not chatterbox_cli.valid_cached_chunk(temp):
                            raise RuntimeError(f"Invalid cached Chatterbox audio: {name}")
                        os.replace(temp, target)
                        wanted.remove(name)
                    finally:
                        temp.unlink(missing_ok=True)


    def runs(self) -> list[dict]:
        return self.request(
            "GET", f"/actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&per_page=30"
        ).json().get("workflow_runs", [])

    def dispatch(self, rid: int, manifest: dict, shards: list[int], workers: int, request_id: str) -> None:
        from common import ROOT

        sha = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        payload = {
            "ref": "main",
            "inputs": {
                "release_id": str(rid),
                "request_id": request_id,
                "channel": manifest["channel"] or "default",
                "workers": str(workers),
                "shards": json.dumps(shards),
                "blog_sha": sha,
            },
        }
        try:
            self.request(
                "POST", f"/actions/workflows/{WORKFLOW}/dispatches",
                retry=False, json=payload,
            )
        except RuntimeError as exc:
            # The dispatch may have been accepted before the connection failed.
            log(f"Dispatch response was uncertain: {exc}")
            for _ in range(6):
                time.sleep(10)
                if self.find_run(request_id):
                    return
            raise

    def find_run(self, request_id: str) -> dict | None:
        title = f"parallel-voice-{request_id}"
        for run in self.runs():
            if run.get("display_title") == title or run.get("name") == title:
                return run
        return None

    def cancel(self, run_id: int) -> None:
        try:
            self.request("POST", f"/actions/runs/{run_id}/cancel", ok=(202, 409, 404))
        except Exception as exc:
            log(f"Could not cancel voice worker run {run_id}: {type(exc).__name__}")


def pending_shards(manifest: dict, directory: Path, workers: int) -> list[int]:
    missing = set(missing_chunks(manifest, directory))
    return [
        shard for shard in range(workers)
        if any(name in missing for i, name in enumerate(manifest["chunks"]) if i % workers == shard)
    ]


def populate(manifest: dict, *, store: Store | None = None, poll_seconds: float = 45) -> None:
    directory = cache_dir()
    if not missing_chunks(manifest, directory):
        log("VOICE_PARALLEL_CACHE complete; no workers needed")
        return
    store = store or Store()
    rid = store.find_or_create(manifest)
    store.restore(rid, manifest, directory)
    workers = max(1, min(8, int(os.environ.get("CHATTERBOX_PARALLEL_WORKERS", "4"))))
    # Keep shard assignment stable when retrying the same narration.
    timeout = int(os.environ.get("CHATTERBOX_PARALLEL_TIMEOUT", "5400"))

    for attempt in range(1, 3):
        shards = pending_shards(manifest, directory, workers)
        if not shards:
            log("VOICE_PARALLEL_CACHE complete")
            return
        request_id = f"{manifest['id'][:16]}-{os.environ.get('GITHUB_RUN_ID', 'local')}-{uuid.uuid4().hex[:8]}"
        store.dispatch(rid, manifest, shards, workers, request_id)
        started = time.monotonic()
        run = None
        seen_checkpoints: set[str] = set()
        log(
            f"VOICE_PARALLEL_DISPATCHED request={request_id} workers={len(shards)} "
            f"attempt={attempt}/2 chunks={len(manifest['chunks'])}"
        )
        while True:
            time.sleep(poll_seconds)
            elapsed = time.monotonic() - started
            try:
                if run is None:
                    run = store.find_run(request_id)
                    if run:
                        log(f"VOICE_PARALLEL_RUN id={run['id']} url={run.get('html_url', '')}")
                else:
                    run = store.request("GET", f"/actions/runs/{int(run['id'])}").json()
                assets = store.assets(rid)
            except RuntimeError as exc:
                log(f"Temporary voice worker status error: {exc}")
                if elapsed > timeout:
                    if run:
                        store.cancel(int(run["id"]))
                    break
                continue

            completed = bool(run and run.get("status") == "completed")
            checkpoint_names = {
                n for n in assets
                if n.startswith(f"checkpoint-{request_id}-") and n.endswith(".zip")
            }
            new = checkpoint_names - seen_checkpoints
            # Download only after a shard finishes or when the whole run ends,
            # avoiding repeated downloads of cumulative checkpoints.
            final_checkpoint = any("-final-" in n for n in new)
            if final_checkpoint or completed:
                current = {n: assets[n] for n in checkpoint_names}
                store.restore(rid, manifest, directory, current)
                seen_checkpoints.update(checkpoint_names)
                missing = missing_chunks(manifest, directory)
                log(f"VOICE_PARALLEL_PROGRESS remaining={len(missing)}/{len(set(manifest['chunks']))}")
                if not missing:
                    return
            if completed:
                log(f"VOICE_PARALLEL_RUN_FINISHED id={run['id']} conclusion={run.get('conclusion')}")
                break
            if elapsed > timeout or (run is None and elapsed > 600):
                log("VOICE_PARALLEL_TIMEOUT; cancelling workers and retaining completed chunks")
                if run:
                    store.cancel(int(run["id"]))
                    time.sleep(min(20, poll_seconds))
                break

        # A cancelled or failed worker may still have uploaded a partial checkpoint.
        store.restore(rid, manifest, directory)

    missing = missing_chunks(manifest, directory)
    if missing:
        raise RuntimeError(
            f"Distributed Chatterbox synthesis is incomplete ({len(missing)} chunks missing); "
            "completed chunks are saved for retry; refusing every stock voice fallback."
        )


class _Task:
    def __init__(self, manifest: dict):
        self.manifest = manifest
        self.error: BaseException | None = None
        self.thread = threading.Thread(target=self._run, name="parallel-chatterbox", daemon=True)

    def _run(self):
        try:
            populate(self.manifest)
        except BaseException as exc:
            self.error = exc
            log(f"VOICE_PARALLEL_FAILED {type(exc).__name__}: {exc}")

    def wait(self) -> None:
        self.thread.join()
        if self.error is not None:
            raise RuntimeError(str(self.error)) from self.error


def prefetch(text: str, cfg: dict | None, channel: str | None) -> None:
    if not enabled():
        return
    manifest = manifest_for(text, cfg, channel)
    with _LOCK:
        if manifest["id"] not in _TASKS:
            task = _Task(manifest)
            _TASKS[manifest["id"]] = task
            task.thread.start()
            log(f"VOICE_PARALLEL_STARTED while collecting footage; chunks={len(manifest['chunks'])}")


def ensure(text: str, cfg: dict | None, channel: str | None) -> dict:
    manifest = manifest_for(text, cfg, channel)
    with _LOCK:
        task = _TASKS.get(manifest["id"])
    if task is not None:
        task.wait()
        if missing_chunks(manifest, cache_dir()):
            raise RuntimeError("Distributed Chatterbox cache became incomplete before assembly")
    else:
        populate(manifest)
    return manifest


def worker() -> int:
    import voice_clone
    from common import load_config

    rid = int(os.environ["VOICE_RELEASE_ID"])
    request_id = os.environ["VOICE_REQUEST_ID"]
    shard = int(os.environ["VOICE_SHARD"])
    workers = int(os.environ["VOICE_WORKERS"])
    if not re.fullmatch(r"[a-zA-Z0-9-]+", request_id) or workers < 1 or not 0 <= shard < workers:
        raise RuntimeError("Invalid voice worker inputs")

    store = Store()
    assets = store.assets(rid)
    manifest = json.loads(store.download(assets["manifest.json"]).decode("utf-8"))
    channel = manifest["channel"] or None
    cfg = load_config()
    settings = manifest["settings"]
    cfg.setdefault("voice", {})["chatterbox"] = dict(settings)
    cfg["voice"]["clone_required"] = True
    os.environ["REQUIRE_CLONED_VOICE"] = "true"
    actual = manifest_for(manifest["text"], cfg, channel)
    if actual["id"] != manifest["id"]:
        raise RuntimeError("Voice worker reference or synthesis settings do not match the requested narration")

    directory = cache_dir()
    store.restore(rid, manifest, directory, assets)
    assigned = list(dict.fromkeys(
        name for i, name in enumerate(manifest["chunks"]) if i % workers == shard
    ))
    uploaded: set[str] = {
        name for name in assigned if chatterbox_cli.valid_cached_chunk(directory / name)
    }
    sequence = 0

    def checkpoint(final: bool = False) -> None:
        nonlocal sequence
        ready = {name for name in assigned if chatterbox_cli.valid_cached_chunk(directory / name)}
        if not final and ready == uploaded:
            return
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
            for name in assigned:
                if name in ready:
                    archive.write(directory / name, arcname=name)
        sequence += 1
        kind = "final" if final else "partial"
        unique = uuid.uuid4().hex[:8]
        name = f"checkpoint-{request_id}-s{shard}-{kind}-{sequence}-{unique}.zip"
        store.upload(rid, name, buffer.getvalue())
        uploaded.update(ready)
        # Remove only superseded checkpoints from this shard and request.
        for old_name, asset in store.assets(rid).items():
            if old_name != name and old_name.startswith(f"checkpoint-{request_id}-s{shard}-"):
                try:
                    store.request("DELETE", f"/releases/assets/{int(asset['id'])}", ok=(204, 404))
                except RuntimeError:
                    pass
        log(f"VOICE_WORKER_CHECKPOINT shard={shard + 1}/{workers} completed={len(ready)}/{len(assigned)}")

    def terminate(signum, _frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)

    work = Path(tempfile.mkdtemp(prefix="private_voice_clone_"))
    proc = None
    success = False
    try:
        os.chmod(work, 0o700)
        ref = voice_clone._prepare_reference_wav(cfg, channel, work)
        if ref is None:
            raise RuntimeError("Owner voice reference is unavailable")
        python_bin = voice_clone._chatterbox_python()
        if python_bin is None:
            raise RuntimeError("Chatterbox runtime is unavailable")
        text_file = work / "narration.txt"
        text_file.write_text(manifest["text"], encoding="utf-8")
        cmd = [
            str(python_bin), str(Path(__file__).with_name("chatterbox_cli.py")),
            str(text_file), str(ref), str(work / "unused.wav"),
            "--model", settings["model"],
            "--max-chars", str(settings["max_chars"]),
            "--temperature", str(settings["temperature"]),
            "--cfg-weight", str(settings["cfg_weight"]),
            "--exaggeration", str(settings["exaggeration"]),
            "--top-p", str(settings["top_p"]),
            "--repetition-penalty", str(settings["repetition_penalty"]),
        ]
        child_env = dict(os.environ)
        child_env.pop("CHATTERBOX_GITHUB_TOKEN", None)
        child_env.update({
            "CHATTERBOX_CHUNK_CACHE": str(directory),
            "CHATTERBOX_CACHE_VOICE_ID": manifest["fingerprint"],
            "CHATTERBOX_SHARD_INDEX": str(shard),
            "CHATTERBOX_SHARD_COUNT": str(workers),
            "CHATTERBOX_CACHE_ONLY": "false",
        })
        log(
            f"OWNER_VOICE_CLONE provider=chatterbox model={settings['model']} "
            f"channel={channel} fingerprint=sha256:{manifest['fingerprint']} "
            f"shard={shard + 1}/{workers}"
        )
        proc = subprocess.Popen(cmd, env=child_env)
        started = time.monotonic()
        last_checkpoint = started
        deadline = started + int(os.environ.get("CHATTERBOX_WORKER_TIMEOUT", "4800"))
        while proc.poll() is None:
            time.sleep(5)
            now = time.monotonic()
            if now >= deadline:
                log("Voice worker reached its time limit; saving completed chunks")
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                break
            if now - last_checkpoint >= 180:
                try:
                    checkpoint()
                except RuntimeError as exc:
                    log(f"Checkpoint upload failed; will retry: {exc}")
                last_checkpoint = now
        success = all(chatterbox_cli.valid_cached_chunk(directory / name) for name in assigned)
        return 0 if success else 1
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        try:
            checkpoint(final=True)
        finally:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(worker())
