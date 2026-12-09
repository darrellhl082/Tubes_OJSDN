#!/usr/bin/env python3
"""Run paired Gate 7 experiments through the existing ComNetsEmu CLI."""
import argparse
import csv
import json
import math
import os
import random
import re
import shlex
import signal
import threading
import subprocess
import sys
import time
import select
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from energy.model import accumulate, load_config, read_events

MODES = ["always_on", "central_greedy", "micro_agent", "ablation"]
BURSTS = ["low", "medium", "high"]
METRIC_FIELDS = ["run_id", "mode", "burst", "repetition", "seed", "valid",
                 "invalid_reason", "energy_reduction_ratio", "qdisc_overflow_drops",
                 "total_drop_ratio", "throughput_mean_mbps", "offered_mean_mbps",
                 "throughput_delivery_ratio", "replay_lateness_p95_ms",
                 "client_runtime_p95_s", "latency_mean_ms",
                 "latency_p95_ms", "latency_p99_ms", "link_flapping_count",
                 "wake_up_delay_ms", "cpu_mean_pct", "cpu_peak_pct", "cpu_sample_count",
                 "cpu_sustained_peak_30s_pct",
                 "iperf_rows", "expected_iperf_rows", "ping_latency_samples",
                 "warmup_iperf_rows", "expected_warmup_iperf_rows",
                 "qdisc_sample_count", "timeseries_samples", "q_diagnostics_rows",
                 "queue_mean_packets", "queue_p95_packets", "queue_peak_mean_packets",
                 "replay_wall_s", "duration_s"]


def cpu_times():
    with open("/proc/stat", "r", encoding="utf-8") as stream:
        values = [int(value) for value in stream.readline().split()[1:]]
    return sum(values), values[3] + (values[4] if len(values) > 4 else 0)


def cpu_pct(before, after):
    total = after[0] - before[0]
    idle = after[1] - before[1]
    return 100.0 * (total - idle) / max(1, total)


def sample_cpu(stop_event, samples):
    previous = cpu_times()
    previous_time = time.monotonic()
    while not stop_event.wait(1.0):
        current = cpu_times()
        current_time = time.monotonic()
        samples.append((previous_time, current_time, cpu_pct(previous, current)))
        previous = current
        previous_time = current_time


def percentile(values, percentage):
    if not values:
        return 0.0
    data = sorted(values)
    # Nearest-rank percentile, which avoids rounding a 20-sample P99 down to
    # the 19th observation (and is well-defined for small ping samples).
    index = max(0, int(math.ceil((percentage / 100.0) * len(data))) - 1)
    return data[index]


def build_commands(mode, trace, out_csv, warmup_csv, seconds, warmup):
    measured = max(1, seconds - warmup)
    trace_arg = shlex.quote(trace)
    output_arg = shlex.quote(out_csv)
    warmup_arg = shlex.quote(warmup_csv)
    warmup_command = "replay_warmup %s evaluation %s %d 0" % (
        trace_arg, warmup_arg, warmup)
    # Run the latency probe concurrently with the measured replay. It is
    # started below, after warm-up, immediately before the replay command.
    commands = ["alwayson"]
    if mode == "always_on":
        commands += [warmup_command, "energy_reset"]
        commands += ["h1 sh -c 'ping -n -D -i 0.2 10.0.0.2 > /tmp/ear_replay_ping.log 2>&1 &'",
                     "replay %s evaluation %s %d %d" %
                     (trace_arg, output_arg, measured, warmup),
                     "h1 pkill -x ping"]
    elif mode == "central_greedy":
        greedy_interval = max(1, int(round(300.0 * measured / 840.0)))
        commands += ["greedy_prepare %s evaluation %s %d" %
                     (trace_arg, warmup_arg, warmup),
                     "greedy_start %d" % greedy_interval,
                     "h1 sh -c 'ping -n -D -i 0.2 10.0.0.2 > /tmp/ear_replay_ping.log 2>&1 &'",
                     "greedy_replay %s evaluation %s %d %d" %
                     (trace_arg, output_arg, measured, warmup),
                     "h1 pkill -x ping", "greedy_stop"]
    elif mode == "micro_agent":
        commands += [warmup_command,
                     "qagent_start e1,e2,e3,e4 results/q_table.json",
                     "energy_reset",
                     "qagent_reset_diagnostics",
                     "h1 sh -c 'ping -n -D -i 0.2 10.0.0.2 > /tmp/ear_replay_ping.log 2>&1 &'",
                     "replay %s evaluation %s %d %d" %
                     (trace_arg, output_arg, measured, warmup),
                     "h1 pkill -x ping",
                     "qagent_stop"]
    elif mode == "ablation":
        commands += [warmup_command, "ablation_start e1,e2,e3,e4",
                     "energy_reset",
                     "h1 sh -c 'ping -n -D -i 0.2 10.0.0.2 > /tmp/ear_replay_ping.log 2>&1 &'",
                     "replay %s evaluation %s %d %d" %
                     (trace_arg, output_arg, measured, warmup),
                     "h1 pkill -x ping",
                     "ablation_stop"]
    commands += ["h1 cat /tmp/ear_replay_ping.log"]
    for edge in ("e1", "e2", "e3", "e4"):
        for core_port in range(2, 6):
            commands.append("sh tc -s qdisc show dev %s-eth%d" % (edge, core_port))
    commands += ["alwayson", "pingall", "exit"]
    return commands


def monitor_timeseries(path, stop_event, measurement_start, measurement_end, started):
    """Sample all link flags and qdisc backlogs with two host calls per tick."""
    fields = ["timestamp_s", "active_links", "power_w", "mean_queue_packets"]
    with open(path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        while not stop_event.is_set():
            if not measurement_start.wait(0.1):
                continue
            if measurement_end.is_set():
                break
            active_interfaces = set()
            try:
                link_output = subprocess.check_output(
                    ["ip", "-o", "link", "show"], stderr=subprocess.DEVNULL,
                    universal_newlines=True)
                for line in link_output.splitlines():
                    parts = line.split(":", 2)
                    if len(parts) < 3:
                        continue
                    interface = parts[1].strip().split("@", 1)[0]
                    flags = re.search(r"<([^>]*)>", parts[2])
                    if flags and "UP" in flags.group(1).split(","):
                        active_interfaces.add(interface)
            except (OSError, subprocess.SubprocessError):
                pass

            queues_by_interface = {}
            try:
                qdisc_output = subprocess.check_output(
                    ["tc", "-s", "qdisc", "show"], stderr=subprocess.DEVNULL,
                    universal_newlines=True)
                current_interface = None
                for line in qdisc_output.splitlines():
                    if line.startswith("qdisc "):
                        device = re.search(r"(?:^|\s)dev\s+(\S+)", line)
                        current_interface = device.group(1) if device else None
                    backlog = re.search(r"\bbacklog\s+\S+\s+(\d+)p", line)
                    if current_interface and backlog:
                        queues_by_interface.setdefault(current_interface, []).append(
                            int(backlog.group(1)))
            except (OSError, subprocess.SubprocessError):
                pass

            data_interfaces = ["e%d-eth%d" % (edge, port)
                               for edge in range(1, 5) for port in range(2, 6)]
            active = sum(1 for interface in data_interfaces
                         if interface in active_interfaces)
            queues = [max(queues_by_interface.get(interface, [0]))
                      for interface in data_interfaces]
            writer.writerow({"timestamp_s": "%.3f" % (time.monotonic() - started),
                             "active_links": active,
                             "power_w": active * 10.0 + (16 - active) * 0.5,
                             "mean_queue_packets": sum(queues) / float(len(queues))})
            stream.flush()
            if measurement_end.wait(1.0):
                break


def expected_iperf_records(trace_path, phase, seconds, start_second=0):
    with open(trace_path, "r", encoding="utf-8") as stream:
        trace = json.load(stream)
    expected = {}
    for item in trace[phase][start_second:start_second + seconds]:
        second = str(item["t"])
        matrix = item["matrix_mbps"]
        for src in range(4):
            for dst in range(4):
                if src != dst and float(matrix[src][dst]) > 0.0:
                    expected[(second, "h%d" % (src + 1), "h%d" % (dst + 1))] = float(matrix[src][dst])
    return expected


def collect_metrics(run_id, mode, burst, repetition, seed, cli_log,
                    replay_csv, warmup_csv, state_csv, timeseries_csv, trace_path,
                    ping_csv, duration_s, warmup_s, cpu_samples,
                    measurement_started_at, measurement_started_epoch):
    rates = []
    losses = []
    sent_packets = 0
    lost_packets = 0
    demand_rates = []
    achieved_by_second = {}
    offered_by_second = {}
    expected_records = {}
    actual_records = set()
    invalid_reasons = []
    try:
        expected_records = expected_iperf_records(trace_path, "evaluation", duration_s,
                                                  warmup_s)
    except (IOError, OSError, ValueError, KeyError, TypeError):
        invalid_reasons.append("invalid_evaluation_trace")
    if os.path.exists(replay_csv):
        try:
            with open(replay_csv, "r", newline="", encoding="utf-8") as stream:
                reader = csv.DictReader(stream)
                required = {"second", "src", "dst", "throughput_mbps", "lost_percent",
                            "jitter_ms", "packets", "lost_packets"}
                if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
                    invalid_reasons.append("invalid_iperf_csv_schema")
                else:
                    for row in reader:
                        key = (str(int(float(row["second"]))), row["src"], row["dst"])
                        actual_records.add(key)
                        rate = float(row["throughput_mbps"])
                        demand = float(row["demand_mbps"])
                        loss = float(row["lost_percent"])
                        jitter = float(row["jitter_ms"])
                        if not all(math.isfinite(value) for value in (rate, loss, jitter, demand)):
                            raise ValueError("non-finite iperf metric")
                        if rate == 0.0 and loss == 0.0:
                            invalid_reasons.append("zero_throughput_zero_loss_sample")
                        rates.append(rate)
                        demand_rates.append(demand)
                        achieved_by_second[key[0]] = achieved_by_second.get(key[0], 0.0) + rate
                        offered_by_second[key[0]] = offered_by_second.get(key[0], 0.0) + demand
                        losses.append(loss)
                        sent_packets += int(row["packets"])
                        lost_packets += int(row["lost_packets"])
        except (IOError, OSError, ValueError, KeyError, TypeError):
            invalid_reasons.append("malformed_iperf_csv")
    else:
        invalid_reasons.append("missing_iperf_csv")
    expected_warmup_records = {}
    actual_warmup_records = set()
    try:
        expected_warmup_records = expected_iperf_records(
            trace_path, "evaluation", warmup_s, 0)
        warmup_row_count = 0
        warmup_demand_mismatch = False
        with open(warmup_csv, "r", newline="", encoding="utf-8") as stream:
            for row in csv.DictReader(stream):
                key = (str(int(float(row["second"]))), row["src"], row["dst"])
                actual_warmup_records.add(key)
                warmup_row_count += 1
                if (key not in expected_warmup_records or
                        abs(float(row["demand_mbps"]) - expected_warmup_records[key]) > 0.001):
                    warmup_demand_mismatch = True
        warmup_iperf_rows = warmup_row_count
        if (actual_warmup_records != set(expected_warmup_records) or
                warmup_row_count != len(expected_warmup_records)):
            invalid_reasons.append("incomplete_warmup_iperf_measurements")
        if warmup_demand_mismatch:
            invalid_reasons.append("warmup_demand_trace_mismatch")
        warmup_error_path = warmup_csv + ".errors.csv"
        if not os.path.exists(warmup_error_path):
            invalid_reasons.append("missing_warmup_error_log")
        else:
            with open(warmup_error_path, "r", newline="", encoding="utf-8") as stream:
                if len(list(csv.DictReader(stream))) > 0:
                    invalid_reasons.append("warmup_iperf_client_errors")
    except (IOError, OSError, ValueError, KeyError, TypeError, csv.Error):
        warmup_iperf_rows = 0
        invalid_reasons.append("malformed_warmup_iperf_csv")
    error_path = replay_csv + ".errors.csv"
    if os.path.exists(error_path):
        try:
            with open(error_path, "r", newline="", encoding="utf-8") as stream:
                error_reader = csv.DictReader(stream)
                required_error_fields = {"second", "src", "dst", "error"}
                if not error_reader.fieldnames or not required_error_fields.issubset(
                        set(error_reader.fieldnames)):
                    invalid_reasons.append("invalid_iperf_error_schema")
                else:
                    client_errors = list(error_reader)
                    if client_errors:
                        invalid_reasons.append("iperf_client_errors_%d" % len(client_errors))
        except (IOError, OSError, csv.Error):
            invalid_reasons.append("malformed_iperf_error_log")
    else:
        invalid_reasons.append("missing_iperf_error_log")
    iperf_rows = len(rates)
    if not expected_records or actual_records != set(expected_records) or iperf_rows != len(expected_records):
        invalid_reasons.append("incomplete_iperf_measurements")
    # Validate that each generated UDP rate matches its trace demand. This
    # catches stale or mispaired trace/replay artifacts even when row counts fit.
    if os.path.exists(replay_csv) and expected_records:
        try:
            with open(replay_csv, "r", newline="", encoding="utf-8") as stream:
                for row in csv.DictReader(stream):
                    key = (str(int(float(row["second"]))), row["src"], row["dst"])
                    if key in expected_records and abs(float(row["demand_mbps"]) - expected_records[key]) > 0.001:
                        invalid_reasons.append("iperf_demand_trace_mismatch")
                        break
        except (IOError, OSError, ValueError, KeyError):
            invalid_reasons.append("malformed_iperf_demand")
    drop_ratio = lost_packets / float(sent_packets) if sent_packets else 0.0
    try:
        transitions = read_events(state_csv) if os.path.exists(state_csv) else []
    except (IOError, OSError, ValueError, KeyError, TypeError):
        transitions = []
        invalid_reasons.append("malformed_state_log")
    normalized_log = cli_log.replace("\r", "")
    replay_match = re.search(
        r"Replay complete:\s+.+?\s+wall_s=([0-9.]+)\s+logical_s=(\d+)",
        normalized_log,
    )
    replay_wall_s = float(replay_match.group(1)) if replay_match else 0.0
    replay_logical_s = int(replay_match.group(2)) if replay_match else 0
    if replay_match is None:
        invalid_reasons.append("missing_replay_timing")
    elif replay_logical_s != duration_s:
        invalid_reasons.append("replay_duration_mismatch")
    elif replay_wall_s < duration_s * 0.90 or replay_wall_s > duration_s * 1.10:
        invalid_reasons.append("replay_not_realtime")
    # Link transitions use wall-clock seconds, so integrate over the measured
    # replay's actual duration and exclude later agent shutdown/restoration.
    energy_duration = replay_wall_s if replay_match else duration_s
    transitions = [event for event in transitions if event[0] <= energy_duration]
    expected_links = {"e%d-c%d" % (edge, core)
                      for edge in range(1, 5) for core in range(1, 5)}
    initial_links = {link for timestamp, _, link, _ in transitions if timestamp == 0.0}
    if initial_links != expected_links:
        invalid_reasons.append("incomplete_link_state_snapshot")
    energy = {}
    if initial_links == expected_links:
        try:
            energy = accumulate(transitions, energy_duration,
                                load_config(os.path.join(ROOT, "energy", "config.json")))
        except (ValueError, KeyError, TypeError):
            invalid_reasons.append("invalid_energy_state_log")
    if len(energy) != len(expected_links):
        invalid_reasons.append("incomplete_energy_calculation")
    mode_energy = sum(value["total_j"] for value in energy.values())
    always_energy = 16.0 * 10.0 * energy_duration
    energy_reduction = (1.0 - mode_energy / always_energy
                        if always_energy and energy else 0.0)
    if mode == "always_on" and abs(energy_reduction) > 0.01:
        invalid_reasons.append("always_on_energy_not_baseline")
    flaps = sum(1 for _, _, _, state in transitions if state in ("sleep", "waking"))
    wake_intervals = []
    per_link = {}
    for timestamp, _, link, state in transitions:
        if state == "waking":
            per_link[link] = timestamp
        elif state == "active" and link in per_link:
            wake_intervals.append((timestamp - per_link.pop(link)) * 1000.0)
    replay_end_at = (measurement_started_at + replay_wall_s
                     if measurement_started_at is not None and replay_match else None)
    measured_cpu = [value for interval_start, interval_end, value in cpu_samples
                    if measurement_started_at is not None and replay_end_at is not None
                    and interval_start >= measurement_started_at and interval_end <= replay_end_at]
    if measurement_started_at is None:
        invalid_reasons.append("missing_replay_start_marker")
    minimum_cpu_samples = max(1, int((replay_wall_s or duration_s) * 0.8))
    if len(measured_cpu) < minimum_cpu_samples:
        invalid_reasons.append("missing_measurement_cpu_samples")
    if measured_cpu and max(measured_cpu) > 80.0:
        invalid_reasons.append("host_cpu_peak_over_80_percent")
    cpu_window_size = min(30, len(measured_cpu))
    cpu_sustained_peak = 0.0
    if cpu_window_size:
        cpu_sustained_peak = max(
            sum(measured_cpu[index:index + cpu_window_size]) / float(cpu_window_size)
            for index in range(len(measured_cpu) - cpu_window_size + 1)
        )
        if cpu_sustained_peak > 80.0:
            invalid_reasons.append("host_cpu_sustained_over_80_percent")
    if "Replay complete:" not in normalized_log:
        invalid_reasons.append("missing_replay_completion_marker")
    ping_observations = []
    ping_pattern = re.compile(r"\[(\d+(?:\.\d+)?)\].*?time=([0-9.]+)\s*ms")
    for line in normalized_log.splitlines():
        match = ping_pattern.search(line)
        if match:
            epoch_s = float(match.group(1))
            latency_ms = float(match.group(2))
            elapsed_s = (epoch_s - measurement_started_epoch
                         if measurement_started_epoch is not None else -1.0)
            ping_observations.append((epoch_s, max(0.0, elapsed_s), latency_ms))
    latencies = [item[2] for item in ping_observations]
    with open(ping_csv, "w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["epoch_s", "measurement_elapsed_s", "latency_ms"])
        writer.writerows(ping_observations)
    if len(latencies) < max(20, int(duration_s * 2 * 0.70)):
        invalid_reasons.append("missing_ping_latency_samples")
    if not re.search(r"Results:\s*0%[^\n]*\(12/12 received\)", normalized_log):
        invalid_reasons.append("pingall_not_12_of_12")
    qdisc_drop_values = [int(value) for value in
                         re.findall(r"\(dropped\s+(\d+),", normalized_log)]
    qdisc_samples = len(qdisc_drop_values)
    qdisc_drops = sum(qdisc_drop_values)
    if qdisc_samples < 32:
        invalid_reasons.append("incomplete_qdisc_snapshots")
    timeseries_rows = []
    try:
        with open(timeseries_csv, "r", newline="", encoding="utf-8") as stream:
            reader = csv.DictReader(stream)
            required = {"timestamp_s", "active_links", "power_w", "mean_queue_packets"}
            if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
                invalid_reasons.append("invalid_timeseries_schema")
            else:
                timeseries_rows = list(reader)
    except (IOError, OSError, ValueError):
        invalid_reasons.append("missing_timeseries_csv")
    if len(timeseries_rows) < max(5, int(duration_s * 0.8)):
        invalid_reasons.append("incomplete_timeseries")
    queue_samples = []
    try:
        queue_samples = [float(row["mean_queue_packets"]) for row in timeseries_rows]
        if (not queue_samples or not all(math.isfinite(value) and value >= 0
                                         for value in queue_samples)):
            invalid_reasons.append("invalid_timeseries_queue_values")
            queue_samples = []
    except (KeyError, TypeError, ValueError):
        invalid_reasons.append("invalid_timeseries_queue_values")
        queue_samples = []
    valid = not invalid_reasons
    mean_offered = sum(demand_rates) / len(demand_rates) if demand_rates else 0.0
    mean_achieved_total = (sum(achieved_by_second.values()) / float(len(achieved_by_second))
                           if achieved_by_second else 0.0)
    mean_offered_total = (sum(offered_by_second.values()) / float(len(offered_by_second))
                          if offered_by_second else 0.0)
    timing_match = re.search(r"max_lateness_ms=([0-9.]+).*client_runtime_mean_s=([0-9.]+) client_runtime_p95_s=([0-9.]+)", normalized_log)
    replay_lateness_p95 = float(timing_match.group(1)) if timing_match else 0.0
    client_runtime_p95 = float(timing_match.group(3)) if timing_match else 0.0
    if timing_match is None:
        invalid_reasons.append("missing_replay_client_timing")
    return {"run_id": run_id, "mode": mode, "burst": burst,
            "repetition": repetition, "seed": seed, "valid": int(valid),
            "invalid_reason": ";".join(invalid_reasons),
            "energy_reduction_ratio": energy_reduction,
            "qdisc_overflow_drops": qdisc_drops, "total_drop_ratio": drop_ratio,
            "throughput_mean_mbps": mean_achieved_total,
            "offered_mean_mbps": mean_offered_total,
            "throughput_delivery_ratio": (mean_achieved_total / mean_offered_total
                                          if mean_offered_total else 0.0),
            "replay_lateness_p95_ms": replay_lateness_p95,
            "client_runtime_p95_s": client_runtime_p95,
            "latency_mean_ms": sum(latencies) / len(latencies) if latencies else 0.0,
            "latency_p95_ms": percentile(latencies, 95),
            "latency_p99_ms": percentile(latencies, 99),
            "link_flapping_count": flaps,
            "wake_up_delay_ms": sum(wake_intervals) / len(wake_intervals) if wake_intervals else 0.0,
            "cpu_mean_pct": sum(measured_cpu) / len(measured_cpu) if measured_cpu else 0.0,
            "cpu_peak_pct": max(measured_cpu) if measured_cpu else 0.0,
            "cpu_sustained_peak_30s_pct": cpu_sustained_peak,
            "cpu_sample_count": len(measured_cpu),
            "iperf_rows": iperf_rows,
            "expected_iperf_rows": len(expected_records),
            "warmup_iperf_rows": warmup_iperf_rows,
            "expected_warmup_iperf_rows": len(expected_warmup_records),
            "ping_latency_samples": len(latencies),
            "qdisc_sample_count": qdisc_samples,
            "timeseries_samples": len(timeseries_rows),
            "queue_mean_packets": (sum(queue_samples) / len(queue_samples)
                                   if queue_samples else 0.0),
            "queue_p95_packets": percentile(queue_samples, 95),
            "queue_peak_mean_packets": max(queue_samples) if queue_samples else 0.0,
            "replay_wall_s": replay_wall_s,
            "duration_s": duration_s}


def write_action_log(path, cli_log):
    fields = ["timestamp", "phase", "mode", "switch", "link", "state_id",
              "raw_action", "greedy_action", "final_action", "override_reason"]
    rows = []
    policy_pattern = re.compile(
        r"POLICY_ACTION mode=(\w+) edge=(e\d+) cycle=(\d+) core=(c\d+) "
        r"state=(-?\d+) raw=(\w+) greedy=(\w+) final=(\w+) reason=([^\s]+)")
    patterns = [
        re.compile(r"step=(\d+) link=(e\d+)-(c\d+) state=(\d+) raw=(\w+) final=(\w+) override=([^\s]+)"),
        re.compile(r"\[(qagent|ablation) (e\d+)\] cycle=(\d+) (?:core=|link=)(c\d+) state=(\d+) raw=(\w+) final=(\w+) reason=([^\s]+)"),
        re.compile(r"\[ablation (e\d+)\] cycle=(\d+) link=(c\d+) requested=(\w+) final=(\w+) reason=([^\s]+)"),
    ]
    measurement_active = False
    for line in cli_log.splitlines():
        if "Replay measurement starting." in line:
            measurement_active = True
        if "Replay complete:" in line:
            measurement_active = False
            continue
        phase = "measurement" if measurement_active else "pre_measurement"
        policy = policy_pattern.search(line)
        if policy:
            mode, edge, cycle, core, state, raw, greedy, final, reason = policy.groups()
            rows.append([cycle, phase, mode, edge, edge + "-" + core,
                         state, raw, greedy, final, reason])
            continue
        if not measurement_active:
            continue
        match = patterns[0].search(line)
        if match:
            step, edge, core, state, raw, final, reason = match.groups()
            rows.append([step, phase, "", edge, edge + "-" + core,
                         state, raw, "", final, reason])
            continue
        match = patterns[1].search(line)
        if match:
            family, edge, cycle, core, state, raw, final, reason = match.groups()
            rows.append([cycle, phase, family, edge, edge + "-" + core,
                         state, raw, "", final, reason])
            continue
        match = patterns[2].search(line)
        if match:
            edge, cycle, core, raw, final, reason = match.groups()
            rows.append([cycle, phase, "ablation", edge, edge + "-" + core,
                         -1, raw, "", final, reason])
    with open(path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(fields)
        writer.writerows(rows)


def write_q_diagnostics(path, cli_log):
    fields = ["edge", "steps", "policy_steps", "raw_vs_greedy_diff_pct",
              "guardrail_override_pct", "cooperative_denial_pct", "q_mean",
              "q_stdev", "q_min", "q_max", "q_action_means_json",
              "visited_state_count", "visited_state_spread_mean",
              "visited_state_spread_min", "visited_state_spread_max",
              "visited_state_near_equal_pct"]
    rows = []
    for line in cli_log.splitlines():
        match = re.search(r"^Q_DIAGNOSTICS (e[1-4]) (\{.*\})$", line.strip())
        if not match:
            continue
        edge, encoded = match.groups()
        payload = json.loads(encoded)
        rows.append({"edge": edge,
                     "steps": payload["steps"],
                     "policy_steps": payload["policy_steps"],
                     "raw_vs_greedy_diff_pct": payload["raw_vs_greedy_diff_pct"],
                     "guardrail_override_pct": payload["guardrail_override_pct"],
                     "cooperative_denial_pct": payload["cooperative_denial_pct"],
                     "q_mean": payload["q_mean"], "q_stdev": payload["q_stdev"],
                     "q_min": payload["q_min"], "q_max": payload["q_max"],
                     "q_action_means_json": json.dumps(payload["q_action_means"]),
                     "visited_state_count": payload["visited_state_count"],
                     "visited_state_spread_mean": payload["visited_state_spread_mean"],
                     "visited_state_spread_min": payload["visited_state_spread_min"],
                     "visited_state_spread_max": payload["visited_state_spread_max"],
                     "visited_state_near_equal_pct": payload["visited_state_near_equal_pct"]})
    rows.sort(key=lambda row: row["edge"])
    with open(path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return rows


def run_one(mode, burst, repetition, seed, trace, duration, warmup, output_dir,
            image, attempt=1, batch_deadline=None):
    run_id = "%s_%s_r%02d%s" % (mode, burst, repetition,
                                  "" if attempt == 1 else "_retry%d" % attempt)
    replay_csv = os.path.join(output_dir, run_id + "_traffic.csv")
    warmup_csv = os.path.join(output_dir, run_id + "_warmup_traffic.csv")
    state_csv = os.path.join(output_dir, run_id + "_states.csv")
    timeseries_csv = os.path.join(output_dir, run_id + "_timeseries.csv")
    log_path = os.path.join(output_dir, run_id + ".log")
    action_path = os.path.join(output_dir, run_id + "_actions.csv")
    q_diagnostics_path = os.path.join(output_dir, run_id + "_q_diagnostics.csv")
    env = os.environ.copy()
    env["EAR_CLIENT_IMAGE"] = image
    env["EAR_STATE_LOG"] = state_csv
    commands = build_commands(mode, trace, replay_csv, warmup_csv, duration, warmup)
    cpu_samples = []
    cpu_stop = threading.Event()
    cpu_thread = threading.Thread(target=sample_cpu, args=(cpu_stop, cpu_samples), daemon=True)
    cpu_thread.start()
    monitor_stop = threading.Event()
    measurement_start = threading.Event()
    measurement_end = threading.Event()
    monitor_started = time.monotonic()
    monitor_thread = threading.Thread(target=monitor_timeseries,
                                      args=(timeseries_csv, monitor_stop, measurement_start,
                                            measurement_end, monitor_started), daemon=True)
    monitor_thread.start()
    import pty
    master_fd, slave_fd = pty.openpty()
    # ComNetsEmu may only be installed in a dedicated virtualenv while the
    # runner itself uses the system Python. Allow selecting the topology Python
    # explicitly without requiring the runner to run inside that environment.
    topo_python = env.get("EAR_TOPO_PYTHON", sys.executable)
    process = subprocess.Popen([topo_python, os.path.join(ROOT, "topo", "gate1_topology.py")],
                               cwd=ROOT, env=env, stdin=slave_fd,
                               stdout=slave_fd, stderr=slave_fd, close_fds=True)
    os.close(slave_fd)
    output_parts = []
    measurement_started_at = None
    measurement_started_epoch = None

    def read_until_prompt(timeout_s):
        nonlocal measurement_started_at, measurement_started_epoch
        data = bytearray()
        if batch_deadline is not None:
            remaining = batch_deadline - time.monotonic() - 30.0
            if remaining <= 0.0:
                raise RuntimeError("batch max_runtime_s budget exhausted")
            timeout_s = min(timeout_s, remaining)
        deadline = time.monotonic() + timeout_s
        marker = b"mininet> "
        measurement_marker = b"Replay measurement starting."
        while time.monotonic() < deadline:
            if marker in data:
                return bytes(data)
            ready, _, _ = select.select([master_fd], [], [], 0.5)
            if ready:
                try:
                    chunk = os.read(master_fd, 8192)
                except OSError:
                    chunk = b""
                if not chunk:
                    break
                data.extend(chunk)
                output_parts.append(chunk.decode("utf-8", "replace"))
                if measurement_started_at is None and measurement_marker in data:
                    measurement_started_at = time.monotonic()
                    measurement_started_epoch = time.time()
                    measurement_start.set()
                if measurement_started_at is not None and b"Replay complete:" in data:
                    measurement_end.set()
            if process.poll() is not None and not ready:
                break
        tail = "".join(output_parts)[-2000:]
        raise RuntimeError("Mininet CLI prompt not received within %.1f seconds; process=%s; output tail:\n%s" %
                           (timeout_s, process.poll(), tail))

    try:
        read_until_prompt(180.0)
        for command in commands:
            os.write(master_fd, command.encode("utf-8") + b"\n")
            if command == "exit":
                deadline = time.time() + 60.0
                while process.poll() is None and time.time() < deadline:
                    ready, _, _ = select.select([master_fd], [], [], 0.5)
                    if ready:
                        try:
                            chunk = os.read(master_fd, 8192)
                        except OSError:
                            chunk = b""
                        if chunk:
                            output_parts.append(chunk.decode("utf-8", "replace"))
                if process.poll() is None:
                    raise RuntimeError("Topology did not exit after CLI exit command")
                break
            read_until_prompt(max(180.0, duration + warmup + 300.0))
        process.wait()
        output = "".join(output_parts)
    finally:
        cpu_stop.set()
        cpu_thread.join(timeout=2.0)
        monitor_stop.set()
        measurement_end.set()
        monitor_thread.join(timeout=3.0)
        if process.poll() is None:
            process.kill()
            process.wait()
        # Preserve the actual startup/CLI output even when a command fails.
        with open(log_path, "w", encoding="utf-8") as stream:
            stream.write("".join(output_parts))
            stream.write("\n[runner] topology_process_returncode=%s\n" % process.returncode)
        try:
            subprocess.run(["mn", "-c"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30.0,
                           check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            subprocess.run(["docker", "rm", "-f", "h1", "h2", "h3", "h4"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=30.0, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            os.close(master_fd)
        except OSError:
            pass
    with open(log_path, "w", encoding="utf-8") as stream:
        stream.write(output)
    write_action_log(action_path, output)
    q_diagnostics = write_q_diagnostics(q_diagnostics_path, output)
    metrics = collect_metrics(run_id, mode, burst, repetition, seed, output,
                              replay_csv, warmup_csv, state_csv, timeseries_csv, trace,
                              os.path.join(output_dir, run_id + "_ping.csv"),
                              max(1, duration - warmup),
                              warmup, cpu_samples, measurement_started_at,
                              measurement_started_epoch)
    metrics["q_diagnostics_rows"] = len(q_diagnostics)
    if mode == "micro_agent" and len(q_diagnostics) != 4:
        metrics["valid"] = 0
        reason = "missing_q_diagnostics_%d_of_4" % len(q_diagnostics)
        metrics["invalid_reason"] = ";".join(filter(None,
                                                   [metrics["invalid_reason"], reason]))
    return metrics


def cleanup_stale_topology_processes():
    """Remove topology interpreters left behind by an interrupted SSH run."""
    topology_script = os.path.realpath(os.path.join(ROOT, "topo", "gate1_topology.py"))
    stale_pids = []
    try:
        proc_entries = os.listdir("/proc")
    except OSError:
        proc_entries = []
    for entry in proc_entries:
        if not entry.isdigit() or int(entry) == os.getpid():
            continue
        try:
            with open(os.path.join("/proc", entry, "cmdline"), "rb") as stream:
                arguments = stream.read().split(b"\0")
        except (IOError, OSError):
            continue
        if any(argument and os.path.realpath(argument.decode("utf-8", "replace")) == topology_script
               for argument in arguments):
            stale_pids.append(int(entry))
    for pid in stale_pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    if stale_pids:
        deadline = time.time() + 3.0
        while time.time() < deadline:
            remaining = []
            for pid in stale_pids:
                if os.path.exists("/proc/%d" % pid):
                    remaining.append(pid)
            if not remaining:
                break
            time.sleep(0.1)
        for pid in remaining:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    subprocess.run(["mn", "-c"], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=30.0, check=False)
    subprocess.run(["docker", "rm", "-f", "h1", "h2", "h3", "h4"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=30.0, check=False)
    if stale_pids:
        print("Removed %d stale topology process(es) before batch startup" %
              len(stale_pids), flush=True)


def create_schedule(modes, bursts, repetitions, seed_base, seed, shuffle=True):
    rng = random.Random(seed)
    schedule = []
    for burst in bursts:
        for repetition in range(1, repetitions + 1):
            run_seed = seed_base + repetition
            order = list(modes)
            if shuffle:
                rng.shuffle(order)
            schedule.extend((mode, burst, repetition, run_seed) for mode in order)
    return schedule


def failed_run_metrics(output_dir, mode, burst, repetition, seed,
                      duration, warmup, attempt, exc):
    run_id = "%s_%s_r%02d%s" % (mode, burst, repetition,
                                  "" if attempt == 1 else "_retry%d" % attempt)
    row = dict((field, 0) for field in METRIC_FIELDS)
    row.update({"run_id": run_id, "mode": mode, "burst": burst,
                "repetition": repetition, "seed": seed, "valid": 0,
                "invalid_reason": "runner_exception:%s:%s" %
                (exc.__class__.__name__, str(exc)[:300]),
                "duration_s": max(1, duration - warmup)})
    error_path = os.path.join(output_dir, run_id + "_runner_error.txt")
    return row, error_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=os.path.join(ROOT, "experiments", "experiment.json"))
    parser.add_argument("--dry-run", action="store_true", help="one medium-burst repetition across four modes")
    parser.add_argument("--plan-only", action="store_true", help="write randomized paired schedule without executing")
    parser.add_argument("--output-dir", default=os.path.join(ROOT, "results", "experiment"))
    parser.add_argument("--image", default=os.environ.get("EAR_CLIENT_IMAGE", "iperf3:3.7"))
    args = parser.parse_args()
    with open(args.config, "r", encoding="utf-8") as stream:
        config = json.load(stream)
    max_runtime_s = int(config.get("max_runtime_s", 0))
    if max_runtime_s < 0:
        parser.error("max_runtime_s must be >= 0")
    batch_deadline = (time.monotonic() + max_runtime_s
                      if max_runtime_s else None)
    if args.dry_run:
        modes, bursts, repetitions = MODES, ["medium"], 1
        duration, warmup = 225, 60
    else:
        modes, bursts, repetitions = config["modes"], config["burst_levels"], int(config["repetitions"])
        duration, warmup = int(config["duration_s"]), int(config["warmup_s"])
    if duration <= warmup:
        parser.error("duration_s must exceed warmup_s")
    os.makedirs(args.output_dir, exist_ok=True)
    schedule = create_schedule(modes, bursts, repetitions,
                               int(config["seed_base"]), int(config["schedule_seed"]))
    manifest_path = os.path.join(args.output_dir, "run_manifest.csv")
    with open(manifest_path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["order", "mode", "burst", "repetition", "seed"])
        writer.writerows([[index + 1] + list(row) for index, row in enumerate(schedule)])
    print("Planned %d paired runs; duration=%ds warmup=%ds; manifest=%s" %
          (len(schedule), duration, warmup, manifest_path))
    if args.plan_only:
        return 0
    if os.geteuid() != 0:
        parser.error("run this script with sudo on the ComNetsEmu VM")
    cleanup_stale_topology_processes()
    trace_paths = {}
    for burst in bursts:
        for repetition in range(1, repetitions + 1):
            trace_seed = int(config["seed_base"]) + repetition
            trace = os.path.join(args.output_dir, "%s_%ds_seed%d.json" %
                                 (burst, duration, trace_seed))
            trace_generator = os.environ.get(
                "EAR_TRACE_GENERATOR", os.path.join(ROOT, "traffic", "generate_trace.py"))
            subprocess.check_call([sys.executable, trace_generator,
                                   "--duration", str(duration), "--burst", burst,
                                   "--seed", str(trace_seed),
                                   "--warmup-s", str(warmup),
                                   "--out-dir", args.output_dir])
            trace_paths[(burst, repetition)] = trace
    metrics_path = os.path.join(args.output_dir, "run_metrics.csv")
    stopped_for_budget = False
    with open(metrics_path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=METRIC_FIELDS)
        writer.writeheader()
        for index, (mode, burst, repetition, run_seed) in enumerate(schedule, start=1):
            if batch_deadline is not None:
                remaining = batch_deadline - time.monotonic()
                minimum_run_budget = duration + 120.0
                if remaining < minimum_run_budget:
                    print("Stopping before run %d/%d: remaining max_runtime_s budget "
                          "%.1fs is below the %.1fs minimum run allowance" %
                          (index, len(schedule), max(0.0, remaining),
                           minimum_run_budget), flush=True)
                    stopped_for_budget = True
                    break
            print("[%d/%d] %s %s repetition=%d seed=%d" %
                  (index, len(schedule), mode, burst, repetition, run_seed), flush=True)
            attempt = 1
            retries = int(config.get("invalid_retries", 1))
            while True:
                try:
                    metrics = run_one(mode, burst, repetition, run_seed,
                                      trace_paths[(burst, repetition)], duration, warmup,
                                      args.output_dir, args.image, attempt,
                                      batch_deadline)
                except Exception as exc:
                    metrics, error_path = failed_run_metrics(
                        args.output_dir, mode, burst, repetition, run_seed,
                        duration, warmup, attempt, exc)
                    with open(error_path, "w", encoding="utf-8") as error_stream:
                        error_stream.write(traceback.format_exc())
                    print("RUNNER ERROR (%s); recorded invalid row and will retry if allowed" %
                          metrics["invalid_reason"], flush=True)
                writer.writerow(metrics)
                stream.flush()
                if metrics["valid"] or attempt > retries:
                    break
                print("INVALID run (%s); scheduling retry %d/%d" %
                      (metrics["invalid_reason"], attempt, retries), flush=True)
                attempt += 1
    if stopped_for_budget:
        print("Experiment stopped at max_runtime_s budget; partial metrics: %s" %
              metrics_path, flush=True)
        return 2
    print("Experiment complete: %s" % metrics_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
