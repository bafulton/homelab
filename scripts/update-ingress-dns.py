#!/usr/bin/env python3
"""Populate split DNS from provisioned, explicitly tagged Tailscale Services.

Changes a local values file only. Does not sync Argo or mutate the cluster.
"""
import argparse
import ipaddress
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
TARGETS = json.loads((ROOT / 'kubernetes/infra/cluster-maintenance/files/split-dns.json').read_text())


def address(namespace, name, tag):
    raw = subprocess.check_output(['kubectl', '-n', namespace, 'get', 'service', name, '-o', 'json'], text=True)
    service = json.loads(raw)
    metadata, spec = service['metadata'], service['spec']
    if (metadata['namespace'], metadata['name']) != (namespace, name):
        raise ValueError('Unexpected Service identity')
    if spec.get('loadBalancerClass') != 'tailscale':
        raise ValueError(f'{name} is not Tailscale-managed')
    if metadata.get('annotations', {}).get('tailscale.com/tags') != tag:
        raise ValueError(f'{name} must declare only {tag}')
    addresses = [ipaddress.ip_address(x['ip']) for x in service.get('status', {}).get('loadBalancer', {}).get('ingress', []) if 'ip' in x]
    ipv4 = [ip for ip in addresses if ip.version == 4 and ip in ipaddress.ip_network('100.64.0.0/10')]
    if len(ipv4) != 1:
        raise ValueError('Expected exactly one assigned Tailscale IPv4 address; wait for proxy provisioning')
    return str(ipv4[0])


def update(text, records_by_name):
    # Keep the existing upstream chart configuration and comments intact.
    serial = re.search(r'^(\s*)(\d+)( ; serial)$', text, re.M)
    if not serial:
        raise ValueError('Missing zone serial')
    text = text[:serial.start()] + serial[1] + str(int(serial[2]) + 1) + serial[3] + text[serial.end():]
    lines = []
    for name, ip in records_by_name.items():
        width = 7 if name in ('@', '*') else 15
        lines.append(f'        {name:<{width}} 60 IN A {ip}')
    # Replace only the A records. The network policy follows the zone block.
    records = re.search(r'^        @ +60 IN A .+\n(?:        \S+ +60 IN A .+\n)+', text, re.M)
    if not records:
        raise ValueError('Unexpected zone layout; refusing to replace records')
    names = [line.split()[0] for line in records.group().splitlines()]
    known = set(records_by_name)
    if set(names) - known or len(set(names)) != len(names):
        raise ValueError('Unexpected or duplicate DNS records; review before regenerating')
    return text[:records.start()] + '\n'.join(lines) + '\n' + text[records.end():]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--values', type=Path, default=ROOT / 'kubernetes/infra/coredns/values.yaml')
    parser.add_argument('--check', action='store_true', help='Verify the committed records match current Services without writing')
    args = parser.parse_args()
    records = {}
    for target in TARGETS:
        ip = address(target['namespace'], target['service'], target['tag'])
        if ip in records.values():
            raise ValueError('Expected distinct gateway and site proxy addresses')
        for name in target['names']:
            if name in records:
                raise ValueError(f'Duplicate DNS target {name}')
            records[name] = ip
    current = args.values.read_text()
    expected = update(current, records)
    without_serial = lambda text: re.sub(r'(?m)^\s*\d+ ; serial$', '<serial>', text)
    same = without_serial(current) == without_serial(expected)
    if args.check:
        if not same:
            raise ValueError('DNS records differ from live proxy addresses; regenerate and update the CoreDNS values in Git before syncing')
        print('DNS records match the assigned proxy addresses')
        return
    if same:
        print('DNS records already match; no values change required')
        return
    args.values.write_text(expected)
    print(f"Updated {args.values}: {records}. Review and commit before syncing DNS.")


if __name__ == '__main__':
    main()
