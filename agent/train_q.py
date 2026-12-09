#!/usr/bin/env python3
"""Pretrain shared Q-table in a lightweight queue/energy simulator."""
import argparse
import csv
import json
import math
import os
import random

from agent.qpolicy import QPolicy, discretize
from agent.simulator import QueueEnergySimulator


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="experiments/qlearning.json")
    parser.add_argument("--episodes", type=int)
    parser.add_argument("--seed", type=int, default=71)
    parser.add_argument("--out-q", default="results/q_table.json")
    parser.add_argument("--out-rewards", default="results/learning_curve.csv")
    args = parser.parse_args()
    with open(args.config, "r", encoding="utf-8") as stream:
        config = json.load(stream)
    episodes = args.episodes or int(config["episodes"])
    steps = int(config["steps_per_episode"])
    rng = random.Random(args.seed)
    weights = config["reward_weights"]
    sim_config = {"active_power_w": 10.0, "sleep_power_w": 0.5,
                  "wake_power_w": 10.0, "reward_weights": weights}
    policy = QPolicy(alpha=config["alpha"], gamma=config["gamma"],
                     epsilon=config["epsilon_start"], epsilon_min=config["epsilon_min"],
                     epsilon_decay=config["epsilon_decay"], seed=args.seed)
    os.makedirs(os.path.dirname(args.out_q) or ".", exist_ok=True)
    os.makedirs(os.path.dirname(args.out_rewards) or ".", exist_ok=True)
    rewards = []
    epsilon_history = []
    for episode in range(episodes):
        sim = QueueEnergySimulator(seed=args.seed + episode,
                                   capacity_packets=config["queue_capacity_packets"],
                                   config=sim_config)
        sim.reset(sleeping=bool(rng.randrange(2)), initial_queue=rng.randrange(10))
        burst = ("low", "medium", "high")[episode % 3]
        sigma = {"low": 0.05, "medium": 0.20, "high": 0.40}[burst]
        scale = rng.uniform(0.7, 1.3)
        phase = rng.random() * 2.0 * math.pi
        reward_sum = 0.0
        for step in range(steps):
            angle = 2.0 * math.pi * step / float(steps) + phase
            diurnal = 0.1 + 0.5 * (0.5 + 0.5 * math.sin(angle - math.pi / 2.0))
            spike = 2.0 if rng.random() < {"low": 0.01, "medium": 0.04, "high": 0.08}[burst] else 1.0
            load = min(9.8, 10.0 * diurnal * rng.lognormvariate(-0.5 * sigma * sigma, sigma) * scale * spike)
            backup = rng.random() > 0.1
            state, _, _ = sim.observe(load, backup)
            action = policy.choose(state)
            reward, metrics = sim.step(action, load, backup)
            next_state, _, _ = sim.observe(load, backup)
            policy.update(state, action, reward, next_state)
            reward_sum += reward
        policy.decay()
        rewards.append(reward_sum / float(steps))
        epsilon_history.append(policy.epsilon)
    policy.save(args.out_q, {"episodes": episodes, "steps_per_episode": steps,
                             "seed": args.seed, "training_bursts": ["low", "medium", "high"]})
    with open(args.out_rewards, "w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["episode", "mean_reward", "epsilon"])
        for index, reward in enumerate(rewards, start=1):
            writer.writerow([index, "%.8f" % reward, "%.6f" % epsilon_history[index - 1]])
    print("Training complete: episodes=%d steps=%d epsilon=%.4f" %
          (episodes, steps, policy.epsilon))
    print("Q-table: %s" % args.out_q)
    print("Learning curve: %s" % args.out_rewards)


if __name__ == "__main__":
    main()
