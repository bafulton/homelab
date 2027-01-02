# Zotero backup

Daily backups of Zotero personal libraries into their family-storage Backups
drives ([family-storage](../family-storage/README.md)), read-only for people
in Finder as Backups / Zotero. Each library comes from the
[Zotero web API](https://www.zotero.org/support/dev/web_api/v3/basics),
attachment files included:

```
Library.csv               every top-level item: title, creators, year, type,
                          collections, its backed-up files, linked files
                          that are not on zotero.org, whether it is in the trash
Library.bib               biblatex export of the top-level items
Library.json              CSL JSON export of the top-level items
Files/<item key>/<name>   each attachment file stored on zotero.org
Removed/<date>/           items deleted on zotero.org and replaced files'
                          old names, in their original place
.collector/items/<key>.json    every item exactly as the API returns it
.collector/collections.json    collections, likewise
.collector/searches.json       saved searches, likewise
```

Folders are named by item key, never by title, so two attachments with the
same filename never share a folder. Items in Zotero's trash are still backed
up, marked under In trash; emptying the trash moves them to `Removed/`.

Each account in `accounts` is its own CronJob, `zotero-backup-<name>`, with
its own drive mount and API key, so one account's failure never holds up
another. The runner is [`files/zotero.py`](files/zotero.py), in the
[`collector`](../../../images/collector/Dockerfile) image, and needs only
Python.

## What is copied

Every item, note, collection, saved search and tag in the personal library,
and every attachment file stored in Zotero Storage. Not copied: group
libraries, linked files (those stay on the computer that linked them, and
`Library.csv` names them), full-text indexes, and Zotero's local settings.
A file kept only on a WebDAV server is not available through the API.

## How a run works

1. The API lists every item, collection and search changed since the library
   version the last run finished at. A run fetches those objects 50 at a
   time, writes each one that changed, and reads the deletion log for the
   same span. If the library changes while it reads, it starts that step
   again from the same version. The stored version only advances once
   everything up to it is on the drive.
2. Every stored attachment whose file is new, has a new MD5 or a new name is
   downloaded into `.staging/files/` and checked against its item's MD5,
   then moved into `Files/<key>/` with its Zotero modification time. An
   unchanged file is never downloaded again. An attachment that Zotero
   lists with no file on the server (`files_missing` in the log) is checked
   again each run and does not fail it.
3. The exports are rewritten only when the library version has changed, and
   `Library.csv` only when its content changes.

A quiet day sends four requests, plus one per attachment with no file on
the server, and rewrites only `.collector/status.json`. Downloads follow Zotero's redirect to its S3
bucket without the API key. Requests are spaced `pauseSeconds` apart,
honoring the API's `Backoff` and `Retry-After` answers, and a throttled or
failing request is retried `retries` times.

A failed run loses nothing. Objects are written one by one as they arrive,
a file replaces its old copy only once it is complete and verified, and
deletions only move things to `Removed/<date>/` (the UTC date of the run).
The drive's snapshots (the `backups` policy: daily for 14 days, monthly for a
year, yearly for 5) keep earlier versions of changed files.

`.collector/status.json` records the last attempt, last success, last error
and the last run's counts. The JSON log lines (`synced`, `files_missing`,
`file_error`, `retry`, `run_done`) say what each run did.

| Situation | What happens |
|--|--|
| API key revoked, wrong or missing file access | The run fails with "the API key was refused" or names the missing permission. It needs a person |
| zotero.org unreachable or throttling | Retried within the run; otherwise the run fails and the next one continues |
| A file download fails | That file fails and the run fails; the rest are still stored |
| A download redirects to a host the policy does not allow | That file fails with "the file host <name> is unreachable". Add the name to the fqdns rule |
| Items deleted on zotero.org | Their JSON and files move to `Removed/<date>/` |
| An attachment's file replaced | The drive gets the new file. Snapshots keep the old one |
| An attachment renamed | The old name moves to `Removed/<date>/` |
| A run is stopped (timeout, node restart) | Everything stored so far stays; the next run continues from the last finished version |

The Zotero Backup Stale alert fires for an account with no successful run
in 26 hours, and the `run_done` log line lists the problems. The first run
downloads every file and can take longer than a daily one.

## Credentials

Each account needs a private API key, created while signed in as that
account at [zotero.org/settings/keys](https://www.zotero.org/settings/keys):
under Personal Library, allow library, notes and file access, and leave
write access off. Group access is not needed. Store the key in Bitwarden as "Zotero API Key (<Person>)" and map it to the Secret
`zotero-backup-<name>-credentials` (key `apiKey`) in `bitwarden-secret`.
The key does not expire; it stops working only when it is deleted on
zotero.org.

## Adding an account

1. **Storage grant.** Add a `services` login with `access: rw` at the
   account drive's writer site in `kubernetes/apps/family-storage/values.yaml`.
   That site's Samba must admit node mounts (`entities: [host]`).
2. **Credentials.** Create the API key, store it in Bitwarden and add a
   `zotero-backup-<name>-credentials` entry to `bitwarden-secret`.
3. **Account.** Add it to `accounts` with the login, the site's Samba
   Service (`family-storage-samba-<site>.family-storage.svc.cluster.local`)
   and node.
4. **First run.** Start one by hand and watch it:

   ```sh
   kubectl -n zotero-backup create job first-<name> --from=cronjob/zotero-backup-<name>
   kubectl -n zotero-backup logs -f job/first-<name>
   ```

## Operations

- **Pause:** set `suspend: true`. A run in progress finishes.
- **Run now:** `kubectl create job --from=cronjob/zotero-backup-<name>` as above.
- **Refetch everything:** delete `.collector/state.json` through an
  administrator's maintenance access. The next run lists the whole library
  again and downloads only files that are missing or differ.
- **Restore:** open the files under `Files/`, looked up by title in
  `Library.csv`. `Library.bib` or `Library.json` imports into Zotero or any
  reference manager as metadata. The raw JSON under `.collector/items/` is
  what the API accepts for writing items back to a library. The drive's
  Earlier Versions hold past states of everything.
- **Free space:** `Removed/` is never pruned automatically. Delete old dates
  from it through an administrator's maintenance access when they are no
  longer wanted.
- **Remove an account:** suspend or remove its entry, delete its API key on
  zotero.org, then follow family-storage's "Rotate or revoke" for the
  storage login. The drive's contents stay in place.
