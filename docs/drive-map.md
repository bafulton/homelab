# Drive map

Every drive on the five cluster nodes, what each one holds and where each
service's backups land. The family-storage drives, Finder shares, grants and
history are mapped separately in [family-storage-map.md](family-storage-map.md),
and the research node's volumes in
[research-node-storage.md](research-node-storage.md).

Sizes are decimal GB/TB, as Talos reports them. Usage figures are a snapshot
from `talosctl get disks` / `volumestatus`, Longhorn node status, Kubernetes PVs
and SigNoz filesystem usage. Treat them as rough and re-measure before you
rely on one.

## Home

LAN `192.168.1.0/24`. beelink has a static address (`.50`); the workers use DHCP.

### beelink

Beelink mini PC · control plane · amd64.

| Drive | Model | Size | Volume | Mount | Holds | Used |
|---|---|---|---|---|---|---|
| eMMC | built-in | 62 GB | Talos boot, STATE, META | | Install disk, boot only. All of `/var` is on the NVMe | |
| NVMe SSD | SPCC M.2 | 2 TB | EPHEMERAL (161 GB) | `/var` | Images, etcd, logs | 40 GB |
| | | | Longhorn `nvme-disk` (1,839 GB) | `/var/mnt/nvme` | Replicas of any volume (durable, nvme) | 76 GB |
| USB SSD | SanDisk Extreme 55AE | 2 TB | App data | `/var/mnt/usb` | Jellyfin media, BottleShip apps | 752 GB |
| USB SSD | SanDisk Extreme 55DD | 2 TB | Backup target | `/var/mnt/tm` | Time Machine share, 900 GB quota per Mac | 1,031 GB |

### rpi5

Raspberry Pi 5 · worker · arm64.

| Drive | Model | Size | Volume | Mount | Holds | Used |
|---|---|---|---|---|---|---|
| SD card | microSD | 128 GB | Talos boot, STATE, META (2 GB) | | | |
| | | | EPHEMERAL (126 GB) | `/var` | | 49 GB |
| USB SSD | SanDisk Extreme 55AE | 2 TB | Backup target | `/var/mnt/usb` | Garage (all cluster backups), Longhorn `usb-disk`, `etcd-backups/` | 763 GB |

The USB SSD is one shared filesystem. Garage's layout caps it at 1,200 GB.

### gmktec

GMKtec M6 Ultra · worker · amd64 · Ryzen 5 7640HS.

| Drive | Model | Size | Volume | Mount | Holds | Used |
|---|---|---|---|---|---|---|
| NVMe SSD | GMK 1TB | 1 TB | Talos boot, STATE, META (2.3 GB) | | Install disk | |
| | | | EPHEMERAL (161 GB, fixed at 150 GiB) | `/var` | | 9 GB |
| | | | Longhorn `nvme-disk` (861 GB) | `/var/mnt/nvme` | Replicas of any volume (durable, nvme) | 50 GB |
| USB HDD | Seagate 4TB STGX4000400 | 4 TB | Family storage, site `home` | `/var/mnt/archive` | LUKS2 + Btrfs, Syncthing with research | |

The family storage disk's backup is its sync with the university disk plus its
own Btrfs snapshots, not Garage.

## University

Reached over Tailscale.

### research

HP Z4 G4 workstation · worker · amd64 · Quadro P400.

| Drive | Model | Size | Volume | Mount | Holds | Used |
|---|---|---|---|---|---|---|
| NVMe SSD | Samsung PM981 | 256 GB | Talos boot, STATE, META (3 GB) | | | |
| | | | EPHEMERAL (107 GB) | `/var` | | 5 GB |
| | | | scratch (146 GB) | `/var/mnt/scratch` | Throwaway job data | 3 GB |
| SATA SSD | Samsung 860 EVO | 1 TB | slurm-state (11 GB) | `/var/mnt/slurm-state` | Slurm controller state | 0.24 GB |
| | | | research (537 GB) | `/var/mnt/research` | Home directories, results | 10 GB |
| | | | Unallocated (452 GB) | | Room for `research` to grow | |
| USB HDD | Seagate 4TB STGX4000400 | 4 TB | Family storage, site `university` | `/var/mnt/archive` | LUKS2 + Btrfs, Syncthing with home; Slurm mounts Archive | |

Volumes on the 860 EVO can grow but never shrink.

## Cloud

Oracle Cloud free tier.

### ocifree

OCI Ampere A1 · worker · arm64.

| Drive | Model | Size | Volume | Mount | Used |
|---|---|---|---|---|---|
| Boot volume | OCI block volume | 54 GB | Talos boot, STATE, META (3 GB) | | |
| | | | EPHEMERAL (51 GB), with the Longhorn default disk inside | `/var` | 28 GB |

## Where each service's backups land

Cluster backups all go to Garage on rpi5's USB drive, at home. Family storage
replicates between its two disks and never touches Garage. The collectors copy
outside data into family storage's Backups drives.

```mermaid
flowchart LR
  subgraph sources["Where the data lives"]
    etcd["etcd<br/>beelink NVMe"]
    lh["Longhorn volumes<br/>2 replicas each"]
    games["Game worlds<br/>Longhorn · fulton-fun"]
    busb["beelink USB<br/>Jellyfin media, BottleShip apps"]
    slurm["slurm-state<br/>research 860 EVO"]
    research["research home + results<br/>research 860 EVO"]
    outside["Google Drive, Takeout,<br/>Overleaf"]
    macs["Macs"]
  end
  subgraph rpi5["rpi5 USB drive · 2 TB"]
    folder["etcd-backups/ folder"]
    subgraph garage["Garage (S3)"]
      b_etcd["etcd-backups"]
      b_lh["longhorn-backups"]
      b_game["gameplane-backups"]
      b_vs["VolSync restic repos"]
    end
  end
  subgraph fs["Family storage"]
    uni["Seagate 4 TB · research"]
    home["Seagate 4 TB · gmktec"]
  end
  tm["beelink TM drive · 2 TB"]

  etcd -- "local copy, 7 days" --> folder
  etcd -- "daily snapshot, 30 days" --> b_etcd
  lh -- "Longhorn backup, daily" --> b_lh
  games -- "Gameplane restic, daily" --> b_game
  busb -- "VolSync restic, weekly" --> b_vs
  slurm -- "VolSync restic, daily" --> b_vs
  research -- "collector, daily" --> uni
  outside -- "collectors" --> home
  uni <-- "Syncthing; each disk keeps its own history" --> home
  macs -- "Time Machine, hourly at home" --> tm
```

| Service | Data lives on | Backup lands on | How, how often | Kept |
|---|---|---|---|---|
| Home Assistant config | Longhorn, 2 replicas | Garage `longhorn-backups` | Longhorn backup, daily 02:30 UTC | 5 backups, 5 snapshots |
| Jellyfin config | Longhorn, 2 replicas | Garage `longhorn-backups` | Longhorn backup, daily 03:30 UTC | 5 backups, 5 snapshots |
| Pocket ID | Longhorn, 2 replicas | Garage `longhorn-backups` | Longhorn backup, daily 03:45 UTC | 7 backups, 7 snapshots |
| Gameplane API | Longhorn, 2 replicas | Garage `longhorn-backups` | Longhorn backup, daily 03:50 UTC | 7 backups, 7 snapshots |
| Nextcloud | Longhorn, 2 replicas | Garage `longhorn-backups` | Longhorn backup, daily 03:50 UTC | 14 backups, 7 snapshots |
| SigNoz database | Longhorn, 2 replicas | Garage `longhorn-backups` | Longhorn backup, daily 04:00 UTC | 7 backups |
| Matter server | Longhorn, 2 replicas | Garage `longhorn-backups` | Longhorn backup, daily 04:30 UTC | 3 backups, 5 snapshots |
| Mosquitto | Longhorn, 2 replicas | Garage `longhorn-backups` | Longhorn backup, daily 05:30 UTC | 3 backups, 5 snapshots |
| Game worlds (fulton-fun) | Longhorn, 2 replicas | Garage `gameplane-backups` | Gameplane restic, daily 09:00 UTC | Last 3 |
| Jellyfin media | beelink USB | Garage VolSync repo | VolSync restic, Sundays 08:00 UTC | 3 weekly, 1 monthly |
| BottleShip apps | beelink USB | Garage VolSync repo | VolSync restic, Sundays 09:00 UTC | 2 weekly, 1 monthly |
| etcd | beelink NVMe | Garage `etcd-backups` + rpi5 USB folder | Snapshot, daily 04:15 UTC | 30 days in Garage, 7 in the folder |
| slurm-state | research 860 EVO | Garage VolSync repo | VolSync restic, daily | See the [Slurm README](../kubernetes/apps/slurm/README.md) |
| research home + results | research 860 EVO | Family storage Backups / Anticommute | [anticommute-backup](../kubernetes/apps/anticommute-backup/values.yaml), daily | That drive's snapshot policy |
| Google Drive | Google | Family storage Backups / Google Drive | [google-drive-backup](../kubernetes/apps/google-drive-backup/values.yaml), hourly | That drive's snapshot policy |
| Google Takeout | Google | Family storage Backups / Google Takeout | [google-takeout-backup](../kubernetes/apps/google-takeout-backup/values.yaml), daily | That drive's snapshot policy |
| Overleaf projects | Overleaf | Family storage Backups / Overleaf | [overleaf-backup](../kubernetes/apps/overleaf-backup/values.yaml), daily | That drive's snapshot policy |
| Macs | Each Mac | beelink TM drive | Time Machine, hourly while home | Until the 900 GB per-Mac quota fills |
| Family storage: Archive | Both Seagate disks | The other disk, plus each disk's own snapshots | Syncthing two-way; Btrfs snapshots hourly | 72 hours, 90 days, 24 months |
| Family storage: Clusters (WFU, Personal) | Both Seagate disks | The other disk, plus each disk's own snapshots | Syncthing two-way; Btrfs snapshots daily | 7 days |
| Family storage: Backups drives | One writer site per drive | The other disk, plus each disk's own snapshots | Syncthing from the writer site; Btrfs snapshots daily | 14 days, 12 months, 5 years |

The Longhorn and family-storage schedules are defined in each app's
`values.yaml` and in
[`kubernetes/apps/family-storage/values.yaml`](../kubernetes/apps/family-storage/values.yaml);
those files win if this table disagrees with them.

**Not backed up:** SigNoz telemetry (ClickHouse, 50 GB), the Minecraft mods
volume, Betrayal playtest comments, research scratch, and the Garage and Time
Machine drives themselves.

## Off the cluster

- **Old E: backup (passport drive).** Emilie's backup of the old Windows E:
  drive (860 EVO), about 1.5 TB. It is set aside as the restore source for her
  research archive and is not connected to any node. It could later hold an
  optional monthly cold copy.

## Things to watch

- rpi5's USB drive holds Garage and Longhorn on one 2 TB filesystem. Garage's
  layout is capped at 1,200 GB.
- Longhorn keeps two replicas of each volume, preferring the node the workload
  runs on (`best-effort` locality).
- beelink's Time Machine drive has a 900 GB quota per Mac. Its USB bridge
  passes no SMART data.
- ocifree's Longhorn disk reports 0 GB usable and holds no replicas. Its
  volumes attach over the WAN to replicas at home.
