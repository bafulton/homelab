# Cilium

Cilium is the cluster CNI and replaces kube-proxy. It runs with Kubernetes
IPAM and native IPv4 routing, without a tunnel:

- **Home ↔ home** pod traffic rides the LAN. `subnet-route-steering` installs
  each home peer's pod `/24` in the main table via the peer's LAN IP.
- **Home ↔ remote** and **remote ↔ remote** pod traffic rides Tailscale's
  subnet routes in table 52.
- MetalLB, Traefik, the mDNS advertiser and the Tailscale operator are
  unchanged. Cilium's LB IPAM, Gateway API and Envoy are off. The agent's DNS
  proxy is on for [DNS-based egress](#dns-based-egress).
- Network policies are enforced (`policyEnforcementMode: default`), with the
  [network-baseline](../network-baseline/README.md) app's default deny
  selecting every pod. See [Network policy](#network-policy).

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

## Configuration notes

- **API access.** The agent and operator reach the API through KubePrism
  (`127.0.0.1:7445`), so they start without working Service forwarding.
- **Devices and NodePorts.** `devices` lists each node's physical link plus
  `tailscale0`. NodePorts listen only on the home LAN and tailnet ranges in
  `nodePort.addresses`, which hold every node's InternalIP, so a new node or
  DHCP lease needs no edit.
- **MTU.** Pod interfaces and default routes are 1450, and the pod and Service
  ranges are 1280. See [Pod route MTUs](#pod-route-mtus).
- **Masquerading.** iptables masquerading for traffic leaving the pod range,
  and legacy host routing so host traffic keeps passing through netfilter,
  where Tailscale's rules live.
- **Socket LB.** Host namespace only. Tailscale proxy pods DNAT to ClusterIPs
  in their own netfilter rules, which pod socket LB would bypass.
- **Talos.** bpffs and cgroup2 are mounted by Talos, so Cilium's auto-mounts
  are off, and the agent drops `SYS_MODULE`, which Talos forbids.

## Pod route MTUs

The [route-mtu plugin](../../../images/route-mtu/README.md), chained after
`cilium-cni`, sets a 1280-byte MTU on routes to the pod and Service ranges
while the pod interface and default route stay at 1450. Both ranges use the
Tailscale MTU because pod IPs and Service IPs can both lead to remote
backends, and Linux can then fragment ordinary UDP at the sender before it
reaches the smaller link. A socket that forbids fragmentation can still
receive `EMSGSIZE`. Node routing still picks the LAN or Tailscale path, and
host-network pods bypass CNI.

The agent's `install-route-mtu` init container copies the binary into
`/opt/cni/bin` before the agent publishes its conflist.
`templates/cni-config.yaml` builds the conflist from that container's own
config argument, so the installed configuration and the active one cannot
drift apart.

### Route configuration

Each entry in the init container's config argument pairs an IPv4 `cidr` with
its `mtu`. Keep the pod and Service ranges equal to `KubeNetworkConfig` in
`talos/patches/all.yaml`; `tests/check.sh` requires both at 1280. For another
network, add an entry with the smallest MTU on its paths from every node. A
route cannot exceed the pod interface MTU. The
[plugin README](../../../images/route-mtu/README.md) has a mixed-MTU example.

### Upgrading the plugin

Renovate opens the PR that changes the image (version and digest together).
It is never automerged, because a new image rolls every agent and a failed
init container keeps that node's agent down. Before merging:

1. From the repository root, resolve the tag and check anonymous pulls for
   both architectures:

   ```sh
   (
     set -eu
     work=$(mktemp -d)
     export DOCKER_CONFIG="$work"
     image=ghcr.io/bafulton/route-mtu
     digest=$(crane digest "${image}:$(cat images/route-mtu/VERSION)")
     for arch in amd64 arm64; do
       crane pull --platform "linux/$arch" "$image@$digest" "$work/$arch.tar"
     done
     printf '%s\n' "$digest"
   )
   ```

2. Check that the PR's digest matches the multi-platform index printed above,
   and pre-pull that image on each node, so a registry outage cannot block an
   agent from starting.
3. Run `bash kubernetes/infra/cilium/tests/check.sh`.
4. After the sync, check that `install-route-mtu` completed on each agent,
   then [check a node](#check-a-node). Existing pods keep their routes until
   they are recreated.

For a regression, restore the previous image and configuration together.

### Check a node

Run from the repository root with `node` set to the Kubernetes node name.
Expect `eth0` and the default route at 1450, and each configured range at its
MTU:

```sh
: "${node:?Set node to the Kubernetes node name}"
kubectl -n kube-system get pods -l k8s-app=cilium --field-selector "spec.nodeName=$node" \
  -o 'custom-columns=NODE:.spec.nodeName,INIT:.spec.initContainers[*].name,EXIT:.status.initContainerStatuses[*].state.terminated.exitCode'
kubectl run "mtu-check-$node" --rm -i --restart=Never \
  --image="ghcr.io/bafulton/homelab-toolbox:$(cat images/homelab-toolbox/VERSION)" \
  --overrides="{\"spec\":{\"nodeName\":\"$node\",\"automountServiceAccountToken\":false}}" \
  --command -- sh -ec 'ip link show eth0 && ip -4 route show'
```

Changing the interface MTU is a separate
[Talos operation](../../../talos/README.md#changing-the-pod-mtu).

## Network policy

In `default` mode an endpoint is checked against policy once any policy
selects it. The network-baseline app's default deny selects every pod, so
traffic that no policy allows is dropped, and Hubble records it with the
`DROPPED` verdict and the reason `POLICY_DENIED`:

```sh
hubble --server localhost:4245 observe --verdict DROPPED --last 100
hubble --server localhost:4245 observe --verdict DROPPED --to-namespace longhorn -o compact
```

Audit mode (`policyAuditMode: true`) evaluates the same policies but forwards
what they would drop, recording it as `AUDIT` instead. Use it to test a large
policy change before enforcing it.

Agents and the operator read `cilium-config` only at startup.
`rollOutCiliumPods: true` and `operator.rollOutPods: true` add the ConfigMap's
checksum to their pods, so a config change rolls the agents one node at a
time and restarts the operator. The operator also checks each policy against
its copy of the config and records the result as the policy's `Valid`
condition.

Each agent also exports Hubble's `drop` metric on `:9965`, labeled by reason
and by source and destination namespace. SigNoz scrapes it through the
agents' `prometheus.io/*` annotations, and the
[network-baseline](../network-baseline/README.md#policy-drops) app alerts on
policy drops. Hubble's static exporter also writes each `POLICY_DENIED` drop
to the agent's stdout as a JSON flow, so SigNoz's logs keep the full
details.

Application and infrastructure allow rules come from the shared
[network-access](../../../charts/network-access/README.md) chart.

### DNS-based egress

`l7Proxy: true` runs the agent's DNS proxy. A policy that pairs DNS rules
with `toFQDNs` egress sends that endpoint's queries to kube-dns through the
proxy. The proxy records which addresses each allowed name resolved to, and
the endpoint may connect only to those addresses. Endpoints without DNS
rules are not intercepted and resolve through kube-dns directly. Envoy is
not deployed, since no policy uses HTTP rules.

network-access writes these rules for workloads that name `fqdns` peers. See
[its README](../../../charts/network-access/README.md#names).

To turn the proxy off, first remove every policy with DNS or `toFQDNs`
rules, then set `l7Proxy: false`. While the proxy is off, the agent refuses
policies with DNS rules, and `toFQDNs` rules learn no addresses.

### Local recovery

If enforcement cuts off something that matters, put every agent into audit
mode at runtime. This takes effect within seconds and needs neither Argo CD
nor a rollout. Each agent keeps it until it restarts, then reads
`cilium-config` again:

```sh
for p in $(kubectl -n kube-system get pod -l k8s-app=cilium -o name); do
  kubectl -n kube-system exec "$p" -c cilium-agent -- cilium-dbg config PolicyAuditMode=Enabled
done
```

`kubectl` reaches the API server directly, so this works while pod traffic is
broken. Over the LAN, add the overrides from
[local break-glass access](../../../docs/local-break-glass-access.md). Find the
dropped path with Hubble, fix the policy, then restore enforcement the same
way with `PolicyAuditMode=Disabled`, or restart the agents. For a lasting
return to audit mode, set `policyAuditMode: true` in `values.yaml`.

## Hubble

Each agent records flows and serves them two ways: its local Unix socket, and
a TCP listener on `:4244` that requires mutual TLS. Hubble Relay connects to
every agent's listener and merges their flows. The UI reads from Relay. Relay
and the UI are ClusterIP Services in `kube-system`. Persistent flow storage
is off, so flows are a rolling in-memory buffer per agent.

### Access

- **UI:** <https://hubble.catfish-mountain.com>, served by the `hubble` app on
  the admin gateway. It is reachable only by tailnet administrators. The apps
  gateway, LAN VIP and public tunnel do not route it.
- **CLI through Relay**, for every node at once. The Relay port is plaintext
  inside the cluster, so the port-forward is the only way in from a
  workstation:

  ```sh
  kubectl -n kube-system port-forward svc/hubble-relay 4245:80 &
  hubble --server localhost:4245 list nodes
  hubble --server localhost:4245 observe --verdict DROPPED --last 50
  ```

- **CLI on one agent**, which needs neither Relay nor certificates:

  ```sh
  agent=$(kubectl -n kube-system get pod -l k8s-app=cilium \
    --field-selector spec.nodeName=beelink -o name)
  kubectl -n kube-system exec "$agent" -c cilium-agent -- \
    hubble observe --verdict DROPPED --last 20
  kubectl -n kube-system exec "$agent" -c cilium-agent -- cilium-dbg status --verbose
  ```

### Troubleshoot a dropped connection

Use the agent on the affected node, or the Relay command above to see all
nodes. Reproduce the request first. Check both directions and compare
the drop reason with successful flows on the same path.

```sh
kubectl -n kube-system exec "$agent" -c cilium-agent -- hubble observe --from-namespace slurm --verdict DROPPED --last 20
kubectl -n kube-system exec "$agent" -c cilium-agent -- hubble observe --to-namespace kube-system --protocol UDP --port 53 --last 20
```

An empty filtered result can mean the flow aged out. Confirm visibility
with `hubble observe --last 5` before drawing conclusions.

### Certificates

Cilium's certgen issues everything in-cluster. Neither the Cilium chart nor
bootstrap depends on cert-manager. The `hubble-generate-certs` Job runs on
first sync. The CronJob of the same name reissues the leaf certificates on
the first day of every fourth month, and each one is valid for a year.

| Secret | Used by |
| --- | --- |
| `cilium-ca` | Dedicated Hubble CA, reused on every run |
| `hubble-server-certs` | Agent listener on `:4244` |
| `hubble-relay-client-certs` | Relay's client certificate for the agents |

Agents and Relay reload rotated certificates from their mounted Secrets
without a restart. An agent starts without its certificate and begins
serving on `:4244` once the Secret appears. Relay stays Pending until its
client certificate exists.

certgen refuses to issue leaves that would outlive the CA. When the CA has
less than a year left, the CronJob fails. Check the CA's expiry with:

```sh
kubectl -n kube-system get secret cilium-ca -o jsonpath='{.data.ca\.crt}' |
  base64 -d | openssl x509 -noout -enddate
```

To replace it, delete `cilium-ca` and run the CronJob once. Every certificate
is reissued from the new CA, and Relay reconnects after a short gap:

```sh
kubectl -n kube-system delete secret cilium-ca
kubectl -n kube-system create job --from=cronjob/hubble-generate-certs hubble-ca-rotate
```

### Traffic to allow under policy enforcement

Relay and the UI need these paths once policies are enforced:

| From | To | Port |
| --- | --- | --- |
| `hubble-relay` | every node's agent (`host` and `remote-node` entities) | TCP 4244 |
| `hubble-relay`, `hubble-ui` | `kube-dns` | UDP/TCP 53 |
| `hubble-ui` | `hubble-relay` | TCP 4245 |
| `hubble-ui` (backend) | `kube-apiserver` entity | TCP 6443 |
| `hubble-generate-certs` | `kube-apiserver` entity | TCP 6443 |
| `traefik-admin` | `hubble-ui` | TCP 8081 |

Agents serve the listener from the host network, so their own policies do
not apply to it.

### Returning to socket-only

In `values.yaml`, set `hubble.listenAddress: ""`, `hubble.tls.enabled:
false`, and `hubble.relay.enabled` and `hubble.ui.enabled` to `false`, then
update the `hubble-listen-address` check in `tests/check.sh`. Remove
`kubernetes/infra/hubble` in the same commit. The sync rolls the agents one at
a time and prunes Relay, the UI and the certgen Job and CronJob. The
certificate Secrets are not part of the render and stay behind, unused. The
per-agent CLI above keeps working throughout.

## Upgrades

Renovate opens the chart bump, which moves the agent and operator image
digests with it. Before merging:

1. Check the [compatibility matrix](https://docs.cilium.io/en/stable/network/kubernetes/compatibility/)
   for the Kubernetes version in `talos/cluster.yaml`, and the release notes
   for native routing, kube-proxy replacement and socket LB changes.
2. Run `bash kubernetes/infra/cilium/tests/check.sh` from the repository root.
3. After the sync, check `cilium-dbg status` on each agent and run
   `scripts/network-isolation`. Expect `Kubernetes: Ok`,
   `KubeProxyReplacement: True`, `Routing: Network: Native Host: Legacy` and
   `Masquerading: IPTables`.
