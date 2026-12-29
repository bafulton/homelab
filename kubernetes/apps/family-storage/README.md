# Family storage

The household's replicated, versioned file store: one encrypted 4 TB Btrfs
drive at each site, home (`gmktec`) and university (`research`), holding the
same current files. Its first contents are Emilie's research archive and the
household's backups, including her HPC clusters. This
chart exposes each drive as retained, node-pinned volumes, ships the guard
that every consumer of a drive runs, synchronizes the drives with Syncthing,
keeps each drive's own read-only history with scheduled Btrfs snapshots, and
shares both with Macs over SMB. Start with the [Finder and offline recovery
guide](../../../docs/family-storage-recovery.md). A copy is stored as
`RECOVERY.md` on each encrypted disk outside the shares. Refresh those copies
when changing the recovery procedure.

The [family storage map](../../../docs/family-storage-map.md) shows the
disks, drives, Finder shares, grants, history and data flows at a glance.

## Logical drives

`diskGroup` names the collection of physical disks backing this installation.
The commissioned group `primary` has one member per site in `sites`. The
current workloads and recovery tooling support this group only. Adding
another group or changing the replica count requires provisioning, placement,
peer, network policy and recovery work first. A drive cannot silently fall
back to a different group.

`drives` is the catalog. Each entry describes one independently authorized
Btrfs subvolume per member, sharing free space with other drives. No size
reservation is required. For example, a future private collector could use
this entry after provisioning the drive.

```yaml
- id: example-export
  name: Example
  path: backups/emilie/example
  diskGroup: primary
  owners: [emilie]
  users: {emilie: ro}
  services:
    - {login: exampleexporter, uid: 3004, site: home, access: rw}
  writer: home
  policy: none
```

- **Identity.** Keep `id` and `path` stable. The ID identifies the Syncthing
  folder. The path under `data/` identifies the guarded root, folder marker,
  snapshot schedule and history. Rename the display `name` independently.
  Roots cannot overlap. The private `state/syncthing` directory is implicit.
- **Permissions.** Owners are responsible for the drive. They receive no
  implicit access. Only explicit grants to users or site-specific service
  accounts authorize access. Omitted grants mean no access. A single-writer
  drive allows human readers only and service writes only at its writer site.
- **Application access.** SMB is the sole external file interface. Only
  storage components mount the disk claims. A service grant creates a dedicated SMB
  login for one drive at one site. Grant network access separately. Never hand an integration the
  storage PVCs, guard credentials or a person's password. Only the designated publisher can
  enter `.staging` on its private share.
- **Finder access.** Emilie mounts Archive and Backups separately. Backups
  groups the signed-in person's service and HPC cluster drives. Group only compatible permissions. No cross-share
  copy optimization is required. Nextcloud should use authorized SMB views.
- **History.** Pick a named policy or `none`. The initializer receives a
  nonempty policy name even for `none`, so it still creates a subvolume.
  Disabling history stops capture and pruning and preserves existing points.
  Scrubbing continues. Preview retention before re-enabling or shortening it.
- **Replication.** Omit `writer` for two-way sync or choose a single writer
  site. External collectors run independently. Never infer their remote
  write permissions from internal replication.

## Interfaces

| | home | university |
|--|--|--|
| Node (`nodeSelector` `kubernetes.io/hostname`) | `gmktec` | `research` |
| Talos volume | `archive` (`u-archive`) | `archive` (`u-archive`) |
| Mount path on the node | `/var/mnt/archive` | `/var/mnt/archive` |
| Drive claim (top level) | `family-storage-home-drive` | `family-storage-university-drive` |
| Data claim (`data/` subvolume) | `family-storage-home-data` | `family-storage-university-data` |
| History (drive claim, read-only) | `snapshots/` | `snapshots/` |

- **Ownership:** everything under `data/` belongs to uid `3000`, gid `3000`
  (`owner` in values.yaml) on both drives. Consumers run as that user.
- **Namespace:** `family-storage`. The claims are namespaced, so consumers
  live in this chart.
- **Drive claim users:** the guard (read-only), the initializer, the
  snapshot runner (writable, the only one), and history readers such as
  Samba (read-only, `subPath: snapshots/<path>`).
- **Snapshot policies:** `policies` in values.yaml, by name. Each snapshot
  root's history is `snapshots/<path>/` on its drive (see "Snapshots").
- **PodSecurity:** the namespace enforces `privileged`, for the snapshot
  runner alone. Besides the runner, only Samba adds capabilities beyond the
  guard's `KILL`: `SETUID`, `SETGID` and `NET_BIND_SERVICE`.

### Drive layout

```text
/var/mnt/archive/                Btrfs top level (subvolid 5): drive claim
├── .archive-identity            site=<site>, filesystem=<uuid>; read-only
├── data/                        subvolume: data claim
│   ├── archive/                 subvolume (policy default), sync root, both sites write
│   │   └── .archive-folder      path=archive
│   ├── backups/<user>/          plain directory per user
│   │   └── <service>/           subvolume (policy backups), one writer site
│   └── state/syncthing/         Syncthing identity, index, API key; never shared
├── snapshots/                   history, root:3000 0750 (the archive group reads it)
│   ├── .incoming/               captures in progress; root only, never shared
│   ├── archive/archive.20261225T150000+0000     read-only snapshots of data/archive
│   └── backups/<user>/<service>/<service>.<time>
└── maintenance/                 the snapshot runner's status and scrub progress; root only
```

## The guard contract

A consumer of a drive must not write, serve, prune or sync unless the drive
is the right one, mounted and healthy. Every consumer pod:

1. sets `shareProcessNamespace: true` and `serviceAccountName: family-storage-guard`,
2. adds the guard as its first init container:
   `{{ include "family-storage.guard" (dict "root" $ "site" "<site>" "folders" (list "<path>" ...)) }}`,
3. adds `{{ include "family-storage.guardVolumes" "<site>" }}` to its volumes,
4. mounts the data claim only through a `subPath` for each folder it listed,
5. defines no liveness probe (readiness probes are fine), so kubelet never
   replaces a frozen process with a fresh one, and
6. is pinned (by node and by the drive-ready label) with `{{ include "family-storage.placement" (dict "root" $ "site" "<site>") }}`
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
- The site's key in the `family-storage-guard` ConfigMap is `enabled`.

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
   `family-storage-guard` ConfigMap. It retries until the API server is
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
Syncthing device (`family-storage-syncthing-<site>`), paired only with the
other. History is not Syncthing's job: its versioning is off, and each drive's
snapshots keep earlier versions.

### Folders

Every logical drive is one Syncthing folder. The ID stays stable across display name changes.

| Folder ID | Path | home | university |
|--|--|--|--|
| `archive` | `archive` | send and receive | send and receive |
| `backups-<user>-<service>` | `backups/<user>/<service>` | send only at the writer site | receive only |

The [family storage map](../../../docs/family-storage-map.md#logical-drives)
lists every drive with its writer site.

Archive sets `fsWatcherTimeoutS: 3600` at both sites. Syncthing normally
batches changes for 10 seconds. For a file that keeps changing, its default
one-minute timeout can trigger repeated hashing of a growing upload. Archive
lets the watcher wait up to an hour for writes to settle. This can also
delay deletions. The independent hourly rescan can still encounter an
unfinished upload. Other drives use Syncthing's default timeout.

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
| `.staging` (any depth) | Collector work that is not ready to publish (see [Service mounts](#service-mounts)) |
| `/.guard-test` | The guard's validation writer |

History and application state never enter a folder at all: snapshots are
outside `data/`, and Syncthing's own state is in `data/state`, which is no
folder. Syncthing also keeps its in-flight `.syncthing.<name>.tmp` files
local, and never synchronizes `.stignore` itself. File shares should hide `.stignore`,
`.archive-folder` and `.syncthing.*.tmp`.

A peer does not receive a multi-file change atomically. Readers at the peer
verify a run before trusting it, with the run's manifest or the store's own
check (see [Service mounts](#service-mounts)).
A completion marker can arrive before the data.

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
kubectl -n family-storage exec deploy/family-storage-syncthing-<site> -c syncthing -- cat /state/home/apikey
kubectl -n family-storage port-forward deploy/family-storage-syncthing-<site> 8384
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
| folder | `needTotalItems`, `localChangedItems` | Pending work and receive-only drift including directories and symlinks |
| folder | `conflicts`, `conflictScanUnix` | Count and time of the last complete hourly conflict walk in a send-receive folder |
| folder | `conflictScanIncomplete` | An unreadable subtree interrupted the latest walk. Treat the count as unknown until a complete scan |
| folder | `errorAgeSeconds` | How long the oldest error has persisted. A file error ages only once the file stops changing |
| peer | `peer`, `peerDevice`, `connected`, `address`, `startedAt` | The other site's connection |

Only the SigNoz scraper is admitted on the reporter's TCP 9090. Its
`/metrics` response contains `family_storage_*` gauges by site and drive ID.
The reporter reads the local API once per minute. Scrapes reuse that sample.

Before switching sites, check both `sync_observed_seconds` timestamps and
`peers_connected`. Missing observations, samples over 15 minutes old or
incomplete conflict walks mean status is unknown. Check `sync_problem`,
`sync_busy`, `pending_items` and `pending_bytes` at both ends. Even zero
backlog covers only scanned changes. Close writers, verify the destination
and eject the old mount before reconnecting.

A sync warning calls for the reporter log on that site's Syncthing pod.
Keep competing copies and investigate drift before reverting anything.
For an unavailable deployment, check the disk guard and node first.
For space warnings, check free space at both sites before importing more
data. Each site keeps its own snapshot history.

Syncthing's own [metrics](https://docs.syncthing.net/users/metrics.html)
are on the same private listener at `/metrics`, with the API key:
`syncthing_connections_active`, `syncthing_model_folder_state`,
`syncthing_model_folder_summary` (`scope` `global`/`local`/`need`),
`syncthing_model_folder_conflicts_total` and
`syncthing_protocol_{sent,recv}_bytes_total`. Receive-only drift appears only
in the REST API (`GET /rest/db/status?folder=<id>`, `receiveOnlyChanged*`),
which the reporter reads.

## Snapshots

Each site's `family-storage-snapshots-<site>` runner keeps that drive's
history: it captures each snapshot root on its policy's schedule, prunes the
root's points by its policy, and scrubs the filesystem monthly. It is a
guarded consumer, so it stops with the guard, and it needs no API server,
controller or network once running. Its schedule comes from the snapshots
already on the drive, so through a partition from home it keeps capturing,
and after a restart it catches up.

### Policy roots and history

Each drive with a named schedule has its own history. Ordinary directories
inherit it. Keep drives separate because Btrfs snapshots stop at nested
subvolumes. These are the commissioned roots.

| Root | Policy | History |
|--|--|--|
| `archive` | default | `snapshots/archive/archive.<time>` |
| `backups/<user>/<service>` | backups | `snapshots/backups/<user>/<service>/<service>.<time>` |

Available schedules (default, backups and working are active):

| Policy | Capture | Keeps |
|--|--|--|
| `default` | hourly | every hour for 3 days, one per day for 90 days, one per month for 2 years (`72h 90d 24m`) |
| `backups` | daily | one per day for 14 days, one per month for 12 months, one per year for 5 years (`14d 12m 5y`) |
| `working` | daily | one per day for a week (`7d`) |
| `archive` | daily | daily for a week, weekly for 26 weeks and monthly for five years (`7d 26w 60m`) |

`<time>` is the capture's UTC time, `YYYYMMDDTHHMMSS+0000`, unique per root.
Every point is a read-only subvolume: no user, owner or root can write,
delete or rename inside it. Files keep their owner (`3000:3000`) and modes.
`snapshots/` and the per-root directories are `root:3000`, mode 0750.
`snapshots/.incoming` and `maintenance/` are root-only.

Samba should mount only each authorized history path read-only with
`subPath: snapshots/<path>`. Keep `.incoming` inaccessible. Nextcloud
reads through Samba. Only names matching `<leaf>.<time>+0000` are points.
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
from `drives` and `policies` as one local-only section per root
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
  as for the current policies, the newest point is the minimum kept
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
a link and never followed. A collector that stages publishes by renaming out
of `.staging` within one root (a rename across roots crosses subvolumes and
fails).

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

The runner writes counters into a memory volume. Only the metrics sidecar
serves them on port 9090. It has no disk mount or API token. SigNoz reads
`family_storage_maintenance_observed_seconds`, free bytes, Btrfs device
errors, last scrub success and latest snapshot times by site and drive.
History-disabled drives emit no snapshot series. Investigate any missing
site after 15 minutes. Keep the absence rules in values.yaml aligned with
the two site names. Check the guard and Samba readiness on an unavailable
deployment. A ready TCP socket alone cannot prove remote authentication.
Compare the actual private addresses from a Mac if Finder fails.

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

## File sharing

Each site runs one Samba server, `family-storage-samba-<site>`, a guarded
consumer of its drive. A Mac connects to its own site's tailnet endpoint and
sees each share as one drive in Finder. The two sites serve the same shares
and accounts, each from its own drive, so the university keeps serving while
it is cut off from home.

### Shares

`samba.shares` maps Finder names to lists of logical drive IDs. Each
entry can override the folder label with `as`. Account access always
comes from the corresponding drive's `users` map. A person's view
contains only mounts for their grants, including history. Use the exact
lowercase account name when connecting. Samba substitutes the session
username (`%U`) into the share path. Only configured local logins are
accepted. Do not introduce guest access, alias mapping or external
authentication that could decouple the login from the account.

Each share holds one folder per drive the person is granted, named by the
drive's `name`, and their history beside it:

```text
Backups/
├── <drive name>/
└── Earlier Versions/<drive name>/
```

The [family storage map](../../../docs/family-storage-map.md#finder-grouping)
shows every share's folders.

Cross-share copies may travel through the Mac. Copy first and verify
the destination before removing originals.

- **Share roots:** each share's root is a generated skeleton of root-owned
  directories. Every share acts as the archive owner (`owner.uid`), who
  cannot write to them, so nothing can be saved, renamed or deleted beside
  the folders. Folders cannot be renamed or removed either: each is a mount.
- **Writable shares:** writable mounts are limited to drives that synchronize
  both ways (no `writer`). A write to a receive-only copy would
  stay at that site.
- **Read-only shares:** a read-only share is read-only in Samba and in every
  mount, and Finder shows it read-only.
- **History:** every `Earlier Versions` folder is a read-only mount of
  `snapshots/<path>`, whose points are read-only subvolumes. Within a
  writable share, Samba cannot mark one folder read-only, so Finder shows
  the old files as writable and refuses each write, rename or delete with a
  permission error. Restoring is a copy out of `Earlier Versions`, under a
  new name or over the current file.
- **Never shown:** folder markers, `.stignore`, Syncthing's in-flight
  `.syncthing.*.tmp` files, `.staging`, `.guard-test` and `.incoming`, at
  any depth. `state/`, `maintenance/` and the drive's top level are never
  mounted. A symlink resolves only inside its own share (`wide links = no`),
  so one pointing elsewhere on the drive or the server does not appear.
- **Mac content:** Finder metadata and tags are kept as `user.*` extended
  attributes, and resource forks in `._<name>` files beside each file
  (`fruit:resource = file`). Syncthing carries both between sites. Packages
  such as apps and `.rtfd` documents copy whole, and a signed app copied
  back to a local disk still verifies. Characters a Mac allows but Linux
  does not (`:`, `?`, `*`) are stored mapped and shown unchanged.

Samba starts only when every history directory it shares already exists, so
the kubelet never creates one on the drive. Drives with `policy: none` get no history mount.

### Accounts

One account per person, the same at both sites: `samba.users`, with each
password a key of the `family-storage-samba-accounts` Secret, from
Bitwarden (`bitwarden-secret` in values.yaml). Each person signs in as
themselves, and the share then acts as the archive owner, so files keep one
owner whoever wrote them. Accounts are rebuilt in memory from the Secret on
every start, so a site authenticates with no API server or network beyond
its own tailnet proxy. There are no guests, no anonymous access and no SMB1.
The Mac keeps the password in Keychain, one entry per endpoint.

To authorize another reader, add the local account and secret at both sites,
then grant `ro` on just the selected drive. Inspect the enabled render for
both live and history mounts, and verify access after rollout. To revoke,
remove the drive grant and verify the old server sessions have ended on
**both** sites. During a partition, an isolated site may keep its old grants
until it receives the update. Remove network access separately when needed.

Do not enroll a non-household researcher in the household role for SMB.
That role also grants access to household devices. Review a separate
tailnet grant limited to the file endpoints on TCP 445 first. Add the SMB
account only for the needed drives. Collectors have their own
identities and permissions, independent of a person's SMB account.

### Service mounts

Each `services` entry gives a unique machine login one hidden SMB share
(`svc-<login>`) on its named site. Open `Files` for the live drive. The share root
is a read-only skeleton with no history. This lets Samba disconnect cleanly
without extra privileges on the private drive. Both Samba and the container mount enforce read-only grants.
Slurm uses `svc-slurmarchive` at university, and anticommute-backup uses
`svc-anticommutebackup` there. Each site's server accepts SMB from its own
node, because the SMB CSI node plugin (on research and gmktec) mounts as
the host. A client that mounts a share runs on that site's node, so its
traffic stays on the machine with the disk. The network rule alone cannot
identify an individual Slurm user.

External Secrets generates one password per login with `CreatedOnce`.
Samba setup reads it from the projected volume. The static PV names the
same `family-storage-smb-<login>` Secret for CSI node staging. Keep it in
this namespace, outside client pods. To rotate or withdraw access, drain
users of the mount, unstage it, then replace or revoke the account and
check the server before remounting. Removing the share preserves the data.

For each integration, configure a site and one login per required drive.
Use `family-storage-samba.family-storage.svc.cluster.local` for the default
(`samba.defaultSite`, currently home) or the explicit site Service below.
The default is a DNS alias, never failover. Pin publishers and disconnected
clients to their granted site. Prefer the site-specific Service FQDN for
new CSI mounts. The SMB CSI node plugin resolves cluster names such as
`family-storage-samba-<site>.family-storage.svc.cluster.local` using
`ClusterFirstWithHostNet`. Verify the first mount from the site's node plugin. Use
the site's fixed ClusterIP if staging must work without cluster DNS.
A partition can leave existing jobs and storage processes running. New
Kubernetes pods still require a working control plane to be scheduled.
A second drive or site needs a separate grant and credential. Grant history
separately through a human view if needed. Service logins see only live data.

For a native SMB client allow TCP 445 in both charts' `network-access`
rules. Under the chosen samba site's ingress use a `pods` peer matching the
client namespace and stable workload labels. Mirror that on client egress
with namespace `family-storage`, `app.kubernetes.io/name: family-storage-samba`
and `archive.homelab.io/site: <site>`. Use a dedicated namespace with trusted
workload creators. Do not give agent workloads Secret or PVC access. Prefer
the prebound Retain PV pattern in [Slurm](../slurm/templates/archive.yaml)
for CSI clients. CSI traffic originates on the host, and each site admits
only its own node's. Slurm grants **all researchers** RW on live
Archive, including deletion. Revisit before enrolling another researcher.

### Native clients

An application that speaks SMB itself, rather than through a CSI mount,
holds its logins' passwords in its own namespace. Name it under
`samba.clients` with its namespace and the ServiceAccount its External
Secrets store authenticates as, then add `client: <name>` to each of its
service entries. The chart renders a `family-storage-client-<name>` Role
that can `get` exactly those logins' `family-storage-smb-<login>` Secrets,
bound to that ServiceAccount. The client copies each with a Kubernetes
`SecretStore` (`remoteNamespace: family-storage`), as Gameplane does for its
CA.

```yaml
drives:
  - id: archive
    services:
      - { site: home, login: ncemiliearchive, uid: 3013, access: rw, client: nextcloud }
samba:
  clients:
    nextcloud: { namespace: nextcloud, serviceAccount: nextcloud-smb-credentials }
```

A login still opens one drive at one site (`svc-<login>/Files`, live data
only), and `ro` is enforced by Samba and the share mount. Add the client's
pods to that site's Samba ingress. Rotating or revoking a login follows
"Rotate or revoke" below. Removing `client` also removes the read grant,
but the copy in the client's namespace stays until its ExternalSecret is
deleted.

**Publish.** Allow one RW login on a writer drive. Connect to `svc-<login>/Files`.
A failed run loses nothing: the drive keeps what it held before the run and
what the run had already stored when it failed. Each collector writes in the
way that does this for its source, and skips unchanged content. Two patterns
cover most sources:

- **Whole exports**, such as an archive that replaces the previous one: build
  the run in `.staging/<unique-run>/`, keep the parts that finished so a
  retry resumes from them, validate the files against a manifest of lengths
  and checksums, then rename the directory to a new final name within the
  share. The last good run stays until the new one verifies.
- **Incremental stores**, such as a git repository per project: update in
  place. Git writes objects before it moves a ref, so a failed fetch keeps
  the previous state and every project already fetched. Fetch with
  `--no-write-fetch-head` so an unchanged run writes nothing.
- **Mirrored trees**, such as an HPC cluster's directories: copy new and
  changed files in place without deleting, keep partial transfers in
  `.staging`, and move files gone from the source to a dated folder instead
  of deleting them ([collector](../../../charts/collector/README.md)).

Syncthing ignores staging and the snapshot runner strips it before sealing.
A remote copy or a snapshot can catch a run in progress, so readers verify it
first (the manifest, or `git fsck`) and fall back to the previous snapshot.
Report failure and retry instead of reading partial data.

**Rotate or revoke.** Stop the consumer and unmount first. For rotation,
replace the login and UID in the grant and update the client's Secret reference
and share together. Recreate a static PV with Retain if its source changes.
For revocation remove the grant and its unused network rules. Wait for the
affected Samba rollout and check `smbstatus` in the smbd container, the old
login must have no session and no accessible share. Check each granted site,
including after a partition. Confirm the old generated Secret is gone.
Resume only after a fresh connection has exactly the intended access. Never
delete drive data to uninstall a client.

### Endpoints

| | home | university |
|--|--|--|
| Private DNS (TCP 445) | `storage-home.catfish-mountain.com` | `storage-university.catfish-mountain.com` |
| In-cluster Service | `family-storage-samba-home` | `family-storage-samba-university` |
| Fixed ClusterIP | `10.96.0.222` | `10.96.0.223` |

The tailnet Services are tagged `tag:k8s-archive`. The
[tailnet policy](../../../opentofu/tailscale/README.md) gives TCP 445 on that
tag to `group:role-household`, and Samba's
accounts decide which share each person opens. Each endpoint's proxy is
pinned by a ProxyClass (`family-storage-<site>`) to its site's node, with
the archive's outage tolerations and `node-bound` priority, so a site's
endpoint runs on the same node as its Samba and drive. Samba admits only its
own proxy and approved clients (`network-access` in values.yaml). Nothing listens on the LAN or
the internet.

In Finder, use `smb://storage.catfish-mountain.com` everywhere. Add a
share name such as `/Backups` to skip the picker. The [private DNS
zone](../../infra/coredns/README.md) points the default at home. Site names
select a replica deliberately. Use one name per session.

Applications select the default or an explicit site through configuration
and use the corresponding in-cluster SMB Service. For example, a Slurm
integration should select university to reach the copy on research.
Keep private access scoped to the intended user even on shared compute.
Home is the default access point. Editable drives still take writes at
either site. A drive with a designated writer keeps that restriction.

Close files, check convergence and eject before switching sites. The servers
have independent file locks and histories. Never silently redirect an active
writer to a different replica.

## Operations

### Measure relayed archive traffic

From the repo root with kubectl access to the proxy pods, run either command.
The sampler reads existing Tailscale counters twice and needs no deployment.

```sh
python3 scripts/archive-derp.py home --seconds 30
python3 scripts/archive-derp.py university --seconds 30
```

In SigNoz, open **Family Storage → Site connectivity**. Each line shows the
percentage of bytes that crossed DERP over five minutes for one site's SMB
proxy, aggregated across clients. Read inbound for uploads and outbound for
downloads. A connection can use different paths in each direction. The
denominator includes direct IPv4, direct IPv6 and peer relay bytes, so a zero
DERP share alone cannot prove a direct path. These are tunnel counters, not
file progress. An idle proxy or missing data leaves a gap.

**Rollout** — Schedule the initial [metrics change](https://tailscale.com/docs/kubernetes-operator/manage-and-configure/expose-metrics)
outside active transfers. Changing the ProxyClass pod template can reconnect
SMB clients at both sites. After rollout, check for
`tailscaled_inbound_bytes_total` and `tailscaled_outbound_bytes_total` with
`signoz_k8s_name="family-storage-proxy"` and the expected
`signoz_k8s_instance` for each site. Compare the panels with a five-minute
sample during a steady transfer. If samples show traffic but the panels stay
empty, check scraper discovery, labels and TCP 9002 access before interpreting
the result. Reverting the template can also interrupt transfers.

### Take a disk offline or replace it

1. Close files and eject Finder shares. Stop publishers, drain any jobs that
   depend on the site and unstage SMB clients. Compare the two fresh reporter
   samples and verify the other copy. Save any local-only history you need.
2. Disable the site's Samba, Syncthing and snapshot workloads in Git while
   keeping the site and retained volumes declared. Verify the pods are gone.
   For physical removal, use a controlled node shutdown after draining its
   workloads and detaching Longhorn volumes. Never unplug a mounted disk.
3. For a missing disk leave the guard latched. For corruption or scrub errors
   preserve the media and compare a verified independent copy before repair.
   A returning healthy original follows the replug procedure below.
4. For a replacement verify the physical ID and keep the original. Review
   the exact target before blank-media provisioning. Generate a fresh
   recovery key, store it offline, update the Talos selector and filesystem
   UUID, and initialize only the blank disk. Restore the recovery note.
   Seed live files from a verified source with writers stopped, preserving
   the new markers. Pair the new device and verify convergence, history and
   access before resuming clients. Never send an empty replacement as the
   authority. For a future NAS move, export dated history separately and
   keep the originals until a restore works on the replacement.

### Initialize a blank drive (once per drive)

After Talos has formatted and mounted a new drive:

1. Read the filesystem UUID: `talosctl -n <node> get discoveredvolumes -o yaml`
   and use the `uuid` of the `dm-*` volume whose parent is the archive
   partition. Set `sites.<site>.filesystemUUID`.
2. Set `sites.<site>.enabled: true` and `sites.<site>.initialize: <new token>`, then sync.
3. The `family-storage-init-<site>-<token>` Job refuses a drive that is not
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

### Add, retire or move a logical drive

1. Choose an unused ID and path. Check both disks for existing data and
   history. Never reuse a retired ID or path for unrelated content.
   Add a drive like the example above without service grants. Check the
   rendered folder IDs, directions and retention before syncing.
2. Schedule a maintenance window. Pause clients, jobs, Syncthing and snapshot
   runners on both sites before extending the layout. Verify they have stopped.
   The storage claims stay in place. Keep each physical site enabled.
3. Set a fresh `sites.<site>.extend` token at each site. Verify both Jobs
   succeed, then remove the tokens. Never use `initialize` on these disks.
   Confirm subvolumes, markers and ownership before resuming the runners.
4. Verify convergence, local history where enabled and access controls before
   granting service access. A collector writes so that a failed run loses
   nothing (see [Service mounts](#service-mounts)). Consumers must tolerate
   partial delivery at the peer.
5. To retire, revoke access and stop consumers first. After convergence and
   a verified inventory, remove the entry. This drops sync and snapshot
   configuration without deleting files or snapshots. Restore the same
   declaration with writers paused to roll back. Verify both copies before
   resuming. Treat path, ID or placement changes as data migrations.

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

### Start Samba at a site

1. Create one Bitwarden secret per account holding its password, and list
   them under `bitwarden-secret` as `family-storage-samba-accounts`, one
   key per `samba.users` name.
2. Make sure every shared folder and its history directory exist at the
   site (the snapshot runner creates `snapshots/<path>/` with the first
   capture).
3. Set `samba.sites.<site>.enabled: true` and sync. The `setup` init
   container logs `samba: ready for site <site>`; it stops with the missing
   path or account otherwise.

### Add a folder to a share

Provision the logical drive first. Wait for its first snapshot when history
is enabled. Add `{drive: <id>, as: <label>}` to the desired `samba.shares`
list. Check each user's grant. The site rolls Samba to change the mounts,
so close open files first.

### Change a password

Update the person's Bitwarden secret. Within a minute the Secret refreshes
and Reloader restarts Samba at both sites; open connections drop and ask for
the new password, which the Mac then keeps in Keychain.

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

Read the reason with `kubectl -n family-storage get configmap family-storage-guard -o yaml`.
Inspect the drive and its node before doing anything else. For a pulled or
replaced drive, read the Talos volume status. For I/O or checksum errors,
read the kernel log and `btrfs device stats`. A replacement drive is a new
drive: format it and initialize it, and never copy markers onto it. When the
drive is right:

```bash
kubectl -n family-storage patch configmap family-storage-guard \
  --type merge -p '{"data":{"<site>":"enabled"}}'
```

The held replacement pods start within one `guard.interval`. A pod that
tripped during a partition and could not delete itself is still frozen:
delete it (`kubectl -n family-storage delete pod <pod>`) so its controller
starts a fresh one.

Error counters stay nonzero until reset (`btrfs device stats -z`, from a
privileged maintenance pod). The guard refuses a drive with recorded errors.

### Validate the guard on a site

Set `sites.<site>.guardTest: true`. The writer appends to
`data/archive/.guard-test/<site>` every 5 seconds. A trip stops it and holds
the pod not-ready. Turn it off afterwards.

### Inspect snapshots

```bash
kubectl -n family-storage exec deploy/family-storage-snapshots-<site> -c snapshots -- \
  python3 /snapshots/archive_snapshots.py plan      # every root: keep/delete/refused
kubectl -n family-storage exec deploy/family-storage-snapshots-<site> -c snapshots -- \
  python3 /snapshots/archive_snapshots.py status    # maintenance/snapshots.json
```

`plan` is btrbk's dry run, as the runner verifies it. It deletes nothing.

### Restore a file

Copy it out of `snapshots/<root>/<point>/` under a new name, check it, then
replace the live file if appropriate. The replacement synchronizes like any
other edit. History is read-only, so nothing is ever restored in place. On a
Mac, the same history is the share's `Earlier Versions` folder ("File
sharing"): drag the old file into `Archive`.

### Change a policy

Edit `policies` or a directory's `policy`, and preview the new retention
before syncing, because the next capture prunes by it. Render the chart and
copy the `btrbk.conf` from the `family-storage-snapshots` ConfigMap, then:

```bash
kubectl -n family-storage exec -i deploy/family-storage-snapshots-<site> -c snapshots -- \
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

runs the runner's regression checks, which CI also runs: it builds
`images/btrbk`, renders the chart, and runs the runner, `btrbk.conf` and
guard against a Btrfs on a loop device, with no network and only the
runner's three capabilities. Each check guards a key risk: staging never
reaches history and its removal never touches live data; a failed capture
prunes nothing; a foreign snapshot under a root's name stops the prune;
history stays read-only to the archive user; and btrbk's retention matches
its documented semantics for each policy across month and year boundaries,
with the prune deleting exactly the verified plan. It needs Docker with
privileged containers, Helm and PyYAML, and takes under two minutes.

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
