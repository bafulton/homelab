# Gateway routes

Shared Helm chart for HTTPRoutes and optional mDNS advertisements. Applications
choose an access class; the chart generates explicit Kubernetes Gateway references.
See the [admin gateway](../../kubernetes/infra/traefik-admin/README.md) and
[apps gateway](../../kubernetes/infra/traefik-apps/README.md) for their current
listeners and access boundaries.

```yaml
gateway-route:
  routes:
    - name: ui
      access: admin
      hostnames: [myapp.catfish-mountain.com]
      service:
        name: myapp-server
        port: 80
```

`access: admin` selects the administrative entrance. `access: apps` selects the
household/public entrance and normally uses the `web` listener. The apps Gateway
can terminate LAN HTTPS through a shared `local` listener once the dependent
application change enables its listeners. Cloudflare terminates
most public TLS, while the OCI forwarder has its own shared TLS listener.
Gateway names, namespaces, and default listeners live centrally in this chart's
`gateways` mapping. Ordinary app values do not repeat them.

## Listener overrides

Apps that need a different set of entrances can specify `listeners`. This replaces
the default list. The existing OCI services use:

```yaml
# Jellyfin and BottleShip: household HTTP plus the shared OCI TLS entrance.
access: apps
listeners: [web, edge]
```

| Listener | Port | Purpose |
| --- | --- | --- |
| `web` | 80 | LAN HTTP and Cloudflare Tunnel upstream |
| `local` | 443 | LAN HTTPS scoped to `*.local`; private CA, no tailnet Service exposure |
| `edge` | 8443 | OCI TLS passthrough; shared listener restricted to `*.fultonhuffman.com` |

The shared `edge` listener is one entrance for OCI-forwarded public traffic. Only
routes selecting `edge` can use it; the forwarder still accepts only media/games/files
SNI. Both existing certificates must be Ready; a bad reference can affect both
apps. Public SNI and Host may select different public apps within this shared
listener; application authentication still applies.

The shared `local` listener accepts `.local` names; attached HTTPRoutes must
list explicit `.local` hostnames. The routing wildcard does not require a
wildcard certificate: the server certificate lists its supported names as SANs. The dependent application PR adds
games HTTPS and home/media HTTPS-to-HTTP redirects. See [household access](../../docs/lan-https-foundation.md).

Admin listeners are controlled by the central mapping, with no per-route override.
The chart rejects missing/unknown access classes, raw `parentRefs`, invalid/empty
listener overrides, duplicate listeners, and administrative mDNS advertisements.

## Household discovery and custom rules

```yaml
gateway-route:
  routes:
    - name: household
      access: apps
      hostnames: [myapp.fultonhuffman.com, myapp.local]
      service:
        name: myapp-server
        port: 80
      mdns:
        name: My App
```

`mdns` publishes the route's `.local` hostnames over mDNS. The chart annotates
the HTTPRoute (`mdns.homelab.io/advertise`, `name`, `port` and `types`, a
JSON list when any type has `txtRecords`), and the mDNS advertiser publishes each `.local`
hostname at the address of the route's Gateway: the LAN VIP for `apps`. `port`
defaults to 80 and `types` to `_http._tcp`; `ip` overrides the Gateway's
address. Put `mdns` on the route that serves the LAN hostname.

`rules` supplies Gateway API HTTPRoute rules instead of the default `/` backend.
BottleShip uses this for ForwardAuth; the Argo public webhook uses an exact
`POST /api/webhook` match. Existing application authentication remains required.

The generated HTTPRoute uses the Gateway API's standard `parentRefs` fields:
`name` is the referenced Gateway object's name, `namespace` tells Kubernetes
where to find that object, and `sectionName` names one of its
`spec.listeners[].name` values. The name and namespace often match by convention,
as they do for these Gateways, but identify different parts of the reference.
`sectionName` is the API field name; it selects a Gateway listener, rather than
an arbitrary application-defined label. These fields are generated output, not
part of the app-facing values interface.

## Backend network access

`backends` lets the route's gateway reach the pods behind it:

```yaml
gateway-route:
  routes:
    - name: private
      access: admin
      hostnames: [myapp.catfish-mountain.com]
      service:
        name: myapp-server
        port: 80
      backends:
        - selector:
            app.kubernetes.io/name: myapp
          ports: [8080]        # the container port behind the Service's 80
```

`selector` is the pods' labels, written as for network-access (see
[selectors](../network-access/README.md#selectors)). Add
`app.kubernetes.io/component` when a chart gives one name to several
workloads, as Garage does for its web UI and storage pods:

```yaml
      backends:
        - selector:
            app.kubernetes.io/name: garage
            app.kubernetes.io/component: webui
          ports: [3909]
```

Each backend renders an allow-only `CiliumNetworkPolicy`,
`<release>-route-<route>` (with `-1`, `-2` suffixes for several backends), that
admits the Traefik pods of the route's own gateway: `admin-gateway` for
`admin`, `apps-gateway` for `apps`. Beside it, each backend renders the gateway's
side of the path, `<namespace>-<release>-route-<route>` in the gateway's
namespace, which lets those Traefik pods reach the backend's pods on the same
ports. A gateway reaches only the pods its routes name. An admin backend is never reachable from
the apps gateway this way, whichever listener the route uses. Cilium checks
the pod after Service translation, so a backend gives the pods' labels and
container ports, not the Service. List one backend for each workload a
route's `rules` send traffic to, in the release namespace. `ports` is
required.

The policy comes from the `network-access.policy` template, so an app with
`backends` also lists `network-access` in its dependencies:

```yaml
dependencies:
  - name: network-access
    version: 1.0.0
    repository: file://../../../charts/network-access
```

Other paths to and from the backend, such as metrics scrapes or its own
egress, go in the app's `network-access` values. See
[network-access](../network-access/README.md).

## Gateway mapping

`admin` maps to `traefik-admin/traefik-admin` on its `admin` listener. Its Tailscale
Service is tagged `tag:k8s-admin`; only `autogroup:admin` can connect on TCP
443. `apps` maps to `traefik-apps/traefik-apps` on `web`. The apps Gateway serves
the LAN VIP and Cloudflare Tunnel upstream; its shared `edge` listener is reserved
for OCI-forwarded public hostnames. `gateway-route` generates each HTTPRoute's
explicit parent references from this mapping.

Cluster-wide admission policies enforce the route and Service boundaries. They are
owned by the policy Application documented at
[`kubernetes/infra/gateway-policies`](../../kubernetes/infra/gateway-policies/README.md).

Keep the `file://../../../charts/gateway-route` dependency at version `1.0.0`.
Run `helm dependency update` whenever this shared chart changes; old local archives
can hide updated defaults/templates. See [validation](../../scripts/tests/ingress/README.md).
