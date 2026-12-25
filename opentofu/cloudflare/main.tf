terraform {
  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.0"
    }
  }
}

provider "cloudflare" {
  # Uses CLOUDFLARE_API_TOKEN environment variable
}

data "cloudflare_accounts" "main" {}

# The tunnel itself is created once, outside OpenTofu (see README.md), and only
# checked here. A managed tunnel would print its connectors' origin addresses
# in any plan that touches it, and a lookup is never rendered. DNS and the
# ingress config use tunnel_id itself, so a missing or deleted tunnel fails
# the plan instead of repointing anything. cloudflared runs with its token
# from Bitwarden.
data "cloudflare_zero_trust_tunnel_cloudflared" "homelab" {
  account_id = data.cloudflare_accounts.main.result[0].id
  tunnel_id  = var.tunnel_id

  lifecycle {
    postcondition {
      condition     = self.id == var.tunnel_id && self.deleted_at == null
      error_message = "The tunnel named by tunnel_id is missing or deleted."
    }
  }
}

# Forget the tunnel and its generated secret without deleting either.
removed {
  from = cloudflare_zero_trust_tunnel_cloudflared.homelab

  lifecycle {
    destroy = false
  }
}

removed {
  from = random_id.tunnel_secret

  lifecycle {
    destroy = false
  }
}

output "tunnel_id" {
  value = var.tunnel_id
}
