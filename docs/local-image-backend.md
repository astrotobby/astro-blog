# Optional local image generation for blog-to-video

This adapter adds **sd.cpp still-image generation as a best-effort fallback** after the existing stock-video and licensed-image sources. It does not replace Pexels, Pixabay, Openverse, Wikimedia Commons, editorial artwork, FFmpeg, narration, captions, deduplication, or publishing.

## Cost and runtime model

- No hosted inference API, MuAPI credits, API key, or paid generation service is used.
- The \`sd-cli\` executable and model weights must already exist on the machine rendering the video. The adapter never downloads or installs them.
- The desktop app's local engine can be driven through its bundled \`sd-cli\` binary. The app documents the binary and model directories under its local AI data folder, and shows the model path in Settings → Local Models.
- The existing workflow currently uses GitHub-hosted \`ubuntu-latest\`. That runner does not have your desktop app's local binary or model files. Leave the feature disabled there unless the workflow is deliberately moved to a correctly provisioned runner. Pointing a hosted runner at a path on your Windows PC will not work.

## Short-form-only configuration

The workflow already sets \`BLOG2VIDEO_SHORTFORM_ONLY=true\`. The new backend additionally requires \`BLOG2VIDEO_SDCPP_ENABLED=true\`; it cannot be enabled by the long-form switch.

Set these environment variables on the machine that runs the renderer:

| Variable | Purpose |
| --- | --- |
| \`BLOG2VIDEO_SDCPP_ENABLED\` | Must be \`true\` to opt in |
| \`BLOG2VIDEO_SDCPP_BINARY\` | Full path to \`sd-cli\` / \`sd-cli.exe\` |
| \`BLOG2VIDEO_SDCPP_MODEL\` | Full path to a compatible local model file |
| \`BLOG2VIDEO_SDCPP_MAX_DIMENSION\` | Optional maximum edge; default 768, bounded 256–1024 |
| \`BLOG2VIDEO_SDCPP_STEPS\` | Optional sampling steps; default 15, bounded 4–50 |
| \`BLOG2VIDEO_SDCPP_TIMEOUT_SECONDS\` | Optional per-scene timeout; default 300 seconds |

Example Windows paths (adjust to the actual app-data/model location):

\`%APPDATA%\\open-generative-ai\\local-ai\\bin\\sd-cli.exe\`

\`%APPDATA%\\open-generative-ai\\local-ai\\models\\DreamShaper_8_pruned.safetensors\`

The paths above are examples, not proof that those files are installed. Use the exact paths shown by your local installation.

## Behaviour and safeguards

- The local generator runs only after the existing free stock and licensed-media lookups have failed for that scene, and before the existing remote image fallback.
- The renderer's existing visual-history ledger and perceptual-hash duplicate gate still validate every generated image. Repeated or near-duplicate images are rejected using the same scene-selection retry logic.
- Missing executable/model, process errors, invalid images, and timeouts are logged and fall through to the existing fallback path. They do not disable the pipeline.
- Images are generated at a memory-conscious size (default maximum edge 768) and then handled by the existing renderer.
- No publishing code, channel routing, schedule, credentials, or deduplication state format is changed.

Run the adapter contract tests with:

\`python scripts/test_local_image_backend.py\`

For CI, the tests can run without installing sd.cpp or downloading a model because the executable call is mocked.
