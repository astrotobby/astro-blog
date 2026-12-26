---
name: edit-labs-ai
description: Route editorial methods from Edit Labs AI into the Astro Tobby long-form and source-derived Shorts orchestration without weakening production profiles.
---

# Edit Labs AI — editorial skill router

Load this skill for video production, Shorts selection, storyboards, motion planning, visual direction,
caption timing, sound, or export QA. Read `references/skills-map.md` for the upstream mapping.

## Select the correct lane

1. **Strict YouTube long-form:** keep the real-moving-footage contract absolute. Apply story architecture,
   factual context mapping, visual relevance, retention pacing and payoff; do not inject short-form collage
   or motion looks into this profile.
2. **Source-derived Shorts:** map transcript context, find self-contained moments, build hook →
   development → payoff candidates, then deduplicate semantically and temporally against the other slot
   from the same latest eligible long-form source.
3. **Explicit explainer / archival short:** select a deliberate style (motion-vox, motion-arquivo,
   explicador-vox, colagem-historia or colagem-camadas) only when the output profile allows motion/collage.
4. **Time-motion team:** produce planning briefs only until an InVideo connector is available. FFmpeg
   remains the current production master.

## Methods to apply

- Map the whole transcript before selecting moments. Keep context units, speakers/entities, setups,
  payoffs, causal links and visual events distinct from inference.
- A clip candidate needs a literal quote and original timestamps, plus hook, development, payoff,
  context dependency, visual evidence and confidence.
- Build continuous source intervals by default. Preserve negation, caveats, chronology and speaker intent.
  Never manufacture a hook by stitching incompatible context.
- Compare candidates semantically, not just by timestamp overlap. Similar topic alone is not a duplicate;
  substantially identical claim, mechanism and payoff are.
- Plan motion only after the clean clip is locked. Anchor overlays to reliable word times; preserve speech
  and the approved audio. Keep visual density low and captions as the final video pass.
- Use one consolidated review. Deterministic gates block measured failures; editorial review returns
  actionable, priority-ordered issues.

## Non-negotiable project overrides

- Preserve the approved male narration/voice policy and exact master audio for long-form.
- Preserve word-level captions and caption timing verification.
- Keep all videos and thumbnails unbranded.
- Long-form scenes remain unique real-world video footage with visible motion. No stills, slideshows,
  generated imagery/video, motion cards, synthetic graphics, or repeated clips.
- Shorts must derive from the latest eligible long-form source; the two daily slots must use distinct,
  complementary segments.
- Preserve channel OAuth, source provenance, visual history, publication ledger and idempotency markers.
- Do not add a second uploader, competing ledger, alternate renderer, paid model route, or optional
  proprietary tool to scheduled CI.

## Quality gate before export

Require: source-backed story map; self-contained opening; progression without repeated thesis; payoff;
visual/narration correspondence; real motion; correct framing; exact audio; readable word-level captions;
unique footage; correct duration/streams; no branding; provenance and credits; machine-verifiable render.
A Short that lacks a self-contained story or duplicates the other daily clip is rejected and remains
recoverable; do not force-publish it.
