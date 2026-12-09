#!/usr/bin/env python3
"""Generate this study's configurable three-band random stress trace."""
import argparse
import json
import math
import os
import random


def _random_rows(duration, seed, scale, warmup_s, trace_config):
    bands = list(trace_config["load_bands_mbps_per_edge"].items())
    if not bands:
        raise ValueError("at least one load band is required")
    max_edge = float(trace_config["max_edge_mbps"])
    max_pair = float(trace_config["max_od_mbps"])
    spike_probability = float(trace_config["spike_probability"])
    spike_min = float(trace_config["spike_multiplier_min"])
    spike_max = float(trace_config["spike_multiplier_max"])
    if (max_edge <= 0 or max_pair <= 0 or not 0 <= spike_probability <= 1 or
            spike_min < 1 or spike_max < spike_min):
        raise ValueError("invalid random-stress bounds")
    rng = random.Random(seed)
    warmup_s = min(max(0, int(warmup_s)), duration)
    measured_s = max(1, duration - warmup_s)
    edge_noise = [0.0] * 4
    spike_remaining = [0] * 4
    spike_multiplier = [1.0] * 4
    rows = []
    for second in range(duration):
        if second < warmup_s:
            _, band_load = bands[0]
            band_name = "warmup"
        else:
            measured_second = second - warmup_s
            band_index = min(len(bands) - 1,
                             (measured_second * len(bands)) // measured_s)
            band_name, band_load = bands[band_index]
        matrix = []
        for src in range(4):
            edge_noise[src] = 0.88 * edge_noise[src] + rng.gauss(0.0, 0.10)
            factor = math.exp(edge_noise[src] - 0.5 * 0.18 ** 2)
            if spike_remaining[src] <= 0 and rng.random() < spike_probability:
                spike_remaining[src] = rng.randint(4, 12)
                spike_multiplier[src] = rng.uniform(spike_min, spike_max)
            if spike_remaining[src] > 0:
                factor *= spike_multiplier[src]
                spike_remaining[src] -= 1
            edge_load = min(max_edge, max(1.0, band_load * scale * factor))
            weights = [rng.lognormvariate(0.0, 0.15) for _ in range(3)]
            demands = [0.0, 0.0, 0.0]
            active = [0, 1, 2]
            remaining = min(edge_load, 3.0 * max_pair)
            while active:
                weight_sum = sum(weights[index] for index in active)
                proposed = {index: remaining * weights[index] / weight_sum
                            for index in active}
                capped = [index for index in active if proposed[index] > max_pair]
                if not capped:
                    for index in active:
                        demands[index] = proposed[index]
                    break
                for index in capped:
                    demands[index] = max_pair
                    remaining -= max_pair
                    active.remove(index)
            line = []
            destination_index = 0
            for dst in range(4):
                if src == dst:
                    line.append(0.0)
                else:
                    line.append(round(demands[destination_index], 4))
                    destination_index += 1
            excess = sum(line) - edge_load
            if excess > 0:
                largest = max(range(4), key=lambda index: line[index])
                line[largest] = round(max(0.0, line[largest] - excess - 0.0001), 4)
            matrix.append(line)
        rows.append({"t": second, "load_band": band_name, "matrix_mbps": matrix})
    return rows


def _summary(rows):
    totals = [sum(sum(line) for line in row["matrix_mbps"]) for row in rows]
    edges = [[sum(row["matrix_mbps"][src]) for row in rows] for src in range(4)]
    bands = {}
    for row in rows:
        band = row["load_band"]
        bands[band] = bands.get(band, 0) + 1
    mean = sum(totals) / float(len(totals)) if totals else 0.0
    return {"seconds": len(rows), "mean_total_mbps": round(mean, 4),
            "peak_total_mbps": round(max(totals or [0.0]), 4),
            "peak_to_mean_ratio": round(max(totals) / mean, 4) if mean else 0.0,
            "edge_mean_mbps": [round(sum(values) / float(len(values)), 4)
                               for values in edges],
            "edge_peak_mbps": [round(max(values), 4) for values in edges],
            "load_band_seconds": bands}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", type=int, required=True)
    parser.add_argument("--burst", choices=["random_stress"], required=True)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--warmup-s", type=int, default=60)
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args()
    config_path = os.environ.get("EAR_STUDY_TRACE_CONFIG")
    if not config_path:
        parser.error("EAR_STUDY_TRACE_CONFIG must point to the study config")
    with open(config_path, "r", encoding="utf-8") as stream:
        config = json.load(stream)
    trace_config = config["trace"]
    if args.duration <= args.warmup_s or args.scale <= 0:
        parser.error("duration must exceed warmup and scale must be positive")
    os.makedirs(args.out_dir, exist_ok=True)
    training = _random_rows(args.duration, args.seed, args.scale,
                            args.warmup_s, trace_config)
    evaluation = _random_rows(args.duration, args.seed + 1000 + args.duration // 3,
                              args.scale, args.warmup_s, trace_config)
    result = {"schema_version": 1, "hosts": ["h1", "h2", "h3", "h4"],
              "units": "Mbps per directed pair", "burst": args.burst,
              "training": training, "evaluation": evaluation,
              "summary": {"training": _summary(training),
                          "evaluation": _summary(evaluation)}}
    path = os.path.join(args.out_dir, "%s_%ds_seed%d.json" %
                        (args.burst, args.duration, args.seed))
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(result, stream, separators=(",", ":"))
    print("Trace: %s" % path)
    print(json.dumps(result["summary"], sort_keys=True))


if __name__ == "__main__":
    main()
