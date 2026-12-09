#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
RUN_TAG=${1:?Usage: launch_comparison_batch.sh UNIQUE_RUN_TAG}
if [[ ! "$RUN_TAG" =~ ^[A-Za-z0-9_-]+$ ]]; then
  echo "Run tag may contain only letters, digits, underscores, and hyphens." >&2
  exit 2
fi

STANDARD_DIR="$ROOT_DIR/results/controller_comparison_standard_${RUN_TAG}"
RANDOM_DIR="$ROOT_DIR/results/controller_comparison_random_${RUN_TAG}"
LOG_DIR="$ROOT_DIR/logs"
LOG_FILE="$LOG_DIR/controller_comparison_${RUN_TAG}.log"
PID_FILE="$LOG_DIR/controller_comparison_${RUN_TAG}.pid"

for path in "$STANDARD_DIR" "$RANDOM_DIR"; do
  if [[ -e "$path" ]]; then
    echo "Refusing to reuse existing output directory: $path" >&2
    exit 2
  fi
done
if [[ -e "$PID_FILE" ]]; then
  old_pid=$(cat "$PID_FILE")
  if ps -p "$old_pid" -o args= 2>/dev/null | grep -q 'run_comparison_batch_root.sh'; then
    echo "A batch with PID $old_pid appears to be running." >&2
    exit 2
  fi
fi

mkdir -p "$LOG_DIR"
sudo -v
nohup sudo -n env \
  EAR_CLIENT_IMAGE=iperf3:3.7 \
  EAR_TOPO_PYTHON=/home/telmat/.venvs/ear-ubuntu24/bin/python \
  bash "$ROOT_DIR/experiments/run_comparison_batch_root.sh" "$ROOT_DIR" "$RUN_TAG" \
  > "$LOG_FILE" 2>&1 < /dev/null &
BATCH_PID=$!
printf '%s\n' "$BATCH_PID" > "$PID_FILE"
disown "$BATCH_PID" 2>/dev/null || true

echo "Launched PID: $BATCH_PID"
echo "Log: $LOG_FILE"
echo "Status: $LOG_DIR/controller_comparison_${RUN_TAG}.status"
echo "Standard output: $STANDARD_DIR"
echo "Random output: $RANDOM_DIR"
