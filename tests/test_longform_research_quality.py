"""Regression tests for evidence depth and topic-matched long-form research."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def test_searxng_results_are_candidates_not_full_text_evidence(self):
        from unittest.mock import patch

        response = type("Response", (), {
            "raise_for_status": lambda self: None,
            "json": lambda self: {
                "results": [
                    {
                        "title": "A supported news headline",
                        "url": "https://publisher.example/news/story",
                        "content": "A short search result snippet only.",
                        "publishedDate": 1798228800,
                        "engines": ["example-news"],
                    }
                ]
            },
        })()
        with patch.object(longform_pipeline, "env", side_effect=lambda name, default="": (
            "https://search.example" if name == "SEARXNG_BASE_URL" else default
        )), patch.object(longform_pipeline.requests, "get", return_value=response) as get:
            rows = longform_pipeline.searxng_feed("test story")

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_provider"], "searxng")
        self.assertEqual(rows[0]["publisher"], "publisher.example")
        self.assertEqual(rows[0]["article_text"], "")
        self.assertIn("2026-", rows[0]["published_at"])
        self.assertEqual(get.call_args.args[0], "https://search.example/search")
        self.assertEqual(get.call_args.kwargs["params"]["format"], "json")
        self.assertEqual(get.call_args.kwargs["params"]["categories"], "news")

    def test_searxng_is_disabled_without_an_owned_instance_url(self):
        from unittest.mock import patch

        with patch.object(longform_pipeline, "env", return_value=""), patch.object(
            longform_pipeline.requests, "get"
        ) as get:
            self.assertEqual(longform_pipeline.searxng_feed("test story"), [])
        get.assert_not_called()

    def test_firecrawl_returns_fulltext_and_metadata_when_explicitly_enabled(self):
        from unittest.mock import patch

        substantive = self._substantive_report("Publisher")
        response = type("Response", (), {
            "raise_for_status": lambda self: None,
            "json": lambda self: {
                "success": True,
                "data": {
                    "markdown": substantive,
                    "metadata": {
                        "title": "A verified Publisher story",
                        "publishedTime": "2026-12-20T10:00:00Z",
                        "sourceURL": "https://publisher.example/story",
                    },
                },
            },
        })()
        values = {
            "FIRECRAWL_ENABLED": "true",
            "FIRECRAWL_BASE_URL": "https://firecrawl.example",
            "FIRECRAWL_API_KEY": "test-key",
        }
        with patch.object(longform_pipeline, "env", side_effect=lambda name, default="": values.get(name, default)), patch.object(
            longform_pipeline.requests, "post", return_value=response
        ) as post:
            result = longform_pipeline._firecrawl_reader_extract(
                "https://publisher.example/story"
            )

        self.assertEqual(result["article_text"], substantive)
        self.assertEqual(result["title"], "A verified Publisher story")
        self.assertEqual(result["published_at"], "2026-12-20T10:00:00+00:00")
        self.assertEqual(post.call_args.args[0], "https://firecrawl.example/v2/scrape")
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer test-key")

    def test_firecrawl_is_disabled_without_explicit_opt_in(self):
        from unittest.mock import patch

        with patch.object(longform_pipeline, "env", return_value="false"), patch.object(
            longform_pipeline.requests, "post"
        ) as post:
            self.assertEqual(
                longform_pipeline._firecrawl_reader_extract(
                    "https://publisher.example/story"
                ),
                {},
            )
        post.assert_not_called()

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

    def _discovery_row(self, index, title=None, publisher=None, hours_ago=0):
        published = (
            longform_pipeline.datetime.now(longform_pipeline.timezone.utc)
            - longform_pipeline.timedelta(hours=hours_ago)
        ).isoformat()
        return {
            "title": title or (
                f"Storysig{index:02d}alpha Storysig{index:02d}beta "
                f"Storysig{index:02d}gamma film wins overnight"
            ),
            "url": f"https://publisher-{index}.example/story",
            "summary": "A" * 400,
            "publisher": publisher or f"Publisher {index}",
            "published_at": published,
        }

    def _discovery_rows(self):
        fresh = [self._discovery_row(index) for index in range(1, 25)]
        later = [self._discovery_row(index, hours_ago=48) for index in range(25, 31)]
        return fresh + later

    def _article_for(self, row):
        title = str(row.get("title") or "Harborlight premiere")
        return (
            f"{title}. {title} was confirmed by independent reporters. "
            + self._substantive_report(row.get("publisher") or "Publisher")
        )

    def test_primary_discovery_stops_after_twenty_four_uncorroborated_candidates(self):
        rows = self._discovery_rows()
        recovered = rows[24]
        corroborating = [
            {
                **recovered,
                "url": "https://second.example/recovered",
                "publisher": "Second Independent Publisher",
                "title": recovered["title"] + " confirmed",
            },
            {
                **recovered,
                "url": "https://third.example/recovered",
                "publisher": "Third Independent Publisher",
                "title": recovered["title"] + " report",
            },
        ]

        def fake_feed(query):
            if recovered["title"] in query or "Storysig25alpha" in query:
                return [dict(recovered), *[dict(row) for row in corroborating]]
            if "entertainment OR film" in query:
                return [dict(row) for row in rows]
            return []

        def fake_enrich(row):
            result = dict(row)
            result["article_text"] = self._article_for(row)
            return result

        with patch.object(longform_pipeline, "publisher_feeds", return_value=[]), patch.object(
            longform_pipeline, "valuetainment_uploads_feed", return_value=[]
        ), patch.object(
            longform_pipeline, "youtube_channel_uploads_feed", return_value=[]
        ), patch.object(longform_pipeline, "feed", side_effect=fake_feed), patch.object(
            longform_pipeline, "enrich", side_effect=fake_enrich
        ), patch.object(longform_pipeline, "gdelt_feed", return_value=[]), patch.object(
            longform_pipeline, "searxng_feed", return_value=[]
        ):
            with self.assertRaisesRegex(RuntimeError, "primary scan of up to 24 candidates"):
                longform_pipeline.discover("astrotobby", [])

    def test_broadened_discovery_can_select_a_later_corroborated_topic(self):
        rows = self._discovery_rows()
        recovered = rows[24]
        corroborating = [
            {
                **recovered,
                "url": "https://second.example/recovered",
                "publisher": "Second Independent Publisher",
                "title": recovered["title"] + " confirmed",
            },
            {
                **recovered,
                "url": "https://third.example/recovered",
                "publisher": "Third Independent Publisher",
                "title": recovered["title"] + " report",
            },
        ]

        def fake_feed(query):
            if recovered["title"] in query or "Storysig25alpha" in query:
                return [dict(recovered), *[dict(row) for row in corroborating]]
            if "entertainment OR film" in query:
                return [dict(row) for row in rows]
            return []

        def fake_enrich(row):
            result = dict(row)
            result["article_text"] = self._article_for(row)
            return result

        with patch.object(longform_pipeline, "publisher_feeds", return_value=[]), patch.object(
            longform_pipeline, "valuetainment_uploads_feed", return_value=[]
        ), patch.object(
            longform_pipeline, "youtube_channel_uploads_feed", return_value=[]
        ), patch.object(longform_pipeline, "feed", side_effect=fake_feed), patch.object(
            longform_pipeline, "enrich", side_effect=fake_enrich
        ), patch.object(longform_pipeline, "gdelt_feed", return_value=[]), patch.object(
            longform_pipeline, "searxng_feed", return_value=[]
        ):
            lead, sources = longform_pipeline.discover("astrotobby", [], broaden=True)

        self.assertEqual(lead["title"], recovered["title"])
        self.assertGreaterEqual(len(sources), 3)
        self.assertTrue(longform_pipeline._has_sufficient_longform_evidence(
            sources, lead_title=lead["title"], min_publishers=3
        ))

    def test_broadened_discovery_honors_time_budget_and_duplicate_safeguards(self):
        rows = self._discovery_rows()
        used = [rows[24]["title"]]
        clock = {"now": 1000.0}

        def fake_monotonic():
            current = clock["now"]
            clock["now"] += 20.0
            return current

        def fake_feed(query):
            if "entertainment OR film" in query:
                return [dict(row) for row in rows]
            return []

        def fake_enrich(row):
            result = dict(row)
            result["article_text"] = self._article_for(row)
            return result

        with patch.object(longform_pipeline, "publisher_feeds", return_value=[]), patch.object(
            longform_pipeline, "valuetainment_uploads_feed", return_value=[]
        ), patch.object(
            longform_pipeline, "youtube_channel_uploads_feed", return_value=[]
        ), patch.object(longform_pipeline, "feed", side_effect=fake_feed), patch.object(
            longform_pipeline, "enrich", side_effect=fake_enrich
        ), patch.object(longform_pipeline, "gdelt_feed", return_value=[]), patch.object(
            longform_pipeline, "searxng_feed", return_value=[]
        ), patch.object(longform_pipeline.time_module, "monotonic", side_effect=fake_monotonic):
            with self.assertRaisesRegex(RuntimeError, "broadened scan of up to 48 candidates"):
                longform_pipeline.discover(
                    "astrotobby", used, broaden=True, time_budget_seconds=15
                )
        self.assertTrue(longform_pipeline._matches_used_topic(rows[24]["title"], used))
        self.assertEqual(longform_pipeline.DISCOVERY_PRIMARY_CANDIDATE_LIMIT, 24)
        self.assertGreater(
            longform_pipeline.DISCOVERY_BROADENED_CANDIDATE_LIMIT,
            longform_pipeline.DISCOVERY_PRIMARY_CANDIDATE_LIMIT,
        )

    def test_broadened_headline_queries_keep_exact_title_search(self):
        title = "Netflix Bills-Broncos Christmas Day Game Scores Record Viewers"
        primary = longform_pipeline._headline_search_queries(title)
        broadened = longform_pipeline._headline_search_queries(title, broaden=True)
        self.assertTrue(any(title in query for query in primary))
        self.assertTrue(any(title in query for query in broadened))
        self.assertGreater(len(broadened), len(primary))


if __name__ == "__main__":
    unittest.main()
