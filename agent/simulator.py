#!/usr/bin/env python3
"""Lightweight queue/energy environment used for Q-table pretraining."""
import random

from agent.qpolicy import discretize


class QueueEnergySimulator(object):
    def __init__(self, seed=1, capacity_packets=100, config=None):
        self.random = random.Random(seed)
        self.capacity = capacity_packets
        self.config = config or {"active_power_w": 10.0, "sleep_power_w": 0.5,
                                 "wake_power_w": 10.0,
                                 "reward_weights": {"energy": 1.0, "drop": 10.0,
                                                    "delay": 3.0, "toggle": 0.5}}
        self.queue = 0.0
        self.sleeping = False
        self.previous_util = 0.0
        self.elapsed_since_toggle = 100000.0

    def reset(self, sleeping=False, initial_queue=0.0):
        self.sleeping = bool(sleeping)
        self.queue = float(initial_queue)
        self.previous_util = 0.0
        self.elapsed_since_toggle = 100000.0

    def observe(self, load_mbps, backup_active):
        capacity_mbps = 5.0 if self.sleeping else 10.0
        utilization = min(1.5, load_mbps / capacity_mbps)
        trend = utilization - self.previous_util
        state = discretize(utilization, self.queue / self.capacity,
                           backup_active, trend)
        return state, utilization, trend

    def step(self, action, load_mbps, backup_active):
        old_sleeping = self.sleeping
        override = ""
        if self.sleeping and self.queue / float(self.capacity) > 0.70:
            self.sleeping = False
            override = "queue_over_70_percent"
        elif action == 1 and not backup_active:
            override = "no_active_backup"
        elif action in (1, 2) and self.elapsed_since_toggle < 3.0:
            override = "hold_down"
        elif action == 1:
            self.sleeping = True
        elif action == 2 and self.sleeping:
            self.sleeping = False
        toggled = old_sleeping != self.sleeping
        capacity_mbps = 5.0 if self.sleeping else 10.0
        utilization = min(1.5, load_mbps / capacity_mbps)
        generated = max(1.0, load_mbps * 83.333)
        service = capacity_mbps * 83.333
        offered = self.queue + generated
        self.queue = max(0.0, offered - service)
        dropped = max(0.0, self.queue - self.capacity)
        self.queue = min(float(self.capacity), self.queue)
        overflow = min(1.0, dropped / generated)
        delay = min(1.0, self.queue / float(self.capacity))
        power = (self.config["sleep_power_w"] if self.sleeping
                 else self.config["active_power_w"])
        energy_norm = min(1.0, power / self.config["active_power_w"])
        weights = self.config.get("reward_weights", {})
        reward = (-weights.get("energy", 1.0) * energy_norm
                  - weights.get("drop", 10.0) * overflow
                  - weights.get("delay", 3.0) * delay
                  - weights.get("toggle", 0.5) * float(toggled))
        self.elapsed_since_toggle = 0.0 if toggled else self.elapsed_since_toggle + 1.0
        self.previous_util = utilization
        return reward, {"energy_norm": energy_norm, "overflow_norm": overflow,
                        "delay_norm": delay, "toggle": int(toggled),
                        "queue_packets": self.queue, "utilization": utilization,
                        "override_reason": override}
