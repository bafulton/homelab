# OpenTofu

Infrastructure outside the Kubernetes cluster, and the cluster data that
comes from it.

Every workspace is applied from the cluster: the workspaces listed under
`workspaces` in
[`kubernetes/infra/opentofu/values.yaml`](../kubernetes/infra/opentofu/values.yaml).
tofu-controller plans opted-in PRs, applies on merge, and keeps state in the
cluster. See
[`kubernetes/infra/opentofu`](../kubernetes/infra/opentofu/README.md) for how
to add one.

| Module | Applied | What it manages |
|---|---|---|
| [`cloudflare/`](cloudflare/README.md) | Cluster | Zones, DNS records, and the Cloudflare Tunnel that fronts the public domains |
| [`oci-forwarder/`](oci-forwarder/README.md) | Cluster | The Oracle Cloud micro VM that serves `media.fultonhuffman.com` without putting video on Cloudflare's CDN |
| [`pocket-id/`](pocket-id/README.md) | Cluster | The Pocket ID OIDC clients: callbacks, client type, PKCE and allowed groups |
| [`oci-node/`](oci-node/README.md) | Cluster | The Oracle Cloud Talos workers, today `ocifree` (Ampere A1), that join the cluster over Tailscale |
| [`slurm-accounts/`](slurm-accounts/README.md) | Cluster | The Slurm login node's researcher accounts, from Pocket ID's `role-researchers` group |
| [`tailscale/`](tailscale/README.md) | Cluster | The tailnet policy, with groups synced from Pocket ID, and both split DNS routes (`catfish-mountain.com` and `anticommute.fultonhuffman.com`) |

See the [workstation and recovery guide](recovery.md) before handing state to the cluster.

## Apply order

`oci-forwarder` before `cloudflare`. The controller publishes the edge IP and game
labels in `oci-forwarder-outputs`. Cloudflare depends on that workspace and
reads only those outputs.

Modules are otherwise independent and have separate state.

## Credentials

Each module picks up what it needs from the environment rather than from files
in the repo:

- **`cloudflare/`** needs `CLOUDFLARE_API_TOKEN`, from Bitwarden.
- **`pocket-id/`** needs `POCKETID_API_TOKEN`, a Clients-only Pocket ID API
  key, from Bitwarden.
- **`oci-forwarder/`** reads OCI credentials from `~/.oci/config` directly, and
  gets its Tailscale and Healthchecks.io credentials plus two non-secret locals
  from `source ./env.sh` - that script holds only lookups and is safe to read.
- **`oci-node/`** reads `~/.oci/config` the same way, and needs the worker
  machine configs as a private var file (see its README).
- **`tailscale/`** needs `TAILSCALE_OAUTH_CLIENT_ID`,
  `TAILSCALE_OAUTH_CLIENT_SECRET` and `TAILSCALE_TAILNET`, a trust credential
  with Policy File Write and DNS Write only, from Bitwarden, plus a memberships
  file written by Pocket ID's People Sync client (see its README).

No OCIDs, tokens, or keys belong in a committed `.tf` or `.tfvars` file.

## Oracle Cloud free-tier budget

Worth knowing before adding anything, since the allowances are shared across
the tenancy:

| Resource | Always Free | In use |
|---|---|---|
| AMD `VM.Standard.E2.1.Micro` | 2 instances (1/8 OCPU, 1 GB each) | 1 - `edge-forwarder` |
| Ampere A1 | 1,500 OCPU-hrs + 9,000 GB-hrs/month, i.e. 2 OCPU / 12 GB continuous | 2 OCPU / 12 GB - `ocifree` |
| Block storage | 200 GB total, boot volumes included | 100 GB - 50 GB boot volume each for `edge-forwarder` and `ocifree` |
| Egress | 10 TB/month | far under |

The A1 allowance was halved from 4 OCPU / 24 GB on 2026-06-15.

**This tenancy is on Pay As You Go**, which has two consequences. Idle
instances are no longer reclaimed - the reclamation policy is scoped to Always
Free compute. But service limits no longer describe what is free: the A1 limit
reports 250 cores available, so exceeding the allowance above now succeeds and
bills, where an Always Free tenancy would simply refuse.

Micro quota is granted per availability domain and is not uniform - see
[`oci-forwarder/README.md`](oci-forwarder/README.md), which also records the
rest of what that build taught us.
