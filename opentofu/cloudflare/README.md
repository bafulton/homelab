# Cloudflare OpenTofu Configuration

This OpenTofu configuration manages the Cloudflare Tunnel's ingress rules and the DNS records that route public traffic to the homelab Kubernetes cluster.

> **Engine:** [OpenTofu](https://opentofu.org/) (`tofu`), not HashiCorp Terraform. The `.tf` files and `terraform.tfstate` filenames are unchanged — OpenTofu is a drop-in for the pre-BUSL Terraform 1.5.x these were written against. Install with `brew install opentofu`.

## What It Manages

- **Cloudflare Tunnel routing**: Points DNS and ingress rules at the "homelab" tunnel, which connects Cloudflare to the Traefik ingress in the Kubernetes cluster. The tunnel itself belongs to the private [`cloudflare-tunnel`](../cloudflare-tunnel/) workspace (see [The tunnel](#the-tunnel))
- **DNS Records**: Configures wildcard and specific subdomain records that route to the tunnel
- **Tunnel Configuration**: Defines ingress rules that control which hostnames are allowed through the tunnel

## Reconciliation and recovery

tofu-controller reads the Cloudflare API token from Bitwarden through
`cloudflare-credentials`. This is the Homelab Terraform token, distinct from
cert-manager's DNS-only token. The workspace depends on `oci-forwarder` and
receives only the published IP and game labels, on `cloudflare-tunnel` for
`tunnel_id`, and on `tailscale` for `slurm_login_ip`, the tailnet address of
the Slurm login behind the DNS-only `anticommute.fultonhuffman.com` record. `readInputsFromSecrets` parses
the list with its type metadata. The controller's `values` template renders
text, so we take the typed count there and pass the list through `varsFrom`
as JSON. The count and input validation keep a missing or corrupt list from
removing DNS records. Run `./test-inputs.sh` to test this without credentials.

For a workstation plan, [suspend reconciliation](../recovery.md), source
`./env.sh`, and supply both inputs. This example uses documentation values.
Substitute the verified current forwarder and tunnel outputs, including any
wildcard names.

```bash
export TF_VAR_values='{"public_ip":"192.0.2.1","game_count":2,"tunnel_id":"00000000-0000-4000-8000-000000000001","slurm_login_ip":"100.64.0.1"}'
export TF_VAR_game_subdomains_json='["minecraft","*.minecraft"]'
../workspace cloudflare --cluster homelab -- plan
```

## The tunnel

The private [`cloudflare-tunnel`](../cloudflare-tunnel/) workspace owns the
tunnel and publishes its ID to the `cloudflare-tunnel-outputs` Secret, which
this workspace reads as `values.tunnel_id`. The tunnel lives apart because it
carries its connectors' origin addresses (the home WAN address), which any
plan touching it would print, and this workspace's plans are public.

## Domain Configuration

Domains are configured in `variables.tf` with two key settings:

### `wildcard_public`

- `true`: Creates wildcard DNS (`*.domain.com`) routing all subdomains to the tunnel - used for fully public domains
- `false`: No public wildcard DNS; tailnet clients use Split DNS, while LAN clients can resolve the name locally and reach the gateway directly. Specific public exceptions can still be configured.

### `public_subdomains`

A list of specific subdomains that should be publicly accessible, even on private domains.

### Example Configuration

```hcl
variable "domains" {
  default = {
    "fultonhuffman-com" = {
      domain            = "fultonhuffman.com"
      wildcard_public   = true    # Fully public
      public_subdomains = []
    }
    "catfish-mountain-com" = {
      domain            = "catfish-mountain.com"
      wildcard_public   = false   # No public wildcard DNS
      public_subdomains = [
        "argocd-webhook"          # Exception: public webhook
      ]
    }
  }
}
```

## Domain Strategy

The configuration implements the homelab's domain strategy:

- `*.fultonhuffman.com`, `*.yak-shave.com`, `*.benfulton.me` - Fully public domains (wildcard routing)
- `*.catfish-mountain.com` - Infrastructure domain without public wildcard DNS
  - Tailnet clients use Tailscale Split DNS; LAN clients with local name resolution can use the gateway's LAN address
  - Specific subdomains (like `argocd-webhook`) are explicitly made public for external services

## How DNS and Tunnel Work Together

1. **DNS Records** (`dns.tf`): Create CNAME records pointing to the Cloudflare Tunnel
   - Wildcard records (`*.domain.com`) for public domains
   - Specific subdomain records for public exceptions on private domains

2. **Tunnel Configuration** (`tunnel_config.tf`): Define ingress rules controlling what the tunnel accepts
   - Public subdomains (matched first)
   - Root domains for wildcard public domains
   - Wildcard routes for wildcard public domains
   - Catch-all 404 for everything else

3. **Traffic Flow**:
   ```
   User → Cloudflare DNS → Cloudflare Tunnel → Traefik (in cluster) → Service
   ```

## Adding a New Domain

1. Add the domain to your Cloudflare account (must be done manually in Cloudflare dashboard)
2. Add the domain configuration to `variables.tf`:
   ```hcl
   "new-domain-com" = {
     domain            = "new-domain.com"
     wildcard_public   = true   # or false for private
     public_subdomains = []
   }
   ```
3. Review the plan and merge the domain change.

## Adding a Public Subdomain to a Private Domain

To expose a specific subdomain on `catfish-mountain.com` (or any private domain):

1. Edit `variables.tf` and add the subdomain to `public_subdomains`:
   ```hcl
   "catfish-mountain-com" = {
     domain            = "catfish-mountain.com"
     wildcard_public   = false
     public_subdomains = [
       "argocd-webhook",
       "new-webhook"      # Add this
     ]
   }
   ```
2. Review the plan and merge the routing change.

## Files

- `main.tf` - Provider configuration and account lookup
- `variables.tf` - Domain configuration (single source of truth)
- `forwarder.tf` - Controller inputs: the forwarder's IP and game labels, and the tunnel ID
- `zones.tf` - Zone data lookups
- `dns.tf` - DNS record creation (wildcard and specific subdomains)
- `tunnel_config.tf` - Tunnel ingress rules (what traffic is allowed)
- `.terraform.lock.hcl` - Provider version lock file (committed)

## Important Notes

- The cloudflared deployment receives its tunnel token through Bitwarden
- Cloudflare handles TLS termination for public domains (Universal SSL)
- A few `fultonhuffman.com` names bypass the tunnel with DNS-only (`proxied = false`) A records pointing at the OCI edge forwarder. Their address comes from the controller-managed `oci-forwarder-outputs` Secret
  - `media.fultonhuffman.com`, so Jellyfin's video does not cross Cloudflare's CDN, `games.fultonhuffman.com`, for BottleShip's multi-GB game bundles, and `files.fultonhuffman.com`, for Nextcloud's research data. Removing a record sends new DNS lookups back to the tunnel. For Nextcloud, first set `publicRoute: false` in the app chart and verify Argo CD removed the HTTPRoute. The tunnel has no files route.
  - Game servers (`game_direct`): one record per game in the forwarder's `var.games`, plus a wildcard such as `*.minecraft` for a game routed by hostname. Game traffic is plain TCP and UDP, which the tunnel can't carry
- Private domain TLS (*.catfish-mountain.com) is handled by Let's Encrypt in the cluster
- The tunnel always routes to `traefik-apps.traefik-apps.svc.cluster.local:80` - Traefik handles routing to services

## Public PR plans

The branch planner posts this workspace's PR plans as comments on the public
repository. Mark any new value that shouldn't be public `sensitive`, and check
the provider schema: plans print every attribute it doesn't mark sensitive.

The tunnel lives in a private workspace for this reason (see
[The tunnel](#the-tunnel)).
