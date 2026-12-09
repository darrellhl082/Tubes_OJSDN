#!/usr/bin/env python3
"""Hard action guardrails for the rule ablation controller."""
import time


class Guardrail(object):
    def __init__(self, queue_fraction=0.70, hold_down_s=30.0):
        self.queue_fraction = queue_fraction
        self.hold_down_s = hold_down_s
        self.last_toggle = {}

    def decide(self, edge, core, requested, sleeping, queue_packets,
               capacity_packets, active_backup, now=None):
        now = time.time() if now is None else now
        key = (edge, core)
        if sleeping and capacity_packets > 0 and queue_packets / float(capacity_packets) > self.queue_fraction:
            return "wake", "queue_over_70_percent"
        if requested in ("sleep", "wake") and requested != ("sleep" if sleeping else "wake"):
            if now - self.last_toggle.get(key, -1e30) < self.hold_down_s:
                return "keep", "hold_down"
        if requested == "sleep" and not active_backup:
            return "keep", "no_active_backup"
        if requested in ("sleep", "wake") and requested != ("sleep" if sleeping else "wake"):
            self.last_toggle[key] = now
        return requested, ""
