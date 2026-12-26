# Edit Labs AI → Astro Tobby video orchestration map

Source reviewed: [paullabs/edit-labs-ai](https://github.com/paullabs/edit-labs-ai), default branch
`main`, plugin manifest version 2.2.0, reviewed 2026-12-26.

This file describes an original integration. The upstream repository has no root `LICENSE` file visible
in its repository tree, so this project does not vendor its scripts, bundled fonts, models, binary assets,
example media, 3D files or implementation code. The integration adapts high-level editorial workflows to
the existing Astro Tobby / AI-GEMS pipeline.

| Upstream skill | Reusable method | Local integration | Profile |
|---|---|---|---|
| `edit-labs-ai` | One entrypoint selects an output style | This router + video-production skill | All |
| `decupagem-inteligente` | Resume from durable state; transcript-first audit; sentence-aware word timing; captions last | Shared `scripts/editorial_pacing.py` ranges consumed by scene planning and FFmpeg timing | Long-form + Shorts |
| `corte-viral` | Context map before candidates; hook, development, payoff; true timestamps | AI-GEMS `publish_source_shorts.py` | Shorts |
| `motion-vox` | Preserve speech; plan overlays at word timestamps; low visual density | Optional short-form edit-plan metadata | Short-form only |
| `motion-arquivo` | Narration-to-object correspondence and recurring visual grammar | B-roll relevance criteria | Opt-in explainer |
| `explicador-vox` | One causal chain; object/action/consequence; minimal labels | Explainer storyboard criteria | Opt-in explainer |
| `colagem-historia` | One historical turn; genuine archival images and provenance | Archival research brief | Opt-in short-form |
| `colagem-camadas` | Registered layers explain a physical mechanism | Proposal only; not a long-form footage source | Opt-in short-form |
| `time-motion` | Parallel reference, motion, inset and sound briefs; one review pass | Plan-only until InVideo is connected | Optional |

## Optional research tools from the subscription-replacement stack

- SearXNG may broaden discovery through an owner-operated instance; it does not supply facts or count as an independent publisher.
- Firecrawl may recover clean full-text Markdown when direct publisher extraction and Jina Reader fail. Its title and publication metadata are checked before the text reaches the evidence bundle.
- Leave both disabled unless their endpoint/configuration is deliberately supplied. Do not add their results to an episode as a source without passing the normal publisher-level checks.
## Production contracts

### Strict long-form YouTube
- Unique licensed real-world footage with genuine visible motion in every scene.
- No stills, slideshows, Ken Burns moves, animated cards, collage, synthetic graphics, simulated UI,
  generated scenes or loops.
- Keep male narration, word-level captions, approved master audio, no branding, source provenance,
  motion gate, per-scene source-duration checks and the visual-history registry.
- Apply story architecture and visual relevance to script/scene review, not as permission to change the
  visual contract.

### Source-derived Shorts
- Latest eligible long-form video on the same channel is the only source.
- Map transcript context before selecting candidates. Each candidate needs a self-contained hook,
  supporting development and an earned payoff.
- Preserve a continuous truthful source interval. Never stitch incompatible answers, change intent,
  remove a negation or invent a visual hook.
- Enforce temporal non-overlap and semantic uniqueness across both daily slots. Persist source video ID,
  time range, transcript text, selection score and compact edit plan in the existing Shorts ledger.
- Preserve exact word timestamps for captions and the approved source audio.

### Explicit short-form styles
Use a style only when a task/profile specifically allows it. Choose one primary style and at most one
supporting style. Every insert must explain a narration beat, be licensed/provenanced and pass framing
and no-repeat checks. Named real people require real licensed imagery; do not generate a real person's face.

## Editorial review rubric
1. Does the opening make sense without the full episode?
2. Is the development present in the source interval, not supplied by inference?
3. Does the final beat pay off the opening promise?
4. Is framing/caption timing faithful to the actual speaker and words?
5. Is it materially different from the other Short selected from this source?

Reject/rebuild a candidate when any required answer is no. Do not lower thresholds merely to fill a slot.

## Sound, captions and final review
- Preserve the approved audio; effects must correspond to visible actions and never supply missing context.
- Word-level timing is a project contract. Burn captions only after selection, crop and allowed motion are final.
- Inspect a contact sheet and the full Short; validate duration, aspect ratio, audio, caption sync/safe zone,
  black frames, source-range overlap, semantic similarity, provenance and no-branding.
