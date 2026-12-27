---
name: video-production
description: Orchestrate footage-first short-form and long-form production, choose specialist tools, preserve editorial gates, and validate renders.
---

# Video Production Orchestration

Use this skill whenever asked to research, plan, render, repair, or improve videos in this repository.

## Edit Labs AI editorial skill pack

Load `.agents/skills/edit-labs-ai/SKILL.md` for the editorial methods adapted from
[paullabs/edit-labs-ai](https://github.com/paullabs/edit-labs-ai): source-grounded context mapping,
hook/development/payoff selection, semantic deduplication, motion direction, captions, sound and visual QA.
This is an agent/editorial layer over the existing renderer, not a second video engine.

- **Strict long-form remains authoritative:** unique licensed real-world footage with visible movement
  in every scene. The upstream collage/motion styles are planning references only in this profile.
- **Source-derived Shorts:** context-map → hook/development/payoff → clip-builder → semantic-dedup,
  always using the latest eligible long-form source and the existing Shorts ledger.
- **Explicit short-form explainers:** motion-vox, motion-arquivo, explicador-vox, colagem-historia and
  colagem-camadas are opt-in visual profiles only.
- **Time-motion:** plan-only unless an InVideo connector is available.

Do not install or invoke another renderer because a skill mentions it. Use
`scripts/video_toolchain.py`, the existing FFmpeg publisher, and the current provenance, visual-history,
upload-idempotency and channel ledgers. The project-adapted `.agents/skills/ffmpeg-skill/SKILL.md`
contains the safe FFmpeg-skill usage rules.

## Start with the project contract

1. Read VIDEO-TOOLS-ORCHESTRATION.md, video-tools.json, and .agents/skills/edit-labs-ai/SKILL.md.
2. Read FOOTAGE-PRODUCTION-STANDARD.md and the current pipeline code before changing production behavior.
3. Run python scripts/video_toolchain.py --require-core.
4. Print the actual tool route with python scripts/video_toolchain.py --plan --profile strict-longform. Use --profile shortform or --profile product-demo only when the brief calls for those outputs.
5. Use the existing production pipeline and its state/ledgers. Do not introduce a second upload path or competing dedup database.

## Strict long-form

Use this profile for long-form YouTube unless the owner explicitly changes the format contract.

- Every scene must use unique, licensed, real-world video footage with visible actual movement.
- No stills, slideshows, pan/zoom on images, generated graphic substitutes, animation cards, looped clips or frozen frames.
- Keep the existing AI_GEMS_LONGFORM_REQUIRE_MOTION gate, footage history, perceptual duplicate detection and per-scene source-duration checks intact.
- Do not enable HyperFrames cards, Remotion, Desktop Kit, ArtCraft, Animate, Blender or other synthetic scene sources for this profile.
- Preserve male narration, the selected voice policy, exact master audio, word-level captions and no channel/project branding.
- Word timing order: valid native TTS alignment; WhisperX only when WHISPERX_ENABLED=true; faster-whisper fallback. whisper.cpp may be used for transcript verification only; its segment transcript is not accepted as word-level caption alignment.
- Groq is an optional source-grounded script provider after Manus; all narrative evidence, word-count, editorial and source checks remain mandatory.
- VEED Clean Audio is optional and credit-metered. It may only replace the audio file after download and strict duration validation; otherwise preserve the original Andrew TTS file.
- ContentStudio may receive a verified YouTube link for a non-publishing draft. Its AI-video generation is prohibited as a visual source for strict long-form.

## Short-form and explicit explainers\n\nBefore selecting tools, run `python scripts/video_toolchain.py --plan --profile shortform` and use only the tools required by the brief.

- FFmpeg remains the final renderer and validator. It probes NVENC/QSV/AMF hardware encoders at runtime and falls back to libx264 when the actual encoder probe fails.
- Auto-Editor is an optional source-footage trimming lane; never apply silence/um removal to the locked long-form narration.
- PySceneDetect is read-only shot-boundary analysis; it does not replace the footage-motion or duplicate checks.
- Demucs is optional source-audio stem separation. Piper is local TTS for previews or unlocked formats only; it never replaces the fixed long-form narrator.
- Concat is a workstation review/editor handoff, not a CI renderer or publishing system.
- The ffmpeg-skill agent instructions are adapted at `.agents/skills/ffmpeg-skill/SKILL.md`.
- HyperFrames is already integrated for approved motion-card slots. Use it only when the output profile allows motion graphics.
- Remotion/Remocn are for React compositions and reusable motion components.
- Desktop Kit creates simulated desktop/app UI, never real screen capture.
- Animate creates procedural graphic scenes, not stock footage.
- ArtCraft creates synthetic media and 3D scene concepts.
- Blender MCP creates bespoke 3D assets.
- Scarlet and Tesseract are optional local editing/review applications, not required CI services.
- OBS is the route for genuine screen/webcam recording. Real captures still need relevance, uniqueness and quality checks.

## Tool routing\n\nUse `scripts/video_toolchain.py --plan --profile strict-longform|shortform|product-demo` as the machine-readable route source. `--json` returns the plan as JSON. The selector intentionally removes synthetic-render tools from strict long-form; do not override this with an ad hoc tool call.

- Research questions and public transcript discovery: Agent-Reach.
- Reference clip shot-by-shot analysis: rea-video. Use owner-supplied or appropriately licensed references.
- App/site investigation for a tutorial: rea or Craft Anything.
- React/TSX animation: official Remotion skills plus Remocn's component catalogue.
- Canvas/FFmpeg procedural animation: Animate only when the format allows synthetic visuals.
- Real screen capture: OBS.
- Media ingest and metadata: yt-dlp only for owner-provided or authorized sources.
- Final encoding, sound mix, subtitle burn-in and media probes: FFmpeg.
- Word alignment: optional WhisperX, then faster-whisper fallback.
- Desktop editing and review: Scarlet or Tesseract, subject to license and local availability.
- Local 3D asset authoring: Blender MCP.
- Agent coordination: OpenCode is the primary coordinator. T3 Code is optional UI/control plane. CUA is optional GUI automation.

## Never do these

- Do not relax existing long-form quality gates to make a render succeed.
- Do not replace missing footage with stills, cards, unrelated footage, loops or synthetic graphics.
- Do not invent source credits, footage licenses, facts, narration, or timings.
- Do not add channel or project branding to the video or thumbnail.
- Do not silently switch the configured male narrator.
- Do not use an app's simulated desktop output as evidence of an actual product workflow.
- Do not modify the AI-GEMS publishing repository or its ledgers as part of an astro-blog rendering change unless the task explicitly includes that repository.
- Do not run multiple browsers or agent sessions against the same working tree.
- Do not install heavyweight or proprietary optional tools into CI unless their profile is explicitly enabled.

## Complete each task

1. State which tools were selected and why.
2. Keep changes narrow; add regression tests for any new execution path.
3. Run python -m unittest scripts.test_video_toolchain -v, relevant existing video-pipeline tests, and the FFmpeg renderer smoke test where dependencies are present.
4. Inspect output metadata and motion/duplicate/caption/audio checks.
5. Report changed files, test outcomes and optional tools not installed.
