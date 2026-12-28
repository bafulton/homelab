"""Check addresses shared across Talos, Helm releases and Tailscale."""
from ipaddress import ip_address, ip_interface, ip_network
import json
from pathlib import Path
import re
import sys

import yaml

from tailnet_policy import strip_hujson, untemplate

ROOT = Path(__file__).resolve().parents[2]
INFRA = ROOT / "kubernetes/infra"
APPS = ROOT / "kubernetes/apps"
PATCHES = ROOT / "talos/patches"


def values(path):
    return yaml.safe_load((path / "values.yaml").read_text())


def fields(data, key):
    if isinstance(data, dict):
        for name, value in data.items():
            if key == name:
                yield value
            yield from fields(value, key)
    elif isinstance(data, list):
        for item in data:
            yield from fields(item, key)


def check(label, actual, expected):
    if actual != expected:
        raise ValueError(f"{label} expected {expected}, found {actual}")


def check_storage(service, domain, storage):
    band = next(service.subnets(new_prefix=24))
    used = set()
    for component in ("samba", "syncthing"):
        for site, config in storage[component]["sites"].items():
            ip = ip_address(config["address"])
            if ip not in band.hosts() or ip in used:
                raise ValueError(f"{component}/{site} needs a unique address in {band}, got {ip}")
            used.add(ip)

    targets = json.loads((INFRA / "cluster-maintenance/files/split-dns.json").read_text())
    names = [name for target in targets for name in target["names"]]
    zone, = values(INFRA / "coredns")["coredns"]["zoneFiles"]
    owners = re.findall(r"^(\S+)\s+\d+ IN A ", zone["contents"], re.M)
    check("split DNS record names", sorted(owners), sorted(names))
    check("unique split DNS names", len(set(names)), len(names))
    for site in storage["samba"]["sites"]:
        service_name = f"family-storage-samba-{site}-tailscale"
        target, = [t for t in targets if t["service"] == service_name]
        expected = {f"storage-{site}"}
        if site == storage["samba"]["defaultSite"]:
            expected.add("storage")
        check(service_name, set(target["names"]), expected)

    sites = {entry["login"]: entry["site"] for drive in storage["drives"]
             for entry in drive.get("services", [])}

    def mount(label, login, address, node):
        site = sites[login]
        check(f"{label} node", node, storage["sites"][site]["node"])
        dns = f"family-storage-samba-{site}.family-storage.svc.{domain}"
        fixed = storage["samba"]["sites"][site]["address"]
        if address not in (dns, fixed):
            raise ValueError(f"{label} {login} needs {dns} or {fixed}, found {address}")

    archive = (APPS / "slurm/templates/archive.yaml").read_text()
    source, = re.findall(r'^\s*source: "//([^/]+)/svc-slurmarchive"', archive, re.M)
    node, = re.findall(r'^\s*values: \[([^\]]+)\]', archive, re.M)
    mount("slurm", "slurmarchive", source, node)
    for path in APPS.glob("*/values.yaml"):
        for item in fields(values(path.parent), "storage"):
            if isinstance(item, dict) and "login" in item:
                mount(path.parent.name, item["login"], item["address"], item["node"])


def check_lan(lan, interface):
    pool, = values(INFRA / "metallb")["pool"]["addresses"]
    start, end = map(ip_address, pool.split("-"))
    gateway = ip_address(interface["routes"][0]["gateway"])
    if not lan.network_address < start <= end < lan.broadcast_address or gateway not in lan:
        raise ValueError(f"Check MetalLB pool {pool} and gateway {gateway} against {lan}")
    reserved = [gateway, ip_interface(interface["addresses"][0]).ip]
    if any(start <= ip <= end for ip in reserved):
        raise ValueError(f"MetalLB pool overlaps gateway or control plane in {lan}")
    used = set()
    for path in ROOT.glob("kubernetes/*/*/values.yaml"):
        config = values(path.parent)
        for raw in fields(config, "metallb.io/loadBalancerIPs"):
            ip = ip_address(raw)
            if not start <= ip <= end or ip in used:
                raise ValueError(f"{path} needs a unique address in {pool}, got {ip}")
            used.add(ip)
        if path.parent.name in ("traefik-apps", "time-machine", "mosquitto"):
            check(str(path), list(fields(config["network-access"], "cidr")), [str(lan)])


def check_resolvers():
    servers = values(INFRA / "coredns")["coredns"]["servers"]
    forward, = [p["parameters"] for server in servers for p in server["plugins"] if p["name"] == "forward"]
    resolvers = values(INFRA / "cert-manager")["cert-manager"]["dns01RecursiveNameservers"]
    for name, policy, hosts in [
        ("coredns", "upstream-dns", forward.split()[1:]),
        ("cert-manager", "dns01-check", [s.removesuffix(":53") for s in resolvers.split(",")]),
    ]:
        path = INFRA / name / f"templates/{policy}-policy.yaml"
        actual = re.findall(r"^\s*- ([\d.]+/\d+)\s*$", path.read_text(), re.M)
        check(str(path), sorted(actual), sorted(f"{ip_address(h)}/32" for h in hosts))


def main():
    network, = [doc for doc in yaml.safe_load_all((PATCHES / "all.yaml").read_text())
                if doc.get("kind") == "KubeNetworkConfig"]
    pod, = network["podSubnets"]
    service, = network["serviceSubnets"]
    nodes = {p.stem: next(yaml.safe_load_all(p.read_text()))["machine"]
             for p in (PATCHES / "nodes").glob("*.yaml")}
    interface = nodes["beelink"]["network"]["interfaces"][0]
    api = ip_interface(interface["addresses"][0])
    lan = str(api.network)
    tailnet = "100.64.0.0/10"
    for name, node in nodes.items():
        local = node["nodeLabels"]["homelab.io/location"] == "local"
        check(name, node["kubelet"]["nodeIP"]["validSubnets"], [lan, tailnet] if local else [tailnet])
    cilium = values(INFRA / "cilium")["cilium"]
    check("Cilium NodePorts", cilium["nodePort"]["addresses"], [lan, tailnet])
    check("Cilium routing", cilium["ipv4NativeRoutingCIDR"], pod)
    installer, = [c for c in cilium["extraInitContainers"] if c["name"] == "install-route-mtu"]
    check("route-mtu", {r["cidr"] for r in json.loads(installer["command"][-1])["routes"]}, {pod, service})
    steering = values(INFRA / "subnet-route-steering")
    check("LAN steering", steering["localLanCIDR"], lan)
    check("pod steering", steering["podNetworkCIDR"], pod)
    check("baseline", values(INFRA / "network-baseline")["podCIDR"], pod)
    proxy = (INFRA / "pocket-id/templates/deployment.yaml").read_text()
    check("Pocket ID", re.findall(r'name: TRUST_PROXY\s+value: "([^"]+)"', proxy), [pod])
    edge = values(INFRA / "traefik-apps")["traefik"]["ports"]["edge"]
    check("edge PROXY protocol", edge["proxyProtocol"]["trustedIPs"], [pod])
    check("Gameplane API", values(APPS / "gameplane")["gameplane"]["networkPolicies"]["apiServerCIDRs"],
          [f"{api.ip}/32"])
    controller = values(APPS / "slurm")["network-access"]["workloads"]["controller"]
    check("Slurm controller", list(fields(controller["egress"], "cidr")), [pod])
    nextcloud = values(APPS / "nextcloud")["nextcloud"]["nextcloud"]["extraEnv"]
    check("Nextcloud proxies", [e["value"] for e in nextcloud if e["name"] == "TRUSTED_PROXIES"], [pod])
    storage = values(APPS / "family-storage")
    check("Syncthing", storage["syncthing"]["allowedNetworks"], [pod])
    policy = json.loads(strip_hujson(untemplate((ROOT / "opentofu/tailscale/policy.hujson.tftpl").read_text())))
    tag = "tag:k8s-node"
    routes = policy["autoApprovers"]["routes"]
    check("autoApprovers", {r for r in routes if tag in routes[r]}, {pod, lan})
    peers = {tag, pod, lan}
    if not any(set(g["src"]) == set(g["dst"]) == peers for g in policy["grants"]):
        raise ValueError(f"Missing Tailscale node grant for {peers}")
    check_lan(api.network, interface)
    check_storage(ip_network(service), network["dnsDomain"], storage)
    check_resolvers()
    print("Network configuration agrees across Talos, Helm and Tailscale.")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValueError) as exc:
        sys.exit(f"Network consistency check failed: {exc}")
