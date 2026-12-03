#!/bin/bash
set -euo pipefail
umask 077

if [[ "$#" -ne 2 ]]; then
  printf 'Usage: %s COLLECTOR_VENV MODEL_DIRECTORY\n' "$0" >&2
  exit 2
fi

collector_python="$1/bin/python"
model_dir="$2"
mkdir -p "$model_dir"
"$collector_python" -m pip install 'ctranslate2==4.9.1' 'sentencepiece==0.2.3' 'langid==1.1.6'

model_ready() {
  [[ -s "$1/model.bin" && -s "$1/source.spm" && -s "$1/target.spm" ]]
}

if model_ready "$model_dir/eng-mul" && model_ready "$model_dir/mul-eng"; then
  exit 0
fi

temp="$(mktemp -d "$model_dir/.build.XXXXXX")"
trap 'rm -rf -- "$temp"' EXIT
"$collector_python" -m venv "$temp/conversion"
"$temp/conversion/bin/python" -m pip install 'ctranslate2==4.9.1' 'sentencepiece==0.2.3' 'transformers>=4.53,<5' 'torch>=2.6,<3'

install_model() {
  local directory="$1" repo="$2" revision="$3" checksum="$4" file
  if model_ready "$model_dir/$directory"; then
    return
  fi
  if [[ -e "$model_dir/$directory" ]]; then
    printf 'Incomplete model directory exists: %s\n' "$model_dir/$directory" >&2
    return 1
  fi
  local source="$temp/$repo"
  mkdir -p "$source"
  for file in config.json generation_config.json tokenizer_config.json vocab.json source.spm target.spm pytorch_model.bin; do
    /usr/bin/curl -fsSL --retry 2 --max-time 300 \
      "https://huggingface.co/Helsinki-NLP/$repo/resolve/$revision/$file?download=true" -o "$source/$file"
  done
  printf '%s  %s\n' "$checksum" "$source/pytorch_model.bin" | /usr/bin/shasum -a 256 -c -
  HF_HUB_OFFLINE=1 "$temp/conversion/bin/ct2-transformers-converter" \
    --model "$source" --output_dir "$temp/$directory" --quantization int8 \
    --copy_files source.spm target.spm
  mv "$temp/$directory" "$model_dir/$directory"
}

install_model eng-mul opus-mt-en-mul 07ab277b060b29b7208dc0a198327eeeea92224d b7d0589b00fb32025948af833778fbbfc6d069683fed3e43c4a4f4f192bd77a0
install_model mul-eng opus-mt-mul-en 848eae0c1676cfce9bb791c200e8228e5a6396ff 33ff438ec37160a105f0700819a5b78a07918e1913fc2f249184b1f46a248e4e
printf 'Offline translation models are ready in %s\n' "$model_dir"
