#!/usr/bin/env python3
"""Summarize Gate 7 repetitions and export four headless PNG figures."""
import argparse
import csv
import math
import os
import statistics
import glob

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


METRICS = ["energy_reduction_ratio", "qdisc_overflow_drops", "total_drop_ratio",
           "latency_mean_ms", "latency_p95_ms", "latency_p99_ms",
           "link_flapping_count", "wake_up_delay_ms", "throughput_mean_mbps",
           "cpu_mean_pct", "cpu_peak_pct", "cpu_sustained_peak_30s_pct",
           "replay_wall_s", "offered_mean_mbps", "throughput_delivery_ratio",
           "replay_lateness_p95_ms", "client_runtime_p95_s",
           "queue_mean_packets", "queue_p95_packets", "queue_peak_mean_packets"]
NONNEGATIVE_METRICS = set(METRICS) - {"energy_reduction_ratio", "latency_mean_ms",
                                     "latency_p95_ms", "latency_p99_ms", "cpu_mean_pct",
                                     "cpu_peak_pct", "cpu_sustained_peak_30s_pct"}
T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
       6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
       11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131,
       16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086,
       25: 2.060, 30: 2.042}


def ci95(values):
    if not values:
        return 0.0, 0.0, 0.0
    mean = statistics.mean(values)
    if len(values) < 2:
        return mean, mean, mean
    df = len(values) - 1
    critical = T95.get(df, 1.96 if df > 30 else 2.0)
    half = critical * statistics.stdev(values) / math.sqrt(len(values))
    return mean, mean - half, mean + half


def beta_cf(a, b, x):
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    d = 1e-30 if abs(d) < 1e-30 else d
    d = 1.0 / d
    h = d
    for m in range(1, 201):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1e-30 if abs(d) < 1e-30 else d
        c = 1.0 + aa / c
        c = 1e-30 if abs(c) < 1e-30 else c
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1e-30 if abs(d) < 1e-30 else d
        c = 1.0 + aa / c
        c = 1e-30 if abs(c) < 1e-30 else c
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-7:
            break
    return h


def regularized_beta(x, a, b):
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                     + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * beta_cf(a, b, x) / a
    return 1.0 - front * beta_cf(b, a, 1.0 - x) / b


def paired_ttest(left, right):
    diffs = [a - b for a, b in zip(left, right)]
    if len(diffs) < 2:
        return "", "", len(diffs), "insufficient_pairs"
    mean = statistics.mean(diffs)
    sd = statistics.stdev(diffs)
    if sd <= 1e-12 * max(1.0, abs(mean)):
        if mean:
            return "", "", len(diffs), "constant_nonzero_difference_test_not_estimable"
        return 0.0, 1.0, len(diffs), "constant_zero_difference"
    t_value = mean / (sd / math.sqrt(len(diffs)))
    df = len(diffs) - 1
    p_value = regularized_beta(df / (df + t_value * t_value), df / 2.0, 0.5)
    return t_value, p_value, len(diffs), "ok"


def read_csv(path):
    with open(path, "r", newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="results/experiment/run_metrics.csv")
    parser.add_argument("--output-dir", default="results/analysis")
    parser.add_argument("--learning-curve", default="results/learning_curve.csv")
    parser.add_argument("--timeseries-dir", default=None,
                        help="defaults to the directory containing --input")
    parser.add_argument("--timeseries-run", default=None,
                        help="optional run_id for the representative time series")
    args = parser.parse_args()
    rows = [row for row in read_csv(args.input) if row.get("valid", "1") == "1"]
    if not rows:
        parser.error("no valid run rows found")
    timeseries_dir = args.timeseries_dir or os.path.dirname(os.path.abspath(args.input))
    # Backfill queue summaries for older metric CSVs from their recorded
    # timeseries, without changing the source experiment data.
    for row in rows:
        if "queue_mean_packets" in row:
            continue
        path = os.path.join(timeseries_dir, row.get("run_id", "") + "_timeseries.csv")
        if not os.path.exists(path):
            continue
        values = [float(item["mean_queue_packets"]) for item in read_csv(path)
                  if item.get("mean_queue_packets", "") != ""]
        if values:
            ordered = sorted(values)
            p95_index = max(0, int(math.ceil(0.95 * len(ordered))) - 1)
            row["queue_mean_packets"] = str(statistics.mean(values))
            row["queue_p95_packets"] = str(ordered[p95_index])
            row["queue_peak_mean_packets"] = str(max(values))
    os.makedirs(args.output_dir, exist_ok=True)
    all_rows = read_csv(args.input)
    by_key = {}
    duplicate_keys = []
    for row in rows:
        key = (row.get("mode"), row.get("burst"), row.get("repetition"))
        if key in by_key:
            duplicate_keys.append(key)
        by_key[key] = row
    paired_seed_mismatches = []
    seed_groups = {}
    mode_groups = {}
    for row in rows:
        group_key = (row.get("burst"), row.get("repetition"))
        seed_groups.setdefault(group_key, set()).add(row.get("seed"))
        mode_groups.setdefault(group_key, set()).add(row.get("mode"))
    paired_seed_mismatches = [key for key, values in seed_groups.items() if len(values) > 1]
    expected_modes = set(row.get("mode") for row in rows)
    incomplete_mode_groups = [key for key, values in mode_groups.items()
                              if values != expected_modes]
    with open(os.path.join(args.output_dir, "input_audit.csv"), "w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["check", "value"])
        writer.writerow(["input_rows", len(all_rows)])
        writer.writerow(["valid_rows", len(rows)])
        writer.writerow(["invalid_rows", len(all_rows) - len(rows)])
        writer.writerow(["duplicate_valid_mode_burst_repetition_keys", len(duplicate_keys)])
        writer.writerow(["paired_seed_mismatch_groups", len(paired_seed_mismatches)])
        writer.writerow(["incomplete_mode_groups", len(incomplete_mode_groups)])
    if duplicate_keys or paired_seed_mismatches or incomplete_mode_groups:
        parser.error("input pairing audit failed; see input_audit.csv")
    available_metrics = [metric for metric in METRICS if metric in rows[0]]
    missing_metrics = sorted(set(METRICS) - set(available_metrics))
    if missing_metrics:
        print("Input lacks newer metrics (skipped): %s" % ", ".join(missing_metrics))
    modes = sorted(set(row["mode"] for row in rows))
    bursts = sorted(set(row["burst"] for row in rows))

    summary_path = os.path.join(args.output_dir, "summary_ci95.csv")
    with open(summary_path, "w", newline="", encoding="utf-8") as stream:
        fields = ["mode", "burst", "metric", "n", "mean", "ci95_low", "ci95_high"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for mode in modes:
            for burst in bursts:
                group = [row for row in rows if row["mode"] == mode and row["burst"] == burst]
                for metric in available_metrics:
                    values = [float(row[metric]) for row in group]
                    mean, low, high = ci95(values)
                    if metric in NONNEGATIVE_METRICS:
                        low = max(0.0, low)
                    writer.writerow({"mode": mode, "burst": burst, "metric": metric,
                                     "n": len(values), "mean": mean,
                                     "ci95_low": low, "ci95_high": high})

    paired_rows = []
    for burst in bursts:
        by_mode = {}
        for row in rows:
            if row["burst"] == burst and row["mode"] in ("micro_agent", "central_greedy"):
                by_mode.setdefault(row["mode"], {})[row["repetition"]] = row
        common = sorted(set(by_mode.get("micro_agent", {})) & set(by_mode.get("central_greedy", {})))
        for metric in ("energy_reduction_ratio", "latency_p99_ms"):
            left = [float(by_mode["micro_agent"][rep][metric]) for rep in common]
            right = [float(by_mode["central_greedy"][rep][metric]) for rep in common]
            t_value, p_value, n, test_status = paired_ttest(left, right)
            paired_rows.append({"burst": burst, "metric": metric, "n_pairs": n,
                                "paired_t": t_value, "p_value_two_sided": p_value,
                                "test_status": test_status})
    with open(os.path.join(args.output_dir, "paired_ttest_c_vs_b.csv"), "w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=["burst", "metric", "n_pairs",
                                   "paired_t", "p_value_two_sided", "test_status"])
        writer.writeheader()
        writer.writerows(paired_rows)

    # Compare requested actions from paired Micro-Agent and Ablation runs.
    # This is an outcome-level agreement measure: states can diverge because
    # the policies change the network differently, so it is not a causal Q test.
    root = os.path.dirname(os.path.abspath(args.input))
    policy_path = os.path.join(args.output_dir, "paired_policy_actions.csv")
    policy_rows = []
    for burst in bursts:
        for repetition in sorted(set(row["repetition"] for row in rows
                                     if row["burst"] == burst)):
            q_run = by_key.get(("micro_agent", burst, repetition), {})
            a_run = by_key.get(("ablation", burst, repetition), {})
            q_path = os.path.join(root, q_run.get("run_id", "") + "_actions.csv")
            a_path = os.path.join(root, a_run.get("run_id", "") + "_actions.csv")
            if not os.path.exists(q_path) or not os.path.exists(a_path):
                continue
            q_actions = {(r["timestamp"], r["link"]): r["raw_action"]
                         for r in read_csv(q_path) if r.get("raw_action") and
                         r.get("phase", "measurement") == "measurement"}
            a_actions = {(r["timestamp"], r["link"]): r["raw_action"]
                         for r in read_csv(a_path) if r.get("raw_action") and
                         r.get("phase", "measurement") == "measurement"}
            common = sorted(set(q_actions) & set(a_actions))
            agree = sum(q_actions[key] == a_actions[key] for key in common)
            expected_actions = int(float(q_run.get("duration_s", 0) or 0) * 16)
            coverage = 100.0 * len(common) / expected_actions if expected_actions else 0.0
            policy_rows.append({"burst": burst, "repetition": repetition,
                                "expected_cycle_links": expected_actions,
                                "matched_cycle_links": len(common),
                                "coverage_pct": coverage,
                                "action_agreement_pct": (100.0 * agree / len(common)
                                                          if common and coverage >= 70.0 else "")})
    with open(policy_path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=["burst", "repetition",
                                   "expected_cycle_links", "matched_cycle_links",
                                   "coverage_pct", "action_agreement_pct"])
        writer.writeheader(); writer.writerows(policy_rows)

    # Summarize Q-agent diagnostics separately from run-level QoS metrics.
    q_rows = []
    valid_run_ids = set(row.get("run_id", "") for row in rows)
    for path in glob.glob(os.path.join(root, "micro_agent_*_q_diagnostics.csv")):
        run = os.path.basename(path).replace("_q_diagnostics.csv", "")
        if run not in valid_run_ids:
            continue
        for row in read_csv(path):
            row["run_id"] = run
            q_rows.append(row)
    q_summary_path = os.path.join(args.output_dir, "q_diagnostics_summary.csv")
    q_fields = ["run_id", "edge", "steps", "policy_steps", "raw_vs_greedy_diff_pct",
                "guardrail_override_pct", "cooperative_denial_pct", "q_stdev",
                "visited_state_count", "visited_state_spread_mean",
                "visited_state_near_equal_pct", "diagnostic_interpretation"]
    with open(q_summary_path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=q_fields, extrasaction="ignore")
        writer.writeheader()
        for row in q_rows:
            row["diagnostic_interpretation"] = (
                "epsilon=0 deterministic same-Q-table comparison; not a Q-vs-ablation test")
        writer.writerows(q_rows)

    print("Mode C cases not superior to Central Greedy (energy saving not higher or P99 latency higher):")
    for burst in bursts:
        by_mode = {}
        for row in rows:
            if row["burst"] == burst and row["mode"] in ("micro_agent", "central_greedy"):
                by_mode.setdefault(row["mode"], {})[row["repetition"]] = row
        common = sorted(set(by_mode.get("micro_agent", {})) & set(by_mode.get("central_greedy", {})))
        for repetition in common:
            agent = by_mode["micro_agent"][repetition]
            greedy = by_mode["central_greedy"][repetition]
            if (float(agent["energy_reduction_ratio"]) <= float(greedy["energy_reduction_ratio"])
                    or float(agent["latency_p99_ms"]) > float(greedy["latency_p99_ms"])):
                print("  burst=%s repetition=%s: C energy=%.4f P99=%.3f; B energy=%.4f P99=%.3f" %
                      (burst, repetition, float(agent["energy_reduction_ratio"]),
                       float(agent["latency_p99_ms"]), float(greedy["energy_reduction_ratio"]),
                       float(greedy["latency_p99_ms"])))

    # 1) Energy saving versus P99 latency.
    fig, ax = plt.subplots(figsize=(8, 5))
    for mode in modes:
        selected = [row for row in rows if row["mode"] == mode]
        ax.scatter([float(row["latency_p99_ms"]) for row in selected],
                   [float(row["energy_reduction_ratio"]) for row in selected],
                   label=mode, alpha=0.7)
    ax.set_xlabel("P99 latency (ms)"); ax.set_ylabel("Energy reduction ratio")
    ax.grid(True, alpha=0.3); ax.legend(); fig.tight_layout()
    fig.savefig(os.path.join(args.output_dir, "energy_vs_p99.png"), dpi=220); plt.close(fig)

    # 2) A run's active-link count, power and mean queue series.
    series_files = []
    if os.path.isdir(timeseries_dir):
        series_files = sorted(os.path.join(timeseries_dir, name)
                              for name in os.listdir(timeseries_dir)
                              if name.endswith("_timeseries.csv") and
                              (args.timeseries_run is None or
                               os.path.basename(name).startswith(args.timeseries_run + "_")))
    else:
        print("Timeseries directory not found: %s" % timeseries_dir)
    if series_files:
        series = read_csv(series_files[0])
        # New collector files contain only replay-window samples. For older
        # files, trim leading/trailing no-topology samples conservatively.
        if series and "phase" in series[0]:
            series = [row for row in series if row.get("phase") == "replay"]
        elif series:
            live = [i for i, row in enumerate(series)
                    if int(float(row.get("active_links", 0))) > 0]
            if live:
                series = series[min(live):max(live) + 1]
        fig, axes = plt.subplots(3, 1, figsize=(9, 8), sharex=True)
        x = [float(row["timestamp_s"]) for row in series]
        for axis, field, label in zip(axes, ["active_links", "power_w", "mean_queue_packets"],
                                      ["Active links", "Virtual power (W)", "Mean queue (packets)"]):
            axis.plot(x, [float(row[field]) for row in series]); axis.set_ylabel(label); axis.grid(True, alpha=0.3)
        axes[-1].set_xlabel("Elapsed seconds"); fig.tight_layout()
        fig.savefig(os.path.join(args.output_dir, "run_timeseries.png"), dpi=220); plt.close(fig)
    else:
        print("No per-run timeseries files found; skipped run_timeseries.png")

    # 3) Drop and link flapping by mode/burst.
    fig, axes = plt.subplots(1, 2, figsize=(12, 5))
    present_bursts = [burst for burst in bursts
                      if any(row["burst"] == burst for row in rows)]
    labels = ["%s\n%s" % (mode, burst) for burst in present_bursts for mode in modes]
    selected = [(mode, burst) for burst in present_bursts for mode in modes]
    drop_values, flap_values = [], []
    for mode, burst in selected:
        group = [row for row in rows if row["mode"] == mode and row["burst"] == burst]
        drop_values.append(statistics.mean(float(row["total_drop_ratio"]) for row in group))
        flap_values.append(statistics.mean(float(row["link_flapping_count"]) for row in group))
    axes[0].bar(range(len(labels)), drop_values); axes[0].set_title("Total drop ratio")
    axes[1].bar(range(len(labels)), flap_values); axes[1].set_title("Link flapping count")
    for axis in axes:
        axis.set_xticks(range(len(labels))); axis.set_xticklabels(labels, rotation=70, ha="right"); axis.grid(axis="y", alpha=0.3)
    fig.tight_layout(); fig.savefig(os.path.join(args.output_dir, "drops_flapping.png"), dpi=220); plt.close(fig)

    # 4) Q-learning reward by episode.
    if os.path.exists(args.learning_curve):
        learning = read_csv(args.learning_curve)
        fig, ax = plt.subplots(figsize=(8, 5))
        ax.plot([int(row["episode"]) for row in learning],
                [float(row["mean_reward"]) for row in learning])
        ax.set_xlabel("Episode"); ax.set_ylabel("Mean reward"); ax.grid(True, alpha=0.3)
        fig.tight_layout(); fig.savefig(os.path.join(args.output_dir, "q_learning_curve.png"), dpi=220); plt.close(fig)
    print("Summary: %s" % summary_path)
    print("Paired test: %s" % os.path.join(args.output_dir, "paired_ttest_c_vs_b.csv"))


if __name__ == "__main__":
    main()
