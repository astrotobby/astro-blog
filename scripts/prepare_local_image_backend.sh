#!/usr/bin/env bash
set -euo pipefail

prefix="\${1:-}"
case "$prefix" in
  BLOG2VIDEO|AI_GEMS_LONGFORM) ;;
  *) echo "Usage: $0 BLOG2VIDEO|AI_GEMS_LONGFORM" >&2; exit 2 ;;
esac

binary_var="\${prefix}_SDCPP_BINARY"
model_var="\${prefix}_SDCPP_MODEL"
requested_binary="\${!binary_var:-}"
requested_model="\${!model_var:-}"

cache_root="\${SDCPP_CACHE_DIR:-.cache/sd-cpp}"
bin_dir="$cache_root/bin"
model_dir="$cache_root/models"
mkdir -p "$bin_dir" "$model_dir"

engine_url="https://github.com/leejet/stable-diffusion.cpp/releases/download/master-1043-3be2378/sd-master-3be2378-bin-Linux-Ubuntu-24.04-x86_64.zip"
model_url="https://huggingface.co/darkmaniac7/TokForge-DreamShaper-LCM-GGUF-q4/resolve/main/dreamshaper-7-lcm-q4_0.gguf"
model_sha256="8b080d29432a3185936585971cca09236eea3a018161dd0af11b6f59b5dc4dfb"

if [[ -n "$requested_binary" ]]; then
  if [[ ! -f "$requested_binary" ]]; then
    echo "$binary_var points to a missing file: $requested_binary" >&2
    exit 1
  fi
  binary="$(realpath "$requested_binary")"
else
  binary="$(find "$bin_dir" -type f -name sd-cli -print -quit 2>/dev/null || true)"
  if [[ -z "$binary" ]]; then
    if [[ "$(uname -s)" != "Linux" ]]; then
      echo "No $binary_var was supplied and automatic CPU engine setup currently requires Linux." >&2
      exit 1
    fi
    archive="$cache_root/sd-cpp-linux.zip"
    curl --fail --location --retry 5 --retry-all-errors --connect-timeout 30 \
      --output "$archive" "$engine_url"
    unzip -oq "$archive" -d "$bin_dir"
    rm -f "$archive"
    binary="$(find "$bin_dir" -type f -name sd-cli -print -quit)"
    if [[ -z "$binary" ]]; then
      echo "The sd.cpp archive did not contain sd-cli." >&2
      exit 1
    fi
  fi
  chmod +x "$binary"
  binary="$(realpath "$binary")"
fi

if [[ -n "$requested_model" ]]; then
  if [[ ! -f "$requested_model" ]]; then
    echo "$model_var points to a missing file: $requested_model" >&2
    exit 1
  fi
  model="$(realpath "$requested_model")"
else
  model="$model_dir/dreamshaper-7-lcm-q4_0.gguf"
  if [[ ! -f "$model" ]]; then
    curl --fail --location --retry 5 --retry-all-errors --connect-timeout 30 \
      --output "$model" "$model_url"
  fi
  echo "$model_sha256  $model" | sha256sum --check
  model="$(realpath "$model")"
fi

# Catch missing runtime libraries before the render job starts.
if [[ "$(uname -s)" == "Linux" ]]; then
  LD_LIBRARY_PATH="$(dirname "$binary"):\${LD_LIBRARY_PATH:-}" "$binary" --help >/dev/null
fi

if [[ -n "\${GITHUB_OUTPUT:-}" ]]; then
  {
    printf 'binary=%s\n' "$binary"
    printf 'model=%s\n' "$model"
  } >> "$GITHUB_OUTPUT"
fi

echo "sd.cpp backend prepared for $prefix."
echo "Engine: $binary"
echo "Model: $model"
