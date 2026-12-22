"""Exercise the Slurm node hook with a fake kubectl; no cluster is needed."""

import json
import os
import pathlib
import subprocess
import tempfile
import unittest


SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "files/slurm-node-hook.sh"
REASON_KEY = "nodeset.slinky.slurm.net/node-cordon-reason"

FAKE_KUBECTL = '''#!/usr/bin/env python3
import json, os, pathlib, sys
root = pathlib.Path(os.environ["FAKE_ROOT"])
args = sys.argv[1:]
with (root / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(args) + "\\n")
if "nodeset" in args:
    states = json.loads((root / "states.json").read_text())
    counter = root / "reads"
    reads = int(counter.read_text()) if counter.exists() else 0
    counter.write_text(str(reads + 1))
    print(json.dumps({"status": states[min(reads, len(states) - 1)]}))
'''


class SlurmNodeHookTest(unittest.TestCase):
    def run_hook(self, mode, states=({},)):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "states.json").write_text(json.dumps(list(states)))
            fake = root / "kubectl"
            fake.write_text(FAKE_KUBECTL)
            fake.chmod(0o755)
            env = os.environ | {
                "PATH": f"{root}:{os.environ['PATH']}",
                "FAKE_ROOT": directory,
                "NODE": "research",
                "SLURM_NAMESPACE": "slurm",
                "NODESET": "slurm-worker-gpu",
                "REASON": "Talos upgrade",
                "POLL_SECONDS": "0",
            }
            result = subprocess.run(["sh", str(SCRIPT), mode], env=env, text=True,
                                    capture_output=True, timeout=30)
            calls = [json.loads(line) for line in
                     (root / "calls.jsonl").read_text().splitlines()]
            return result, calls

    def mutations(self, calls):
        return [c for c in calls if c[0] in ("annotate", "cordon", "uncordon")]

    def test_pre_records_reason_then_cordons(self):
        result, calls = self.run_hook("pre", [{"readyReplicas": 1, "slurmDrain": 1}])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.mutations(calls), [
            ["annotate", "node", "research", f"{REASON_KEY}=Talos upgrade", "--overwrite"],
            ["cordon", "research"],
        ])

    def test_pre_waits_until_the_operator_drains(self):
        result, calls = self.run_hook("pre", [
            {"readyReplicas": 1, "slurmAllocated": 1},
            {"readyReplicas": 1, "slurmAllocated": 1},
            {"readyReplicas": 1, "slurmAllocated": 1, "slurmDrain": 1},
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sum("nodeset" in c for c in calls), 3)
        self.assertIn("Waiting for the operator", result.stdout)

    def test_pre_finishes_when_no_worker_is_ready(self):
        result, calls = self.run_hook("pre", [{"replicas": 0}])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sum("nodeset" in c for c in calls), 1)

    def test_post_uncordons_and_clears_the_reason(self):
        result, calls = self.run_hook("post")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.mutations(calls), [
            ["uncordon", "research"],
            ["annotate", "node", "research", f"{REASON_KEY}-"],
        ])

    def test_unknown_mode_fails(self):
        completed = subprocess.run(["sh", str(SCRIPT), "bogus"], text=True,
                                   capture_output=True)
        self.assertEqual(completed.returncode, 2)


if __name__ == "__main__":
    unittest.main()
