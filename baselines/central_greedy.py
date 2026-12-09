#!/usr/bin/env python3
"""Small Central Greedy baseline helper for short Gate 4 runs."""
import re
import time


def _port_counters(switch, port):
    output = switch.cmd("ovs-ofctl -O OpenFlow13 dump-ports %s %s" % (switch.name, port))
    rx = re.search(r"rx pkts=\d+, bytes=(\d+)", output)
    tx = re.search(r"tx pkts=\d+, bytes=(\d+)", output)
    return {"rx_bytes": int(rx.group(1)) if rx else 0,
            "tx_bytes": int(tx.group(1)) if tx else 0}


def sample_utilization(edges, edge_core_ports, interval_s=1.0):
    before = tx_snapshot(edges, edge_core_ports)
    time.sleep(interval_s)
    return utilization_since(edges, edge_core_ports, before, interval_s)


def tx_snapshot(edges, edge_core_ports):
    before = {}
    for key, info in edge_core_ports.items():
        before[key] = _port_counters(edges[key[0]], info[0])
    return before


def utilization_since(edges, edge_core_ports, before, interval_s):
    rates = {}
    for key, info in edge_core_ports.items():
        after = _port_counters(edges[key[0]], info[0])
        rx_bps = max(0, after["rx_bytes"] - before[key]["rx_bytes"]) * 8.0 / interval_s
        tx_bps = max(0, after["tx_bytes"] - before[key]["tx_bytes"]) * 8.0 / interval_s
        # Full-duplex link utilization is the maximum directional load.
        rates[key] = max(rx_bps, tx_bps) / 10000000.0
    return rates


class CentralGreedyController(object):
    """Periodic centralized threshold policy for the experiment baseline."""
    def __init__(self, manager, edges, edge_core_ports,
                 lower_utilization=0.20, upper_utilization=0.80):
        self.manager = manager
        self.edges = edges
        self.edge_core_ports = edge_core_ports
        self.lower = lower_utilization
        self.upper = upper_utilization
        self.before = tx_snapshot(edges, edge_core_ports)

    def step(self, interval_s):
        rates = utilization_since(self.edges, self.edge_core_ports,
                                  self.before, interval_s)
        self.before = tx_snapshot(self.edges, self.edge_core_ports)
        actions = []
        for edge in self.manager.edge_names:
            active = [(edge, core) for core in self.manager.core_names
                      if (edge, core) not in self.manager.sleeping]
            sleeping = [(edge, core) for core in self.manager.core_names
                        if (edge, core) in self.manager.sleeping]
            if not active:
                continue
            link_rates = [(rates.get(key, 0.0), key[1]) for key in active]
            mean_active = sum(rate for rate, _ in link_rates) / float(len(active))
            if sleeping and mean_active >= self.upper:
                _, core = min(sleeping, key=lambda key: key[1])
                self.manager.wake(edge, core)
                actions.append((edge, core, "wake", "active_utilization_over_upper"))
                continue
            if len(active) <= 1:
                continue
            total_utilization = sum(rate for rate, _ in link_rates)
            projected = total_utilization / float(len(active) - 1)
            rate, core = min(link_rates)
            if rate < self.lower and projected < self.lower:
                try:
                    self.manager.sleep(edge, core)
                    actions.append((edge, core, "sleep", "projected_utilization_below_lower"))
                except RuntimeError as exc:
                    actions.append((edge, core, "keep", "connectivity_guard:%s" % str(exc)))
        return actions


def run(net, manager, edges, edge_core_ports, trace_path, phase,
        output_path, seconds=10, lower_utilization=0.20):
    """Sleep the least-used link once if its sampled utilization is low."""
    from traffic.replayer import replay
    replay(net, trace_path, phase, output_path, seconds)
    rates = sample_utilization(edges, edge_core_ports, 0.25)
    candidates = [(rate, edge, core) for (edge, core), rate in rates.items()
                  if (edge, core) not in manager.sleeping]
    if candidates:
        rate, edge, core = min(candidates)
        if rate < lower_utilization:
            manager.sleep(edge, core)
    return rates
