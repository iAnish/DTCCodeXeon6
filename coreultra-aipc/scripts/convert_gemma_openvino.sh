#!/usr/bin/env bash
# Convert a Gemma 2 9B checkpoint (base or your fine-tuned, merged model) to OpenVINO IR with
# INT4 weights for the Core Ultra GPU, using optimum-intel + NNCF.
#
#   ./scripts/convert_gemma_openvino.sh <hf-model-id-or-local-path> <output-dir>
#   ./scripts/convert_gemma_openvino.sh google/gemma-2-9b-it models/gemma-2-9b-it-int4-ov
#   ./scripts/convert_gemma_openvino.sh ./gemma2-9b-dtc-merged models/gemma2-9b-dtc-int4-ov
#
# Needs ~40 GB of free RAM+swap during conversion (the BF16 weights are loaded once) and
# ~25 GB of disk. Runs on the CPU; it does not need the GPU or NPU.
set -euo pipefail
SRC=${1:-google/gemma-2-9b-it}
OUT=${2:-models/gemma-2-9b-it-int4-ov}
VENV=${VENV:-.venv-convert}

if [ ! -d "$VENV" ]; then
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install --upgrade pip
  "$VENV/bin/pip" install "optimum-intel[openvino]" nncf
fi
[ -n "${HF_TOKEN:-}" ] && export HF_TOKEN

# INT4 symmetric, group size 128, all layers compressed: the usual setting for LLMs on Intel GPUs.
"$VENV/bin/optimum-cli" export openvino \
  --model "$SRC" \
  --task text-generation-with-past \
  --weight-format int4 --sym --group-size 128 --ratio 1.0 \
  --trust-remote-code \
  "$OUT"

echo "Converted model in $OUT:"
ls -lh "$OUT" | head -20
echo "Quick test (optional):  $VENV/bin/pip install openvino-genai && $VENV/bin/python -c \"import openvino_genai as g; p=g.LLMPipeline('$OUT','GPU'); print(p.generate('What does P0171 mean?', max_new_tokens=60))\""
