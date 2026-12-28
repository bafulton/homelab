import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from network import local_ip, subnet


class NetworkTest(unittest.TestCase):
    def test_mask(self):
        lan = subnet("192.0.2.6", "0xfffffffc")
        self.assertEqual(lan, subnet("192.0.2.5/30"))
        self.assertEqual(list(map(str, lan.hosts())), ["192.0.2.5", "192.0.2.6"])
        self.assertEqual(str(local_ip(lan, ["192.0.2.1", "192.0.2.5"])), "192.0.2.5")
        self.assertEqual(local_ip(lan, ["192.0.2.1"]), "")
        with self.assertRaises(ValueError):
            local_ip(lan, ["192.0.2.5", "192.0.2.6"])

    def test_bad_input(self):
        for bad in ["garbage", "192.0.2.1", "192.0.2.1/33"]:
            with self.assertRaises(ValueError):
                subnet(bad)
