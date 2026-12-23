"""Rendering tests for the network-access chart. Needs Helm and PyYAML.

Run from the repository root:
    python3 -m unittest discover -s charts/network-access/tests
"""
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[1]
CONSUMER = Path(__file__).resolve().parent / 'consumer'


def render(values, chart=CHART):
    with tempfile.NamedTemporaryFile('w', suffix='.yaml') as f:
        yaml.safe_dump(values, f)
        f.flush()
        result = subprocess.run(
            ['helm', 'template', 'myapp', str(chart), '-n', 'myapp', '-f', f.name],
            capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def policy(**rules):
    return {'policies': [{'name': 'server', 'selector': {'app': 'myapp'}, **rules}]}


class RenderTests(unittest.TestCase):
    def test_no_policies_renders_nothing(self):
        self.assertEqual(render({}), [])

    def test_policy_is_additive_and_named_after_release(self):
        [doc] = render(policy(ingress=[{'from': ['apps-gateway'], 'ports': [8080]}]))
        self.assertEqual(doc['kind'], 'CiliumNetworkPolicy')
        self.assertEqual(doc['metadata']['name'], 'myapp-server')
        self.assertEqual(doc['metadata']['labels'], {'homelab.io/network-access': 'myapp'})
        spec = doc['spec']
        self.assertEqual(spec['endpointSelector'], {'matchLabels': {'app': 'myapp'}})
        self.assertEqual(spec['enableDefaultDeny'], {'ingress': False, 'egress': False})
        self.assertNotIn('egress', spec)
        self.assertEqual(spec['ingress'], [{
            'fromEndpoints': [{'matchLabels': {
                'k8s:io.kubernetes.pod.namespace': 'traefik-apps',
                'app.kubernetes.io/name': 'traefik'}}],
            'toPorts': [{'ports': [{'port': '8080', 'protocol': 'TCP'}]}],
        }])

    def test_pods_default_to_own_namespace_and_cannot_escape_it(self):
        [doc] = render(policy(ingress=[{'from': [
            {'pods': {'labels': {'app': 'client', 'k8s:io.kubernetes.pod.namespace': 'other'}}},
        ]}]))
        self.assertEqual(doc['spec']['ingress'], [{'fromEndpoints': [{'matchLabels': {
            'k8s:io.kubernetes.pod.namespace': 'myapp', 'app': 'client'}}]}])

    def test_one_rule_per_peer_with_shared_ports(self):
        [doc] = render(policy(egress=[{
            'to': ['kube-apiserver', {'cidrs': [{'cidr': '192.168.1.50/32'}]}],
            'ports': [6443, '53/UDP']}]))
        ports = [{'ports': [{'port': '6443', 'protocol': 'TCP'},
                            {'port': '53', 'protocol': 'UDP'}]}]
        self.assertEqual(doc['spec']['egress'], [
            {'toEntities': ['kube-apiserver'], 'toPorts': ports},
            {'toCIDRSet': [{'cidr': '192.168.1.50/32'}], 'toPorts': ports},
        ])

    def test_internet_excludes_private_and_tailnet_ranges(self):
        [doc] = render(policy(egress=[{'to': ['internet']}]))
        [cidr] = doc['spec']['egress'][0]['toCIDRSet']
        self.assertEqual(cidr['cidr'], '0.0.0.0/0')
        self.assertTrue({'10.0.0.0/8', '100.64.0.0/10', '172.16.0.0/12',
                         '192.168.0.0/16', '169.254.0.0/16'} <= set(cidr['except']))

    def test_values_cannot_redefine_peers(self):
        values = policy(egress=[{'to': ['internet']}])
        values['peers'] = {'internet': {'entities': ['world']}}
        [doc] = render(values)
        self.assertEqual(doc['spec']['egress'][0]['toCIDRSet'][0]['cidr'], '0.0.0.0/0')

    def test_other_charts_render_policies_through_the_helper(self):
        subprocess.run(['helm', 'dependency', 'update', str(CONSUMER)],
                       check=True, capture_output=True)
        [doc] = render({}, chart=CONSUMER)
        self.assertEqual(doc['metadata'], {
            'name': 'consumer-proxy', 'namespace': 'myapp',
            'labels': {'homelab.io/network-access': 'myapp'}})
        self.assertEqual(doc['spec']['ingress'][0]['fromEndpoints'][0]['matchLabels'],
                         {'k8s:io.kubernetes.pod.namespace': 'traefik-apps',
                          'app.kubernetes.io/name': 'traefik'})

    def test_rejects_broad_or_malformed_input(self):
        cases = {
            'empty selector': {'policies': [{'name': 'x', 'selector': {}, 'ingress': [{'from': ['metrics']}]}]},
            'no rules': {'policies': [{'name': 'x', 'selector': {'app': 'a'}}]},
            'whole namespace': policy(ingress=[{'from': [{'pods': {'namespace': 'other'}}]}]),
            'empty labels': policy(ingress=[{'from': [{'pods': {'labels': {}}}]}]),
            'unknown peer': policy(ingress=[{'from': ['everyone']}]),
            'broad entity': policy(egress=[{'to': [{'entities': ['world']}]}]),
            'raw public cidr': policy(egress=[{'to': [{'cidrs': [{'cidr': '0.0.0.0/0'}]}]}]),
            'raw endpoints': policy(ingress=[{'from': [{'endpoints': {'app': 'a'}}]}]),
            'two peer kinds': policy(ingress=[{'from': [{'pods': {'labels': {'a': 'b'}}, 'entities': ['host']}]}]),
            'empty peers': policy(ingress=[{'from': []}]),
            'wrong direction field': policy(ingress=[{'to': ['metrics']}]),
            'bad protocol': policy(ingress=[{'from': ['metrics'], 'ports': ['80/HTTP']}]),
            'bad port': policy(ingress=[{'from': ['metrics'], 'ports': [70000]}]),
            'unknown policy field': {'policies': [{'name': 'x', 'selector': {'a': 'b'}, 'egress': [{'to': ['metrics']}], 'namespace': 'y'}]},
            'bad name': {'policies': [{'name': 'Server', 'selector': {'a': 'b'}, 'egress': [{'to': ['metrics']}]}]},
            'duplicate name': {'policies': [
                {'name': 'x', 'selector': {'a': 'b'}, 'egress': [{'to': ['metrics']}]},
                {'name': 'x', 'selector': {'a': 'c'}, 'egress': [{'to': ['metrics']}]}]},
        }
        for case, values in cases.items():
            with self.subTest(case), self.assertRaisesRegex(ValueError, 'network-access:'):
                render(values)


if __name__ == '__main__':
    unittest.main()
