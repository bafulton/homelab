#!/bin/sh
set -eu

grace=${GRACE_SECONDS:-300}
case "$grace" in
  ''|*[!0-9]*) echo "GRACE_SECONDS must be a nonnegative integer" >&2; exit 1 ;;
esac

# A node whose kubelet has stopped reporting (Ready=Unknown) for longer than
# the grace period gets the out-of-service taint, so Kubernetes force-deletes
# its pods - StatefulSet pods included - and detaches its volumes. Cordoned
# nodes are planned maintenance (tuppr and safe-reboot-node.sh cordon and
# drain first) and are left alone. The control plane is skipped: if it is
# unreachable, so is the API this runs against.
#
# The annotation marks taints this job added, so it only ever removes its own.
# Each patch carries the node's resourceVersion: a kubelet that reports back
# after the snapshot changes it, and the patch then fails instead of tainting
# a node that just came back.
#
# EXCLUDE_NODES (space-separated names) are never tainted: nodes whose pods
# are pinned to them, where force-deleting the pods only stops their work.
key=node.kubernetes.io/out-of-service
marker=homelab.io/out-of-service-since

actions=$(kubectl get nodes -o json | jq -r --argjson grace "$grace" \
    --arg key "$key" --arg marker "$marker" --arg exclude "${EXCLUDE_NODES:-}" '
  now as $now
  | ($exclude | split(" ") | map(select(. != ""))) as $excluded
  | .items[]
  | select(.metadata.labels["node-role.kubernetes.io/control-plane"] == null)
  | (.status.conditions // [] | map(select(.type == "Ready")) | first) as $ready
  | ([.spec.taints[]? | select(.key == $key)] | length > 0) as $tainted
  | (.metadata.annotations[$marker] != null) as $ours
  | (.metadata.name as $name | $excluded | index($name) != null) as $skip
  | if $ready.status == "Unknown" and (.spec.unschedulable | not) and ($tainted | not) and ($skip | not)
        and ($now - ($ready.lastTransitionTime | fromdateiso8601)) >= $grace then
      ["taint", .metadata.name, ({
        metadata: {resourceVersion: .metadata.resourceVersion,
                   annotations: {($marker): $ready.lastTransitionTime}},
        spec: {taints: ((.spec.taints // []) + [{key: $key, value: "nodeshutdown", effect: "NoExecute"}])}
      } | tojson)]
    elif $ready.status == "True" and $ours then
      ["untaint", .metadata.name, ({
        metadata: {resourceVersion: .metadata.resourceVersion,
                   annotations: {($marker): null}},
        spec: {taints: [.spec.taints[]? | select(.key != $key)]}
      } | tojson)]
    else empty end
  | @tsv
')

[ -n "$actions" ] || { echo "All worker nodes reachable or already handled"; exit 0; }

printf '%s\n' "$actions" | while IFS="$(printf '\t')" read -r action name patch; do
  if kubectl patch node "$name" --type=merge -p "$patch" >/dev/null; then
    case "$action" in
      taint) echo "Node $name unreachable for over ${grace}s: marked out of service" ;;
      untaint) echo "Node $name is Ready again: removed out-of-service taint" ;;
    esac
  else
    echo "Skipping $name: node changed since snapshot"
  fi
done
