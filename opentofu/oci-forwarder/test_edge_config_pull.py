"""Offline tests for templates/edge-config-pull against a fake host.

Run with: python3 -m unittest opentofu/oci-forwarder/test_edge_config_pull.py
Needs PyYAML. Nothing here touches the network, iptables or systemd.
"""
import base64
import gzip
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest import mock

import yaml

SCRIPT = Path(__file__).with_name("templates") / "edge-config-pull"
loader = importlib.machinery.SourceFileLoader("edge_config_pull", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
pull = importlib.util.module_from_spec(spec)
loader.exec_module(pull)

UNRELATED = [
    "-A INPUT -j ts-input",
    "-A INPUT -p udp -m udp --dport 41641 -j ACCEPT",
    "-A INPUT -p tcp -m tcp --dport 80 -j ACCEPT",
    "-A INPUT -p tcp -m tcp --dport 443 -j ACCEPT",
    "-A INPUT -p tcp -m state --state NEW -m tcp --dport 22 -j ACCEPT",
    "-A INPUT -j REJECT --reject-with icmp-host-prohibited",
]


def rule(protocol, port):
    return (f"-A INPUT -p {protocol} -m {protocol} --dport {port} "
            "-m comment --comment edge-game -j ACCEPT")


def static(ports, note=""):
    entrypoints = {"web": {"address": ":80"}, "websecure": {"address": ":443"}}
    for protocol, port in ports:
        entrypoints[f"g-{protocol}-{port}"] = {"address": f":{port}/{protocol}"}
    return f"# static{note}\n" + yaml.safe_dump({
        "entryPoints": entrypoints,
        "providers": {"file": {"filename": "/etc/traefik/dynamic.yml", "watch": True}},
        "log": {"level": "INFO"},
        "accessLog": {},
    })


def dynamic(ports, note=""):
    tcp_routers = {"passthrough": {"entryPoints": ["websecure"], "rule": "HostSNI(`a`)",
                                   "tls": {"passthrough": True}, "service": "home"}}
    udp_routers = {}
    for protocol, port in ports:
        routers = tcp_routers if protocol == "tcp" else udp_routers
        routers[f"g-{protocol}-{port}"] = {"entryPoints": [f"g-{protocol}-{port}"],
                                           "service": "x"}
    document = {"tcp": {"routers": tcp_routers},
                "http": {"routers": {"redirect": {"entryPoints": ["web"], "service": "noop"}}}}
    if udp_routers:
        document["udp"] = {"routers": udp_routers}
    return f"# dynamic{note}\n" + yaml.safe_dump(document)


def payload(ports, static_note="", dynamic_note="", **override):
    body = {"version": 1,
            "traefik_static": static(ports, static_note),
            "traefik_dynamic": dynamic(ports, dynamic_note),
            "game_ports": [{"protocol": p, "port": n} for p, n in ports]}
    body.update(override)
    return encode(body)


def encode(body):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return base64.b64encode(gzip.compress(raw))


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeHost:
    """iptables, systemctl, ss and netfilter-persistent, in memory."""

    def __init__(self, root, rules, ports):
        self.root = root
        self.rules = list(rules)
        self.active = True
        self.listening = {("tcp", 80), ("tcp", 443)} | set(ports)
        self.restarts = 0
        self.saves = 0
        self.mutations = 0
        # Set to make Traefik come up without its game entrypoints.
        self.broken = False

    def entrypoints(self):
        with open(os.path.join(self.root, "etc/traefik/traefik.yml")) as f:
            document = yaml.safe_load(f)
        ports = set()
        for entrypoint in document["entryPoints"].values():
            match = re.fullmatch(r":(\d+)(?:/(tcp|udp))?", entrypoint["address"])
            ports.add((match.group(2) or "tcp", int(match.group(1))))
        return ports

    def __call__(self, *argv, check=True):
        argv = list(argv)
        out, code = "", 0
        if argv[:4] == ["iptables", "-w", "-S", "INPUT"]:
            out = "\n".join(["-P INPUT ACCEPT", *self.rules]) + "\n"
        elif argv[:4] == ["iptables", "-w", "-I", "INPUT"]:
            protocol, port = argv[6], argv[8]
            self.rules.insert(0, rule(protocol, port))
            self.mutations += 1
        elif argv[:4] == ["iptables", "-w", "-D", "INPUT"]:
            line = " ".join(["-A", "INPUT", *argv[4:]])
            if line not in self.rules:
                code = 1
            else:
                self.rules.remove(line)
                self.mutations += 1
        elif argv == ["netfilter-persistent", "save"]:
            self.saves += 1
        elif argv == ["systemctl", "restart", "traefik"]:
            self.restarts += 1
            self.mutations += 1
            ports = self.entrypoints()
            self.listening = {p for p in ports if p in {("tcp", 80), ("tcp", 443)}} \
                if self.broken else ports
        elif argv == ["systemctl", "is-active", "--quiet", "traefik"]:
            code = 0 if self.active else 3
        elif argv[:4] == ["ss", "-H", "-l", "-n"]:
            protocol = "tcp" if argv[4] == "-t" else "udp"
            out = "".join(f"LISTEN 0 4096 *:{port} *:*\n"
                          for p, port in sorted(self.listening) if p == protocol)
        else:
            raise AssertionError(f"unexpected command {argv}")
        result = subprocess.CompletedProcess(argv, code, out, "")
        if check and code:
            raise subprocess.CalledProcessError(code, argv, out, "")
        return result


class PullTest(unittest.TestCase):
    OLD = [("udp", 2456), ("tcp", 25565)]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "etc/traefik"))
        self.files = {"traefik.yml": static(self.OLD), "dynamic.yml": dynamic(self.OLD)}
        for name, text in self.files.items():
            target = os.path.join(self.root, "etc/traefik", name)
            Path(target).write_text(text)
            os.chmod(target, 0o640)
        self.host = FakeHost(self.root, [rule(p, n) for p, n in self.OLD] + UNRELATED, self.OLD)
        clock = Clock()
        for name, value in (("ROOT", self.root), ("run", self.host), ("fetch", self.fetch)):
            patcher = mock.patch.object(pull, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("sleep", "monotonic"):
            patcher = mock.patch.object(pull.time, name, getattr(clock, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.metadata = payload(self.OLD)
        self.addCleanup(self.tmp.cleanup)

    def fetch(self):
        if self.metadata is None:
            raise pull.Invalid(f"metadata key {pull.KEY} is not set")
        return self.metadata

    def read(self, name):
        return Path(self.root, "etc/traefik", name).read_text()

    def game_rules(self):
        return [r for r in self.host.rules if "edge-game" in r]

    def assert_untouched(self):
        for name, text in self.files.items():
            self.assertEqual(self.read(name), text)
        # Order is not significant: every edge-game rule is an ACCEPT.
        self.assertEqual(sorted(self.game_rules()), sorted(rule(p, n) for p, n in self.OLD))
        self.assertEqual([r for r in self.host.rules if "edge-game" not in r], UNRELATED)

    # --- invalid payloads -----------------------------------------------

    def test_invalid_payloads_change_nothing(self):
        ports = self.OLD
        cases = {
            "too large": b"A" * (pull.MAX_ENCODED + 4),
            "zip bomb": encode(b" " * (pull.MAX_DECODED + 10)),
            "extra key": payload(ports, script="rm -rf /"),
            "protocol": payload(ports, game_ports=[{"protocol": "sctp", "port": 2456},
                                                   {"protocol": "tcp", "port": 25565}]),
            "low port": payload([("tcp", 22)]),
            "reserved": payload([("udp", 41641)]),
            "extra field": payload(ports, game_ports=[{"protocol": "udp", "port": 2456,
                                                       "source": "0.0.0.0/0"}]),
            "too many": payload(ports, game_ports=[{"protocol": "udp", "port": 2000 + i}
                                                   for i in range(pull.MAX_PORTS + 1)]),
            "mismatch": payload(ports, traefik_static=static([("udp", 2456)])),
            "provider": payload(ports, traefik_static=static(ports).replace(
                "providers:\n", "providers:\n  docker: {}\n")),
            "other file": payload(ports, traefik_static=static(ports).replace(
                "/etc/traefik/dynamic.yml", "/tmp/x.yml")),
            "api": payload(ports, traefik_static=static(ports) + "api:\n  insecure: true\n"),
            "tls": payload(ports, traefik_static=static(ports).replace(
                "address: :443", "address: :443\n    tls: {}")),
            "web port": payload(ports, traefik_static=static(ports).replace(
                "address: :80", "address: :8080")),
        }
        for name, encoded in cases.items():
            with self.subTest(name):
                self.metadata = encoded
                self.assertEqual(pull.main([]), 1)
                self.assert_untouched()
                self.assertEqual(self.host.mutations, 0)
                self.assertIsNone(pull.read_marker("failed"))

    # --- drift ----------------------------------------------------------

    def test_repairs_drifted_rules_only(self):
        self.host.rules = [rule("udp", 2456), rule("udp", 2456), rule("udp", 9999),
                           "-A INPUT -p tcp -m tcp --dport 7 -m comment --comment edge-game -j DROP",
                           *UNRELATED]
        self.assertEqual(pull.main([]), 0)
        self.assert_untouched_files_and_rules()
        self.assertEqual(self.host.restarts, 0)

    def assert_untouched_files_and_rules(self):
        self.assertEqual(sorted(self.game_rules()), sorted(rule(p, n) for p, n in self.OLD))
        self.assertEqual([r for r in self.host.rules if "edge-game" not in r], UNRELATED)
        for name, text in self.files.items():
            self.assertEqual(self.read(name), text)

    # --- rollback -------------------------------------------------------

    def test_failed_activation_restores_files_and_rules(self):
        self.host.broken = True
        self.metadata = payload([("udp", 2456), ("udp", 3000)])
        self.assertEqual(pull.main([]), 1)
        self.assert_untouched()
        # Restarted onto the new config, then again onto the previous one.
        self.assertEqual(self.host.restarts, 2)
        self.assertEqual(pull.read_marker("failed"),
                         pull.hashlib.sha256(self.metadata).hexdigest())

        # The same payload is not retried, so Traefik is not restarted again.
        self.host.broken = False
        self.assertEqual(pull.main([]), 1)
        self.assertEqual(self.host.restarts, 2)
        self.assert_untouched()

        # New metadata clears the marker.
        self.metadata = payload([("udp", 2456), ("udp", 3001)])
        self.assertEqual(pull.main([]), 0)
        self.assertIsNone(pull.read_marker("failed"))
        self.assertEqual(self.host.restarts, 3)

    def test_traefik_down_after_dynamic_change_rolls_back(self):
        self.host.active = False
        self.metadata = payload(self.OLD, dynamic_note=" v2")
        self.assertEqual(pull.main([]), 1)
        self.assert_untouched()


if __name__ == "__main__":
    unittest.main()
