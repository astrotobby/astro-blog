"""Regression tests for evidence depth and topic-matched long-form research."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import longform_pipeline


class LongformResearchQualityTests(unittest.TestCase):
    def test_rss_teasers_cannot_qualify_as_full_text_research(self):
        sources = [
            {
                "publisher": "Publisher One",
                "url": "https://one.example/story",
                "article_text": "Short headline teaser.",
                "summary": "This RSS summary is deliberately long. " * 250,
            },
            {
                "publisher": "Publisher Two",
                "url": "https://two.example/story",
                "article_text": "Another tiny teaser.",
                "summary": "Another long RSS-only summary. " * 250,
            },
        ]
        self.assertFalse(longform_pipeline._has_sufficient_longform_evidence(sources))

    def test_two_substantial_independent_full_text_reports_pass(self):
        sources = [
            {
                "publisher": "Publisher One",
                "url": "https://one.example/story",
                "article_text": "Verified reporting detail. " * 115,
            },
            {
                "publisher": "Publisher Two",
                "url": "https://two.example/story",
                "article_text": "Independent verified reporting detail. " * 115,
            },
        ]
        self.assertTrue(longform_pipeline._has_sufficient_longform_evidence(sources))

    def test_multiple_urls_from_one_publisher_do_not_count_as_independent(self):
        sources = [
            {
                "publisher": "Same Publisher",
                "url": "https://same.example/story-one",
                "article_text": "Full report detail. " * 180,
            },
            {
                "publisher": "Same Publisher",
                "url": "https://same.example/story-two",
                "article_text": "A second page from the same publisher. " * 180,
            },
        ]
        self.assertFalse(longform_pipeline._has_sufficient_longform_evidence(sources))

    def test_generic_category_overlap_is_not_cross_report_corroboration(self):
        lead = "Wilderness Songs by Justin Anderson review guide to the music of nature"
        unrelated = "Apple Music teases Jay Z Super Bowl halftime show"
        related = "Justin Anderson explains the Wilderness Songs music project"
        self.assertFalse(longform_pipeline._is_strong_topic_match(lead, unrelated))
        self.assertTrue(longform_pipeline._is_strong_topic_match(lead, related))


if __name__ == "__main__":
    unittest.main()
