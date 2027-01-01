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
        self.assertIn("first 15 seconds", prompt)
        self.assertIn("curiosity", prompt)
        self.assertIn("90 seconds", prompt)
        self.assertIn("meaningful questions", prompt)
        self.assertIn("satisfying ending", prompt)
        self.assertIn("hashtags are forbidden", prompt.lower())

    def test_long_engagement_review_preserves_hook_and_payoff_within_prompt_budget(self):
        response = {
            "hook": 8, "story_arc": 8, "retention": 8, "pacing": 8,
            "specificity": 8, "payoff": 8, "clarity": 8, "overall": 8,
            "weaknesses": [],
        }
        narration = (
            "OPENING_HOOK_SUPPORTED_CONSEQUENCE. "
            + ("middle story detail and supporting context. " * 260)
            + "ENDING_PAYOFF_NEXT_VERIFIABLE_STEP."
        )
        with patch.object(
            longform_pipeline, "_generate_text", return_value=json.dumps(response)
        ) as generate:
            longform_pipeline.review_narrative_engagement(
                narration, "A long source-grounded story", "free-model", "system",
            )
        prompt = generate.call_args.args[0]
        self.assertIn("OPENING_HOOK_SUPPORTED_CONSEQUENCE", prompt)
        self.assertIn("ENDING_PAYOFF_NEXT_VERIFIABLE_STEP", prompt)
        self.assertIn("Middle section omitted for reviewer prompt budget", prompt)
        self.assertLess(len(prompt), 12000)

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

    def test_editorial_revision_removes_branding_and_stays_within_long_form_word_bounds(self):
        draft = (
            "This story explains a concrete decision and its consequences for the people involved. "
            "Each new detail changes what happens next and makes the stakes easier to understand. "
        ) * 60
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
        self.assertIn("short conversational sentences", prompt)
        self.assertIn("one coherent storyline", prompt)
        self.assertIn("smooth spoken transitions", prompt)
        lowered = revised.casefold()
        for brand in ("astro tobby", "astrosignal", "dijitol nomad", "ai-gems"):
            self.assertNotIn(brand, lowered)
        self.assertGreaterEqual(words, longform_pipeline.MIN_LONGFORM_WORDS)
        self.assertLessEqual(words, longform_pipeline.MAX_LONGFORM_WORDS)


    def test_under_length_manus_revision_gets_one_evidence_grounded_repair(self):
        import types

        initial_short = " ".join(["fact"] * 987)
        repaired = " ".join(["fact"] * 1650)
        class FakePool:
            def __init__(self):
                self.calls = []
            def _eligible_accounts(self):
                return [types.SimpleNamespace(account_number=1, label="account-1")]
            def _run_task(self, account_number, task_key, title, prompt, schema):
                self.calls.append((account_number, task_key, title, prompt, schema))
                if len(self.calls) == 1:
                    return {"narration": initial_short}
                return {
                    "narration": repaired,
                    "evidence_sufficient": True,
                    "reason": "Three supplied publisher reports support the expanded script.",
                }

        pool = FakePool()
        review = {
            "hook": 8.0, "story_arc": 6.0, "retention": 6.5, "pacing": 6.0,
            "specificity": 8.0, "payoff": 6.0, "clarity": 8.0, "overall": 6.8,
            "weaknesses": ["The middle repeats the opening point."],
        }
        lead = {"title": "A verified story", "url": "https://publisher.example/story"}
        sources = [{
            "publisher": "Publisher One",
            "title": "A verified report",
            "url": "https://publisher.example/story",
            "article_text": "The report confirms the event and the implementation timeline. " * 80,
        }]

        result = longform_pipeline.revise_narrative_with_manus(
            pool, "astrotobby", lead, sources, " ".join(["draft"] * 1750),
            review, 1,
        )

        self.assertEqual(len(pool.calls), 2)
        self.assertIn(":length-repair:v1", pool.calls[1][1])
        self.assertIn("evidence_sufficient", pool.calls[1][4]["required"])
        self.assertGreaterEqual(longform_pipeline.narration_word_count(result), longform_pipeline.MIN_LONGFORM_WORDS)
        self.assertLessEqual(longform_pipeline.narration_word_count(result), 2200)

    def test_under_length_manus_revision_rejects_topic_when_evidence_is_insufficient(self):
        import types

        class FakePool:
            def __init__(self):
                self.calls = []
            def _eligible_accounts(self):
                return [types.SimpleNamespace(account_number=1, label="account-1")]
            def _run_task(self, account_number, task_key, title, prompt, schema):
                self.calls.append(task_key)
                if len(self.calls) == 1:
                    return {"narration": " ".join(["draft"] * 987)}
                return {
                    "narration": "",
                    "evidence_sufficient": False,
                    "reason": "The source bundle contains too few distinct details.",
                }

        pool = FakePool()
        with self.assertRaisesRegex(longform_pipeline.manus_pool.ManusQualityError, "candidate rejected"):
            longform_pipeline.revise_narrative_with_manus(
                pool,
                "astrotobby",
                {"title": "A thin story", "url": "https://publisher.example/story"},
                [{"publisher": "One source", "title": "Story", "url": "https://publisher.example/story", "summary": "One fact."}],
                " ".join(["draft"] * 1750),
                {"weaknesses": []},
                1,
            )
        self.assertEqual(len(pool.calls), 2)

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
        revision_one = " ".join(["improved"] * 1600)
        revision_two = " ".join(["stronger"] * 1580)
        revision_three = " ".join(["clearer"] * 1560)
        revision_four = " ".join(["sharper"] * 1540)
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
        values = {"GEMINI_API_KEY": "test-key", "ALLOW_GEMINI_API": "true", "GEMINI_MODEL": "gemini-3.5-flash-lite", "LONGFORM_MODEL": "test-model"}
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
        self.assertEqual(package["word_count"], 1540)

    def test_pacing_only_later_revision_uses_targeted_conversational_rewrite(self):
        generated = "spoken " * 1500
        review = {
            "hook": 8.0, "story_arc": 8.0, "retention": 8.0,
            "pacing": 6.5, "specificity": 8.0, "payoff": 8.0,
            "clarity": 8.0, "overall": 7.5,
            "weaknesses": [
                "Pacing suffers from dense, academic phrasing that slows the game recap.",
                "The transition to broader strategy feels abrupt and like a corporate press release.",
            ],
        }
        sources = [{
            "title": "Primary report",
            "publisher": "Example Publisher",
            "article_text": "Verified reporting about the event and its concrete consequences.",
        }]
        with patch.object(
            longform_pipeline, "_generate_text", return_value=generated
        ) as generate:
            longform_pipeline.improve_narrative_engagement(
                "The previous narration used dense academic phrasing.",
                "A verified game recap",
                sources,
                review["weaknesses"],
                "free-model",
                "Use only verified evidence.",
                review=review,
                revision=3,
            )
        prompt = generate.call_args.args[0]
        self.assertIn("PACING-FOCUSED REWRITE", prompt)
        self.assertNotIn("STRUCTURAL REBUILD REQUIRED", prompt)
        self.assertIn("short conversational sentences", prompt)
        self.assertIn("one coherent storyline", prompt)
        self.assertIn("smooth", prompt)
        self.assertIn("academic phrasing", prompt)
        self.assertIn("press-release", prompt)
        self.assertEqual(longform_pipeline.ENGAGEMENT_PASS_SCORE, 7.5)
        self.assertEqual(longform_pipeline.ENGAGEMENT_MAX_REVISIONS, 5)

    def test_engagement_thresholds_remain_unchanged(self):
        self.assertEqual(longform_pipeline.ENGAGEMENT_PASS_SCORE, 7.5)
        self.assertEqual(
            longform_pipeline.ENGAGEMENT_DIMENSIONS,
            ("hook", "story_arc", "retention", "pacing", "specificity", "payoff", "clarity"),
        )
        prompt_holder = {}

        def capture(prompt, system, model, validator=None, **kwargs):
            prompt_holder["prompt"] = prompt
            return json.dumps({
                "hook": 8, "story_arc": 8, "retention": 8, "pacing": 8,
                "specificity": 8, "payoff": 8, "clarity": 8, "overall": 8,
                "weaknesses": [],
            })

        with patch.object(longform_pipeline, "_generate_text", side_effect=capture):
            longform_pipeline.review_narrative_engagement(
                "A concrete opening. The story then develops.",
                "A sample story",
                "free-model",
                "system",
            )
        self.assertIn("at least 7.5 overall and at least 7.0 in every individual dimension", prompt_holder["prompt"])
        self.assertIn("academic or corporate phrasing", prompt_holder["prompt"])


if __name__ == "__main__":
    unittest.main()
