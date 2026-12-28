import unittest
from unittest.mock import patch

import check_network as network
from review_addresses import additions, addresses


class NetworkTest(unittest.TestCase):
    def test_literals(self):
        self.assertEqual(list(addresses("records[::-1]")), [])
        self.assertEqual(list(addresses("https://192.0.2.1:443 [::1] 2001:db8::/32 999.1.2.3")),
                         ["192.0.2.1", "::1", "2001:db8::/32"])
        self.assertEqual(list(additions("@@ -4 +4,2 @@\n-192.0.2.1\n+ 192.0.2.1\n+192.0.2.0/24")),
                         [(5, "192.0.2.0/24")])

    def test_drift(self):
        read = network.values

        def changed(path):
            config = read(path)
            if path.name == "network-baseline":
                config["podCIDR"] = "192.0.2.0/24"
            return config

        with patch.object(network, "values", changed), self.assertRaisesRegex(ValueError, "baseline"):
            network.main()

    def test_collector_site(self):
        storage = network.values(network.APPS / "family-storage")
        storage["samba"]["sites"]["university"]["address"] = storage["samba"]["sites"]["home"]["address"]
        with self.assertRaisesRegex(ValueError, "unique"):
            network.check_storage(network.ip_network("10.96.0.0/12"), "cluster.local", storage)
