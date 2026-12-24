"""Exercise the host-rule reconciler without changing host networking."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "files/reconcile.sh"
FUNCTIONS = SCRIPT.read_text().split('log "enabled=', 1)[0]
IP_MOCK = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
path = Path(os.environ["RULES_FILE"])
rules = json.loads(path.read_text())
routes_path = Path(os.environ["ROUTES_FILE"])
routes = json.loads(routes_path.read_text())
args = sys.argv[1:]
with open(os.environ["IP_LOG"], "a") as log:
    log.write(" ".join(args) + "\\n")
if args == ["-4", "-j", "rule", "list"]:
    print(json.dumps(rules))
    sys.exit(0)
if args[:4] == ["-4", "-j", "addr", "show"]:
    print(os.environ.get("ADDRS", "[]"))
    sys.exit(0)
if args == ["-4", "-j", "route", "show", "table", "main"]:
    print(json.dumps(routes))
    sys.exit(0)
if args[:2] == ["-4", "route"] and args[2] in ("add", "replace", "del"):
    route = {"dst": args[3], "gateway": args[args.index("via") + 1],
             "dev": args[args.index("dev") + 1],
             "protocol": args[args.index("proto") + 1]}
    same = [r for r in routes if r["dst"] == route["dst"]]
    if args[2] == "add":
        if args[3] == os.environ.get("FAIL_ADD_CIDR"):
            print("injected add failure", file=sys.stderr)
            sys.exit(1)
        if same:
            print("RTNETLINK answers: File exists", file=sys.stderr)
            sys.exit(2)
        routes.append(route)
    elif args[2] == "replace":
        routes = [r for r in routes if r["dst"] != route["dst"]] + [route]
    else:
        if route not in routes:
            sys.exit(2)
        routes.remove(route)
    routes_path.write_text(json.dumps(routes))
    sys.exit(0)
if len(args) < 3 or args[:2] != ["-4", "rule"] or args[2] not in ("add", "del"):
    sys.exit(2)
if "goto" in args:
    cidr = args[args.index("from") + 1]
    address, bits = cidr.split("/")
    rule = {"priority": int(args[args.index("priority") + 1]),
            "src": address, "srclen": int(bits),
            "goto": int(args[args.index("goto") + 1]),
            "protocol": args[args.index("protocol") + 1]}
else:
    cidr = args[args.index("to") + 1]
    address, bits = cidr.split("/")
    rule = {"priority": int(args[args.index("priority") + 1]),
            "protocol": args[args.index("protocol") + 1],
            "table": args[args.index("table") + 1], "src": "all",
            "dst": address, "dstlen": int(bits)}
if args[2] == "add":
    if cidr == os.environ.get("FAIL_ADD_CIDR"):
        print("injected add failure", file=sys.stderr)
        sys.exit(1)
    # Like the kernel, a goto rule is a duplicate by priority and source alone.
    if "goto" in rule and any("goto" in r and r["priority"] == rule["priority"] and
                              r["src"] == rule["src"] and r["srclen"] == rule["srclen"]
                              for r in rules):
        print("RTNETLINK answers: File exists", file=sys.stderr)
        sys.exit(2)
    rules.append(rule)
else:
    try:
        rules.remove(rule)
    except ValueError:
        sys.exit(1)
path.write_text(json.dumps(rules))
'''
KUBECTL_MOCK = '''#!/bin/sh
if [ "$DISCOVERY_FAIL" = true ]; then
  echo "API unavailable" >&2
  exit 1
fi
cat "$NODES_FILE"
'''


LAN_ROUTE = {"dst": "192.168.1.0/24", "dev": "enp1s0", "protocol": "kernel",
             "scope": "link", "prefsrc": "192.168.1.86"}
DEFAULT_ROUTE = {"dst": "default", "gateway": "192.168.1.254", "dev": "enp1s0"}


def route(cidr, gateway, dev="enp1s0", protocol="242"):
    return {"dst": cidr, "gateway": gateway, "dev": dev, "protocol": protocol}


def rule(cidr, protocol="242", priority=5260):
    address, bits = cidr.split("/")
    return {"priority": priority, "protocol": protocol, "table": "main",
            "src": "all", "dst": address, "dstlen": int(bits)}


def pod_rule(target, protocol="242", priority=5200):
    return {"priority": priority, "src": "10.244.0.0", "srclen": 16,
            "goto": target, "protocol": protocol}


class ReconcileTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        for name, content in (("ip", IP_MOCK), ("kubectl", KUBECTL_MOCK)):
            path = root / name
            path.write_text(content)
            path.chmod(0o755)
        self.rules_file = root / "rules.json"
        self.routes_file = root / "routes.json"
        self.nodes_file = root / "nodes.json"
        self.ip_log = root / "ip.log"
        self.env = {**os.environ, "PATH": f'{root}:{os.environ["PATH"]}',
                    "RULES_FILE": str(self.rules_file), "NODES_FILE": str(self.nodes_file),
                    "ROUTES_FILE": str(self.routes_file), "IP_LOG": str(self.ip_log),
                    "ENABLED": "true", "PEER_ROUTES": "false", "DISCOVERY_FAIL": "false",
                    "NODE_NAME": "beelink", "SELECTOR": "homelab.io/location=local",
                    "LANCIDR": "192.168.1.0/24", "PODCIDR": "10.244.0.0/16",
                    "LOCAL_STATE": str(root / "local-node"),
                    "PRIORITY": "5260", "POD_RULE_PRIORITY": "5200",
                    "TAILSCALE_TABLE_PRIORITY": "5270"}
        self.set_rules([])
        self.set_routes([DEFAULT_ROUTE, LAN_ROUTE])
        self.set_nodes([("beelink", "10.244.0.0/24", "192.168.1.86"),
                        ("rpi5", "10.244.1.0/24", "192.168.1.84")])

    def set_rules(self, rules):
        self.rules_file.write_text(json.dumps(rules))

    def set_routes(self, routes):
        self.routes_file.write_text(json.dumps(routes))

    def routes(self):
        return json.loads(self.routes_file.read_text())

    def set_nodes(self, nodes):
        self.nodes_file.write_text(json.dumps({"items": [
            {"metadata": {"name": node[0]}, "spec": {"podCIDR": node[1]},
             "status": {"addresses": [{"type": "InternalIP", "address": ip}
                                      for ip in node[2:]] +
                        [{"type": "Hostname", "address": node[0]}]}}
            for node in nodes]}))

    def run_reconcile(self):
        self.ip_log.write_text("")
        result = subprocess.run(["sh", "-c", FUNCTIONS + "\nreconcile"],
                                env=self.env, text=True, capture_output=True)
        return result, [r for r in self.all_rules() if "goto" not in r]

    def all_rules(self):
        return json.loads(self.rules_file.read_text())

    def pod_rules(self):
        return [r for r in self.all_rules() if "goto" in r]

    def ip_calls(self):
        return [line for line in self.ip_log.read_text().splitlines()
                if " add " in f" {line} " or " del " in f" {line} " or " replace " in f" {line} "]

    def test_cidr_change_and_removed_peer_prune_only_owned_rules(self):
        unrelated = rule("10.244.99.0/24", protocol="static")
        legacy = rule("10.244.1.0/24", protocol="boot")
        self.set_rules([rule("192.168.1.0/24"), rule("10.244.1.0/24"),
                        unrelated, legacy])
        self.set_nodes([("beelink", "10.244.0.0/24", "192.168.1.86"),
                        ("rpi5", "10.244.2.0/24", "192.168.1.84")])
        result, rules = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertCountEqual(rules, [rule("192.168.1.0/24"),
                                      rule("10.244.2.0/24"), unrelated, legacy])
        self.set_nodes([("beelink", "10.244.0.0/24", "192.168.1.86")])
        result, rules = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(rule("10.244.2.0/24"), rules)

    def test_failed_or_incomplete_discovery_preserves_rules(self):
        original = [rule("10.244.1.0/24")]
        self.set_rules(original)
        self.env["DISCOVERY_FAIL"] = "true"
        result, rules = self.run_reconcile()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(rules, original)
        self.assertIn("node discovery failed", result.stderr)
        self.env["DISCOVERY_FAIL"] = "false"
        self.set_nodes([("beelink", "10.244.0.0/24", "192.168.1.86"),
                        ("rpi5", "", "192.168.1.84")])
        result, rules = self.run_reconcile()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(rules, original)

    def test_disable_removes_only_owned_rules(self):
        unrelated = rule("10.244.99.0/24", priority=5260, protocol="static")
        self.set_rules([rule("192.168.1.0/24"), rule("10.244.1.0/24"), unrelated])
        self.env["ENABLED"] = "false"
        self.env["DISCOVERY_FAIL"] = "true"
        result, rules = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(rules, [unrelated])

    def test_add_failure_does_not_prune_previous_rules(self):
        original = [rule("10.244.1.0/24")]
        self.set_rules(original)
        self.set_nodes([("beelink", "10.244.0.0/24", "192.168.1.86"),
                        ("rpi5", "10.244.2.0/24", "192.168.1.84")])
        self.env["FAIL_ADD_CIDR"] = "10.244.2.0/24"
        result, rules = self.run_reconcile()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(rule("10.244.1.0/24"), rules)
        # With peer routes on, the injected failure hits the route first.
        self.assertRegex(result.stderr, "failed to add (rule|route)")


    def test_local_node_pod_rule_jumps_to_pins_after_they_exist(self):
        result, _ = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pod_rules(), [pod_rule(5260)])
        calls = self.ip_calls()
        goto_add = calls.index("-4 rule add from 10.244.0.0/16 goto 5260 priority 5200 protocol 242")
        pin_adds = [i for i, c in enumerate(calls) if c.startswith("-4 rule add to ")]
        self.assertLess(max(pin_adds), goto_add)

    def test_remote_node_gets_only_the_pod_rule(self):
        self.env["NODE_NAME"] = "ocifree"
        self.set_rules([rule("192.168.1.0/24")])
        result, rules = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(rules, [])
        self.assertEqual(self.pod_rules(), [pod_rule(5270)])
        self.assertFalse(any(r.get("protocol") == "242" for r in self.routes()))

    def test_pod_rule_follows_a_location_change(self):
        unrelated = pod_rule(5300, protocol="static", priority=5201)
        self.set_rules([pod_rule(5270), unrelated])
        result, _ = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertCountEqual(self.pod_rules(), [pod_rule(5260), unrelated])

    def test_disable_removes_pod_rule_before_pins(self):
        self.set_rules([rule("192.168.1.0/24"), pod_rule(5260)])
        self.env["ENABLED"] = "false"
        self.env["DISCOVERY_FAIL"] = "true"
        result, _ = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.all_rules(), [])
        calls = self.ip_calls()
        self.assertLess(calls.index("-4 rule del from 10.244.0.0/16 goto 5260 priority 5200 protocol 242"),
                        calls.index("-4 rule del to 192.168.1.0/24 table main priority 5260 protocol 242"))


class PeerRouteTest(ReconcileTest):
    """Main-table peer routes for a CNI without its own LAN routes. Inherits
    the rule tests, which must also hold with peer routes enabled."""

    def setUp(self):
        super().setUp()
        self.env["PEER_ROUTES"] = "true"

    def test_installs_route_before_rule_and_reconciles_idempotently(self):
        result, rules = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(route("10.244.1.0/24", "192.168.1.84"), self.routes())
        self.assertCountEqual(rules, [rule("192.168.1.0/24"), rule("10.244.1.0/24")])
        calls = self.ip_calls()
        route_add = calls.index("-4 route add 10.244.1.0/24 via 192.168.1.84 dev enp1s0 proto 242")
        rule_add = next(i for i, c in enumerate(calls) if c.startswith("-4 rule add to 10.244.1.0/24"))
        self.assertLess(route_add, rule_add)
        # The node's own pod CIDR is never routed.
        self.assertFalse(any(r["dst"] == "10.244.0.0/24" for r in self.routes()))
        result, _ = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ip_calls(), [])

    def test_existing_rules_keep_working_through_the_transition(self):
        # Rules left from the Flannel era stay; the route appears under them.
        self.set_rules([rule("192.168.1.0/24"), rule("10.244.1.0/24")])
        result, rules = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertCountEqual(rules, [rule("192.168.1.0/24"), rule("10.244.1.0/24")])
        self.assertIn(route("10.244.1.0/24", "192.168.1.84"), self.routes())

    def test_foreign_route_is_never_replaced(self):
        flannel = {"dst": "10.244.1.0/24", "gateway": "10.244.1.0", "dev": "flannel.1",
                   "flags": ["onlink"]}
        self.set_routes([DEFAULT_ROUTE, LAN_ROUTE, flannel])
        result, rules = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(flannel, self.routes())
        self.assertNotIn(route("10.244.1.0/24", "192.168.1.84"), self.routes())
        self.assertIn(rule("10.244.1.0/24"), rules)
        self.assertIn("leaving foreign route", result.stderr)

    def test_changed_peer_ip_updates_owned_route(self):
        self.set_routes([DEFAULT_ROUTE, LAN_ROUTE, route("10.244.1.0/24", "192.168.1.80")])
        result, _ = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(route("10.244.1.0/24", "192.168.1.84"), self.routes())
        self.assertNotIn(route("10.244.1.0/24", "192.168.1.80"), self.routes())

    def test_moved_peer_cidr_prunes_old_route_and_rule(self):
        self.set_rules([rule("192.168.1.0/24"), rule("10.244.1.0/24")])
        self.set_routes([DEFAULT_ROUTE, LAN_ROUTE, route("10.244.1.0/24", "192.168.1.84")])
        self.set_nodes([("beelink", "10.244.0.0/24", "192.168.1.86"),
                        ("rpi5", "10.244.2.0/24", "192.168.1.84")])
        result, rules = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertCountEqual(rules, [rule("192.168.1.0/24"), rule("10.244.2.0/24")])
        self.assertEqual([r for r in self.routes() if r.get("protocol") == "242"],
                         [route("10.244.2.0/24", "192.168.1.84")])

    def test_invalid_peer_data_preserves_state(self):
        original_rules = [rule("192.168.1.0/24"), rule("10.244.1.0/24")]
        original_routes = [DEFAULT_ROUTE, LAN_ROUTE, route("10.244.1.0/24", "192.168.1.84")]
        cases = {
            "IP outside the LAN": [("beelink", "10.244.0.0/24", "192.168.1.86"),
                                   ("rpi5", "10.244.1.0/24", "100.64.0.9")],
            "no InternalIP": [("beelink", "10.244.0.0/24", "192.168.1.86"),
                              ("rpi5", "10.244.1.0/24")],
            "two LAN IPs": [("beelink", "10.244.0.0/24", "192.168.1.86"),
                            ("rpi5", "10.244.1.0/24", "192.168.1.84", "192.168.1.85")],
            "CIDR outside the pod network": [("beelink", "10.244.0.0/24", "192.168.1.86"),
                                             ("rpi5", "10.245.1.0/24", "192.168.1.84")],
            "misaligned CIDR": [("beelink", "10.244.0.0/24", "192.168.1.86"),
                                ("rpi5", "10.244.1.7/24", "192.168.1.84")],
        }
        for name, nodes in cases.items():
            with self.subTest(name):
                self.set_rules(original_rules)
                self.set_routes(original_routes)
                self.set_nodes(nodes)
                result, rules = self.run_reconcile()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(rules, original_rules)
                self.assertEqual(self.routes(), original_routes)
                self.assertEqual(self.ip_calls(), [])

    def test_missing_lan_route_preserves_state(self):
        self.set_routes([DEFAULT_ROUTE])
        result, rules = self.run_reconcile()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(rules, [])
        self.assertIn("no single connected route", result.stderr)

    def test_route_add_failure_adds_no_rule(self):
        self.env["FAIL_ADD_CIDR"] = "10.244.1.0/24"
        result, rules = self.run_reconcile()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(rules, [])
        self.assertIn("failed to add route", result.stderr)

    def test_lone_local_node_needs_no_routes(self):
        self.set_nodes([("beelink", "10.244.0.0/24", "192.168.1.86")])
        result, rules = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(rules, [rule("192.168.1.0/24")])

    def test_disabling_peer_routes_removes_only_owned_routes(self):
        unrelated = route("10.244.99.0/24", "192.168.1.50", protocol="static")
        self.set_rules([rule("192.168.1.0/24"), rule("10.244.1.0/24")])
        self.set_routes([DEFAULT_ROUTE, LAN_ROUTE, route("10.244.1.0/24", "192.168.1.84"),
                         unrelated])
        self.env["PEER_ROUTES"] = "false"
        result, rules = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.routes(), [DEFAULT_ROUTE, LAN_ROUTE, unrelated])
        # The rules stay, so Flannel's restored routes serve them again.
        self.assertCountEqual(rules, [rule("192.168.1.0/24"), rule("10.244.1.0/24")])

    def test_disable_removes_rules_before_routes(self):
        self.set_rules([rule("192.168.1.0/24"), rule("10.244.1.0/24")])
        self.set_routes([DEFAULT_ROUTE, LAN_ROUTE, route("10.244.1.0/24", "192.168.1.84")])
        self.env["ENABLED"] = "false"
        self.env["DISCOVERY_FAIL"] = "true"
        result, rules = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(rules, [])
        self.assertEqual(self.routes(), [DEFAULT_ROUTE, LAN_ROUTE])
        calls = self.ip_calls()
        last_rule_del = max(i for i, c in enumerate(calls) if c.startswith("-4 rule del"))
        route_del = next(i for i, c in enumerate(calls) if c.startswith("-4 route del"))
        self.assertLess(last_rule_del, route_del)


class WaitForChangeTest(unittest.TestCase):
    """wait_for_change returns early only for the LAN device's link-up events."""

    KNOWN = "node beelink 192.168.1.86 10.244.0.0/24\nnode gmktec 192.168.1.154 10.244.2.0/24"

    def wait(self, lines, timeout, device="enp1s0"):
        # The writer keeps the pipe open past the timeout, as `ip monitor` does.
        feed = "".join(f"printf '%s\\n' '{line}'; " for line in lines)
        script = (FUNCTIONS +
                  f"\n{{ {feed} sleep {timeout + 1}; }} | {{ exec 3<&0; "
                  f"start=$(date +%s); wait_for_change {timeout} '{device}' \"$KNOWN\"; "
                  f"echo elapsed=$(( $(date +%s) - start )); }}")
        result = subprocess.run(["sh", "-c", script], text=True, capture_output=True,
                                env={**os.environ, "SETTLE": "0", "KNOWN": self.KNOWN}, timeout=20,
                                start_new_session=True)
        elapsed = [l for l in result.stdout.splitlines() if l.startswith("elapsed=")]
        self.assertTrue(elapsed, result.stderr)
        return int(elapsed[0].split("=")[1]), result.stderr

    def test_link_up_returns_early(self):
        elapsed, stderr = self.wait(
            ["2: enp1s0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc mq state UP group default"], 5)
        self.assertLess(elapsed, 2)
        self.assertIn("LAN link event on enp1s0", stderr)

    def test_address_added_returns_early(self):
        elapsed, _ = self.wait(["2: enp1s0    inet 192.168.1.90/24 brd 192.168.1.255 scope global enp1s0"], 5)
        self.assertLess(elapsed, 2)

    def test_other_events_wait_out_the_timeout(self):
        elapsed, stderr = self.wait([
            "41: lxc1a2b@if40: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 state UP",
            "2: enp1s0: <NO-CARRIER,BROADCAST,MULTICAST,UP> mtu 1500 state DOWN",
            "Deleted 2: enp1s0    inet 192.168.1.86/24 scope global enp1s0",
            "3: enp1s0x: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 state UP",
        ], 3)
        self.assertGreaterEqual(elapsed, 2)
        self.assertNotIn("LAN link event", stderr)

    def test_changed_node_address_returns_early(self):
        elapsed, stderr = self.wait(["node gmktec 192.168.1.155 10.244.2.0/24"], 5)
        self.assertLess(elapsed, 2)
        self.assertIn("node change: gmktec 192.168.1.155", stderr)

    def test_new_node_returns_early(self):
        elapsed, _ = self.wait(["node rpi5 192.168.1.84 10.244.1.0/24"], 5)
        self.assertLess(elapsed, 2)

    def test_known_node_lines_wait_out_the_timeout(self):
        elapsed, stderr = self.wait(["node beelink 192.168.1.86 10.244.0.0/24",
                                     "node gmktec 192.168.1.154 10.244.2.0/24"], 3)
        self.assertGreaterEqual(elapsed, 2)
        self.assertNotIn("node change", stderr)

    def test_unknown_device_waits_out_the_timeout(self):
        elapsed, _ = self.wait(["2: enp1s0: <UP,LOWER_UP> mtu 1500 state UP"], 3, device="")
        self.assertGreaterEqual(elapsed, 2)


class LanDeviceTest(ReconcileTest):
    def lan_device(self):
        return subprocess.run(["sh", "-c", FUNCTIONS + "\nlan_device"], env=self.env,
                              text=True, capture_output=True).stdout.strip()

    def test_connected_route_names_the_device(self):
        self.assertEqual(self.lan_device(), "enp1s0")

    def test_node_lines_match_the_watch_format(self):
        out = subprocess.run(["sh", "-c", FUNCTIONS + '\nnode_lines "$(cat "$NODES_FILE")"'],
                             env=self.env, text=True, capture_output=True).stdout
        self.assertEqual(out.splitlines(), ["node beelink 192.168.1.86 10.244.0.0/24",
                                            "node rpi5 192.168.1.84 10.244.1.0/24"])

    def test_no_connected_route_names_nothing(self):
        self.set_routes([DEFAULT_ROUTE])
        self.assertEqual(self.lan_device(), "")


CURL_MOCK = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
prefs = Path(os.environ["PREFS_FILE"])
args = sys.argv[1:]
if os.environ.get("TS_DOWN") == "true":
    sys.exit(7)
if "PATCH" in args:
    body = json.loads(args[args.index("-d") + 1])
    with open(os.environ["PATCH_LOG"], "a") as log:
        log.write(json.dumps(body) + "\n")
    current = json.loads(prefs.read_text())
    current["AdvertiseRoutes"] = body["AdvertiseRoutes"]
    prefs.write_text(json.dumps(current))
    sys.exit(0)
print(prefs.read_text())
'''


def addrs(*ips, dev="enp1s0"):
    return json.dumps([{"ifname": dev, "addr_info": [
        {"family": "inet", "local": ip, "prefixlen": 24} for ip in ips]}])


class TailscaleRouteTest(ReconcileTest):
    def setUp(self):
        super().setUp()
        root = Path(self.temp.name)
        curl = root / "curl"
        curl.write_text(CURL_MOCK)
        curl.chmod(0o755)
        self.prefs_file = root / "prefs.json"
        self.patch_log = root / "patch.log"
        self.patch_log.touch()
        self.state = Path(self.env["LOCAL_STATE"])
        self.state.write_text("true\n")
        self.env.update({"PREFS_FILE": str(self.prefs_file), "PATCH_LOG": str(self.patch_log),
                         "TS_SOCKET": str(root / "ts.sock"),
                         "ADDRS": addrs("192.168.1.155")})
        self.set_prefs(["10.244.2.0/24", "192.168.1.154/32"])

    def set_prefs(self, routes):
        self.prefs_file.write_text(json.dumps({"AdvertiseRoutes": routes, "WantRunning": True}))

    def advertised(self):
        return json.loads(self.prefs_file.read_text())["AdvertiseRoutes"]

    def run_ts(self):
        return subprocess.run(["sh", "-c", FUNCTIONS + "\nreconcile_ts_route"],
                              env=self.env, text=True, capture_output=True)

    def test_new_lease_replaces_the_stale_node_route(self):
        result = self.run_ts()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.advertised(), ["10.244.2.0/24", "192.168.1.155/32"])
        self.assertIn("advertising", result.stderr)

    def test_tailscale_restart_adds_the_node_route_back(self):
        self.set_prefs(["10.244.2.0/24"])
        self.assertEqual(self.run_ts().returncode, 0)
        self.assertEqual(self.advertised(), ["10.244.2.0/24", "192.168.1.155/32"])

    def test_current_routes_are_left_alone(self):
        self.set_prefs(["10.244.2.0/24", "192.168.1.155/32"])
        self.assertEqual(self.run_ts().returncode, 0)
        self.assertEqual(self.patch_log.read_text(), "")

    def test_routes_outside_the_lan_pass_through(self):
        self.set_prefs(["10.244.2.0/24", "192.168.1.0/25", "10.0.0.5/32", "192.168.1.154/32"])
        self.run_ts()
        self.assertEqual(self.advertised(),
                         ["10.244.2.0/24", "192.168.1.0/25", "10.0.0.5/32", "192.168.1.155/32"])

    def test_remote_node_is_left_alone(self):
        self.state.write_text("false\n")
        self.assertEqual(self.run_ts().returncode, 0)
        self.assertEqual(self.patch_log.read_text(), "")

    def test_unknown_locality_is_left_alone(self):
        self.state.unlink()
        self.assertEqual(self.run_ts().returncode, 0)
        self.assertEqual(self.patch_log.read_text(), "")

    def test_no_lan_address_changes_nothing(self):
        for value in (addrs(), addrs("192.168.1.155", "192.168.1.156"), addrs("10.0.0.5")):
            self.env["ADDRS"] = value
            self.assertNotEqual(self.run_ts().returncode, 0)
        self.set_routes([DEFAULT_ROUTE])
        self.env["ADDRS"] = addrs("192.168.1.155")
        self.assertNotEqual(self.run_ts().returncode, 0)
        self.assertEqual(self.patch_log.read_text(), "")

    def test_tailscale_down_changes_nothing(self):
        self.env["TS_DOWN"] = "true"
        result = self.run_ts()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot read prefs", result.stderr)

    def test_reconcile_records_locality(self):
        result, _ = self.run_reconcile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.state.read_text().strip(), "true")
        self.env["ENABLED"] = "false"
        self.run_reconcile()
        self.assertEqual(self.state.read_text().strip(), "false")


if __name__ == "__main__":
    unittest.main()
