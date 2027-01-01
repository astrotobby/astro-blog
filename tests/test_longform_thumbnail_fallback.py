"""Regression tests for safe long-form thumbnail frame selection."""
from __future__ import annotations

import hashlib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import longform_pipeline


class LongformThumbnailFallbackTests(unittest.TestCase):
    def test_candidate_times_are_deterministic_and_keep_original_seeded_frame_first(self):
        duration = 823.53
        seed = int(hashlib.sha256(b"astrotobby:20261202_astrotobby_1000").hexdigest()[:8], 16)
        original_fraction = 0.18 + (seed % 6000) / 10000
        expected_first = max(0.5, min(duration - 0.5, duration * original_fraction))

        first = longform_pipeline._thumbnail_candidate_timestamps(duration, seed)
        second = longform_pipeline._thumbnail_candidate_timestamps(duration, seed)

        self.assertEqual(first, second)
        self.assertEqual(len(first), 8)
        self.assertAlmostEqual(first[0], expected_first)
        self.assertEqual(len({round(value, 3) for value in first}), len(first))
        self.assertTrue(all(0.5 <= value <= duration - 0.5 for value in first))

    def test_duplicate_candidate_is_skipped_and_next_unique_frame_is_selected(self):
        rendered = []

        def render_candidate(timestamp):
            rendered.append(timestamp)
            return f"frame-{timestamp}", f"thumb-{timestamp}"

        with patch.object(
            longform_pipeline.renderer, "_visual_hashes",
            side_effect=[["duplicate-hash"], ["unique-hash"]],
        ), patch.object(
            longform_pipeline.renderer, "_find_visual_duplicate",
            side_effect=[{"id": "thumbnail:previous"}, None],
        ):
            selected = longform_pipeline._select_unique_thumbnail_candidate(
                [214.61, 305.20, 395.79],
                render_candidate,
                [{"id": "thumbnail:previous"}],
            )

        self.assertEqual(selected, (305.20, "frame-305.2", "thumb-305.2", ["unique-hash"]))
        self.assertEqual(rendered, [214.61, 305.20])

    def test_all_duplicate_candidates_fail_closed_without_accepting_any(self):
        rendered = []

        def render_candidate(timestamp):
            rendered.append(timestamp)
            return f"frame-{timestamp}", f"thumb-{timestamp}"

        with patch.object(
            longform_pipeline.renderer, "_visual_hashes",
            return_value=["duplicate-hash"],
        ), patch.object(
            longform_pipeline.renderer, "_find_visual_duplicate",
            return_value={"id": "thumbnail:previous"},
        ):
            with self.assertRaisesRegex(RuntimeError, "refusing upload.*thumbnail:previous"):
                longform_pipeline._select_unique_thumbnail_candidate(
                    [100.0, 200.0],
                    render_candidate,
                    [{"id": "thumbnail:previous"}],
                )

        self.assertEqual(rendered, [100.0, 200.0])


    def test_spoken_copy_is_scrubbed_of_channel_and_project_brand_names(self):
        source = (
            "Welcome to Astro Tobby and DIJITOL NOMAD. "
            "Astrosignal and AI-GEMS bring you today's technology briefing."
        )
        cleaned = longform_pipeline.strip_video_brand_names(source)
        lowered = cleaned.casefold()
        for brand in ("astro tobby", "astrosignal", "dijitol nomad", "ai-gems"):
            self.assertNotIn(brand, lowered)
        self.assertIn("today's technology briefing", lowered)

    def test_thumbnail_title_removes_channel_names_and_project_branding(self):
        title = "Astro Tobby: AI-GEMS and Astrosignal reveal new tools"
        display = longform_pipeline._thumbnail_display_title(title)
        lowered = display.casefold()
        for brand in ("astro tobby", "astrosignal", "ai-gems", "dijitol nomad"):
            self.assertNotIn(brand, lowered)
        self.assertIn("REVEAL", display)
        self.assertGreaterEqual(len(display.split()), 2)
        self.assertLessEqual(len(display.split()), 4)


if __name__ == "__main__":
    unittest.main()
