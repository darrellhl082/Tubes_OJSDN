#!/usr/bin/env python3
"""Always-On baseline helper for a live Gate 4 topology."""


def apply(manager):
    """Wake any test-slept links and restore all select-group buckets."""
    for edge, core in list(manager.sleeping):
        manager.wake(edge, core)
    manager.refresh_groups()


def run(net, manager, trace_path, phase, output_path, seconds=10):
    apply(manager)
    from traffic.replayer import replay
    replay(net, trace_path, phase, output_path, seconds)
