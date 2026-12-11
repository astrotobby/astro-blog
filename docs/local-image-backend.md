# Optional local image generation for blog-to-video

The renderer has an opt-in local sd.cpp still-image fallback. It runs after the existing stock-video and licensed-image lookups fail. It does not replace Pexels, Pixabay, Openverse, Wikimedia Commons, editorial artwork, FFmpeg, narration, captions, visual deduplication, or publishing.

## Zero-cost engine setup

The Open Generative AI desktop installer does not prove that an inference engine or model is present. The application manages those as separate local downloads:

1. Install Open Generative AI from the official Windows x64 v2.1.0 release: https://github.com/Anil-matcha/Open-Generative-AI/releases/tag/v2.1.0
2. Open Settings → Local Models.
3. Install the sd.cpp inference engine.
4. Download DreamShaper 8 for the first SD 1.5 test. Its catalog entry is about 2.1 GB. Do not select SDXL or Z-Image for the first test on a low-memory PC.
5. Use the paths shown by the Local Models screen. The app stores the engine under its Electron user-data directory in local-ai/bin and model files in local-ai/models. The exact user-data directory is OS/app-version dependent, so do not assume a hard-coded %APPDATA% path.

The engine is downloaded from the stable-diffusion.cpp release selected by the app for the operating system and GPU. Model weights are downloaded separately from the public model host. Neither operation uses MuAPI credits or an API key.

## Runtime requirement

The sd-cli executable and model file must exist on the same machine that runs the renderer. The adapter never downloads or installs either one.

The current production short-form job uses GitHub-hosted ubuntu-latest; those runners cannot see files on a personal Windows PC. The current long-form workflow also uses GitHub-hosted Ubuntu. Merely installing Open Generative AI on the desktop therefore does not make the engine available to the existing scheduled workflows. A properly provisioned self-hosted runner or a local render execution is required before enabling generation.

## Short-form-only configuration

The blog-to-video workflow already sets BLOG2VIDEO_SHORTFORM_ONLY=true. The new backend additionally requires BLOG2VIDEO_SDCPP_ENABLED=true; the long-form switch cannot activate it.

Set these environment variables on the machine executing the renderer:

| Variable | Purpose |
| --- | --- |
| BLOG2VIDEO_SDCPP_ENABLED | Must be true to opt in |
| BLOG2VIDEO_SDCPP_BINARY | Exact full path to sd-cli.exe shown by the local engine installation |
| BLOG2VIDEO_SDCPP_MODEL | Exact full path to DreamShaper_8_pruned.safetensors |
| BLOG2VIDEO_SDCPP_MAX_DIMENSION | Maximum output edge; default 768. Start at 512 on low-memory hardware |
| BLOG2VIDEO_SDCPP_STEPS | Sampling steps; default 15. Start at 8 for a smoke test |
| BLOG2VIDEO_SDCPP_TIMEOUT_SECONDS | Per-scene timeout; default 300 seconds |

For a local smoke test, use BLOG2VIDEO_SDCPP_MAX_DIMENSION=512 and BLOG2VIDEO_SDCPP_STEPS=8. The renderer keeps its existing output sizing, image validation, visual-history fingerprinting, and duplicate rejection.

## Behaviour and safeguards

- The feature is disabled unless the short-form-only marker and its own enable flag are both set.
- The local generator runs only after the existing free stock and licensed-media lookups have failed for that scene, and before the existing remote image fallback.
- Missing executable/model, process errors, invalid PNGs, and timeouts are logged and fall through to the existing fallback path.
- Generated output is tagged as locally generated, not attributed to a stock provider.
- No publishing code, channel routing, schedule, credentials, or deduplication state format is changed.

## This Windows PC's current readiness

The connected HP ProBook 11 G2 reports 8 GB RAM, an i3-6100U, Intel HD Graphics 520, and roughly 0.63 GB free RAM at the time of inspection. That is not enough headroom for a safe first model load. The desktop app and engine were not installed because the official installer transfer was progressing at only about 20 KB/s and the model is a separate ~2.1 GB download. The incomplete installer transfer was removed; no generation model was downloaded.

Run the adapter contract tests with: python scripts/test_local_image_backend.py

The tests mock the sd-cli process, so they require no model download and do not prove actual image quality or speed.
