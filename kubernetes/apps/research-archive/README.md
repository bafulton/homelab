# Research archive

Emilie's research archive: one encrypted 4 TB Btrfs drive at each site, home
(`gmktec`) and university (`research`), holding the same current files. This
chart is the storage foundation. It exposes each drive as retained,
node-pinned volumes and ships the guard that every consumer of a drive runs.
Synchronization, snapshots, file sharing and monitoring build on it.

## Interfaces

| | home | university |
|--|--|--|
| Node (`nodeSelector` `kubernetes.io/hostname`) | `gmktec` | `research` |
| Talos volume | `archive` (`u-archive`) | `archive` (`u-archive`) |
| Mount path on the node | `/var/mnt/archive` | `/var/mnt/archive` |
| Drive claim (top level) | `research-archive-home-drive` | `research-archive-university-drive` |
| Data claim (`data/` subvolume) | `research-archive-home-data` | `research-archive-university-data` |

- **Ownership:** everything under `data/` belongs to uid `3000`, gid `3000`
  (`owner` in values.yaml) on both drives. Consumers run as that user.
- **Namespace:** `research-archive`. The claims are namespaced, so consumers
  live in this chart.
- **Directories:** `directories` in values.yaml is the layout under `data/`.
  Each entry gets a folder marker. An entry with a `policy` is its own Btrfs
  subvolume, which makes it a snapshot root (nested where its path says).
  `sync` and `writer` describe the Syncthing folder. Sync roots and snapshot
  overrides are independent: `archive` is one sync root holding three
  snapshot roots.
- **Snapshot policies:** `policies` in values.yaml, by name.

### Drive layout

```text
/var/mnt/archive/                Btrfs top level (subvolid 5): drive claim
├── .archive-identity            site=<site>, filesystem=<uuid>; read-only
├── data/                        subvolume: data claim
│   ├── archive/                 subvolume (policy default), sync root
│   │   ├── .archive-folder      path=archive
│   │   ├── active-research/     subvolume (policy active)
│   │   └── completed-projects/  subvolume (policy cold)
│   └── backups/
│       ├── clusters/            subvolume, written by the university
│       └── google/ ...          one subvolume per service source
└── (snapshots, outside data/, belong to the snapshot scheduler)
```

## The guard contract

A consumer of a drive must not write, serve, prune or sync unless the drive
is the right one, mounted and healthy. Every consumer pod:

1. sets `shareProcessNamespace: true` and `serviceAccountName: research-archive-guard`,
2. adds the guard as its first init container:
   `{{ include "research-archive.guard" (dict "root" $ "site" "<site>" "folders" (list "<path>" ...)) }}`,
3. adds `{{ include "research-archive.guardVolumes" "<site>" }}` to its volumes,
4. mounts the data claim only through a `subPath` for each folder it listed,
5. defines no liveness probe (readiness probes are fine), so kubelet never
   replaces a frozen process with a fresh one, and
6. is pinned (by node and by the drive-ready label) with `{{ include "research-archive.placement" (dict "root" $ "site" "<site>") }}`
   and declares its network path to `kube-apiserver` on 6443.

`templates/guard-test.yaml` is the reference consumer.

The guard is a native sidecar. The pod's containers start only after it has
verified all of the following:

- The drive's top level is a Btrfs mount, read-write at the filesystem level.
- Its filesystem UUID (`BTRFS_IOC_FS_INFO`) is the site's `filesystemUUID`.
- Every backing block device is present and has zero error counters
  (`/sys/fs/btrfs/<uuid>`).
- `.archive-identity` names this site and filesystem.
- Each listed folder carries a matching `.archive-folder` marker.
- The site's key in the `research-archive-guard` ConfigMap is `enabled`.

All of this works with no privileges. The drive is mounted read-only into the
guard, and no consumer gets raw device access.

It then re-checks every `guard.interval` seconds. On any failure (a pulled
drive, an I/O or checksum error, Btrfs turning read-only, a lost mount, a
mismatch or a missing marker) it **trips**:

1. It freezes every consumer process with SIGSTOP and writes the reason to a
   file in the pod. A stopped process can neither catch nor ignore the
   signal. It does nothing more on the drive and never exits, so kubelet
   never restarts it into a fresh process. The pod goes not-ready, and the
   guard keeps freezing any process that appears in it, including a
   `kubectl exec` session (use a maintenance pod to inspect).
2. It records `tripped <time>: <reason>` under the site's key in the
   `research-archive-guard` ConfigMap. It retries until the API server is
   reachable, so a trip during a partition is recorded on reconnection.

A tripped site stays stopped until an operator re-enables it. New pods are
held at startup, even if the drive looks healthy again. The guard never
recreates markers or directories.

A guard container that restarts inside a running pod re-verifies the drive
from its in-pod state without the API server, so a partitioned site keeps
running. A new pod needs the API server to read the latch, and fails closed
without it.

## Operations

### Initialize a blank drive (once per drive)

After Talos has formatted and mounted a new drive:

1. Read the filesystem UUID: `talosctl -n <node> get discoveredvolumes -o yaml`
   and use the `uuid` of the `dm-*` volume whose parent is the archive
   partition. Set `sites.<site>.filesystemUUID`.
2. Set `sites.<site>.enabled: true` and `sites.<site>.initialize: <new token>`, then sync.
3. The `research-archive-init-<site>-<token>` Job refuses a drive that is not
   mounted, not the expected filesystem, or not empty. Otherwise it creates
   `data/`, the directories, the folder markers and their ownership, then
   writes `.archive-identity` and enables the site in the latch. Check its
   logs, then remove `initialize`.

### Recover a replugged drive

When a drive was unplugged and is plugged back into the same node, run:

```bash
talos/scripts/recover-archive-drive.sh <site>     # home or university
```

Talos never notices a vanished drive. It keeps its volume "ready" on the
dead device, and the replugged drive returns under a new name. The script:

1. Checks that the drive is back and that the node's live config matches Git.
2. Releases the dead mount: it removes the node's `archive.homelab.io/drive=ready`
   label, which every archive pod requires, and deletes the site's pods.
3. Removes the `archive` volume from the live config and re-applies the
   generated one, so Talos reopens the drive with its node key.
4. Runs the guard's check (same filesystem, markers, no recorded errors).
5. Re-enables the site and restores the label, so the pods start again.

It needs no reboot. It recovers only a site tripped by the lost drive, and
only when the same, undamaged drive is back. Anything else stops with the
label removed and the latch untouched. The writes from the last ~40 s before
the unplug are lost: the Btrfs commit window plus the time to trip.

### Re-enable a tripped site

Read the reason with `kubectl -n research-archive get configmap research-archive-guard -o yaml`.
Inspect the drive and its node before doing anything else. For a pulled or
replaced drive, read the Talos volume status. For I/O or checksum errors,
read the kernel log and `btrfs device stats`. A replacement drive is a new
drive: format it and initialize it, and never copy markers onto it. When the
drive is right:

```bash
kubectl -n research-archive patch configmap research-archive-guard \
  --type merge -p '{"data":{"<site>":"enabled"}}'
kubectl -n research-archive rollout restart deployment   # pods that tripped
```

Error counters stay nonzero until reset (`btrfs device stats -z`, from a
privileged maintenance pod). The guard refuses a drive with recorded errors.

### Validate the guard on a site

Set `sites.<site>.guardTest: true`. The writer appends to
`data/archive/.guard-test/<site>` every 5 seconds. A trip stops it and holds
the pod not-ready. Turn it off afterwards.
