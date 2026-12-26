# Pocket ID

Passkey-only OIDC provider at `https://auth.fultonhuffman.com`. It holds one
account per friend, and each public service that should require a login is an
OIDC client restricted to a user group. Granting someone a service means adding
them to its group.

## Architecture

- **Deployment**: one replica, `Recreate`, pinned to local nodes (Longhorn volume)
- **Storage**: `pocket-id-data` (1Gi `config` class): SQLite database and uploads.
  Snapshot nightly, backed up to Garage nightly
- **Secret**: `ENCRYPTION_KEY` from Bitwarden, which encrypts the signing keys in the database
- **Ingress**: Cloudflare Tunnel; client addresses are read from `CF-Connecting-IP`

## First Start

The first visitor to `/setup` becomes the admin, so do this as soon as the app
first syncs:

1. Open `https://auth.fultonhuffman.com/setup` and register your passkey.
2. In **Application Configuration**, set **Enable User Signups** to **Signup with
   token**. Then nobody can register without an invite link.

## Inviting Someone

1. **Users → Create Signup Token**: an expiry, a usage limit of 1, and the
   groups for the services they should reach. Copy the link and send it.
2. They open it, choose a username and email, and register a passkey. A passkey
   works on any modern computer or phone. With no fingerprint reader, it
   unlocks with the device PIN or password, or by scanning a QR code with
   their phone.

A friend who loses their device can be given a **Login Code** from their user
page, which signs them in once without a passkey so they can register a new one.

## Groups

Two kinds of group, told apart by their name:

- **`role-*`: who someone is.** A role can grant access in several systems,
  but only where those permissions always go together. `role-household` and
  `role-researchers` and `role-storage` each have a tailnet group with the same name, whose
  members are synced from the group's enabled members (see
  [opentofu/tailscale](../../../opentofu/tailscale/README.md)). No other group
  reaches the tailnet: tailnet administrators are Tailscale's own admins, and
  `role-admins` must list the same people, which the tailnet policy's tests
  check. Its friendly name starts with "Role:" and a synced group's
  description ends with "Synced to Tailscale.".
- **`app-*`: one OIDC client.** Membership opens that one service, and an
  `-admin` variant grants its admin role where the service has one. An
  `app-*` group never grants network access. Its friendly name starts with
  "App:".

| Group | Grants |
| --- | --- |
| `role-admins` | Argo CD admin; must match the tailnet's admins, who reach admin interfaces and nodes |
| `role-household` | `group:role-household` (household apps and devices) |
| `role-storage` | `group:role-storage` (family storage SMB) |
| `role-researchers` | `group:role-researchers` (Slurm SSH) |
| `app-betrayal` | Betrayal at House on the Hill (`betrayal.fultonhuffman.com`) |
| `app-bottleship` | BottleShip (`games.*`) |
| `app-gameplane` | Gameplane (`server-admin.fultonhuffman.com`) |
| `app-homeassistant` | Home Assistant sign-in |
| `app-homeassistant-admin` | Home Assistant admin role |
| `app-jellyfin` | Jellyfin sign-in |
| `app-jellyfin-admin` | Jellyfin administrator |

## Clients in OpenTofu

The OIDC clients' callbacks, client type, PKCE and allowed groups are
reconciled from [`opentofu/pocket-id`](../../../opentofu/pocket-id/README.md),
so edits to those fields in the admin UI are reverted within the hour. Secrets,
token lifetimes, consent, claim mapping and API access stay in the admin UI,
as does everything about People Sync. Users and group memberships are never
managed there.

## Granting and Revoking Access

Each OIDC client in **OIDC Clients** has **Allowed User Groups** set to its
service's group, so Pocket ID refuses to sign anyone else in to that service.
Some services also read the `groups` claim to assign roles, such as admin.
Each group's description in **User Groups** says what membership grants; the
service's own README documents its client and any role mapping.

Removing someone from a group stops their next sign-in. Each service keeps
its own session until it expires, and some keep their own user accounts;
the service's README covers revoking those.

## Adding a Service

1. **OIDC Clients → Add**: callback URL from the service, **Allowed User Groups**
   set to a new `app-<service>` group (see [Groups](#groups)). Give the group
   a description saying what membership grants.
2. Store the client ID and secret in Bitwarden and reference them with the
   `bitwarden-secret` chart in that app.
3. Add the client to [`opentofu/pocket-id/clients.tf`](../../../opentofu/pocket-id/clients.tf)
   with its ID, so OpenTofu adopts it without touching its secret.
4. Document the client in the service's README.
