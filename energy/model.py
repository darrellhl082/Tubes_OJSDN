#!/usr/bin/env python3
"""Virtual link energy model and transition-log accumulator (Python 3.8)."""
import csv
import json
from collections import defaultdict


DEFAULT_CONFIG = {
    "active_power_w": 10.0,
    "sleep_power_w": 0.5,
    "wake_power_w": 10.0,
}
ACTIVE_STATES = ("active", "waking")
SLEEP_STATES = ("sleep", "sleeping")
VALID_STATES = ACTIVE_STATES + SLEEP_STATES


def load_config(path=None):
    if path is None:
        return dict(DEFAULT_CONFIG)
    with open(path, "r", encoding="utf-8") as stream:
        config = json.load(stream)
    merged = dict(DEFAULT_CONFIG)
    merged.update(config)
    for key in DEFAULT_CONFIG:
        if not isinstance(merged[key], (int, float)) or merged[key] < 0:
            raise ValueError("%s must be a non-negative number" % key)
    return merged


def power_for_state(state, config):
    if state in ACTIVE_STATES:
        return float(config["wake_power_w"] if state == "waking" else config["active_power_w"])
    if state in SLEEP_STATES:
        return float(config["sleep_power_w"])
    raise ValueError("Unknown link state: %s" % state)


def read_events(path):
    events = []
    with open(path, "r", newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        expected = {"timestamp_s", "link", "state"}
        if not reader.fieldnames or not expected.issubset(set(reader.fieldnames)):
            raise ValueError("CSV header must include timestamp_s,link,state")
        for line_number, row in enumerate(reader, start=2):
            timestamp = float(row["timestamp_s"])
            link = row["link"].strip()
            state = row["state"].strip().lower()
            if timestamp < 0 or not link:
                raise ValueError("Invalid event at line %d" % line_number)
            if state not in VALID_STATES:
                raise ValueError("Invalid state at line %d: %s" % (line_number, state))
            events.append((timestamp, line_number, link, state))
    return sorted(events)


def accumulate(events, duration_s, config=None):
    """Return per-link Joules; each link must have a transition at t=0."""
    if duration_s <= 0:
        raise ValueError("duration_s must be positive")
    config = config or dict(DEFAULT_CONFIG)
    by_link = defaultdict(list)
    for timestamp, _, link, state in events:
        if timestamp > duration_s:
            raise ValueError("Event for %s occurs after experiment duration" % link)
        by_link[link].append((timestamp, state))
    result = {}
    for link, transitions in by_link.items():
        transitions.sort(key=lambda item: item[0])
        if not transitions or transitions[0][0] != 0:
            raise ValueError("Link %s needs an initial state at timestamp 0" % link)
        joules = 0.0
        state_durations = defaultdict(float)
        for index, (timestamp, state) in enumerate(transitions):
            next_time = transitions[index + 1][0] if index + 1 < len(transitions) else duration_s
            elapsed = max(0.0, next_time - timestamp)
            state_durations[state] += elapsed
            joules += power_for_state(state, config) * elapsed
        result[link] = {
            "duration_s": float(duration_s),
            "active_j": sum(state_durations[state] * power_for_state(state, config)
                            for state in ACTIVE_STATES),
            "sleep_j": sum(state_durations[state] * power_for_state(state, config)
                           for state in SLEEP_STATES),
            "total_j": joules,
        }
    return result


def write_summary(path, summary):
    with open(path, "w", newline="", encoding="utf-8") as stream:
        fields = ["link", "duration_s", "active_j", "sleep_j", "total_j"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for link in sorted(summary):
            writer.writerow({"link": link, **summary[link]})
