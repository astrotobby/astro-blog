# Whop product-aware video promotions

The long-form video orchestrator can attach one relevant Whop product to a story package.
This is separate from the existing Whop content-rewards/clipping pipeline.

## Product catalogue

The catalogue in `scripts/whop_product_promotions.py` contains four destinations:

- Campaign Starter Clips — Astro Tobby
- Faceless YouTube Automation Blueprint 2.0 — both channels
- AI Video Pro Course — DIJITOL NOMAD
- AI Agent Mastery Kit for Developers — DIJITOL NOMAD

## Retrieval and accuracy

1. The client loads the public Whop product page and extracts its `prod_` identifier.
2. It calls `GET https://api.whop.com/api/v1/products/{id}` and uses the returned title,
   headline, description, rating and variants when available.
3. A six-hour JSON cache avoids repeated lookups. A failed refresh may use a cached record;
   otherwise the story is rendered without a product promotion.
4. Product selection uses channel eligibility and topic/product keyword relevance. If no
   eligible product is relevant, no CTA is injected.
5. The CTA uses only the verified product title and link. It does not invent features,
   discounts, ratings, earnings or guarantees.

The public retrieve-product endpoint does not require authentication. Set
`WHOP_PRODUCT_API_TOKEN` only if a future endpoint or account-specific operation needs it.
Never commit API keys. `WHOP_API_VERSION_DATE` can pin the API response shape.

## Video package outputs

For a selected product the package receives:

- a short spoken end-card CTA appended after the editorial narration QA;
- a UTM-tagged product URL in the YouTube description;
- a pinned-comment text asset for downstream publishing;
- product ID, source, title, headline and description in the internal promotion metadata.

The pinned-comment text is generated as an asset; a YouTube comment publisher must explicitly
consume it before a comment is actually posted. Product links are promotional placements and
should be disclosed in the description/comment where required.

## Tests

```bash
python -m unittest scripts.test_whop_product_promotions -v
```
