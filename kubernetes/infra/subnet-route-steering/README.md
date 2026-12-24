# subnet-route-steering

Host routing companion to the per-node Tailscale **subnet-route** pod mesh. A
tiny NET_ADMIN DaemonSet, one pod per node, that:

- keeps **local↔local** pod traffic on the bare LAN, while **remote** pod
  traffic rides Tailscale (local nodes), and
- keeps every pod's traffic out of Tailscale's own fwmark rules, which Cilium's
  identity marks can match (every node; see
  [Pod traffic and Tailscale's fwmark](#pod-traffic-and-tailscales-fwmark)).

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
the protocol 242 route via the peer wins.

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

The node's LAN address comes from DHCP, and its pod CIDR from the Node object
(a node registered again can get a new one), so this DaemonSet advertises
both itself (`tailscaleNodeRoute`). Every 15s it reads the current routes from
tailscaled's LocalAPI (the extension's socket, mounted from `/run/tailscale`)
and advertises the Node's `.spec.podCIDR`, recorded each tick by the main
loop, then, on local nodes only, a `/32` for each of the node's addresses
inside `localLanCIDR`, read from the host. Any other route inside the pod
network is dropped as stale; everything else passes through. The control-plane
node holding the API virtual IP (`192.168.1.50`) has it on its LAN link too, so
the virtual IP's `/32` is advertised by whichever node holds it.
`TS_EXTRA_ARGS` keeps an empty `--advertise-routes=`, so a Tailscale restart
clears the list and the loop puts it back within one interval. The flag stays
on purpose: `tailscale up` fails on a pref that was set before and is no
longer mentioned. The tailnet policy auto-approves any `/32` inside the LAN.

That means each home node accepts the other's node `/32` into table 52, which
would send home↔home node traffic over Tailscale.
So this DaemonSet also pins the whole home LAN (`localLanCIDR`, `192.168.1.0/24`)
to `main` at priority 5260, keeping all home↔home node/LAN traffic on the LAN.

### Peer routes for native-routing CNIs

The rules send home peers' pod CIDRs to `main`, so `main` must hold a route
for them. Cilium with native routing does not install one, because its automatic direct routes cannot pick out only the home
pair. With `peerRoutes.enabled: true`, each home node installs the route
itself, through the peer's LAN InternalIP on the connected LAN interface:

    10.244.1.0/24 via 192.168.1.84 dev enp1s0 proto 242   # on beelink
    10.244.0.0/24 via 192.168.1.86 dev end0   proto 242   # on rpi5

Remote pod CIDRs still get no route in `main`; they stay in table 52. The
node's own pod CIDR is never routed.

A route to the same destination from any other owner is never replaced: the
controller logs it and keeps steering to `main`, where that route serves. Off
removes only routes tagged with protocol 242 and keeps the rules.

### Pod traffic and Tailscale's fwmark

Cilium carries a pod's security identity in the upper 16 bits of the fwmark on
traffic it hands to the host stack, both ordinary pod traffic (legacy host
routing) and its DNS and L7 proxies' upstream connections. Tailscale marks its
own packets with `0x80000/0xff0000` and routes anything carrying that mark to
`main` (rules 5210-5250) so it never loops into `tailscale0`. An identity whose
low byte is `0x08` sets exactly those bits, so without help that pod's traffic
to another node skips table 52 and is lost. That is about 1 in 256 identities,
and identities change whenever a pod's labels do. Neither project offers a way
to move its bits: Tailscale's mark is fixed, and Cilium uses nearly the whole
mark ([cilium/cilium#36104](https://github.com/cilium/cilium/issues/36104)).

So every node gets one more rule, at priority **5200**, that sends pod-sourced
traffic past Tailscale's fwmark rules:

    5200:  from 10.244.0.0/16  goto 5260   # local node: on to the LAN pins
    5200:  from 10.244.0.0/16  goto 5270   # remote node: on to table 52

From there, pod traffic follows the same rules whatever its mark: the LAN pins,
then table 52, then `main`. Pod-sourced is the right selector because Cilium's
proxies keep the pod's source address (`dnsproxy-enable-transparent-mode`,
`proxy-use-original-source-address`), while Tailscale's own packets leave from
the node's address and still meet its fwmark rules. A table-52 lookup that
finds no route continues to the next rule, so traffic to the internet, the
LAN and the node's own pods still reaches `main`.

A `goto` whose target rule is missing is skipped by the kernel, so if Tailscale
is down or moves its table-52 rule, routing is simply what it would be without
this rule. The kernel resolves the jump again when the target reappears.

To find the workloads this rule protects:

    kubectl get ciliumendpoints -A -o json |
      jq -r '.items[] | select(.status.identity.id % 256 == 8) |
        "\(.metadata.namespace)/\(.metadata.name) \(.status.identity.id)"'

### Each tick (default 5m)

The pod reconciles once at startup, then every tick, and also as soon as
either of two things happens:

- the LAN link comes up or gains an address (`ip monitor`). A link bounce or
  a new DHCP lease deletes the peer routes through that link;
- a local node's InternalIP or pod CIDR changes (a node watch). A peer's new
  DHCP lease leaves the route to its pods pointing at the old address.

Either way the routes are back within seconds rather than at the next tick. A failed reconcile retries after
`retryInterval` (10s), which covers a link that is up before DHCP has
restored its address. It reaches the API
through the node's KubePrism endpoint (`127.0.0.1:7445`), so it keeps working
while Service forwarding is down, such as during a CNI change.

1. Discover local nodes and their `.spec.podCIDR` values. A node outside that
   set is remote and gets only the [pod-traffic rule](#pod-traffic-and-tailscales-fwmark).
   An API error or missing
   CIDR leaves the existing rules and routes in place and logs the failure.
   With peer routes on, every peer also needs a pod CIDR inside
   `podNetworkCIDR`, exactly one InternalIP inside `localLanCIDR`, and the
   node a single connected route for `localLanCIDR`; otherwise nothing
   changes.
2. Build the desired set from `localLanCIDR` and every other local node's pod
   CIDR (our own pods are local).
3. Add missing or changed peer routes, then missing rules, so a rule never
   steers to `main` before its route exists. Then remove obsolete rules, then
   obsolete routes. Each managed rule uses priority 5260, table `main`, and
   routing protocol **242** as an ownership tag; managed routes use the same
   protocol. The pod-traffic rule (priority 5200, protocol 242) goes in after
   the pins, so its jump target exists. Errors are logged and retried after
   `retryInterval`. If an add fails, pruning is skipped for that tick.

It is a reconcile loop, not a one-shot, so the rules survive a Tailscale restart
(which recreates `tailscale0` and can reset policy) and new local nodes are
picked up with no redeploy. `enabled: false` removes only protocol-242 rules at
the configured priority and table, the pod-traffic rule first, then its
protocol-242 routes, then idles -
the rollback path. Other rules
at the same priority are left alone.

## Why the invariant still holds

- **Internet up:** the 5260 rules keep local↔local on the LAN; remote rides Tailscale.
- **Internet down:** Tailscale drops its routes, table 52 empties, and
  local↔local continues via the main table - the override is simply moot.

The only gap is a few seconds at boot before the pod's first tick, and only
while the internet is *up* (when it's down, table 52 is empty anyway), so it
never threatens outage survival.

## Scaling

Adding a node touches only that node's own Talos config (advertise its `/24`);
nothing here and no other node's config:

- **Another local node** - every local node discovers it via the
  `location=local` label selector and pins it to the LAN on the next tick.
- **Another remote node** - rides Tailscale natively; it gets only the
  pod-traffic rule.

The ACL grants and auto-approves the whole pod space (`10.244.0.0/16`) for
`tag:k8s-node`, so a new node's advertised `/24` is covered with no ACL edit.

Rules live in the host network namespace, so a pod restart does **not** clear
them. The loop prunes its tagged rules when a peer's CIDR or location changes,
or the peer is removed.
