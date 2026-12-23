# Hubble UI route and network access

Publishes the Hubble UI at <https://hubble.catfish-mountain.com> on the admin
gateway and declares Hubble's network paths. The `cilium` app deploys Relay,
the UI and certgen in `kube-system`. This app holds their HTTPRoute and
network policies, because `talos/bootstrap.sh` installs the cilium chart
before the Gateway API CRDs exist, and the Cilium operator registers the
policy CRDs only once it runs.

| From | To | Port | Policy |
| --- | --- | --- | --- |
| `traefik-admin` | `hubble-ui` | TCP 8081 | `hubble-route-private`, from the route's `backends` |
| `hubble-ui` | `hubble-relay` | TCP 4245 | `hubble-ui`, `hubble-relay` |
| `hubble-relay` | every node's agent (`host`, `remote-node`) | TCP 4244 | `hubble-relay` |
| `hubble-ui` backend | `kube-apiserver` | TCP 6443 | `hubble-ui` |
| `hubble-generate-certs` | `kube-apiserver` | TCP 6443 | `hubble-certgen` |

DNS comes from the cluster-wide baseline. The agents serve `:4244` from the
host network, where pod policies do not apply. A workstation's
`kubectl port-forward` to Relay arrives from the local host, which Cilium
always admits.

Access, certificates and the socket-only fallback are in the
[Cilium README](../cilium/README.md#hubble).
