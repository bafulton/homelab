#!/usr/bin/env bash
# Run helm dependency update in this directory first. Requires yq v4.
set -euo pipefail
cd "$(dirname "$0")"

render() {
  helm template opentofu . --namespace opentofu --include-crds "$@"
}
planner() {
  yq 'select(.kind == "ConfigMap" and .metadata.name == "branch-planner") | .data.resources | from_yaml' -o=json -I=0
}

default=$(render -f - <<< 'workspaces: []')
[[ $(planner <<< "$default") == '[]' ]]
[[ $(yq 'select(.kind == "ExternalSecret" and (.spec.target.name | test("planner-token$"))) | .spec.target.name' <<< "$default") == homelab-planner-token ]]
mixed=$(render -f - <<'YAML'
workspaces:
  - {name: tailscale, path: ./opentofu/tailscale}
  - {name: pocket-id, path: ./opentofu/pocket-id, publicPlan: false}
  - {name: example, path: ./opentofu/example, publicPlan: true}
YAML
)
[[ $(planner <<< "$mixed") == '[{"name":"example","namespace":"opentofu"}]' ]]
[[ $(yq 'select(.kind == "Terraform") | .spec.storeReadablePlan' <<< "$mixed") == $'none\nnone\nnone' ]]

[[ $(yq 'select(.kind == "Terraform") | .spec.upgradeOnInit' <<< "$mixed") == $'false\nfalse\nfalse' ]]

for entry in 'name: tailscale, publicPlan: true' 'name: example, publicPlan: "false"' 'name: "", publicPlan: true'; do
  if render -f - <<< "workspaces: [{path: ./opentofu/example, $entry}]" >/dev/null 2>&1; then
    echo "Unexpectedly accepted $entry" >&2
    exit 1
  fi
done
