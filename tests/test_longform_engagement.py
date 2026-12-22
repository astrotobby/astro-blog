"""Regression tests for retention-focused long-form narration quality."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import longform_pipeline


class LongformEngagementTests(unittest.TestCase):
    def test_engagement_review_requires_all_dimensions_and_bounded_scores(self):
        response = {
            "hook": 8, "story_arc": 8, "retention": 9, "pacing": 8,
            "specificity": 9, "payoff": 8, "clarity": 9, "overall": 8.5,
            "weaknesses": [],
        }
        with patch.object(
            longform_pipeline, "_generate_text", return_value=json.dumps(response)
        ) as generate:
            result = longform_pipeline.review_narrative_engagement(
                "A concrete opening. The story then develops.", "A sample story",
                "free-model", "system",
            )
        self.assertEqual(result["overall"], 8.5)
        self.assertEqual(result["hook"], 8.0)
        prompt = generate.call_args.args[0]
        self.assertIn("first 1-2 sentences", prompt)
        self.assertIn("meaningful questions", prompt)
        self.assertIn("satisfying ending", prompt)

    def test_engagement_review_rejects_invalid_score(self):
        response = {
            "hook": 11, "story_arc": 8, "retention": 8, "pacing": 8,
            "specificity": 8, "payoff": 8, "clarity": 8, "overall": 8,
            "weaknesses": [],
        }
        with patch.object(
            longform_pipeline, "_generate_text", return_value=json.dumps(response)
        ):
            with self.assertRaisesRegex(RuntimeError, "invalid hook score"):
                longform_pipeline.review_narrative_engagement(
                    "A story.", "A sample story", "free-model", "system"
                )

    def test_editorial_revision_removes_branding_and_preserves_long_form_word_count(self):
        draft = (
            "This story explains a concrete decision and its consequences for the people involved. "
            "Each new detail changes what happens next and makes the stakes easier to understand. "
        ) * 50
        draft += "Welcome to Astro Tobby and DIJITOL NOMAD. "
        with patch.object(
            longform_pipeline, "_generate_text", return_value=draft
        ):
            revised, words = longform_pipeline.improve_narrative_engagement(
                "A short draft.", "A sample story", [{"title": "A source", "summary": "Evidence"}],
                ["The opening needs more tension."], "free-model", "system"
            )
        lowered = revised.casefold()
        for brand in ("astro tobby", "astrosignal", "dijitol nomad", "ai-gems"):
            self.assertNotIn(brand, lowered)
        self.assertGreaterEqual(words, 1100)
        self.assertLessEqual(words, 2000)


    def test_production_visual_manifest_rejects_generic_editorial_templates(self):
        from unittest.mock import patch

        with patch.dict(
            "os.environ", {"AI_GEMS_LONGFORM_REQUIRE_REAL_VISUALS": "true"}
        ), patch.object(
            longform_pipeline.renderer, "_find_visual_duplicate", return_value=None
        ):
            with self.assertRaisesRegex(RuntimeError, "generic editorial template art is forbidden"):
                longform_pipeline.validate_visual_manifest(
                    "digital_nomad",
                    "unbranded-visual-test",
                    1,
                    [{
                        "id": "original-template-visual",
                        "provider": "Original editorial artwork",
                        "visual_hashes": ["1234567890abcdef"],
                    }],
                )

    def test_production_visual_manifest_accepts_local_generated_realistic_scene_assets(self):
        from unittest.mock import patch

        with patch.dict(
            "os.environ", {"AI_GEMS_LONGFORM_REQUIRE_REAL_VISUALS": "true"}
        ), patch.object(
            longform_pipeline.renderer, "_find_visual_duplicate", return_value=None
        ):
            result = longform_pipeline.validate_visual_manifest(
                "digital_nomad",
                "local-image-test",
                1,
                [{
                    "id": "sd.cpp:unique-scene",
                    "provider": "sd.cpp-local",
                    "visual_hashes": ["abcdef1234567890"],
                }],
            )
        self.assertEqual(result["asset_count"], 1)
        self.assertEqual(result["policy"], "global-zero-reuse")


if __name__ == "__main__":
    unittest.main()
