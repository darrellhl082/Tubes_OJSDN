#!/usr/bin/env python3
"""Audit random-stress validity, per-band traffic, per-link load, and QoS."""
import argparse
import csv
import json
import math
import os
import statistics


def read_csv(path):
    with open(path, "r", newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def percentile(values, pct):
    if not values:
        return ""
    ordered = sorted(values)
    index = max(0, int(math.ceil(pct * len(ordered))) - 1)
    return ordered[index]


def energy_by_band(run_dir, run, bands):
    """Integrate recorded link states over equal measured random-load bands."""
    state_path = os.path.join(run_dir, run["run_id"] + "_states.csv")
    if not os.path.isfile(state_path) or not bands:
        return {}
    duration = float(run.get("replay_wall_s", 0.0) or 0.0)
    if duration <= 0:
        return {}
    band_seconds = duration / float(len(bands))
    links = {}
    for event in read_csv(state_path):
        links.setdefault(event["link"], []).append(
            (float(event["timestamp_s"]), event["state"].lower()))
    if len(links) != 16:
        return {}
    result = {}
    for band_index, band in enumerate(bands):
        left = band_index * band_seconds
        right = (band_index + 1) * band_seconds
        joules = 0.0
        for events in links.values():
            events.sort()
            for index, (start, state) in enumerate(events):
                stop = events[index + 1][0] if index + 1 < len(events) else duration
                overlap = max(0.0, min(stop, right) - max(start, left))
                if overlap:
                    power = 0.5 if state in ("sleep", "sleeping") else 10.0
                    joules += power * overlap
        baseline_j = 16.0 * 10.0 * (right - left)
        result[band] = {"energy_j": joules,
                        "mean_power_w": joules / (right - left),
                        "energy_reduction_ratio": 1.0 - joules / baseline_j}
    return result


def ci95(values):
    if not values:
        return "", "", ""
    mean = statistics.mean(values)
    if len(values) < 2:
        return mean, "", ""
    critical = {2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
                6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262}.get(
                    len(values) - 1, 1.96)
    half = critical * statistics.stdev(values) / math.sqrt(len(values))
    return mean, mean - half, mean + half


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--config", default=os.path.join(os.path.dirname(__file__), "config.json"))
    parser.add_argument("--stage", choices=["pilot", "main"], required=True)
    args = parser.parse_args()
    with open(args.config, "r", encoding="utf-8") as stream:
        study = json.load(stream)
    metrics_path = os.path.join(args.run_dir, "run_metrics.csv")
    trace_seed = int(study[args.stage]["seed_base"]) + 1
    trace_path = os.path.join(
        args.run_dir,
        "random_stress_%ds_seed%d.json" % (int(study["duration_s"]), trace_seed))
    if not os.path.isfile(metrics_path) or not os.path.isfile(trace_path):
        parser.error("run metrics or expected trace is missing")
    metrics = read_csv(metrics_path)
    retry_attempts = []
    retry_attempts_by_run = {}
    attempt_audit_complete = {}
    for run in metrics:
        run_rows = []
        all_present = True
        for suffix in ("_traffic.csv.attempts.csv", "_warmup_traffic.csv.attempts.csv"):
            attempt_path = os.path.join(args.run_dir, run["run_id"] + suffix)
            if not os.path.isfile(attempt_path):
                all_present = False
                continue
            run_rows.extend(read_csv(attempt_path))
        retry_attempts.extend(run_rows)
        retry_attempts_by_run[run["run_id"]] = sum(
            1 for row in run_rows if row.get("retryable_udp_setup_error") == "1")
        attempt_audit_complete[run["run_id"]] = all_present
    trace = json.load(open(trace_path, "r", encoding="utf-8"))["evaluation"]
    bands = list(study["trace"]["load_bands_mbps_per_edge"])
    band_duration = (float(study["duration_s"]) - float(study["warmup_s"])) / len(bands)
    bands_by_second = {str(row["t"]): row.get("load_band", "unlabeled") for row in trace}
    expected_by_band = {band: 0 for band in bands}
    offered_by_band = {band: 0.0 for band in expected_by_band}
    warmup_s = int(study["warmup_s"])
    for trace_row in trace:
        band = trace_row.get("load_band")
        if int(trace_row["t"]) < warmup_s or band not in expected_by_band:
            continue
        matrix = trace_row["matrix_mbps"]
        for src in range(4):
            for dst in range(4):
                if src != dst and float(matrix[src][dst]) > 0.0:
                    expected_by_band[band] += 1
                    offered_by_band[band] += float(matrix[src][dst])
    band_rows = []
    for run in metrics:
        run_id = run["run_id"]
        traffic_path = os.path.join(args.run_dir, run_id + "_traffic.csv")
        error_path = traffic_path + ".errors.csv"
        if not os.path.isfile(traffic_path):
            continue
        traffic = read_csv(traffic_path)
        errors = read_csv(error_path) if os.path.isfile(error_path) else []
        error_keys = set((e.get("second"), e.get("src"), e.get("dst")) for e in errors)
        ping_path = os.path.join(args.run_dir, run_id + "_ping.csv")
        pings = read_csv(ping_path) if os.path.isfile(ping_path) else []
        measured_wall_s = float(run.get("replay_wall_s", 0.0) or 0.0)
        ping_band_seconds = measured_wall_s / float(len(bands)) if bands else 0.0
        for band in bands:
            selected = [row for row in traffic
                        if bands_by_second.get(row["second"]) == band]
            good = [row for row in selected
                    if (row["second"], row["src"], row["dst"]) not in error_keys
                    and int(row.get("packets", 0) or 0) > 0]
            offered = offered_by_band[band]
            achieved = sum(float(row["throughput_mbps"]) for row in good)
            packets = sum(int(row["packets"]) for row in good)
            lost = sum(int(row["lost_packets"]) for row in good)
            jitter = [float(row["jitter_ms"]) for row in good]
            failed = sum(1 for row in selected
                         if (row["second"], row["src"], row["dst"]) in error_keys)
            band_index = bands.index(band)
            ping_left = band_index * ping_band_seconds
            ping_right = (band_index + 1) * ping_band_seconds
            band_latencies = [float(row["latency_ms"]) for row in pings
                              if ping_left <= float(row["measurement_elapsed_s"]) < ping_right]
            band_rows.append({"run_id": run_id, "mode": run["mode"],
                              "repetition": run["repetition"], "seed": run["seed"],
                              "load_band": band, "expected_rows": expected_by_band[band],
                              "observed_rows": len(selected),
                              "valid_samples": len(good), "client_errors": failed,
                              "offered_mbps_sum": offered,
                              "achieved_mbps_sum": achieved,
                              "throughput_delivery_ratio": achieved / offered if offered else "",
                              "packet_drop_ratio": lost / packets if packets else "",
                              "jitter_p95_ms": percentile(jitter, 0.95),
                              "latency_p99_ms": percentile(band_latencies, 0.99)})
    energy_lookup = {run["run_id"]: energy_by_band(args.run_dir, run, bands)
                     for run in metrics}
    for row in band_rows:
        energy = energy_lookup.get(row["run_id"], {}).get(row["load_band"], {})
        row["energy_j"] = energy.get("energy_j", "")
        row["mean_power_w"] = energy.get("mean_power_w", "")
        row["energy_reduction_ratio"] = energy.get("energy_reduction_ratio", "")
    out_path = os.path.join(args.run_dir, "random_stress_per_band.csv")
    fields = ["run_id", "mode", "repetition", "seed", "load_band", "expected_rows", "observed_rows",
              "valid_samples", "client_errors", "offered_mbps_sum", "achieved_mbps_sum",
              "throughput_delivery_ratio", "packet_drop_ratio", "jitter_p95_ms",
              "latency_p99_ms", "energy_j", "mean_power_w", "energy_reduction_ratio"]
    with open(out_path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(band_rows)

    link_rows = []
    for run in metrics:
        path = os.path.join(args.run_dir, run["run_id"] + "_link_timeseries.csv")
        if not os.path.isfile(path):
            continue
        rows = read_csv(path)
        by_link = {}
        for row in rows:
            try:
                elapsed = float(row["measurement_elapsed_s"])
                band_index = min(len(bands) - 1, max(0, int(elapsed / band_duration)))
                band = bands[band_index]
                key = (row["edge"], row["core"], band)
                by_link.setdefault(key, []).append(row)
            except (ValueError, KeyError):
                continue
        for (edge, core, band), samples in sorted(by_link.items()):
            valid_samples = [s for s in samples if s.get("counter_valid") == "1"
                             and s.get("tx_mbps", "") != "" and s.get("rx_mbps", "") != ""]
            link_rows.append({"run_id": run["run_id"], "mode": run["mode"],
                              "seed": run["seed"], "load_band": band,
                              "edge": edge, "core": core,
                              "active_sample_pct": 100.0 * sum(int(s["active"]) for s in samples) / len(samples),
                              "counter_valid_pct": 100.0 * len(valid_samples) / len(samples),
                              "tx_mbps_p95": percentile([float(s["tx_mbps"]) for s in valid_samples], 0.95),
                              "rx_mbps_p95": percentile([float(s["rx_mbps"]) for s in valid_samples], 0.95),
                              "queue_peak_packets": max(int(s["qdisc_backlog_packets"]) for s in samples),
                              "qdisc_drops_delta": max(int(s["qdisc_drops_total"]) for s in samples) - min(int(s["qdisc_drops_total"]) for s in samples),
                              "sample_count": len(samples), "counter_valid_samples": len(valid_samples)})
    link_path = os.path.join(args.run_dir, "random_stress_per_link.csv")
    link_fields = ["run_id", "mode", "seed", "load_band", "edge", "core",
                   "active_sample_pct", "tx_mbps_p95", "rx_mbps_p95",
                   "counter_valid_pct", "queue_peak_packets", "qdisc_drops_delta",
                   "sample_count", "counter_valid_samples"]
    with open(link_path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=link_fields)
        writer.writeheader()
        writer.writerows(link_rows)

    run_audit_rows = []
    valid = []
    for run in metrics:
        retries = retry_attempts_by_run.get(run["run_id"], 0)
        error_rows = []
        for suffix in ("_traffic.csv.errors.csv", "_warmup_traffic.csv.errors.csv"):
            errors_path = os.path.join(args.run_dir, run["run_id"] + suffix)
            if os.path.isfile(errors_path):
                error_rows.extend(read_csv(errors_path))
        valid_for_claims = (run.get("valid") == "1" and retries == 0 and
                            not error_rows and attempt_audit_complete.get(run["run_id"], False))
        reason = []
        if run.get("valid") != "1":
            reason.append("runner_invalid")
        if retries:
            reason.append("udp_setup_retries_break_schedule_alignment")
        if error_rows:
            reason.append("unrecovered_client_errors")
        if not attempt_audit_complete.get(run["run_id"], False):
            reason.append("missing_attempt_audit")
        audit_row = {"run_id": run["run_id"], "recorded_valid": run.get("valid"),
                     "audit_valid": int(valid_for_claims),
                     "retryable_udp_setup_attempts": retries,
                     "unrecovered_client_errors": len(error_rows),
                     "audit_reason": ";".join(reason)}
        run_audit_rows.append(audit_row)
        if valid_for_claims:
            valid.append(run)
    run_audit_path = os.path.join(args.run_dir, "random_stress_run_audit.csv")
    with open(run_audit_path, "w", newline="", encoding="utf-8") as stream:
        fields = ["run_id", "recorded_valid", "audit_valid",
                  "retryable_udp_setup_attempts", "unrecovered_client_errors", "audit_reason"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(run_audit_rows)
    summary = {"stage": args.stage, "metrics_rows": len(metrics),
               "recorded_valid_runs": sum(1 for row in metrics if row.get("valid") == "1"),
               "valid_runs": len(valid), "invalid_runs": len(metrics) - len(valid),
               "udp_client_attempt_rows": len(retry_attempts),
               "udp_setup_retry_attempts": sum(1 for row in retry_attempts
                                                if row.get("retryable_udp_setup_error") == "1"),
               "udp_setup_recovered_attempts": sum(1 for row in retry_attempts
                                                    if row.get("recovered_by_later_attempt") == "1"),
               "per_band_csv": os.path.basename(out_path),
               "per_link_csv": os.path.basename(link_path), "qos": {},
               "run_audit_csv": os.path.basename(run_audit_path),
               "complete_design": False, "energy_by_mode": {}}
    expected_repetitions = int(study[args.stage]["repetitions"])
    expected_modes = set(study["modes"])
    if args.stage == "pilot":
        summary["complete_design"] = (
            len(metrics) == len(expected_modes) and len(valid) == len(expected_modes) and
            {row["mode"] for row in valid} == expected_modes)
    else:
        keys = set((row["mode"], row["seed"]) for row in valid)
        seeds_by_mode = [set(row["seed"] for row in valid if row["mode"] == mode)
                         for mode in expected_modes]
        summary["complete_design"] = (
            len(valid) == expected_repetitions * len(expected_modes) and
            {row["mode"] for row in valid} == expected_modes and
            all(sum(1 for row in valid if row["mode"] == mode) == expected_repetitions
                for mode in expected_modes) and
            all(len(set(row["seed"] for row in valid if row["mode"] == mode)) == expected_repetitions
                for mode in expected_modes) and len(keys) == expected_repetitions * len(expected_modes) and
            all(seeds == seeds_by_mode[0] for seeds in seeds_by_mode[1:]))
    for mode in sorted(expected_modes):
        values = [float(row["energy_reduction_ratio"]) for row in valid
                  if row["mode"] == mode]
        mean, low, high = ci95(values)
        summary["energy_by_mode"][mode] = {"n": len(values), "mean": mean,
                                           "ci95_low": low, "ci95_high": high,
                                           "positive_saving_supported": bool(
                                               values and low != "" and
                                               low > float(study["qos_acceptance"]["energy_saving_ci95_lower_must_exceed"]))}
    by_mode = {}
    for row in valid:
        by_mode.setdefault(row["mode"], []).append(row)
    reference_rows = by_mode.get("always_on", [])
    qos = study["qos_acceptance"]
    for mode, values in sorted(by_mode.items()):
        if mode == "always_on" or not reference_rows:
            continue
        refs = {row["seed"]: row for row in reference_rows}
        pairs = [(row, refs[row["seed"]]) for row in values if row["seed"] in refs]
        lat_delta = [float(row["latency_p99_ms"]) - float(ref["latency_p99_ms"])
                     for row, ref in pairs]
        drop_delta = [float(row["total_drop_ratio"]) - float(ref["total_drop_ratio"])
                      for row, ref in pairs]
        lat_ci = ci95(lat_delta)
        drop_ci = ci95(drop_delta)
        lat_margin = (statistics.mean(float(ref["latency_p99_ms"]) for _, ref in pairs) *
                      float(qos["p99_latency_relative_margin"])) if pairs else 0.0
        drop_margin = float(qos["drop_ratio_absolute_margin"])
        if len(pairs) == 1:
            qos_pass = lat_delta[0] <= lat_margin and drop_delta[0] <= drop_margin
        else:
            qos_pass = bool(pairs and lat_ci[2] <= lat_margin and drop_ci[2] <= drop_margin)
        summary["qos"][mode] = {
            "paired_n": len(pairs), "p99_delta_mean_ms": lat_ci[0],
            "p99_delta_ci95_high_ms": lat_ci[2], "p99_allowed_delta_ms": lat_margin,
            "drop_delta_mean": drop_ci[0], "drop_delta_ci95_high": drop_ci[2],
            "drop_allowed_delta": drop_margin,
            "pass": bool(qos_pass)}
    coverage = True
    coverage_runs = 0
    for run in metrics:
        if run.get("valid") != "1":
            continue
        path = os.path.join(args.run_dir, run["run_id"] + "_link_timeseries.csv")
        if not os.path.isfile(path):
            coverage = False
            continue
        samples = read_csv(path)
        counts = {}
        tx_by_edge_band = {}
        counter_failure = False
        for sample in samples:
            try:
                elapsed = float(sample["measurement_elapsed_s"])
                band = bands[min(len(bands) - 1, int(elapsed / band_duration))]
                key = (sample["edge"], sample["core"], band)
                counts[key] = counts.get(key, 0) + 1
                if sample.get("counter_valid") != "1" or not sample.get("tx_mbps") or not sample.get("rx_mbps"):
                    counter_failure = True
                else:
                    edge_key = (sample["edge"], band)
                    tx_by_edge_band[edge_key] = tx_by_edge_band.get(edge_key, 0.0) + float(sample["tx_mbps"])
            except (ValueError, KeyError, IndexError):
                counter_failure = True
        coverage_runs += 1
        if (len(counts) != 16 * len(bands) or
                min(counts.values() or [0]) < int(band_duration * 0.8) or
                counter_failure or len(tx_by_edge_band) != 4 * len(bands) or
                min(tx_by_edge_band.values() or [0.0]) <= 0.0):
            coverage = False
    summary["per_link_telemetry_runs_checked"] = coverage_runs
    summary["per_link_telemetry_coverage_pass"] = bool(coverage and coverage_runs == len(valid))
    summary_path = os.path.join(args.run_dir, "random_stress_audit.json")
    with open(summary_path, "w", encoding="utf-8") as stream:
        json.dump(summary, stream, indent=2, sort_keys=True)
        stream.write("\n")
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
