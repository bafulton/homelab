# Overleaf backup

Daily backups of Overleaf accounts into their family-storage Backups drives
([family-storage](../family-storage/README.md)), read-only for people in
Finder. Every project an account can open, owned or shared, is a git clone:

```
Projects.csv               every project: name, folder, owner, archived or
                           trashed, still on Overleaf, last backed up
Projects/<project id>/     the project's files, with its history in .git
```

Folders are named by project ID, never by name, so two projects with the
same name never share a backup. A project deleted on Overleaf keeps its
folder, marked "no" under On Overleaf.

Each account in `accounts` is its own CronJob, `overleaf-backup-<name>`, with
its own drive mount and credentials, so one account's failure never holds up
another. The runner is [`files/overleaf.py`](files/overleaf.py), in the
[`collector`](../../../images/collector/Dockerfile) image, which has git and
olcli.

## How a run works

olcli lists the account's projects over its session cookie. Each project
then comes from Overleaf's Git integration (`git.overleaf.com`, username
`git`, the account's Git token). Its history starts at the project's first
clone, and each later change on Overleaf adds a commit. A
project where Overleaf refuses Git comes through olcli's git remote helper
instead, which commits a snapshot whenever a file changed. A clone keeps the
method it was made with: the two build unrelated histories. A project whose
listing shows no change since its last good fetch is not fetched at all, so
a quiet day sends one request and writes almost nothing.

A failed run loses nothing. A new project is cloned in `.staging` and
renamed into place whole. An existing one is fetched before anything moves,
and then fast-forwarded, so a failure leaves its previous state and every
project fetched before it. If the listing fails, the run still refreshes the
projects the last listing named; only new ones wait.

`.collector/status.json` records each project's last success and error, and
`.collector/projects.json` the last listing. The JSON log lines
(`project_done`, `throttled`, `project_error`, `listing_failed`, `run_done`)
say what each run did.

## Rate limits

Overleaf limits each user to 30 project listings and 10 downloads of one
project per minute (`services/web/app/src/router.mjs` in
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

Any failure fails the run. The Overleaf Backup Stale alert fires for an
account with no successful run in 26 hours, and the `run_done` log line
lists the problems.

## Credentials

Each account's Git token and `overleaf_session2` cookie live in Bitwarden,
mapped to the Secret `overleaf-backup-<name>-credentials` (keys `gitToken`
and `session`) in `bitwarden-secret`. Get the cookie by signing in with
`olcli auth --browser` and copying the stored value. overleaf.com sessions
last 5 days from the last request, so daily runs keep one sign-in alive
until it is revoked: a password change, "log out of all sessions", or
signing out of the session olcli made. Git tokens last a year; set the
account's `gitTokenExpires` to the date Overleaf shows.

## Adding an account

1. **Storage grant.** Add a `services` login with `access: rw` at the
   account drive's writer site in `kubernetes/apps/family-storage/values.yaml`.
   That site's Samba must admit node mounts (`entities: [host]`).
2. **Credentials.** Store the Git token and session cookie in Bitwarden and
   add an `overleaf-backup-<name>-credentials` entry to `bitwarden-secret`.
3. **Account.** Add it to `accounts` with the login, the site's Samba
   Service (`family-storage-samba-<site>.family-storage.svc.cluster.local`)
   and node, and `gitTokenExpires`.
4. **First run.** Start one by hand and watch it:

   ```sh
   kubectl -n overleaf-backup create job first-<name> --from=cronjob/overleaf-backup-<name>
   kubectl -n overleaf-backup logs -f job/first-<name>
   ```

## Operations

- **Pause:** set `suspend: true`. A run in progress finishes.
- **Run now:** `kubectl create job --from=cronjob/overleaf-backup-<name>` as above.
- **Expired session:** sign in again with `olcli auth --browser` and replace
  the account's session secret in Bitwarden.
- **Restore:** copy files from `Projects/<id>/`. Every version since the
  first backup is in its git history (`git log`), and the drive's Earlier
  Versions hold past states of the folder. A clone copied off the drive can
  be pushed to a new Overleaf project.
- **Remove an account:** suspend or remove its entry, revoke its Git token
  in Overleaf, then follow family-storage's "Rotate or revoke" for the
  storage login. The drive's contents stay in place.
