#!/usr/bin/env python3
"""Run only missing/invalid cells from the original random-stress batch.

Default behavior writes a reviewable remaining_manifest.csv and does not run
traffic. Use --execute only after reviewing that manifest. Results are appended
to the original study directory so the standard analyzer can consume the full
paired dataset without copying or rerunning already-valid cells.
"""
import argparse
import csv
import fcntl
import os
import re
import subprocess
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "experiments"))
import run_experiment as core
import run_study as study_runner

DEFAULT_RUN_DIR = os.path.join(
    ROOT, "results", "controller_comparison_random_bg_20261208")
DEFAULT_CONFIG = os.path.join(HERE, "comparison_config.json")
DEFAULT_PILOT_DIR = os.path.join(
    ROOT, "results", "controller_comparison_random_pilot_20261207")
DEFAULT_MANIFEST = os.path.join(HERE, "remaining_manifest.csv")


def read_rows(path):
    with open(path, "r", newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def cell_key(row):
    return (row["mode"], row["burst"], int(row["repetition"]), int(row["seed"]))


def attempt_number(run_id):
    match = re.search(r"_retry(\d+)$", run_id or "")
    return int(match.group(1)) if match else 1


def next_attempt_number(run_dir, key, rows):
    mode, burst, repetition, _seed = key
    stem = "%s_%s_r%02d" % (mode, burst, repetition)
    numbers = [attempt_number(row.get("run_id", "")) for row in rows]
    prefix = re.compile(r"^%s(?:_retry(\d+))?(?:_|\.|$)" % re.escape(stem))
    for name in os.listdir(run_dir):
        match = prefix.match(name)
        if match:
            numbers.append(int(match.group(1)) if match.group(1) else 1)
    return max(numbers or [0]) + 1


def claim_valid(row, run_dir):
    """Apply the random-study attempt audit before counting a cell complete."""
    if row.get("valid") != "1":
        return False
    for suffix in ("_traffic.csv", "_warmup_traffic.csv"):
        traffic_path = os.path.join(run_dir, row["run_id"] + suffix)
        attempts_path = traffic_path + ".attempts.csv"
        errors_path = traffic_path + ".errors.csv"
        if not os.path.isfile(attempts_path):
            return False
        attempts = read_rows(attempts_path)
        if any(item.get("retryable_udp_setup_error") == "1" for item in attempts):
            return False
        if os.path.isfile(errors_path) and read_rows(errors_path):
            return False
    return True


def load_original_design(run_dir):
    manifest_path = os.path.join(run_dir, "run_manifest.csv")
    metrics_path = os.path.join(run_dir, "run_metrics.csv")
    if not os.path.isfile(manifest_path) or not os.path.isfile(metrics_path):
        raise ValueError("original run_manifest.csv and run_metrics.csv are required")
    design = read_rows(manifest_path)
    metrics = read_rows(metrics_path)
    expected = {}
    for row in design:
        key = cell_key(row)
        if key in expected:
            raise ValueError("duplicate key in original run manifest: %r" % (key,))
        expected[key] = row
    valid = set()
    for row in metrics:
        key = cell_key(row)
        if key in expected and claim_valid(row, run_dir):
            valid.add(key)
    return design, metrics, expected, valid


def write_remaining_manifest(path, design, metrics, expected, valid):
    attempts_by_key = {}
    for row in metrics:
        key = cell_key(row)
        attempts_by_key.setdefault(key, []).append(row)
    fields = ["source_order", "mode", "burst", "repetition", "seed",
              "reason", "prior_attempts"]
    pending = []
    for row in design:
        key = cell_key(row)
        if key in valid:
            continue
        previous = attempts_by_key.get(key, [])
        pending.append({
            "source_order": row.get("order", ""),
            "mode": row["mode"], "burst": row["burst"],
            "repetition": row["repetition"], "seed": row["seed"],
            "reason": "invalid_attempts" if previous else "not_run",
            "prior_attempts": len(previous)})
    with open(path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(pending)
    print("Original scheduled cells: %d" % len(expected))
    print("Already valid cells: %d" % len(valid))
    print("Remaining cells: %d" % len(pending))
    for row in pending:
        print("  order=%s %s %s repetition=%s seed=%s reason=%s prior_attempts=%s" %
              (row["source_order"], row["mode"], row["burst"],
               row["repetition"], row["seed"], row["reason"],
               row["prior_attempts"]))
    print("Manifest: %s" % path)
    return path


def append_metrics(path, metrics):
    if not os.path.isfile(path):
        raise ValueError("run_metrics.csv disappeared before append")
    with open(path, "r", newline="", encoding="utf-8") as stream:
        header = next(csv.reader(stream), [])
    if header != core.METRIC_FIELDS:
        raise ValueError("run_metrics.csv header differs from this runner")
    with open(path, "a", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=core.METRIC_FIELDS)
        writer.writerow(metrics)
        stream.flush()
        os.fsync(stream.fileno())


def execute(args):
    if os.geteuid() != 0:
        raise ValueError("--execute must run as root on the ComNetsEmu VM")
    study, core_config = study_runner._load_config(args.config, "main")
    study_runner._pilot_gate(args.pilot_dir, study)
    run_dir = os.path.abspath(args.run_dir)
    lock_stream = open(os.path.join(run_dir, ".remaining_runner.lock"), "a+")
    try:
        fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_stream.close()
        raise ValueError("another remaining-runner process already holds the study lock")
    manifest_path = os.path.abspath(args.manifest)
    if not os.path.isfile(manifest_path):
        raise ValueError("run without --execute first; remaining manifest is missing")

    design, metrics, expected, valid = load_original_design(run_dir)
    planned = read_rows(manifest_path)
    planned_keys = [cell_key(row) for row in planned]
    if len(set(planned_keys)) != len(planned_keys):
        raise ValueError("remaining manifest contains duplicate cells")
    if any(key not in expected for key in planned_keys):
        raise ValueError("remaining manifest contains a cell absent from original design")
    still_missing = set(expected) - valid
    if not still_missing.issubset(set(planned_keys)):
        raise ValueError("study changed after planning; regenerate remaining_manifest.csv")
    work = [row for row in planned if cell_key(row) not in valid]
    if not work:
        print("No remaining invalid or unexecuted cells.")
        return 0

    trace_by_seed = {}
    for row in work:
        seed = int(row["seed"])
        trace = os.path.join(run_dir, "%s_%ds_seed%d.json" %
                             (row["burst"], int(study["duration_s"]), seed))
        if not os.path.isfile(trace):
            raise ValueError("original traffic trace is missing: %s" % trace)
        trace_by_seed[seed] = trace

    rows_by_key = {}
    for row in metrics:
        rows_by_key.setdefault(cell_key(row), []).append(row)

    core.cleanup_stale_topology_processes()
    core._random_stress_original_monitor = core.monitor_timeseries
    core.monitor_timeseries = study_runner._study_monitor
    study_runner._install_strict_udp_attempt_audit()
    os.environ["EAR_STUDY_TRACE_CONFIG"] = os.path.abspath(args.config)
    os.environ["EAR_TRACE_GENERATOR"] = os.path.join(HERE, "generate_trace.py")
    os.environ["EAR_IPERF_UDP_SETUP_RETRIES"] = str(
        int(study.get("replayer", {}).get("udp_setup_retries", 0)))
    os.environ["EAR_IPERF_UDP_SETUP_BACKOFF_MS"] = str(
        int(study.get("replayer", {}).get("udp_setup_retry_backoff_ms", 50)))

    deadline = time.monotonic() + int(args.max_runtime_s)
    stopped_for_budget = False
    completed_now = 0
    metrics_path = os.path.join(run_dir, "run_metrics.csv")
    max_additional_attempts = 1 + int(core_config.get("invalid_retries", 1))
    for index, row in enumerate(work, start=1):
        key = cell_key(row)
        remaining = deadline - time.monotonic()
        minimum_run_budget = int(study["duration_s"]) + 120.0
        if remaining < minimum_run_budget:
            print("Stopping before remaining cell %d/%d: %.1fs left; %.1fs required" %
                  (index, len(work), max(0.0, remaining), minimum_run_budget),
                  flush=True)
            stopped_for_budget = True
            break

        previous = rows_by_key.get(key, [])
        attempt = next_attempt_number(run_dir, key, previous)
        done = False
        for attempt_offset in range(max_additional_attempts):
            attempt_remaining = deadline - time.monotonic()
            if attempt_remaining < minimum_run_budget:
                print("Not starting attempt %d for %s repetition=%s: %.1fs left; "
                      "%.1fs required" %
                      (attempt, row["mode"], row["repetition"],
                       max(0.0, attempt_remaining), minimum_run_budget), flush=True)
                stopped_for_budget = True
                break
            print("[%d/%d] %s %s repetition=%s seed=%s attempt=%d" %
                  (index, len(work), row["mode"], row["burst"],
                   row["repetition"], row["seed"], attempt), flush=True)
            try:
                result = core.run_one(
                    row["mode"], row["burst"], int(row["repetition"]),
                    int(row["seed"]), trace_by_seed[int(row["seed"])],
                    int(study["duration_s"]), int(study["warmup_s"]),
                    run_dir, args.image, attempt, deadline)
            except Exception as exc:
                result, error_path = core.failed_run_metrics(
                    run_dir, row["mode"], row["burst"],
                    int(row["repetition"]), int(row["seed"]),
                    int(study["duration_s"]), int(study["warmup_s"]),
                    attempt, exc)
                with open(error_path, "w", encoding="utf-8") as stream:
                    stream.write(traceback.format_exc())
                print("RUNNER ERROR (%s)" % result["invalid_reason"], flush=True)
            append_metrics(metrics_path, result)
            rows_by_key.setdefault(key, []).append(result)
            if result.get("valid") == 1 or result.get("valid") == "1":
                done = True
                completed_now += 1
                break
            if attempt_offset + 1 < max_additional_attempts:
                print("INVALID (%s); retrying this cell once" %
                      result.get("invalid_reason", "unknown"), flush=True)
            attempt += 1
        if stopped_for_budget:
            break
        if not done:
            print("Cell still has no valid result: %s repetition=%s" %
                  (row["mode"], row["repetition"]), flush=True)

    current_rows = read_rows(metrics_path)
    valid_keys = set(cell_key(row) for row in current_rows
                     if cell_key(row) in expected and claim_valid(row, run_dir))
    remaining = set(expected) - valid_keys
    print("Newly completed valid cells: %d/%d" % (completed_now, len(work)))
    print("Study valid cells: %d/%d; unresolved=%d" %
          (len(valid_keys), len(expected), len(remaining)))
    if stopped_for_budget:
        return 2
    if not remaining:
        print("All scheduled cells are valid; running per-band analysis.", flush=True)
        return subprocess.call([
            sys.executable, os.path.join(HERE, "analyze_study.py"),
            "--stage", "main", "--config", os.path.abspath(args.config),
            "--run-dir", run_dir])
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", default=DEFAULT_RUN_DIR)
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--pilot-dir", default=DEFAULT_PILOT_DIR)
    parser.add_argument("--manifest", default=DEFAULT_MANIFEST,
                        help="remaining-cell manifest path")
    parser.add_argument("--image", default=os.environ.get("EAR_CLIENT_IMAGE", "iperf3:3.7"))
    parser.add_argument("--max-runtime-s", type=int, default=14400,
                        help="execution ceiling for the remaining cells; default 4 hours")
    parser.add_argument("--execute", action="store_true",
                        help="run only cells in remaining_manifest.csv")
    parser.add_argument("--refresh-plan", action="store_true",
                        help="rewrite the manifest from current valid/missing cells")
    args = parser.parse_args()
    if args.max_runtime_s < 720:
        parser.error("--max-runtime-s must be at least 720")
    try:
        run_dir = os.path.abspath(args.run_dir)
        design, metrics, expected, valid = load_original_design(run_dir)
        manifest_path = os.path.abspath(args.manifest)
        if args.execute:
            return execute(args)
        if os.path.exists(manifest_path) and not args.refresh_plan:
            print("Existing manifest preserved: %s" % manifest_path)
            print("Use --refresh-plan to recalculate it from current results.")
            return 0
        write_remaining_manifest(manifest_path, design, metrics, expected, valid)
        return 0
    except (IOError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
