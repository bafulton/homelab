# Network access

Shared Helm chart for per-app network allow rules. An app names its
workloads and lists who may reach each one and what each one may reach. The
chart renders one `CiliumNetworkPolicy` per workload.

```yaml
# Chart.yaml
dependencies:
  - name: network-access
    version: 1.0.0
    repository: file://../../../charts/network-access

# values.yaml
network-access:
  workloads:
    server:
      selector:
        app.kubernetes.io/name: myapp
      ingress:
        - from: [apps-gateway]
          ports: [8080]
        - from: [worker]
          ports: [8080]
        - from: [metrics]
          ports: [9090]
      egress:
        - to: [kube-apiserver]
          ports: [6443]
        - to: [internet]
          ports: [443]
    worker:
      selector:
        app.kubernetes.io/name: myapp-worker
      egress:
        - to: [server]
          ports: [8080]
```

Each workload's policy is named `<release>-<workload>`, lives in the release
namespace, and carries `homelab.io/network-access: <release>`. Workload names
are DNS labels and cannot reuse a shared peer's name.

## Allow rules only

Every policy sets `enableDefaultDeny: false` in both directions. These
policies add allowed paths and never deny anything themselves, so adding or
removing one can only open or close that one path. Default deny comes from the
cluster-wide baseline, which also allows DNS for every pod, so apps do not
declare DNS.

## Selectors

A policy's `selector`, a `pods` peer's `selector` and a gateway-route
backend's `selector` are all pod label maps. Each must not be empty and cannot
set the namespace. Use labels that stay stable across upgrades, usually
`app.kubernetes.io/name`, plus `app.kubernetes.io/component` when a chart
gives one name to several workloads. Avoid `pod-template-hash`, chart versions
and `helm.sh/chart`.

## Peers

Each `from` or `to` list holds peers. Each peer becomes its own Cilium rule,
and the rule's `ports` apply to every peer in it.

**Workloads of this release** are peers by name, as `worker` and `server`
are above. A path between two of them is declared on both sides: the client's
egress and the server's ingress, each in its own workload. The chart never
writes one workload's rules from another's.

**Shared peers** are defined centrally in `templates/_peers.tpl`. They are a
template rather than values, so every chart that uses them sees the same
selectors and an app cannot redefine one:

| Peer | Means |
| --- | --- |
| `kube-apiserver` | The Kubernetes API server, port 6443 after Service translation |
| `home-node-tailnet` | The home nodes' tailnet addresses (the CIDR groups subnet-route-steering publishes), where the API server's calls to a pod on a remote node come from |
| `admin-gateway` | Traefik on the administrative gateway |
| `apps-gateway` | Traefik on the household and public gateway |
| `metrics` | The SigNoz collector that scrapes workloads (`otel-deployment`) |
| `internet` | IPv4 excluding RFC1918, link-local and `100.64.0.0/10` (the tailnet) |

Prefer [names](#names) to `internet` when a workload reaches a few known
external hosts.

A webhook or aggregated API admits the API server with both node peers, so
it keeps working wherever it is scheduled:

```yaml
ingress:
  - from: [kube-apiserver, home-node-tailnet]
    ports: [9443]
```

See the [network baseline](../../kubernetes/infra/network-baseline/README.md#home-nodes-over-tailscale)
for why calls to a remote node arrive from a tailnet address.

**Pods:**

```yaml
- from:
    - pods:
        namespace: other          # optional, defaults to the release namespace
        selector:
          app.kubernetes.io/name: client
```

A whole namespace is never a peer, including the app's own.

**Node entities:** `entities` accepts `host`, `remote-node` and
`kube-apiserver`. Use `host` and `remote-node` for clients on the host
network, such as Home Assistant reaching Mosquitto. Broader entities are
rejected.

**Addresses:** `cidrs` takes `cidr` and optional `except` entries, for LAN or
tailnet devices. `0.0.0.0/0` is rejected. Use `internet` instead.

**Names:** `fqdns` lists hostnames, for egress only. See
[Names](#names).

## Names

An `fqdns` peer allows connections only to the addresses its hostnames
resolve to:

```yaml
egress:
  - to:
      - fqdns: [auth.fultonhuffman.com, api.github.com]
    ports: [443]
```

A workload with any `fqdns` peer is opted into Cilium's DNS proxy (see the
[Cilium README](../../kubernetes/infra/cilium/README.md#dns-based-egress)).
The chart adds a rule to that workload's policy that sends its DNS to the
cluster's `kube-dns` pods through the proxy. The rule allows every name, so
resolution is unchanged. The proxy records the addresses behind each listed
name, and the workload may connect only to those, on the rule's ports.
Workloads without `fqdns` peers are not intercepted.

Names are exact, lowercase hostnames. When a service hands out per-request
hosts under one domain, a name may start with a single `*.` label instead:
`*.googleusercontent.com` allows `doc-0k-0c-sheets.googleusercontent.com`,
but neither `googleusercontent.com` nor `a.b.googleusercontent.com`. The
wildcard needs at least two labels after it, so `*.com` is rejected, as are
other patterns. Use one only for a domain whose every host belongs to the
same provider, and say which hosts it covers beside the rule. Keep `internet`
only for workloads that reach hosts they cannot list this way, such as
user-supplied URLs or a CDN whose hostnames change, and say why beside the
rule.

An allowed address is not tied to its name. Behind a shared front end such
as Cloudflare, one address serves many sites, and the workload can reach all
of them on the allowed ports. Names also do not respect the `internet`
peer's exclusions: a name that resolves to a LAN, cluster or tailnet address
allows that address. List only names that resolve publicly, and check what
a workload learned with
`kubectl -n kube-system exec <cilium pod> -c cilium-agent -- cilium-dbg fqdn cache list`
on its node.

## Ports

Each entry is a TCP port number or `"port/PROTOCOL"`, where the protocol is
TCP, UDP or SCTP. A range is `"first-last"` or `"first-last/PROTOCOL"`, which
Cilium writes as one port with an `endPort`. Use one for a span of more than
a few ports: Cilium accepts at most 40 entries in a rule. When given, `ports` must be a nonempty list. Ingress rules
may omit it to allow every port. Egress rules must list theirs, and cannot
include 53: see [DNS](#dns).

```yaml
ports: [8080, "3478/UDP", "60001-60100"]
```

## DNS

DNS is allowed in one place, the cluster-wide baseline, for every pod to the
cluster's `kube-dns`. Application policies never allow it themselves, so all
DNS handling stays in that one rule. The chart enforces this: an egress rule must list its
ports, since every port includes 53, and 53 itself is rejected. The one
exception is the DNS proxy rule the chart writes itself for workloads with
[names](#names). It covers the same pods and ports as the baseline. A DNS
server that forwards upstream ships that path as a direct policy.

## From other shared charts

Shared charts that create workloads, such as oauth2-proxy, ship those
workloads' policies by calling the `network-access.policy` template. Helm
shares named templates across every chart in a render, so the calling chart
does not depend on network-access itself. The app lists network-access beside
it in `Chart.yaml`, the same way oauth2-proxy relies on the app's
gateway-route. A render without it fails on the missing template.

```yaml
{{- include "network-access.policy" (dict
      "name" (printf "%s-proxy" .Release.Name)
      "namespace" .Release.Namespace
      "owner" .Release.Name
      "selector" (dict "app.kubernetes.io/name" "proxy")
      "ingress" (list (dict "from" (list "apps-gateway") "ports" (list 4180)))) }}
```

`selector`, `ingress` and `egress` take the same forms as a workload in
`values.yaml`. A shared chart whose workload a gateway reaches, as
oauth2-proxy's is, also renders the gateway's side of that path with
`network-access.gateway-egress`:

```yaml
{{- include "network-access.gateway-egress" (dict
      "gateway" "apps-gateway"
      "name" "proxy"
      "namespace" .Release.Namespace
      "owner" .Release.Name
      "selector" (dict "app.kubernetes.io/name" "proxy")
      "ports" (list 4180)) }}
```

It renders `<namespace>-<name>` in the gateway's namespace, letting the
gateway's Traefik pods reach those pods on those ports. gateway-route renders
one for every route backend. An optional `workloads` map of names to selectors lets the
rules name those pods as peers.

## Direct policies

Unusual infrastructure that needs Cilium features outside this chart, such as
node selectors, deny rules or ICMP, ships its own `CiliumNetworkPolicy` in the
app's `templates/`. Keep those additive too, unless the deny is the point.
