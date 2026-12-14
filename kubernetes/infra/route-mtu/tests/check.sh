#!/usr/bin/env bash
# Run from the repository root using Helm, jq and mikefarah/yq v4.
set -euo pipefail
chart=kubernetes/infra/route-mtu
helm lint "$chart"
helm template route-mtu "$chart" --include-crds >/dev/null

network=$(yq -o=json 'select(.kind == "KubeNetworkConfig")' talos/patches/all.yaml)
yq -o=json '.' "$chart/values.yaml" | jq -e --argjson net "$network" '
  (.destinations | sort) == (($net.podSubnets + $net.serviceSubnets) | sort) and
  .mtu == 1280
' >/dev/null || { echo "Check route MTUs and CIDRs against Talos and Tailscale" >&2; exit 1; }

if helm template route-mtu "$chart" --include-crds --set enabled=true --set image.digest=bad >/dev/null 2>&1; then
  echo "Accepted an unpinned installer image" >&2
  exit 1
fi
digest="sha256:$(printf '%064d' 0)"
helm template route-mtu "$chart" --include-crds --set enabled=true --set image.digest="$digest" |
  yq -o=json '.' | jq -es --arg digest "$digest" '
    length == 2 and
    .[0].kind == "MutatingAdmissionPolicy" and
    .[1].kind == "MutatingAdmissionPolicyBinding" and
    .[0].metadata.name == .[1].spec.policyName and
    (.[0].spec.mutations[0].jsonPatch.expression | contains($digest))
  ' >/dev/null
