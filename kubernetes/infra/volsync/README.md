# VolSync

Kubernetes operator for asynchronous volume replication. Used in this cluster to back up PVCs to Garage via restic.

## Prerequisites

Requires [`snapshot-crds`](../snapshot-crds) to be synced first — VolSync watches for VolumeSnapshot resources on startup and crashes without the CRDs present.

## Overview

VolSync runs as a controller that watches `ReplicationSource` resources and copies PVC data to an external destination on a schedule. This cluster uses it specifically for backing up volumes managed by the `local-storage` chart — hostPath PVCs that Longhorn can't snapshot (too large, slow drives).

## How It Works

```
ReplicationSource (jellyfin-media, weekly)
        │
        ▼
VolSync reads PVC directly (copyMethod: Direct)
        │
        ▼
restic backs up to Garage (volsync-backups bucket)
        │
        ▼
Deduplicated, encrypted backup at rest
```

`copyMethod: Direct` reads the live PVC without snapshotting — safe for read-mostly volumes like media libraries where momentary inconsistency is acceptable.

## Usage

VolSync is consumed via the `local-storage` chart's `backup` field. You don't interact with VolSync directly — just configure backups in your app's `values.yaml`:

```yaml
local-storage:
  pvcs:
    - name: my-media
      path: /var/mnt/usb/my-media
      size: 2Ti
      node: beelink
      backup:
        schedule: "0 8 * * 0"
        repository: my-restic-secret  # Secret with RESTIC_* env vars
        retain:
          weekly: 3
          monthly: 1
```

See `charts/local-storage/README.md` for full configuration details.

## Monitoring

Check ReplicationSource status:

```bash
kubectl get replicationsource -A
kubectl describe replicationsource jellyfin-media -n jellyfin
```

A successful backup shows `.status.lastSyncTime` updated and `.status.conditions` with `Synchronizing: False`.

SigNoz scrapes the controller's metrics (`volsync-metrics:8443`, HTTPS, auth
disabled in `values.yaml`) through the `volsync` job in
`infra/signoz-k8s-infra`. The **VolSync Backup Out Of Sync** alert fires when
`volsync_volume_out_of_sync` is 1 for a ReplicationSource, which VolSync sets
when a source has never completed a backup or when a scheduled run comes due
before the previous one finished. A failing backup is therefore reported by the
next scheduled run at the latest: within a week for weekly schedules. The alert
also fires if the metric stops arriving.

## Network access

Movers run in each backed-up app's namespace, so their access is one
cluster-wide policy, `templates/mover-network-access.yaml`. It selects every
pod VolSync labels `app.kubernetes.io/created-by: volsync` and lets it reach
only Garage's S3 API on 3900. A new ReplicationSource needs no policy of its
own. A repository anywhere else needs its own egress rule there.

## Current Consumers

| App | Volume | Schedule | Retention |
|-----|--------|----------|-----------|
| jellyfin | `jellyfin-media` | Sundays 3am EST | 3 weekly, 1 monthly |
| slurm | `slurm-state` | Daily 06:45 UTC | 3 daily, 2 weekly |
