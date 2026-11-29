"""Short-lived, bearer-protected MP4 handoff from private Kaggle kernels.

This uses a Cloudflare Quick Tunnel only as a temporary transport for one
GitHub Actions job. It is not a permanent production ingress or file host.
The tunnel, random route, and bearer token are destroyed when the batch ends.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from urllib.error import HTTPError, URLError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable

CLOUDFLARED_VERSION = "2026.11.2"
CLOUDFLARED_URL = (
    "https://github.com/cloudflare/cloudflared/releases/download/"
    f"{CLOUDFLARED_VERSION}/cloudflared-linux-amd64"
)
MAX_UPLOAD_BYTES = 95 * 1024 * 1024
RELAY_CHUNK_SIZE = 20 * 1024 * 1024
MAX_RELAY_FILE_BYTES = 1024 * 1024 * 1024
HEALTH_CHECK_TIMEOUT = 120
HEALTH_CHECK_INTERVAL = 2
HEALTH_REQUEST_TIMEOUT = 5


def _safe_filename(value: str) -> bool:
    return bool(re.fullmatch(r"musetalk_preview_[0-9]+\.mp4", value))


class OutputRelay:
    """One-run private MP4 receiver with an optional short-lived Cloudflare tunnel."""

    def __init__(
        self,
        expected_filenames: Iterable[str],
        output_dir: Path,
        *,
        max_upload_bytes: int = MAX_UPLOAD_BYTES,
        max_file_bytes: int = MAX_RELAY_FILE_BYTES,
        chunk_size: int = RELAY_CHUNK_SIZE,
    ) -> None:
        self.expected = set(expected_filenames)
        if not self.expected or any(not _safe_filename(name) for name in self.expected):
            raise ValueError("Relay accepts only expected musetalk_preview_N.mp4 filenames.")
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.max_upload_bytes = int(max_upload_bytes)
        self.max_file_bytes = int(max_file_bytes)
        configured_chunk_size = int(chunk_size)
        if self.max_upload_bytes < 1 or self.max_file_bytes < 1 or configured_chunk_size < 1:
            raise ValueError("Relay size limits must be positive.")
        self.chunk_size = min(configured_chunk_size, self.max_upload_bytes)
        self.route = os.urandom(24).hex()
        self.token = os.urandom(32).hex()
        self.base_url: str | None = None
        self._server: ThreadingHTTPServer | None = None
        self._server_thread: threading.Thread | None = None
        self._tunnel: subprocess.Popen[str] | None = None
        self._tunnel_thread: threading.Thread | None = None
        self._tunnel_lines: queue.Queue[str] = queue.Queue()
        self._closed = False
        self._lock = threading.Lock()

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with Path(path).open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()

    def _store_chunk(
        self,
        filename: str,
        chunk_index: int,
        headers: Any,
        body_stream: Any,
        content_length: int,
    ) -> tuple[int, dict]:
        """Receive one bounded chunk and atomically assemble the verified MP4."""
        try:
            file_size = int(headers.get("X-File-Size", ""))
            chunk_count = int(headers.get("X-Chunk-Count", ""))
        except (TypeError, ValueError) as exc:
            raise ValueError("file size and chunk count are required") from exc

        file_digest = str(headers.get("X-File-SHA256", "")).strip().lower()
        chunk_digest = str(headers.get("X-Chunk-SHA256", "")).strip().lower()
        if file_size < 1 or file_size > self.max_file_bytes:
            raise ValueError("complete file size is outside the relay limit")
        if not re.fullmatch(r"[0-9a-f]{64}", file_digest):
            raise ValueError("valid X-File-SHA256 is required")
        if not re.fullmatch(r"[0-9a-f]{64}", chunk_digest):
            raise ValueError("valid X-Chunk-SHA256 is required")
        expected_count = (file_size + self.chunk_size - 1) // self.chunk_size
        if chunk_count != expected_count or not 0 <= chunk_index < chunk_count:
            raise ValueError("chunk index/count does not match the declared file size")
        expected_chunk_size = min(
            self.chunk_size,
            file_size - chunk_index * self.chunk_size,
        )
        if content_length != expected_chunk_size or content_length > self.max_upload_bytes:
            raise ValueError("chunk size does not match the expected bounded chunk")

        final_path = self.output_dir / filename
        if final_path.is_file():
            if final_path.stat().st_size == file_size and self._sha256_file(final_path) == file_digest:
                return 201, {
                    "ok": True,
                    "file": filename,
                    "bytes": file_size,
                    "sha256": file_digest,
                    "chunk_index": chunk_index,
                    "complete": True,
                    "already_received": True,
                }
            raise ValueError("a different completed output already exists for this filename")

        chunks_dir = self.output_dir / f".{filename}.chunks"
        chunks_dir.mkdir(parents=True, exist_ok=True)
        metadata_path = chunks_dir / "manifest.json"
        metadata = {
            "file_size": file_size,
            "file_sha256": file_digest,
            "chunk_count": chunk_count,
        }
        with self._lock:
            if metadata_path.exists():
                try:
                    existing_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise ValueError("stored chunk manifest is unreadable") from exc
                if existing_metadata != metadata:
                    raise ValueError("chunk metadata does not match the active upload")
            else:
                metadata_temp = chunks_dir / f".manifest.{os.urandom(8).hex()}.tmp"
                metadata_temp.write_text(json.dumps(metadata), encoding="utf-8")
                os.replace(metadata_temp, metadata_path)

        chunk_path = chunks_dir / f"{chunk_index:05d}.part"
        partial_path = chunks_dir / f".{chunk_index:05d}.{os.urandom(8).hex()}.tmp"
        chunk_hash = hashlib.sha256()
        remaining = content_length
        try:
            with partial_path.open("xb") as handle:
                while remaining:
                    block = body_stream.read(min(1024 * 1024, remaining))
                    if not block:
                        raise ConnectionError("chunk ended before Content-Length bytes arrived")
                    handle.write(block)
                    chunk_hash.update(block)
                    remaining -= len(block)
            if not hmac.compare_digest(chunk_hash.hexdigest(), chunk_digest):
                raise ValueError("chunk SHA-256 does not match its contents")

            with self._lock:
                if final_path.is_file():
                    partial_path.unlink(missing_ok=True)
                    if final_path.stat().st_size == file_size and self._sha256_file(final_path) == file_digest:
                        return 201, {
                            "ok": True,
                            "file": filename,
                            "bytes": file_size,
                            "sha256": file_digest,
                            "chunk_index": chunk_index,
                            "complete": True,
                            "already_received": True,
                        }
                    raise ValueError("a different completed output already exists for this filename")

                if chunk_path.exists():
                    if (
                        chunk_path.stat().st_size != content_length
                        or self._sha256_file(chunk_path) != chunk_digest
                    ):
                        raise ValueError("a different chunk already exists at this index")
                    partial_path.unlink(missing_ok=True)
                else:
                    os.replace(partial_path, chunk_path)

                received_count = sum(
                    1 for index in range(chunk_count)
                    if (chunks_dir / f"{index:05d}.part").is_file()
                )
                if received_count < chunk_count:
                    return 202, {
                        "ok": True,
                        "file": filename,
                        "chunk_index": chunk_index,
                        "received_chunks": received_count,
                        "chunk_count": chunk_count,
                        "complete": False,
                    }

                assembled_path = self.output_dir / f".{filename}.{os.urandom(8).hex()}.assembling"
                whole_hash = hashlib.sha256()
                total_bytes = 0
                try:
                    with assembled_path.open("xb") as output:
                        for index in range(chunk_count):
                            source = chunks_dir / f"{index:05d}.part"
                            with source.open("rb") as part:
                                for block in iter(lambda: part.read(1024 * 1024), b""):
                                    output.write(block)
                                    whole_hash.update(block)
                                    total_bytes += len(block)
                    if total_bytes != file_size or not hmac.compare_digest(whole_hash.hexdigest(), file_digest):
                        raise ValueError("assembled file size or SHA-256 does not match the manifest")
                    os.replace(assembled_path, final_path)
                except Exception:
                    assembled_path.unlink(missing_ok=True)
                    raise
                shutil.rmtree(chunks_dir, ignore_errors=True)
                return 201, {
                    "ok": True,
                    "file": filename,
                    "bytes": total_bytes,
                    "sha256": whole_hash.hexdigest(),
                    "chunk_index": chunk_index,
                    "complete": True,
                }
        finally:
            partial_path.unlink(missing_ok=True)

    def start_local(self) -> str:
        """Start the receiver on loopback. This method is also used by unit tests."""
        if self._server is not None:
            return f"http://127.0.0.1:{self._server.server_port}"

        relay = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _reply(self, status: int, body: dict) -> None:
                payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(payload)

            def _authorized(self) -> bool:
                supplied = self.headers.get("Authorization", "")
                expected = f"Bearer {relay.token}"
                return hmac.compare_digest(supplied, expected)

            def do_GET(self) -> None:  # noqa: N802
                if not self._authorized():
                    self._reply(401, {"ok": False, "error": "unauthorized"})
                    return
                if self.path != f"/health/{relay.route}":
                    self._reply(404, {"ok": False, "error": "not_found"})
                    return
                self._reply(200, {"ok": True})

            def do_PUT(self) -> None:  # noqa: N802
                if not self._authorized():
                    self._reply(401, {"ok": False, "error": "unauthorized"})
                    return
                prefix = f"/upload/{relay.route}/"
                if not self.path.startswith(prefix):
                    self._reply(404, {"ok": False, "error": "not_found"})
                    return
                route_parts = self.path[len(prefix):].split("/")
                chunk_index = None
                if len(route_parts) == 1:
                    filename = route_parts[0]
                elif (
                    len(route_parts) == 3
                    and route_parts[1] == "chunks"
                    and route_parts[2].isdigit()
                ):
                    filename = route_parts[0]
                    chunk_index = int(route_parts[2])
                else:
                    self._reply(404, {"ok": False, "error": "not_found"})
                    return
                if not _safe_filename(filename) or filename not in relay.expected:
                    self._reply(404, {"ok": False, "error": "file_not_allowed"})
                    return
                if "/" in filename or "\\" in filename or ".." in filename:
                    self._reply(400, {"ok": False, "error": "invalid_filename"})
                    return
                try:
                    content_length = int(self.headers.get("Content-Length", ""))
                except ValueError:
                    self._reply(411, {"ok": False, "error": "content_length_required"})
                    return
                if content_length <= 0 or content_length > relay.max_upload_bytes:
                    self._reply(413, {"ok": False, "error": "file_size_not_allowed"})
                    return

                if chunk_index is not None:
                    try:
                        status, receipt = relay._store_chunk(
                            filename,
                            chunk_index,
                            self.headers,
                            self.rfile,
                            content_length,
                        )
                        self._reply(status, receipt)
                    except Exception as exc:  # noqa: preserve HTTP server process
                        self._reply(400, {"ok": False, "error": str(exc)[:180]})
                    return

                expected_hash = self.headers.get("X-Content-SHA256", "").strip().lower()
                if not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
                    self._reply(400, {"ok": False, "error": "sha256_required"})
                    return

                target = relay.output_dir / filename
                partial = relay.output_dir / f".{filename}.{os.urandom(8).hex()}.part"
                digest = hashlib.sha256()
                remaining = content_length
                try:
                    with partial.open("xb") as handle:
                        while remaining:
                            chunk = self.rfile.read(min(1024 * 1024, remaining))
                            if not chunk:
                                raise ConnectionError("upload ended before Content-Length bytes arrived")
                            handle.write(chunk)
                            digest.update(chunk)
                            remaining -= len(chunk)
                    actual_hash = digest.hexdigest()
                    if not hmac.compare_digest(actual_hash, expected_hash):
                        raise ValueError("SHA-256 mismatch")
                    if partial.stat().st_size < 100_000:
                        raise ValueError("file is too small to be a valid MP4")
                    with relay._lock:
                        if target.exists():
                            raise FileExistsError("this output filename has already been uploaded")
                        os.replace(partial, target)
                    self._reply(201, {
                        "ok": True,
                        "file": filename,
                        "bytes": content_length,
                        "sha256": actual_hash,
                        "complete": True,
                    })
                except FileExistsError:
                    partial.unlink(missing_ok=True)
                    self._reply(409, {"ok": False, "error": "already_uploaded"})
                except Exception as exc:  # noqa: preserve HTTP server process
                    partial.unlink(missing_ok=True)
                    self._reply(400, {"ok": False, "error": str(exc)[:180]})

            def log_message(self, fmt: str, *args) -> None:
                # Do not log bearer paths, user clips, or uploaded filenames.
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._server_thread = threading.Thread(
            target=self._server.serve_forever,
            name="musetalk-output-relay",
            daemon=True,
        )
        self._server_thread.start()
        return f"http://127.0.0.1:{self._server.server_port}"

    @staticmethod
    def _cloudflared_binary(work_dir: Path) -> Path:
        existing = shutil.which("cloudflared")
        if existing:
            binary = Path(existing)
        else:
            binary = work_dir / "cloudflared"
            request = urllib.request.Request(
                CLOUDFLARED_URL,
                headers={"User-Agent": "MuseTalk-Private-Output-Relay/1.0"},
            )
            with urllib.request.urlopen(request, timeout=90) as response:
                data = response.read(60 * 1024 * 1024 + 1)
            if not data or len(data) > 60 * 1024 * 1024:
                raise RuntimeError("Cloudflared release binary size is unexpected.")
            binary.write_bytes(data)
            binary.chmod(0o755)

        check = subprocess.run(
            [str(binary), "version"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        if CLOUDFLARED_VERSION not in (check.stdout + check.stderr):
            raise RuntimeError("Cloudflared binary version does not match the pinned release.")
        return binary

    def start_quick_tunnel(self, work_dir: Path) -> dict:
        """Expose only this temporary receiver; returns private run-only callback data."""
        local_url = self.start_local()
        work_dir = Path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        binary = self._cloudflared_binary(work_dir)
        self._tunnel = subprocess.Popen(
            [
                str(binary),
                "tunnel",
                "--url",
                local_url,
                "--no-autoupdate",
                "--loglevel",
                "info",
            ],
            stdin=subprocess.DEVNULL,
            env={**os.environ, "HOME": str(work_dir.resolve())},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )

        def read_tunnel_output() -> None:
            assert self._tunnel and self._tunnel.stdout
            for line in self._tunnel.stdout:
                self._tunnel_lines.put(line)

        self._tunnel_thread = threading.Thread(
            target=read_tunnel_output,
            name="cloudflared-output-reader",
            daemon=True,
        )
        self._tunnel_thread.start()

        deadline = time.monotonic() + 90
        public_url = None
        pattern = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.I)
        while time.monotonic() < deadline:
            if self._tunnel.poll() is not None:
                diagnostics = []
                while True:
                    try:
                        diagnostics.append(self._tunnel_lines.get_nowait().strip())
                    except queue.Empty:
                        break
                detail = " | ".join(line for line in diagnostics if line)[-1600:]
                code = self._tunnel.returncode
                suffix = f" Output: {detail}" if detail else " No diagnostic output was received."
                raise RuntimeError(
                    "Cloudflared Quick Tunnel exited before it published a URL "
                    f"(exit code {code}).{suffix}"
                )
            try:
                line = self._tunnel_lines.get(timeout=1)
            except queue.Empty:
                continue
            match = pattern.search(line)
            if match:
                public_url = match.group(0).rstrip("/")
                break
        if not public_url:
            raise TimeoutError("Cloudflared did not publish a Quick Tunnel URL within 90 seconds.")

        self.base_url = public_url
        health_url = f"{public_url}/health/{self.route}"
        self._wait_for_authenticated_health(health_url)


        print(
            "Temporary authenticated output relay is ready; route hostname is "
            f"{public_url}. The bearer token is not logged.",
            flush=True,
        )
        return {
            "base_url": public_url,
            "route": self.route,
            "token": self.token,
            "max_upload_bytes": self.max_upload_bytes,
            "max_file_bytes": self.max_file_bytes,
            "chunk_size": self.chunk_size,
        }

    def _wait_for_authenticated_health(self, health_url: str) -> None:
        """Wait for Quick Tunnel DNS/edge propagation before abandoning the relay.

        Cloudflare may print a public hostname before its edge can route requests.
        Retry transport failures and transient gateway/rate-limit responses for a
        bounded period. Authentication/configuration errors fail immediately.
        """
        deadline = time.monotonic() + HEALTH_CHECK_TIMEOUT
        last_health_error = "no response received"

        while time.monotonic() < deadline:
            if self._tunnel is not None and self._tunnel.poll() is not None:
                last_health_error = f"cloudflared exited with code {self._tunnel.returncode}"
                break

            try:
                request = urllib.request.Request(
                    health_url,
                    headers={"Authorization": f"Bearer {self.token}"},
                )
                with urllib.request.urlopen(
                    request,
                    timeout=HEALTH_REQUEST_TIMEOUT,
                ) as response:
                    if response.status == 200:
                        return
                    last_health_error = f"HTTP {response.status}"
            except HTTPError as exc:
                last_health_error = f"HTTP {exc.code}"
                transient_status = (
                    exc.code in {403, 404, 408, 425, 429}
                    or 500 <= exc.code <= 599
                )
                if not transient_status:
                    raise RuntimeError(
                        "Cloudflare Quick Tunnel health check returned a "
                        f"non-retryable HTTP {exc.code}."
                    ) from exc
            except (URLError, TimeoutError, OSError) as exc:
                # Never include the request URL: its path contains the private
                # per-run route. Exception type is enough to diagnose DNS/edge
                # propagation without leaking the bearer-protected route.
                last_health_error = type(exc).__name__

            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(HEALTH_CHECK_INTERVAL, remaining))

        raise RuntimeError(
            "Cloudflare Quick Tunnel did not pass the authenticated health check "
            f"within {HEALTH_CHECK_TIMEOUT} seconds (last result: {last_health_error})."
        )

    def wait_for_outputs(self, filenames: Iterable[str], timeout: int = 300) -> bool:
        expected = set(filenames)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready = all(
                (self.output_dir / filename).is_file()
                and (self.output_dir / filename).stat().st_size >= 100_000
                for filename in expected
            )
            if ready:
                return True
            if self._tunnel and self._tunnel.poll() is not None:
                break
            time.sleep(2)
        return False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._tunnel is not None:
            self._tunnel.terminate()
            try:
                self._tunnel.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._tunnel.kill()
                self._tunnel.wait(timeout=5)
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._server_thread is not None:
            self._server_thread.join(timeout=5)
