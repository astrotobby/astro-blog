#!/usr/bin/env bash
# Builds the isolated Chatterbox (Resemble AI, MIT) CPU voice-cloning
# virtualenv (.venv-chatterbox). Kept separate from the main Python environment
# so torch/transformers/diffusers pins never conflict with faster-whisper or
# other long-form dependencies.
# Runs only when a voice-clone reference is configured; continue-on-error keeps
# Edge TTS (en-US-AndrewNeural) working as an automatic fallback.
set -euo pipefail

VENV_DIR="${CHATTERBOX_VENV_DIR:-.venv-chatterbox}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

if [ ! -x "${VENV_DIR}/bin/python" ]; then
  echo "[chatterbox-setup] creating ${VENV_DIR}..."
  "${PYTHON_BIN}" -m venv "${VENV_DIR}"
fi

if ! "${VENV_DIR}/bin/python" -c "import chatterbox.tts, chatterbox.tts_turbo" >/dev/null 2>&1; then
  echo "[chatterbox-setup] installing CPU-only PyTorch 2.6.0..."
  "${VENV_DIR}/bin/pip" install --quiet --disable-pip-version-check \
    torch==2.6.0 torchaudio==2.6.0 \
    --index-url https://download.pytorch.org/whl/cpu
  echo "[chatterbox-setup] installing chatterbox-tts (MIT)..."
  "${VENV_DIR}/bin/pip" install --quiet --disable-pip-version-check chatterbox-tts
fi

# Always pre-cache the default full-size Chatterbox 0.5B (ResembleAI/chatterbox).
echo "[chatterbox-setup] verifying/caching ResembleAI/chatterbox (full-size 0.5B) weights..."
"${VENV_DIR}/bin/python" -c "from chatterbox.tts import ChatterboxTTS; ChatterboxTTS.from_pretrained(device='cpu'); print('[chatterbox-setup] standard model ready')"
if [ "${CHATTERBOX_MODEL:-standard}" = "turbo" ]; then
  echo "[chatterbox-setup] verifying/caching ResembleAI/chatterbox-turbo weights..."
  "${VENV_DIR}/bin/python" -c "from chatterbox.tts_turbo import ChatterboxTurboTTS; ChatterboxTurboTTS.from_pretrained(device='cpu'); print('[chatterbox-setup] turbo model ready')"
fi
echo "[chatterbox-setup] complete"
