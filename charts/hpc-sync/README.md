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

A run either syncs or stops without changing anything, and the next run
retries. The stops and conflict handling below were checked with rclone
1.76.1 against anticommute. Rerun those checks with disposable pairs before
deploying a new rclone version.

| Situation | What happens |
|--|--|
| Cluster unreachable (network, sshd) | The run stops before listing anything (`pair_error`, "cluster unreachable") and syncs normally once the cluster is back |
| Login refused (key removed, host key changed) | The same, logged as "login refused". It needs a person |
| Drive unavailable | The share does not mount, so the run never starts; it resumes when the drive is back |
| A root's `.hpc-sync` marker is missing (folder deleted in Finder or on the cluster, disk not mounted, wrong host) | That pair pauses before bisync reads it, so a missing tree is never read as deleted files. It resumes when the folder is restored |
| Files deleted on either side | The deletion syncs. The deleted copy at the other side moves to its backups |
| Both sides changed a file | The newer wins. The other is kept at both sides as `<name>.sync-conflict-<time>-<cluster>.<ext>`, which family-storage's conflict alert reports |
| One side edited, the other deleted | The edit wins and the file comes back |
| A run deletes or overwrites a file | The old version moves to `.hpc-sync-backups/<pair>/<run>/` at that side, kept for `backups.keepDays` |
| No listings (lost state) or a changed exclude | The run resyncs on its own: it merges both sides without deleting anything, and each file it overwrites goes to backups. A file deleted just before the state was lost comes back |
| A run dies mid-way | The next run recovers. A stale lock expires after `maxLock` |
| Symlinks on the cluster | Skipped: they stay on the cluster untouched and do not appear on the drive |

A new pair needs the `resync` token once, which creates both roots and
their markers. Runs never create a missing marker on their own.

The app's stale alert fires when no run has succeeded for two hours, so a
person hears about a stop that has not cleared up by itself. It does not
change what the runner does.

The drive side has family-storage's snapshots as well. The cluster side has
only its backups directory.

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

Pair roots on the cluster are relative to the login's home unless they start
with `/`. A root may be the home directory itself: the backups directory
(`~/.hpc-sync-backups`) is excluded from every pair.

## Operations

- **Pause:** set `suspend: true`. A run in progress finishes.
- **Preview:** set `dryRun: true` to log what a run would change.
- **A paused pair (`marker_missing`):** restore the folder, from the other
  side, its backups or a snapshot. If the deletion was intended, remove the
  pair from `pairs` and delete the other side by hand.
- **Recover deleted files:** copy them back from `.hpc-sync-backups/<pair>/<run>/`
  on the side they were deleted from, or from a drive snapshot.
- **Conflicts:** compare the `.sync-conflict-` copy with the file, keep
  what's wanted and delete the copy. The deletion syncs like any other.
- **Revoke:** suspend the app, remove the key from `authorized_keys` on the
  cluster, then follow family-storage's "Rotate or revoke" for the storage
  login. Removing the app leaves both trees and the backups in place.

Moving a file out of the drive in Finder deletes it on the cluster at the
next run, and the cluster's copy moves to its backups directory.
