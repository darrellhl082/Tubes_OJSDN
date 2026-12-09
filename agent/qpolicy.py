#!/usr/bin/env python3
"""Shared 72-state, 3-action tabular Q-learning policy (Python 3.8)."""
import json
import random


UTIL_BINS = 4
QUEUE_BINS = 3
BACKUP_BINS = 2
TREND_BINS = 3
STATE_COUNT = UTIL_BINS * QUEUE_BINS * BACKUP_BINS * TREND_BINS
ACTION_NAMES = ["keep", "sleep", "wake"]


def discretize(utilization, queue_fraction, backup_active, trend):
    util_bin = min(3, max(0, int(float(utilization) * 4.0)))
    queue_bin = 0 if queue_fraction < 0.33 else 1 if queue_fraction < 0.70 else 2
    backup_bin = 1 if backup_active else 0
    trend_bin = 0 if trend < -0.02 else 2 if trend > 0.02 else 1
    return (((util_bin * QUEUE_BINS + queue_bin) * BACKUP_BINS + backup_bin)
            * TREND_BINS + trend_bin)


class QPolicy(object):
    def __init__(self, alpha=0.1, gamma=0.9, epsilon=1.0,
                 epsilon_min=0.05, epsilon_decay=0.995, seed=None, q_table=None):
        self.alpha = alpha
        self.gamma = gamma
        self.epsilon = epsilon
        self.epsilon_min = epsilon_min
        self.epsilon_decay = epsilon_decay
        self.random = random.Random(seed)
        self.q = q_table if q_table is not None else [[0.0] * 3 for _ in range(STATE_COUNT)]
        if len(self.q) != STATE_COUNT or any(len(row) != 3 for row in self.q):
            raise ValueError("Q-table must have shape 72x3")

    def greedy(self, state):
        row = self.q[state]
        maximum = max(row)
        ties = [index for index, value in enumerate(row) if value == maximum]
        return ties[0]

    def choose(self, state, epsilon=None):
        epsilon = self.epsilon if epsilon is None else epsilon
        if self.random.random() < epsilon:
            return self.random.randrange(3)
        return self.greedy(state)

    def update(self, state, action, reward, next_state):
        target = reward + self.gamma * max(self.q[next_state])
        self.q[state][action] += self.alpha * (target - self.q[state][action])

    def decay(self):
        self.epsilon = max(self.epsilon_min, self.epsilon * self.epsilon_decay)

    def save(self, path, metadata=None):
        payload = {"schema_version": 1, "states": STATE_COUNT,
                   "actions": ACTION_NAMES, "alpha": self.alpha,
                   "gamma": self.gamma, "epsilon": self.epsilon,
                   "q_table": self.q, "metadata": metadata or {}}
        with open(path, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, separators=(",", ":"))

    @classmethod
    def load(cls, path, epsilon=0.0):
        with open(path, "r", encoding="utf-8") as stream:
            payload = json.load(stream)
        if payload.get("states") != STATE_COUNT or payload.get("actions") != ACTION_NAMES:
            raise ValueError("Incompatible Q-table schema")
        return cls(alpha=float(payload["alpha"]), gamma=float(payload["gamma"]),
                   epsilon=epsilon, q_table=payload["q_table"])
