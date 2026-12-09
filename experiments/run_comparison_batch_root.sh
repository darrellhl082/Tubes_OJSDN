#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR=${1:?repository root required}
RUN_TAG=${2:?run tag required}
cd "$ROOT_DIR"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "This worker must run as root (launch it through sudo)." >&2
  exit 2
fi

STANDARD_DIR="results/controller_comparison_standard_${RUN_TAG}"
RANDOM_DIR="results/controller_comparison_random_${RUN_TAG}"
STATUS_FILE="logs/controller_comparison_${RUN_TAG}.status"
STATUS_TMP="${STATUS_FILE}.tmp"

write_status() {
  printf '%s\t%s\n' "$(date --iso-8601=seconds)" "$1" > "$STATUS_TMP"
  mv "$STATUS_TMP" "$STATUS_FILE"
}

on_exit() {
  rc=$?
  if [[ "$rc" -ne 0 ]]; then
    write_status "failed_exit_${rc}"
  fi
}
trap on_exit EXIT

check_batch() {
  python3 - "$1" "$2" <<'PY'
import csv
import sys

path, expected = sys.argv[1], int(sys.argv[2])
with open(path, "r", newline="", encoding="utf-8") as stream:
    rows = list(csv.DictReader(stream))
valid = sum(row.get("valid") == "1" for row in rows)
print("metrics rows=%d valid=%d expected=%d" % (len(rows), valid, expected))
if len(rows) != expected or valid != expected:
    raise SystemExit(1)
PY
}

write_status "standard_running"
echo "Starting standard batch: $STANDARD_DIR"
python3 experiments/run_experiment.py \
  --config experiments/comparison_standard.json \
  --output-dir "$STANDARD_DIR"
check_batch "$STANDARD_DIR/run_metrics.csv" 90

echo "Analyzing standard batch"
python3 analysis/analyze_results.py \
  --input "$STANDARD_DIR/run_metrics.csv" \
  --output-dir "$STANDARD_DIR/analysis" \
  --learning-curve results/learning_curve.csv \
  --timeseries-dir "$STANDARD_DIR"

write_status "random_running"
echo "Starting random batch: $RANDOM_DIR"
python3 experiments/random_stress_study/run_study.py \
  --stage main \
  --config experiments/random_stress_study/comparison_config.json \
  --pilot-dir results/controller_comparison_random_pilot_20261207 \
  --output-dir "$RANDOM_DIR"

check_batch "$RANDOM_DIR/run_metrics.csv" 30
echo "Analyzing random batch"
python3 experiments/random_stress_study/analyze_study.py \
  --stage main \
  --config experiments/random_stress_study/comparison_config.json \
  --run-dir "$RANDOM_DIR"

write_status "complete"
echo "Comparison batch complete."
