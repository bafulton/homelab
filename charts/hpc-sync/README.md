# HPC sync

Shared chart for two-way sync between a person's working files on an HPC
cluster and their drive in Finder's Clusters folder
([family-storage](../../kubernetes/apps/family-storage/README.md)). Each
cluster is its own app in `kubernetes/apps/<cluster>-sync`, with its own
login, key, storage grant and state. The runner image is
[`images/hpc-sync`](../../images/hpc-sync/Dockerfile).

The runner treats every cluster as one we do not run. It logs in to the
login node over SSH as the person, with a key used for nothing else, and
moves files with SFTP. It runs no program of its own on the cluster, so it
needs only what any cluster offers its users. Files it writes there belong
to that person, under the cluster's own permissions and quotas.

## How a run works

A CronJob starts a run every 15 minutes (`schedule`) and never two at once.
For each pair it runs [rclone bisync](https://rclone.org/bisync/) between:

- **Path1**, a directory on the cluster, through the system `ssh` client
  with the pinned host key. One multiplexed connection carries the run, so
  it authenticates once.
- **Path2**, a directory on the drive. The kubelet mounts the drive's hidden
  service share (`svc-<login>`) at one site, as in Slurm's Archive mount.
  The pod never holds the SMB password.

Changes on either side reach the other. family-storage's own replication
then carries the drive's changes to the other site. The connector writes at
one site only and never fails over, so a partition cannot create a second
writer.

The listings bisync compares against live on a state volume outside both
trees. The runner logs a JSON line for each pair (`pair_start`, `pair_done`
with exit code and duration) and for each safety stop, so the Job log shows
what happened.

## Safety behavior

The stops, resync and conflict handling below were checked with rclone
1.76.1. Recovery after an interrupted run is rclone's documented `--recover`
behavior. Rerun these checks with disposable pairs before deploying a new
rclone version.

| Situation | What happens |
|--|--|
| No listings (first run, lost state) | The run stops until `resync` is set to a new token |
| Resync | Creates missing roots and markers, then merges both sides without deleting anything. Where both sides have a file that differs, the newer wins and the other moves to backups |
| A root's `.hpc-sync` marker is missing (unmounted disk, moved directory, wrong host) | The runner stops that pair before bisync reads it. Nothing is read as a deletion, and the next run retries |
| More than `maxDeletePercent` of a side's files deleted | The run stops, and keeps stopping, until `force` is set to a new token |
| Both sides changed a file | The newer wins. The other is kept at both sides as `<name>.sync-conflict-<time>-<cluster>.<ext>`, which family-storage's conflict alert reports |
| One side edited, the other deleted | The edit wins and the file comes back |
| A run deletes or overwrites a file | The old version moves to `.hpc-sync/backups/<pair>/<run>/` at that side, kept for `backups.keepDays` |
| A run dies mid-way | The next run recovers without a resync. A stale lock expires after `maxLock` |
| Any stop | The Job fails, and the app's stale alert fires after two hours without a successful run |

The drive side also has family-storage's snapshots. The cluster side has
only the backups directory.

Changing `excludes` or a pair's `exclude` also stops the run until the next
resync, because bisync's listings were made under the old filters.

## Connecting a cluster

1. **Storage grant.** Add a `services` entry to the drive in
   `kubernetes/apps/family-storage/values.yaml`: the site the connector
   writes at, a new login and UID, `access: rw`. Note the site Service's
   fixed ClusterIP. The site's Samba must admit host mounts.
2. **Network path.** Allow the runner TCP 22 to the login node in the app's
   `network-access` values: `fqdns: [<login host>]` for a cluster on the
   internet, or the login pods for one in this cluster, which then admit
   the runner in their own app's rules.
3. **Host key.** Pin the login node's host key in `remote.hostKey`. Take it
   from the cluster's published fingerprints or from a login you have
   already verified, never from a first connection.
4. **App.** Create `kubernetes/apps/<cluster>-sync` with this chart,
   `local-storage` for the state claim on the connector's node,
   `network-access` and `signoz-alerts`. Copy
   [anticommute-sync](../../kubernetes/apps/anticommute-sync/values.yaml).
5. **Key.** Once Argo CD has created the app, read the generated public key:

   ```sh
   kubectl -n <cluster>-sync get secret <cluster>-sync-ssh \
     -o jsonpath='{.data.publicKey}' | base64 -d
   ```

   The person adds it to `~/.ssh/authorized_keys` on the cluster, limited to
   the SFTP server:

   ```
   restrict,command="/usr/lib/openssh/sftp-server" ssh-ed25519 AAAA... <cluster>-sync@homelab
   ```

   Use the cluster's SFTP server path (`ssh <login> 'grep -i sftp
   /etc/ssh/sshd_config'` shows it).
6. **First run.** Set `resync` to a new token. Watch the Job log, then check
   the pair's files in Finder, at the other site and on the cluster.

Pair roots on the cluster are relative to the login's home. A root must not
contain `.hpc-sync/backups`, so do not sync the whole home directory.

## Operations

- **Pause:** set `suspend: true`. A run in progress finishes.
- **Preview:** set `dryRun: true` to log what a run would change.
- **After a deletion stop:** check the deletions are intended, then set
  `force` to a new token. Restore unintended ones from the other side's
  backups or snapshots first.
- **After lost state or a filter change:** set `resync` to a new token.
- **Conflicts:** compare the `.sync-conflict-` copy with the file, keep
  what's wanted and delete the copy. The deletion syncs like any other.
- **Revoke:** suspend the app, remove the key from `authorized_keys` on the
  cluster, then follow family-storage's "Rotate or revoke" for the storage
  login. Removing the app leaves both trees and the backups in place.

Moving a file out of the drive in Finder deletes it on the cluster at the
next run, and the cluster's copy moves to its backups directory.
