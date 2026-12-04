# LTX-2.5 experimental readiness — not a production backend yet

## Current project status

The production config currently keeps the old Hugging Face LTX-2 Gradio path disabled (\`influencer.ltx: false\`, \`ltx_max_segments: 0\`). That path is not proof of LTX-2.5 support. The established MuseTalk 1.5 path remains the production lip-sync route when a free Kaggle GPU session is actually available.

## Official LTX-2.5 requirements

The current official LTX documentation lists a minimum NVIDIA GPU with **32 GiB or more VRAM**, **32 GiB system RAM**, and **100 GiB free storage**. The official Quick Start downloads approximately **66 GiB** of model components for the distilled audio/video pipeline. The model weights are separate from the Apache-2.0 inference code and use the LTX-2.x Community License.

References:
- [Official system requirements](https://docs.ltx.io/open-source-model/getting-started/system-requirements)
- [Official LTX-2.5 inference repository](https://github.com/Lightricks/LTX-2)
- [Official model weights](https://huggingface.co/Lightricks/LTX-2.5)
- [LTX-2.x Community License](https://github.com/Lightricks/LTX-2/blob/main/LICENSE-2_x)

Review the model license and intended monetized use before production integration. Model weights and inference code do not share the same license.

## Community dual-T4 notebook

AIQUEST advertises an LTX-2.5 22B Distilled Kaggle notebook optimized for two T4 GPUs, plus a separate lip-sync avatar notebook:
- [Dual-GPU LTX-2.5 video generator](https://www.kaggle.com/code/unlockbulk/ltx-2-5-22b-distilled-video-generator)
- [LTX-2.5 lip-sync avatar notebook](https://www.kaggle.com/code/unlockbulk/ltx-2-5-22b-distilled-lip-sync-avatar-audio)
- [AIQUEST notebook catalogue](https://github.com/TeamAIQ/Colab-notebooks)

These are third-party notebook implementations. Their advertised dual-T4 support is not an official guarantee and their Kaggle code has not been audited or executed by this project. Do not upload private presenter footage, unpublished scripts, or tokens to them before reviewing the notebook code and its data handling.

## Read-only hardware gate

Run:

\`\`\`bash
python scripts/ltx25_preflight.py --json
\`\`\`

The report distinguishes:
- \`official_minimum_met\`: one GPU has at least 32 GiB VRAM, with 32 GiB RAM and 100 GiB free disk.
- \`community_dual_gpu_trial_candidate\`: two GPUs have at least 14 GiB each, with 32 GiB RAM and 100 GiB free disk. This is only a manual experiment candidate; aggregate VRAM is not official compatibility proof.
- \`not_ready\`: the environment does not meet either profile.

A successful preflight still does not prove that model loading or a render works.

## Safe integration sequence

1. Wait until Kaggle actually mounts NVIDIA devices; notebook metadata alone is not GPU proof.
2. Run the read-only preflight.
3. Inspect the exact third-party notebook code, model download sources, licence, and whether it sends files to external services.
4. Run one 4–6 second test using a non-sensitive/approved presenter still or sample image and narration. Keep outputs private.
5. Verify GPU use, memory, generated MP4, audio/video streams, frame rate, face identity, mouth timing and visual continuity.
6. Compare the result to the current MuseTalk preview and only then create a separate reviewed production integration change.

**No LTX-2.5 production switch, no channel scheduler change, and no YouTube publishing are enabled by this readiness work.**