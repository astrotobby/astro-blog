# Optional local image generation for blog-to-video

The renderer has an opt-in local sd.cpp still-image fallback. It runs after existing stock-video and licensed-image lookups fail. It does not replace Pexels, Pixabay, Openverse, Wikimedia Commons, editorial artwork, FFmpeg, narration, captions, visual deduplication, or publishing.

## Real generation smoke test

The separate Actions workflow **local-sd-cpp-image-generation-smoke-test** now completes a real image-generation test using the same adapter called by the renderer.

- Engine: stable-diffusion.cpp CPU build, pinned to release `master-1043-3be2378`.
- Model: [DreamShaper-7 LCM Q4 GGUF](https://huggingface.co/darkmaniac7/TokForge-DreamShaper-LCM-GGUF-q4), 1.63 GB.
- Model SHA-256: `8b080d29432a3185936585971cca09236eea3a018161dd0af11b6f59b5dc4dfb`.
- Settings: 512×512, 6 steps, LCM sampler, LCM scheduler, CFG 1.5.
- Result: a valid PNG plus metadata artifact; no video upload or publish step ran.

The model's public card specifies these LCM settings and its CreativeML OpenRAIL-M license. The model and engine are downloaded at runtime, not committed to the repository.

## Zero-cost production runner setup

The short-form workflow can provision the CPU engine and model automatically on its Linux GitHub-hosted runner. The binaries/model are cached by Actions and checked before use. Standard GitHub-hosted runners are free for public repositories; the standard Ubuntu runner provides 4 CPU cores and 16 GB RAM ([runner specs](https://docs.github.com/en/actions/reference/runners/github-hosted-runners), [billing rules](https://docs.github.com/en/actions/concepts/billing-and-usage)).

To activate only blog-to-video, add this repository Actions variable in astro-blog:

`BLOG2VIDEO_SDCPP_ENABLED=true`

Optional overrides:
- `BLOG2VIDEO_SDCPP_BINARY`: path to a preinstalled `sd-cli` on a self-hosted runner.
- `BLOG2VIDEO_SDCPP_MODEL`: path to a preinstalled compatible model.
- `BLOG2VIDEO_SDCPP_MAX_DIMENSION`, `BLOG2VIDEO_SDCPP_STEPS`, `BLOG2VIDEO_SDCPP_CFG_SCALE`, `BLOG2VIDEO_SDCPP_SAMPLING_METHOD`, `BLOG2VIDEO_SDCPP_SCHEDULER`, and `BLOG2VIDEO_SDCPP_TIMEOUT_SECONDS`: generation tuning.

When binary/model paths are omitted, the Linux setup helper downloads the pinned CPU engine and Q4 LCM model and restores them from Actions cache. A Windows self-hosted runner must supply the existing `sd-cli.exe` and model paths instead. The feature remains disabled by default.

## Short-form-only configuration

The blog-to-video workflow already sets `BLOG2VIDEO_SHORTFORM_ONLY=true`. The new backend additionally requires `BLOG2VIDEO_SDCPP_ENABLED=true`; the long-form switch cannot activate it.

Default model settings are 512 maximum dimension, 6 steps, CFG 1.5, LCM sampler, and LCM scheduler. You can override them with the variables above if using another model.

## Behaviour and safeguards

- The feature is disabled unless the short-form-only marker and its own enable flag are both set.
- Local generation runs only after existing free stock and licensed-media lookups have failed for that scene, and before the existing remote image fallback.
- Engine/model bootstrap and inference errors are non-fatal. They are logged and the renderer continues using its existing fallback path.
- Generated output is tagged as locally generated, not attributed to a stock provider.
- Existing visual-history and perceptual-hash duplicate checks still process generated images.
- No publishing code, channel routing, schedule, credentials, or deduplication state format is changed.

## This Windows PC's readiness

The connected HP ProBook 11 G2 has 8 GB RAM, an i3-6100U, and Intel HD Graphics 520. At the latest inspection it had about 2.04 GB free RAM and 293.9 GB free disk space. Open Generative AI, sd-cli, and model files were not installed. The earlier slow installer download was stopped and its partial file removed. The local machine is not being used for model inference until it has more available RAM.

Offline adapter tests: `python scripts/test_local_image_backend.py`. Real generation test: run the separate `local-sd-cpp-image-generation-smoke-test` workflow.
