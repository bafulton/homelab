# Network baseline

Cluster-wide Cilium policies that make default deny the starting point for
every pod. Every workload then declares its own access. Temporary allow-all
exceptions exist only for recovery and are empty in normal operation. Cilium's enforcement mode lives in the
[cilium app](../cilium/README.md#network-policy).

| Policy | Effect |
| --- | --- |
| `baseline-default-deny` | Every endpoint is denied in both directions unless another policy allows the traffic |
| `baseline-dns` | Every pod may query kube-dns on UDP/TCP 53. This is the cluster's only DNS allowance; network-access adds a matching DNS proxy rule for workloads with `fqdns` peers |
| `baseline-kube-dns` | kube-dns accepts queries from the whole cluster, forwards to Talos's host DNS, and watches the API server |
| `baseline-cilium-health` | Each node's cilium-health endpoint probes the other nodes |
| `baseline-icmp-errors` | Every pod may send and receive ICMP destination unreachable and time exceeded, such as a closed socket's reply to a late UDP answer |
| `baseline-departed-pods` | Every pod may send to pod-network addresses with no pod behind them, such as a replaced pod's address that a client has not yet forgotten. A CIDR rule never matches a running pod, so this reaches nothing |
| `temporary-<namespace>[-n]` | Allow-all for the workloads listed in `temporaryExceptions`, which is empty except during [recovery](#recovery) |

Allow rules are additive and deny rules win, so a pod's access is the union of
every policy that selects it, minus any deny. Workloads declare their own
access with [network-access](../../../charts/network-access/README.md). The
cilium app's Network policy section shows how to read Hubble's verdicts.

## Who is covered by what

- **Every workload** declares its own access with network-access in its app,
  or, for infrastructure that needs other Cilium features, ships direct
  policies in its `templates/`: this baseline for kube-dns, Gameplane's own
  default deny for `gameplane-games`, the DNS servers' upstream forwarding,
  and the few below. A new workload, in a new namespace or an existing one,
  gets only DNS until it declares the rest.
- **Host-network pods** are not Cilium endpoints, so no pod policy applies to
  them. They are trusted node infrastructure: the Cilium agent and operator,
  `subnet-route`, MetalLB's speaker and FRR, node-exporter, the mDNS
  advertiser, Home Assistant with aircast and matter-server, and the control
  plane's static pods on beelink. A pod that reaches them sees the `host` or
  `remote-node` identity, so their clients name those entities.
- **Trusted entry points with broad reach**, each a direct policy beside its
  chart, where a narrower one cannot be written:
  - The Tailscale operator and proxies (tailscale-operator) are tailnet nodes:
    UDP to and from any address, HTTPS out, and, for the proxies, any pod.
  - SigNoz's scraper (signoz-k8s-infra) reaches any pod, to scrape whatever
    port each target exposes.

  Both reach into pods only where the pod admits them: each backend names
  its own proxy, and each scrape target admits the shared `metrics` peer on
  its own port. The gateways, by contrast, reach only the backends their
  routes name, through policies each route renders (gateway-route).
- **Workloads with no network** (device plugins, Longhorn's engine images,
  fstrim) declare nothing and get only DNS.

## Home nodes over Tailscale

beelink and rpi5 register their LAN addresses as InternalIPs. When one of
them reaches a pod on ocifree or research, its traffic crosses Tailscale from
its tailnet address, which Cilium does not know as a node, so it arrives as
`world` instead of `host`, `remote-node` or `kube-apiserver`. The API server
runs on beelink, so its calls to webhooks and aggregated APIs on a remote
node arrive this way too. Each home node's `subnet-route-steering` pod
publishes its current tailnet address as a CiliumCIDRGroup,
`home-node-tailnet-<node>`, owned by the Node and labelled
`homelab.io/cidr-group: home-node-tailnet`. The health and kube-dns rules
admit every group with that label. A policy that admits nodes or the API server, such as a webhook's,
names network-access's `home-node-tailnet` peer beside them:

```yaml
- from: [kube-apiserver, home-node-tailnet]
  ports: [9443]
```

## Policy drops

Hubble keeps only a short in-memory window of flows on each node, so drops
are also counted: each agent exports `hubble_drop_total` by reason and by
source and destination namespace (or identity, such as `world`), and SigNoz
scrapes it. The **Network Policy Drops** alert fires when traffic keeps
being dropped for lack of a policy for 15 minutes, naming both sides. A
single burst that stops on its own does not fire it. Each drop is also logged in
full by the agent that dropped it, so the exact pods and ports stay findable
in SigNoz's logs (the `cilium-agent` container in `kube-system`, lines
containing `POLICY_DENIED`) after Hubble's window has moved on. While a drop
is recent, Hubble shows it directly:

```sh
hubble --server localhost:4245 observe --verdict DROPPED --from-namespace <source>
```

Then declare the path with network-access, or give the workload a
temporary exception while you do (see [Recovery](#recovery)).

## Recovery

When a workload's policies miss a path it needs:

1. Find the path: the Network Policy Drops alert names both namespaces, and
   Hubble or the agent's `POLICY_DENIED` log lines name the pods and port.
2. If the workload is down and the path is not obvious, add its namespace to
   `temporaryExceptions` in `values.yaml`, by ServiceAccount or label
   selector, and merge. The exception allows everything to and from those
   pods. Set `dnsVisibility: true` on it to see the hostnames behind its
   external connections (`hubble observe --type l7 --namespace <ns>`).
3. Declare the path in the workload's app with network-access, including the
   other side of each path in the peer's app.
4. Remove the exception in a later sync than the one that adds the policy.
   Removing both in one sync leaves a gap of a few seconds, which drops
   established connections.

While an allow-all exception is present, Cilium folds a pod's narrower allows
into its aggregate entry, so Hubble credits the exception rather than the new
policy. Check a new policy by its selectors instead: each must match the
running pods it is meant for.

**Hooks that run before their policy.** Argo CD runs Helm `pre-install` and
`pre-upgrade` hooks, and its own `PreSync` hooks, before it applies the rest of
the sync, including the hook's own policy. A new app whose pre-sync hook needs
the network gets a temporary exception for that hook's ServiceAccount for its
first sync. Afterwards the hook's policy exists before each later sync.
