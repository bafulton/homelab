# Workstation access and recovery

Run from `opentofu/` with Python 3, OpenTofu and, for cluster access, kubectl.
The workspace name must match the module directory and Terraform object.
Load provider credentials separately. Keep backups, saved plans and command
output off Git, CI and chat. Use private directories on encrypted storage.

```bash
./workspace oci-forwarder --validate
./workspace "$name" --cluster "$context" -- state list
./workspace "$name" --cluster "$context" -- output -raw public_ip
./workspace "$name" --offline "$recovery" -- state list
```

Validation skips backend initialization. The other modes generate a backend
in a fresh directory, select the default workspace and check the initialized
backend before running the command. Cluster mode uses an explicit context in
`~/.kube/config` (override with `--kubeconfig FILE`), namespace `opentofu`
and Secret `tfstate-default-<name>`. Offline mode uses `DIR/<name>.tfstate`
outside the repo. A new directory starts empty. It needs no cluster, but
provider installation and refresh can still need network access.

Use absolute paths for file arguments. The temporary directory disappears
after each command. Supply inputs via environment or explicit variable files.
Use the existing local workflow for Cloudflare until its sibling state lookup
is replaced. If a failed write leaves emergency state, secure the reported
directory and compare lineage and serial before retrying.

## Freeze and back up

1. Stop workstation applies and close active planner PRs. For an existing
   controller workspace, set `spec.suspend: true` and `spec.approvePlan: ""`
   in the wrapper chart's workspace entry in Git. Wait for Argo CD to sync.
   Check the live spec, runner pods and Leases. Wait for active runs to finish.
   Never clear a lock without identifying its owner.
2. Set `name` and `context` explicitly. Create a **new** private recovery
   directory on independent encrypted storage. For a cluster-managed workspace
   export a copy as below. For first adoption copy the frozen module's
   `terraform.tfstate` to the same destination instead.

   ```bash
   umask 077
   backup="$recovery/$name.tfstate"
   mkdir -m 700 "$recovery" &&
     ./workspace "$name" --cluster "$context" -- state pull > "$backup" &&
     jq -e '.lineage and (.serial != null) and (.resources | length > 0)' "$backup" &&
     ./workspace "$name" --offline "$recovery" -- state list
   ```

3. Check addresses and IDs against the expected inventory. Record the Git
   revision, lineage, serial and timestamp. Keep an immutable encrypted copy
   separate from the working directory and the cluster. Refresh it after
   changes. Stop on an empty export, missing resource or unexpected lineage.

## Restore from etcd

1. Follow [Talos snapshot recovery](../talos/README.md#restore-etcd-from-a-snapshot).
   Restoring etcd can immediately restart old controllers with auto-approval.
   Fence provider writes before bringing the cluster up, for example by
   blocking runner egress to provider APIs. Keep workstation writes frozen.
2. Apply the freeze above. Verify Argo CD has reconciled the suspended spec
   before lifting the fence. Inventory the restored Secrets and pending plans.
   Discard stale approvals. Check any restored Lease against actual runners.
3. Export the restored state to a separate directory. Compare it with the
   independent backup and provider inventory. For the same lineage prefer
   the latest verified serial. Reconcile changes since the snapshot by
   importing missing objects or recovering a newer verified state. Investigate
   conflicts before writing. Never force a push or apply a pre-restore plan.
4. Follow the handoff below for each workspace with a verified state.

## Rebuild without etcd

1. Keep the previous cluster fenced. Bootstrap Talos and Argo CD with existing
   tailnet policy. Before enabling Argo CD reconciliation, ensure Git declares
   all workspaces suspended with manual approval. Recreate runner credentials
   and verify the intended kubeconfig context. A new cluster has no state.
2. Work on a copy of the independent backup. If unavailable, inventory
   surviving objects and import by provider ID into a fresh private directory
   with `./workspace "$name" --offline "$recovery" -- import ADDRESS ID`.
   Recover non-importable secrets separately. Stop if ownership is unclear.
3. Review an offline plan against the live provider. Resolve any changes
   before handoff. Restore producers before consumers, including the edge
   forwarder before Cloudflare. Check published outputs before proceeding.

## Handoff and rollback

Keep the controller suspended or absent throughout state transfer. For an
absent Secret, confirm the destination is correct and use the verified backup
to seed it. For an existing Secret skip seeding. If it needs a newer backup
use ordinary `state push` only after comparing and backing up both versions.

```bash
./workspace "$name" --cluster "$context" --seed -- state push "$backup"
./workspace "$name" --cluster "$context" -- state list
```

Pull a separate copy and verify lineage, serial, addresses, IDs and outputs.
Resume with manual approval and trigger a fresh controller plan at the
expected Git revision. Require zero changes, including no replacements.
Verify dependent outputs and health before enabling automatic approval.
Retire the working local state only then. Keep the independent backup.

To roll back, suspend again, wait for runners to exit and capture the latest
cluster state. Reconcile any partial writes against provider inventory.
Use that verified copy offline as the sole writer until a new handoff.
Reverting Git alone cannot reverse provider changes.
