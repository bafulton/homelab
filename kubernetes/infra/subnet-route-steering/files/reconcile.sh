set -u

# An otherwise unused routing protocol marks rules and routes this controller
# owns. Rules also match priority and table, so another protocol 242 user is
# left alone.
RULE_PROTOCOL=242
log() { echo "subnet-route-steering: $*" >&2; }

owned_rules() {
  rules=$(ip -4 -j rule list) || { log "failed to list IPv4 rules"; return 1; }
  printf '%s\n' "$rules" | jq -r --argjson priority "$PRIORITY" --arg protocol "$RULE_PROTOCOL" '
    .[] | select(.priority == $priority and .protocol == $protocol and
                 .table == "main" and .src == "all" and .dst != null) |
    .dst + "/" + (.dstlen | tostring)
  ' || { log "failed to parse IPv4 rules"; return 1; }
}

main_routes() {
  ip -4 -j route show table main || { log "failed to list main-table routes"; return 1; }
}

# Owned peer routes as "cidr gateway dev" lines.
owned_routes() {
  routes=$(main_routes) || return 1
  printf '%s\n' "$routes" | jq -r --arg protocol "$RULE_PROTOCOL" '
    .[] | select(.protocol == $protocol and .gateway != null) |
    "\(.dst) \(.gateway) \(.dev)"
  ' || { log "failed to parse main-table routes"; return 1; }
}

# The owned pod-traffic rule as "cidr target" lines (normally zero or one).
owned_pod_rules() {
  rules=$(ip -4 -j rule list) || { log "failed to list IPv4 rules"; return 1; }
  printf '%s\n' "$rules" | jq -r --argjson priority "$POD_RULE_PRIORITY" --arg protocol "$RULE_PROTOCOL" '
    .[] | select(.priority == $priority and .protocol == $protocol and .goto != null) |
    "\(.src)/\(.srclen) \(.goto)"
  ' || { log "failed to parse IPv4 rules"; return 1; }
}

# Pod-sourced traffic jumps past Tailscale's fwmark rules (5210-5250) to the
# given target: the LAN pins on a local node, table 52 on a remote one. Cilium
# carries the pod's identity in the upper mark bits, and an identity whose low
# byte is 0x08 sets Tailscale's bypass mark (0x80000/0xff0000), which would
# otherwise send that pod's traffic to main instead of table 52. A goto whose
# target rule is missing is skipped by the kernel, which leaves routing as it
# would be without this rule.
#
# Obsolete rules go first: the kernel rejects a second rule with the same
# priority and source even when only the goto target differs.
reconcile_pod_rule() {
  current=$(owned_pod_rules) || return 1
  if [ -n "$current" ]; then
    while IFS=' ' read -r cidr target; do
      if [ "$cidr $target" != "$1" ]; then
        if ! ip -4 rule del from "$cidr" goto "$target" priority "$POD_RULE_PRIORITY" protocol "$RULE_PROTOCOL"; then
          log "failed to delete obsolete pod-traffic rule from $cidr goto $target"
          return 1
        fi
        log "deleted obsolete pod-traffic rule from $cidr goto $target"
      fi
    done <<EOF
$current
EOF
  fi
  if [ -n "$1" ] && ! contains "$current" "$1"; then
    cidr=${1% *}
    target=${1#* }
    if ! ip -4 rule add from "$cidr" goto "$target" priority "$POD_RULE_PRIORITY" protocol "$RULE_PROTOCOL"; then
      log "failed to add pod-traffic rule for $cidr"
      return 1
    fi
    log "added pod-traffic rule from $cidr goto $target"
  fi
}

contains() {
  printf '%s\n' "$1" | grep -Fxq -- "$2"
}

# Desired peer routes as "cidr gateway dev" lines. Every peer must have a pod
# CIDR inside the pod network and exactly one InternalIP inside the LAN, which
# must be reachable on-link through a single connected LAN route.
desired_routes() {
  routes=$(main_routes) || return 1
  if ! dev=$(printf '%s\n' "$routes" | jq -er --arg lan "$LANCIDR" '
    [.[] | select(.dst == $lan and .scope == "link" and .gateway == null) | .dev] |
    unique | if length == 1 then .[0] else error("no single connected LAN route") end
  '); then
    log "no single connected route for $LANCIDR in main"
    return 1
  fi
  # No -e: a lone local node has no peers and correctly yields no routes.
  printf '%s\n' "$1" | jq -r --arg node "$NODE_NAME" --arg lan "$LANCIDR" \
    --arg pods "$PODCIDR" --arg dev "$dev" '
    def ip2int: split(".") | map(tonumber) |
      if length == 4 and all(.[]; . >= 0 and . <= 255) then .[0] * 16777216 + .[1] * 65536 + .[2] * 256 + .[3]
      else error("invalid IPv4 address") end;
    def net: split("/") | {base: (.[0] | ip2int), bits: (.[1] | tonumber)} |
      if .bits >= 0 and .bits <= 32 then . else error("invalid prefix") end;
    # Floor division instead of %, which truncates to 32 bits in some jq builds.
    def floor_to(bits): (pow(2; 32 - bits)) as $size | (. / $size | floor) * $size;
    def aligned: (net) as $n | ($n.base | floor_to($n.bits)) == $n.base;
    def within($outer): (net) as $n | ($outer | net) as $o |
      $n.bits >= $o.bits and ($n.base | floor_to($o.bits)) == $o.base;
    def address_within($outer): (. + "/32") | within($outer);
    [.items[] | select(.metadata.name != $node)] |
    map({cidr: .spec.podCIDR,
         ips: [.status.addresses[]? | select(.type == "InternalIP") | .address |
               select(test("^[0-9.]+$") and address_within($lan))]}) |
    if all(.[]; (.cidr | test("^[0-9.]+/[0-9]+$") and aligned and within($pods)) and
                (.ips | length == 1))
    then .[] | "\(.cidr) \(.ips[0]) \($dev)"
    else error("peer without a valid pod CIDR or LAN InternalIP") end
  ' || { log "peer pod CIDR or LAN InternalIP failed validation"; return 1; }
}

# Install missing or changed peer routes. A route to the same destination from
# another owner (Cilium, an operator) is never replaced; the rule
# still steers to main, where that route serves.
add_routes() {
  [ -n "$1" ] || return 0
  routes=$(main_routes) || return 1
  while IFS=' ' read -r cidr gateway dev; do
    existing=$(printf '%s\n' "$routes" | jq -r --arg dst "$cidr" '
      .[] | select(.dst == $dst) | "\(.protocol) \(.gateway // "-") \(.dev)"
    ') || { log "failed to parse main-table routes"; return 1; }
    if [ -z "$existing" ]; then
      if ! ip -4 route add "$cidr" via "$gateway" dev "$dev" proto "$RULE_PROTOCOL"; then
        log "failed to add route for $cidr via $gateway; preserving existing state"
        return 1
      fi
      log "added route for $cidr via $gateway dev $dev"
    elif printf '%s\n' "$existing" | grep -vq "^$RULE_PROTOCOL "; then
      log "leaving foreign route for $cidr in place: $(printf '%s' "$existing" | tr '\n' ';')"
    elif [ "$existing" != "$RULE_PROTOCOL $gateway $dev" ]; then
      if ! ip -4 route replace "$cidr" via "$gateway" dev "$dev" proto "$RULE_PROTOCOL"; then
        log "failed to update route for $cidr via $gateway; preserving existing state"
        return 1
      fi
      log "updated route for $cidr via $gateway dev $dev"
    fi
  done <<EOF
$1
EOF
}

# Remove owned routes whose destination is no longer desired.
prune_routes() {
  current=$(owned_routes) || return 1
  [ -n "$current" ] || return 0
  keep=$(printf '%s\n' "$1" | cut -d' ' -f1)
  while IFS=' ' read -r cidr gateway dev; do
    if ! contains "$keep" "$cidr"; then
      if ! ip -4 route del "$cidr" via "$gateway" dev "$dev" proto "$RULE_PROTOCOL"; then
        log "failed to delete obsolete route for $cidr"
        return 1
      fi
      log "deleted obsolete route for $cidr"
    fi
  done <<EOF
$current
EOF
}

reconcile() {
  [ "$ENABLED" = "true" ] || printf 'false\n' >"$LOCAL_STATE"
  routes_desired=''
  desired=''
  pod_rule=''
  if [ "$ENABLED" = "true" ]; then
    # Finish discovery and validation before changing any host state. Missing
    # CIDRs are treated as incomplete discovery rather than removed peers.
    if ! nodes=$(kubectl get nodes -l "$SELECTOR" -o json 2>&1); then
      log "node discovery failed: $nodes"
      return 1
    fi
    # No -e: false (a remote node) is a valid answer.
    if ! local_node=$(printf '%s\n' "$nodes" | jq -r --arg node "$NODE_NAME" '
      any(.items[]; .metadata.name == $node)
    ') || { [ "$local_node" != "true" ] && [ "$local_node" != "false" ]; }; then
      log "failed to parse node discovery; preserving existing state"
      return 1
    fi
    printf '%s\n' "$local_node" >"$LOCAL_STATE"
    if [ "$local_node" = "true" ]; then
      if ! desired=$(printf '%s\n' "$nodes" | jq -er --arg node "$NODE_NAME" --arg lan "$LANCIDR" '
        if all(.items[]; (.spec.podCIDR // "") != "") then
          ([$lan] + [.items[] | select(.metadata.name != $node) | .spec.podCIDR]) | unique | .[]
        else error("local node has no podCIDR") end
      '); then
        log "invalid or incomplete node discovery; preserving existing state"
        return 1
      fi
      if [ "$PEER_ROUTES" = "true" ]; then
        routes_desired=$(desired_routes "$nodes") || {
          log "preserving existing state"
          return 1
        }
      fi
      pod_rule="$PODCIDR $PRIORITY"
    else
      # A remote node has no local peer to pin; its pod traffic jumps
      # straight to Tailscale's table-52 rule.
      pod_rule="$PODCIDR $TAILSCALE_TABLE_PRIORITY"
    fi
  fi

  # Routes go in before the rules that steer to them, and come out after.
  add_routes "$routes_desired" || return 1

  current=$(owned_rules) || return 1
  if [ -n "$desired" ]; then
    while IFS= read -r cidr; do
      if ! contains "$current" "$cidr"; then
        if ! ip -4 rule add to "$cidr" table main priority "$PRIORITY" protocol "$RULE_PROTOCOL"; then
          log "failed to add rule for $cidr; preserving existing rules"
          return 1
        fi
        log "added rule for $cidr"
      fi
    done <<EOF
$desired
EOF
  fi

  # After the pins, so a local node's goto target exists when it is added;
  # before their removal, so disabling drops the goto first.
  reconcile_pod_rule "$pod_rule" || return 1

  # Refresh after additions. Delete by the full owned rule identity, never by
  # priority alone; unrelated rules at this priority must survive.
  current=$(owned_rules) || return 1
  if [ -n "$current" ]; then
    while IFS= read -r cidr; do
      if ! contains "$desired" "$cidr"; then
        if ! ip -4 rule del to "$cidr" table main priority "$PRIORITY" protocol "$RULE_PROTOCOL"; then
          log "failed to delete obsolete rule for $cidr"
          return 1
        fi
        log "deleted obsolete rule for $cidr"
      fi
    done <<EOF
$current
EOF
  fi

  prune_routes "$routes_desired"
}

# The device that carries the connected LAN route, or nothing while the link
# is down and the route is gone.
lan_device() {
  routes=$(main_routes) || return 1
  printf '%s\n' "$routes" | jq -r --arg lan "$LANCIDR" '
    [.[] | select(.dst == $lan and .scope == "link" and .gateway == null) | .dev] |
    unique | if length == 1 then .[0] else empty end
  '
}

# One "node <name> <InternalIPs> <podCIDR>" line per node in a `kubectl get
# nodes` JSON list, the same format as the node watch below prints.
node_lines() {
  printf '%s\n' "$1" | jq -r '.items[] | "node \(.metadata.name) " +
    ([.status.addresses[]? | select(.type == "InternalIP") | .address] | join(" ")) +
    " \(.spec.podCIDR // "")"' 2>/dev/null
}

# Wait up to $1 seconds, reading event lines from fd 3. Return early when:
#   - device $2 comes up or gains an address (`ip -o monitor link address`):
#     a link bounce deletes the routes through it;
#   - a node line from the watch differs from the known lines in $3: a peer's
#     new address or pod CIDR leaves this node's route to it stale.
# Every other line is skipped: pods add and remove interfaces all the time,
# and node heartbeats repeat lines already known.
wait_for_change() {
  deadline=$(( $(date +%s) + $1 ))
  while :; do
    left=$(( deadline - $(date +%s) ))
    [ "$left" -gt 0 ] || return 0
    IFS= read -r -t "$left" line <&3 || return 0
    case $line in
      "node "*)
        contains "$3" "$line" && continue
        log "node change: ${line#node }; reconciling"
        ;;
      *)
        [ -n "$2" ] || continue
        printf '%s\n' "$line" | grep -Eq "^[0-9]+: $2[:@ ].*(state UP| inet )" || continue
        log "LAN link event on $2; reconciling"
        ;;
    esac
    # DHCP, the kernel and the kubelet settle in a burst after the event.
    sleep "$SETTLE"
    return 0
  done
}

# This node's addresses inside the LAN as a JSON array, read from the host:
# the Tailscale route loop must work while the API is down. A control-plane
# node holding the API virtual IP has it here next to its DHCP address.
own_lan_ips() {
  dev=$(lan_device) || return 1
  [ -n "$dev" ] || return 1
  addrs=$(ip -4 -j addr show dev "$dev") || return 1
  printf '%s\n' "$addrs" | jq -ec --arg lan "$LANCIDR" '
    def ip2int: split(".") | map(tonumber) | .[0] * 16777216 + .[1] * 65536 + .[2] * 256 + .[3];
    ($lan | split("/")) as $l | ($l[0] | ip2int) as $base | (pow(2; 32 - ($l[1] | tonumber))) as $size |
    [.[].addr_info[]? | select(.family == "inet") | .local |
     select((ip2int / $size | floor) * $size == $base)] | unique |
    if length > 0 then . else error("no LAN address") end
  ' 2>/dev/null
}

# The routes to advertise: this node's pod CIDR ($2), then a /32 for each of
# its LAN addresses ($3, a JSON array, or null on a remote node, whose LAN
# routes are left alone), then every other current route. Any other route
# inside the pod network is a stale pod CIDR and goes.
desired_ts_routes() {
  printf '%s\n' "$1" | jq -c --arg lan "$LANCIDR" --arg pods "$PODCIDR" \
      --arg pod "$2" --argjson ips "$3" '
    def ip2int: split(".") | map(tonumber) | .[0] * 16777216 + .[1] * 65536 + .[2] * 256 + .[3];
    def net: split("/") | {base: (.[0] | ip2int), size: pow(2; 32 - (.[1] | tonumber))};
    def within($outer): ($outer | net) as $o | (net.base / $o.size | floor) * $o.size == $o.base;
    def lan_host: endswith("/32") and within($lan);
    [(.AdvertiseRoutes // [])[] |
     select((within($pods) | not) and (($ips == null) or (lan_host | not)))] as $keep |
    [$pod] + [($ips // [])[] + "/32"] + $keep
  '
}

# Record this node's pod CIDR for the Tailscale route loop, once it is a
# valid range inside the pod network. A failed lookup keeps the last one.
record_pod_cidr() {
  [ "$TS_NODE_ROUTE" = "true" ] || return 0
  cidr=$(kubectl get node "$NODE_NAME" -o jsonpath='{.spec.podCIDR}' 2>/dev/null) || return 1
  printf '%s\n' "$cidr" | jq -Rre --arg pods "$PODCIDR" '
    def ip2int: split(".") | map(tonumber) | .[0] * 16777216 + .[1] * 65536 + .[2] * 256 + .[3];
    def net: split("/") | {base: (.[0] | ip2int), size: pow(2; 32 - (.[1] | tonumber))};
    select(test("^[0-9]+[.][0-9]+[.][0-9]+[.][0-9]+/[0-9]+$")) |
    select(($pods | net) as $o | (net.base / $o.size | floor) * $o.size == $o.base)
  ' >/dev/null 2>&1 || { log "tailscale route: invalid pod CIDR '$cidr'"; return 1; }
  [ "$(cat "$POD_CIDR_STATE" 2>/dev/null)" = "$cidr" ] || printf '%s\n' "$cidr" >"$POD_CIDR_STATE"
}

# On a local node, publish its current tailnet address as a CiliumCIDRGroup
# labelled for the home-node-tailnet peer. A home node's own traffic to a pod
# on a remote node arrives from this address, which is not its InternalIP, so
# policies admit it by this group. The Node owns the group, so it goes when
# the node does.
publish_tailnet_group() {
  [ "$TS_NODE_ROUTE" = "true" ] || return 0
  [ "$(cat "$LOCAL_STATE" 2>/dev/null)" = "true" ] || return 0
  status=$(ts_api http://local-tailscaled.sock/localapi/v0/status) || {
    log "tailnet group: cannot read tailscale status"
    return 1
  }
  tailnet_ip=$(printf '%s\n' "$status" | jq -er '
    [.Self.TailscaleIPs[]? | select(test("^100[.]"))] |
    if length == 1 then .[0] else error("not exactly one tailnet IPv4") end
  ' 2>/dev/null) || { log "tailnet group: no single tailnet IPv4"; return 1; }
  uid=$(kubectl get node "$NODE_NAME" -o jsonpath='{.metadata.uid}' 2>/dev/null) &&
    [ -n "$uid" ] || { log "tailnet group: cannot read the Node"; return 1; }
  cat <<EOF | kubectl apply --server-side --field-manager=subnet-route-steering -f - >/dev/null || {
apiVersion: cilium.io/v2
kind: CiliumCIDRGroup
metadata:
  name: home-node-tailnet-$NODE_NAME
  labels:
    homelab.io/cidr-group: home-node-tailnet
  ownerReferences:
    - apiVersion: v1
      kind: Node
      name: $NODE_NAME
      uid: $uid
spec:
  externalCIDRs:
    - $tailnet_ip/32
EOF
    log "tailnet group: failed to publish $tailnet_ip"
    return 1
  }
}

ts_api() {
  curl -sSf --max-time 5 --unix-socket "$TS_SOCKET" "$@"
}

# Keep this node's current LAN address advertised over Tailscale, so remote
# nodes reach it (and the apiserver behind the kubernetes Service) across a
# new DHCP lease. Local nodes only; remote nodes' routes are left alone.
# Keep this node's pod CIDR, and on a local node its LAN addresses, advertised
# over Tailscale. TS_EXTRA_ARGS advertises nothing, so a Tailscale restart
# clears the routes and this puts them back within one interval. Nothing is
# touched until the main loop has recorded the node's locality and pod CIDR.
reconcile_ts_route() {
  pod_cidr=$(cat "$POD_CIDR_STATE" 2>/dev/null) && [ -n "$pod_cidr" ] || return 0
  case $(cat "$LOCAL_STATE" 2>/dev/null) in
    true)
      lan_ips=$(own_lan_ips) || { log "tailscale route: no LAN address yet"; return 1; }
      ;;
    false) lan_ips=null ;;
    *) return 0 ;;
  esac
  prefs=$(ts_api http://local-tailscaled.sock/localapi/v0/prefs) || {
    log "tailscale route: cannot read prefs"
    return 1
  }
  desired=$(desired_ts_routes "$prefs" "$pod_cidr" "$lan_ips") || return 1
  current=$(printf '%s\n' "$prefs" | jq -c '.AdvertiseRoutes // []') || return 1
  [ "$desired" = "$current" ] && return 0
  if ! ts_api -o /dev/null -X PATCH -H 'Content-Type: application/json' \
      -d "{\"AdvertiseRoutesSet\":true,\"AdvertiseRoutes\":$desired}" \
      http://local-tailscaled.sock/localapi/v0/prefs; then
    log "tailscale route: failed to advertise $desired"
    return 1
  fi
  log "tailscale route: advertising $desired (was $current)"
}

log "enabled=$ENABLED peerRoutes=$PEER_ROUTES node=$NODE_NAME selector='$SELECTOR' priority=$PRIORITY podRulePriority=$POD_RULE_PRIORITY tailscaleTablePriority=$TAILSCALE_TABLE_PRIORITY interval=${INTERVAL}s retry=${RETRY}s protocol=$RULE_PROTOCOL"
# A Tailscale restart re-runs `tailscale up`, which resets the routes to
# TS_EXTRA_ARGS (the pod /24 only); this loop adds the /32 back within a tick.
if [ "$TS_NODE_ROUTE" = "true" ]; then
  while :; do
    reconcile_ts_route
    sleep "$TS_ROUTE_INTERVAL"
  done &
fi
events=$(mktemp -u)
mkfifo "$events"
ip -o -4 monitor link address >"$events" &
monitor=$!
# The API server ends watches after a while, so the watch restarts; each start
# relists every node, and the known lines absorb the repeats.
while :; do
  kubectl get nodes -l "$SELECTOR" --watch -o jsonpath='{"node "}{.metadata.name}{" "}{.status.addresses[?(@.type=="InternalIP")].address}{" "}{.spec.podCIDR}{"\n"}' 2>/dev/null
  sleep "$RETRY"
done >"$events" &
exec 3<"$events"
rm -f "$events"
device=''
nodes=''
while true; do
  wait=$INTERVAL
  if ! reconcile; then
    wait=$RETRY
    log "reconciliation failed; retrying in ${RETRY}s"
  fi
  record_pod_cidr
  publish_tailnet_group
  known=$(node_lines "$nodes")
  # Keep the last known device while the link is down, to recognize its return.
  current=$(lan_device) && [ -n "$current" ] && device=$current
  kill -0 "$monitor" 2>/dev/null || { log "ip monitor exited"; exit 1; }
  wait_for_change "$wait" "$device" "$known"
done
