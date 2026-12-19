# local-storage

A reusable Helm chart for creating static hostPath PVs/PVCs with optional VolSync backups. Parallel to `longhorn-storage` — use this for large or performance-sensitive volumes that don't benefit from Longhorn replication (e.g., TB-scale media libraries pinned to a single node).

## When to Use This vs. longhorn-storage

| | `longhorn-storage` | `local-storage` |
|--|---|---|
| **Replication** | Yes (across nodes) | No (single node) |
| **Volume mobility** | Yes | No (pinned to node) |
| **Best for** | Config volumes, small data | TB+ media, node-pinned drives |
| **Backups** | Longhorn RecurringJobs → Garage | VolSync restic → Garage |

If your volume is already pinned to a node via `nodeSelector` and is too large for Longhorn to rebuild (>~100GB on slow drives), use `local-storage`.

## Usage

Add as a dependency in your `Chart.yaml`:

```yaml
dependencies:
  - name: local-storage
    version: 1.0.0
    repository: file://../../../charts/local-storage
```

Configure in your `values.yaml`:

```yaml
local-storage:
  pvcs:
    - name: my-app-media
      path: /var/mnt/usb/my-app     # hostPath on the node
      size: 2Ti
      node: beelink                  # Node with the disk
      permissions:                   # Optional: create and own the directory
        owner: "1000:1000"
      backup:                        # Optional VolSync backup
        schedule: "0 8 * * 0"        # Weekly on Sundays at 8am UTC
        repository: my-restic-secret # Kubernetes secret name
        retain:
          weekly: 3
          monthly: 1
```

Then reference the PVC in your app:

```yaml
my-app:
  persistence:
    existingClaim: my-app-media
```

## Backup Prerequisites

To use the `backup` field, you need:

1. **VolSync operator** deployed (`kubernetes/infra/volsync`)
2. **A Kubernetes secret** with restic credentials (use `bitwarden-secret` chart):

```yaml
bitwarden-secret:
  secrets:
    - name: my-restic-secret
      data:
        RESTIC_REPOSITORY: "s3:http://garage.garage.svc.cluster.local:3900/volsync-backups/my-app"
        AWS_ACCESS_KEY_ID: "longhorn-backup"
        AWS_SECRET_ACCESS_KEY: "<bitwarden-uuid>"
        RESTIC_PASSWORD: "<bitwarden-uuid>"
```

## Values

### PVCs

| Key | Description | Default |
|-----|-------------|---------|
| `pvcs` | List of PVC configurations | `[]` |
| `pvcs[].name` | PV and PVC name | Required |
| `pvcs[].path` | hostPath directory on the node | Required |
| `pvcs[].size` | Storage size (informational for hostPath) | Required |
| `pvcs[].node` | Node name for PV nodeAffinity | Required |
| `pvcs[].accessMode` | Access mode | `ReadWriteOnce` |

### Permissions (optional)

| Key | Description | Default |
|-----|-------------|---------|
| `pvcs[].permissions.owner` | `uid:gid` to own the directory, e.g. `"1000:1000"` | Required with `permissions` |
| `pvcs[].permissions.mode` | Directory mode | `755` |
| `permissionsImage.repository` / `.tag` | Image the permissions Jobs run | `busybox` |

### Backups (optional)

| Key | Description | Default |
|-----|-------------|---------|
| `pvcs[].backup` | VolSync ReplicationSource config | - |
| `pvcs[].backup.schedule` | Cron schedule for backups | Required |
| `pvcs[].backup.manual` | Run once now; **suspends the schedule while set** | - |
| `pvcs[].backup.repository` | Name of the restic credentials Secret | Required |
| `pvcs[].backup.retain.weekly` | Weekly backups to keep | - |
| `pvcs[].backup.retain.monthly` | Monthly backups to keep | - |

## How It Works

1. A **PersistentVolume** is created pointing to the hostPath with nodeAffinity locking it to the specified node
2. A **PersistentVolumeClaim** binds to it by name (`storageClassName: ""`)
3. If `backup` is configured, a **VolSync ReplicationSource** is created that reads the live PVC directly (`copyMethod: Direct`) and backs it up via restic on schedule

`copyMethod: Direct` reads the live PVC without needing a CSI snapshot — safe for read-mostly volumes like media libraries.

### Permissions

The PV uses `type: Directory`, so its path must already exist, and a non-root
app needs to own it: `fsGroup` does not reliably apply ownership to hostPath
volumes. With `permissions` set, a pre-install/pre-upgrade hook Job (an Argo CD
PreSync hook, so it runs before every sync) creates the directory on the node
and sets its owner and mode. It is not recursive: it fixes the directory, not
files already in it.

The Job mounts the path's parent (`/var/mnt/usb` for `/var/mnt/usb/my-app`)
with `type: Directory` too, so if the disk is not mounted the Job fails rather
than creating an empty directory on the root filesystem.

Mounting a hostPath directly is forbidden by baseline PodSecurity, so the
app's namespace must be labeled `pod-security.kubernetes.io/enforce: privileged`.

## Resources Created

For each entry in `pvcs`:
- **PersistentVolume**: `<name>` (cluster-scoped, hostPath, Retain policy)
- **PersistentVolumeClaim**: `<name>` bound to the PV
- **Job** (with `permissions`): `<name>-permissions`, a hook that creates and owns the directory

## Running a backup on demand

Set `backup.manual` to any token that has not been used before, commit, and
push. VolSync syncs once and records the token in `status.lastManualSync`:

```sh
kubectl get replicationsource <name> -n <ns> \
  -o jsonpath='{.status.lastManualSync}{" "}{.status.lastSyncDuration}'
```

Then remove the field and push again - the schedule only resumes once the
token is gone, so do not leave it in place.

For each entry with `backup`:
- **ReplicationSource**: `<name>` (VolSync, restic, Direct copy method)
