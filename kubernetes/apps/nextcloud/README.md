# Nextcloud

`https://files.fultonhuffman.com`: each person's
[family-storage](../family-storage/README.md) drives in a browser, from any
computer, with share links for people who have no account here. The drives
stay on Samba. Nextcloud reads and writes them over SMB with logins of its
own, and keeps only its own state in this namespace. Finder access does not
depend on it.

```mermaid
flowchart LR
    viewer[Browser or link visitor] -- TLS --> edge["OCI edge forwarder<br>SNI files.fultonhuffman.com"]
    edge -- "Tailscale, PROXY protocol" --> gw["traefik-apps edge listener :8443"]
    gw --> nc["nextcloud pod<br>web + cron"]
    nc --> pg[(nextcloud-postgres)]
    nc --> redis[(nextcloud-redis)]
    nc -- "SMB 445, one login per drive" --> samba["family-storage-samba-home"]
    nc -- "OIDC" --> pocket["auth.fultonhuffman.com"]
```

## What a person sees

After Pocket ID sign-in, each person sees their own drives. Only Emilie has Archive.

| Person | Folder | Drive | Access |
|---|---|---|---|
| Emilie | `Archive/` | `archive` | read-write |
| Emilie | `Backups/Anticommute/`, `GitHub/`, `Google Drive - Personal/`, `Google Drive - WFU/`, `Google Takeout/`, `Overleaf/`, `Zotero/` | `backups-emilie-*` | read-only |
| Ben | `Backups/GitHub/`, `Google Drive/`, `Google Takeout/`, `Overleaf/` | `backups-ben-*` | read-only |

Every mount is a family-storage service login with `client: nextcloud`
(`ncemilie<drive>` or `ncben<drive>`), applicable to that one account. Samba enforces each
login's access. Nextcloud also marks the Backups mounts read-only, so the web
interface does not offer edits that Samba would refuse. Each person’s Nextcloud
storage has a zero quota and no starter files, so nothing lands outside the
drives. `Backups/` itself is only a container for the mounts. Nextcloud
creates it the first time the account's top folder is listed, which the web
interface and the sync clients always do first; until then, a link straight
to a folder inside it fails once.

History ("Earlier Versions") is not shown: service logins see live data
only. Restore from Finder.

Accounts are keyed by Pocket ID's `sub` (the user ID), not the username, so
a rename in Pocket ID keeps the account and its mounts, and a reused
username can never inherit them. Pocket ID's `app-nextcloud` group decides
who can sign in at all.

## Sharing

Anyone with a share link opens it in a browser, with no account and no
Pocket ID. The sharer sets each link's password, expiry (30 days by default)
and whether its holder may upload, including upload-only "file drop". Uploads
land in Archive, the only writable folder. Federation with other Nextcloud
servers, resharing and account lookup from the share dialog are off.

A link follows the file in Nextcloud's index. **Renaming or moving a shared
file in Finder deletes its link**: the next scan sees a deletion and a new
file. Rename shared files in Nextcloud, or re-share them.

## How changes reach each side

- **Web to Finder:** immediate. Nextcloud writes straight to the drive.
- **Finder, Syncthing or a collector to web:** a folder's contents are
  re-checked each time someone opens it. Changes deeper in the tree reach
  search, sync clients and parent folders at the hourly rescan (cron
  container, `files:scan --all`, never overlapping, stopped after 55
  minutes). A 10,000-file tree rescans in about 4 seconds. A failed or timed-out scan leaves the previous success timestamp in place.
  SigNoz alerts after an hour of staleness sustained for two hours. A new
  pod starts with no timestamp and has two hours to complete its first scan.
  SMB change
  notification is not used: Nextcloud documents it as reliable only against
  Windows servers.
- **Deletes from the web are permanent** on the drive. Nextcloud's trash and
  versions do not apply to external storage. Samba snapshots are the undo.
- **Locks:** Nextcloud's locks do not coordinate with Finder's. If the same
  file is saved from both at once, the last save wins.
- **Samba down:** its folders answer as unavailable, never as empty, and
  Nextcloud keeps serving the rest. When Samba returns, Nextcloud retries
  within 10 minutes (`occ files_external:verify <id>` retries at once).

## Start-up reconciliation

The app container's `before-starting` hook runs on every start, after any
install or upgrade:

1. Copies `user_oidc` from the image (`/usr/src/user_oidc`) into
   `custom_apps`, and runs `occ upgrade` if that needs a database migration.
2. Runs [`files/reconcile.php`](files/reconcile.php) with
   `templates/reconcile.yaml`'s `desired.json`: enables and disables apps,
   applies `appConfig`, configures the `pocket-id` provider, and makes each
   person's mounts match `people`. Mounts not in `people` are removed. A
   changed mount, including a rotated password, is removed and re-created
   with the same storage, so its share links survive.

A failure stops the container, so a pod that is Running has applied the
whole configuration. Reloader restarts the pod when `desired.json`, the SMB
passwords or the OIDC secret change.

Secrets never appear in arguments or logs. `occ` reads the OIDC secret from
its file. SMB passwords travel in an import file in a memory volume, deleted
after use.

## Network

The pod reaches Postgres, Redis, its Samba site's server (445) and Pocket ID's
public address (443), and nothing else: no app store, update checks or
federation (`appstoreenabled`, `has_internet_connection`). Only the apps
gateway’s edge listener reaches the web port when published. The metrics
collector can read the last successful scan timestamp on port 9100. family-storage admits it on 445.

Viewers' addresses arrive by PROXY protocol at the edge listener, and
Nextcloud trusts Traefik's pods (`TRUSTED_PROXIES`, the pod network) to report
them, so brute-force throttling applies per client. Without that header
every visitor would share one throttle.

## State

| Volume | Class | Holds |
|---|---|---|
| `nextcloud-html` | `config` | code, `config.php` (instance secret), apps |
| `nextcloud-data` | `state` | app data, previews, logs; no one's files |
| `nextcloud-postgres` | `config` | accounts, file index, shares, settings |

All three are snapshotted nightly and backed up off-node
(`longhorn-storage`). Postgres is snapshotted while running and recovers like
after a power cut. The generated passwords (`nextcloud-admin`,
`nextcloud-postgres`, `nextcloud-redis`) are created once and follow the
volumes' switch. The break-glass
account `breakglass` signs in at `/login?direct=1` with the password in
`nextcloud-admin`.

## Before enabling

1. Keep `publicRoute: false` and `smb.enabled: false` during first install.
   This creates no SMB credential store and reconciles zero mounts.
2. Publish `ghcr.io/bafulton/nextcloud:1.0.0` (images/nextcloud) and make the
   package public.
3. Store the Pocket ID client's secret in Bitwarden as
   `nextcloud-oidc-client-secret` and set its Bitwarden ID under
   `bitwarden-secret`. The client (`oidc.clientId`) and the `app-nextcloud`
   group are in [`opentofu/pocket-id`](../../../opentofu/pocket-id/README.md).
4. Set `enabled: true` and `longhorn-storage.enabled: true`. Leave
   `publicRoute: false`. The web Service has no HTTPRoute or gateway ingress.
5. Check private health and OIDC below. During a confirmed Samba restart
   window merge the family-storage logins. Verify the eight
   `family-storage-smb-ncemilie*` and four `family-storage-smb-ncben*` Secrets and `family-storage-client-nextcloud`
   Role before setting `smb.enabled: true`. The next start requires every
   login. Turning this switch off later removes every configured mount.

## Checks before publication

Run `helm dependency update` and `python3 fixtures/test_render.py` from
this directory. After Argo sync, check the three PVCs are Bound, all
ExternalSecrets are Ready, the app and cron containers started and the
reconciler logged zero mounts at bootstrap and twelve after SMB activation. Confirm no HTTPRoute exists in nextcloud.
Use a temporary local `kubectl -n nextcloud port-forward svc/nextcloud 18080:8080`
and request `/status.php` with Host `files.fultonhuffman.com`. Check installed,
no upgrade pending, and maintenance off. Verify the redirect from `/login`.
Check the scan timestamp after the first scheduled run.

Wait for the files certificate and the PROXY protocol rollout. Verify
media and games still load and the upstream sees real client addresses.
Add the certificate reference, SNI and DNS with the app route still off.
Check TLS for files and confirm the gateway returns 404. DNS and the
forwarder SNI list alone cannot isolate a route on the shared listener.
Publish only by a separate commit setting `publicRoute: true`. Monitor
the following checks immediately and withdraw the route on failure.

## Checks after publication

- Sign in as Emilie from outside the tailnet. The account is her Pocket ID
  user ID, and she sees Archive and the seven Backups folders.
- Sign in as Ben. Check for four Backups folders and no Archive. Verify
  that same-named folders use the correct account’s own login.
- A Pocket ID account outside `app-nextcloud` is refused.
- Upload to Backups is refused (403) and Samba's `smbstatus` shows each
  `ncemilie*` or `ncben*` login reading only its own share.
- Edit in the web, see it over SMB; edit in Finder, see it after opening the
  folder; a deep change appears after the next hourly rescan.
- A share link downloads without signing in, with and without a password; a
  file-drop link accepts an upload; removing the link stops it.
- `kubectl -n nextcloud logs deploy/nextcloud -c nextcloud` shows the
  reconciliation and no passwords.
- Failed sign-ins from one address are throttled while another address signs
  in normally.

## Revocation drill

Use a disposable account and synthetic data. Record whether an existing
browser, WebDAV app password and public link still work after removing the
Pocket ID group membership. Check a new login is refused. Group membership
alone does not revoke independent Nextcloud credentials. Disable the account
in Nextcloud, revoke its sessions and app passwords, and delete its public
links. Recheck all three from a separate client. Remove the mounts and
service logins as below. Verify direct SMB access is then refused and the
original files remain. Withdraw the public route during urgent revocation.

## Add or remove a person or drive

Add the drive's `client: nextcloud` service login in family-storage first,
then the mount under `people` here. Removing a mount here removes it from
Nextcloud on the next start; revoke the login in family-storage after that.
Neither touches the drive.

## Rollback and disable

- **Stop Nextcloud:** set `publicRoute: false` and `enabled: false` together. Argo CD removes the workloads,
  route and policies. The three PVCs and the generated passwords follow
  `longhorn-storage.enabled` and stay, as do the drives, so re-enabling
  picks up the same state. Never turn off `longhorn-storage.enabled`: that
  deletes the claims and the passwords.
- **Disconnect the drives only:** empty `people[].mounts`. The next start
  removes the mounts; Nextcloud keeps running with nothing mounted.
- **Withdraw public access:** set `publicRoute: false`, confirm Argo pruned
  the HTTPRoute and both route policies, and check a fresh external request
  returns 404. Remove the DNS record and forwarder SNI if retiring the name.
