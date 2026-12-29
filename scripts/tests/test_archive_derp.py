import contextlib
import io
from pathlib import Path
import runpy
import unittest

report = runpy.run_path(str(Path(__file__).parents[1] / "archive-derp.py"))["report"]


class ArchiveTraffic(unittest.TestCase):
    def test_directional_deltas_and_idle(self):
        start = {(direction, path): 1000
                 for direction in ("inbound", "outbound")
                 for path in ("direct_ipv4", "direct_ipv6", "peer_relay", "derp")}
        end = start.copy()
        for path, count in zip(("direct_ipv4", "direct_ipv6", "peer_relay", "derp"), (50, 15, 10, 25)):
            end["inbound", path] += count
        with contextlib.redirect_stdout(io.StringIO()) as output:
            report(("a", start), ("a", end))
        inbound, outbound = output.getvalue().splitlines()
        self.assertIn("25.00%  (25 of 100 bytes)", inbound)
        self.assertIn("idle", outbound)

    def test_discontinuities(self):
        key = ("inbound", "derp")
        for last in [("b", {key: 20}), ("a", {key: 9}), ("a", {})]:
            with self.subTest(last=last), self.assertRaises(SystemExit):
                report(("a", {key: 10}), last)
