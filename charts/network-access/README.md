# Network access

Shared Helm chart for per-app network allow rules. An app lists who may reach
each workload and what each workload may reach. The chart renders one
`CiliumNetworkPolicy` per entry.

```yaml
# Chart.yaml
dependencies:
  - name: network-access
    version: 1.0.0
    repository: file://../../../charts/network-access

# values.yaml
network-access:
  policies:
    - name: server
      selector:
        name: myapp
      ingress:
        - from: [apps-gateway]
          ports: [8080]
        - from: [metrics]
          ports: [9090]
      egress:
        - to: [kube-apiserver]
          ports: [6443]
        - to: [internet]
          ports: [443]
```

The policy above is named `<release>-server`, lives in the release namespace,
and carries `homelab.io/network-access: <release>`.

## Allow rules only

Every policy sets `enableDefaultDeny: false` in both directions. These
policies add allowed paths and never deny anything themselves, so adding or
removing one can only open or close that one path. Default deny comes from the
cluster-wide baseline, which also allows DNS for every pod, so apps do not
declare DNS.

## Selecting pods

A policy's `selector`, a `pods` peer and a gateway-route backend all pick pods
the same way, with exactly one of:

- `name`: the pods' `app.kubernetes.io/name`. Add `component` to narrow it by
  `app.kubernetes.io/component` when a chart gives one name to several
  workloads.
- `labels`: a full label map, for pods those two cannot single out.

```yaml
selector:
  name: garage
  component: webui        # garage's storage pods share the name
---
selector:
  labels:
    app: longhorn-ui      # every Longhorn pod is named longhorn, with no component
```

`component` needs `name`. On its own it would match too broadly. `labels` must
not be empty and cannot set the namespace. Use labels that stay stable across
upgrades. Avoid `pod-template-hash`, chart versions and `helm.sh/chart`.

## Peers

Each `from` or `to` list holds peers. Each peer becomes its own Cilium rule,
and the rule's `ports` apply to every peer in it.

**Named peers** are defined centrally in `templates/_peers.tpl`. They are a
template rather than values, so every chart that uses them sees the same
selectors and an app cannot redefine one:

| Peer | Means |
| --- | --- |
| `kube-apiserver` | The Kubernetes API server, port 6443 after Service translation |
| `admin-gateway` | Traefik on the administrative gateway |
| `apps-gateway` | Traefik on the household and public gateway |
| `metrics` | The SigNoz collector that scrapes workloads (`otel-deployment`) |
| `internet` | IPv4 excluding RFC1918, link-local and `100.64.0.0/10` (the tailnet) |

**Pods:**

```yaml
- from:
    - pods:
        namespace: other          # optional, defaults to the release namespace
        name: client              # or component, or labels, as for selector
```

A whole namespace is never a peer, including the app's own.

**Node entities:** `entities` accepts `host`, `remote-node` and
`kube-apiserver`. Use `host` and `remote-node` for clients on the host
network, such as Home Assistant reaching Mosquitto. Broader entities are
rejected.

**Addresses:** `cidrs` takes `cidr` and optional `except` entries, for LAN or
tailnet devices. `0.0.0.0/0` is rejected. Use `internet` instead.

## Ports

`ports` is optional. Without it the rule allows every port. When given, it
must be a nonempty list. Each entry is a
TCP port number or `"port/PROTOCOL"`, where the protocol is TCP, UDP or SCTP:

```yaml
ports: [8080, "53/UDP", "3478/UDP"]
```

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
      "selector" (dict "name" "proxy")
      "ingress" (list (dict "from" (list "apps-gateway") "ports" (list 4180)))) }}
```

`selector`, `ingress` and `egress` take the same forms as `values.yaml`.

## Direct policies

Unusual infrastructure that needs Cilium features outside this chart, such as
node selectors, deny rules or ICMP, ships its own `CiliumNetworkPolicy` in the
app's `templates/`. Keep those additive too, unless the deny is the point.
