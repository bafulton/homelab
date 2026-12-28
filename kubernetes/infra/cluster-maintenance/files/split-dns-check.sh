# The generator and this check share the same ordered Service-to-name map.
set -eu
services=$(kubectl get services -A -o json)
expected=$(printf '%s\n' "$services" | jq -ec --argjson targets "$TARGETS" '
  .items as $services |
  [ $targets[] as $t |
    [$services[] | select(.metadata.namespace == $t.namespace and
      .metadata.name == $t.service and .spec.loadBalancerClass == "tailscale" and
      .metadata.annotations["tailscale.com/tags"] == $t.tag) |
      .status.loadBalancer.ingress[]?.ip | strings |
      select(test("^100[.](6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])[.][0-9]+[.][0-9]+$"))] |
    if length != 1 then error("Check identity, tag and tailnet address of " + $t.service)
    else {names: $t.names, ip: .[0]} end
  ] |
  if length == 0 or (map(.ip) | unique | length) != length then error("Missing or shared proxy addresses") end |
  [ .[] | .ip as $ip | .names[] | [., $ip] ] |
  if (map(.[0]) | unique | length) != length then error("Duplicate target name") end | sort')

check_zone() {
  config=$(kubectl -n "$1" get configmap "$2" -o json)
  zone=$(printf '%s\n' "$config" | jq -er --arg key "$3" '.data[$key]')
  # The generated zone uses owner, TTL, IN, A, address. Compare sorted
  # lists so missing, duplicate and unexpected records all fail.
  printf '%s\n' "$zone" | awk '
    { sub(/;.*/, "") }
    toupper($4) == "A" && toupper($3) == "IN" { print $1, $5; next }
    toupper($2) == "A" || toupper($3) == "A" { print "unexpected-format", $0 }
  ' | jq -Re -s --argjson want "$expected" '
    split("\n") | map(select(length > 0) | split(" ")) | sort |
    if . == $want then "Verified \(length) split DNS records"
    else error("Expected \($want), found \(.)") end'
}
