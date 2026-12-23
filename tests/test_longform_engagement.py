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

    def test_editorial_revision_removes_branding_and_stays_within_short_form_word_bounds(self):
        draft = (
            "This story explains a concrete decision and its consequences for the people involved. "
            "Each new detail changes what happens next and makes the stakes easier to understand. "
        ) * 37
        draft += "Welcome to Astro Tobby and DIJITOL NOMAD. "
        with patch.object(
            longform_pipeline, "_generate_text", return_value=draft
        ) as generate:
            revised, words = longform_pipeline.improve_narrative_engagement(
                "A short draft.", "A sample story", [{"title": "A source", "summary": "Evidence"}],
                ["The opening needs more tension.", "pacing scored 6.0/10; raise this dimension to at least 7/10."],
                "free-model", "system"
            )
        prompt = generate.call_args.args[0]
        self.assertIn("Do not stack rhetorical-question openings", prompt)
        self.assertIn("pacing scored 6.0/10", prompt)
        lowered = revised.casefold()
        for brand in ("astro tobby", "astrosignal", "dijitol nomad", "ai-gems"):
            self.assertNotIn(brand, lowered)
        self.assertGreaterEqual(words, longform_pipeline.MIN_LONGFORM_WORDS)
        self.assertLessEqual(words, longform_pipeline.MAX_LONGFORM_WORDS)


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

    def test_production_visual_manifest_rejects_generated_still_scene_assets(self):
        with patch.dict(
            "os.environ",
            {
                "AI_GEMS_LONGFORM_REQUIRE_REAL_VISUALS": "true",
                "AI_GEMS_LONGFORM_REQUIRE_MOTION": "true",
            },
        ), patch.object(
            longform_pipeline.renderer, "_find_visual_duplicate", return_value=None
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "Motion-quality gate: every scene must be unique real moving stock footage; AI-generated scenes, static images and motion-graphic substitutes are forbidden",
            ):
                longform_pipeline.validate_visual_manifest(
                    "digital_nomad",
                    "local-image-test",
                    1,
                    [{
                        "id": "sd.cpp:unique-scene",
                        "provider": "sd.cpp-local",
                        "media_type": "image",
                        "motion_score": 0.0,
                        "visual_hashes": ["abcdef1234567890"],
                    }],
                )


    def test_create_package_retries_engagement_revision_until_quality_gate_passes(self):
        initial_narration = " ".join(["initial"] * 1300)
        revision_one = " ".join(["improved"] * 1260)
        revision_two = " ".join(["stronger"] * 1240)
        revision_three = " ".join(["clearer"] * 1230)
        revision_four = " ".join(["sharper"] * 1220)
        initial_response = json.dumps({
            "title": "A verified technology story",
            "description": "A concise viewer-focused report.",
            "tags": ["technology", "AI", "analysis"],
            "narration": initial_narration,
        })
        weak_review = {
            "hook": 8.0, "story_arc": 6.0, "retention": 6.5,
            "pacing": 6.0, "specificity": 8.0, "payoff": 6.0,
            "clarity": 8.0, "overall": 6.0,
            "weaknesses": ["The middle sections drift away from the central story."],
        }
        passing_review = {
            "hook": 8.0, "story_arc": 8.0, "retention": 8.0,
            "pacing": 8.0, "specificity": 8.0, "payoff": 8.0,
            "clarity": 8.0, "overall": 8.0, "weaknesses": [],
        }
        source = {
            "publisher": "Example Publisher",
            "published_at": "2026-12-20T00:00:00Z",
            "title": "A sourced technology report",
            "url": "https://news.example/story",
            "article_text": "Verified details about the event and its consequences. " * 20,
            "summary": "A corroborating source summary.",
        }
        values = {"GEMINI_API_KEY": "test-key", "LONGFORM_MODEL": "test-model"}
        with patch.object(longform_pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(longform_pipeline, "_generate_text", return_value=initial_response):
                with patch.object(
                    longform_pipeline, "review_narrative_engagement",
                    side_effect=[weak_review, weak_review, weak_review, weak_review, passing_review],
                ) as review:
                    with patch.object(
                        longform_pipeline, "improve_narrative_engagement",
                        side_effect=[
                            (revision_one, len(revision_one.split())),
                            (revision_two, len(revision_two.split())),
                            (revision_three, len(revision_three.split())),
                            (revision_four, len(revision_four.split())),
                        ],
                    ) as improve:
                        package = longform_pipeline.create_package(
                            "digital_nomad",
                            {"title": "A verified lead story", "url": "https://news.example/lead"},
                            [source],
                        )

        self.assertEqual(review.call_count, 5)
        self.assertEqual(improve.call_count, 4)
        self.assertEqual(package["narration"], revision_four)
        self.assertEqual(package["word_count"], 1220)


if __name__ == "__main__":
    unittest.main()
