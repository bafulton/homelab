# The Traefik configs are rendered separately and injected base64-encoded, so
# nested YAML never has to be indented into the cloud-config document.
locals {
  traefik_static = templatefile("${path.module}/templates/traefik.yml.tftpl", {
    game_ports = local.game_ports
  })

  traefik_dynamic = templatefile("${path.module}/templates/dynamic.yml.tftpl", {
    sni_rule   = join(" || ", [for h in var.public_hostnames : "HostSNI(`${h}`)"])
    host_rule  = join(" || ", [for h in var.public_hostnames : "Host(`${h}`)"])
    upstream   = var.upstream
    game_ports = local.game_ports
  })

  # What the running VM applies (templates/edge-config-pull), as the instance
  # metadata key edge_config_v1. Data only: no credentials and nothing
  # executable. The script accepts exactly these fields; a new field needs a
  # new key version and a puller that understands it.
  edge_config = base64gzip(jsonencode({
    version         = 1
    traefik_static  = local.traefik_static
    traefik_dynamic = local.traefik_dynamic
    game_ports      = [for p in local.game_ports : { protocol = p.protocol, port = p.port }]
  }))
}

data "cloudinit_config" "fwd" {
  gzip          = true
  base64_encode = true

  part {
    filename     = "cloud-config.yaml"
    content_type = "text/cloud-config"

    content = sensitive(templatefile("${path.module}/templates/cloud-init.yaml.tftpl", {
      tailscale_authkey     = tailscale_tailnet_key.edge.key
      tailnet_tag           = var.tailnet_tag
      hostname              = var.name
      traefik_version       = var.traefik_version
      traefik_static_b64    = base64encode(local.traefik_static)
      traefik_dynamic_b64   = base64encode(local.traefik_dynamic)
      public_hostnames      = var.public_hostnames
      uptime_probe_hostname = var.uptime_probe_hostname
      exposure_canary_host  = var.exposure_canary_host
      healthcheck_ping      = healthchecksio_check.edge_forwarder.ping_url
      game_ports            = local.game_ports
      puller_b64            = filebase64("${path.module}/templates/edge-config-pull")
      puller_service_b64    = filebase64("${path.module}/templates/edge-config-pull.service")
      puller_timer_b64      = filebase64("${path.module}/templates/edge-config-pull.timer")
    }))
  }
}
