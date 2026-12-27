# Family storage map

A map of what family storage holds, where it lives, who can open it and how
data moves in and out. It is derived from
[`kubernetes/apps/family-storage/values.yaml`](../kubernetes/apps/family-storage/values.yaml),
which is the source of truth. The procedures are in the
[family-storage README](../kubernetes/apps/family-storage/README.md).

The map has five layers, each shown separately:

1. **Physical disks.** Disk group `primary` has one encrypted 4 TB Btrfs disk
   per site.
2. **Logical drives.** Ten drives. Each one is a subvolume on every disk and
   a Syncthing folder.
3. **Finder grouping.** Three SMB shares that group the drives for people.
4. **Grants.** Who can open each drive, and from which site.
5. **History and data flows.** Snapshots stay on each disk. Replication
   happens inside the group, and external integrations run separately.

## Physical disks

```mermaid
flowchart LR
  subgraph primary["diskGroup: primary"]
    direction LR
    subgraph home["site home · node gmktec"]
      hd["Seagate 4 TB · LUKS2 + Btrfs<br/>/var/mnt/archive"]
      hd --- hdata["data/ · current files"]
      hd --- hsnap["snapshots/ · this disk's history"]
    end
    subgraph uni["site university · node research"]
      ud["Seagate 4 TB · LUKS2 + Btrfs<br/>/var/mnt/archive"]
      ud --- udata["data/ · current files"]
      ud --- usnap["snapshots/ · this disk's history"]
    end
  end
  hdata <-- "Syncthing, current files only" --> udata
```

Both disks hold the same current files. History is not replicated. Each disk
snapshots its own `data/` on the same schedule, so the two histories are
independent copies taken at slightly different moments. Neither disk holds
the other's history. Syncthing state (`data/state/syncthing`) belongs to its
own site and is not part of any drive.

## Logical drives

The drive `id` is also the Syncthing folder ID. The ID and path stay fixed;
the display name can change.

| Drive (folder ID) | Path under `data/` | Finder | Owner | Grants | Replication | History |
|--|--|--|--|--|--|--|
| `archive` | `archive` | Archive / Files | emilie | emilie `rw`; `slurmarchive` `rw` at university | two-way | `default` |
| `hpc-deac` | `hpc/deac` | Clusters / DEAC | emilie | emilie `rw` | two-way | `working` |
| `hpc-anticommute` | `hpc/anticommute` | Clusters / Anticommute | emilie | emilie `rw`; `anticommutesync` `rw` at university | two-way | `working` |
| `backups-emilie-github` | `backups/emilie/github` | Backups / GitHub | emilie | emilie `ro` | home → university | `backups` |
| `backups-emilie-google` | `backups/emilie/google` | Backups / Google | emilie | emilie `ro` | home → university | `backups` |
| `backups-emilie-overleaf` | `backups/emilie/overleaf` | Backups / Overleaf | emilie | emilie `ro` | home → university | `backups` |
| `backups-emilie-zotero` | `backups/emilie/zotero` | Backups / Zotero | emilie | emilie `ro` | home → university | `backups` |
| `backups-ben-github` | `backups/ben/github` | Backups / GitHub | ben | ben `ro` | home → university | `backups` |
| `backups-ben-google` | `backups/ben/google` | Backups / Google | ben | ben `ro` | home → university | `backups` |
| `backups-ben-overleaf` | `backups/ben/overleaf` | Backups / Overleaf | ben | ben `ro` | home → university | `backups` |

"home → university" means the drive has `writer: home`. Home sends, and the
university copy is receive-only.

## Finder grouping

The grouping in Finder is presentation only. Access always comes from each
drive's grants, so a person sees only the folders they are granted.

```text
smb://storage.catfish-mountain.com            → home (the default)
smb://storage-home.catfish-mountain.com       → home
smb://storage-university.catfish-mountain.com → university

Archive/                      emilie
├── Files/                    archive
└── Earlier Versions/Files/

Clusters/                     emilie
├── DEAC/                     hpc-deac
├── Anticommute/              hpc-anticommute
└── Earlier Versions/{DEAC,Anticommute}/

Backups/                      each person sees only their own drives
├── GitHub/                   backups-<person>-github
├── Google/                   backups-<person>-google
├── Overleaf/                 backups-<person>-overleaf
├── Zotero/                   backups-emilie-zotero (Emilie only)
└── Earlier Versions/…
```

Emilie mounts all three shares. Ben opens only Backups, which holds his
GitHub, Google and Overleaf drives. Both sites serve the same shares, and each
site serves them from its own disk. `Earlier Versions` is that site's own
snapshot history, read-only.

## Grants

| Who | Kind | Site | Reaches | Access |
|--|--|--|--|--|
| emilie | person (SMB account) | both | archive, hpc-deac, hpc-anticommute, her backups | as listed above |
| ben | person (SMB account) | both | his backups | `ro` |
| `slurmarchive` | service login, hidden share `svc-slurmarchive` | university | archive (live files, no history) | `rw` |
| `anticommutesync` | service login, hidden share `svc-anticommutesync` | university | hpc-anticommute (live files, no history) | `rw` |

Application grants are SMB access only. A service login reaches one drive at
one site through a hidden share, never the disks, guard credentials or a
person's password. Network access is granted separately.

Slurm is the research-local example. The research node's SMB CSI plugin mounts
`svc-slurmarchive` from the university Samba Service (`10.96.0.223`), on the
same machine as the university disk. Every Slurm researcher sees it as
`/research/archive`, the same files as Finder's `Archive/Files`. It does not
fall back to home. See the
[Slurm README](../kubernetes/apps/slurm/README.md#storage).

anticommute-sync is the HPC sync example. It mounts `svc-anticommutesync` the
same way and synchronizes it both ways with Emilie's files on anticommute,
which it reaches over SSH like any other cluster. See the
[hpc-sync README](../charts/hpc-sync/README.md).

The Backups drives have no service grants yet. Each one needs a home-site
service login before its collector can write to it.

## History

| Policy | Capture | Keep | Drives |
|--|--|--|--|
| `default` | hourly | 72 h hourly, 90 days daily, 24 months monthly | archive |
| `working` | daily | 7 days | hpc-deac, hpc-anticommute |
| `backups` | daily | 14 days, 12 months monthly, 5 years yearly | all `backups-*` |
| `archive` | daily | 7 days, 26 weeks, 60 months | none yet |

## Data flows

```mermaid
flowchart LR
  subgraph group["Internal replication · diskGroup primary"]
    H[("home disk")] <-- "Syncthing<br/>two-way drives" --> U[("university disk")]
    H -- "Syncthing<br/>writer: home drives" --> U
  end

  mac["Macs (tailnet, TCP 445)"] <-- "SMB, personal accounts" --> H
  mac <-- "SMB, site chosen by name" --> U
  slurm["Slurm on research<br/>/research/archive"] <-- "SMB svc-slurmarchive" --> U

  subgraph future["External integrations · planned"]
    coll["Backup collectors<br/>GitHub, Google, Overleaf, Zotero"]
    nc["Nextcloud"]
    hpc["External HPC sync"]
  end
  coll -. "SMB service login, writes at home" .-> H
  nc -. "authorized SMB views" .-> H
  hpc -. "own identity, not via replication" .-> U
```

Solid lines run today. Dotted lines are planned.

- **Internal replication** runs only between the two disks of the group. Its
  direction comes from each drive's `writer`.
- **External integrations** are separate from replication. A collector writes
  to one drive through its own SMB login and publishes each run from
  `.staging`. Syncthing then copies the result like any other change. A
  collector's remote write permissions are never inferred from replication.
- **Nextcloud** will reach drives only through authorized SMB views, using
  the in-cluster Samba Services (`10.96.0.222` home, `10.96.0.223` university).
- **External HPC sync** uses its own identity and permissions. The Clusters
  drives replicate only between the two sites.

Other cluster backups, such as Longhorn, etcd and Gameplane to Garage, and
Time Machine, are separate from family storage.
