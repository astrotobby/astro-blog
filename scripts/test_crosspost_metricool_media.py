"""Tests for stable public TikTok media URLs consumed by Metricool."""
import hashlib
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import crosspost  # noqa: E402


class TikTokMetricoolMediaTests(unittest.TestCase):
    def test_hosts_vertical_asset_with_digest_versioned_release(self):
        with TemporaryDirectory() as temporary_dir:
            video = Path(temporary_dir) / "video_9x16.mp4"
            payload = b"verified vertical video bytes"
            video.write_bytes(payload)
            expected_digest = hashlib.sha256(payload).hexdigest()
            render = {"videos": {"vertical": str(video), "horizontal": "unused.mp4"}}
            post = {"slug": "how-to-build-ai-content-automation-workflow-2026"}

            with patch.object(
                crosspost.platforms,
                "_host_public_url",
                return_value="https://github.com/astrotobby/astro-blog/releases/download/vid-test/video_9x16.mp4",
            ) as host:
                result = crosspost._ensure_tiktok_metricool_media(render, post)

            self.assertTrue(result["ok"])
            self.assertEqual(result["sha256"], expected_digest)
            self.assertEqual(result["host"], "github_release")
            self.assertEqual(result["asset_name"], "video_9x16.mp4")
            self.assertEqual(
                host.call_args.args[0],
                str(video),
            )
            release_slug = host.call_args.args[1]
            self.assertTrue(release_slug.endswith(expected_digest[:12]))
            self.assertLessEqual(len(release_slug), 60)

    def test_reuses_matching_prior_asset_without_reuploading(self):
        with TemporaryDirectory() as temporary_dir:
            video = Path(temporary_dir) / "video_9x16.mp4"
            payload = b"same render"
            video.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            prior = {
                "tiktok_media": {
                    "ok": True,
                    "url": "https://example.test/immutable-video.mp4",
                    "sha256": digest,
                    "host": "github_release",
                }
            }
            with patch.object(crosspost.platforms, "_host_public_url") as host:
                result = crosspost._ensure_tiktok_metricool_media(
                    {"videos": {"vertical": str(video)}},
                    {"slug": "same-story"},
                    prior_results=prior,
                )
            self.assertEqual(result, prior["tiktok_media"])
            host.assert_not_called()

    def test_changed_video_bytes_create_a_new_versioned_release(self):
        with TemporaryDirectory() as temporary_dir:
            video = Path(temporary_dir) / "video_9x16.mp4"
            video.write_bytes(b"newly rendered bytes")
            prior = {
                "tiktok_media": {
                    "ok": True,
                    "url": "https://example.test/old.mp4",
                    "sha256": hashlib.sha256(b"old render").hexdigest(),
                }
            }
            with patch.object(
                crosspost.platforms,
                "_host_public_url",
                return_value="https://example.test/new.mp4",
            ) as host:
                result = crosspost._ensure_tiktok_metricool_media(
                    {"videos": {"vertical": str(video)}},
                    {"slug": "same-story"},
                    prior_results=prior,
                )
            self.assertEqual(result["url"], "https://example.test/new.mp4")
            self.assertNotEqual(result["sha256"], prior["tiktok_media"]["sha256"])
            self.assertNotEqual(host.call_args.args[1], "same-story")

    def test_missing_video_returns_blocker_without_hosting(self):
        with patch.object(crosspost.platforms, "_host_public_url") as host:
            result = crosspost._ensure_tiktok_metricool_media(
                {"videos": {}},
                {"slug": "missing-video"},
            )
        self.assertFalse(result["ok"])
        self.assertIn("no vertical video", result["error"])
        host.assert_not_called()

    def test_horizontal_only_render_is_rejected_for_tiktok(self):
        with TemporaryDirectory() as temporary_dir:
            horizontal = Path(temporary_dir) / "video_16x9.mp4"
            horizontal.write_bytes(b"horizontal video bytes")
            with patch.object(crosspost.platforms, "_host_public_url") as host:
                result = crosspost._ensure_tiktok_metricool_media(
                    {"videos": {"horizontal": str(horizontal)}},
                    {"slug": "horizontal-only"},
                )
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "render has no vertical video")
        host.assert_not_called()

    def test_dry_run_never_creates_public_release(self):
        with patch.object(crosspost.platforms, "_host_public_url") as host:
            result = crosspost._ensure_tiktok_metricool_media(
                {"videos": {"vertical": "video_9x16.mp4"}},
                {"slug": "dry-run"},
                dry_run=True,
            )
        self.assertIsNone(result)
        host.assert_not_called()


if __name__ == "__main__":
    unittest.main()
