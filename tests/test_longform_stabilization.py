"""Regression tests for long-form pipeline stabilization fixes."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import build_script  # noqa: E402
import generate_video  # noqa: E402
import longform_pipeline  # noqa: E402


class LongformStabilizationTests(unittest.TestCase):
    def test_build_script_imports_cleanly_with_required_entrypoints(self):
        self.assertTrue(callable(getattr(build_script, "make_scenes", None)))
        self.assertTrue(callable(getattr(build_script, "detect_topic_category", None)))

    def test_rolling_footage_history_ttl_expires_old_records_and_scopes_by_channel(self):
        now = 1_800_000_000.0
        old_ts = now - (31 * 86400.0)
        fresh_ts = now - (5 * 86400.0)
        history = [
            {"id": "pexels:expired", "used_at": old_ts, "channel": "digital_nomad"},
            {"id": "pexels:fresh-same", "used_at": fresh_ts, "channel": "digital_nomad"},
            {"id": "pexels:fresh-other", "used_at": fresh_ts, "channel": "astrotobby"},
            {"id": "pexels:fresh-untagged", "used_at": fresh_ts},
        ]
        active = generate_video._active_footage_history(
            history, now=now, channel="digital_nomad", max_age_days=30
        )
        ids = {item["id"] for item in active}
        self.assertNotIn("pexels:expired", ids)
        self.assertNotIn("pexels:fresh-other", ids)
        self.assertIn("pexels:fresh-same", ids)
        self.assertIn("pexels:fresh-untagged", ids)

    def test_fetch_scene_assets_falls_back_to_prior_clips_when_providers_exhausted_within_ttl(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "scene_00_horizontal_oldest.mp4"
            clip.write_bytes(b"mp4data" * 128)
            history = [{
                "id": "pexels:prior-clip",
                "provider": "Pexels",
                "visual_hashes": ["aaaaaaaaaaaaaaaa"],
                "used_at": 1_800_000_000.0,
                "channel": "digital_nomad",
            }]
            script = {
                "channel": "digital_nomad",
                "post": {"slug": "exhaustion-fallback", "title": "Tech", "image_url": ""},
                "scene_prompts": ["EXPLAIN|broll:server rack|fallback:computer"],
            }
            cfg = {"video": {"horizontal": {"w": 1920, "h": 1080}}}
            recover_calls = []

            def fake_recover(index, prompt, w, h, slug, variant, used_clips, used_creators, recent_ids, title, hist):
                recover_calls.append(set(recent_ids))
                # First call (with 30-day blocklist) finds nothing; second call (same-video-only) succeeds
                if "pexels:prior-clip" in recent_ids:
                    return None
                return (str(clip), {"alt": None}, {"id": "pexels:prior-clip", "provider": "Pexels"}, ["bbbbbbbbbbbbbbbb"])

            with (
                patch.dict(os.environ, {"AI_GEMS_LONGFORM_REQUIRE_MOTION": "true"}),
                patch.object(generate_video, "_load_footage_history", return_value=history),
                patch.object(generate_video, "_save_footage_history") as save_mock,
                patch.object(
                    generate_video,
                    "_fetch_scene",
                    side_effect=RuntimeError("Scene 1 has no sufficiently active unique real-world footage"),
                ),
                patch.object(generate_video, "_recover_unique_real_footage", side_effect=fake_recover),
            ):
                assets, sources = generate_video.fetch_scene_assets(script, cfg, "horizontal")

            self.assertEqual(len(recover_calls), 2)
            self.assertIn("pexels:prior-clip", recover_calls[0])
            self.assertNotIn("pexels:prior-clip", recover_calls[1])
            self.assertEqual(assets[0][0], str(clip))
            self.assertEqual(sources[0]["id"], "pexels:prior-clip")
            save_mock.assert_called_once()

    def test_add_coverr_attribution_compacts_many_commons_credits_under_4900_chars(self):
        sources = [{"provider": "coverr", "id": "coverr:1"}]
        for i in range(60):
            sources.append({
                "provider": "Wikimedia Commons Video",
                "license": "by",
                "title": f"Long documentary clip number {i} showing data center hardware and engineers working.webm",
                "creator": f"Creator {(i % 6) + 1}",
                "source_url": f"https://commons.wikimedia.org/wiki/File:Clip_{i:03d}_very_long_filename_example.webm",
                "license_version": "CC BY 4.0",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
            })
        package = {
            "title": "Test Episode",
            "description": ("A detailed documentary overview. " * 40).strip(),
        }
        credited = longform_pipeline.add_coverr_attribution(package, sources)
        desc = credited["description"]
        self.assertLessEqual(len(desc), longform_pipeline.MAX_YOUTUBE_DESCRIPTION_CHARS)
        self.assertIn("Videos by Coverr: https://coverr.co/", desc)
        self.assertIn("Video attribution (CC BY):", desc)
        self.assertIn("Changes: trimmed and converted for this video.", desc)
        # Idempotent on retry
        credited_twice = longform_pipeline.add_coverr_attribution(credited, sources)
        self.assertEqual(credited_twice["description"], desc)


if __name__ == "__main__":
    unittest.main()
