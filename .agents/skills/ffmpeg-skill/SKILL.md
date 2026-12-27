---
name: ffmpeg-skill
description: Use the ffmpeg-skill editing and verification helpers as an optional FFmpeg-assisted editing lane while preserving this repository's authoritative video-production gates.
---

# ffmpeg-skill integration for Astro-blog

The upstream `ffmpeg-skill` CLI may be used for isolated edits, inspection, subtitle conversion, audio cleanup and media QA. The repository's `scripts/generate_video.py` remains the only production master renderer, and `scripts/longform_pipeline.py` remains the owner of research, narration, scene selection, upload safety and publication.

## Before use

1. Read `VIDEO-TOOLS-ORCHESTRATION.md`, `FOOTAGE-PRODUCTION-STANDARD.md`, and `video-tools.json`.
2. Run `python scripts/video_toolchain.py --require-core` and `python scripts/video_toolchain.py --plan --profile strict-longform`.
3. Confirm the selected profile before editing. Never infer a short-form or synthetic-media permission from the presence of a tool.
4. Use a separate output path. Never overwrite a master or ledger-owned artifact unless the task explicitly requests a replacement and the relevant repair workflow is being used.

## Strict long-form contract

For Astro Tobby and DIJITOL NOMAD long-form YouTube videos:

- Preserve unique, licensed, genuinely moving real-world footage in every scene.
- Do not use this skill to replace missing footage with stills, generated imagery, slideshows, motion cards, loops, or static pan/zoom.
- Keep the fixed male `en-US-AndrewNeural` narration. Do not run `--no-pauses`, `--no-ums`, silence removal, Auto-Editor, Piper, voice cloning, or voice replacement on the narration.
- Preserve native Edge TTS word boundaries. WhisperX is the optional forced-alignment pass; faster-whisper remains the fallback. whisper.cpp output is transcript verification only, not caption timing.
- Preserve the exact master audio and caption alignment. Any optional audio cleanup must be duration-checked against the original and rejected when timing changes.
- Keep the cross-channel asset-history registry, perceptual duplicate checks, movement threshold, source-duration checks, 10–15-minute duration gate, final ffprobe validation, and existing upload ledger.
- Keep video and thumbnail assets unbranded. Do not add logos, channel names, watermarks or creator intros.

## Safe uses

- Inspect a rendered file with `ffmpeg-skill check` or `ffmpeg-skill look` without changing it.
- Create a separate preview/export for a short-form task when the shortform profile explicitly allows the requested operation.
- Repair a source clip only when its license/provenance remains attached and the result still passes the project's footage uniqueness and motion audits.
- Convert subtitle formats or inspect audio loudness on copies; do not replace the validated word-level caption file with an unaligned transcript.
- Use `ffmpeg-skill prove` for a proposed raw FFmpeg command before execution, then still run the repository's own output validation.

## Tool routing

- FFmpeg remains the deterministic master renderer and final validator.
- HyperFrames remains a short-form motion-insert tool only; strict long-form has it disabled.
- Auto-Editor is a short-form source-trimming lane only. It must never modify the locked long-form narration.
- PySceneDetect is read-only scene-boundary analysis.
- Demucs is optional stem separation for external/source audio, not a narrator generator.
- Piper is for previews or explicitly unlocked formats, not strict long-form narration.
- Concat is a local review/editor handoff; it is not a hosted Actions dependency or a second uploader.
- Groq generates source-grounded text only through the existing provider chain and cannot bypass evidence, word-count or editorial gates.
- ContentStudio can upload media, create non-publishing social drafts and generate capped synthetic video only in profiles that explicitly allow it. Its AI video output is never a strict long-form scene source.
- VEED Clean Audio is an opt-in, credit-metered audio-cleanup route. Keep the original Andrew narration whenever the API is disabled, unavailable, invalid, or returns a duration mismatch.

## Never do these

- Never add a second uploader, scheduler, publication ledger, duplicate-asset database or parallel render pipeline.
- Never disable a quality gate to make a run pass.
- Never silently switch a voice, source-footage policy, aspect ratio, title, channel, publication slot or privacy state.
- Never let a media-editing tool publish a video or social post. ContentStudio handoff is draft-only.
- Never upload API keys or provider tokens into editing prompts, media metadata, screenshots or logs.

## Completion checklist

1. State the exact profile and tools selected.
2. Preserve the original and write the edit to a separate path.
3. Run the relevant unit tests, FFmpeg encoder probe and existing video-pipeline tests.
4. Inspect duration, resolution, frame rate, audio stream, captions, loudness, movement and duplicate-audit results.
5. Record the tool/provider and result in the job metadata without storing credentials.
