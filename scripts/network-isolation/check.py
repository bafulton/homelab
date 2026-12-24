#!/usr/bin/env python3
"""Check same-node and cross-node pod and ClusterIP connectivity."""
import argparse
import concurrent.futures
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid

PROBE = Path(__file__).with_name("probe.py").read_text()
PORTS = [{"name": p.lower(), "protocol": p, "port": 8080} for p in ("TCP", "UDP")]


def pod(node, role, image):
    name = f"{role}-{node}"
    container = {
        "name": "probe", "image": image,
        "command": ["python", "-c", PROBE, "server"] if role == "server"
                   else ["python", "-c", "import time; time.sleep(900)"],
        "resources": {"requests": {"cpu": "5m", "memory": "16Mi"},
                      "limits": {"memory": "64Mi"}},
        "securityContext": {"runAsNonRoot": True, "runAsUser": 65532,
                            "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]},
                            "seccompProfile": {"type": "RuntimeDefault"}},
    }
    if role == "server":
        container["readinessProbe"] = {"tcpSocket": {"port": 8080}, "periodSeconds": 2}
    return {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": name, "labels": {"role": role, "instance": name}},
        "spec": {"nodeSelector": {"kubernetes.io/hostname": node},
                 "restartPolicy": "Never", "automountServiceAccountToken": False,
                 "activeDeadlineSeconds": 900, "terminationGracePeriodSeconds": 1,
                 "containers": [container]},
    }


def service(node):
    name = f"server-{node}"
    return {"apiVersion": "v1", "kind": "Service", "metadata": {"name": name},
            "spec": {"selector": {"instance": name}, "ports": PORTS}}


def policy(direction, block_tcp):
    ingress = direction == "ingress"
    role, peer = ("server", "client") if ingress else ("client", "server")
    ports = [{"protocol": p["protocol"], "port": 8080} for p in PORTS
             if not block_tcp or p["protocol"] != "TCP"]
    rules = [{"from" if ingress else "to": [{"podSelector": {"matchLabels": {"role": peer}}}],
              "ports": ports}]
    if not ingress:
        rules.append({"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                              "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
                      "ports": [{"port": 53, "protocol": p} for p in ("TCP", "UDP")]})
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"name": direction},
            "spec": {"podSelector": {"matchLabels": {"role": role}},
                     "policyTypes": [direction.title()], direction: rules}}


def execute(args):
    namespace = "network-check-" + uuid.uuid4().hex[:10]
    base = ["kubectl", "--context", args.context, "--namespace", namespace]

    def kubectl(*command, data=None, timeout=45):
        return subprocess.check_output(base + list(command), text=True, timeout=timeout,
                                       input=json.dumps(data) if data is not None else None)

    def set_policy(block=None):
        for direction in ("ingress", "egress"):
            kubectl("apply", "-f", "-", data=policy(direction, direction == block))

    def phase(name, blocked=False):
        def client(node):
            output = kubectl("exec", "client-" + node, "--", "python", "-c", PROBE,
                             "blocked" if blocked else "open", json.dumps(targets))
            return json.loads(output)

        failed = False
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            for node, errors in zip(args.nodes, pool.map(client, args.nodes)):
                print(f"{name} from {node}: " + ("FAIL" if errors else "PASS"), flush=True)
                for error in errors:
                    print("  " + error)
                    failed = True
        return not failed

    nodes = json.loads(kubectl("get", "nodes", "-o", "json"))["items"]
    unknown = set(args.nodes) - {n["metadata"]["name"] for n in nodes}
    if unknown:
        raise ValueError(f"Unknown nodes: {sorted(unknown)}")
    print(f"Context {args.context}, temporary namespace {namespace}", flush=True)
    kubectl("create", "-f", "-", data={
        "apiVersion": "v1", "kind": "Namespace",
        "metadata": {"name": namespace, "labels": {"pod-security.kubernetes.io/enforce": "restricted"}}})
    try:
        set_policy()
        for node in args.nodes:
            for role in ("client", "server"):
                kubectl("create", "-f", "-", data=pod(node, role, args.image))
            kubectl("create", "-f", "-", data=service(node))
        kubectl("wait", "--for=condition=Ready", "pods", "--all", "--timeout=180s", timeout=200)
        targets = {}
        for node in args.nodes:
            for kind, field in (("pod", ".status.podIP"), ("service", ".spec.clusterIP")):
                targets[f"{node}/{kind}"] = kubectl("get", kind, "server-" + node,
                                                    "-o", "jsonpath={" + field + "}")
        if not phase("baseline"):
            return False
        passed = True
        if args.enforce:
            for direction in ("ingress", "egress"):
                set_policy(direction)
                time.sleep(5)
                passed = phase(direction, blocked=True) and passed
                set_policy()
                time.sleep(5)
                if not phase("recovery"):
                    return False
        return passed
    finally:
        subprocess.run(["kubectl", "--context", args.context, "delete", "namespace", namespace,
                        "--wait=false"], check=True, timeout=45)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True)
    parser.add_argument("--nodes", nargs="+", default=["beelink", "gmktec", "rpi5", "ocifree", "research"])
    parser.add_argument("--image", default="python:3.13-alpine")
    parser.add_argument("--enforce", action="store_true", help="also expect isolated TCP drops")
    args = parser.parse_args()
    if len(set(args.nodes)) != len(args.nodes):
        parser.error("specify each node once")
    sys.exit(0 if execute(args) else 1)
