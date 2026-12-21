# Research node storage

The `research` worker (HP Z4 G4 at the university) keeps its data on two local
SSDs. One rule decides where everything goes:

**The NVMe holds only data that can be thrown away. Everything that must
survive lives on the 860 EVO and is copied off it.**

So a Talos reinstall, reset or repair, which always happens on the system disk
(the NVMe), can never touch durable data. The volumes are defined in
[`talos/patches/nodes/research.yaml`](../talos/patches/nodes/research.yaml).

| Volume | Disk | Size | Mount | Holds | Backed up |
|---|---|---|---|---|---|
| EPHEMERAL | NVMe | 100 GiB | `/var` | Container images, kubelet and pod data | No |
| scratch | NVMe | rest of the NVMe (~135 GiB) | `/var/mnt/scratch` | Job working files | No |
| slurm-state | 860 EVO | 10 GiB | `/var/mnt/slurm-state` | Slurm controller state | Yes, to Garage |
| research | 860 EVO | 500 GiB | `/var/mnt/research` | `home/`, `results/` | Yes, to the research archive |

About 420 GiB of the 860 EVO is unallocated. Volumes can grow but never shrink,
so `research` grows into that space when it needs to (raise its `minSize` and
`maxSize`), rather than starting large.

One of the research archive's drives is attached to this node; the other is
at home.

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
| `research` | The research archive | Home directories and results: research data, kept with the rest of the archive |
| `slurm-state` | Garage | Small, and losing it loses the job queue and job history |
| `scratch`, EPHEMERAL | Nowhere | Both hold only data that can be recreated or rerun |

Inside a backed-up volume everything is included, so large data that can be
downloaded or regenerated belongs in scratch, not in `home/`.

### research: to the research archive

`research` is copied to the archive drive attached to this node, and the
archive's own sync carries it to the drive at home. Only one backup system
covers it, and it uses no Garage space.

The copy must flow outward only: an edit to it on the home drive must never
sync back and overwrite `/var/mnt/research`. Either the backup area is left
out of the archive drives' two-way sync, or the copy job never writes to the
source.

**Status:** not set up yet. Until the copy job and the archive sync both
exist, `research` has no backup. A copy to the local drive alone protects
against SSD failure and against files deleted at the source. Protection
against losing the machine, or against a bad copy overwriting the good one,
comes from the home drive and the archive's versioning.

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
