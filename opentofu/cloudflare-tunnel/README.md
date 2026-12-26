# cloudflare-tunnel

The homelab Cloudflare Tunnel, which connects Cloudflare to Traefik in the
cluster. It publishes `tunnel_id` to the `cloudflare-tunnel-outputs` Secret,
and the [`cloudflare`](../cloudflare/) workspace points DNS and the tunnel's
ingress rules at it.

## Private plans

This workspace's plans are not posted to PRs. The tunnel records its
connectors' origin addresses (the home WAN address), the provider doesn't mark
them sensitive, and any plan that touches the tunnel prints them. Everything
else Cloudflare-related lives in the public `cloudflare` workspace.

## The secret and token

Cloudflare generates and holds the tunnel secret; this configuration never
sets or sees it. cloudflared runs with the tunnel token from the Bitwarden
secret that `kubernetes/infra/cloudflared` reads (`tunnel-credentials`).

`prevent_destroy` fails any plan that would replace the tunnel, since a new
tunnel needs a new token in Bitwarden.

## Rebuilding

On a fresh account, OpenTofu creates the tunnel on its first apply. Copy its token from the Cloudflare Zero Trust dashboard into
`tunnel-credentials`. The `cloudflare` workspace picks up the new ID from the
outputs Secret.

## Credentials

The runner uses `cloudflare-credentials`, the same Homelab Terraform token as
the `cloudflare` workspace. For a workstation command, [suspend
reconciliation](../recovery.md) and source `../cloudflare/env.sh`.
