#!/usr/bin/env python3
"""OpenFlow 1.3 port and tc qdisc telemetry helpers (Python 3.8)."""
import re
import subprocess


def _command(args):
    return subprocess.check_output(args, stderr=subprocess.STDOUT,
                                   universal_newlines=True)


def read_port_counters(switch, port):
    output = _command(["ovs-ofctl", "-O", "OpenFlow13", "dump-ports", switch, str(port)])
    blocks = re.split(r"\n(?=\s*port\s)", output)
    for block in blocks:
        if re.search(r"\bport\s+(?:%s|\"[^\"]+\")" % re.escape(str(port)), block):
            rx = re.search(r"rx pkts=\d+, bytes=(\d+)", block)
            tx = re.search(r"tx pkts=\d+, bytes=(\d+)", block)
            if rx and tx:
                return {"rx_bytes": int(rx.group(1)), "tx_bytes": int(tx.group(1))}
    raise ValueError("Port %s not present on %s" % (port, switch))


def read_qdisc(interface):
    output = _command(["tc", "-s", "qdisc", "show", "dev", interface])
    backlog_packets = 0
    dropped_packets = 0
    limits = []
    for line in output.splitlines():
        backlog = re.search(r"backlog\s+\S+\s+(\d+)p", line)
        if backlog:
            backlog_packets = max(backlog_packets, int(backlog.group(1)))
        dropped = re.search(r"\(dropped\s+(\d+),", line)
        if dropped:
            dropped_packets += int(dropped.group(1))
        limit = re.search(r"\blimit\s+(\d+)", line)
        if limit:
            limits.append(int(limit.group(1)))
    return {"backlog_packets": backlog_packets, "dropped_packets": dropped_packets,
            "capacity_packets": min(limits) if limits else 100}


class EWMAMonitor(object):
    def __init__(self, alpha=0.3):
        self.alpha = alpha
        self.previous = {}
        self.ewma = {}

    def sample(self, switch, port, key, interval_s=1.0, capacity_bps=10000000.0):
        current = read_port_counters(switch, port)
        previous = self.previous.get(key, current)
        self.previous[key] = current
        # Treat the link as full duplex: each direction has its own capacity.
        # Use the busier direction rather than adding RX and TX, which would
        # overstate utilization when both directions carry traffic.
        rx_rate = max(0, current["rx_bytes"] - previous["rx_bytes"]) * 8.0 / interval_s
        tx_rate = max(0, current["tx_bytes"] - previous["tx_bytes"]) * 8.0 / interval_s
        raw = max(rx_rate, tx_rate) / capacity_bps
        value = self.alpha * raw + (1.0 - self.alpha) * self.ewma.get(key, raw)
        self.ewma[key] = value
        return value
