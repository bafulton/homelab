"""Exercise the actual CronJob shell and jq with fake kubectl responses."""
import json
import os
from pathlib import Path
import subprocess
import unittest

FILES = Path(__file__).resolve().parents[1] / "files"


class SplitDNS(unittest.TestCase):
    def setUp(self):
        self.targets = (FILES / "split-dns.json").read_text()
        self.services = []
        self.records = []
        for i, target in enumerate(json.loads(self.targets), 1):
            ip = f"100.64.0.{i}"
            self.services.append({
                "metadata": {"namespace": target["namespace"], "name": target["service"],
                             "annotations": {"tailscale.com/tags": target["tag"]}},
                "spec": {"loadBalancerClass": "tailscale"},
                "status": {"loadBalancer": {"ingress": [{"ip": ip}]}},
            })
            self.records.extend(f"{name} 60 IN A {ip}" for name in target["names"])

    def verify(self, records, success=False):
        env = dict(os.environ, TARGETS=self.targets, SERVICES=json.dumps({"items": self.services}),
                   CONFIG=json.dumps({"data": {"zone": "\n".join(records)}}))
        script = """
        kubectl() {
          case "$1" in
            get) printf '%s\\n' "$SERVICES" ;;
            -n) printf '%s\\n' "$CONFIG" ;;
            *) exit 1 ;;
          esac
        }
        . ./split-dns-check.sh
        check_zone coredns coredns zone
        """
        result = subprocess.run(["/bin/sh", "-c", script], cwd=FILES, env=env, capture_output=True)
        self.assertEqual(result.returncode == 0, success, result.stderr)

    def test_zone(self):
        self.verify(self.records[::-1], True)
        self.verify(self.records[:-1])
        self.verify(self.records + self.records[:1])
        self.verify(self.records + ["extra 60 IN A 100.64.0.1"])
        self.verify([line.replace("100.64.0.2", "100.64.0.1") for line in self.records])
        self.verify([line.replace("100.64.0.4", "100.64.0.3") for line in self.records])

    def test_identity(self):
        service = self.services[0]
        service["metadata"]["annotations"].clear()
        self.verify(self.records)
        self.services.pop(0)
        self.verify(self.records)
