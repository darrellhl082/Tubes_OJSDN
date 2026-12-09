#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
RUN_TAG=${1:-$(date +%Y%m%d_%H%M%S)}
MAX_RUNTIME_S=${2:-14400}
if [[ ! "$RUN_TAG" =~ ^[A-Za-z0-9_-]+$ ]]; then
  echo "Run tag may contain only letters, digits, underscores, and hyphens." >&2
  exit 2
fi
if [[ ! "$MAX_RUNTIME_S" =~ ^[0-9]+$ ]] || (( MAX_RUNTIME_S < 720 )); then
  echo "Runtime ceiling must be an integer of at least 720 seconds." >&2
  exit 2
fi

MANIFEST="$ROOT_DIR/experiments/random_stress_study/remaining_manifest.csv"
RUN_DIR="$ROOT_DIR/results/controller_comparison_random_bg_20261208"
LOG_DIR="$ROOT_DIR/logs"
LOG_FILE="$LOG_DIR/random_stress_remaining_${RUN_TAG}.log"
PID_FILE="$LOG_DIR/random_stress_remaining_${RUN_TAG}.pid"

if [[ ! -f "$MANIFEST" ]]; then
  echo "Remaining manifest is missing. Run run_remaining.py first without --execute." >&2
  exit 2
fi
if [[ -e "$PID_FILE" || -e "$LOG_FILE" ]]; then
  echo "Refusing to reuse existing run tag: $RUN_TAG" >&2
  exit 2
fi

mkdir -p "$LOG_DIR"
sudo -v
nohup sudo -n env \
  EAR_CLIENT_IMAGE=iperf3:3.7 \
  EAR_TOPO_PYTHON=/home/telmat/.venvs/ear-ubuntu24/bin/python \
  python3 "$ROOT_DIR/experiments/random_stress_study/run_remaining.py" \
  --execute \
  --max-runtime-s "$MAX_RUNTIME_S" \
  --run-dir "$RUN_DIR" \
  --config "$ROOT_DIR/experiments/random_stress_study/comparison_config.json" \
  --pilot-dir "$ROOT_DIR/results/controller_comparison_random_pilot_20261207" \
  --manifest "$MANIFEST" \
  > "$LOG_FILE" 2>&1 < /dev/null &
BATCH_PID=$!
printf '%s\n' "$BATCH_PID" > "$PID_FILE"
disown "$BATCH_PID" 2>/dev/null || true

echo "Launched remaining random-stress runs; PID: $BATCH_PID"
echo "Log: $LOG_FILE"
echo "PID file: $PID_FILE"
