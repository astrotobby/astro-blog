# Optional local image generation for blog-to-video

The renderer has an opt-in local sd.cpp still-image fallback. It runs after existing stock-video and licensed-image lookups fail. It does not replace Pexels, Pixabay, Openverse, Wikimedia Commons, editorial artwork, FFmpeg, narration, captions, visual deduplication, or publishing.

## Zero-cost real generation smoke test

The repository now includes a separate workflow: **Actions → local-sd-cpp-image-generation-smoke-test**. It runs on a standard GitHub-hosted Ubuntu 24.04 runner, downloads the CPU sd.cpp binary and a quantized model, generates one image through the actual adapter, validates the PNG, and uploads the result as an artifact. It does not publish a video or touch YouTube credentials.

The smoke test uses:
- Engine: stable-diffusion.cpp CPU build, pinned to release `master-1043-3be2378`.
- Model: [DreamShaper-7 LCM Q4 GGUF](https://huggingface.co/darkmaniac7/TokForge-DreamShaper-LCM-GGUF-q4), 1.63 GB.
- Model SHA-256: `8b080d29432a3185936585971cca09236eea3a018161dd0af11b6f59b5dc4dfb`.
- Settings: 512×512, 6 steps, LCM sampler, LCM scheduler, CFG 1.5.

The model's published card recommends these LCM settings and identifies its CreativeML OpenRAIL-M license. The model files and binary are fetched at test time and are not committed to this repository. The standard runner is 4 CPU cores with 16 GB RAM; standard GitHub-hosted runners are free for public repositories. See the [runner specification](https://docs.github.com/en/actions/reference/runners/github-hosted-runners) and [billing rules](https://docs.github.com/en/actions/concepts/billing-and-usage).

## Desktop setup

Open Generative AI manages its local engine and models as separate downloads:

1. Install the official [Windows x64 v2.1.0 release](https://github.com/Anil-matcha/Open-Generative-AI/releases/tag/v2.1.0).
2. Open Settings → Local Models.
3. Install the sd.cpp inference engine.
4. Download DreamShaper 8 for the app's SD 1.5 route, or use a compatible single-file GGUF such as the Q4 LCM model above with the standalone CLI.
5. Use the exact paths shown by the Local Models screen. The application stores the engine under its Electron user-data directory in `local-ai/bin` and model weights in `local-ai/models`; the parent user-data directory varies by installation.

The standalone renderer needs only `sd-cli` and a compatible model file; the desktop UI is optional. Neither requires MuAPI credits or an API key.

## Runtime requirement

The `sd-cli` executable and model file must exist on the same machine that runs the renderer. The adapter never downloads or installs either one.

The existing scheduled production workflows use GitHub-hosted Ubuntu runners. Those runners cannot see files on a personal Windows PC. Installing the desktop app on Windows therefore does not make its model available to the scheduled workflows. A compatible self-hosted runner or explicitly provisioned render host is required before enabling production generation.

## Short-form-only configuration

The blog-to-video workflow already sets `BLOG2VIDEO_SHORTFORM_ONLY=true`. The new backend additionally requires `BLOG2VIDEO_SDCPP_ENABLED=true`; the long-form switch cannot activate it.

| Variable | Purpose |
| --- | --- |
| `BLOG2VIDEO_SDCPP_ENABLED` | Must be `true` to opt in |
| `BLOG2VIDEO_SDCPP_BINARY` | Full path to `sd-cli` / `sd-cli.exe` |
| `BLOG2VIDEO_SDCPP_MODEL` | Full path to a compatible model file |
| `BLOG2VIDEO_SDCPP_MAX_DIMENSION` | Maximum output edge; default 768. Start at 512 |
| `BLOG2VIDEO_SDCPP_STEPS` | Sampling steps; default 15 |
| `BLOG2VIDEO_SDCPP_CFG_SCALE` | Guidance scale; default 7.0 |
| `BLOG2VIDEO_SDCPP_SAMPLING_METHOD` | Sampler; default `euler_a` |
| `BLOG2VIDEO_SDCPP_SCHEDULER` | Optional model-specific scheduler |
| `BLOG2VIDEO_SDCPP_TIMEOUT_SECONDS` | Per-scene timeout; default 300 seconds |

For the LCM model, use 512×512, 6 steps, CFG 1.5, sampler `lcm`, and scheduler `lcm`. The renderer keeps its existing image validation, visual-history fingerprinting, and duplicate rejection.

## Behaviour and safeguards

- The feature is disabled unless the short-form-only marker and its own enable flag are both set.
- Local generation runs only after existing free stock and licensed-media lookups have failed for that scene, and before the existing remote image fallback.
- Missing executable/model, process errors, invalid PNGs, and timeouts are logged and fall through to the existing fallback path.
- Generated output is tagged as locally generated, not attributed to a stock provider.
- No publishing code, channel routing, schedule, credentials, or deduplication state format is changed.

## This Windows PC's current readiness

The connected HP ProBook 11 G2 has 8 GB RAM, an i3-6100U, and Intel HD Graphics 520. At the latest inspection it had about 2.04 GB free RAM and 293.9 GB free disk space. Open Generative AI, sd-cli, and model files were not installed. The earlier slow installer download was stopped and its partial file removed. The local machine is not being used for model inference until it has more available RAM.

Run the offline adapter tests with: `python scripts/test_local_image_backend.py`. The real-image test runs separately in GitHub Actions and uploads its PNG/metadata artifact.
