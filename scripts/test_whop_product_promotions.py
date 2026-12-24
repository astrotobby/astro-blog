import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from whop_product_promotions import (
    PRODUCTS, WhopProductClient, build_promotion, relevance_score, select_product,
)


class WhopProductPromotionTests(unittest.TestCase):
    def test_channel_product_routing_is_separate(self):
        self.assertEqual(relevance_score("astrotobby", "AI coding agents for developers", PRODUCTS["ai-agent-mastery-kit-for-developers"]), 0)
        self.assertGreater(relevance_score("digital_nomad", "AI coding agents for developers", PRODUCTS["ai-agent-mastery-kit-for-developers"]), 0)
        self.assertGreater(relevance_score("astrotobby", "faceless YouTube channel automation", PRODUCTS["faceless-youtube-automation-blueprint-2-0"]), 0)

    def test_unrelated_story_has_no_promotion(self):
        self.assertIsNone(select_product("astrotobby", "A new film wins a major award", {}))

    def test_missing_product_api_record_does_not_fabricate_promotion(self):
        self.assertIsNone(select_product("digital_nomad", "AI agents are changing software development", {}))

    def test_best_match_uses_verified_catalog_title_and_utm(self):
        catalog = {
            "ai-agent-mastery-kit-for-developers": {
                "title": "AI Agent Mastery Kit for Developers",
                "headline": "Build and orchestrate AI agents",
                "url": PRODUCTS["ai-agent-mastery-kit-for-developers"]["url"],
                "source": "whop_products_api",
                "product_id": "prod_123456789",
            }
        }
        selected = select_product("digital_nomad", "AI agents are changing software development", catalog)
        self.assertEqual(selected["title"], catalog["ai-agent-mastery-kit-for-developers"]["title"])
        promotion = build_promotion(
            "digital_nomad", "AI agents are changing software development",
            client=Mock(get_product=Mock(return_value=catalog["ai-agent-mastery-kit-for-developers"]), _cache=Mock(return_value={})),
        )
        self.assertIn("utm_source=youtube", promotion["url"])
        self.assertIn("AI Agent Mastery Kit", promotion["voiceover"])
        self.assertIn("Product details:", promotion["pinned_comment"])

    def test_api_product_resolution_and_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Mock()
            page = Mock()
            page.text = '<meta property="og:title" content="Example course"><meta property="og:description" content="Learn the workflow"><div>prod_123456789</div>'
            page.raise_for_status = Mock()
            api = Mock()
            api.json.return_value = {"id": "prod_123456789", "title": "Example course", "headline": "A verified headline", "description": "Verified description"}
            api.raise_for_status = Mock()
            session.get.side_effect = [page, api]
            session.headers = {}
            client = WhopProductClient(session=session, cache_path=Path(tmp) / "cache.json")
            product = client.get_product("example", {"url": "https://whop.com/example/"})
            self.assertEqual(product["product_id"], "prod_123456789")
            self.assertEqual(product["source"], "whop_products_api")
            self.assertEqual(product["headline"], "A verified headline")


if __name__ == "__main__":
    unittest.main()
