# Manual free Google Colab fallback for MuseTalk 1.5

The project now includes [`notebooks/musetalk_free_colab_fallback.ipynb`](notebooks/musetalk_free_colab_fallback.ipynb), a user-started alternative for the current MuseTalk 1.5 inference stage.

## Run it

1. Open the notebook in [Google Colab](https://colab.research.google.com/github/astrotobby/astro-blog/blob/main/notebooks/musetalk_free_colab_fallback.ipynb) while signed into the Google account whose Drive should hold the assets.
2. Select **Runtime → Change runtime type → T4 GPU** if the account is offered one.
3. Run notebook cells in order and authorize the Google Drive mount.
4. For the quickest quality check, leave `MyDrive/LongformStudio/input` empty. The notebook will download the project's already-approved `kling_studio_front` presenter clip and generate a short free Edge TTS narration sample. The clip is public repository media; the generated narration and result remain in your private Drive.
5. To test your own presenter, place an MP4 plus its matching WAV/MP3 in the input folder. For multiple pairs, add a `musetalk_manifest.json` with relative paths; it contains no tokens.
6. Watch the validated MP4 displayed at the end of the notebook or open it from `MyDrive/LongformStudio/outputs/<run_id>`. Review it before copying it into the private production handoff.

## What this does and does not do

- Reuses the MuseTalk 1.5 dependencies, verified model assets, and bounded-disk streaming patch already used by the Kaggle workflow.
- Requires a real NVIDIA CUDA GPU. It fails fast rather than running CPU inference.
- Uses Google Drive only for private input/output files.
- Does not receive GitHub Actions secrets, Kaggle credentials, YouTube OAuth credentials, or API keys.
- Does not start itself from GitHub Actions, control the Colab UI remotely, create a Cloudflare terminal, or publish to YouTube.
- Does not guarantee a free GPU or a fixed runtime duration. A fresh Colab session repeats setup and model downloads.

Kaggle remains the primary route. Colab is a manual emergency fallback while Kaggle's GPU pool is unavailable. A Colab render is a candidate output, not automatically approved production footage.

See [LTX-2.5 experimental readiness](LTX25_EXPERIMENT_READINESS.md) for the separate LTX evaluation gate.