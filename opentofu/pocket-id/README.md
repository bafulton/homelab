# Pocket ID clients

The OIDC clients registered in [Pocket ID](../../kubernetes/infra/pocket-id/README.md)
(`https://auth.fultonhuffman.com`), adopted by ID. The inventory is in
[`clients.tf`](clients.tf). Each client keeps the ID and secret its app
already holds.

| Resource | Manages |
|---|---|
| `pocketid_client.app` | Sign-in clients: name, callbacks, public/confidential, PKCE, and the one allowed group |
| `pocketid_client.people_sync` | People Sync, tracked only: never updated, never destroyed |

## Reconciliation

The cluster runs this workspace with the Kubernetes backend, privately: no PR
plans. The runner reads `POCKETID_API_TOKEN` from `pocket-id-credentials`
(Bitwarden). That key has the **Clients** scope only, so this module cannot
touch users, groups, memberships or other API keys. Groups are referenced by
ID in `local.groups`.

Every client has `prevent_destroy` and a postcondition that its ID matches the
inventory. A plan that would delete, replace or re-ID a client fails.

The import blocks let a blank backend recover the same objects. Recovery and
state access go through [`../workspace`](../recovery.md), for example
`../workspace pocket-id --cluster homelab -- state list`.

## Secrets

The provider cannot read an existing client secret, so `client_secret` and
`client_secret_id` stay null in state. Never set `client_secret`: a configured
value rotates the secret and revokes the one the app is using. Rotate in the
admin UI and update the app's Bitwarden entry instead.

## People Sync

People Sync authenticates with client credentials and reads users through the
built-in Pocket ID API (`users:read`). It is group restricted with no allowed
groups, so no person can sign in to it. The provider derives
`isGroupRestricted` from `allowed_user_groups`, and Pocket ID clears a
client's groups when the restriction is lifted, so any update from this module
would open People Sync to every user. Its resource therefore sets
`ignore_changes = all`. A postcondition fails the plan if it gains callbacks,
allowed groups or a public client type. Change People Sync in the admin UI.

## Settings outside the module

Provider 3.0 updates a client with a PATCH carrying name, callbacks, logout
callbacks, public, PKCE, reauthentication, pushed authorization requests,
launch URL, federated identities and the group restriction. Pocket ID keeps
everything else as set in the admin UI:

- notes, consent skipping, device code flow, token signing algorithm
- access and refresh token lifetimes, claim mapping policy
- disabled, backchannel logout URL, logos
- API access grants (People Sync's `users:read`)

Public clients always have PKCE: Pocket ID enforces it regardless of
`pkce_enabled`.

## Checking sign-in after a change

A redirect to Pocket ID proves only the callback. After an apply that touches a
client:

1. In **OIDC Clients**, confirm the client's ID, allowed groups and active
   secret (ID and prefix) are unchanged.
2. Sign in to the app end to end. For Argo CD, sign in with Pocket ID as a
   `role-admins` member and confirm the admin role applies. Argo CD's local
   `admin` account stays enabled as the recovery path.
3. For People Sync, confirm it is still group restricted with no allowed
   groups, and its API access is still client tokens with `users:read`
   only. A client-credentials token request must still succeed with
   `scope=users:read` and `resource=https://auth.fultonhuffman.com/api`.

## Rollback

Suspend the workspace (`spec.suspend: true` in
[`values.yaml`](../../kubernetes/infra/opentofu/values.yaml)) and correct the
client in the admin UI. Never destroy a client: a recreated client gets a new
secret and breaks the app's sign-in. To stop managing a client, suspend the
workspace, remove its entry from `clients.tf`, and drop it from state with
`../workspace pocket-id --cluster homelab -- state rm 'pocketid_client.app["KEY"]'`
before resuming.
