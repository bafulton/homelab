# Google Drive backup

Hourly mirrors of Google accounts' My Drive in their family-storage Backups
drives ([family-storage](../family-storage/README.md)), read-only for people
in Finder as Backups / Google Drive (Emilie's: Google Drive - Personal and
Google Drive - WFU):

```
Drive/                    My Drive, as files and folders
Removed/<date>/           files gone from Drive, in their original place
```

Each account in `accounts` is its own CronJob, `google-drive-backup-<name>`,
with its own drive mount and credentials, so one account's failure never
holds up another. The runner is [`files/drive.py`](files/drive.py), in the
[`collector`](../../../images/collector/Dockerfile) image, which has rclone.

## What is copied

Everything in My Drive except the `Takeout` folder, which
[google-takeout-backup](../google-takeout-backup/README.md) collects and
empties. Google Docs, Sheets, Slides and Drawings are exported as `.docx`,
`.ods`, `.pptx` and `.svg` (`exportFormats`). Sheets go to `.ods` so that an
uploaded `.xlsx` with the same name as a Sheet is kept too. Files Google
cannot export, such as Forms, Sites and My Maps, are skipped.

Not copied: shortcuts, files shared with the account that are not in its My
Drive, shared drives, and the Drive trash. Drive allows two files with the
same name in one folder; rclone copies one and logs a `Duplicate object
found` notice for the other, so rename one in Drive to back up both.

## How a run works

1. `rclone copy` brings new and changed files into `Drive/`. It never
   removes anything. rclone writes each file beside its destination as
   `<name>.rclone-partial` and renames it into place once complete; a run
   stopped mid-file leaves one, which the next run clears.
2. If the copy succeeded, `rclone sync` moves whatever Drive no longer has
   to `Removed/<date>/`. rclone skips every move if any part of the pass
   failed, so a partial listing never reads as deletions.

A failed run loses nothing: the mirror keeps everything from before the run
and everything the run copied. The drive's snapshots (the `default` policy:
hourly for 3 days, daily for 90 days, monthly for 2 years) keep earlier
versions of changed files.

`.collector/status.json` records the last attempt, last success, last error
and each pass's counts. The JSON log lines (`rclone` for each notice and
error, `run_done` with each pass's transfers and deletes) say what a run did.

| Situation | What happens |
|--|--|
| Token expired or revoked | The run fails with "the token was refused". It needs a person |
| Google unreachable or throttling | rclone retries; otherwise the run fails and the next one continues |
| A file changes during the run | It is copied on the next run |
| Files deleted or moved in Drive | The old copies move to `Removed/<date>/`, and moved files are copied to their new place |
| Files changed in Drive | The mirror gets the new version. Snapshots keep the old one |
| A run is stopped (timeout, node restart) | Everything copied so far stays |

The Google Drive Backup Stale alert fires for an account with no successful
run in 6 hours. The first run copies everything and can take longer.

## Credentials

One Google Cloud OAuth client (Desktop app) serves every account and both
Google collectors. Its consent screen is External and **In production**:
Google expires a Testing app's refresh tokens after 7 days. It is not
verified, so signing in shows an "unverified app" warning to click through.
Enable the Google Drive API in its project.

Each account's token comes from signing in on a computer with a browser:

```sh
rclone authorize drive "<client id>" "<client secret>" --drive-scope drive.readonly
```

Store the JSON it prints (`{"access_token":...}`) in Bitwarden as
"Google Drive Token (<Person>)", beside the client's "Google Backup App
Client ID" and "Google Backup App Client Secret", and map all three to the Secret
`google-drive-backup-<name>-credentials` (keys `clientId`, `clientSecret`,
`token`) in `bitwarden-secret`. The refresh token lasts until it is revoked:
removing the app's access in the Google account, or six months without use.

## Adding an account

1. **Drive and storage grant.** A person's main account has the drive
   `backups-<person>-google-drive`. Any other account adds its organization:
   `backups-<person>-google-drive-<org>`, shown as Google Drive - <ORG>, with
   the account named `<person>-<org>` here. Add the drive as family-storage's
   "Add, retire or move a logical drive" describes, with a `services` login
   (`access: rw`) at its writer site in
   `kubernetes/apps/family-storage/values.yaml`. That site's Samba must admit
   node mounts (`entities: [host]`).
2. **Credentials.** Authorize the account as above and add a
   `google-drive-backup-<name>-credentials` entry to `bitwarden-secret`.
3. **Account.** Add it to `accounts` with the login, the site's Samba
   Service (`family-storage-samba-<site>.family-storage.svc.cluster.local`)
   and node.
4. **First run.** Start one by hand and watch it:

   ```sh
   kubectl -n google-drive-backup create job first-<name> --from=cronjob/google-drive-backup-<name>
   kubectl -n google-drive-backup logs -f job/first-<name>
   ```

## Operations

- Set `suspend: true` on one account to pause its schedule or at the top level
  to pause all accounts. A run in progress finishes. Remove the account override
  to resume once any separately suspended Job has been retired.
- **Run now:** `kubectl create job --from=cronjob/google-drive-backup-<name>` as above.
- **Refused token:** authorize the account again and replace its token in
  Bitwarden.
- **Restore:** copy from `Drive/`, `Removed/<date>/` or the drive's Earlier
  Versions. Exported Docs, Sheets and Slides upload back to Drive as
  Office files and convert on opening.
- **Free space:** `Removed/` is never pruned automatically. Delete old dates
  from it through an administrator's maintenance access when they are no
  longer wanted.
- **Remove an account:** suspend or remove its entry, remove the app's
  access in the Google account, then follow family-storage's "Rotate or
  revoke" for the storage login. The drive's contents stay in place.

### Large initial mirrors

Ben’s initial mirror filled the collector’s 1 GiB limit with SMB writeback
while the corresponding Samba worker used about 900 MiB of anonymous memory.
For this account, `storage.directWrites` uses `cache=none` to bypass the
client data cache and `max_credits=256` to limit outstanding SMB requests.
This can slow small files. The credit setting is not a process memory limit.
Other accounts retain their normal mount settings.

Change mount options while the account is suspended and its volume is
unmounted. On the next run, check the CIFS options in the collector’s
`/proc/mounts` and watch `file_writeback` in its cgroup `memory.stat`
alongside Samba’s `anon` and both containers’ `memory.events`. A suspended
Job still counts as active for the CronJob’s Forbid policy. Retire it before
resuming the schedule so the next run mounts the volume afresh.
