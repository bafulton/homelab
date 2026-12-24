# route-mtu

This chained IPv4 CNI plugin sets a route MTU for each destination via the
pod interface's existing default gateway. It leaves the interface MTU, default
route and node routing policy alone.

The last entry here illustrates a separate network with a different path
limit.

```json
{
  "type": "route-mtu",
  "routes": [
    {"cidr": "10.244.0.0/16", "mtu": 1280},
    {"cidr": "10.96.0.0/12", "mtu": 1280},
    {"cidr": "192.0.2.0/24", "mtu": 1380}
  ]
}
```

Choose an MTU that works from every pod using this configuration. A Service
can select a remote backend, so its route must accommodate the smallest path
to any eligible backend. Linux prefers the most specific matching prefix.
The plugin does not discover paths or select a gateway per destination.

Each entry needs a distinct non-default IPv4 network and an integer MTU
between 1280 and the pod interface MTU. ADD checks all routes for conflicts
before applying changes. CHECK reports missing or mismatched routes. DEL
leaves cleanup to the primary plugin when it removes the interface.

`route-mtu install '<config>'` validates the configuration and copies the
binary into `/host/bin`, so a bad configuration fails the installer rather than
each pod's network setup. The Cilium agent runs it as an init container and
publishes the same configuration in its conflist. See
[Pod route MTUs](../../kubernetes/infra/cilium/README.md#pod-route-mtus).
