#!/bin/sh
# Hands the Slurm node to and from a Talos upgrade.
#
#   pre:  record why, cordon the node, and wait until the slurm-operator has
#         drained its Slurm node (no new jobs start; running ones carry on).
#         The plan's health check then holds the upgrade until those jobs
#         finish.
#   post: uncordon the node and clear the reason. The operator undrains the
#         Slurm node.
#
# Environment: NODE, SLURM_NAMESPACE, NODESET, REASON (pre only),
# POLL_SECONDS (default 10).
set -eu

reason_key=nodeset.slinky.slurm.net/node-cordon-reason

nodeset_status() {
  kubectl -n "$SLURM_NAMESPACE" get nodeset "$NODESET" -o json | jq -c '{
    ready: (.status.readyReplicas // 0),
    allocated: (.status.slurmAllocated // 0),
    drain: (.status.slurmDrain // 0)
  }'
}

case "${1:-}" in
  pre)
    kubectl annotate node "$NODE" "$reason_key=$REASON" --overwrite
    kubectl cordon "$NODE"
    # The drain is in place once Slurm reports it, or when no worker pod is
    # ready to run jobs at all (scaled to zero, or still pending).
    while :; do
      status=$(nodeset_status)
      if echo "$status" | jq -e '.drain > 0 or .ready == 0' >/dev/null; then
        echo "Slurm node drained for the upgrade: $status"
        exit 0
      fi
      echo "Waiting for the operator to drain the Slurm node: $status"
      sleep "${POLL_SECONDS:-10}"
    done
    ;;
  post)
    kubectl uncordon "$NODE"
    kubectl annotate node "$NODE" "$reason_key-"
    echo "Returned $NODE to service: $(nodeset_status)"
    ;;
  *)
    echo "usage: $0 pre|post" >&2
    exit 2
    ;;
esac
