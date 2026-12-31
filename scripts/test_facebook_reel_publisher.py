import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import facebook_reel_publisher as publisher


class FakeResponse:
    def __init__(self, data):
        self._data = data
        self.headers = {}

    def raise_for_status(self):
        return None

    def json(self):
        return self._data


class FakeSession:
    def __init__(self):
        self.posts = []

    def post(self, url, data=None, headers=None, timeout=None):
        self.posts.append({"url": url, "data": data, "headers": headers or {}, "timeout": timeout})
        if len(self.posts) == 1:
            return FakeResponse({
                "video_id": "987654321",
                "upload_url": "https://rupload.facebook.com/video-upload/987654321",
            })
        if len(self.posts) == 2:
            return FakeResponse({"success": True})
        return FakeResponse({"success": True})


class FacebookReelPublisherTests(unittest.TestCase):
    def test_accepts_future_schedule_time(self):
        now = datetime(2026, 12, 31, 8, 0, tzinfo=timezone.utc)
        timestamp = publisher.parse_publish_time("2026-12-31T08:30:00Z", now=now)
        self.assertEqual(timestamp, int(datetime(2026, 12, 31, 8, 30, tzinfo=timezone.utc).timestamp()))

    def test_rejects_schedule_too_soon(self):
        now = datetime(2026, 12, 31, 8, 0, tzinfo=timezone.utc)
        with self.assertRaisesRegex(ValueError, "10 minutes"):
            publisher.parse_publish_time("2026-12-31T08:05:00Z", now=now)

    def test_rejects_schedule_too_far(self):
        now = datetime(2026, 12, 31, 8, 0, tzinfo=timezone.utc)
        with self.assertRaisesRegex(ValueError, "29 days"):
            publisher.parse_publish_time("2027-02-15T08:00:00Z", now=now)

    def test_rejects_non_github_asset_url(self):
        with self.assertRaisesRegex(ValueError, "approved HTTPS GitHub"):
            publisher._public_download_url("http://example.test/video.mp4")

    def test_upload_performs_start_binary_upload_and_finish(self):
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "sample.mp4"
            video.write_bytes(b"x" * 350_000)
            future = datetime.now(timezone.utc) + timedelta(minutes=30)
            manifest = {
                "title": "A practical AI security tip",
                "caption": "Use least privilege for every agent.",
                "publish_at_utc": future.isoformat(),
            }
            client = FakeSession()
            result = publisher.upload_page_reel(
                client, video, manifest, "110065884123054", "page-token-test", now=datetime.now(timezone.utc)
            )

        self.assertEqual(result["status"], "scheduled")
        self.assertEqual(result["video_id"], "987654321")
        self.assertEqual(len(client.posts), 3)
        self.assertEqual(client.posts[0]["data"]["upload_phase"], "start")
        self.assertEqual(client.posts[1]["headers"]["Authorization"], "OAuth page-token-test")
        self.assertEqual(client.posts[1]["headers"]["offset"], "0")
        self.assertEqual(client.posts[1]["headers"]["file_size"], "350000")
        finish = client.posts[2]["data"]
        self.assertEqual(finish["upload_phase"], "finish")
        self.assertEqual(finish["video_state"], "SCHEDULED")
        self.assertEqual(finish["video_id"], "987654321")
        self.assertEqual(finish["is_ai_generated"], "true")

    def test_ledger_save_and_load_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.json"
            value = {"schema_version": 1, "releases": {"tag": {"status": "scheduled"}}}
            publisher.save_ledger(value, path)
            self.assertEqual(publisher.load_ledger(path), value)


if __name__ == "__main__":
    unittest.main()
