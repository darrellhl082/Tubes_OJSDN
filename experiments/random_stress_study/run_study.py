#!/usr/bin/env python3
"""Run the separate Random Stress study protocol using the Gate 7 testbed."""
import argparse
import csv
import json
import os
import re
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "experiments"))
import run_experiment as core


def _qdisc_snapshot():
    output = subprocess.check_output(["tc", "-s", "qdisc", "show"],
                                     stderr=subprocess.DEVNULL,
                                     universal_newlines=True)
    result = {}
    device = None
    for line in output.splitlines():
        if line.startswith("qdisc "):
            match = re.search(r"(?:^|\s)dev\s+(\S+)", line)
            device = match.group(1) if match else None
            if device:
                result.setdefault(device, {"backlog_packets": 0, "drops": 0})
        if device:
            backlog = re.search(r"\bbacklog\s+\S+\s+(\d+)p", line)
            dropped = re.search(r"\bdropped\s+(\d+)", line)
            if backlog:
                result[device]["backlog_packets"] = int(backlog.group(1))
            if dropped:
                result[device]["drops"] += int(dropped.group(1))
    return result


def _parse_ovs_dump(switch, output):
    result = {}
    blocks = re.split(r"\n(?=\s*port\s)", output)
    for block in blocks:
        port_match = (re.search(r"\bport\s+(\d+)\b", block) or
                      re.search(r"^\s*(\d+)\([^)]*\):", block))
        if not port_match:
            continue
        rx = re.search(r"rx pkts=\d+, bytes=(\d+)", block)
        tx = re.search(r"tx pkts=\d+, bytes=(\d+)", block)
        if rx and tx:
            result[(switch, int(port_match.group(1)))] = {
                "rx_bytes": int(rx.group(1)), "tx_bytes": int(tx.group(1))}
    return result


def _ovs_snapshot():
    result = {}
    for edge in range(1, 5):
        switch = "e%d" % edge
        output = subprocess.check_output(
            ["ovs-ofctl", "-O", "OpenFlow13", "dump-ports", switch],
            stderr=subprocess.DEVNULL, universal_newlines=True)
        result.update(_parse_ovs_dump(switch, output))
    return result


def _active_interfaces():
    output = subprocess.check_output(["ip", "-o", "link", "show"],
                                     stderr=subprocess.DEVNULL,
                                     universal_newlines=True)
    active = set()
    for line in output.splitlines():
        parts = line.split(":", 2)
        if len(parts) < 3:
            continue
        interface = parts[1].strip().split("@", 1)[0]
        flags = re.search(r"<([^>]*)>", parts[2])
        if flags and "UP" in flags.group(1).split(","):
            active.add(interface)
    return active


def _link_monitor(path, stop_event, measurement_start, measurement_end, started):
    """Write independent per-edge/core link counters during measured replay."""
    link_path = path[:-len("_timeseries.csv")] + "_link_timeseries.csv"
    fields = ["measurement_elapsed_s", "edge", "core", "edge_port", "active",
              "counter_valid",
              "tx_mbps", "rx_mbps", "qdisc_backlog_packets", "qdisc_drops_total"]
    previous = {}
    base_time = None
    with open(link_path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        stream.flush()
        while not stop_event.is_set() and not measurement_end.is_set():
            if not measurement_start.wait(0.1):
                continue
            if base_time is None:
                base_time = time.monotonic()
            sample_start = time.monotonic()
            try:
                ovs = _ovs_snapshot()
                qdisc = _qdisc_snapshot()
                active_interfaces = _active_interfaces()
                elapsed = max(0.0, sample_start - base_time)
                for edge in range(1, 5):
                    switch = "e%d" % edge
                    for core in range(1, 5):
                        port = core + 1
                        counters = ovs.get((switch, port), {})
                        key = (switch, port)
                        old = previous.get(key, counters)
                        interval = max(0.001, sample_start - old.get("sample_time", sample_start))
                        valid_counter = "tx_bytes" in counters and "rx_bytes" in counters
                        if valid_counter:
                            tx_mbps = max(0, counters["tx_bytes"] - old.get("tx_bytes", counters["tx_bytes"])) * 8.0 / interval / 1000000.0
                            rx_mbps = max(0, counters["rx_bytes"] - old.get("rx_bytes", counters["rx_bytes"])) * 8.0 / interval / 1000000.0
                            current = dict(counters)
                            current["sample_time"] = sample_start
                            previous[key] = current
                        else:
                            tx_mbps = ""
                            rx_mbps = ""
                        interface = "%s-eth%d" % (switch, port)
                        queue = qdisc.get(interface, {})
                        writer.writerow({"measurement_elapsed_s": "%.3f" % elapsed,
                                         "edge": switch, "core": "c%d" % core,
                                         "edge_port": port,
                                         "active": int(interface in active_interfaces),
                                         "counter_valid": int(valid_counter),
                                         "tx_mbps": "%.6f" % tx_mbps if valid_counter else "",
                                         "rx_mbps": "%.6f" % rx_mbps if valid_counter else "",
                                         "qdisc_backlog_packets": queue.get("backlog_packets", 0),
                                         "qdisc_drops_total": queue.get("drops", 0)})
                stream.flush()
            except (OSError, subprocess.SubprocessError, ValueError):
                # Keep the standard Gate 7 collector running; analyzer records
                # missing per-link samples as a study-integrity warning.
                pass
            remaining = 1.0 - (time.monotonic() - sample_start)
            if remaining > 0:
                measurement_end.wait(remaining)


def _study_monitor(path, stop_event, measurement_start, measurement_end, started):
    """Preserve standard metrics and add a separate per-link telemetry file."""
    standard = threading.Thread(target=core._random_stress_original_monitor,
                                args=(path, stop_event, measurement_start,
                                      measurement_end, started), daemon=True)
    links = threading.Thread(target=_link_monitor,
                             args=(path, stop_event, measurement_start,
                                   measurement_end, started), daemon=True)
    standard.start()
    links.start()
    standard.join()
    links.join()


def _install_strict_udp_attempt_audit():
    """Reject runs if a UDP setup retry shifted any flow off its scheduled tick."""
    original = core.collect_metrics

    def collect_with_attempt_audit(*args, **kwargs):
        metrics = original(*args, **kwargs)
        replay_csv = kwargs.get("replay_csv")
        warmup_csv = kwargs.get("warmup_csv")
        if replay_csv is None and len(args) > 6:
            replay_csv = args[6]
        if warmup_csv is None and len(args) > 7:
            warmup_csv = args[7]
        total_retries = 0
        missing_audits = []
        for traffic_path in (replay_csv, warmup_csv):
            if not traffic_path:
                continue
            attempt_path = traffic_path + ".attempts.csv"
            if not os.path.isfile(attempt_path):
                missing_audits.append(os.path.basename(attempt_path))
                continue
            with open(attempt_path, "r", newline="", encoding="utf-8") as stream:
                attempts = csv.DictReader(stream)
                total_retries += sum(
                    1 for row in attempts
                    if row.get("retryable_udp_setup_error") == "1")
        reasons = []
        if total_retries:
            reasons.append("udp_setup_retries_break_schedule_alignment_%d" % total_retries)
        if missing_audits:
            reasons.append("missing_client_attempt_audit")
        if reasons:
            metrics["valid"] = 0
            metrics["invalid_reason"] = ";".join(
                filter(None, [metrics.get("invalid_reason", ""), ";".join(reasons)]))
        return metrics

    core.collect_metrics = collect_with_attempt_audit


def _load_config(path, stage):
    with open(path, "r", encoding="utf-8") as stream:
        study = json.load(stream)
    if (int(study["pilot"]["max_runtime_s"]) + int(study["main"]["max_runtime_s"])
            > int(study["campaign_max_runtime_s"])):
        raise ValueError("pilot and main runtime budgets exceed campaign_max_runtime_s")
    if int(study["duration_s"]) <= int(study["warmup_s"]):
        raise ValueError("duration_s must exceed warmup_s")
    replayer = study.get("replayer", {})
    if (int(replayer.get("udp_setup_retries", 0)) < 0 or
            int(replayer.get("udp_setup_retries", 0)) > 2 or
            int(replayer.get("udp_setup_retry_backoff_ms", 50)) < 0 or
            int(replayer.get("udp_setup_retry_backoff_ms", 50)) > 1000):
        raise ValueError("invalid bounded iperf UDP setup retry settings")
    stage_config = study[stage]
    core_config = {
        "modes": study["modes"], "burst_levels": study["burst_levels"],
        "repetitions": stage_config["repetitions"],
        "seed_base": stage_config["seed_base"],
        "schedule_seed": stage_config["schedule_seed"],
        "duration_s": study["duration_s"], "warmup_s": study["warmup_s"],
        "invalid_retries": stage_config["invalid_retries"],
        "max_runtime_s": stage_config["max_runtime_s"]
    }
    return study, core_config


def _pilot_gate(pilot_dir, study):
    metrics_path = os.path.join(pilot_dir, "run_metrics.csv")
    if not os.path.isfile(metrics_path):
        raise ValueError("pilot run_metrics.csv is missing")
    with open(metrics_path, "r", newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    expected_modes = set(study["modes"])
    actual = [row for row in rows if row.get("valid") == "1"]
    if (len(rows) != len(expected_modes) or len(actual) != len(expected_modes) or
            {row.get("mode") for row in actual} != expected_modes):
        raise ValueError("pilot gate requires exactly one valid run for each configured mode")
    if len(set(row["seed"] for row in actual)) != 1:
        raise ValueError("pilot gate requires one common paired seed across all modes")
    reference = next(row for row in actual if row["mode"] == "always_on")
    qos = study["qos_acceptance"]
    bands = list(study["trace"]["load_bands_mbps_per_edge"])
    band_duration = (float(study["duration_s"]) - float(study["warmup_s"])) / len(bands)
    latency_limit = float(reference["latency_p99_ms"]) * (1.0 + float(qos["p99_latency_relative_margin"]))
    drop_limit = float(reference["total_drop_ratio"]) + float(qos["drop_ratio_absolute_margin"])
    for row in actual:
        if (not qos.get("p99_is_informational", False) and
                float(row["latency_p99_ms"]) > latency_limit):
            raise ValueError("pilot QoS gate failed P99 latency for %s" % row["mode"])
        if float(row["total_drop_ratio"]) > drop_limit:
            raise ValueError("pilot QoS gate failed packet drop margin for %s" % row["mode"])
        link_path = os.path.join(pilot_dir, row["run_id"] + "_link_timeseries.csv")
        if not os.path.isfile(link_path):
            raise ValueError("pilot per-link telemetry missing for %s" % row["mode"])
        with open(link_path, "r", newline="", encoding="utf-8") as stream:
            telemetry = list(csv.DictReader(stream))
        by_link_band = {}
        tx_by_edge_band = {}
        for sample in telemetry:
            try:
                elapsed = float(sample["measurement_elapsed_s"])
                band = bands[min(len(bands) - 1, int(elapsed / band_duration))]
                key = (sample["edge"], sample["core"], band)
                by_link_band[key] = by_link_band.get(key, 0) + 1
                if sample.get("counter_valid") != "1":
                    raise ValueError("invalid OVS port counter")
                tx = float(sample["tx_mbps"])
                float(sample["rx_mbps"])
                edge_key = (sample["edge"], band)
                tx_by_edge_band[edge_key] = tx_by_edge_band.get(edge_key, 0.0) + tx
            except (ValueError, KeyError, IndexError):
                raise ValueError("pilot has missing or malformed per-link counters for %s" % row["mode"])
        minimum_samples = int(band_duration * 0.8)
        if (len(by_link_band) != 16 * len(bands) or
                min(by_link_band.values() or [0]) < minimum_samples):
            raise ValueError("pilot per-link telemetry coverage below 80%% for %s" % row["mode"])
        if len(tx_by_edge_band) != 4 * len(bands) or min(tx_by_edge_band.values() or [0.0]) <= 0.0:
            raise ValueError("pilot has no advancing TX counters for an edge/load band in %s" % row["mode"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=["pilot", "main"], required=True)
    parser.add_argument("--config", default=os.path.join(HERE, "config.json"))
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--pilot-dir", help="required for --stage main")
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--smoke-seconds", type=int,
                        help="short Always-On-only simulation; total duration including warm-up, 20-120 seconds")
    parser.add_argument("--image", default=os.environ.get("EAR_CLIENT_IMAGE", "iperf3:3.7"))
    args = parser.parse_args()
    try:
        study, core_config = _load_config(args.config, args.stage)
    except (IOError, OSError, ValueError, KeyError, TypeError) as exc:
        parser.error("invalid study config: %s" % exc)
    if args.stage == "main":
        if not args.pilot_dir:
            parser.error("--stage main requires --pilot-dir with an accepted pilot")
        if os.path.abspath(args.pilot_dir) == os.path.abspath(args.output_dir):
            parser.error("pilot and main output directories must be different")
        try:
            _pilot_gate(args.pilot_dir, study)
        except (IOError, OSError, ValueError, KeyError, StopIteration) as exc:
            parser.error("pilot gate: %s" % exc)
    if args.smoke_seconds is not None:
        if args.stage != "pilot" or args.smoke_seconds < 20 or args.smoke_seconds > 120:
            parser.error("--smoke-seconds is pilot-only and must be between 20 and 120")
        core_config.update({"modes": ["always_on"], "repetitions": 1,
                            "duration_s": args.smoke_seconds, "warmup_s": 5,
                            "invalid_retries": 0,
                            "max_runtime_s": args.smoke_seconds + 180})
    os.makedirs(args.output_dir, exist_ok=True)
    if not args.plan_only and os.path.exists(os.path.join(args.output_dir, "run_metrics.csv")):
        parser.error("output directory already contains run_metrics.csv; choose a fresh directory")
    config_snapshot = dict(study)
    config_snapshot["selected_stage"] = args.stage
    if args.smoke_seconds is not None:
        config_snapshot["smoke_seconds"] = args.smoke_seconds
        config_snapshot["duration_s"] = args.smoke_seconds
        config_snapshot["warmup_s"] = 5
        config_snapshot["modes"] = ["always_on"]
    with open(os.path.join(args.output_dir, "study_config_snapshot.json"), "w",
              encoding="utf-8") as stream:
        json.dump(config_snapshot, stream, indent=2, sort_keys=True)
        stream.write("\n")
    core_config_path = os.path.join(args.output_dir, "gate7_config.json")
    with open(core_config_path, "w", encoding="utf-8") as stream:
        json.dump(core_config, stream, indent=2, sort_keys=True)
        stream.write("\n")
    core._random_stress_original_monitor = core.monitor_timeseries
    core.monitor_timeseries = _study_monitor
    _install_strict_udp_attempt_audit()
    forwarded = ["run_experiment.py", "--config", core_config_path,
                 "--output-dir", args.output_dir, "--image", args.image]
    if args.plan_only:
        forwarded.append("--plan-only")
    sys.argv = forwarded
    os.environ["EAR_STUDY_TRACE_CONFIG"] = os.path.abspath(args.config)
    os.environ["EAR_TRACE_GENERATOR"] = os.path.join(HERE, "generate_trace.py")
    os.environ["EAR_IPERF_UDP_SETUP_RETRIES"] = str(
        int(study.get("replayer", {}).get("udp_setup_retries", 0)))
    os.environ["EAR_IPERF_UDP_SETUP_BACKOFF_MS"] = str(
        int(study.get("replayer", {}).get("udp_setup_retry_backoff_ms", 50)))
    return core.main()


if __name__ == "__main__":
    raise SystemExit(main())
