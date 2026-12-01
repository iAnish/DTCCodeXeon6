#!/usr/bin/env bash
# Benchmark Gemma 2 9B Instruct on this host and record CPU/RAM while it runs.
# Run it on the machine that serves the model (Xeon 6 with vLLM, or the Core Ultra Linux box with OVMS).
#
#   ./tools/run_llm_benchmark.sh                         # Xeon 6 / vLLM: concurrency 1,2,4,8
#   ./tools/run_llm_benchmark.sh --quick                 # 2-minute smoke test
#   ./tools/run_llm_benchmark.sh --concurrency 1,4,8,16 --max-tokens 512 --ignore-eos
#   PROFILE=coreultra ./tools/run_llm_benchmark.sh       # OVMS in Docker on a Core Ultra (Linux)
#
# Any llm_benchmark.py option can be added; see: python3 tools/llm_benchmark.py --help
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="${VENV:-$HERE/.venv-bench}"
PROFILE="${PROFILE:-xeon6}"

if [ "$PROFILE" = "coreultra" ]; then
  DEFAULTS=(--base-url "${LLM_BASE_URL:-http://localhost:8000/v3}" --proc-match ovms --docker-container fleet-ovms)
else
  DEFAULTS=(--base-url "${LLM_BASE_URL:-http://localhost:8000/v1}" --proc-match vllm --docker-container fleet-vllm)
fi

PY=python3
if ! python3 -c "import psutil" 2>/dev/null; then
  if [ ! -x "$VENV/bin/python" ]; then
    echo "Creating $VENV with psutil + matplotlib (one-time) ..."
    python3 -m venv "$VENV" && "$VENV/bin/pip" install -q -r "$HERE/requirements-bench.txt" \
      || { echo "venv failed (sudo apt install python3-venv?) - continuing with /proc sampling"; VENV=""; }
  fi
  [ -n "$VENV" ] && [ -x "$VENV/bin/python" ] && PY="$VENV/bin/python"
fi
# docker stats needs access to the Docker socket; drop the option if this user can't use docker
if ! docker info >/dev/null 2>&1; then DEFAULTS=("${DEFAULTS[@]:0:4}"); fi

exec "$PY" "$HERE/llm_benchmark.py" "${DEFAULTS[@]}" --out-dir "${OUT_DIR:-$HERE/../bench_results/gemma_${PROFILE}_$(date +%Y%m%d_%H%M%S)}" "$@"
