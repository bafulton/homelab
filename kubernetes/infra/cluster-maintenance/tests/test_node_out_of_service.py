"""Exercise the out-of-service script with a fake kubectl; no cluster is needed."""

import datetime
import json
import os
import pathlib
import subprocess
import tempfile
import unittest


SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "files/node-out-of-service.sh"
KEY = "node.kubernetes.io/out-of-service"
MARKER = "homelab.io/out-of-service-since"


def ago(seconds):
    moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=seconds)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def node(name, ready="True", since=3600, unschedulable=False, taints=None,
         annotations=None, control_plane=False):
    labels = {"node-role.kubernetes.io/control-plane": ""} if control_plane else {}
    return {
        "metadata": {"name": name, "resourceVersion": f"{name}-1",
                     "labels": labels, "annotations": annotations or {}},
        "spec": {"unschedulable": unschedulable, "taints": taints or []},
        "status": {"conditions": [
            {"type": "Ready", "status": ready, "lastTransitionTime": ago(since)},
        ]},
    }


OURS = {"key": KEY, "value": "nodeshutdown", "effect": "NoExecute"}


class OutOfServiceTest(unittest.TestCase):
    def run_script(self, nodes, conflict=(), exclude=""):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "nodes.json").write_text(json.dumps({"items": nodes}))
            (root / "conflict.json").write_text(json.dumps(list(conflict)))
            fake = root / "kubectl"
            fake.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
root = pathlib.Path(os.environ["FAKE_ROOT"])
args = sys.argv[1:]
if args[:2] == ["get", "nodes"]:
    print((root / "nodes.json").read_text())
elif args[:2] == ["patch", "node"]:
    if args[2] in json.loads((root / "conflict.json").read_text()):
        sys.exit("conflict")
    with (root / "patches.jsonl").open("a") as output:
        output.write(json.dumps([args[2], json.loads(args[args.index("-p") + 1])]) + "\\n")
else:
    raise SystemExit(f"unexpected kubectl call: {args}")
''')
            fake.chmod(0o755)
            env = os.environ | {
                "PATH": f"{root}:{os.environ['PATH']}",
                "FAKE_ROOT": directory,
                "GRACE_SECONDS": "300",
                "EXCLUDE_NODES": exclude,
            }
            result = subprocess.run(["sh", str(SCRIPT)], env=env, text=True,
                                    capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            patches = root / "patches.jsonl"
            if not patches.exists():
                return {}
            return dict(json.loads(line) for line in patches.read_text().splitlines())

    def test_taints_only_long_unreachable_uncordoned_workers(self):
        existing = {"key": "homelab.io/prefer-off", "value": "true", "effect": "PreferNoSchedule"}
        patches = self.run_script([
            node("dead", ready="Unknown", since=600, taints=[existing]),
            node("recent", ready="Unknown", since=60),
            node("cordoned", ready="Unknown", since=600, unschedulable=True),
            node("notready", ready="False", since=600),
            node("control", ready="Unknown", since=600, control_plane=True),
            node("healthy"),
        ])
        self.assertEqual(set(patches), {"dead"})
        self.assertEqual(patches["dead"]["spec"]["taints"], [existing, OURS])
        self.assertEqual(patches["dead"]["metadata"]["resourceVersion"], "dead-1")
        self.assertIn(MARKER, patches["dead"]["metadata"]["annotations"])

    def test_already_tainted_node_is_left_alone(self):
        self.assertEqual(self.run_script([
            node("dead", ready="Unknown", since=600, taints=[OURS],
                 annotations={MARKER: ago(600)}),
        ]), {})

    def test_removes_only_its_own_taint_once_ready(self):
        other = {"key": "example.com/keep", "effect": "NoSchedule"}
        patches = self.run_script([
            node("back", taints=[OURS, other], annotations={MARKER: ago(600)}),
            node("manual", taints=[OURS]),
        ])
        self.assertEqual(set(patches), {"back"})
        self.assertEqual(patches["back"]["spec"]["taints"], [other])
        self.assertEqual(patches["back"]["metadata"]["annotations"], {MARKER: None})

    def test_excluded_nodes_are_never_tainted(self):
        patches = self.run_script([
            node("research", ready="Unknown", since=600),
            node("dead", ready="Unknown", since=600),
        ], exclude="research other")
        self.assertEqual(set(patches), {"dead"})

    def test_excluded_node_still_loses_an_earlier_taint(self):
        patches = self.run_script([
            node("research", taints=[OURS], annotations={MARKER: ago(600)}),
        ], exclude="research")
        self.assertEqual(patches["research"]["spec"]["taints"], [])

    def test_conflicting_patch_is_skipped(self):
        patches = self.run_script([
            node("returned", ready="Unknown", since=600),
            node("dead", ready="Unknown", since=600),
        ], conflict=["returned"])
        self.assertEqual(set(patches), {"dead"})


if __name__ == "__main__":
    unittest.main()
