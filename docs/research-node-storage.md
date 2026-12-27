# Research node storage

The `research` worker (HP Z4 G4 at the university) has two internal SSDs and
a separate encrypted 4 TB family storage drive. Use the NVMe for disposable data and
the 860 EVO for persistent state.

A Talos reinstall on the NVMe leaves the other disks intact. The volumes are defined in
[`talos/patches/nodes/research.yaml`](../talos/patches/nodes/research.yaml).

| Volume | Disk | Size | Mount | Holds | Backed up |
|---|---|---|---|---|---|
| EPHEMERAL | NVMe | 100 GiB | `/var` | Container images, kubelet and pod data | No |
| scratch | NVMe | rest of the NVMe (~135 GiB) | `/var/mnt/scratch` | Job working files | No |
| slurm-state | 860 EVO | 10 GiB | `/var/mnt/slurm-state` | Slurm controller state | Yes, to Garage |
| research | 860 EVO | 500 GiB | `/var/mnt/research` | `home/`, `results/` | Two-way sync to the Clusters drive |

About 420 GiB of the 860 EVO is unallocated. Volumes can grow but never shrink,
so `research` grows into that space when it needs to (raise its `minSize` and
`maxSize`), rather than starting large.

## Family Archive

Slurm login and compute mount `/research/archive` over SMB from the university
Service on this node. It is Emilie's **live** Archive. Every researcher can
edit and delete its contents. The home copy synchronizes both ways and each
site keeps separate read-only snapshots. The mount has no fallback to home.
Home directories and results sync to the Clusters drive instead (see
[Backups](#backups)). See the
[storage runbook](../kubernetes/apps/family-storage/README.md) and
[recovery guide](family-storage-recovery.md).

## Scratch

Scratch is the fast disk for files a job needs only while it runs:
intermediate output, unpacked inputs, temporary checkpoints.

- **Not backed up, by design.** Anything worth keeping is copied to
  `results/` on the `research` volume before the job ends.
- **Nothing is deleted automatically.** Jobs work in their own directory under
  `/scratch` (`/var/mnt/scratch/slurm` on the node) and remove it when they
  finish. Leftovers are cleaned up by hand.
- **Full-disk warning.** The SigNoz alert "Data Drive Almost Full" fires when
  any `/var/mnt/*` volume, scratch included, stays above 90%.

To see what is using scratch, run `du -sh /scratch/* | sort -h` on the login
node. `/var/mnt/scratch/volsync` holds the backups' restic caches, which
restic rebuilds if they are lost.

## Backups

Backups are per volume: a volume is either backed up in full or not at all.

| Volume | Where | Why |
|---|---|---|
| `research` | Clusters drive, Anticommute folder | Research data: [anticommute-sync](../kubernetes/apps/anticommute-sync/README.md) keeps it in family storage, not on this node |
| `slurm-state` | Garage | Small, and losing it loses the job queue and job history |
| `scratch`, EPHEMERAL | Nowhere | Both hold only data that can be recreated or rerun |

Inside a backed-up volume everything is included, so large data that can be
downloaded or regenerated belongs in scratch, not in `home/`.

### research: two-way sync to the Clusters drive

Home directories and results are research data, so they live in family
storage rather than in this node's backups.
[anticommute-sync](../kubernetes/apps/anticommute-sync/README.md) syncs them
both ways with the Anticommute folder of the Clusters drive every 15 minutes.
family-storage replicates that drive to home and snapshots it at each site.
A sync is not a backup on its own: a file deleted on anticommute is deleted
from the drive too. The sync keeps overwritten and deleted files for 30 days,
and the drive's snapshots keep older versions. The login node says so at every
interactive login (`files/login-notice.sh` in the Slurm app).

### slurm-state: to Garage

A `local-storage` PersistentVolume over the mount, backed up daily by VolSync
with restic to Garage on rpi5, keeping 3 daily and 2 weekly snapshots (see
[`charts/local-storage`](../charts/local-storage/README.md) and
[the Slurm README](../kubernetes/apps/slurm/README.md#backups)). Garage is at
home, so the backup is off-site from the university. The "VolSync Backup Out
Of Sync" alert fires when a backup fails or falls behind.

The job history database is backed up as its daily dump: the live MariaDB
files are excluded (a `CACHEDIR.TAG` marks them), since a copy taken mid-write
may not restore.
