# Wildcard DNS records - all subdomains route to tunnel (domains with wildcard_public=true)
resource "cloudflare_dns_record" "wildcard" {
  for_each = local.wildcard_public_domains

  zone_id = data.cloudflare_zone.zones[each.key].id
  name    = "*"
  type    = "CNAME"
  content = "${var.values.tunnel_id}.cfargotunnel.com"
  proxied = true
  ttl     = 1
}

# Root domain records (optional - for benfulton.me without subdomain)
resource "cloudflare_dns_record" "root" {
  for_each = local.wildcard_public_domains

  zone_id = data.cloudflare_zone.zones[each.key].id
  name    = "@"
  type    = "CNAME"
  content = "${var.values.tunnel_id}.cfargotunnel.com"
  proxied = true
  ttl     = 1
}

# Public subdomain records - specific subdomains from any domain
# e.g., argocd-webhook.catfish-mountain.com for GitHub webhooks
resource "cloudflare_dns_record" "public_subdomains" {
  for_each = local.public_subdomains

  # Look up the zone for this subdomain's parent domain
  zone_id = data.cloudflare_zone.zones[
    [for k, v in local.all_domains : k if v == each.value.domain][0]
  ].id

  name    = each.value.subdomain
  type    = "CNAME"
  content = "${var.values.tunnel_id}.cfargotunnel.com"
  proxied = true
  ttl     = 1
}

# Jellyfin bypasses the tunnel entirely: serving video through Cloudflare's CDN
# is outside their Service-Specific Terms, and all four domains ride one tunnel,
# so an enforcement action against it would take the rest of them down too.
#
# A specific record beats the "*" CNAME above, so the wildcard and the tunnel
# ingress rule both stay exactly as they are - which is also the rollback:
# remove this resource and traffic returns to the tunnel on its own. Flipping
# proxied to true is NOT a rollback; that would point the CDN at the forwarder.
#
# proxied = false is the load-bearing field. The controller supplies the IP
# from the forwarder's published DNS outputs.
resource "cloudflare_dns_record" "media_direct" {
  zone_id = data.cloudflare_zone.zones["fultonhuffman-com"].id
  name    = "media"
  type    = "A"
  content = var.values.public_ip
  proxied = false
  ttl     = 300 # low and explicit, so a rollback propagates fast
}

# games.fultonhuffman.com (BottleShip) takes the same path as media, for the
# same reason: multi-GB game bundles through the CDN. Same rollback too.
resource "cloudflare_dns_record" "games_direct" {
  zone_id = data.cloudflare_zone.zones["fultonhuffman-com"].id
  name    = "games"
  type    = "A"
  content = var.values.public_ip
  proxied = false
  ttl     = 300
}

# files.fultonhuffman.com (Nextcloud) takes the same path, so research data
# stays encrypted end to end and is not capped by the tunnel's request size.
# Withdraw the Nextcloud HTTPRoute first (publicRoute: false). Removing DNS
# alone leaves the route reachable through the shared edge listener.
resource "cloudflare_dns_record" "files_direct" {
  zone_id = data.cloudflare_zone.zones["fultonhuffman-com"].id
  name    = "files"
  type    = "A"
  content = var.values.public_ip
  proxied = false
  ttl     = 300
}

# Game servers (opentofu/oci-forwarder var.games) take the same path, because
# the tunnel carries only HTTP: game traffic is plain TCP and UDP. One record
# per game, plus a wildcard (*.minecraft) for a game whose router picks the
# server by hostname, named in the forwarder's config so the two cannot drift.
resource "cloudflare_dns_record" "game_direct" {
  for_each = local.game_subdomains

  zone_id = data.cloudflare_zone.zones["fultonhuffman-com"].id
  name    = each.key
  type    = "A"
  content = var.values.public_ip
  proxied = false
  ttl     = 300
}

# anticommute.fultonhuffman.com, the Slurm login: its tailnet address, from the
# tailscale workspace, so the record follows the device. DNS only, so any
# resolver answers it, but the address is reachable only on the tailnet, where
# only researchers and administrators may use TCP 22
# (opentofu/tailscale/policy.hujson.tftpl). A specific record beats the "*"
# CNAME above, which would send this name to the tunnel.
resource "cloudflare_dns_record" "slurm_login" {
  zone_id = data.cloudflare_zone.zones["fultonhuffman-com"].id
  name    = "anticommute"
  type    = "A"
  content = var.values.slurm_login_ip
  proxied = false
  ttl     = 300
}
