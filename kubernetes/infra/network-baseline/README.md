# Network baseline

Cluster-wide Cilium policies that make default deny the starting point for
every pod, plus the temporary exceptions that keep existing workloads running
until they declare their own access. Cilium's enforcement mode lives in the
[cilium app](../cilium/README.md#network-policy).

| Policy | Effect |
| --- | --- |
| `baseline-default-deny` | Every endpoint is denied in both directions unless another policy allows the traffic |
| `baseline-dns` | Every pod may query kube-dns on UDP/TCP 53, and answer a late reply with ICMP port unreachable. This is the cluster's only DNS allowance; network-access adds a matching DNS proxy rule for workloads with `fqdns` peers |
| `baseline-kube-dns` | kube-dns accepts queries from the whole cluster, forwards to Talos's host DNS (and may answer its late replies with ICMP port unreachable), and watches the API server |
| `baseline-cilium-health` | Each node's cilium-health endpoint probes the other nodes |
| `temporary-<namespace>[-n]` | Allow-all, in both directions, for the workloads listed in `values.yaml` |

Allow rules are additive and deny rules win, so a pod's access is the union of
every policy that selects it, minus any deny. Workloads declare their own
access with [network-access](../../../charts/network-access/README.md). The
cilium app's Network policy section shows how to read Hubble's verdicts.

## Who is covered by what

- **A new workload**, in a new namespace or an existing one, gets only DNS. It
  declares the rest through network-access.
- **Existing workloads** are named in `temporaryExceptions`: by ServiceAccount
  where they have their own, otherwise by a label selector. A pod that matches
  neither, such as a new Deployment running as `default` in a listed
  namespace, is denied like any new workload.
- **Workloads with complete policies of their own** have no exception: any
  workload `temporaryExceptions` does not name. Their apps declare their
  access with network-access, or ship complete policies as kube-dns (this
  baseline) and `gameplane-games` (Gameplane's own default deny and allow
  rules) do.
- **Host-network pods** are not Cilium endpoints, so no pod policy applies to
  them. They are trusted node infrastructure: the Cilium agent and operator,
  `subnet-route`, MetalLB's speaker and FRR, node-exporter, the mDNS
  advertiser, Home Assistant with aircast and matter-server, and the control
  plane's static pods on beelink. A pod that reaches them sees the `host` or
  `remote-node` identity, so their clients name those entities.

## Home nodes over Tailscale

beelink and rpi5 register their LAN addresses as InternalIPs. When one of
them reaches a pod on ocifree or research, its traffic crosses Tailscale from
its tailnet address, which Cilium does not know as a node, so it arrives as
`world` instead of `host`, `remote-node` or `kube-apiserver`. The API server
runs on beelink, so its calls to webhooks and aggregated APIs on a remote
node arrive this way too. The `home-node-tailnet` CIDR group lists those
addresses (`homeNodeTailnet` in `values.yaml`). The health and kube-dns rules
admit it. A policy that admits nodes or the API server, such as a webhook's,
names network-access's `home-node-tailnet` peer beside them:

```yaml
- from: [kube-apiserver, home-node-tailnet]
  ports: [9443]
```

## Policy drops

Hubble keeps only a short in-memory window of flows on each node, so drops
are also counted: each agent exports `hubble_drop_total` by reason and by
source and destination namespace (or identity, such as `world`), and SigNoz
scrapes it. The **Network Policy Drops** alert fires when any traffic is
dropped for lack of a policy, naming both sides. Each drop is also logged in
full by the agent that dropped it, so the exact pods and ports stay findable
in SigNoz's logs (the `cilium-agent` container in `kube-system`, lines
containing `POLICY_DENIED`) after Hubble's window has moved on. While a drop
is recent, Hubble shows it directly:

```sh
hubble --server localhost:4245 observe --verdict DROPPED --from-namespace <source>
```

Then declare the path with network-access, or restore the workload's
temporary exception while you do.

## Retiring an exception

1. Declare the workload's access in its app with network-access, including
   the other side of each path in the peers' apps. To find the hostnames
   behind its external connections, set `dnsVisibility: true` on its
   exception first: its DNS then goes through Cilium's DNS proxy, and Hubble
   shows the names it resolves (`hubble observe --type l7 --namespace <ns>`)
   and the name behind each connection.
2. Delete its entry, or the ServiceAccount from its list, in `values.yaml`.
   Argo CD prunes the policy.
3. Watch Hubble for drops to and from the workload, and restore the entry if
   something was missed.

Retire in batches of related workloads, so both ends of a path change
together. A workload that has declared one direction only, such as
`traefik-admin`'s ingress, keeps the other with `directions: [egress]` (or
`[ingress]`) until it declares that too.
