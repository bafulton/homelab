#!/usr/bin/env bash
# Run from the repository root using Helm, jq and mikefarah/yq v4.
set -euo pipefail
chart=kubernetes/infra/route-mtu
helm lint "$chart"

network=$(yq -o=json 'select(.kind == "KubeNetworkConfig")' talos/patches/all.yaml)
routes=$(yq -o=json '.routes' "$chart/values.yaml")
# Both cluster ranges must fit Tailscale. Other prefixes may have different MTUs.
jq -e --argjson net "$network" '
  (length == (unique_by(.cidr) | length)) and
  all(.[]; (.cidr | type == "string") and
      (.mtu | type == "number" and . == floor and . >= 1280 and . <= 65535)) and
  ([$net.podSubnets[], $net.serviceSubnets[]] -
    [.[] | select(.mtu == 1280) | .cidr] | length == 0)
' <<<"$routes" >/dev/null || { echo "Check route MTUs and CIDRs against Talos and Tailscale" >&2; exit 1; }

# A tag without a digest, or a malformed digest, must not render.
for unpinned in 1.1.0 "1.1.0@sha256:bad"; do
  if helm template route-mtu "$chart" --include-crds --set image.tag="$unpinned" >/dev/null 2>&1; then
    echo "Accepted an unpinned installer image: $unpinned" >&2
    exit 1
  fi
done
tag=$(yq -r '.image.tag // ""' "$chart/values.yaml")
# Keep the active render covered even when the policy is disabled for rollback.
tag=${tag:-0.0.0@sha256:$(printf '%064d' 0)}
check_render() {
  local expected=$1
  shift
  helm template route-mtu "$chart" --include-crds --set image.tag="$tag" "$@" |
    yq -o=json '.' | jq -es --arg tag "$tag" --argjson expected "$expected" '
      .[0].spec.mutations[0].jsonPatch.expression as $patch |
      ($patch | capture("command: (?<args>.*),") | .args | fromjson) as $cmd |
      length == 2 and
      .[0].kind == "MutatingAdmissionPolicy" and
      .[1].kind == "MutatingAdmissionPolicyBinding" and
      .[0].metadata.name == .[1].spec.policyName and
      ($patch | contains($tag)) and
      $cmd[:2] == ["/route-mtu", "install"] and
      ($cmd[2] | fromjson) == {type:"route-mtu", routes:$expected}
    ' >/dev/null
}
check_render "$routes"
mixed='[{"cidr":"10.244.0.0/16","mtu":1280},{"cidr":"192.0.2.0/24","mtu":1380}]'
check_render "$mixed" --set-json "routes=$mixed"
