#!/usr/bin/env python3
"""Create train/evaluation 4x4 diurnal demand matrices using stdlib only."""
import argparse
import json
import math
import os
import random


SIGMA = {"low": 0.05, "medium": 0.20, "high": 0.40}
RANDOM_STRESS_LEVELS = (("low", 6.0), ("normal", 8.0),
                        ("high", 10.0), ("extreme", 12.0))
RANDOM_STRESS_MAX_EDGE_MBPS = 14.19
RANDOM_STRESS_MAX_PAIR_MBPS = 5.0


def make_random_stress_trace(duration, seed, scale, warmup_s):
    """Create a seeded, correlated 4x4 stress trace with four load bands.

    Each trace starts with a low-load warm-up prefix. The measured portion
    ramps through the load bands in ascending order. A correlated lognormal
    factor and short spikes add reproducible variation. Per-pair
    demand is capped at one link's 10 Mbps rate.
    """
    rng = random.Random(seed)
    bands = list(RANDOM_STRESS_LEVELS)
    warmup_s = min(max(0, int(warmup_s)), duration)
    measured_s = max(1, duration - warmup_s)
    edge_noise = [0.0] * 4
    spike_remaining = [0] * 4
    spike_multiplier = [1.0] * 4
    rows = []

    for second in range(duration):
        if second < warmup_s:
            band_name, band_load = "warmup", RANDOM_STRESS_LEVELS[0][1]
        else:
            measured_second = second - warmup_s
            band_index = min(len(bands) - 1,
                             (measured_second * len(bands)) // measured_s)
            band_name, band_load = bands[band_index]
        matrix = []
        for src in range(4):
            edge_noise[src] = (0.88 * edge_noise[src] +
                               rng.gauss(0.0, 0.10))
            factor = math.exp(edge_noise[src] - 0.5 * 0.18 ** 2)
            if spike_remaining[src] <= 0 and rng.random() < 0.008:
                spike_remaining[src] = rng.randint(4, 12)
                spike_multiplier[src] = rng.uniform(1.10, 1.30)
            if spike_remaining[src] > 0:
                factor *= spike_multiplier[src]
                spike_remaining[src] -= 1
            edge_load = min(RANDOM_STRESS_MAX_EDGE_MBPS,
                            max(1.0, band_load * scale * factor))

            weights = [rng.lognormvariate(0.0, 0.15) for _ in range(3)]
            demands = [0.0, 0.0, 0.0]
            active = list(range(3))
            remaining = min(edge_load, 3.0 * RANDOM_STRESS_MAX_PAIR_MBPS)
            while active:
                weight_sum = sum(weights[index] for index in active)
                proposed = {index: remaining * weights[index] / weight_sum
                            for index in active}
                capped = [index for index in active
                          if proposed[index] > RANDOM_STRESS_MAX_PAIR_MBPS]
                if not capped:
                    for index in active:
                        demands[index] = proposed[index]
                    break
                for index in capped:
                    demands[index] = RANDOM_STRESS_MAX_PAIR_MBPS
                    remaining -= RANDOM_STRESS_MAX_PAIR_MBPS
                    active.remove(index)

            line = []
            destination_index = 0
            for dst in range(4):
                if src == dst:
                    line.append(0.0)
                else:
                    demand = demands[destination_index]
                    line.append(round(demand, 4))
                    destination_index += 1
            rounded_total = sum(line)
            if rounded_total > edge_load:
                largest_pair = max(range(4), key=lambda index: line[index])
                excess = rounded_total - edge_load
                line[largest_pair] = round(
                    max(0.0, line[largest_pair] - excess - 0.0001), 4)
            matrix.append(line)
        rows.append({"t": second, "load_band": band_name,
                     "matrix_mbps": matrix})
    return rows


def make_trace(duration, burst, seed, phase, scale, warmup_s=60):
    if burst == "random_stress":
        return make_random_stress_trace(duration, seed + int(phase), scale,
                                        warmup_s)
    rng = random.Random(seed)
    rows = []
    for second in range(duration):
        angle = 2.0 * math.pi * ((second + phase) % duration) / float(duration)
        diurnal = 0.1 + 0.5 * (0.5 + 0.5 * math.sin(angle - math.pi / 2.0))
        matrix = []
        for src in range(4):
            line = []
            for dst in range(4):
                if src == dst:
                    line.append(0.0)
                    continue
                weight = (1.0 + ((src * 7 + dst * 3) % 5)) / 9.0
                noise = rng.lognormvariate(-0.5 * SIGMA[burst] ** 2, SIGMA[burst])
                spike = 2.0 if rng.random() < (0.01 if burst == "low" else 0.04 if burst == "medium" else 0.08) else 1.0
                mbps = min(2.0, max(0.0, 10.0 * diurnal * weight * noise * spike * scale))
                line.append(round(mbps, 4))
            matrix.append(line)
        rows.append({"t": second, "matrix_mbps": matrix})
    return rows


def summarize(rows):
    total_by_second = [sum(sum(row) for row in item["matrix_mbps"]) for item in rows]
    mean = sum(total_by_second) / float(len(total_by_second)) if total_by_second else 0.0
    peak = max(total_by_second) if total_by_second else 0.0
    edge_totals = [[] for _ in range(4)]
    band_seconds = {}
    for item in rows:
        matrix = item["matrix_mbps"]
        for src in range(4):
            edge_totals[src].append(sum(matrix[src]))
        band = item.get("load_band")
        if band:
            band_seconds[band] = band_seconds.get(band, 0) + 1
    edge_mean = [sum(values) / float(len(values)) if values else 0.0
                 for values in edge_totals]
    edge_peak = [max(values) if values else 0.0 for values in edge_totals]
    return {"seconds": len(rows), "peak_total_mbps": round(peak, 4),
            "mean_total_mbps": round(mean, 4),
            "peak_to_mean_ratio": round(peak / mean, 4) if mean else 0.0,
            "edge_mean_mbps": [round(value, 4) for value in edge_mean],
            "edge_peak_mbps": [round(value, 4) for value in edge_peak],
            "load_band_seconds": band_seconds}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--duration", type=int, default=3600)
    p.add_argument("--burst", choices=sorted(list(SIGMA) + ["random_stress"]),
                   default="medium")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--out-dir", default="traffic/traces")
    p.add_argument("--scale", type=float, default=1.0)
    p.add_argument("--warmup-s", type=int, default=60)
    args = p.parse_args()
    if args.duration < 2 or args.scale <= 0:
        p.error("duration must be >=2 and scale must be >0")
    if not os.path.isdir(args.out_dir):
        os.makedirs(args.out_dir)
    if args.warmup_s < 0 or args.warmup_s >= args.duration:
        p.error("warmup-s must be >=0 and less than duration")
    train = make_trace(args.duration, args.burst, args.seed, 0, args.scale,
                       args.warmup_s)
    evaluation = make_trace(args.duration, args.burst, args.seed + 1000,
                            args.duration // 3, args.scale, args.warmup_s)
    result = {"schema_version": 1, "hosts": ["h1", "h2", "h3", "h4"],
              "units": "Mbps per directed pair", "burst": args.burst,
              "training": train, "evaluation": evaluation,
              "summary": {"training": summarize(train), "evaluation": summarize(evaluation)}}
    path = os.path.join(args.out_dir, "%s_%ds_seed%d.json" % (args.burst, args.duration, args.seed))
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(result, stream, separators=(",", ":"))
    print("Trace: %s" % path)
    print(json.dumps(result["summary"], sort_keys=True))


if __name__ == "__main__":
    main()
