# Long-form video generation strategy

## Production order

The long-form renderer uses a stock-first, motion-only policy:

1. Search Coverr, Pexels, and Pixabay using the narration-aligned B-roll query.
2. Reject assets that are already in the global asset registry, duplicate within the episode, too short, malformed, or below the visible-motion score.
3. If no unique stock clip is available, optionally request one short moving video from Agnes Video 2.5 Flash.
4. Validate the generated MP4, duration, visible motion, provenance, and perceptual fingerprints.
5. Fail the episode when neither stock footage nor the approved generated-video fallback can produce a valid clip.

Static-image models and image search are not scene fallbacks. No Ken Burns stills, slideshows, frozen video, motion cards, or abstract graphics are accepted as scene media.

## Selected generated-video fallback

The first hosted integration is Agnes Video 2.5 Flash because it exposes a small REST contract that can be called from Python without a desktop browser:

- Model: `agnes-video-2.5-flash`
- API: `POST /v1/videos`
- Mode: text-to-video
- Clip duration: 4–12 seconds
- Output size: 720P, 16:9
- Poll: `GET /agnesapi?video_id=...&model_name=agnes-video-2.5-flash`
- Result: provider-hosted MP4 URL

The adapter is in `scripts/agnes_video.py`; tests are in `scripts/test_agnes_video.py`. It persists task IDs, resumes polling after timeouts, quarantines ambiguous submission outcomes so it does not submit duplicates, retries a recognised queue-full response once, enforces a 16-clip per-episode cap, validates the returned MP4, and downloads only from approved HTTPS provider-host domains.

The model is optional and disabled when no API key is present. To activate it once for unattended scheduled runs, configure the GitHub repository secret `AGNES_API_KEY`. The workflow automatically enables the Flash fallback when that secret exists; an explicit repository variable `AGNES_VIDEO_ENABLED=false` can disable it. The secret is never logged or copied into the job ledger. Without the key, the renderer remains stock-only and fails closed when a scene has no stock source.

The provider currently advertises a limited-time zero-cost Flash promotion. Treat that as a promotional offer, not a guaranteed permanent quota or service-level commitment. Queue-full responses, transient provider errors, rate limits, and task delays are handled as bounded failures. The implementation does not switch to a paid model automatically.

## Local model shortlist

These are options for a later GPU workstation or dedicated GPU host, not the current i3 laptop or a CPU-only GitHub Actions runner:

| Model | Practical role | Deployment note |
|---|---|---|
| Wan 2.2 TI2V-5B | Strong local text/image-to-video baseline | A realistic local deployment typically needs a 24 GB-class GPU for useful 720p workflows; larger variants need much more VRAM. |
| HunyuanVideo 1.5 | High-quality local video generation | Can be run with memory offload at lower VRAM than the largest Wan/LTX configurations, but remains GPU-intensive. |
| LTX-2.5 | Faster local video generation with audio/video features | Plan for a 32 GB-class GPU or stronger for practical inference; check the model-weight license separately from the code license. |
| ComfyUI | Local workflow orchestration | A graph/API orchestrator, not a model or source of free compute. |
| FramePack / CogVideoX / Mochi / SkyReels / LongCat | Experimental local alternatives | Benchmark on the actual GPU, pin model versions, and review each weight license before integrating. |

A local model should only be enabled after an automated self-test confirms VRAM, model checksum, frame output, duration, encoding, and visible movement.

## Other hosted services reviewed

These are not production dependencies in the current pipeline:

- Google Flow / Veo: quality is attractive, but daily credits, peak-time access, and API/billing boundaries make it a limited enhancement rather than a reliable five-video production backbone.
- MiniMax H3: licensing and commercial-territory restrictions need a separate review before monetized distribution; no default integration.
- LoreMotion: useful for manual experimentation, but a stable public API and unattended service contract were not established.
- Movoa: API access and commercial rights are tied to plan terms; not treated as a free unlimited endpoint.
- ZSky: free-tier watermark/API stability makes it unsuitable for the no-watermark unattended path.
- Agnes browser-only wrapper/agent: use the direct API client, not browser automation, for the production path.

Do not use free web UI automation as a substitute for a documented API. It is brittle, difficult to resume safely, and usually introduces manual login or queue checkpoints.

## Licensing and monetization controls

“Free to generate” does not by itself establish commercial redistribution rights. Before enabling any provider for monetized uploads, verify its current terms for ownership, commercial use, redistribution, attribution, content moderation, retention, and any promotional quota expiry.

Every Agnes output is recorded as `ai_generated=true`, `media_type=video`, and `provider=agnes-video-2.5-flash`. The long-form uploader sets YouTube's `containsSyntheticMedia` disclosure flag when any generated scene is included. Generated scenes are described internally as synthetic video—not authentic footage of a real event.

## Operational limits

- Stock providers stay first priority.
- Pexels, Pixabay, and Coverr request quotas must be respected; cache search results and do not mass-download a catalogue.
- Agnes is capped at 16 generations per episode. Queue errors are not worked around with hidden retries or model substitution.
- All clips must be unique globally, have motion above the configured threshold, and contain enough unique source frames for their assigned narration window.
- The 12-second maximum generated clip duration is why the long-form scene plan uses more, shorter narration-aligned scenes. No clip is looped or frozen to fill a longer scene.
- A production run is only successful after video QA, channel ownership/readback, thumbnail verification, schedule verification, and the configured social handoff succeeds.
