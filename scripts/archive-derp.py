"""Measure Tailscale DERP bytes per direction on one archive proxy, without a rollout."""
import argparse
import json
import re
import subprocess
import time


def kubectl(*args):
    return subprocess.check_output(["kubectl", "-n", "tailscale", *args], text=True)


def sample(site):
    selector = ("tailscale.com/parent-resource-ns=family-storage,"
                f"tailscale.com/parent-resource=family-storage-samba-{site}-tailscale")
    pods = json.loads(kubectl("get", "pods", "-l", selector, "-o", "json"))["items"]
    if len(pods) != 1 or pods[0]["metadata"].get("deletionTimestamp"):
        raise SystemExit(f"Expected one stable proxy for {site}. Retry after rollout.")
    pod = pods[0]
    statuses = pod.get("status", {}).get("containerStatuses", [])
    container = next((c for c in statuses if c["name"] == "tailscale"), None)
    if not container or not container.get("ready") or not container.get("containerID"):
        raise SystemExit(f"Proxy for {site} is not ready. Retry after rollout.")
    metrics = kubectl("exec", pod["metadata"]["name"], "-c", "tailscale",
                      "--", "tailscale", "metrics", "print")
    counters = {}
    for line in metrics.splitlines():
        match = re.fullmatch(r'tailscaled_(inbound|outbound)_bytes_total\{path="([^"]+)"\} (\d+)', line)
        if match:
            counters[match[1], match[2]] = int(match[3])
    for direction in ("inbound", "outbound"):
        for path in ("derp", "direct_ipv4", "direct_ipv6"):
            if (direction, path) not in counters:
                raise SystemExit(f"Missing {direction} {path} byte counter")
    return container["containerID"], counters


def report(first, last):
    start_id, start = first
    end_id, end = last
    if start_id != end_id or start.keys() != end.keys() or any(end[k] < start[k] for k in start):
        raise SystemExit("Proxy or counters changed during sample. Retry.")
    for direction in ("inbound", "outbound"):
        delta = {p: end[d, p] - start[d, p] for d, p in start if d == direction}
        total = sum(delta.values())
        share = f'{100 * delta["derp"] / total:.2f}%' if total else "idle"
        print(f'{direction:8} DERP {share:>7}  ({delta["derp"]:,} of {total:,} bytes)')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", choices=["home", "university"])
    parser.add_argument("--seconds", type=int, default=30)
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("Use a positive sampling interval")
    print(f"Sampling archive-{args.site} for {args.seconds}s", flush=True)
    first = sample(args.site)
    time.sleep(args.seconds)
    report(first, sample(args.site))
