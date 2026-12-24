# Creative tools evaluation and production routing

Updated: 2026-12-24

## Production objective

Prioritize compelling, accurate, retention-oriented long-form video. The established strict-longform profile requires unique, licensed, genuinely moving real-world footage in every factual scene. Synthetic clips are not evidence footage. FFmpeg remains the deterministic master renderer.

## Tool decisions

| Tool | Best role | Pipeline decision |
|---|---|---|
| Perchance AI | Rapid concept art, moodboards, thumbnail composition experiments, prompt exploration | Creative sandbox only. No dependable official production API was established. Do not automate account/browser generation or use still images as long-form footage. |
| Hugging Face Spaces: Wan 2.2 | Short cinematic motion clips and previsualization; TI2V-5B supports 720p/24fps according to publisher | Optional synthetic insert lane only for clearly illustrative, non-evidentiary segments or short-form. Pin a Space/model, explicit token, queue/timeouts, output validation, provenance and budget. Never route factual long-form scenes to it. |
| Dola AI | Browser-based short text/image-to-video; multiple unrelated products use the Dola name | Not integrated. Exact product/domain must be configured and tested. No stable public API contract established for candidate browser services. Manual experiment, not unattended dependency. |
| Vibes AI (vibes.ai) | Reference-driven image/video creation, style/character/object consistency, editing and stitching | Creative previsualization and short-form experiments. No public production API contract established; keep manual until an official API/export workflow exists. Distinguish from Meta AI Vibes. |
| vidIQ | Topic demand, keyword/competitor research, packaging feedback and channel coaching | High-value editorial intelligence. Optional research input and post-publication analyst; validate against first-party YouTube Analytics. Official site advertises a free plan and vidIQ MCP; MCP must be connected/configured before unattended use. |

## Wan 2.2 implementation contract

An opt-in generic runner now exists at scripts/hf_space_video_runner.py. Install requirements-hf-video-space.txt, inspect the exact Space's Use via API panel, then configure WAN22_SPACE_ID and WAN22_API_NAME and pass a JSON array of positional arguments. The runner validates the returned MP4 with ffprobe and writes SHA-256/provenance metadata. Do not bind production to a random community Space URL. Store HF_TOKEN as a secret when required. Enforce:
- explicit opt-in (WAN22_ENABLED=false by default);
- allowlisted Space ID/model revision and bounded queue timeout;
- max clip duration, resolution, retries and per-run GPU/credit budget;
- SHA-256, source/model/prompt metadata and generated-asset labeling;
- reject missing, malformed, static, corrupted or low-motion outputs;
- synthetic outputs never satisfy strict real-footage scene gates.

Wan 2.2 TI2V-5B is the most plausible experimental tier; 14B variants are heavier. The local ProBook is not the target inference host. Prefer remote GPU and asynchronous generation.

## Engagement and quality loop now available

1. Export video-level metrics and audience-retention CSV per channel/cohort. The YouTube Analytics API supports average view duration/percentage and per-video audience retention; elapsedVideoTimeRatio is a normalized 0..1 video position and audienceWatchRatio can exceed 1 due to rewatches. CTR/impressions must come from a compatible Studio export or YouTube Reporting API report rather than assuming every Analytics API query exposes them. Analytics data can lag by 48–72 hours.
2. Run: python scripts/youtube_engagement_feedback.py --videos videos.csv --retention retention.csv --output out/feedback.json
3. Feed recommendations into editorial planning: opening hook, pacing, visual change at retention dips, and packaging tests.
4. Build a frame manifest with representative frames per scene, then run optional CLIP semantic QA:
   python scripts/visual_relevance_qa.py --manifest scene-frames.json --output out/visual-qa.json
5. Review flagged scenes for semantic mismatch, generic filler, poor crop, repetition and unsupported visual claims. CLIP is triage, not factual verification.

## Remaining for full unattended operation

- Stable first-party YouTube Analytics OAuth client/refresh-token path in production runner, with channel-scoped credentials and quotas.
- Automated audience-retention query; data may be unavailable for some videos.
- Pipeline-produced frame manifest aligned to narration timestamps.
- Vetted, pinned Wan Space with known API schema, GPU availability, commercial-use terms and measured quality.
- Official API or supported export for Perchance, Dola and Vibes before unattended integration.

## Evaluation protocol

Run a controlled 10-video cohort per channel. Compare 30-second retention, average view duration/percentage, retention dips, impressions CTR and subscribers gained. Change one editorial variable at a time (hook, scene cadence or packaging) and keep changes that improve measured outcomes without reducing factual/visual quality.
