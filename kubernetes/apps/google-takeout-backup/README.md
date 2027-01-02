# Google Takeout backup

Google Takeout exports of Google accounts, unpacked into their
family-storage Backups drives ([family-storage](../family-storage/README.md)),
read-only for people in Finder as Backups / Google Takeout:

```
Takeout/                  the latest export, unpacked (Google Photos, Mail, ...)
Exports.csv               every export unpacked: when it was made, its parts
                          and size, files changed and deleted
```

Each account in `accounts` is its own CronJob, `google-takeout-backup-<name>`,
with its own drive mount and credentials, so one account's failure never
holds up another. The runner is [`files/takeout.py`](files/takeout.py), in
the [`collector`](../../../images/collector/Dockerfile) image, which has rclone.

## Takeout settings

In [Takeout](https://takeout.google.com), signed in as the account:

- **Products:** everything except Drive, which
  [google-drive-backup](../google-drive-backup/README.md) mirrors hourly.
  Leaving Drive out also keeps each export from carrying the last one.
- **Destination:** Add to Drive.
- **Frequency:** Monthly for 1 year, expiring December. Set it again when
  the year runs out; the stale alert says when.
- **File type and size:** `.tgz`, 50 GB.

Takeout needs free Drive storage for a whole export. Its parts are deleted
from Drive, not moved to the trash, once the export is unpacked.

## How a run works

A run lists the Takeout folder in My Drive. Parts are named
`takeout-<time>-<part>.tgz`, or `takeout-<time>-<batch>-<part>.tgz` when
Takeout splits a large export into batches. Every part with the same time
belongs to one export. Takeout can file one request under times a few
seconds apart, such as `archive_browser.html` alone and then the rest, so
exports within an hour of the previous one are unpacked together as one,
named for the newest. An export is unpacked once each of its times has
batches numbered 1 to m and each batch's parts 1 to n, none has changed for
`settleHours`, and the previous daily run listed the same parts. Exports go
oldest first.

1. **Download.** Each part streams from Drive through `rclone cat` into
   `.staging` on the share, with no local copy. Every file in it is hashed
   as it arrives and compared with the manifest of what `Takeout/` holds.
   Only files whose contents changed stay in staging. The bytes read must
   match the part's size in Drive.
2. **Replace.** Once every part is in, the export replaces the previous one:
   files it no longer has are deleted from `Takeout/`, and the changed files
   move into place, with their times from the archive. Unchanged files are
   left as they are, so snapshots share them.
3. **Delete from Drive.** The export's row goes into `Exports.csv`, and its
   parts are deleted from Drive.

A failed run loses nothing. `Takeout/` keeps the previous export until the
new one is fully downloaded, and the next run resumes where it stopped.
A part being unpacked records how far it has got every five minutes. The
next run reads that part again from its start and skips the files already
staged, without writing them again. `.collector/status.json` names the
export in place (`current`), and `.collector/progress.json` exists only
while one is partly downloaded.
The drive's snapshots (the `backups` policy: daily for 14 days, monthly for
a year, yearly for 5) keep earlier exports' files.

The JSON log lines (`export_waiting`, `part_start`, `part_resume` with the
archive members skipped, `part_done` with files changed and unchanged,
`export_done`, `export_removed_from_drive`, `export_error`, `run_done`) say
what each run did.

| Situation | What happens |
|--|--|
| No new export in `maxExportAgeDays` | Runs fail: check the account's Takeout schedule |
| An export in `.zip` | Runs fail until it is removed from Drive. Choose `.tgz` |
| A part damaged, short or unreadable | The run fails; the next one retries that part |
| Parts still arriving, or a part missing | The export waits |
| An export older than the one unpacked | Runs fail until it is removed from Drive by hand |
| Token expired or revoked | The run fails with "the token was refused". It needs a person |
| A run is stopped (timeout, node restart) | Staged files stay; the next run resumes where it stopped |

The Google Takeout Backup Stale alert fires for an account with no
successful run in 50 hours.

## Credentials

The OAuth client is google-drive-backup's (see its README, "Credentials").
This app's token needs the full `drive` scope, because it deletes files that
Takeout made:

```sh
rclone authorize drive "<client id>" "<client secret>" --drive-scope drive
```

Store the JSON it prints in Bitwarden as "Google Takeout Token (<Person>)"
and map it, with "Google Backup App Client ID" and "Google Backup App Client
Secret", to
the Secret `google-takeout-backup-<name>-credentials` (keys `clientId`,
`clientSecret`, `token`) in `bitwarden-secret`.

## Adding an account

1. **Drive and storage grant.** A person's main account has the drive
   `backups-<person>-google-takeout`. Any other account adds its
   organization: `backups-<person>-google-takeout-<org>`, with the account
   named `<person>-<org>` here. Add the drive as family-storage's "Add,
   retire or move a logical drive" describes, with a `services` login
   (`access: rw`) at its writer site in
   `kubernetes/apps/family-storage/values.yaml`. That site's Samba must admit
   node mounts (`entities: [host]`).
2. **Takeout.** Set up the schedule as above.
3. **Credentials.** Authorize the account and add a
   `google-takeout-backup-<name>-credentials` entry to `bitwarden-secret`.
4. **Account.** Add it to `accounts` with the login, the site's Samba
   Service (`family-storage-samba-<site>.family-storage.svc.cluster.local`)
   and node.
5. **First run.** Start one by hand once the first export has arrived, and
   again the next day (an export needs two listings), and watch it:

   ```sh
   kubectl -n google-takeout-backup create job first-<name> --from=cronjob/google-takeout-backup-<name>
   kubectl -n google-takeout-backup logs -f job/first-<name>
   ```

## Operations

- **Pause:** set `suspend: true`. A run in progress finishes.
- **Run now:** `kubectl create job --from=cronjob/google-takeout-backup-<name>` as above.
- **Refused token:** authorize the account again and replace its token in
  Bitwarden.
- **Restore:** copy from `Takeout/`, or from the drive's Earlier Versions
  for files an earlier export had.
- **Remove an account:** suspend or remove its entry, remove the app's
  access in the Google account, then follow family-storage's "Rotate or
  revoke" for the storage login. The drive's contents stay in place.
