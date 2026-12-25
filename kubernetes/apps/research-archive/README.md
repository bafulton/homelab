# Research archive

Emilie's research archive: one encrypted 4 TB Btrfs drive at each site, home
(`gmktec`) and university (`research`), holding the same current files. This
chart exposes each drive as retained, node-pinned volumes, ships the guard
that every consumer of a drive runs, synchronizes the drives with Syncthing,
and keeps each drive's own read-only history with scheduled Btrfs snapshots.
File sharing and monitoring build on it.

## Interfaces

| | home | university |
|--|--|--|
| Node (`nodeSelector` `kubernetes.io/hostname`) | `gmktec` | `research` |
| Talos volume | `archive` (`u-archive`) | `archive` (`u-archive`) |
| Mount path on the node | `/var/mnt/archive` | `/var/mnt/archive` |
| Drive claim (top level) | `research-archive-home-drive` | `research-archive-university-drive` |
| Data claim (`data/` subvolume) | `research-archive-home-data` | `research-archive-university-data` |
| History (drive claim, read-only) | `snapshots/` | `snapshots/` |

- **Ownership:** everything under `data/` belongs to uid `3000`, gid `3000`
  (`owner` in values.yaml) on both drives. Consumers run as that user.
- **Namespace:** `research-archive`. The claims are namespaced, so consumers
  live in this chart.
- **Directories:** `directories` in values.yaml is the layout under `data/`.
  Each entry gets a folder marker. An entry with a `policy` is its own Btrfs
  subvolume, which makes it a snapshot root (nested where its path says).
  `sync` and `writer` describe the Syncthing folder. Sync roots and snapshot
  roots are independent: a directory with a `policy` inside a sync root
  would be a nested snapshot root in the same Syncthing folder.
- **Drive claim users:** the guard (read-only), the initializer, the
  snapshot runner (writable, the only one), and history readers such as
  Samba (read-only, `subPath: snapshots/<path>`).
- **Snapshot policies:** `policies` in values.yaml, by name. Each snapshot
  root's history is `snapshots/<path>/` on its drive (see "Snapshots").
- **PodSecurity:** the namespace enforces `privileged`, for the snapshot
  runner alone. No other pod adds capabilities beyond the guard's `KILL`.

### Drive layout

```text
/var/mnt/archive/                Btrfs top level (subvolid 5): drive claim
├── .archive-identity            site=<site>, filesystem=<uuid>; read-only
├── data/                        subvolume: data claim
│   ├── archive/                 subvolume (policy default), sync root, both sites write
│   │   └── .archive-folder      path=archive
│   ├── clusters/                subvolume (policy default), sync root, both sites write
│   │   └── <cluster>/ ...       plain directories, made by collectors or by hand
│   ├── backups/<user>/          plain directory per user
│   │   └── <service>/           subvolume (policy backups), one writer site
│   └── state/syncthing/         Syncthing identity, index, API key; never shared
├── snapshots/                   history, root:3000 0750 (the archive group reads it)
│   ├── .incoming/               captures in progress; root only, never shared
│   ├── archive/archive.20261225T150000+0000     read-only snapshots of data/archive
│   ├── clusters/clusters.<time>
│   └── backups/<user>/<service>/<service>.<time>
└── maintenance/                 the snapshot runner's status and scrub progress; root only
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

`templates/guard-test.yaml` is the reference consumer. The snapshot runner
is the one maintenance exception to step 4: it lists every snapshot root,
mounts no data claim, and mounts the drive claim writable for `snapshots/`
and `maintenance/`. It also runs the guard's check itself before each cycle.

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
3. Once the trip is recorded, it deletes its own pod (only that instance, by
   UID), keeping consumers frozen until they are killed. Freezing alone would
   let a consumer that exits anyway, such as a crash-looping or failing init
   container, be restarted and run until the next freeze. A terminating pod
   restarts nothing, and the controller's replacement is held at startup by
   the latch. During a partition the pod stays, frozen, until the trip can
   be recorded.

A tripped site stays stopped until an operator re-enables it. New pods are
held at startup, even if the drive looks healthy again, and start on their
own once the site is re-enabled. The guard never
recreates markers or directories.

A guard container that restarts inside a running pod re-verifies the drive
from its in-pod state without the API server, so a partitioned site keeps
running. A new pod needs the API server to read the latch, and fails closed
without it.

## Synchronization

Syncthing keeps the current files of both drives in step. Each site runs one
Syncthing device (`research-archive-syncthing-<site>`), paired only with the
other. History is not Syncthing's job: its versioning is off, and each drive's
snapshots keep earlier versions.

### Folders

Every entry in `directories` with `sync: bidirectional` or a `writer` is one
Syncthing folder. Its ID is its path with `/` replaced by `-`, and it stays
stable as long as the path does.

| Folder ID | Path | home | university |
|--|--|--|--|
| `archive` | `archive` | send and receive | send and receive |
| `clusters` | `clusters` | send and receive | send and receive |
| `backups-<user>-<service>` | `backups/<user>/<service>` | send only | receive only |

The service folders today are `backups/emilie/{google,overleaf,zotero,github}`
and `backups/ben/{google,overleaf,github}`, all written at home.

`clusters` is one folder for every cluster (`wfu/`, `personal/`, made by
their collectors or by hand inside it, with no values entry). Folders never
nest: the chart refuses a sync root inside another. A nested policy root
would stay inside its folder.

Every folder:

- uses `.archive-folder` as its Syncthing marker. Syncthing never creates a
  custom marker, so a folder whose marker is missing stops with an error
  instead of treating an empty directory as a deletion. This is beneath the
  guard, which stops the whole pod first.
- keeps unlimited conflict copies (`maxConflicts: -1`). When both sites
  change a file while apart, the newer change wins and the other is kept as
  a visible `<name>.sync-conflict-<date>-<time>-<device>.<ext>` copy at both
  sites. A deletion counts from when its site noticed it, so a delete can beat
  an earlier edit. The edit then survives only as the conflict copy.
- synchronizes `user.*` extended attributes, where Samba keeps Mac metadata,
  up to 16 KiB per attribute and 64 KiB per file. Larger attributes stay
  local, so keep resource forks in files (Samba's `fruit:resource = file`).
- stops writing below 5% free space.

### What stays local

The chart installs the same `.stignore` at the root of every folder at both
ends on every start. These paths never synchronize:

| Pattern | Holds |
|--|--|
| `.archive-folder` (any depth) | Each drive's own folder markers, at every policy root |
| `.staging` (any depth) | Collector staging. Write there, validate, then publish by renaming out of it |
| `/.guard-test` | The guard's validation writer |

History and application state never enter a folder at all: snapshots are
outside `data/`, and Syncthing's own state is in `data/state`, which is no
folder. Syncthing also keeps its in-flight `.syncthing.<name>.tmp` files
local, and never synchronizes `.stignore` itself. File shares should hide `.stignore`,
`.archive-folder` and `.syncthing.*.tmp`.

A peer does not receive a multi-file change atomically. Collectors publish a
finished run by renaming it out of `.staging`, and readers at the peer treat
a run as complete only by the collector's own completion marker.

### Identity and addresses

Each device's certificate, index and API key live on its own drive in
`data/state/syncthing/home`, so the index always describes the data beside
it. Syncthing keeps that directory at mode 0700, so it sits below the
guarded `state/syncthing` folder, which keeps the archive group's access.
`syncthing.sites.<site>.deviceID` records the identity. A pod whose identity
differs, or whose drive holds none, refuses to start.

Each site's peer address is its Service's fixed ClusterIP
(`syncthing.sites.<site>.address`), so a connection needs only the two nodes:
no DNS, discovery, relays or NAT traversal. Only `syncthing.dialer` (home)
dials; the other site listens. Two sites dialing each other at once open
competing connections that replace each other, and Syncthing then drops every
index update ("folder is not running"). Connections are accepted only
from pod addresses, and only the other site's Syncthing pod may reach port
22000.

When the link fails, each site keeps working on its own drive. A cut-off site
notices at once. The other notices at Syncthing's receive timeout (5 minutes,
checked every 2.5). The dialer redials every 20 seconds, and both exchange
what changed when the link returns. Nothing is lost while a dead connection still looks
up: changes queue and are resent.

### Management API

The REST API and GUI listen on `127.0.0.1:8384` inside the pod, so only an
administrator who can port-forward or exec in this namespace reaches them:

```bash
kubectl -n research-archive exec deploy/research-archive-syncthing-<site> -c syncthing -- cat /state/home/apikey
kubectl -n research-archive port-forward deploy/research-archive-syncthing-<site> 8384
```

The configuration is rendered by the chart and installed on every start, so
GUI changes do not persist. Never use **Revert Local Changes** or
**Override Changes** to clear an alert: inspect first (below).

### Monitoring interfaces

The `reporter` container logs one JSON line per folder (`"msg": "syncthing folder"`)
and per peer (`"msg": "syncthing peer"`) when an alerting field changes, and
at least every 5 minutes as the site's heartbeat. It only reads.

| Line | Field | Meaning |
|--|--|--|
| both | `site`, `level` | Reporting site; `warn` when the line carries evidence to inspect |
| folder | `folder`, `path`, `type` | Folder ID, path, and this site's folder type |
| folder | `state`, `error` | Syncthing's folder state (`idle`, `scanning`, `syncing`, `error`, ...) and error, such as a missing marker |
| folder | `watchError` | The change watcher failed (for example, out of inotify watches); changes are then found by the hourly rescan |
| folder | `pullErrors` | Files that failed to synchronize |
| folder | `needFiles`, `needDeletes`, `needBytes` | Backlog still to receive |
| folder | `globalFiles`, `globalBytes` | Size of the folder's current files |
| folder | `localChangedFiles`, `localChangedDeletes`, `localChangedBytes` | Receive-only drift: local edits held at this site and never sent |
| folder | `conflicts` | Conflict copies in a send-receive folder, counted hourly |
| peer | `peer`, `peerDevice`, `connected`, `address`, `startedAt` | The other site's connection |

Syncthing's own [metrics](https://docs.syncthing.net/users/metrics.html)
are on the same private listener at `/metrics`, with the API key:
`syncthing_connections_active`, `syncthing_model_folder_state`,
`syncthing_model_folder_summary` (`scope` `global`/`local`/`need`),
`syncthing_model_folder_conflicts_total` and
`syncthing_protocol_{sent,recv}_bytes_total`. Receive-only drift appears only
in the REST API (`GET /rest/db/status?folder=<id>`, `receiveOnlyChanged*`),
which the reporter reads.

## Snapshots

Each site's `research-archive-snapshots-<site>` runner keeps that drive's
history: it captures each snapshot root on its policy's schedule, prunes the
root's points by its policy, and scrubs the filesystem monthly. It is a
guarded consumer, so it stops with the guard, and it needs no API server,
controller or network once running. Its schedule comes from the snapshots
already on the drive, so through a partition from home it keeps capturing,
and after a restart it catches up.

### Policy roots and history

A directory with its own `policy` is a snapshot root and its own subvolume.
An ordinary directory belongs to its nearest configured ancestor and shares
its history. Btrfs snapshots stop at nested subvolumes, so a root's snapshot
shows each nested root as an empty directory, and the nested root has its
own history:

| Root | Policy | History |
|--|--|--|
| `archive` | default | `snapshots/archive/archive.<time>` |
| `clusters` | default | `snapshots/clusters/clusters.<time>` |
| `backups/<user>/<service>` | backups | `snapshots/backups/<user>/<service>/<service>.<time>` |

The two policies:

| Policy | Capture | Keeps |
|--|--|--|
| `default` | hourly | every hour for 3 days, one per day for 90 days, one per month for 2 years (`72h 90d 24m`) |
| `backups` | daily | one per day for 14 days, one per month for 12 months, one per year for 5 years (`14d 12m 5y`) |

`<time>` is the capture's UTC time, `YYYYMMDDTHHMMSS+0000`, unique per root.
Every point is a read-only subvolume: no user, owner or root can write,
delete or rename inside it. Files keep their owner (`3000:3000`) and modes.
`snapshots/` and the per-root directories are `root:3000`, mode 0750.
`snapshots/.incoming` and `maintenance/` are root-only.

To serve history (Samba, Nextcloud), mount the drive claim read-only with
`subPath: snapshots/<path>` (or `snapshots`), and hide `.incoming`. Never
mount it writable. Only names matching `<leaf>.<time>+0000` are points; a
subdirectory beside them is a nested root's history. Nothing else appears
under `snapshots/`: btrbk only plans and writes no lock or temporary files.
If the runner stops between renaming a finished capture into place and
sealing it, that complete point is writable until the next start seals it;
a read-only mount covers it.

A reader never blocks retention. Deleting a snapshot that a client has open,
uses as its working directory or bind-mounts succeeds; the open files stay
readable until closed, and the point leaves the listing. Only a snapshot
that is itself a mount point refuses deletion, which a subPath at
`snapshots/<path>` never makes it. A refused deletion becomes the root's
`pruneError` and is retried after its next capture.

### Schedule

A root is captured once per interval slot, aligned to UTC (on the hour for
`default`, at midnight UTC for `backups`). A slot missed while the runner was down
gets one catch-up capture when it returns, and no backfill. A failed capture
is retried after 5 minutes. Captures, prunes and scrubs never overlap: a
running scrub is paused (its progress saved) while a root is captured and
pruned, then resumed.

### Retention

btrbk plans each root's retention from `btrbk.conf`, which the chart renders
from `directories` and `policies` as one local-only section per root
(`timestamp_format long-iso`, `preserve_hour_of_day 0`,
`preserve_day_of_week sunday`). Points nest, as btrbk defines them
([btrbk.conf(5)](https://digint.ch/btrbk/doc/btrbk.conf.5.html), "Retention
policy"):

- an hourly point is the first of its hour, a daily point the first of its
  UTC day, a weekly point the first daily of its week (from Sunday), a monthly
  point the first weekly of its month (so the month's first Sunday), and a
  yearly point the first monthly of its year. These definitions hold
  whether or not a policy keeps weekly points.
- a tier `n<unit>` keeps those points for the current period and the `n`
  before it: `24m` keeps this month's point and the previous 24 months'.
- a policy may set `keepAll` (for example `24h`) to keep every point since
  the start of the hour that far back before the tiers apply. Otherwise,
  as for both current policies, the newest point is the minimum kept
  (`snapshot_preserve_min latest`): a root never loses its last point.

The runner, not btrbk, deletes. btrbk matches snapshots by name within a
root's directory, so each deletion it plans is checked first: the path is in
that root's directory with that root's name pattern, it is a read-only
snapshot of that root's own subvolume, and it is not the newest. If any
planned deletion fails a check, nothing is deleted for that root, and the
runner reports `pruneError` until an operator resolves it. A root's prune
runs only after its own capture succeeded in the same cycle, so a failed
capture never shortens history. Pruning never touches live data, other
roots or anything outside `snapshots/`.

### Staging

A capture snapshots the root's live subvolume into `snapshots/.incoming`
(writable), removes every `.staging` directory from that copy at any depth,
then renames it into the root's history and seals it read-only. History never
contains staging or a partial capture. A symlink named `.staging` is kept as
a link and never followed. Collectors stage under `.staging` and publish by
renaming out of it, within one root (a rename across roots crosses
subvolumes and fails).

A capture records files as they are at that moment. A Syncthing transfer in
flight appears as its `.syncthing.<name>.tmp` file; file shares should hide
those. A file created and deleted between captures is never recorded.

### Scrub

The runner scrubs the whole filesystem when its last complete scrub is
older than `snapshots.scrub.interval` (30 days), and retries a failed one
after `snapshots.scrub.retry` (1 day). Progress is kept on the drive
(`maintenance/btrfs`), so a scrub interrupted by a restart resumes. A scrub
that finds checksum or I/O errors raises the drive's error counters, which
trips the guard: the site stops until an operator inspects the drive (see
"Re-enable a tripped site"). A single drive can detect damage but cannot
repair data; the other site's drive holds the current files.

### Privileges

Btrfs requires CAP_SYS_ADMIN to list and delete subvolumes and to scrub, so
the namespace enforces the `privileged` standard (`podSecurity` in
values.yaml), and only the runner's container adds capabilities:
`SYS_ADMIN`, `FOWNER` (snapshot and seal subvolumes the archive user owns)
and `DAC_OVERRIDE` (remove staging from a fresh snapshot). It runs as root in
group 3000 with no privilege escalation, a read-only root filesystem, no
devices and no host namespaces. It is the only pod that mounts the drive's
top level writable. Its network policy allows only its guard's path to the
API server.

### Monitoring interfaces

The runner logs one JSON line per root (`"msg": "archive snapshot"`) and one
for the scrub (`"msg": "archive scrub"`) when a field changes, and at least
every 5 minutes as the site's snapshot heartbeat.

| Line | Field | Meaning |
|--|--|--|
| both | `site`, `level` | Reporting site; `warn` (root) or `error` (scrub) when there is something to inspect |
| snapshot | `root`, `policy`, `intervalSeconds`, `path` | The root, its policy and schedule, and its history directory |
| snapshot | `latest`, `latestUnix`, `snapshots` | Newest point and how many are kept |
| snapshot | `lastSuccessUnix`, `state`, `error`, `failures` | Last good capture; `ok`, `failing` (with the error and consecutive failures) or `pending` |
| snapshot | `pruneError` | Pruning is refused for this root (see "Retention") |
| scrub | `state`, `lastSuccessUnix`, `lastResult`, `errors`, `lastFailureUnix` | `idle`, `running` or `paused`; last complete scrub, `ok` or `errors`, its error counters, last failed attempt |

A missing snapshot is `latestUnix` older than two `intervalSeconds`; a stale
scrub is `lastSuccessUnix` older than 35 days. Event lines (`archive snapshot
captured`, `archive capture failed; pruning suppressed`, `archive prune
refused`, `archive snapshots pruned`, `archive scrub started`/`finished`/
`stopped`) carry the detail. The same state persists in
`maintenance/snapshots.json` on the drive, so outcomes during a partition
are reported once the site reconnects.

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

### Start Syncthing at a site

1. Run the `extend` Job on each site if `state/syncthing` is new to its drive
   (see "Add a directory").
2. Set `syncthing.sites.<site>.enabled: true` with an empty `deviceID`, and
   sync. The pod creates the identity on the drive, logs
   `new identity for site <site>: <ID>`, and stops.
3. Record the ID as `syncthing.sites.<site>.deviceID` and sync. With both
   IDs recorded, the sites pair and synchronize.

### Add a directory or a writer

1. Add the entry to `directories`, for a service source with its `writer`
   and `policy`: `{ path: backups/example, writer: home, policy: default }`.
2. Set `sites.<site>.extend: <new token>` for every site, then sync. Each
   Job creates the directory and its marker on its drive, adopting an empty
   directory without one, and refuses a populated path without its marker.
   Check the logs, then remove `extend`.
3. Syncthing restarts with the new folder at both sites: send only at the
   writer, receive only elsewhere.

The collector writes only to its folder at the writer site, staging under
`.staging` and publishing by rename.

### Move a writer

Switching a folder's direction carelessly can publish the old destination's
local edits as authoritative. To move `backups/example` from home to the
university:

1. **Stop** the collector at home and wait for any run in progress to finish.
2. **Compare.** At home, the folder is `idle` and the university's
   completion is 100%
   (`GET /rest/db/completion?folder=backups-example&device=<university ID>`).
   At the university, `needTotalItems` and every `receiveOnlyChanged*` count
   are 0. Drift means someone changed the destination: inspect it (below)
   before going on.
3. **Switch** in one commit: `writer: university` and the collector's
   placement. Both pods restart with the types swapped.
4. **Verify** that the university shows `sendonly`, home `receiveonly`, both
   `idle` with no drift, then start the collector at the university.

### Inspect receive-only drift or a conflict

Drift (`localChangedFiles` above 0) means a receive-only copy was edited.
The change stays at that site; the writer's copy is untouched. List the items
with `GET /rest/db/localchanged?folder=<id>`, find out who changed them and
why, and copy out anything worth keeping. Only then decide, with the owner,
whether to revert the destination to the writer's copy. A conflict copy is
reconciled by Emilie, who keeps the right content and deletes the copy; the
deletion synchronizes.

### Stop Syncthing at a site

Set `syncthing.sites.<site>.enabled: false`. The Deployment and Service go;
the identity, index and data stay on the drive, and re-enabling resumes with
the same identity. The other site keeps working and catches the site up when
it returns.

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
```

The held replacement pods start within one `guard.interval`. A pod that
tripped during a partition and could not delete itself is still frozen:
delete it (`kubectl -n research-archive delete pod <pod>`) so its controller
starts a fresh one.

Error counters stay nonzero until reset (`btrfs device stats -z`, from a
privileged maintenance pod). The guard refuses a drive with recorded errors.

### Validate the guard on a site

Set `sites.<site>.guardTest: true`. The writer appends to
`data/archive/.guard-test/<site>` every 5 seconds. A trip stops it and holds
the pod not-ready. Turn it off afterwards.

### Inspect snapshots

```bash
kubectl -n research-archive exec deploy/research-archive-snapshots-<site> -c snapshots -- \
  python3 /snapshots/archive_snapshots.py plan      # every root: keep/delete/refused
kubectl -n research-archive exec deploy/research-archive-snapshots-<site> -c snapshots -- \
  python3 /snapshots/archive_snapshots.py status    # maintenance/snapshots.json
```

`plan` is btrbk's dry run, as the runner verifies it. It deletes nothing.

### Restore a file

Copy it out of `snapshots/<root>/<point>/` under a new name, check it, then
replace the live file if appropriate. The replacement synchronizes like any
other edit. History is read-only, so nothing is ever restored in place.

### Change a policy

Edit `policies` or a directory's `policy`, and preview the new retention
before syncing, because the next capture prunes by it. Render the chart and
copy the `btrbk.conf` from the `research-archive-snapshots` ConfigMap, then:

```bash
kubectl -n research-archive exec -i deploy/research-archive-snapshots-<site> -c snapshots -- \
  sh -c 'cat > /tmp/new.conf && SNAPSHOT_BTRBK_CONFIG=/tmp/new.conf python3 /snapshots/archive_snapshots.py plan' \
  < btrbk.conf
```

A new root needs `extend` first (see "Add a directory or a writer"). Making
a populated ordinary directory its own root is a data migration with writes
and synchronization paused; `extend` refuses it.

### Resolve a refused prune

`pruneError` names the entry that failed a check. Inspect it from a
privileged maintenance pod: an entry that is not this root's snapshot
belongs elsewhere or was placed by hand. Move or delete it there with
`btrfs subvolume delete` (never `rm -rf` on a snapshot), and pruning resumes
at the root's next capture.

### Stop snapshots at a site

Set `snapshots.sites.<site>.enabled: false`. History and status stay on the
drive; re-enabling resumes with one catch-up capture per root.

### Validate snapshots off the cluster

```bash
python3 fixtures/snapshots/drive.py
```

builds `images/btrbk`, renders the chart, and runs its runner, `btrbk.conf`
and guard against a loop-mounted Btrfs laid out by the initializer, in a
container with no network, as root in group 3000 with only the runner's
three capabilities. It checks scheduling, catch-up and unique names,
staging removal, overwrite and delete recovery, nested roots, interrupted
captures, a failed capture suppressing its prune, refusal of a foreign
snapshot, retention against dated points across month and year boundaries
for every policy, read-only access, scrub pause, resume and restart, the
lock against a second runner, and SIGTERM. It needs Docker with privileged
containers, Helm and PyYAML, and takes about two minutes. Run it after
changing the snapshot templates, values, runner or image.

### Validate Syncthing off the cluster

```bash
python3 fixtures/syncthing/peers.py
```

runs the chart's rendered Syncthing configuration, setup script and reporter
as two isolated Docker peers, and checks identity handling, pairing,
partitions and reconnection, conflicts, delete versus edit, receive-only
drift, missing markers, the local-only paths and Mac content. It needs
Docker, Helm and PyYAML, touches nothing else, and takes about 15 minutes
(most of it waiting out a silent partition). Run it after changing the
Syncthing templates, values or image.
