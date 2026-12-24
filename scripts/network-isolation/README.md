# Homelab connectivity check

Run from the repository root with Python 3 and kubectl. Use the same command before and after the Cilium cutover.

```sh
python3 scripts/network-isolation/check.py --context homelab
```

The default run starts one client, one server and one ClusterIP per node on beelink, gmktec, rpi5, ocifree and research. Each client resolves the Kubernetes Service name, then contacts every server over its pod IP and Service IP. This gives 100 TCP connect and connected UDP echo checks including same-node paths. The 1350-byte UDP payload exercises the smaller 1280-byte remote routes. A failed check identifies the source, destination and protocol. An allowed connection gets one retry.

Use `--nodes beelink research` for a smaller run or `--image` to supply a multi-architecture Python 3 image. The script uses kubectl to create a unique restricted namespace, apply test-only NetworkPolicies, start pods without API credentials and exec the probes. It requests namespace deletion on exit. After a hard interruption, check the printed namespace and delete only that run's namespace.

## After enabling policy enforcement

```sh
python3 scripts/network-isolation/check.py --context homelab --enforce
```

This first requires a passing baseline. It then removes the fixture's TCP allowance separately for server ingress and client egress, restoring and checking connectivity after each change. TCP should time out while UDP and DNS keep working. A successful TCP connect, connection refusal or probe error fails the check. Expect failures on Flannel without an enforcing policy engine. Confirm actual drops with Hubble. The explicit fixture allowances let the baseline work under default deny. Check undeclared pods and real app boundaries separately.

The script checks reachability. Confirm the home LAN path with node routing or packet observation, and check external QUIC and a real game session separately.

Run unit tests locally with `python3 -m unittest discover -s scripts/network-isolation`.
