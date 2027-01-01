"""Regression tests for the Whop product-id lookup on store pages listing several products."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from whop_product_promotions import PRODUCTS, WhopProductClient, _product_id

# Shape of the live short product URLs: the store page lists all four products,
# and prod_Cv8Oy0qTgpZwD (campaign-starter-clips) comes first.
STORE_PAGE = (
    '<link rel="canonical" href="https://whop.com/ai-wizard-pro-max/"/>'
    '$R[1]={id:"prod_Cv8Oy0qTgpZwD",title:"Podcast Shorts That Actually Get Watched",route:"campaign-starter-clips"}'
    '$R[2]={id:"prod_YL4ckgarVnqZn",title:"Faceless YouTube Automation Blueprint 2.0",route:"faceless-youtube-automation-blueprint-2-0"}'
    '$R[3]={id:"prod_3jbUzf6GbOynV",title:"AI Agent Mastery Kit for Developers",route:"ai-agent-mastery-kit-for-developers"}'
    '$R[4]={id:"prod_ej5Fj35WpsMn9",title:"AI Video Pro Course",route:"ai-video-pro-course"}'
)
EXPECTED = {
    "campaign-starter-clips": "prod_Cv8Oy0qTgpZwD",
    "faceless-youtube-automation-blueprint-2-0": "prod_YL4ckgarVnqZn",
    "ai-agent-mastery-kit-for-developers": "prod_3jbUzf6GbOynV",
    "ai-video-pro-course": "prod_ej5Fj35WpsMn9",
}


def _resp(text=None, payload=None):
    m = Mock()
    m.text = text
    m.json.return_value = payload
    m.raise_for_status = Mock()
    return m


class ProductIdLookupTests(unittest.TestCase):
    def test_store_page_resolves_each_slug_to_its_own_product(self):
        for slug, pid in EXPECTED.items():
            with self.subTest(slug=slug):
                self.assertEqual(_product_id(STORE_PAGE, slug, PRODUCTS[slug]["product_id"]), pid)

    def test_multi_product_page_without_route_match_does_not_guess_first_id(self):
        page = "<div>prod_Cv8Oy0qTgpZwD</div><div>prod_ej5Fj35WpsMn9</div>"
        self.assertEqual(_product_id(page, "some-other-product"), "")

    def test_single_product_page_still_resolves(self):
        self.assertEqual(_product_id("<div>prod_123456789</div>", "example"), "prod_123456789")

    def test_get_product_uses_route_matched_id_and_rejects_wrong_api_product(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Mock()
            session.headers = {}
            session.get.side_effect = [
                _resp(text=STORE_PAGE),
                _resp(payload={"id": "prod_ej5Fj35WpsMn9", "route": "ai-video-pro-course", "title": "AI Video Pro Course"}),
            ]
            client = WhopProductClient(session=session, cache_path=Path(tmp) / "cache.json")
            product = client.get_product("ai-video-pro-course", PRODUCTS["ai-video-pro-course"])
            self.assertEqual(product["product_id"], "prod_ej5Fj35WpsMn9")
            self.assertEqual(session.get.call_args_list[1].args[0], "https://api.whop.com/api/v1/products/prod_ej5Fj35WpsMn9")

            session.get.side_effect = [
                _resp(text=STORE_PAGE),
                _resp(payload={"id": "prod_Cv8Oy0qTgpZwD", "route": "campaign-starter-clips", "title": "Podcast Shorts That Actually Get Watched"}),
            ]
            client = WhopProductClient(session=session, cache_path=Path(tmp) / "cache2.json")
            with self.assertRaises(ValueError):
                client.get_product("ai-video-pro-course", PRODUCTS["ai-video-pro-course"])

    def test_stale_wrong_cache_entry_is_ignored(self):
        import json, time
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cache.json"
            cache.write_text(json.dumps({"ai-video-pro-course": {
                "product_id": "prod_Cv8Oy0qTgpZwD", "title": "Podcast Shorts That Actually Get Watched",
                "fetched_at": int(time.time()),
            }}))
            session = Mock()
            session.headers = {}
            session.get.side_effect = [
                _resp(text=STORE_PAGE),
                _resp(payload={"id": "prod_ej5Fj35WpsMn9", "route": "ai-video-pro-course", "title": "AI Video Pro Course"}),
            ]
            client = WhopProductClient(session=session, cache_path=cache)
            product = client.get_product("ai-video-pro-course", PRODUCTS["ai-video-pro-course"])
            self.assertEqual(product["product_id"], "prod_ej5Fj35WpsMn9")


if __name__ == "__main__":
    unittest.main()
