#!/usr/bin/env bash
# Builds the isolated F5-TTS CPU virtualenv (.venv-f5tts) for YouTube narration.
# Kept separate from the main environment so torch pins never conflict with
# faster-whisper or other long-form dependencies.
# There is no Edge TTS / Chatterbox fallback: setup failure must fail the job.
set -euo pipefail

VENV_DIR="${F5_TTS_VENV_DIR:-.venv-f5tts}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

if [ ! -x "${VENV_DIR}/bin/python" ]; then
  echo "[f5-tts-setup] creating ${VENV_DIR}..."
  "${PYTHON_BIN}" -m venv "${VENV_DIR}"
fi

if ! "${VENV_DIR}/bin/python" -c "from f5_tts.api import F5TTS" >/dev/null 2>&1; then
  echo "[f5-tts-setup] installing CPU-only PyTorch..."
  "${VENV_DIR}/bin/pip" install --quiet --disable-pip-version-check \
    torch torchaudio \
    --index-url https://download.pytorch.org/whl/cpu
  echo "[f5-tts-setup] installing f5-tts..."
  "${VENV_DIR}/bin/pip" install --quiet --disable-pip-version-check f5-tts soundfile
fi

echo "[f5-tts-setup] verifying F5TTS_v1_Base import..."
"${VENV_DIR}/bin/python" -c "from f5_tts.api import F5TTS; print('[f5-tts-setup] F5TTS import ready')"
echo "[f5-tts-setup] complete"
