"""Bounded Agnes Video 2.5 Flash client for the long-form production renderer.

The client only generates moving MP4 footage. It never generates or accepts still-image
fallbacks. Task IDs and the per-episode submission cap are persisted so interrupted runs
resume polling instead of blindly submitting duplicate generation jobs.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

MODEL_ID = "agnes-video-2.5-flash"
DEFAULT_BASE_URL = "https://apihub.agnes-ai.com"
MAX_SECONDS = 12
MAX_DOWNLOAD_BYTES = 250 * 1024 * 1024
MIN_VIDEO_BYTES = 1024
ALLOWED_OUTPUT_SUFFIXES = (".agnes-ai.space", ".agnes-ai.com")


class AgnesVideoError(RuntimeError):
    """A bounded Agnes video request failed or cannot safely be resumed."""


class AgnesVideoClient:
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        state_file: str | Path | None = None,
        max_per_episode: int | None = None,
        max_wait_seconds: int | None = None,
        poll_interval_seconds: int | None = None,
        session: requests.Session | None = None,
        sleep=time.sleep,
        monotonic=time.monotonic,
    ):
        self.api_key = (api_key or os.environ.get("AGNES_API_KEY", "")).strip()
        if not self.api_key:
            raise AgnesVideoError("AGNES_API_KEY is not configured")

        configured_model = (model or os.environ.get("AGNES_VIDEO_MODEL") or MODEL_ID).strip()
        if configured_model != MODEL_ID:
            raise AgnesVideoError(
                f"Only the explicitly zero-cost-candidate model {MODEL_ID} is enabled; "
                "paid or unreviewed model variants are blocked."
            )
        self.model = configured_model

        raw_base = (base_url or os.environ.get("AGNES_API_BASE") or DEFAULT_BASE_URL).strip().rstrip("/")
        if raw_base.endswith("/v1"):
            raw_base = raw_base[:-3]
        parsed_base = urlparse(raw_base)
        if parsed_base.scheme != "https" or not parsed_base.netloc:
            raise AgnesVideoError("AGNES_API_BASE must be a valid HTTPS origin")
        self.base_url = raw_base
        self.create_url = f"{self.base_url}/v1/videos"
        self.poll_url = f"{self.base_url}/agnesapi"

        configured_state = state_file or os.environ.get("AGNES_VIDEO_STATE_FILE")
        self.state_file = Path(configured_state) if configured_state else (
            Path(os.environ.get("LONGFORM_STATE_DIR", ".pipeline/state")) / "agnes_video_tasks.json"
        )
        self.max_per_episode = max(1, int(
            max_per_episode or os.environ.get("AGNES_VIDEO_MAX_PER_EPISODE", "16")
        ))
        self.max_wait_seconds = max(30, int(
            max_wait_seconds or os.environ.get("AGNES_VIDEO_MAX_WAIT_SECONDS", "180")
        ))
        self.poll_interval_seconds = max(5, int(
            poll_interval_seconds or os.environ.get("AGNES_VIDEO_POLL_INTERVAL_SECONDS", "10")
        ))

        self.session = session or requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        self.sleep = sleep
        self.monotonic = monotonic

    def _load_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("schema", 1)
                data.setdefault("episodes", {})
                data.setdefault("tasks", {})
                return data
        except (OSError, ValueError, json.JSONDecodeError):
            pass
        return {"schema": 1, "episodes": {}, "tasks": {}}

    def _save_state(self, state: dict[str, Any]) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
        temporary.write_text(
            json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2),
            encoding="utf-8",
        )
        temporary.replace(self.state_file)

    @staticmethod
    def _data(payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return {}
        nested = payload.get("data")
        return nested if isinstance(nested, dict) else payload

    @staticmethod
    def _queue_full(response: requests.Response) -> bool:
        body = ""
        try:
            body = response.text or ""
        except Exception:
            pass
        return (
            response.status_code in (429, 503)
            and any(term in body.casefold() for term in (
                "video query is full", "video_queue_full", "video queue is full",
                "rate limit", "too many requests",
            ))
        )

    def _submit(self, prompt: str, seconds: int) -> str:
        if not 4 <= int(seconds) <= MAX_SECONDS:
            raise AgnesVideoError(f"Agnes Flash duration must be between 4 and {MAX_SECONDS} seconds")

        payload = {
            "model": self.model,
            "prompt": prompt,
            "mode": "text",
            "seconds": str(int(seconds)),
            "size": "720P",
            "aspect_ratio": "16:9",
            "n": 1,
        }

        response = None
        for attempt in range(2):
            try:
                response = self.session.post(
                    self.create_url, json=payload, timeout=(10, 90)
                )
            except requests.RequestException as exc:
                raise AgnesVideoError(
                    "Agnes submission outcome is unknown after a network error; "
                    "the task is quarantined to prevent a duplicate generation charge."
                ) from exc

            if self._queue_full(response) and attempt == 0:
                retry_after = response.headers.get("Retry-After", "")
                try:
                    delay = min(20, max(5, int(float(retry_after))))
                except (TypeError, ValueError):
                    delay = 10
                self.sleep(delay)
                continue
            break

        if response is None:
            raise AgnesVideoError("Agnes did not return a video submission response")
        if not 200 <= response.status_code < 300:
            detail = ""
            try:
                payload_error = response.json()
                detail = str(payload_error.get("message") or payload_error.get("error") or "")
            except (ValueError, AttributeError):
                detail = (response.text or "")[:180]
            raise AgnesVideoError(
                f"Agnes video submission rejected (HTTP {response.status_code}): "
                f"{detail or 'provider returned no error detail'}"
            )

        try:
            data = self._data(response.json())
        except (ValueError, AttributeError) as exc:
            raise AgnesVideoError("Agnes submission response was not valid JSON") from exc

        video_id = str(data.get("video_id") or "").strip()
        if not video_id:
            raise AgnesVideoError(
                "Agnes accepted no usable video_id; submission is quarantined and will not be repeated."
            )
        return video_id

    def _poll(self, video_id: str) -> str:
        deadline = self.monotonic() + self.max_wait_seconds
        last_status = "queued"
        last_progress = None
        while self.monotonic() < deadline:
            try:
                response = self.session.get(
                    self.poll_url,
                    params={"video_id": video_id, "model_name": self.model},
                    timeout=(10, 25),
                )
            except requests.RequestException:
                self.sleep(self.poll_interval_seconds)
                continue

            if response.status_code in (429, 500, 502, 503, 504):
                self.sleep(self.poll_interval_seconds)
                continue
            if not 200 <= response.status_code < 300:
                raise AgnesVideoError(
                    f"Agnes status polling failed (HTTP {response.status_code}); "
                    "the task ID has been retained for a safe resume."
                )
            try:
                data = self._data(response.json())
            except (ValueError, AttributeError):
                self.sleep(self.poll_interval_seconds)
                continue

            last_status = str(data.get("status") or "queued").casefold()
            last_progress = data.get("progress")
            if last_status == "completed":
                url = str(data.get("url") or (data.get("metadata") or {}).get("url") or "").strip()
                if not url:
                    raise AgnesVideoError("Agnes completed the task but returned no output URL")
                return url
            if last_status in {"failed", "error", "cancelled", "canceled"}:
                reason = str(data.get("error") or "provider reported a failed task")[:220]
                raise AgnesVideoError(f"Agnes video generation failed: {reason}")
            self.sleep(self.poll_interval_seconds)

        raise AgnesVideoError(
            f"Agnes task {video_id} is still {last_status} after the bounded "
            f"{self.max_wait_seconds}s polling window (progress={last_progress}); "
            "the task is saved and will be resumed without resubmission."
        )

    @staticmethod
    def _validate_output_url(url: str) -> None:
        parsed = urlparse(url)
        host = (parsed.hostname or "").casefold()
        if parsed.scheme != "https" or not any(
            host == suffix.lstrip(".") or host.endswith(suffix)
            for suffix in ALLOWED_OUTPUT_SUFFIXES
        ):
            raise AgnesVideoError("Agnes returned an unexpected non-HTTPS output host")

    def _download(self, url: str, destination: Path) -> Path:
        self._validate_output_url(url)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".part")
        written = 0
        try:
            with requests.get(url, stream=True, timeout=(15, 120)) as response:
                response.raise_for_status()
                declared = response.headers.get("Content-Length")
                if declared and int(declared) > MAX_DOWNLOAD_BYTES:
                    raise AgnesVideoError("Agnes MP4 exceeds the configured 250 MB download ceiling")
                with temporary.open("wb") as output:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if not chunk:
                            continue
                        written += len(chunk)
                        if written > MAX_DOWNLOAD_BYTES:
                            raise AgnesVideoError("Agnes MP4 exceeded the configured 250 MB download ceiling")
                        output.write(chunk)
            if written < MIN_VIDEO_BYTES:
                raise AgnesVideoError("Agnes returned an empty or undersized MP4")
            with temporary.open("rb") as source:
                header = source.read(12)
            if len(header) < 8 or header[4:8] != b"ftyp":
                raise AgnesVideoError("Agnes output is not a valid MP4 container")
            temporary.replace(destination)
            return destination
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def generate_clip(
        self,
        prompt: str,
        destination: str | Path,
        task_key: str,
        episode_key: str,
        seconds: int = 12,
    ) -> dict[str, Any]:
        """Create or resume one unique clip and return its verified provider metadata."""
        clean_prompt = " ".join(str(prompt or "").split()).strip()
        if not clean_prompt:
            raise AgnesVideoError("Agnes video prompt is empty")
        if not task_key or not episode_key:
            raise AgnesVideoError("Agnes task and episode keys are required")

        destination = Path(destination)
        state = self._load_state()
        tasks = state.setdefault("tasks", {})
        episodes = state.setdefault("episodes", {})
        entry = tasks.get(task_key)

        if entry is None:
            episode = episodes.setdefault(episode_key, {"submissions": 0, "submission_unknown": False})
            if episode.get("submission_unknown"):
                raise AgnesVideoError(
                    "This episode has an unresolved Agnes submission; generation is blocked "
                    "until the provider task is reconciled."
                )
            used = int(episode.get("submissions", 0))
            if used >= self.max_per_episode:
                raise AgnesVideoError(
                    f"Agnes per-episode cap reached ({used}/{self.max_per_episode}); "
                    "refusing further generation requests."
                )
            episode["submissions"] = used + 1
            entry = {
                "status": "submitting",
                "model": self.model,
                "seconds": int(seconds),
                "created_at": int(time.time()),
            }
            tasks[task_key] = entry
            self._save_state(state)

            try:
                video_id = self._submit(clean_prompt, seconds)
            except AgnesVideoError as exc:
                message = str(exc)
                if "outcome is unknown" in message or "quarantined" in message:
                    entry["status"] = "submission_unknown"
                    entry["error"] = message[:240]
                    episode["submission_unknown"] = True
                else:
                    entry["status"] = "failed"
                    entry["error"] = message[:240]
                self._save_state(state)
                raise

            entry.update({
                "status": "submitted",
                "video_id": video_id,
                "submitted_at": int(time.time()),
            })
            self._save_state(state)
        else:
            status = str(entry.get("status") or "").casefold()
            if status == "submission_unknown" or status == "submitting":
                raise AgnesVideoError(
                    "An earlier Agnes submission has unknown outcome; duplicate generation is blocked."
                )
            if status == "failed":
                raise AgnesVideoError(
                    f"Saved Agnes task previously failed: {entry.get('error') or 'unknown provider error'}"
                )
            if status not in {"submitted", "poll_timeout", "completed"}:
                raise AgnesVideoError(f"Unsupported saved Agnes task state: {status}")

        url = str(entry.get("url") or "").strip()
        video_id = str(entry.get("video_id") or "").strip()
        if not url:
            try:
                url = self._poll(video_id)
            except AgnesVideoError as exc:
                if "polling window" in str(exc) or "still " in str(exc):
                    entry["status"] = "poll_timeout"
                    entry["last_error"] = str(exc)[:240]
                    self._save_state(state)
                elif "generation failed" in str(exc):
                    entry["status"] = "failed"
                    entry["error"] = str(exc)[:240]
                    self._save_state(state)
                raise
            entry["status"] = "completed"
            entry["url"] = url
            entry["completed_at"] = int(time.time())
            self._save_state(state)

        path = self._download(url, destination)
        return {
            "path": path,
            "video_id": video_id,
            "url": url,
            "model": self.model,
            "provider": self.model,
            "ai_generated": True,
            "media_type": "video",
            "seconds_requested": int(seconds),
            "size": "720P",
        }


def generate_clip(
    prompt: str,
    destination: str | Path,
    task_key: str,
    episode_key: str,
    seconds: int = 12,
) -> dict[str, Any]:
    """Convenience wrapper used by the video renderer."""
    return AgnesVideoClient().generate_clip(
        prompt=prompt,
        destination=destination,
        task_key=task_key,
        episode_key=episode_key,
        seconds=seconds,
    )
