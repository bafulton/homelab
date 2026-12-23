# Cilium

Cilium is the cluster CNI and replaces kube-proxy. It runs with Kubernetes
IPAM and native IPv4 routing, without a tunnel:

- **Home ↔ home** pod traffic rides the LAN. `subnet-route-steering` installs
  each home peer's pod `/24` in the main table via the peer's LAN IP.
- **Home ↔ remote** and **remote ↔ remote** pod traffic rides Tailscale's
  subnet routes in table 52.
- MetalLB, Traefik, the mDNS advertiser and the Tailscale operator are
  unchanged. Cilium's LB IPAM, Gateway API, Envoy and L7 proxy are off.
- Network policies are applied but not enforced (`policyEnforcementMode:
  never`).

## Ownership

There is one release, `cilium` in `kube-system`, rendered from this chart and
its `values.yaml`:

1. `talos/bootstrap.sh` installs it with Helm before Argo CD, because nodes
   stay NotReady and Argo CD cannot schedule without a CNI.
2. The `cilium` Application then manages the same objects. Argo CD renders the
   chart with `helm template` and adopts what Helm created. The Helm release
   record left in `kube-system` is inert; never `helm upgrade` this release
   once Argo CD manages it.

Nothing is generated at render time, so both paths produce identical objects.
`tests/check.sh` enforces that.

The Application stays paused (`syncPolicy.autoSync: false`) until the cutover
from Flannel and kube-proxy. Do not sync it by hand before then: Cilium would
take over CNI config on nodes that still run Flannel. The cutover, and the way
back to Flannel, are in [cutover.md](cutover.md).

## Configuration notes

- **API access.** The agent and operator reach the API through KubePrism
  (`127.0.0.1:7445`), so they start without working Service forwarding.
- **Devices and NodePorts.** `devices` lists each node's physical link plus
  `tailscale0`. NodePorts listen only on the four node InternalIPs in
  `nodePort.addresses`. Update that list when a node's IP changes, for example
  after an OCI reprovision.
- **MTU.** Pod interfaces and default routes are 1450. The `route-mtu` plugin,
  chained after `cilium-cni`, sets 1280 on the pod and Service ranges so
  cross-site traffic fits Tailscale. The `install-route-mtu` init container
  copies the binary into `/opt/cni/bin` before the agent publishes its
  conflist. `templates/cni-config.yaml` builds the conflist from that
  container's own config argument. Keep its routes equal to
  `kubernetes/infra/route-mtu/values.yaml`. See
  [Pod route MTUs](../route-mtu/README.md).
- **Masquerading.** iptables masquerading for traffic leaving the pod range,
  and legacy host routing so host traffic keeps passing through netfilter,
  where Tailscale's rules live.
- **Socket LB.** Host namespace only. Tailscale proxy pods DNAT to ClusterIPs
  in their own netfilter rules, which pod socket LB would bypass.
- **Talos.** bpffs and cgroup2 are mounted by Talos, so Cilium's auto-mounts
  are off, and the agent drops `SYS_MODULE`, which Talos forbids.

## Hubble

Hubble records flows in each agent and is read through the agent's Unix
socket. There is no TCP listener, relay or UI. Pick the agent on the node you
care about:

```sh
agent=$(kubectl -n kube-system get pod -l k8s-app=cilium \
  --field-selector spec.nodeName=beelink -o name)
kubectl -n kube-system exec "$agent" -c cilium-agent -- \
  hubble observe --verdict DROPPED --last 20
kubectl -n kube-system exec "$agent" -c cilium-agent -- cilium-dbg status --verbose
```

## Upgrades

Renovate opens the chart bump, which moves the agent and operator image
digests with it. Before merging:

1. Check the [compatibility matrix](https://docs.cilium.io/en/stable/network/kubernetes/compatibility/)
   for the Kubernetes version in `talos/cluster.yaml`, and the release notes
   for native routing, kube-proxy replacement and socket LB changes.
2. Run `bash kubernetes/infra/cilium/tests/check.sh` from the repository root.
3. After the sync, check `cilium-dbg status` on each agent and run
   `scripts/network-isolation`.
