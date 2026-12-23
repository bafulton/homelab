# subnet-route-steering

Home-node companion to the per-node Tailscale **subnet-route** pod mesh. A tiny
NET_ADMIN DaemonSet (one pod per `local` node) that keeps **local↔local** pod
traffic on the bare LAN (flannel), while **remote** pod traffic rides Tailscale.

## The point

The two home nodes (beelink, rpi5) must be able to talk to each other over
**nothing but the LAN** — no Tailscale, no internet, no reachable Tailscale
coordination server. The home cluster (Home Assistant, mosquitto, MetalLB, DNS,
storage) has to keep working through an ISP outage, a Tailscale outage, or a WAN
blip; coupling that traffic to Tailscale would mean a cloud dependency can take
the house offline. So home↔home pod traffic must **never** ride Tailscale — even
though every node runs `--accept-routes` so it *can* reach the remote cloud node.

That tension is the whole reason this app exists. Tailscale's `--accept-routes`
is all-or-nothing: a home node that accepts the remote node's routes also
accepts the *other* home node's, which would quietly pull local↔local traffic
onto Tailscale and break the guarantee above. This DaemonSet supplies the
missing selectivity — pinning the local routes back to the LAN — so the cluster
can span the internet without making the home half depend on it.

## The mesh it belongs to

Every node runs `--accept-routes` and `--snat-subnet-routes=false`, and
advertises its own pod `/24` as a Tailscale subnet route (autoApproved for
`tag:k8s-node`, see `opentofu/tailscale/policy.hujson.tftpl`). So each node installs every
other node's pod `/24` into Tailscale's own routing table (table 52, selected by
`ip rule` priority 5270), and cross-node pod traffic rides Tailscale natively -
no second WireGuard layer, no reconcile loop, no path flap. `snat=false`
preserves the real pod source IP, which is why replies route back and why the
ACL lists the pod space as both src and dst.

## How it supplies the missing selectivity

The native behaviour above is right for the **remote** node but wrong for the
two **home** nodes (see [The point](#the-point)): left alone, each home node
accepts the other's advertised `/24` into table 52 and sends local↔local pod
traffic over Tailscale.

So on each local node this DaemonSet adds an `ip rule` at priority **5260** -
after Tailscale's fwmark rules (≤5250) and *before* its table-52 rule (5270) -
that sends each **other** local node's pod CIDR to the `main` table, where
flannel's LAN route wins:

    5260:  to 10.244.1.0/24  lookup main   # on beelink, for rpi5's pods -> LAN
    5270:  from all          lookup 52      # everything else (incl. remote) -> Tailscale

Remote pod CIDRs get no such override, so they fall through to 5270/table 52 and
ride Tailscale.

### Node IPs, not just pod CIDRs

The home nodes also advertise their own **node `/32`** (e.g. `192.168.1.86/32`)
as a subnet route, so the remote node can reach the apiserver — the `kubernetes`
ClusterIP (`10.96.0.1`) DNATs to a control-plane node's LAN IP — and any other
node-IP-backed service. Without it, every pod on the remote node fails to reach
the API.

That means each home node accepts the other's node `/32` into table 52, which
would send home↔home node traffic over Tailscale — and because flannel's VXLAN
underlay is keyed on node IPs, that would drag pod traffic onto Tailscale too.
So this DaemonSet also pins the whole home LAN (`localLanCIDR`, `192.168.1.0/24`)
to `main` at priority 5260, keeping all home↔home node/LAN traffic on flannel.

### Peer routes for native-routing CNIs

The rules send home peers' pod CIDRs to `main`, so `main` must hold a route
for them. Flannel installs one (via `flannel.1`). Cilium with native routing
does not, because its automatic direct routes cannot pick out only the home
pair. With `peerRoutes.enabled: true`, each home node installs the route
itself, through the peer's LAN InternalIP on the connected LAN interface:

    10.244.1.0/24 via 192.168.1.84 dev enp1s0 proto 242   # on beelink
    10.244.0.0/24 via 192.168.1.86 dev end0   proto 242   # on rpi5

Remote pod CIDRs still get no route in `main`; they stay in table 52. The
node's own pod CIDR is never routed.

Leave it `false` while Flannel runs. A route to the same destination from any
other owner is never replaced: the controller logs it and keeps steering to
`main`, where that route serves. Turn it on only once the Flannel routes are
gone, and turn it off again before restoring Flannel. Off removes only routes
tagged with protocol 242 and keeps the rules, so restored Flannel routes
serve them again.

### Each tick (default 5m)

The pod reconciles once at startup, then every tick. It reaches the API
through the node's KubePrism endpoint (`127.0.0.1:7445`), so it keeps working
while Service forwarding is down, such as during a CNI change.

1. Discover local nodes and their `.spec.podCIDR` values. An API error or missing
   CIDR leaves the existing rules and routes in place and logs the failure.
   With peer routes on, every peer also needs a pod CIDR inside
   `podNetworkCIDR`, exactly one InternalIP inside `localLanCIDR`, and the
   node a single connected route for `localLanCIDR`; otherwise nothing
   changes.
2. Build the desired set from `localLanCIDR` and every other local node's pod
   CIDR (our own pods are local on `cni0`).
3. Add missing or changed peer routes, then missing rules, so a rule never
   steers to `main` before its route exists. Then remove obsolete rules, then
   obsolete routes. Each managed rule uses priority 5260, table `main`, and
   routing protocol **242** as an ownership tag; managed routes use the same
   protocol. Errors are logged and retried on the next tick. If an add fails,
   pruning is skipped for that tick.

It is a reconcile loop, not a one-shot, so the rules survive a Tailscale restart
(which recreates `tailscale0` and can reset policy) and new local nodes are
picked up with no redeploy. `enabled: false` removes only protocol-242 rules at
the configured priority and table, then its protocol-242 routes, then idles -
the rollback path. Other rules
at the same priority are left alone.

## Why the invariant still holds

- **Internet up:** the 5260 rules keep local↔local on flannel; remote rides Tailscale.
- **Internet down:** Tailscale drops its routes, table 52 empties, and
  local↔local falls back to flannel on its own - the override is simply moot.

The only gap is a few seconds at boot before the pod's first tick, and only
while the internet is *up* (when it's down, table 52 is empty anyway), so it
never threatens outage survival.

## Scaling

Adding a node touches only that node's own Talos config (advertise its `/24`);
nothing here and no other node's config:

- **Another local node** - gets this DaemonSet automatically (nodeSelector
  `location=local`), and every local node discovers it via the label selector
  and pins it to the LAN on the next tick.
- **Another remote node** - rides Tailscale natively; nothing to pin.

The ACL grants and auto-approves the whole pod space (`10.244.0.0/16`) for
`tag:k8s-node`, so a new node's advertised `/24` is covered with no ACL edit.

Rules live in the host network namespace, so a pod restart does **not** clear
them. The loop prunes its tagged rules when a peer's CIDR or location changes,
or the peer is removed.
