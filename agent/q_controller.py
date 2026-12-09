#!/usr/bin/env python3
"""Apply a frozen/shared Q-table at an edge with hard safety guardrails."""
import statistics

from agent.guardrail import Guardrail
from agent.monitor import EWMAMonitor, read_qdisc
from agent.qpolicy import ACTION_NAMES, QPolicy, discretize


class QController(object):
    def __init__(self, manager, coop, edges, edge_core_ports, q_table,
                 hold_down_s=30.0, wake_utilization=0.80):
        self.manager = manager
        self.coop = coop
        self.edges = edges
        self.ports = edge_core_ports
        self.policy = QPolicy.load(q_table, epsilon=0.0)
        self.guardrail = Guardrail(0.70, hold_down_s)
        self.wake_utilization = wake_utilization
        self.monitor = EWMAMonitor()
        self.previous_util = {}
        self.steps = 0
        self.policy_steps = 0
        self.raw_greedy_diff = 0
        self.overrides = 0
        self.coop_denials = 0
        self.visited_states = {}

    def reset_diagnostics(self):
        self.steps = 0
        self.policy_steps = 0
        self.raw_greedy_diff = 0
        self.overrides = 0
        self.coop_denials = 0
        self.visited_states = {}

    def step(self, edge, interval_s=1.0):
        actions = []
        for core in self.manager.core_names:
            key = (edge, core)
            port, interface = self.ports[key]
            util = self.monitor.sample(edge, port, key, interval_s)
            qdisc = read_qdisc(interface)
            sleeping = key in self.manager.sleeping
            active_links = sum(1 for candidate in self.manager.core_names
                               if (edge, candidate) not in self.manager.sleeping)
            # Preserve at least two active core paths after a sleep transition.
            backup = active_links > 2
            queue_fraction = (qdisc["backlog_packets"] /
                              float(max(1, qdisc["capacity_packets"])))
            if (not sleeping and
                    (queue_fraction > 0.70 or util >= self.wake_utilization)):
                sleeping_backup = next((candidate for candidate in self.manager.core_names
                                        if (edge, candidate) in self.manager.sleeping), None)
                if sleeping_backup is not None:
                    reason = ("queue_over_70_percent" if queue_fraction > 0.70
                              else "utilization_over_80_percent")
                    self.manager.wake(edge, sleeping_backup)
                    self.coop.release_sleep(edge, sleeping_backup)
                    self.steps += 1
                    self.overrides += 1
                    actions.append({"edge": edge, "core": sleeping_backup,
                                    "state_id": -1, "raw_action": "keep",
                                    "greedy_action": "keep", "final_action": "wake",
                                    "override_reason": reason,
                                    "queue_packets": qdisc["backlog_packets"],
                                    "utilization_ewma": util})
                    continue
            trend = util - self.previous_util.get(key, util)
            self.previous_util[key] = util
            state = discretize(util, qdisc["backlog_packets"] /
                               float(max(1, qdisc["capacity_packets"])), backup, trend)
            self.visited_states[state] = self.visited_states.get(state, 0) + 1
            raw_action = self.policy.choose(state, epsilon=0.0)
            greedy_action = self.policy.greedy(state)
            requested = ACTION_NAMES[raw_action]
            previous_toggle = self.guardrail.last_toggle.get(key)
            final, reason = self.guardrail.decide(
                edge, core, requested, sleeping, qdisc["backlog_packets"],
                qdisc["capacity_packets"], backup)
            if final == "sleep" and not sleeping:
                if self.coop.request_sleep(edge, core):
                    try:
                        self.manager.sleep(edge, core)
                    except Exception:
                        self.coop.release_sleep(edge, core)
                        raise
                else:
                    if previous_toggle is None:
                        self.guardrail.last_toggle.pop(key, None)
                    else:
                        self.guardrail.last_toggle[key] = previous_toggle
                    final, reason = "keep", "coop_denied"
                    self.coop_denials += 1
            elif final == "wake" and sleeping:
                self.manager.wake(edge, core)
                self.coop.release_sleep(edge, core)
            overridden = final != requested
            self.steps += 1
            self.policy_steps += 1
            self.raw_greedy_diff += int(raw_action != greedy_action)
            self.overrides += int(overridden and reason != "coop_denied")
            actions.append({"edge": edge, "core": core, "state_id": state,
                            "raw_action": requested,
                            "greedy_action": ACTION_NAMES[greedy_action],
                            "final_action": final, "override_reason": reason,
                            "queue_packets": qdisc["backlog_packets"],
                            "utilization_ewma": util})
        return actions

    def diagnostics(self):
        flat_q = [value for row in self.policy.q for value in row]
        action_means = [statistics.mean(row[index] for row in self.policy.q)
                        for index in range(3)]
        state_spreads = [max(self.policy.q[state]) - min(self.policy.q[state])
                         for state in self.visited_states]
        return {"steps": self.steps,
                "policy_steps": self.policy_steps,
                "raw_vs_greedy_diff_pct": 100.0 * self.raw_greedy_diff / max(1, self.policy_steps),
                "guardrail_override_pct": 100.0 * self.overrides / max(1, self.steps),
                "cooperative_denial_pct": 100.0 * self.coop_denials / max(1, self.steps),
                "q_mean": statistics.mean(flat_q),
                "q_stdev": statistics.pstdev(flat_q),
                "q_min": min(flat_q),
                "q_max": max(flat_q),
                "q_action_means": action_means,
                "visited_state_count": len(state_spreads),
                "visited_state_spread_mean": statistics.mean(state_spreads) if state_spreads else 0.0,
                "visited_state_spread_min": min(state_spreads) if state_spreads else 0.0,
                "visited_state_spread_max": max(state_spreads) if state_spreads else 0.0,
                "visited_state_near_equal_pct": 100.0 * sum(1 for value in state_spreads
                                                              if value < 1e-3) / max(1, len(state_spreads))}
