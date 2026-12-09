#!/usr/bin/env python3
"""Replay one-second UDP demand rows using iperf3 inside Docker hosts."""
import argparse
import csv
import io
import json
import math
import os
import posixpath
import re
import shlex
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor


HOSTS = ["h1", "h2", "h3", "h4"]
BASE_PORT = 5201
# iperf3 servers are single-client listeners. A one-second client can keep its
# control session open for several seconds after the data interval, so two
# alternating listeners cause clients to queue behind a still-busy server.
# Rotate over a 64-second pool: the 30-second connect timeout seen under the
# high-load profile must expire before an OD listener is reused.
IPERF_SERVER_SLOTS = 64
CLIENT_STAGGER_S = 1.0 / 12.0
UDP_SETUP_RETRY_TEXT = "unable to read from stream socket: Resource temporarily unavailable"


def _setup_retry_options():
    """Read opt-in bounded retry settings; ordinary Gate 7 defaults to none."""
    try:
        retries = int(os.environ.get("EAR_IPERF_UDP_SETUP_RETRIES", "0"))
        backoff_ms = int(os.environ.get("EAR_IPERF_UDP_SETUP_BACKOFF_MS", "50"))
    except ValueError:
        raise ValueError("iperf UDP setup retry settings must be integers")
    if retries < 0 or retries > 2 or backoff_ms < 0 or backoff_ms > 1000:
        raise ValueError("iperf UDP setup retries must be 0..2 and backoff 0..1000 ms")
    return retries, backoff_ms


def replay(net, trace_path, phase, output_path, max_seconds=None, start_second=0):
    setup_retries, setup_backoff_ms = _setup_retry_options()
    with open(trace_path, "r", encoding="utf-8") as stream:
        trace = json.load(stream)
    if start_second < 0:
        raise ValueError("start_second must be non-negative")
    rows = trace[phase][start_second:]
    if max_seconds is not None:
        rows = rows[:max_seconds]
    replay_started = time.monotonic()
    fields = ["second", "src", "dst", "demand_mbps", "throughput_mbps",
              "lost_percent", "jitter_ms", "packets", "lost_packets"]
    error_fields = ["second", "src", "dst", "server_port", "server_slot",
                    "error", "iperf_exit_code", "client_runtime_s"]
    run_token = "ear_replay_%d_%d" % (os.getpid(), int(time.monotonic() * 1000))
    container_dirs = {name: "/tmp/%s_%s" % (run_token, name) for name in HOSTS}
    timing_files = {name: "schedule_%s.tsv" % name for name in HOSTS}

    def server_port(source, destination, slot):
        # Each OD flow rotates across a server pool because iperf3 3.7 can
        # keep a listener busy after the one-second data interval while it
        # finalizes the prior control connection.
        return BASE_PORT + source * 4 + destination + slot * 16

    setup_started = time.monotonic()
    for name in HOSTS:
        directory = shlex.quote(container_dirs[name])
        net.get(name).cmd(
            "pkill -x iperf3 >/dev/null 2>&1 || true; mkdir -p %s; rm -f %s/*" %
            (directory, directory)
        )

    def start_servers(destination):
        commands = []
        expected_ports = []
        for source in range(4):
            if source != destination:
                for slot in range(IPERF_SERVER_SLOTS):
                    port = server_port(source, destination, slot)
                    commands.append("iperf3 -s -D -p %d" % port)
                    expected_ports.append("%04X" % port)
        # Confirm every daemon listener actually bound its TCP control port
        # before replay starts. A failed listener otherwise looks like a
        # traffic loss after iperf3's 30-second client timeout.
        command = " && ".join(commands)
        port_list = " ".join(expected_ports)
        awk_check = ("awk 'BEGIN {n=split(\"%s\", ports, \" \"); "
                     "for (i=1; i<=n; i++) expected[ports[i]]=1} "
                     "NR > 1 && $4 == \"0A\" {split($2, addr, \":\"); "
                     "if (addr[2] in expected) found[addr[2]]=1} "
                     "END {count=0; for (port in expected) if (port in found) count++; print count+0}' "
                     "/proc/net/tcp /proc/net/tcp6" % port_list)
        command += ("; i=0; count=0; while [ \"$i\" -lt 30 ]; do count=$(%s); "
                    "[ \"$count\" -ge %d ] && break; "
                    "i=$((i + 1)); sleep 0.1; done; printf '%%s\\n' \"$count\"" %
                    (awk_check, len(expected_ports)))
        output = net.get(HOSTS[destination]).cmd(command)
        if "error" in output.lower():
            raise RuntimeError("iperf3 server startup failed on %s: %s" %
                               (HOSTS[destination], output.strip()))
        try:
            listeners = int(output.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RuntimeError("Could not verify iperf3 listeners on %s: %s" %
                               (HOSTS[destination], output.strip()))
        expected_listeners = (len(HOSTS) - 1) * IPERF_SERVER_SLOTS
        if listeners < expected_listeners:
            raise RuntimeError("iperf3 listener shortfall on %s: expected=%d listening=%d" %
                               (HOSTS[destination], expected_listeners, listeners))

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(start_servers, range(4)))
    except Exception:
        # Do not leave a partial listener pool behind if preflight aborts.
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda name: net.get(name).cmd(
                "pkill -x iperf3 >/dev/null 2>&1 || true"), HOSTS))
        raise

    expected = []
    scripts = {name: [] for name in HOSTS}
    for source, host_name in enumerate(HOSTS):
        step_path = shlex.quote(posixpath.join(container_dirs[host_name], timing_files[host_name]))
        scripts[host_name].extend([
            "#!/bin/sh",
            "set +e",
            "timing_file=%s" % step_path,
            "schedule_start_ns=${EAR_SCHEDULE_START_NS}",
            "now_ns() {",
            "  value=$(date +%s%N 2>/dev/null)",
            "  case \"$value\" in *N*|*[!0-9]*) value=$(($(date +%s) * 1000000000));; esac",
            "  printf '%s\\n' \"$value\"",
            "}",
            "wait_until() {",
            "  target=$1",
            "  while :; do",
            "    now=$(now_ns)",
            "    [ \"$now\" -ge \"$target\" ] && break",
            "    sleep 0.005",
            "  done",
            "}",
        ])
        for step_index, item in enumerate(rows):
            scripts[host_name].extend([
                "target_ns=$((schedule_start_ns + %d))" % (step_index * 1000000000),
                "wait_until \"$target_ns\"",
                "batch_started=$(now_ns)",
            ])
            flow_index = 0
            for destination in range(4):
                demand = float(item["matrix_mbps"][source][destination])
                if source == destination or demand <= 0:
                    continue
                filename = "s%05d_%s_%s.json" % (
                    int(item["t"]), HOSTS[source], HOSTS[destination])
                full_path = posixpath.join(container_dirs[host_name], filename)
                result_path = shlex.quote(full_path)
                temp_path = shlex.quote(full_path + ".tmp")
                flow_timing_path = shlex.quote(full_path + ".timing")
                flow_attempts_path = shlex.quote(full_path + ".attempts")
                port = server_port(source, destination,
                                   step_index % IPERF_SERVER_SLOTS)
                base_port = server_port(source, destination, 0)
                retry_limit = setup_retries + 1
                retry_backoff_s = setup_backoff_ms / 1000.0
                scripts[host_name].extend([
                    "(",
                    "  sleep %.3f" %
                    ((source * 3 + flow_index) * CLIENT_STAGGER_S),
                    "  : > %s" % flow_attempts_path,
                    "  attempt=1",
                    "  final_client_started=0",
                    "  final_client_finished=0",
                    "  client_status=1",
                    "  while [ \"$attempt\" -le %d ]; do" % retry_limit,
                    "    attempt_slot=$(((%d + attempt - 1) %% %d))" %
                    (step_index % IPERF_SERVER_SLOTS, IPERF_SERVER_SLOTS),
                    "    attempt_port=$((%d + attempt_slot * 16))" % base_port,
                    "    client_started=$(now_ns)",
                    "    iperf3 -c 10.0.0.%d -p \"$attempt_port\" -u -b %.3fM -t 1 -J > %s 2>&1" %
                    (destination + 1, demand, temp_path),
                    "    client_status=$?",
                    "    client_finished=$(now_ns)",
                    "    retryable_setup=0",
                    "    if [ \"$client_status\" -ne 0 ] && grep -Fq %s %s; then retryable_setup=1; fi" %
                    (shlex.quote(UDP_SETUP_RETRY_TEXT), temp_path),
                    "    printf '%%s\\t%%s\\t%%s\\t%%s\\t%%s\\t%%s\\n' \"$attempt\" \"$attempt_port\" \"$client_status\" \"$retryable_setup\" \"$client_started\" \"$client_finished\" >> %s" %
                    flow_attempts_path,
                    "    final_client_started=$client_started",
                    "    final_client_finished=$client_finished",
                    "    if [ \"$client_status\" -eq 0 ] || [ \"$retryable_setup\" -ne 1 ] || [ \"$attempt\" -ge %d ]; then break; fi" % retry_limit,
                    "    rm -f %s" % temp_path,
                    "    attempt=$((attempt + 1))",
                    "    sleep %.3f" % retry_backoff_s,
                    "  done",
                    "  mv %s %s" % (temp_path, result_path),
                    "  printf '%%s\\t%%s\\t%%s\\n' \"$client_status\" \"$final_client_started\" \"$final_client_finished\" > %s" %
                    flow_timing_path,
                    ") &",
                ])
                expected.append((item["t"], HOSTS[source], HOSTS[destination],
                                 demand, filename, step_index, port))
                flow_index += 1
            scripts[host_name].append("batch_finished=$(now_ns)")
            scripts[host_name].append(
                "printf '%%s\\t%%s\\t%%s\\n' %d \"$batch_started\" \"$batch_finished\" >> \"$timing_file\"" %
                step_index
            )
        # Do not serialize the next one-second launch on iperf3's control
        # connection teardown. All launched clients are still joined here.
        scripts[host_name].append("wait")

    def put_runner(host_name):
        payload = "\n".join(scripts[host_name]) + "\n"
        archive_data = io.BytesIO()
        with tarfile.open(fileobj=archive_data, mode="w") as archive:
            info = tarfile.TarInfo("runner_%s.sh" % host_name)
            encoded = payload.encode("utf-8")
            info.size = len(encoded)
            archive.addfile(info, io.BytesIO(encoded))
        if not net.get(host_name).dins.put_archive(
                container_dirs[host_name], archive_data.getvalue()):
            raise RuntimeError("Could not copy replay script to %s" % host_name)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(put_runner, HOSTS))
    setup_seconds = time.monotonic() - setup_started
    schedule_epoch_ns = (int(time.time()) + 1) * 1000000000

    schedule_started = time.monotonic()

    def run_source(host_name):
        script_path = posixpath.join(container_dirs[host_name], "runner_%s.sh" % host_name)
        return net.get(host_name).cmd("EAR_SCHEDULE_START_NS=%d sh %s" %
                                      (schedule_epoch_ns, shlex.quote(script_path)))

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(run_source, HOSTS))
    schedule_seconds = time.monotonic() - schedule_started
    replay_wall_seconds = time.monotonic() - replay_started

    parsed = {}
    errors = {}
    client_durations = {}
    client_attempts = {}
    step_metrics = {}

    def read_results(source):
        host_name = HOSTS[source]
        host = net.get(host_name)
        source_results = {}
        source_errors = {}
        source_durations = {}
        source_steps = {}
        source_timing_count = 0
        try:
            archive_stream, _ = host.dins.get_archive(container_dirs[host_name])
            archive_data = b"".join(archive_stream)
            with tarfile.open(fileobj=io.BytesIO(archive_data), mode="r:*") as archive:
                members = sorted(
                    archive.getmembers(),
                    key=lambda member: 0 if member.name.endswith(".json.timing") else 1,
                )
                for member in members:
                    if not member.isfile():
                        continue
                    basename = os.path.basename(member.name)
                    contents = archive.extractfile(member).read().decode("utf-8", "replace")
                    if basename == timing_files[host_name]:
                        for line in contents.splitlines():
                            columns = line.split("\t")
                            if len(columns) != 3:
                                continue
                            try:
                                step_index = int(columns[0])
                                started_ns = int(columns[1])
                                finished_ns = int(columns[2])
                            except ValueError:
                                continue
                            target_ns = schedule_epoch_ns + step_index * 1000000000
                            source_steps[step_index] = {
                                "launch_s": max(0.0, (finished_ns - started_ns) / 1000000000.0),
                                "late_s": max(0.0, (started_ns - target_ns) / 1000000000.0),
                            }
                        continue
                    attempt_match = re.search(r"s(\d+)_(h\d+)_(h\d+)\.json\.attempts$", basename)
                    if attempt_match:
                        key = (str(int(attempt_match.group(1))), attempt_match.group(2),
                               attempt_match.group(3))
                        attempts = []
                        for line in contents.splitlines():
                            columns = line.split("\t")
                            try:
                                attempts.append({
                                    "attempt": int(columns[0]), "port": int(columns[1]),
                                    "status": int(columns[2]), "retryable": int(columns[3]),
                                    "started_ns": int(columns[4]), "finished_ns": int(columns[5]),
                                })
                            except (ValueError, IndexError):
                                continue
                        client_attempts[key] = attempts
                        continue
                    timing_match = re.search(r"s(\d+)_(h\d+)_(h\d+)\.json\.timing$", basename)
                    if timing_match:
                        source_timing_count += 1
                        key = (str(int(timing_match.group(1))), timing_match.group(2),
                               timing_match.group(3))
                        columns = contents.strip().split("\t")
                        try:
                            status = int(columns[0])
                            duration = (int(columns[2]) - int(columns[1])) / 1000000000.0
                            source_durations[key] = duration
                            if status != 0:
                                source_errors[key] = {
                                    "error": "iperf3 client exited non-zero",
                                    "exit_code": status,
                                    "client_runtime_s": duration,
                                }
                        except (ValueError, IndexError):
                            source_errors[key] = {
                                "error": "malformed iperf3 client timing record",
                                "exit_code": "",
                                "client_runtime_s": "",
                            }
                        continue
                    result_match = re.search(r"s(\d+)_(h\d+)_(h\d+)\.json$", basename)
                    if not result_match:
                        continue
                    key = (str(int(result_match.group(1))), result_match.group(2),
                           result_match.group(3))
                    try:
                        data = json.loads(contents)
                        if data.get("error"):
                            raise ValueError(str(data["error"]))
                        end = data.get("end") or {}
                        summary = end.get("sum") or end.get("sum_received") or end.get("sum_sent")
                        if not summary:
                            raise ValueError("iperf3 JSON missing end summary")
                        throughput = float(summary["bits_per_second"]) / 1000000.0
                        loss = float(summary["lost_percent"])
                        jitter = float(summary["jitter_ms"])
                        packets = int(summary.get("packets", 0))
                        lost_packets = int(summary.get("lost_packets", 0))
                        if (not all(math.isfinite(value) for value in (throughput, loss, jitter))
                                or throughput < 0 or loss < 0 or loss > 100 or jitter < 0):
                            raise ValueError("non-finite or out-of-range UDP summary")
                        if packets <= 0:
                            raise ValueError("iperf3 reported zero packets")
                        if throughput == 0 and loss == 0:
                            raise ValueError("zero throughput with zero loss and no explanation")
                        if key not in source_durations:
                            raise ValueError("iperf3 client timing record missing")
                        source_results[key] = {
                            "throughput_mbps": throughput,
                            "lost_percent": loss,
                            "jitter_ms": jitter,
                            "packets": packets,
                            "lost_packets": lost_packets,
                        }
                    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
                        timing = source_errors.get(key, {})
                        source_errors[key] = {
                            "error": str(exc)[:400],
                            "exit_code": timing.get("exit_code", ""),
                            "client_runtime_s": timing.get("client_runtime_s", ""),
                        }
        except Exception as exc:
            source_errors[("", host_name, "")] = {
                "error": "could not read Docker results: %s" % str(exc)[:350],
                "exit_code": "",
                "client_runtime_s": "",
            }
        return source_results, source_errors, source_durations, source_steps, source_timing_count

    with ThreadPoolExecutor(max_workers=4) as pool:
        archive_timing_count = 0
        for source_results, source_errors, source_durations, source_steps, timing_count in pool.map(read_results, range(4)):
            parsed.update(source_results)
            errors.update(source_errors)
            client_durations.update(source_durations)
            archive_timing_count += timing_count
            for step_index, values in source_steps.items():
                step_metrics.setdefault(step_index, []).append(values)

    expected_keys = set((str(int(second)), source, destination)
                        for second, source, destination, _, _, _, _ in expected)
    expected_ports = {(str(int(second)), source, destination): (port, step_index % IPERF_SERVER_SLOTS)
                      for second, source, destination, _, _, step_index, port in expected}
    for key, attempts in client_attempts.items():
        if attempts:
            final = attempts[-1]
            final_slot = (final["port"] - BASE_PORT -
                          (HOSTS.index(key[1]) * 4 + HOSTS.index(key[2]))) // 16
            expected_ports[key] = (final["port"], final_slot)
    for key in expected_keys:
        if key not in parsed and key not in errors:
            errors[key] = {"error": "missing iperf3 result JSON",
                           "exit_code": "", "client_runtime_s": client_durations.get(key, "")}

    with open(output_path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for second, source, destination, demand, _, _, _ in expected:
            key = (str(int(second)), source, destination)
            result = parsed.get(key, {"throughput_mbps": 0.0,
                                      "lost_percent": 100.0, "jitter_ms": 0.0,
                                      "packets": 0, "lost_packets": 0})
            writer.writerow({"second": second, "src": source, "dst": destination,
                             "demand_mbps": demand, **result})

    with open(output_path + ".errors.csv", "w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=error_fields)
        writer.writeheader()
        for key, detail in sorted(errors.items()):
            port, slot = expected_ports.get(key, ("", ""))
            writer.writerow({"second": key[0], "src": key[1], "dst": key[2],
                             "server_port": port, "server_slot": slot,
                             "error": detail.get("error", "unknown client error"),
                             "iperf_exit_code": detail.get("exit_code", ""),
                             "client_runtime_s": detail.get("client_runtime_s", "")})

    attempt_path = output_path + ".attempts.csv"
    attempt_fields = ["second", "src", "dst", "attempt", "server_port", "server_slot",
                      "exit_code", "retryable_udp_setup_error", "client_runtime_s",
                      "recovered_by_later_attempt"]
    recovered_count = 0
    attempt_count = 0
    with open(attempt_path, "w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=attempt_fields)
        writer.writeheader()
        for key, attempts in sorted(client_attempts.items()):
            recovered = key in parsed
            for attempt in attempts:
                duration = (attempt["finished_ns"] - attempt["started_ns"]) / 1000000000.0
                was_recovered = int(recovered and attempt["status"] != 0)
                recovered_count += was_recovered
                attempt_count += 1
                slot = (attempt["port"] - BASE_PORT -
                        (HOSTS.index(key[1]) * 4 + HOSTS.index(key[2]))) // 16
                writer.writerow({"second": key[0], "src": key[1], "dst": key[2],
                                 "attempt": attempt["attempt"], "server_port": attempt["port"],
                                 "server_slot": slot, "exit_code": attempt["status"],
                                 "retryable_udp_setup_error": attempt["retryable"],
                                 "client_runtime_s": "%.6f" % duration,
                                 "recovered_by_later_attempt": was_recovered})

    launch_times = [max(item["launch_s"] for item in values)
                    for _, values in sorted(step_metrics.items()) if values]
    launch_lateness = [max(item["late_s"] for item in values)
                       for _, values in sorted(step_metrics.items()) if values]
    runtimes = list(client_durations.values())
    sorted_runtimes = sorted(runtimes)
    runtime_p95 = (sorted_runtimes[min(len(sorted_runtimes) - 1,
                                       int(0.95 * len(sorted_runtimes)))]
                   if sorted_runtimes else 0.0)
    sorted_launch = sorted(launch_times)
    launch_p95 = (sorted_launch[min(len(sorted_launch) - 1,
                                    int(0.95 * len(sorted_launch)))]
                  if sorted_launch else 0.0)
    max_late_ms = max(launch_lateness or [0.0]) * 1000.0
    slow_client = max(client_durations.items(), key=lambda item: item[1]) if client_durations else None
    print(
        "Replay timing: setup_s=%.3f schedule_s=%.3f batch_launch_mean_s=%.4f "
        "batch_launch_p95_s=%.4f batch_launch_max_s=%.4f max_lateness_ms=%.1f "
        "client_runtime_mean_s=%.3f client_runtime_p95_s=%.3f client_runtime_max_s=%.3f" % (
            setup_seconds, schedule_seconds,
            sum(launch_times) / float(len(launch_times)) if launch_times else 0.0,
            launch_p95, max(sorted_launch or [0.0]), max_late_ms,
            sum(runtimes) / float(len(runtimes)) if runtimes else 0.0,
            runtime_p95, max(sorted_runtimes or [0.0]),
        )
    )
    if slow_client:
        print("Replay slowest client: second=%s %s->%s process_s=%.3f" %
              (slow_client[0][0], slow_client[0][1], slow_client[0][2], slow_client[1]))
    failed = len(errors)
    print("Replay integrity: expected=%d measured=%d failed=%d" %
          (len(expected), len(parsed), failed))
    print("Replay UDP setup attempts: attempts=%d recovered=%d unrecovered=%d" %
          (attempt_count, recovered_count, failed))
    print("Replay artifact counts: client_timing_files=%d expected=%d schedule_steps=%d expected=%d" %
          (archive_timing_count, len(expected), len(step_metrics), len(rows)))
    for key, detail in list(sorted(errors.items()))[:10]:
        port, slot = expected_ports.get(key, ("", ""))
        print("Replay error: second=%s %s->%s port=%s slot=%s exit=%s runtime_s=%s reason=%s" %
              (key[0], key[1], key[2], port, slot, detail.get("exit_code", ""),
               detail.get("client_runtime_s", ""), detail.get("error", "unknown")))

    def cleanup_container(host_name):
        directory = shlex.quote(container_dirs[host_name])
        net.get(host_name).cmd("pkill -x iperf3 >/dev/null 2>&1 || true; rm -rf %s" % directory)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(cleanup_container, HOSTS))
    return replay_wall_seconds


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--trace", required=True)
    p.add_argument("--phase", choices=["training", "evaluation"], default="evaluation")
    p.add_argument("--output", required=True)
    p.add_argument("--seconds", type=int, default=10)
    p.error("Use replay(net, ...) from the active ComNetsEmu topology CLI; host-side iperf3 is not supported")


if __name__ == "__main__":
    main()
