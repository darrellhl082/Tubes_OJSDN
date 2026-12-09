#!/usr/bin/env python3
"""Gate 1 ComNetsEmu topology: 4 Docker clients, 4 edge and 4 core OVS."""
from __future__ import print_function

import os
import json
import shlex
import subprocess
import sys
import time
import threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from comnetsemu.net import Containernet
from mininet.cli import CLI
from mininet.link import TCLink
from mininet.log import info, setLogLevel
from mininet.node import OVSSwitch

try:
    from link_manager import LinkManager
except ImportError:
    from topo.link_manager import LinkManager
try:
    from traffic.replayer import replay as replay_traffic
except ImportError:
    from replayer import replay as replay_traffic
from agent.coop import CoopClient, CoopServer
from agent.rule_ablation import RuleAblation
from agent.guardrail import Guardrail
from agent.q_controller import QController


CLIENT_IMAGE = os.environ.get("EAR_CLIENT_IMAGE", "iperf3:3.7")
EDGE_NAMES = ["e1", "e2", "e3", "e4"]
CORE_NAMES = ["c1", "c2", "c3", "c4"]
HOST_NAMES = ["h1", "h2", "h3", "h4"]
HOST_IPS = ["10.0.0.%d/24" % n for n in range(1, 5)]


def run_checked(node, command):
    output = node.cmd(command)
    if "Error" in output or "error" in output:
        raise RuntimeError("Command failed on %s: %s\n%s" % (node.name, command, output))
    return output


def configure_static_forwarding(net, host_macs, host_edges):
    """Install destination-specific select groups and static MAC flows."""
    group_ids = [101 + index for index in range(len(HOST_NAMES))]
    edge_core_ports = {}
    core_edge_ports = {}
    for edge_name in EDGE_NAMES:
        edge = net.get(edge_name)
        for destination_index, _ in enumerate(HOST_NAMES):
            buckets = []
            for core_name in CORE_NAMES:
                edge_intf, core_intf = edge.connectionsTo(net.get(core_name))[0]
                edge_core_ports[(edge_name, core_name)] = (edge.ports[edge_intf], edge_intf.name)
                core_edge_ports[(edge_name, core_name)] = (net.get(core_name).ports[core_intf], core_intf.name)
                buckets.append("bucket=output:%s" % edge.ports[edge_intf])
            spec = "group_id=%s,type=select,%s" % (group_ids[destination_index], ",".join(buckets))
            run_checked(edge, "ovs-ofctl -O OpenFlow13 add-group %s '%s'" % (edge_name, spec))

        host_name = HOST_NAMES[EDGE_NAMES.index(edge_name)]
        host = net.get(host_name)
        host_port = edge.ports[edge.connectionsTo(host)[0][0]]
        for host_index, mac in enumerate(host_macs):
            destination_edge = host_edges[host_index]
            if destination_edge == edge_name:
                actions = "output:%s" % host_port
            else:
                actions = "group:%s" % group_ids[host_index]
            flow = "priority=100,in_port=%s,dl_dst=%s,actions=%s" % (host_port, mac, actions)
            run_checked(edge, "ovs-ofctl -O OpenFlow13 add-flow %s '%s'" % (edge_name, flow))

    for host_index, mac in enumerate(host_macs):
        for core_name in CORE_NAMES:
            core = net.get(core_name)
            destination_edge = net.get(host_edges[host_index])
            for intf in core.intfList():
                if intf.link and destination_edge in (intf.link.intf1.node, intf.link.intf2.node):
                    flow = "priority=100,dl_dst=%s,actions=output:%s" % (mac, core.ports[intf])
                    run_checked(core, "ovs-ofctl -O OpenFlow13 add-flow %s '%s'" % (core_name, flow))
                    break

    # Explicitly route frames arriving from the core to the directly attached client.
    for index, host_name in enumerate(HOST_NAMES):
        edge = net.get(host_edges[index])
        client = net.get(host_name)
        host_port = edge.ports[edge.connectionsTo(client)[0][0]]
        flow = "priority=200,dl_dst=%s,actions=output:%s" % (host_macs[index], host_port)
        run_checked(edge, "ovs-ofctl -O OpenFlow13 add-flow %s '%s'" % (edge.name, flow))
    return group_ids, edge_core_ports, core_edge_ports


class Gate2CLI(CLI):
    """CLI with explicit link controls and an iperf3 loss smoke test."""
    manager = None
    ablation_threads = {}
    ablation_stop = None
    q_threads = {}
    q_stop = None
    q_controllers = {}
    greedy_thread = None
    greedy_stop = None

    def default(self, line):
        """Accept documented hyphenated aliases as well as Python underscores."""
        parts = line.split(None, 1)
        if parts:
            method = "do_" + parts[0].replace("-", "_")
            handler = getattr(self, method, None)
            if handler is not None:
                return handler(parts[1] if len(parts) > 1 else "")
        return CLI.default(self, line)

    def do_sleep(self, line):
        """sleep EDGE CORE (example: sleep e1 c1)"""
        args = line.split()
        if len(args) != 2:
            print("Usage: sleep EDGE CORE")
            return
        self.manager.sleep(args[0], args[1])
        print("Slept %s-%s after bucket withdrawal and drain." % tuple(args))

    def do_wake(self, line):
        """wake EDGE CORE (example: wake e1 c1)"""
        args = line.split()
        if len(args) != 2:
            print("Usage: wake EDGE CORE")
            return
        self.manager.wake(args[0], args[1])
        print("Woke %s-%s; buckets restored after %.2f s." %
              (args[0], args[1], self.manager.wake_seconds))

    def do_smoke(self, line):
        """smoke EDGE CORE: iperf3 h1->h2 while link sleeps, then JSON loss."""
        args = line.split()
        if len(args) != 2:
            print("Usage: smoke EDGE CORE")
            return
        server = self.mn.get("h2")
        client = self.mn.get("h1")
        server.cmd("pkill -x iperf3 >/dev/null 2>&1; iperf3 -s -D -p 5201")
        time.sleep(0.5)
        process = client.popen(["iperf3", "-c", "10.0.0.2", "-p", "5201", "-u",
                                "-b", "1M", "-t", "12", "-i", "1", "-J"])
        try:
            time.sleep(2)
            self.manager.sleep(args[0], args[1])
            time.sleep(6)
            self.manager.wake(args[0], args[1])
            output, _ = process.communicate(timeout=10)
            if isinstance(output, bytes):
                output = output.decode("utf-8")
            result = json.loads(output)
            loss = result["end"]["sum"]["lost_percent"]
            print("iperf3 UDP packet loss: %.6f%%" % loss)
            print("SMOKE PASS" if loss == 0 else "SMOKE FAIL: packet loss observed")
        except Exception:
            process.kill()
            raise
        finally:
            server.cmd("pkill -x iperf3 >/dev/null 2>&1")

    def do_replay(self, line):
        """replay TRACE PHASE CSV [SECONDS [START_SECOND]]."""
        args = shlex.split(line)
        if len(args) not in (3, 4, 5):
            print("Usage: replay TRACE.json training|evaluation OUTPUT.csv [SECONDS [START_SECOND]]")
            return
        seconds = int(args[3]) if len(args) >= 4 else None
        start_second = int(args[4]) if len(args) == 5 else 0
        if seconds is None:
            with open(args[0], "r", encoding="utf-8") as stream:
                seconds = len(json.load(stream)[args[1]]) - start_second
        print("Replay measurement starting.")
        wall_seconds = replay_traffic(self.mn, args[0], args[1], args[2], seconds, start_second)
        print("Replay complete: %s wall_s=%.3f logical_s=%d" %
              (args[2], wall_seconds, seconds))

    def do_replay_warmup(self, line):
        """Replay an unmeasured trace prefix consistently before every mode."""
        args = shlex.split(line)
        if len(args) not in (4, 5):
            print("Usage: replay_warmup TRACE.json PHASE CSV SECONDS [START_SECOND]")
            return
        seconds = int(args[3])
        start_second = int(args[4]) if len(args) == 5 else 0
        wall = replay_traffic(self.mn, args[0], args[1], args[2], seconds, start_second)
        print("Warmup replay complete: %s wall_s=%.3f logical_s=%d start_s=%d" %
              (args[2], wall, seconds, start_second))

    def do_alwayson(self, line):
        """alwayson: restore all links and all select buckets."""
        from baselines.always_on import apply
        apply(self.manager)
        print("Always-On baseline active.")

    def do_energy_reset(self, line):
        """Reset state-transition energy log at measurement start."""
        self.manager.reset_state_log()
        print("Energy state log reset; measurement window started.")

    def do_ablation(self, line):
        """ablation EDGE [CYCLES]: run local threshold+guardrail agent."""
        args = line.split()
        if len(args) not in (1, 2) or args[0] not in EDGE_NAMES:
            print("Usage: ablation EDGE [CYCLES]")
            return
        cycles = int(args[1]) if len(args) == 2 else 1
        controller = RuleAblation(self.manager, self.coop, self.edge_nodes,
                                  self.edge_core_ports)
        for cycle in range(cycles):
            actions = controller.step(args[0], interval_s=1.0)
            for edge, core, requested, final, reason in actions:
                if requested != "keep" or final != "keep":
                    print("cycle=%d link=%s-%s requested=%s final=%s reason=%s" %
                          (cycle + 1, edge, core, requested, final, reason or "none"))
            if cycle + 1 < cycles:
                time.sleep(1.0)

    def _ablation_worker(self, edge, stop_event):
        controller = RuleAblation(self.manager, self.coop, self.edge_nodes,
                                  self.edge_core_ports)
        cycle = 0
        while not stop_event.is_set():
            try:
                actions = controller.step(edge, interval_s=1.0)
                cycle += 1
                for item_edge, core, requested, final, reason in actions:
                    print("POLICY_ACTION mode=ablation edge=%s cycle=%d core=%s state=-1 raw=%s greedy=NA final=%s reason=%s" %
                          (edge, cycle, core, requested, final, reason or "none"), flush=True)
                stop_event.wait(1.0)
            except Exception as exc:
                print("[ablation %s] cycle error: %s" % (edge, exc))
                time.sleep(1.0)

    def do_ablation_start(self, line):
        """ablation-start [e1,e2,e3,e4]: launch one independent agent thread per edge."""
        if self.ablation_threads:
            print("Ablation agents already running.")
            return
        names = line.strip().split(",") if line.strip() else EDGE_NAMES
        invalid = [name for name in names if name not in EDGE_NAMES]
        if invalid:
            print("Unknown edge(s): %s" % ",".join(invalid))
            return
        self.ablation_stop = threading.Event()
        for edge in names:
            thread = threading.Thread(target=self._ablation_worker,
                                      args=(edge, self.ablation_stop),
                                      name="ablation-%s" % edge)
            thread.daemon = True
            self.ablation_threads[edge] = thread
            thread.start()
        print("Started %d local ablation agent(s). Use ablation_stop to stop." % len(names))

    def do_ablation_stop(self, line):
        """Stop all background ablation agents and restore cooperative locks."""
        if self.ablation_stop is None:
            print("No ablation agents running.")
            return
        self.ablation_stop.set()
        for thread in self.ablation_threads.values():
            thread.join(timeout=3.0)
        self.ablation_threads.clear()
        for edge, core in list(self.manager.sleeping):
            self.manager.wake(edge, core)
            self.coop.release_sleep(edge, core)
        print("Stopped ablation agents and restored sleeping links.")

    def do_guardrail_demo(self, line):
        """Demonstrate immediate wake request at queue >70% while asleep."""
        result = Guardrail().decide("e1", "c1", "keep", True, 71, 100,
                                    True, now=100.0)
        print("queue 71/100, asleep -> %s (%s)" % result)

    def do_coop_demo(self, line):
        """Check UDP localhost denies a second simultaneous sleep for one edge."""
        first = self.coop.request_sleep("e1", "c1")
        second = self.coop.request_sleep("e1", "c2")
        self.coop.release_sleep("e1", "c1")
        print("e1-c1 approved=%s; simultaneous e1-c2 approved=%s" %
              (first, second))

    def do_qeval(self, line):
        """qeval EDGE STEPS [QTABLE]: apply frozen epsilon-zero policy live."""
        args = line.split()
        if len(args) not in (2, 3) or args[0] not in EDGE_NAMES:
            print("Usage: qeval EDGE STEPS [QTABLE]")
            return
        steps = int(args[1])
        path = args[2] if len(args) == 3 else "results/q_table.json"
        controller = QController(self.manager, self.coop, self.edge_nodes,
                                 self.edge_core_ports, path)
        for index in range(steps):
            actions = controller.step(args[0], interval_s=1.0)
            for row in actions:
                if row["raw_action"] != "keep" or row["final_action"] != "keep":
                    print("step=%d link=%s-%s state=%d raw=%s final=%s override=%s" %
                          (index + 1, row["edge"], row["core"], row["state_id"],
                           row["raw_action"], row["final_action"],
                           row["override_reason"] or "none"))
            if index + 1 < steps:
                time.sleep(1.0)
        print("Live frozen-policy diagnostics: %s" % controller.diagnostics())

    def _q_worker(self, edge, stop_event, q_table):
        controller = QController(self.manager, self.coop, self.edge_nodes,
                                 self.edge_core_ports, q_table)
        self.q_controllers[edge] = controller
        cycle = 0
        while not stop_event.is_set():
            try:
                rows = controller.step(edge, interval_s=1.0)
                cycle += 1
                for row in rows:
                    print("POLICY_ACTION mode=micro_agent edge=%s cycle=%d core=%s state=%d raw=%s greedy=%s final=%s reason=%s" %
                          (edge, cycle, row["core"], row["state_id"], row["raw_action"],
                           row["greedy_action"], row["final_action"],
                           row["override_reason"] or "none"), flush=True)
                stop_event.wait(1.0)
            except Exception as exc:
                print("[qagent %s] cycle error: %s" % (edge, exc))
                time.sleep(1.0)

    def do_qagent_start(self, line):
        """qagent_start [e1,e2,e3,e4] [QTABLE]: launch frozen epsilon-zero agents."""
        args = line.split()
        names = args[0].split(",") if args else EDGE_NAMES
        q_table = args[1] if len(args) > 1 else "results/q_table.json"
        if self.q_threads:
            print("Q agents already running.")
            return
        if any(name not in EDGE_NAMES for name in names):
            print("Unknown edge in agent list")
            return
        self.q_stop = threading.Event()
        self.q_controllers = {}
        for edge in names:
            thread = threading.Thread(target=self._q_worker,
                                      args=(edge, self.q_stop, q_table),
                                      name="qagent-%s" % edge)
            thread.daemon = True
            self.q_threads[edge] = thread
            thread.start()
        print("Started %d frozen Q agent(s). Use qagent_stop to stop." % len(names))

    def do_qagent_reset_diagnostics(self, line):
        """Reset live Q diagnostic counters at the start of measured replay."""
        for controller in self.q_controllers.values():
            controller.reset_diagnostics()
        print("Reset live Q-agent diagnostics for %d edge agents." % len(self.q_controllers))

    def do_qagent_stop(self, line):
        """Stop frozen Q agents and restore all slept links."""
        if self.q_stop is None:
            print("No Q agents running")
            return
        self.q_stop.set()
        for thread in self.q_threads.values():
            thread.join(timeout=3.0)
        for edge in sorted(self.q_controllers):
            print("Q_DIAGNOSTICS %s %s" %
                  (edge, json.dumps(self.q_controllers[edge].diagnostics(), sort_keys=True)))
        self.q_threads.clear()
        self.q_controllers.clear()
        for edge, core in list(self.manager.sleeping):
            self.manager.wake(edge, core)
            self.coop.release_sleep(edge, core)
        print("Stopped Q agents and restored sleeping links.")

    def do_greedy(self, line):
        """greedy TRACE PHASE CSV [SECONDS]: replay, sample, sleep one low-use link."""
        args = shlex.split(line)
        if len(args) not in (3, 4, 5):
            print("Usage: greedy TRACE.json training|evaluation OUTPUT.csv [MEASURE_SECONDS [WARMUP_SECONDS]]")
            return
        measure_seconds = int(args[3]) if len(args) >= 4 else 10
        warmup_seconds = int(args[4]) if len(args) == 5 else measure_seconds
        from traffic.replayer import replay
        from baselines.always_on import apply as apply_always_on
        from baselines.central_greedy import tx_snapshot, utilization_since
        apply_always_on(self.manager)
        before = tx_snapshot(self.edge_nodes, self.edge_core_ports)
        started = time.time()
        warmup_path = args[2] + ".warmup.csv"
        replay(self.mn, args[0], args[1], warmup_path, warmup_seconds)
        elapsed = max(1.0, time.time() - started)
        rates = utilization_since(self.edge_nodes, self.edge_core_ports,
                                  before, elapsed)
        candidates = [(rate, edge, core) for (edge, core), rate in rates.items()
                      if (edge, core) not in self.manager.sleeping]
        if candidates:
            rate, edge, core = min(candidates)
            print("Least-used link %s-%s normalized utilization %.4f" %
                  (edge, core, rate))
            if rate < 0.20:
                self.manager.sleep(edge, core)
        self.manager.reset_state_log()
        print("Energy state log reset; measurement window started.")
        print("Replay measurement starting.")
        replay_wall = replay(self.mn, args[0], args[1], args[2], measure_seconds)
        print("Replay complete: %s wall_s=%.3f logical_s=%d" %
              (args[2], replay_wall, measure_seconds))
        print("Central Greedy short-run cycle complete.")

    def do_greedy_prepare(self, line):
        """Run greedy warm-up and choose the link before measured replay."""
        args = shlex.split(line)
        if len(args) != 4:
            print("Usage: greedy_prepare TRACE.json PHASE WARMUP_CSV WARMUP_SECONDS")
            return
        warmup_seconds = int(args[3])
        from traffic.replayer import replay
        from baselines.always_on import apply as apply_always_on
        from baselines.central_greedy import tx_snapshot, utilization_since
        apply_always_on(self.manager)
        before = tx_snapshot(self.edge_nodes, self.edge_core_ports)
        started = time.time()
        replay(self.mn, args[0], args[1], args[2], warmup_seconds, 0)
        elapsed = max(1.0, time.time() - started)
        rates = utilization_since(self.edge_nodes, self.edge_core_ports, before, elapsed)
        candidates = [(rate, edge, core) for (edge, core), rate in rates.items()
                      if (edge, core) not in self.manager.sleeping]
        if candidates:
            rate, edge, core = min(candidates)
            print("Least-used link %s-%s normalized utilization %.4f" % (edge, core, rate))
            if rate < 0.20:
                self.manager.sleep(edge, core)
                print("POLICY_ACTION mode=central_greedy edge=%s cycle=0 core=%s state=-1 raw=sleep greedy=NA final=sleep reason=initial_low_util" %
                      (edge, core), flush=True)
        self.manager.reset_state_log()
        print("Energy state log reset; measurement window started.")

    def _greedy_worker(self, interval_s, stop_event):
        from baselines.central_greedy import CentralGreedyController
        controller = CentralGreedyController(
            self.manager, self.edge_nodes, self.edge_core_ports,
            lower_utilization=0.20, upper_utilization=0.80)
        cycle = 0
        while not stop_event.wait(interval_s):
            cycle += 1
            try:
                actions = controller.step(interval_s)
                for edge, core, action, reason in actions:
                    print("POLICY_ACTION mode=central_greedy edge=%s cycle=%d core=%s state=-1 raw=%s greedy=NA final=%s reason=%s" %
                          (edge, cycle, core, action, action if action != "keep" else "keep",
                           reason.replace(" ", "_")), flush=True)
            except Exception as exc:
                print("Central Greedy cycle error: %s" % exc, flush=True)

    def do_greedy_start(self, line):
        """Start the periodic central controller after the common warm-up."""
        if self.greedy_thread and self.greedy_thread.is_alive():
            print("Central Greedy controller already running.")
            return
        args = line.split()
        interval_s = float(args[0]) if args else 300.0
        if interval_s <= 0:
            print("Interval must be positive.")
            return
        self.greedy_stop = threading.Event()
        self.greedy_thread = threading.Thread(
            target=self._greedy_worker, args=(interval_s, self.greedy_stop),
            name="central-greedy", daemon=True)
        self.greedy_thread.start()
        print("Started Central Greedy periodic controller interval_s=%.3f" % interval_s)

    def do_greedy_stop(self, line):
        """Stop periodic Central Greedy controller before topology teardown."""
        if not self.greedy_thread:
            return
        self.greedy_stop.set()
        self.greedy_thread.join(timeout=5.0)
        if self.greedy_thread.is_alive():
            print("Central Greedy controller did not stop within 5 seconds.")
        else:
            print("Stopped Central Greedy periodic controller.")
        self.greedy_thread = None
        self.greedy_stop = None

    def do_greedy_replay(self, line):
        """Run the measured Central Greedy replay after greedy_prepare."""
        args = shlex.split(line)
        if len(args) != 5:
            print("Usage: greedy_replay TRACE.json PHASE OUTPUT.csv MEASURE_SECONDS START_SECOND")
            return
        from traffic.replayer import replay
        print("Replay measurement starting.")
        wall = replay(self.mn, args[0], args[1], args[2], int(args[3]), int(args[4]))
        print("Replay complete: %s wall_s=%.3f logical_s=%d" % (args[2], wall, int(args[3])))
        print("Central Greedy short-run cycle complete.")


def main():
    if os.geteuid() != 0:
        sys.stderr.write("Run this topology with sudo.\n")
        return 2
    subprocess.check_call(
        ["sysctl", "-w", "net.core.netdev_max_backlog=5000"],
        stdout=open(os.devnull, "w"),
    )

    net = Containernet(controller=None, switch=OVSSwitch, link=TCLink, build=False)
    # Permit sleeping only while leaving at least two edge-core links active.
    coop_server = CoopServer(max_sleeping_per_edge=max(0, len(CORE_NAMES) - 2))
    coop_client = CoopClient()
    edges = {}
    cores = {}
    clients = {}
    links = []
    try:
        info("*** Adding 4 edge and 4 core OpenFlow 1.3 switches\n")
        for name in EDGE_NAMES:
            edges[name] = net.addSwitch(name, protocols="OpenFlow13", failMode="secure")
        for name in CORE_NAMES:
            cores[name] = net.addSwitch(name, protocols="OpenFlow13", failMode="secure")
        info("*** Adding 4 Docker clients\n")
        for index, name in enumerate(HOST_NAMES):
            # ComNetsEmu's DockerHost implementation expects docker_args to be a dict.
            clients[name] = net.addDockerHost(
                name, dimage=CLIENT_IMAGE, ip=HOST_IPS[index], docker_args={}
            )
        for index, name in enumerate(HOST_NAMES):
            link = net.addLink(clients[name], edges[EDGE_NAMES[index]])
            links.append(link)
        for edge_name in EDGE_NAMES:
            for core_name in CORE_NAMES:
                link = net.addLink(edges[edge_name], cores[core_name], bw=10, use_htb=True, max_queue_size=100)
                links.append(link)

        info("*** Starting network\n")
        net.build()
        net.start()
        time.sleep(2)

        # DockerHost's Mininet-facing interface can remain DOWN after startup.
        # Bring up both ends of each client access link before installing flows.
        for index, host_name in enumerate(HOST_NAMES):
            host = clients[host_name]
            edge = edges[EDGE_NAMES[index]]
            host_intf, edge_intf = edge.connectionsTo(host)[0][1], edge.connectionsTo(host)[0][0]
            run_checked(host, "ip link set dev %s up" % host_intf.name)
            run_checked(host, "ip address replace %s dev %s" %
                        (HOST_IPS[index], host_intf.name))
            run_checked(edge, "ip link set dev %s up" % edge_intf.name)

        host_macs = []
        host_edges = []
        host_interfaces = {}
        for index, name in enumerate(HOST_NAMES):
            host = clients[name]
            mac = host.MAC()
            host_macs.append(mac)
            host_edges.append(EDGE_NAMES[index])
            host_interfaces[name] = host.name + "-eth0"
        # Install permanent neighbors directly with iproute2. Host.setARP uses
        # the legacy `arp` utility, which may be absent in slim client images.
        for host_name, host in clients.items():
            for index, ip in enumerate(HOST_IPS):
                address = ip.split("/")[0]
                command = "ip neigh replace %s lladdr %s nud permanent dev %s" % (
                    address, host_macs[index], host_interfaces[host_name]
                )
                run_checked(host, command)

        group_ids, edge_core_ports, core_edge_ports = configure_static_forwarding(
            net, host_macs, host_edges
        )
        Gate2CLI.manager = LinkManager(
            EDGE_NAMES, CORE_NAMES, HOST_NAMES, group_ids, edges, cores,
            edge_core_ports, core_edge_ports
        )
        Gate2CLI.edge_nodes = edges
        Gate2CLI.edge_core_ports = edge_core_ports
        Gate2CLI.coop = coop_client
        coop_server.start()
        if not coop_server.ready.wait(2.0):
            raise RuntimeError("Loopback UDP coordinator did not start")
        info("*** Gate 2 ready: per-destination select groups and link sleep/wake\n")
        info("*** CLI: pingall; smoke e1 c1; then pingall; wake e1 c1 if needed\n")
        Gate2CLI(net)
    finally:
        if coop_server.is_alive():
            coop_server.stop()
            coop_server.join(timeout=1.0)
        info("*** Stopping topology and cleaning Mininet state\n")
        for client in clients.values():
            try:
                client.cmd("pkill -x iperf3 >/dev/null 2>&1")
            except Exception:
                pass
        net.stop()
        os.system("mn -c >/dev/null 2>&1")
    return 0


if __name__ == "__main__":
    setLogLevel("info")
    sys.exit(main())
