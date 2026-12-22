"""Unit tests for the bounded Agnes Video 2.5 Flash adapter."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from agnes_video import AgnesVideoClient, AgnesVideoError, MODEL_ID


class FakeResponse:
    def __init__(self, payload=None, status_code=200, text="", headers=None, chunks=None):
        self.payload = payload or {}
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self.chunks = chunks or []
        self.content = b""

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=1024):
        yield from self.chunks

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeSession:
    def __init__(self, post_responses=None, get_responses=None, post_error=None):
        self.headers = {}
        self.post_responses = list(post_responses or [])
        self.get_responses = list(get_responses or [])
        self.post_error = post_error
        self.posts = []
        self.gets = []

    def post(self, url, json=None, timeout=None):
        self.posts.append({"url": url, "json": json, "timeout": timeout})
        if self.post_error is not None:
            raise self.post_error
        if not self.post_responses:
            raise AssertionError("Unexpected extra POST")
        return self.post_responses.pop(0)

    def get(self, url, params=None, timeout=None):
        self.gets.append({"url": url, "params": params, "timeout": timeout})
        if not self.get_responses:
            raise AssertionError("Unexpected extra GET")
        return self.get_responses.pop(0)


class FakeClock:
    def __init__(self):
        self.value = 0.0

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.value += float(seconds)


class AgnesVideoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state_file = Path(self.temp.name) / "agnes_video_tasks.json"
        self.video_bytes = b"\x00\x00\x00\x18ftypmp42" + (b"x" * 4096)

    def tearDown(self):
        self.temp.cleanup()

    def _download_response(self):
        return FakeResponse(
            status_code=200,
            headers={"Content-Length": str(len(self.video_bytes)), "Content-Type": "video/mp4"},
            chunks=[self.video_bytes],
        )

    def test_text_to_video_request_polls_and_downloads_mp4(self):
        session = FakeSession(
            post_responses=[FakeResponse({"video_id": "video_123", "status": "queued"})],
            get_responses=[FakeResponse({
                "video_id": "video_123",
                "model": MODEL_ID,
                "status": "completed",
                "progress": 100,
                "url": "https://platform-outputs.agnes-ai.space/videos/video_123.mp4",
            })],
        )
        client = AgnesVideoClient(
            api_key="test-secret",
            state_file=self.state_file,
            max_wait_seconds=30,
            poll_interval_seconds=5,
            session=session,
            sleep=lambda _: None,
        )
        with patch("agnes_video.requests.get", return_value=self._download_response()):
            result = client.generate_clip(
                prompt="A documentary shot of a technician testing a power transformer outdoors.",
                destination=Path(self.temp.name) / "scene.mp4",
                task_key="episode-a:scene-1:attempt-0",
                episode_key="episode-a",
                seconds=12,
            )

        self.assertEqual(result["provider"], MODEL_ID)
        self.assertTrue(result["ai_generated"])
        self.assertEqual(result["media_type"], "video")
        self.assertEqual(result["video_id"], "video_123")
        self.assertEqual(result["path"].suffix, ".mp4")
        self.assertEqual(result["path"].read_bytes(), self.video_bytes)
        payload = session.posts[0]["json"]
        self.assertEqual(payload["model"], MODEL_ID)
        self.assertEqual(payload["mode"], "text")
        self.assertEqual(payload["seconds"], "12")
        self.assertEqual(payload["size"], "720P")
        self.assertEqual(payload["aspect_ratio"], "16:9")
        self.assertEqual(payload["n"], 1)
        self.assertEqual(session.gets[0]["params"]["video_id"], "video_123")

    def test_queue_full_gets_one_bounded_retry(self):
        session = FakeSession(
            post_responses=[
                FakeResponse(status_code=503, text="Video Query is full. Please try again later."),
                FakeResponse({"video_id": "video_456", "status": "queued"}),
            ],
            get_responses=[FakeResponse({
                "video_id": "video_456",
                "status": "completed",
                "url": "https://platform-outputs.agnes-ai.space/videos/video_456.mp4",
            })],
        )
        sleeps = []
        client = AgnesVideoClient(
            api_key="test-secret",
            state_file=self.state_file,
            max_wait_seconds=30,
            poll_interval_seconds=5,
            session=session,
            sleep=sleeps.append,
        )
        with patch("agnes_video.requests.get", return_value=self._download_response()):
            result = client.generate_clip(
                "A shipyard worker welding a steel hull.",
                Path(self.temp.name) / "queue-retry.mp4",
                "episode-b:scene-2:attempt-0",
                "episode-b",
                12,
            )
        self.assertEqual(result["video_id"], "video_456")
        self.assertEqual(len(session.posts), 2)
        self.assertEqual(sleeps, [10])

    def test_unknown_submission_is_quarantined_without_duplicate_post(self):
        session = FakeSession(post_error=requests.Timeout("simulated lost response"))
        client = AgnesVideoClient(
            api_key="test-secret",
            state_file=self.state_file,
            session=session,
            sleep=lambda _: None,
        )
        args = {
            "prompt": "A city tram moving along a wet street at dusk.",
            "destination": Path(self.temp.name) / "unknown.mp4",
            "task_key": "episode-c:scene-3:attempt-0",
            "episode_key": "episode-c",
            "seconds": 12,
        }
        with self.assertRaisesRegex(AgnesVideoError, "outcome is unknown"):
            client.generate_clip(**args)
        with self.assertRaisesRegex(AgnesVideoError, "duplicate generation is blocked"):
            client.generate_clip(**args)
        self.assertEqual(len(session.posts), 1)
        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertTrue(state["episodes"]["episode-c"]["submission_unknown"])

    def test_per_episode_cap_blocks_new_video_tasks(self):
        session = FakeSession(
            post_responses=[FakeResponse({"video_id": "video_789"})],
            get_responses=[FakeResponse({
                "video_id": "video_789",
                "status": "completed",
                "url": "https://platform-outputs.agnes-ai.space/videos/video_789.mp4",
            })],
        )
        client = AgnesVideoClient(
            api_key="test-secret",
            state_file=self.state_file,
            max_per_episode=1,
            max_wait_seconds=30,
            poll_interval_seconds=5,
            session=session,
            sleep=lambda _: None,
        )
        with patch("agnes_video.requests.get", return_value=self._download_response()):
            client.generate_clip(
                "A close documentary shot of a farmer inspecting a greenhouse.",
                Path(self.temp.name) / "first.mp4",
                "episode-d:scene-1:attempt-0",
                "episode-d",
                12,
            )
            with self.assertRaisesRegex(AgnesVideoError, "per-episode cap reached"):
                client.generate_clip(
                    "A close documentary shot of an irrigation system operating.",
                    Path(self.temp.name) / "second.mp4",
                    "episode-d:scene-2:attempt-0",
                    "episode-d",
                    12,
                )
        self.assertEqual(len(session.posts), 1)

    def test_rejects_unapproved_paid_model_and_non_https_output(self):
        with self.assertRaisesRegex(AgnesVideoError, "only the explicitly zero-cost-candidate model"):
            AgnesVideoClient(
                api_key="test-secret",
                model="agnes-video-2.5",
                state_file=self.state_file,
            )
        with self.assertRaisesRegex(AgnesVideoError, "unexpected non-HTTPS output host"):
            AgnesVideoClient._validate_output_url("http://example.com/video.mp4")


if __name__ == "__main__":
    unittest.main(verbosity=2)
