"""Regression tests for bounded long-form narration length repair."""
import unittest
from unittest.mock import patch

import longform_pipeline


def narration_with_words(count: int) -> str:
    return " ".join(f"fact{index}" for index in range(count))


class LongformNarrativeRepairTests(unittest.TestCase):
    def setUp(self):
        self.sources = [{
            "title": "Verified reporting",
            "publisher": "Example News",
            "article_text": "A verified event occurred. The source describes its timeline and consequences.",
            "url": "https://example.test/report",
        }]

    def test_second_source_grounded_repair_can_recover_a_near_minimum_candidate(self):
        first_edit = narration_with_words(1400)
        first_repair = narration_with_words(1468)
        accepted_repair = narration_with_words(1600)
        with (
            patch.object(
                longform_pipeline, "_generate_text",
                side_effect=[first_edit, first_repair, accepted_repair],
            ) as generate,
            patch.object(longform_pipeline, "env", return_value=""),
        ):
            narration, count = longform_pipeline.improve_narrative_engagement(
                "previous narration",
                "A verified story",
                self.sources,
                ["Improve the progression"],
                "test-model",
                "test-system",
            )

        self.assertEqual(count, 1600)
        self.assertEqual(longform_pipeline.narration_word_count(narration), 1600)
        self.assertEqual(generate.call_count, 3)
        self.assertIn("SECOND ATTEMPT", generate.call_args_list[2].args[0])
        self.assertIn("CURRENT CANDIDATE (1468 words)", generate.call_args_list[2].args[0])

    def test_near_minimum_repair_gets_a_source_grounded_continuation(self):
        with (
            patch.object(
                longform_pipeline, "_generate_text",
                side_effect=[
                    narration_with_words(1400),
                    narration_with_words(1468),
                    narration_with_words(1499),
                    narration_with_words(120),
                ],
            ) as generate,
            patch.object(longform_pipeline, "env", return_value=""),
        ):
            narration, count = longform_pipeline.improve_narrative_engagement(
                "previous narration",
                "A verified story",
                self.sources,
                ["Improve the progression"],
                "test-model",
                "test-system",
            )

        self.assertEqual(count, 1619)
        self.assertEqual(longform_pipeline.narration_word_count(narration), 1619)
        self.assertEqual(generate.call_count, 4)
        self.assertIn("Return only the additional spoken narration", generate.call_args_list[3].args[0])
        self.assertIn("VERIFIED SOURCE BUNDLE", generate.call_args_list[3].args[0])

    def test_short_continuation_does_not_lower_the_hard_word_count_gate(self):
        with (
            patch.object(
                longform_pipeline, "_generate_text",
                side_effect=[
                    narration_with_words(1400),
                    narration_with_words(1468),
                    narration_with_words(1499),
                    "",
                    "",
                ],
            ),
            patch.object(longform_pipeline, "env", return_value=""),
        ):
            with self.assertRaisesRegex(RuntimeError, "repair chain produced 1499 words"):
                longform_pipeline.improve_narrative_engagement(
                    "previous narration",
                    "A verified story",
                    self.sources,
                    [],
                    "test-model",
                    "test-system",
                )

    def test_later_shorter_repair_does_not_discard_the_best_near_minimum_candidate(self):
        with (
            patch.object(
                longform_pipeline, "env",
                side_effect=lambda name, default=None: (
                    "auto:longform" if name == "FREELLMAPI_REPAIR_MODELS" else default
                ),
            ),
            patch.object(
                longform_pipeline, "_generate_with_freellmapi",
                side_effect=[
                    narration_with_words(1484),
                    narration_with_words(1405),
                    narration_with_words(1405),
                ],
            ) as free_provider,
            patch.object(
                longform_pipeline, "_generate_text",
                side_effect=[
                    narration_with_words(1400),
                    narration_with_words(1405),
                    narration_with_words(1405),
                    narration_with_words(56),
                ],
            ) as generate,
        ):
            narration, count = longform_pipeline.improve_narrative_engagement(
                narration_with_words(1591),
                "PlayStation Privacy Policy: 3 Ways AI Uses Your Data",
                self.sources,
                ["Improve pacing and clarity"],
                "test-model",
                "test-system",
            )

        self.assertEqual(
            [call.kwargs["model_override"] for call in free_provider.call_args_list],
            list(longform_pipeline.DEFAULT_LONGFORM_REPAIR_MODELS),
        )
        self.assertGreaterEqual(count, longform_pipeline.MIN_LONGFORM_WORDS)
        self.assertLessEqual(count, longform_pipeline.MAX_LONGFORM_WORDS)
        self.assertEqual(count, 1540)
        self.assertEqual(longform_pipeline.narration_word_count(narration), 1540)
        self.assertIn("CURRENT CANDIDATE (1484 words)", generate.call_args_list[2].args[0])
        self.assertIn("CURRENT COMPLETE NARRATION (1484 words)", generate.call_args_list[3].args[0])
        self.assertNotIn("CURRENT COMPLETE NARRATION (1405 words)", generate.call_args_list[3].args[0])

    def test_undersized_continuation_is_retried_from_the_combined_candidate(self):
        with (
            patch.object(
                longform_pipeline, "_generate_text",
                side_effect=[
                    narration_with_words(1400),
                    narration_with_words(1468),
                    narration_with_words(1461),
                    narration_with_words(20),
                    narration_with_words(80),
                ],
            ) as generate,
            patch.object(longform_pipeline, "env", return_value=""),
        ):
            narration, count = longform_pipeline.improve_narrative_engagement(
                "previous narration",
                "A verified story",
                self.sources,
                ["Improve the progression"],
                "test-model",
                "test-system",
            )

        self.assertEqual(generate.call_count, 5)
        self.assertEqual(count, 1568)
        self.assertEqual(longform_pipeline.narration_word_count(narration), 1568)
        self.assertIn("continuation", generate.call_args_list[4].args[0].lower())
        self.assertIn("CURRENT COMPLETE NARRATION (1488 words)", generate.call_args_list[4].args[0])


if __name__ == "__main__":
    unittest.main()
