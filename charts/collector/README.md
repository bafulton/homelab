# Collector

Shared chart for backup collectors: daily copies from a remote source into a
family-storage Backups drive
([family-storage](../../kubernetes/apps/family-storage/README.md)). Each
source is its own app in `kubernetes/apps/<source>-backup`, with its own
login, key, storage grant and schedule. The runner image is
[`images/collector`](../../images/collector/Dockerfile).

Two source types exist: `rsync`, a host reached over SSH, which is how HPC
clusters are backed up, and `overleaf`, one Overleaf account's projects
(see [Overleaf](#overleaf)). For `rsync`, the collector logs in as the person whose
files are copied, so the source's own permissions apply, and runs nothing
on the source but rsync's own server, which every cluster's transfer
documentation supports. The drive is read-only for people in Finder.

## How a run works

A CronJob starts a run once a day (`schedule`, `timeZone`) and never two at
once. For each path it:

1. Lists the source directory. If it is empty while its mirror is not, the
   path stops there (`source_empty`): that is a filesystem that is not
   mounted, and the mirror stays as it is.
2. Copies new and changed files into the path's folder with
   `rsync --recursive --times`. Nothing in the mirror is deleted. Each file is
   written in `.staging/rsync-tmp` at the drive root and moved into place
   once complete. A transfer that stops part-way leaves its partial file in
   `.staging/rsync-partial` beside it, and the next run resumes it.
3. Lists the whole source tree (`rsync --list-only`) and saves it as
   `.collector/manifests/<path>.txt`: every file, directory and symlink with
   its mode, size and time, and each symlink's target.
4. Moves whatever is in the mirror but no longer in that listing to
   `Removed/<date>/<path>/`, in its original place in the tree.

`.collector/status.json` records each path's last attempt, last success and
last error. The JSON log lines (`path_start`, `path_done` with files copied
and removed, `path_error`, `run_done`) say what each run did.

A failed run loses nothing. Copying never deletes, so the mirror keeps
everything from before the run and everything the run copied before it
stopped. Removal only moves files, and only after a complete listing. The
drive's snapshots (the `backups` policy: daily for 14 days, monthly for a
year, yearly for 5) keep earlier versions of changed files.

| Situation | What happens |
|--|--|
| Source unreachable | The path fails (`path_error`, "source unreachable") and the next run retries |
| Login refused (key removed, host key changed) | The same, logged as "login refused". It needs a person |
| Source directory missing or unreadable | The path fails without touching the mirror |
| Source directory empty, mirror not | The path stops (`source_empty`) |
| Files deleted or moved on the source | The old copies move to `Removed/<date>/`, and moved files are copied to their new place |
| Files changed on the source | The mirror gets the new version. Snapshots keep the old one |
| A file changes during the run | It is copied on the next run |
| A run is stopped (timeout, node restart) | Everything copied so far stays, and partial files resume |

The app's stale alert fires when no run has succeeded for 26 hours.

**Fidelity.** File contents, names, directories and modification times are
copied. Modes and symlinks are not: the share forces its own modes and cannot
hold symlinks. Both are in the manifest, so a restore can reapply them:

```sh
# Each manifest line: <mode> <size> <date> <time> <path>[ -> <target>]
grep '^l' .collector/manifests/home.txt     # symlinks and their targets
grep '^-..x' .collector/manifests/home.txt  # files executable by their owner
```

## Connecting a source

1. **Storage grant.** Add a Backups drive in
   `kubernetes/apps/family-storage/values.yaml` with `users: { <person>: ro }`,
   a `writer` site, and a `services` login with `access: rw` at that site.
   HPC collectors write at university, whose Samba admits the node's SMB
   mounts. Note the site Service's fixed ClusterIP.
2. **Network path.** Allow the collector TCP 22 to the source in the app's
   `network-access` values: `fqdns: [<host>]` for a source on the internet,
   or the source's pods for one in this cluster, which then admit the
   collector in their own app's rules.
3. **Host key.** Pin the source's host key in `remote.hostKey`. Take it from
   the source's published fingerprints or from a login you have already
   verified, never from a first connection.
4. **App.** Create `kubernetes/apps/<source>-backup` with this chart,
   `network-access` and `signoz-alerts`. Copy
   [anticommute-backup](../../kubernetes/apps/anticommute-backup/values.yaml).
5. **Key.** Once Argo CD has created the app, read the generated public key:

   ```sh
   kubectl -n <source>-backup get secret <source>-backup-ssh \
     -o jsonpath='{.data.publicKey}' | base64 -d
   ```

   Install it for the person's account on the source, limited to read-only
   rsync with `rrsync` (shipped with rsync) where the source allows it:

   ```
   restrict,command="rrsync -ro /" ssh-ed25519 AAAA... <source>-backup@homelab
   ```

   Some centers register keys through their own form instead of
   `authorized_keys`; follow theirs.
6. **First run.** Start one by hand and watch it:

   ```sh
   kubectl -n <source>-backup create job first --from=cronjob/<source>-backup
   kubectl -n <source>-backup logs -f job/first
   ```

   The first run copies everything, which can take far longer than a daily
   one. A source that limits session length may need it split across a few
   runs; each continues where the last stopped.

## Overleaf

`type: overleaf` backs up every project one Overleaf account can open, owned
or shared, as a git clone per project:

```
Projects.csv               every project: name, folder, owner, archived or
                           trashed, still on Overleaf, last backed up
Projects/<project id>/     the project's files, with its history in .git
```

Folders are named by project ID, never by name, so two projects with the
same name never share a backup. A project deleted on Overleaf keeps its
folder, marked "no" under On Overleaf.

**A run.** olcli lists the account's projects over its session cookie. Each
project then comes from Overleaf's Git integration (`git.overleaf.com`,
username `git`, the account's Git token), which carries Overleaf's own
history. A project where Overleaf refuses Git comes through olcli's git
remote helper instead, which commits a snapshot whenever a file changed. A
clone keeps the method it was made with. A project whose listing shows no
change since its last good fetch is not fetched at all, so a quiet day
sends one request and writes almost nothing.

A failed run loses nothing. A new project is cloned in `.staging` and
renamed into place whole. An existing one is fetched before anything moves,
and then fast-forwarded, so a failure leaves its previous state and every
project fetched before it. If the listing fails, the run still refreshes the
projects the last listing named; only new ones wait.

**Rate limits.** Overleaf limits each user to 30 project listings and 10
downloads of one project per minute (`services/web/app/src/router.mjs` in
[overleaf/overleaf](https://github.com/overleaf/overleaf)). The git bridge's
limit is not public; it answers HTTP 429 "Rate limit exceeded". A run lists
once and spaces its requests `pauseSeconds` apart, one project at a time. A
throttled project is retried `throttleRetries` times with a growing wait,
then left as it was for the next run.

| Situation | What happens |
|--|--|
| Session cookie expired or revoked | The listing fails and the run fails. Existing projects still refresh |
| Git token expired or refused | The run stops using it and fails. Projects keep their last copy |
| Git token near `gitTokenExpires` | Runs fail from 14 days before, so the alert gives time to replace it |
| A project throttled | Retried within the run; otherwise refreshed next run. The run still succeeds |
| A project without a good fetch for `staleAfterHours` | The run fails |
| Overleaf refuses Git for a project with a git clone | The project fails; its clone keeps what it had |

Any failure fails the run, which raises the app's stale alert after 26 hours.
The `run_done` log line lists the problems.

**Credentials.** The account's Git token and its `overleaf_session2` cookie
live in Bitwarden, in the Secret named by `overleaf.credentialsSecret`. Get
the cookie by signing in with `olcli auth --browser` and copying the stored
value. overleaf.com sessions last 5 days from the last request, so daily
runs keep one sign-in alive until it is revoked: a password change, "log out
of all sessions", or signing out of the session olcli made. Git tokens last
a year. Set `overleaf.gitTokenExpires` to the date Overleaf shows.

**Connecting an account.**

1. **Storage grant.** Add a `services` login with `access: rw` at the
   drive's writer site in `kubernetes/apps/family-storage/values.yaml`.
2. **Credentials.** Store the Git token and session cookie in Bitwarden and
   map them to `gitToken` and `session` with the `bitwarden-secret` chart.
3. **App.** Copy
   [overleaf-ben-backup](../../kubernetes/apps/overleaf-ben-backup/values.yaml).
   Its `network-access` rules reach `www.overleaf.com` and
   `git.overleaf.com` on 443.
4. **First run.** Start one by hand and watch it, as in "Connecting a source", step 6.

**Restore.** Copy files from `Projects/<id>/`. Every earlier version Overleaf
had is in its git history (`git log`), and the drive's Earlier Versions hold
past states of the folder. A clone copied off the drive can be pushed back
to a new Overleaf project.

## Operations

- **Pause:** set `suspend: true`. A run in progress finishes.
- **Run now:** `kubectl create job --from=cronjob/<release>` as above.
- **A stopped path:** `source_empty` clears once the source directory is
  mounted again. A refused login needs the key reinstalled on the source.
- **Restore:** copy from the path's folder, `Removed/<date>/` or the drive's
  Earlier Versions. Reapply modes and symlinks from the manifest if needed.
- **Free space:** `Removed/` is never pruned automatically. Delete old dates
  from it through an administrator's maintenance access when they are no
  longer wanted.
- **Revoke:** suspend the app, remove the key on the source, then follow
  family-storage's "Rotate or revoke" for the storage login. Removing the app
  leaves the drive's contents in place.
