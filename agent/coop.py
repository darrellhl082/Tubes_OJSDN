#!/usr/bin/env python3
"""Tiny UDP loopback coordinator for mutually exclusive link-sleep requests."""
import json
import socket
import threading


class CoopServer(threading.Thread):
    def __init__(self, host="127.0.0.1", port=50150,
                 max_sleeping_per_edge=2):
        threading.Thread.__init__(self, daemon=True)
        self.address = (host, port)
        self.max_sleeping_per_edge = max(0, int(max_sleeping_per_edge))
        self.active = {}
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.ready = threading.Event()

    def run(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(self.address)
        sock.settimeout(0.2)
        self.sock = sock
        self.ready.set()
        while not self.stop_event.is_set():
            try:
                data, sender = sock.recvfrom(2048)
            except socket.timeout:
                continue
            try:
                message = json.loads(data.decode("utf-8"))
                edge = str(message["edge"])
                core = str(message["core"])
                operation = message["op"]
                with self.lock:
                    if operation == "request":
                        sleeping_cores = self.active.setdefault(edge, set())
                        approved = (core in sleeping_cores or
                                    len(sleeping_cores) < self.max_sleeping_per_edge)
                        if approved:
                            sleeping_cores.add(core)
                    elif operation == "release":
                        sleeping_cores = self.active.get(edge, set())
                        approved = core in sleeping_cores
                        if approved:
                            sleeping_cores.remove(core)
                            if not sleeping_cores:
                                self.active.pop(edge, None)
                    else:
                        approved = False
                sock.sendto(json.dumps({"approved": approved}).encode("utf-8"), sender)
            except Exception:
                sock.sendto(b'{"approved":false}', sender)
        sock.close()

    def stop(self):
        self.stop_event.set()


class CoopClient(object):
    def __init__(self, host="127.0.0.1", port=50150, timeout=0.5):
        self.address = (host, port)
        self.timeout = timeout

    def _request(self, operation, edge, core):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(self.timeout)
        try:
            sock.sendto(json.dumps({"op": operation, "edge": edge, "core": core}).encode("utf-8"), self.address)
            data, _ = sock.recvfrom(1024)
            return bool(json.loads(data.decode("utf-8")).get("approved"))
        finally:
            sock.close()

    def request_sleep(self, edge, core):
        return self._request("request", edge, core)

    def release_sleep(self, edge, core):
        return self._request("release", edge, core)
