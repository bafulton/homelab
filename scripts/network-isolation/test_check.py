import argparse
import subprocess
import unittest
from unittest.mock import patch

import check
import probe


class ConnectivityTests(unittest.TestCase):
    def test_each_service_targets_only_its_server(self):
        for node in ("beelink", "research"):
            service = check.service(node)["spec"]
            labels = check.pod(node, "server", "test")["metadata"]["labels"]
            self.assertEqual(service["selector"], {"instance": labels["instance"]})
            self.assertEqual({p["protocol"] for p in service["ports"]}, {"TCP", "UDP"})

    def test_policy_keeps_udp_control_and_dns(self):
        for direction in ("ingress", "egress"):
            for blocked in (True, False):
                rules = check.policy(direction, blocked)["spec"][direction]
                self.assertEqual({p["protocol"] for p in rules[0]["ports"]},
                                 {"UDP"} if blocked else {"TCP", "UDP"})
                if direction == "egress":
                    self.assertEqual({p["port"] for p in rules[1]["ports"]}, {53})

    @patch("probe.socket.create_connection")
    def test_only_tcp_timeout_is_expected_denial(self, connect):
        with self.assertRaises(RuntimeError):
            probe.check("example", "TCP", True)
        connect.side_effect = ConnectionRefusedError
        with self.assertRaises(ConnectionRefusedError):
            probe.check("example", "TCP", True)
        connect.side_effect = TimeoutError
        probe.check("example", "TCP", True)
        with self.assertRaises(TimeoutError):
            probe.check("example", "TCP", False)

    @patch("check.subprocess.run")
    @patch("check.subprocess.check_output")
    def test_cleanup_only_after_own_namespace_created(self, output, run):
        args = argparse.Namespace(context="test", nodes=["example"], image="test")
        nodes = '{"items":[{"metadata":{"name":"example"}}]}'
        failure = subprocess.CalledProcessError(1, "kubectl")
        output.side_effect = [nodes, failure]
        with self.assertRaises(subprocess.CalledProcessError):
            check.execute(args)
        run.assert_not_called()
        output.side_effect = [nodes, "", failure]
        with self.assertRaises(subprocess.CalledProcessError):
            check.execute(args)
        namespace = output.call_args.args[0][4]
        self.assertEqual(run.call_args.args[0][3:6], ["delete", "namespace", namespace])
