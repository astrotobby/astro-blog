"""Whop product catalogue and context-aware promotion selection for video packages.

Product pages resolve their public prod_ identifier, then the Whop Products API is
queried for canonical product facts. Only verified product names/headlines are used
in copy; stale cached facts are bounded by a short TTL. No credentials are required
for the public retrieve-product endpoint.
"""
from __future__ import annotations

import html
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import requests

API_BASE = "https://api.whop.com/api/v1"
CACHE_TTL_SECONDS = 6 * 60 * 60
PRODUCTS = {
    "campaign-starter-clips": {
        "url": "https://whop.com/campaign-starter-clips/",
        "channels": ["astrotobby"],
        "keywords": ["creator", "clips", "clipping", "shorts", "short-form", "content", "campaign", "social", "distribution", "marketing"],
    },
    "faceless-youtube-automation-blueprint-2-0": {
        "url": "https://whop.com/faceless-youtube-automation-blueprint-2-0/",
        "channels": ["astrotobby", "digital_nomad"],
        "keywords": ["faceless", "youtube", "channel", "creator", "video", "automation", "publishing", "monetization"],
    },
    "ai-video-pro-course": {
        "url": "https://whop.com/ai-video-pro-course/",
        "channels": ["digital_nomad"],
        "keywords": ["ai video", "video generation", "avatar", "voiceover", "editing", "video creation", "creator", "generative video"],
    },
    "ai-agent-mastery-kit-for-developers": {
        "url": "https://whop.com/ai-agent-mastery-kit-for-developers/",
        "channels": ["digital_nomad"],
        "keywords": ["agent", "agents", "developer", "coding", "software", "automation", "workflow", "llm", "programming", "engineering"],
    },
}

UA = "Mozilla/5.0 (compatible; VideoProductResearch/1.0)"


def _meta(page: str, key: str) -> str:
    pattern = re.compile(
        r'<meta[^>]+(?:property|name)=["\']' + re.escape(key) +
        r'["\'][^>]+content=["\']([^"\']*)["\']', re.I
    )
    match = pattern.search(page or "")
    return html.unescape(match.group(1)).strip() if match else ""


def _product_id(page: str) -> str:
    match = re.search(r"prod_[A-Za-z0-9_-]{8,}", page or "")
    return match.group(0) if match else ""


def _safe_url(url: str, channel: str, slug: str) -> str:
    parts = urlparse(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update({
        "utm_source": "youtube",
        "utm_medium": "video",
        "utm_campaign": channel,
        "utm_content": slug,
    })
    return urlunparse(parts._replace(query=urlencode(query)))


class WhopProductClient:
    def __init__(self, session=None, cache_path: Path | None = None, timeout: int = 25):
        self.session = session or requests.Session()
        self.timeout = timeout
        self.cache_path = cache_path or Path(os.environ.get(
            "WHOP_PRODUCT_CACHE", ".pipeline/whop-products.json"
        ))
        self.session.headers.update({"User-Agent": UA, "Accept": "application/json, text/html"})
        token = os.environ.get("WHOP_PRODUCT_API_TOKEN", "").strip()
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"
        self.session.headers["Api-Version-Date"] = os.environ.get("WHOP_API_VERSION_DATE", "2026-12-23")

    def _cache(self) -> dict:
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_path.with_suffix(self.cache_path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.cache_path)

    def get_product(self, slug: str, spec: dict) -> dict:
        cache = self._cache()
        cached = cache.get(slug) or {}
        now = int(time.time())
        if cached.get("fetched_at", 0) + CACHE_TTL_SECONDS > now and cached.get("title"):
            return cached

        page = self.session.get(spec["url"], timeout=self.timeout)
        page.raise_for_status()
        page_text = page.text
        pid = _product_id(page_text)
        api_data = {}
        if pid:
            response = self.session.get(f"{API_BASE}/products/{pid}", timeout=self.timeout)
            response.raise_for_status()
            api_data = response.json()

        title = str(api_data.get("title") or _meta(page_text, "og:title") or slug.replace("-", " ").title()).strip()
        headline = str(api_data.get("headline") or "").strip()
        description = str(api_data.get("description") or _meta(page_text, "og:description") or _meta(page_text, "description")).strip()
        product = {
            "slug": slug,
            "product_id": str(api_data.get("id") or pid),
            "title": title,
            "headline": headline,
            "description": description,
            "url": spec["url"],
            "logo_url": str(api_data.get("logo_url") or _meta(page_text, "og:image")),
            "average_review_rating": api_data.get("average_review_rating"),
            "marketplace_status": api_data.get("marketplace_status"),
            "variants": api_data.get("plans") or api_data.get("variants") or [],
            "fetched_at": now,
            "source": "whop_products_api" if api_data else "whop_product_page_metadata",
        }
        cache[slug] = product
        self._save(cache)
        return product


def _tokens(value: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (value or "").casefold()))


def relevance_score(channel: str, topic: str, spec: dict) -> int:
    if channel not in spec["channels"]:
        return 0
    text = (topic or "").casefold()
    words = _tokens(text)
    score = 0
    for phrase in spec["keywords"]:
        if " " in phrase:
            if phrase in text:
                score += 3
        elif phrase in words:
            score += 1
    return score


def select_product(channel: str, topic: str, catalog: dict[str, dict] | None = None):
    """Return the most relevant eligible product; unrelated stories get no promotion."""
    ranked = []
    for slug, spec in PRODUCTS.items():
        score = relevance_score(channel, topic, spec)
        if score:
            if catalog is not None and slug not in catalog:
                continue
            product = catalog[slug] if catalog is not None else {"slug": slug, "title": slug.replace("-", " ").title(), "url": spec["url"], "headline": ""}
            ranked.append((score, slug, product))
    if not ranked:
        return None
    ranked.sort(key=lambda row: (row[0], row[1]), reverse=True)
    score, slug, product = ranked[0]
    if score < 2:
        return None
    return {"score": score, **product, "slug": slug}


def build_promotion(channel: str, topic: str, client: WhopProductClient | None = None) -> dict | None:
    """Fetch eligible product facts, select by story relevance, and create CTA assets."""
    client = client or WhopProductClient()
    catalog = {}
    for slug, spec in PRODUCTS.items():
        if channel not in spec["channels"] or relevance_score(channel, topic, spec) == 0:
            continue
        try:
            catalog[slug] = client.get_product(slug, spec)
        except Exception as exc:
            # A failed live lookup may use only a previously cached product record.
            cached = client._cache().get(slug)
            if cached and cached.get("title"):
                catalog[slug] = cached
            else:
                print(f"Whop product lookup skipped for {slug}: {type(exc).__name__}: {str(exc)[:160]}")
    selected = select_product(channel, topic, catalog)
    if not selected:
        return None
    slug = selected["slug"]
    title = re.sub(r"\s+", " ", str(selected.get("title") or "").strip())
    if not title:
        return None
    url = _safe_url(str(selected.get("url") or PRODUCTS[slug]["url"]), channel, slug)
    # Use the seller-provided API headline when available; do not invent product features or outcomes.
    headline = re.sub(r"\s+", " ", str(selected.get("headline") or "").strip())[:180]
    detail = f" — {headline}" if headline else ""
    voiceover = f"If you want to explore {title}{detail}, you'll find the product link in the description."
    midroll_voiceover = (
        f"Quick note while this is fresh: if you want to explore {title} yourself, "
        "I put the link right at the top of the description and in the pinned comment."
    )
    midroll_eligible = should_include_midroll(channel, topic, {"product_slug": slug, "relevance_score": selected["score"]})
    description_line = f"Promotional resource: {title}{detail} — {url}"
    pinned_comment = f"Want to explore {title}{detail}? Product details: {url}"
    return {
        "product_slug": slug,
        "product_id": selected.get("product_id", ""),
        "product_title": title,
        "product_headline": selected.get("headline", ""),
        "product_description": selected.get("description", ""),
        "product_source": selected.get("source", "configured_product_catalog"),
        "url": url,
        "relevance_score": selected["score"],
        "voiceover": voiceover,
        "midroll_voiceover": midroll_voiceover,
        "midroll_eligible": midroll_eligible,
        "description_line": description_line,
        "pinned_comment": pinned_comment,
        "disclosure": "Product promotion",
    }


ASTROTOBBY_MIDROLL_KEYWORDS = frozenset({
    "creator", "creators", "viral", "clip", "clips", "clipping",
    "shorts", "short-form", "youtube", "channel", "monetization",
    "monetisation", "podcast", "editing", "audience", "subscribers",
    "algorithm", "distribution", "content",
})


def should_include_midroll(channel: str, topic: str, promotion: dict | None = None) -> bool:
    """Gate mid-roll spoken bridges by channel fit.

    DIJITOL NOMAD may insert a topic-matched mid-roll bridge whenever a relevant
    Whop product was selected. Astro Tobby only triggers a mid-roll bridge when
    the story genuinely touches creators, viral clips, or monetisation.
    """
    if not promotion:
        return False
    norm_channel = str(channel or "").strip().casefold()
    if norm_channel == "astrotobby":
        words = _tokens(topic)
        text = (topic or "").casefold()
        return bool(words & ASTROTOBBY_MIDROLL_KEYWORDS) or ("short-form" in text)
    return True


def insert_midroll_and_end_cta(
    narration: str,
    promotion: dict | None,
    *,
    channel: str = "",
    topic: str = "",
) -> str:
    """Insert one natural mid-roll bridge around 55-65% plus a concise end CTA.

    Preserves the narrator's cloned voice pipeline and never splits mid-sentence.
    """
    base = (narration or "").strip()
    if not base or not promotion:
        return base

    midroll = str(promotion.get("midroll_voiceover") or "").strip()
    end_cta = str(promotion.get("voiceover") or "").strip()
    include_midroll = bool(
        midroll
        and promotion.get("midroll_eligible", True)
        and should_include_midroll(channel, topic or base[:400], promotion)
        and midroll.casefold() not in base.casefold()
    )

    result = base
    if include_midroll:
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", base) if p.strip()]
        if len(paragraphs) >= 3:
            word_counts = [len(p.split()) for p in paragraphs]
            total_words = sum(word_counts)
            if total_words > 0:
                best_idx = None
                best_dist = 1.0
                cumulative = 0
                for idx, count in enumerate(word_counts[:-1]):
                    cumulative += count
                    ratio = cumulative / total_words
                    if 0.50 <= ratio <= 0.70:
                        dist = abs(ratio - 0.60)
                        if dist < best_dist:
                            best_dist = dist
                            best_idx = idx
                if best_idx is None:
                    # Pick the boundary closest to 60% without touching the first or last paragraph.
                    cumulative = 0
                    for idx, count in enumerate(word_counts[:-1]):
                        cumulative += count
                        ratio = cumulative / total_words
                        dist = abs(ratio - 0.60)
                        if dist < best_dist:
                            best_dist = dist
                            best_idx = idx
                if best_idx is not None:
                    paragraphs.insert(best_idx + 1, midroll)
                    result = "\n\n".join(paragraphs)
        else:
            sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", base) if s.strip()]
            if len(sentences) >= 4:
                word_counts = [len(s.split()) for s in sentences]
                total_words = sum(word_counts)
                best_idx = len(sentences) // 2
                best_dist = 1.0
                cumulative = 0
                for idx, count in enumerate(word_counts[:-1]):
                    cumulative += count
                    ratio = cumulative / total_words
                    dist = abs(ratio - 0.60)
                    if dist < best_dist:
                        best_dist = dist
                        best_idx = idx
                sentences.insert(best_idx + 1, midroll)
                result = " ".join(sentences)

    if end_cta and end_cta.casefold() not in result.casefold():
        result = (result.rstrip() + "\n\n" + end_cta).strip()
    return result
