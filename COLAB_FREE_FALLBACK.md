# Manual free Google Colab fallback for MuseTalk 1.5

The project now includes [\`notebooks/musetalk_free_colab_fallback.ipynb\`](notebooks/musetalk_free_colab_fallback.ipynb), a user-started alternative for the current MuseTalk 1.5 inference stage.

## Run it

1. Open the notebook in [Google Colab](https://colab.research.google.com/github/astrotobby/astro-blog/blob/main/notebooks/musetalk_free_colab_fallback.ipynb) while signed into the Google account whose Drive should hold the assets.
2. Select **Runtime → Change runtime type → T4 GPU** if the account is offered one.
3. Run notebook cells in order and authorize the Google Drive mount.
4. Place the approved presenter MP4 and narration WAV/MP3 under \`MyDrive/LongformStudio/input\`.
5. For multiple presenter/audio pairs, place a \`musetalk_manifest.json\` in that same folder. The manifest stores relative file paths; it contains no tokens.
6. Download/copy validated renders from \`MyDrive/LongformStudio/outputs/<run_id>\` into the private production handoff only after human QA.

## What this does and does not do

- Reuses the MuseTalk 1.5 dependencies, verified model assets, and bounded-disk streaming patch already used by the Kaggle workflow.
- Requires a real NVIDIA CUDA GPU. It fails fast rather than running CPU inference.
- Uses Google Drive only for private input/output files.
- Does not receive GitHub Actions secrets, Kaggle credentials, YouTube OAuth credentials, or API keys.
- Does not start itself from GitHub Actions, control the Colab UI remotely, create a Cloudflare terminal, or publish to YouTube.
- Does not guarantee a free GPU or a fixed runtime duration. A fresh Colab session repeats setup and model downloads.

Kaggle remains the primary route. Colab is a manual emergency fallback while Kaggle's GPU pool is unavailable. A Colab render is a candidate output, not automatically approved production footage.

See [LTX-2.5 experimental readiness](LTX25_EXPERIMENT_READINESS.md) for the separate LTX evaluation gate.