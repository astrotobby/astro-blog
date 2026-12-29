"""Regression tests for permanent long-form source releases."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import create_longform_social_release as source_release  # noqa: E402


class PermanentLongformSourceReleaseTests(unittest.TestCase):
    def test_small_source_is_one_release_asset(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "video_16x9.mp4"
            video.write_bytes(b"small-render")
            assets = source_release.prepare_source_assets(video, root / "chunks", chunk_bytes=100)
            self.assertEqual(assets, [video])

    def test_large_source_is_split_without_losing_any_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "video_16x9.mp4"
            original = bytes(range(256)) * 5
            video.write_bytes(original)
            assets = source_release.prepare_source_assets(video, root / "chunks", chunk_bytes=333)
            self.assertEqual(
                [item.name for item in assets],
                ["video_16x9.mp4.part0001", "video_16x9.mp4.part0002",
                 "video_16x9.mp4.part0003", "video_16x9.mp4.part0004"],
            )
            self.assertEqual(b"".join(item.read_bytes() for item in assets), original)
            self.assertEqual(sum(item.stat().st_size for item in assets), len(original))

    def test_source_manifest_binds_job_channel_video_and_checksum(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "video_16x9.mp4"
            video.write_bytes(b"verified-mp4-payload")
            job = {
                "video_id": "video123",
                "url": "https://youtu.be/video123",
                "title": "Fallback title",
                "package": {"title": "The final published title"},
                "published_verified_at": "2026-12-25T12:00:00Z",
            }
            with patch.object(source_release.lp, "CHANNELS", {"astrotobby": {"title": "Astro Tobby"}}):
                manifest = source_release.build_source_manifest(
                    "20261225_astrotobby_1000", "astrotobby", job, video, [video]
                )
            self.assertEqual(manifest["schema_version"], 1)
            self.assertEqual(manifest["job_id"], "20261225_astrotobby_1000")
            self.assertEqual(manifest["channel"], "astrotobby")
            self.assertEqual(manifest["video_id"], "video123")
            self.assertEqual(manifest["source_size_bytes"], len(b"verified-mp4-payload"))
            self.assertEqual(manifest["source_sha256"], source_release.sha256_file(video))
            self.assertEqual(json.loads(json.dumps(manifest))["asset_files"], ["video_16x9.mp4"])

    def test_completed_handoff_can_resolve_the_active_job_after_the_slot_time(self):
        ledger = {
            "_active_job_id": "20261229_digital_nomad_1200",
            "jobs": {
                "20261229_digital_nomad_1200": {
                    "status": "scheduled",
                    "video_id": "abc123",
                    "channel": "digital_nomad",
                }
            },
        }
        with patch.dict("os.environ", {
            "CHANNEL": "digital_nomad",
            "SLOT": "12:00",
            "TARGET_DATE": "2026-12-29",
            "GH_TOKEN": "token",
        }, clear=False), patch.object(source_release.lp, "load_ledger", return_value=ledger), \
             patch.object(source_release.lp, "CHANNELS", {"digital_nomad": {"slots": ["12:00"], "title": "DIJITOL NOMAD"}}), \
             patch.object(source_release, "_run", return_value=type("R", (), {"returncode": 1, "stderr": "", "stdout": ""})()), \
             patch.object(source_release, "OUT", Path("/tmp/missing-longform-out")):
            # The original MP4 is absent, so the handoff skips instead of raising
            # "Publication slot is not in the future" after a long render.
            self.assertEqual(source_release.main(), 0)

    def test_sha256_changes_when_source_bytes_change(self):
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "video.mp4"
            video.write_bytes(b"first")
            first = source_release.sha256_file(video)
            video.write_bytes(b"second")
            self.assertNotEqual(first, source_release.sha256_file(video))


if __name__ == "__main__":
    unittest.main()
