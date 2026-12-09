# Random Stress: Audit and Analysis

**Study:** `results/controller_comparison_random_bg_20261208`  
**Design:** Always-On, Central Greedy, and Micro-Agent across 10 paired seeds; each trace contains low, medium, and high load bands.

## Data validity

The scheduled design is complete: 30 of 30 method/seed cells have one audited valid result, with 10 runs per method and seeds 9901–9910 paired across methods. The metrics file contains 46 attempts: 30 valid runs and 16 invalid attempts. Those invalid attempts remain in the audit trail and are excluded from comparisons. The independent run audit accepts all 30 selected runs; it records 20 retryable UDP setup failures among attempts, with no unrecovered client errors.

Each valid run has 6480/6480 measured traffic rows, 720/720 warm-up rows, and at least 2624 latency samples. Each valid run-band has 2160/2160 traffic samples and zero client errors. Per-link telemetry coverage passes for all 30 runs. All 10 valid Micro-Agent runs have four Q-diagnostic records. The maximum observed CPU peak is 9.53%; the maximum 30-second sustained CPU peak is 6.05%.

Use `random_stress_run_audit.csv` to filter `random_stress_per_band.csv` and `random_stress_per_link.csv`: those files also include rows from invalid attempts.

## Energy and paired comparison

Energy reduction is relative to Always-On, using the configured virtual link-power model. The 95% intervals below are across the 10 valid runs per method.

| Method | Mean energy reduction | 95% CI | Mean run P99 | Mean drop ratio | Mean link flaps |
|---|---:|---:|---:|---:|---:|
| Always-On | 0.00% | 0.00–0.00% | 2.47 ms | 0.000751% | 0.0 |
| Central Greedy | 16.60% | 15.45–17.75% | 9.48 ms | 0.001315% | 3.8 |
| Micro-Agent | 44.35% | 43.04–45.66% | 30.30 ms | 0.008457% | 66.5 |

For the paired Micro-Agent minus Central Greedy energy-saving difference, the mean is **27.75 percentage points** (paired t 95% CI: **25.71 to 29.80 points**). An exact two-sided Wilcoxon signed-rank test gives **p = 0.00195**; Micro-Agent saved more energy in all 10 paired seeds.

## Load-band results

Values are means of the 10 valid run-level estimates in each band. P99 is the mean of each run's band-specific P99, not a pooled percentile across runs.

| Band | Central energy reduction | Micro-Agent energy reduction | P99 Always-On / Central / Micro-Agent | Micro-Agent drop ratio |
|---|---:|---:|---:|---:|
| Low | 5.94% | 47.17% | 0.23 / 0.21 / 0.41 ms | 0.00000% |
| Medium | 21.30% | 45.50% | 0.40 / 4.01 / 24.86 ms | 0.00083% |
| High | 22.56% | 40.38% | 17.36 / 35.27 / 57.16 ms | 0.01955% |

Micro-Agent's paired energy advantage over Central Greedy is positive in every band: 41.23 points in low (95% CI 41.22–41.24), 24.21 points in medium (21.92–26.50), and 17.81 points in high (13.16–22.46). Its mean modeled power rises from 84.53 W in low to 87.19 W in medium and 95.40 W in high, while its energy-saving ratio declines as load rises. This is consistent with activating more links under heavier demand.

## QoS and policy interpretation

P99 remains an outcome metric and did not invalidate any run. It does show a material latency trade-off: the mean run P99 is 30.30 ms for Micro-Agent versus 9.48 ms for Central Greedy and 2.47 ms for Always-On. In the high band, Micro-Agent's mean band P99 is 57.16 ms, with a maximum of 107 ms. Mean drop is also higher for Micro-Agent, although the paired 95% upper confidence bounds for drop increase remain below the configured absolute margin of 0.001 (0.1%).

The generated `random_stress_audit.json` reports `qos.pass=false` for both controlled methods because its main-stage logic applies the P99 margin even though the configuration says `p99_is_informational=true`. Interpret this as **the P99 margin is exceeded**, not as an invalid experiment or an active P99 rejection gate. The drop margin is met. The P99 comparison is strict because the Always-On mean P99 is only 2.47 ms, making the configured 10% margin 0.247 ms.

The Q table records 300 training episodes and was evaluated frozen with epsilon zero. However, `raw_vs_greedy_diff_pct=0` is tautological in the current diagnostic: `QPolicy.choose(..., epsilon=0)` calls the same Q-table argmax as `QPolicy.greedy`. It does not compare against the Central Greedy controller. Also, the mean guardrail override rate is 67.3%; `no_active_backup` is the dominant reason. Therefore the energy result supports the **Micro-Agent stack (frozen Q table plus guardrails and local control)**, but does not isolate the Q-learning algorithm's causal contribution from those mechanisms.

## Conclusion

For this topology and these random low/medium/high traces, the valid paired data supports the conclusion that the Micro-Agent mode uses less modeled link energy than both Always-On and Central Greedy. The energy advantage is statistically consistent across the 10 seeds and all three load bands. The result comes with higher P99 latency, more packet drops, and substantially more link flapping. It is a strong system-level energy result, not evidence that QoS is preserved or that Q-learning alone caused the gain.

Machine-generated audit artifacts are in `results/controller_comparison_random_bg_20261208/`: `random_stress_audit.json`, `random_stress_run_audit.csv`, `random_stress_per_band.csv`, and `random_stress_per_link.csv`.
