#!/usr/bin/env python3
"""Make-before-break control for the static destination select groups."""
import subprocess
import threading
import time
import csv
import os


class LinkManager(object):
    def __init__(self, edge_names, core_names, host_names, group_ids,
                 edges, cores, edge_core_ports, core_edge_ports,
                 drain_seconds=0.10, wake_seconds=0.75, state_log_path=None):
        self.edge_names = edge_names
        self.core_names = core_names
        self.host_names = host_names
        self.group_ids = group_ids
        self.edges = edges
        self.cores = cores
        self.edge_core_ports = edge_core_ports
        self.core_edge_ports = core_edge_ports
        self.drain_seconds = drain_seconds
        self.wake_seconds = wake_seconds
        self.sleeping = set()
        self.lock = threading.RLock()
        self.started = time.monotonic()
        self.state_log_path = state_log_path or os.environ.get("EAR_STATE_LOG")
        if self.state_log_path:
            parent = os.path.dirname(self.state_log_path)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
            with open(self.state_log_path, "w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow(["timestamp_s", "link", "state"])
                for edge in self.edge_names:
                    for core in self.core_names:
                        writer.writerow(["0.000000", "%s-%s" % (edge, core), "active"])

    def _log_state(self, edge, core, state):
        if not self.state_log_path:
            return
        with open(self.state_log_path, "a", newline="", encoding="utf-8") as stream:
            csv.writer(stream).writerow(["%.6f" % (time.monotonic() - self.started),
                                         "%s-%s" % (edge, core), state])

    def reset_state_log(self):
        """Start a new measurement window, excluding the run warm-up."""
        if not self.state_log_path:
            return
        with self.lock:
            self.started = time.monotonic()
            with open(self.state_log_path, "w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow(["timestamp_s", "link", "state"])
                for edge in self.edge_names:
                    for core in self.core_names:
                        state = "sleep" if (edge, core) in self.sleeping else "active"
                        writer.writerow(["0.000000", "%s-%s" % (edge, core), state])

    def _eligible(self, source_edge, destination_index, core):
        destination_edge = self.edge_names[destination_index]
        for edge, sleeping_core in self.sleeping:
            if core == sleeping_core and (source_edge == edge or destination_edge == edge):
                return False
        return True

    def _group_spec(self, source_edge, destination_index):
        gid = self.group_ids[destination_index]
        buckets = []
        for core in self.core_names:
            if self._eligible(source_edge, destination_index, core):
                buckets.append("bucket=output:%s" %
                               self.edge_core_ports[(source_edge, core)][0])
        if not buckets:
            raise RuntimeError("No active core path for %s to %s" %
                               (source_edge, self.host_names[destination_index]))
        return "group_id=%s,type=select,%s" % (gid, ",".join(buckets))

    def _affected_groups(self, edge):
        """Groups whose buckets change when an edge-core link changes state."""
        destination_index = self.edge_names.index(edge)
        affected = set()
        for index in range(len(self.host_names)):
            affected.add((edge, index))
        for source_edge in self.edge_names:
            affected.add((source_edge, destination_index))
        return sorted(affected)

    def refresh_groups(self, edge=None):
        """Refresh only groups affected by a link change, or all groups on reset."""
        if edge is None:
            affected = [(source_edge, destination_index)
                        for source_edge in self.edge_names
                        for destination_index in range(len(self.host_names))]
        else:
            affected = self._affected_groups(edge)
        for source_edge, destination_index in affected:
            spec = self._group_spec(source_edge, destination_index)
            self.edges[source_edge].cmd(
                "ovs-ofctl -O OpenFlow13 mod-group %s '%s'" % (source_edge, spec)
            )

    def _sleep_preserves_connectivity(self, edge, core):
        """Reject a sleep transition if it removes the last core path for any OD pair."""
        candidate = (edge, core)
        for source_edge in self.edge_names:
            for destination_index in range(len(self.host_names)):
                destination_edge = self.edge_names[destination_index]
                paths = [candidate_core for candidate_core in self.core_names
                         if (source_edge, candidate_core) not in self.sleeping
                         and (destination_edge, candidate_core) not in self.sleeping
                         and (source_edge, candidate_core) != candidate
                         and (destination_edge, candidate_core) != candidate]
                if not paths:
                    return False
        return True

    def sleep(self, edge, core):
        with self.lock:
            return self._sleep_locked(edge, core)

    def _sleep_locked(self, edge, core):
        key = (edge, core)
        if edge not in self.edge_names or core not in self.core_names:
            raise ValueError("Unknown edge/core: %s/%s" % key)
        if key in self.sleeping:
            return
        if not self._sleep_preserves_connectivity(edge, core):
            raise RuntimeError("Sleeping %s-%s would remove the last OD path" % key)
        self.sleeping.add(key)
        try:
            # Make-before-break: withdraw affected buckets, drain, then lower veths.
            self.refresh_groups(edge)
            time.sleep(self.drain_seconds)
            self.edges[edge].cmd("ip link set dev %s down" %
                                 self.edge_core_ports[(edge, core)][1])
            self.cores[core].cmd("ip link set dev %s down" %
                                 self.core_edge_ports[(edge, core)][1])
            self._log_state(edge, core, "sleep")
        except Exception:
            self.sleeping.remove(key)
            self.refresh_groups(edge)
            raise

    def wake(self, edge, core):
        with self.lock:
            return self._wake_locked(edge, core)

    def _wake_locked(self, edge, core):
        key = (edge, core)
        if key not in self.sleeping:
            return
        # Wake endpoints first. They count as active during this guard interval;
        # only after readiness delay are the paths reinserted into select groups.
        self.edges[edge].cmd("ip link set dev %s up" %
                             self.edge_core_ports[(edge, core)][1])
        self.cores[core].cmd("ip link set dev %s up" %
                             self.core_edge_ports[(edge, core)][1])
        self._log_state(edge, core, "waking")
        time.sleep(self.wake_seconds)
        self.sleeping.remove(key)
        self.refresh_groups(edge)
        self._log_state(edge, core, "active")
