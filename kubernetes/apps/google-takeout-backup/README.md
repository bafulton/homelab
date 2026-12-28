# Google Takeout backup

Google Takeout exports of Google accounts, unpacked into their
family-storage Backups drives ([family-storage](../family-storage/README.md)),
read-only for people in Finder as Backups / Google Takeout:

```
Takeout/                  the latest export, unpacked (Google Photos, Mail, ...)
Removed/<date>/           files a newer export no longer had
Exports.csv               every export unpacked: when it was made, its parts
                          and size, files written, files moved to Removed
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
- **Frequency:** Export every 2 months for 1 year. Set it again when the
  year runs out; the stale alert says when.
- **File type and size:** `.tgz`, 50 GB.

Takeout needs free Drive storage for a whole export. Parts move to the
Drive trash once unpacked, and Google empties the trash after 30 days.

## How a run works

A run lists the Takeout folder in My Drive. Parts are named
`takeout-<time>-<number>.tgz` (sometimes with a batch number before the part
number), and one export's parts share the name before the part number. An
export is unpacked once its parts are numbered 1 to n, none has changed for
`settleHours`, and the previous daily run listed the same parts. Exports go
oldest first.

1. Each part streams from Drive through `rclone cat` straight into the
   share, with no local copy. Every file in it is hashed as it arrives and
   compared with the manifest of what the drive holds: a file is written only
   when its contents changed, into `.staging` first and then renamed into
   place, with its time from the archive. The bytes read must match the
   part's size in Drive.
2. After the last part, every stored file that this export did not contain
   moves to `Removed/<date>/`, in its original place.
3. The export's row goes into `Exports.csv`, and its parts move to the
   Drive trash.

A failed run loses nothing. Files stored before the failure stay, and the
next run resumes at the part it stopped in. Until that export finishes,
`Takeout/` mixes the two exports: files from the parts already unpacked are
new, the rest are from the previous export, and nothing has moved to
`Removed/` yet. `.collector/status.json` names the export in place
(`current`), and `.collector/progress.json` exists only while one is
partly unpacked. The drive's snapshots (the `backups` policy: daily for 14
days, monthly for a year, yearly for 5) keep earlier versions of changed
files.

The JSON log lines (`export_waiting`, `part_start`, `part_done` with files
written and unchanged, `export_done`, `export_removed_from_drive`,
`export_error`, `run_done`) say what each run did.

| Situation | What happens |
|--|--|
| No new export in `maxExportAgeDays` | Runs fail: check the account's Takeout schedule |
| An export in `.zip` | Runs fail until it is removed from Drive. Choose `.tgz` |
| A part damaged, short or unreadable | The run fails; the next one retries that part |
| Parts still arriving, or a part missing | The export waits |
| An export older than the one unpacked | Runs fail until it is removed from Drive by hand |
| Token expired or revoked | The run fails with "the token was refused". It needs a person |
| A run is stopped (timeout, node restart) | Every part finished stays; the next run resumes |

The Google Takeout Backup Stale alert fires for an account with no
successful run in 50 hours.

## Credentials

The OAuth client is google-drive-backup's (see its README, "Credentials").
This app's token needs the full `drive` scope, because it removes files that
Takeout made:

```sh
rclone authorize drive "<client id>" "<client secret>" --drive-scope drive
```

Store the JSON it prints in Bitwarden and map it, with the client ID and
secret, to the Secret `google-takeout-backup-<name>-credentials` (keys
`clientId`, `clientSecret`, `token`) in `bitwarden-secret`.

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
- **Restore:** copy from `Takeout/`, `Removed/<date>/` or the drive's
  Earlier Versions. Parts already unpacked stay in the Drive trash for 30
  days.
- **Free space:** `Removed/` is never pruned automatically. Delete old dates
  from it through an administrator's maintenance access when they are no
  longer wanted.
- **Remove an account:** suspend or remove its entry, remove the app's
  access in the Google account, then follow family-storage's "Rotate or
  revoke" for the storage login. The drive's contents stay in place.
