terraform {
  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.0"
    }
  }
}

provider "cloudflare" {
  # Uses CLOUDFLARE_API_TOKEN environment variable
}

data "cloudflare_accounts" "main" {}

# The homelab tunnel. Its plans stay private: the tunnel carries its
# connectors' origin addresses (the home WAN address), which a plan touching
# it would print. Cloudflare holds the tunnel secret; cloudflared runs with the
# tunnel token from Bitwarden, so the secret is never in this configuration.
resource "cloudflare_zero_trust_tunnel_cloudflared" "homelab" {
  account_id = data.cloudflare_accounts.main.result[0].id
  name       = "homelab"
  config_src = "cloudflare"

  lifecycle {
    # A new tunnel means a new token for cloudflared and new DNS targets, so
    # replacing it fails the plan instead.
    prevent_destroy = true
  }
}

# Adopts the tunnel created before this workspace existed.
import {
  to = cloudflare_zero_trust_tunnel_cloudflared.homelab
  id = "${data.cloudflare_accounts.main.result[0].id}/d596f315-99b2-41b0-aa79-087762e212f8"
}

# Read by the cloudflare workspace for its DNS records and ingress rules.
output "tunnel_id" {
  value = cloudflare_zero_trust_tunnel_cloudflared.homelab.id
}
