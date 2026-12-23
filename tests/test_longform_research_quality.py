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

    @staticmethod
    def _substantive_report(publisher):
        details = [
            "The public filing identifies the decision and its effective date.",
            "An official response explains the sequence and the responsible department.",
            "The report compares the original announcement with the final published record.",
            "A named spokesperson describes the practical impact on affected groups.",
            "The regulator lists the next review date and the documents required.",
            "Independent records confirm the figures and the timeline in the report.",
            "The published notice details the organizations responsible for implementation.",
            "The article distinguishes confirmed facts from unresolved questions.",
            "A separate statement records the response from the affected organization.",
            "The evidence explains how the decision changes the process for customers.",
        ]
        return " ".join(
            f"{publisher} report item {index}: {details[(index - 1) % len(details)]} "
            f"The source attributes this detail to record number {index} and provides "
            f"additional context for the reader."
            for index in range(1, 36)
        )

    def test_three_substantial_independent_full_text_reports_pass(self):
        sources = [
            {
                "publisher": "Publisher One",
                "url": "https://one.example/story",
                "article_text": self._substantive_report("Publisher One"),
            },
            {
                "publisher": "Publisher Two",
                "url": "https://two.example/story",
                "article_text": self._substantive_report("Publisher Two"),
            },
            {
                "publisher": "Publisher Three",
                "url": "https://three.example/story",
                "article_text": self._substantive_report("Publisher Three"),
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


    def test_publisher_page_title_exposes_redirect_mismatch(self):
        html = (
            '<html><head><meta property="og:title" content="Clint Eastwood dies at 96">'
            '<title>Clint Eastwood dies at 96 - Example Publisher</title></head>'
            '<body><h1>Clint Eastwood dies at 96</h1>'
            '<p>The report discusses his film career and public legacy in detail.</p></body></html>'
        )
        page_title = longform_pipeline._publisher_page_title(html)
        self.assertEqual(page_title, "Clint Eastwood dies at 96")
        self.assertFalse(
            longform_pipeline._publisher_page_title_matches_source(
                "12 International Series to Binge-Watch Over the Holidays",
                page_title,
            )
        )
        self.assertTrue(
            longform_pipeline._publisher_page_title_matches_source(
                "12 International Series to Binge-Watch Over the Holidays",
                "12 International Series to Binge-Watch Over the Holidays | The Hollywood Reporter",
            )
        )

    def test_mismatched_publisher_page_is_discarded_before_fulltext_counting(self):
        class FakeResponse:
            url = "https://example.com/clint-eastwood-dies"
            status_code = 200
            ok = True
            headers = {"content-type": "text/html; charset=utf-8"}
            text = (
                '<html><head><meta property="og:title" content="Clint Eastwood dies at 96"></head>'
                '<body><h1>Clint Eastwood dies at 96</h1>'
                + "<p>Clint Eastwood film career and Hollywood legacy. </p>" * 220
                + "</body></html>"
            )
            def raise_for_status(self):
                return None

        from unittest.mock import patch
        item = {
            "title": "12 International Series to Binge-Watch Over the Holidays",
            "url": "https://example.com/12-international-series-holiday-list",
            "publisher": "Example Publisher",
            "summary": "A guide to twelve international streaming series.",
        }
        with patch.object(longform_pipeline.requests, "get", return_value=FakeResponse()):
            row = longform_pipeline.enrich(item)
        self.assertFalse(row["article_title_match"])
        self.assertEqual(row["article_text"], "")
        self.assertFalse(longform_pipeline._is_substantive_article_text(row["article_text"]))

    def test_publisher_page_without_own_title_is_rejected_closed(self):
        html = (
            "<html><head><meta name='description' content='An unrelated long article'></head>"
            "<body><p>" + ("Long publisher report with detailed background and context. " * 80) +
            "</p></body></html>"
        )
        self.assertEqual(longform_pipeline._publisher_page_title(html), "")
        self.assertFalse(
            longform_pipeline._publisher_page_title_matches_source(
                "12 International Series to Binge-Watch Over the Holidays", ""
            )
        )

    def test_unrelated_long_article_with_one_incidental_topic_word_is_not_corroboration(self):
        lead = "12 International Series to Binge-Watch Over the Holidays"
        unrelated = {
            "title": "Clint Eastwood dies at 96",
            "article_text": (
                "Clint Eastwood's film career is one of the longest in Hollywood. "
                "The international movie business has changed during his lifetime. "
                + ("This report covers his movies, awards, and directing career in detail. " * 60)
            ),
        }
        self.assertFalse(
            longform_pipeline._source_matches_lead_topic(lead, unrelated, [unrelated])
        )
        relevant = {
            "title": "12 International Series to Binge-Watch Over the Holidays",
            "article_text": (
                "The international series list includes Portobello and Riot Police. "
                "These international series are available to stream during the holidays. "
                + ("Each series has a distinct story, cast, and release schedule. " * 60)
            ),
        }
        self.assertTrue(
            longform_pipeline._source_matches_lead_topic(lead, relevant, [relevant])
        )

    def test_manus_missing_source_details_is_candidate_quality_refusal(self):
        error = RuntimeError(
            "Manus structured output failed: The message contains the lead headline but not the "
            "promised source reports or series details. An evidence-led outline cannot be completed."
        )
        self.assertTrue(longform_pipeline._is_manus_source_evidence_refusal(error))
        self.assertFalse(
            longform_pipeline._is_manus_source_evidence_refusal(
                RuntimeError("Manus structured output failed: malformed JSON response")
            )
        )

    def test_publisher_date_metadata_overrides_recent_feed_timestamp(self):
        html = '<meta property="article:published_time" content="2026-11-30T09:30:00Z">'
        parser = longform_pipeline.ArticleText()
        parser.feed(html)
        self.assertEqual(parser.published_at, "2026-11-30T09:30:00+00:00")

    def test_recently_republished_cyber_monday_deal_roundup_is_rejected(self):
        item = {
            "title": "Looking for streaming deals this Cyber Monday? Here's a list",
            "summary": "Discounts and offers for shoppers.",
            "published_at": "2026-12-23T05:00:00+00:00",
        }
        now = longform_pipeline.datetime(2026, 12, 23, 5, 0, tzinfo=longform_pipeline.timezone.utc)
        self.assertTrue(longform_pipeline._is_expired_promotional_event(item, now))

    def test_black_friday_retro_analysis_is_not_misclassified_as_a_deal_roundup(self):
        item = {
            "title": "What Black Friday spending results reveal about retailers",
            "summary": "A retrospective analysis of consumer spending.",
        }
        now = longform_pipeline.datetime(2026, 12, 23, 5, 0, tzinfo=longform_pipeline.timezone.utc)
        self.assertFalse(longform_pipeline._is_expired_promotional_event(item, now))

    def test_recent_entertainment_story_is_not_treated_as_an_expired_sale_event(self):
        item = {
            "title": "Charli XCX responds to songwriting claims over a new single",
            "summary": "The singer addressed the dispute in a recent interview.",
        }
        self.assertFalse(longform_pipeline._is_expired_promotional_event(item))

    def test_previously_attempted_story_title_is_detected_after_lead_promotion(self):
        previous = "Looking for streaming deals this Cyber Monday? Here's a list"
        variant = "Looking for streaming deals this Cyber Monday? Here's a list"
        self.assertTrue(longform_pipeline._matches_used_topic(previous, [previous]))
        self.assertFalse(longform_pipeline._matches_used_topic(variant, ["A different story about a film director"]))

    def test_rejected_person_story_excludes_related_headline_variants(self):
        previous = "Clint Eastwood Was the Rare Hollywood Bipartisan — Until He Wasn't"
        related = [
            "Donald Trump Pays Tribute to Clint Eastwood By Resharing His Infamous Empty Chair Speech",
            "Clint Eastwood, who went from leading man to Oscar-winning director, dies at 96",
            "Dirty Harry to Million Dollar Baby: Watch the highlights of Clint Eastwood's Hollywood career",
        ]
        for candidate in related:
            with self.subTest(candidate=candidate):
                self.assertTrue(longform_pipeline._matches_used_topic(candidate, [previous]))
        self.assertFalse(
            longform_pipeline._matches_used_topic(
                "Major Xbox outage resolved after gamers were unable to log in and play games",
                [previous],
            )
        )
        self.assertFalse(
            longform_pipeline._matches_used_topic(
                "Bollywood Star Govinda Confirmed for Alliance Season 2",
                [previous],
            )
        )


if __name__ == "__main__":
    unittest.main()
