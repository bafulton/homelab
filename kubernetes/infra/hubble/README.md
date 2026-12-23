# Hubble UI route

Publishes the Hubble UI at <https://hubble.catfish-mountain.com> on the admin
gateway. The `cilium` app deploys Relay and the UI in `kube-system`. This app
holds only their HTTPRoute, because `talos/bootstrap.sh` installs the cilium
chart before the Gateway API CRDs exist.

Access, certificates and the socket-only fallback are in the
[Cilium README](../cilium/README.md#hubble).
