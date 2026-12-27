# The controller renders spec.values as text. Take the IP and the size of
# the typed list there, and read the actual list as lossless JSON via varsFrom.
# An absent list must never turn into a request to delete all game records.
# tunnel_id comes from the cloudflare-tunnel workspace's outputs, and
# slurm_login_ip from the tailscale workspace's.
variable "values" {
  type = object({
    public_ip      = string
    game_count     = number
    tunnel_id      = string
    slurm_login_ip = string
  })
  nullable = false

  validation {
    condition     = can(regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", var.values.tunnel_id))
    error_message = "The cloudflare-tunnel workspace must supply a tunnel UUID."
  }

  validation {
    condition     = try(cidrhost("${var.values.public_ip}/32", 0) == var.values.public_ip && can(cidrnetmask("${var.values.public_ip}/32")), false)
    error_message = "The forwarder must supply an IPv4 address."
  }

  validation {
    condition     = try(cidrhost("${var.values.slurm_login_ip}/32", 0) == var.values.slurm_login_ip && cidrhost("100.64.0.0/10", 0) == cidrhost("${var.values.slurm_login_ip}/10", 0), false)
    error_message = "The tailscale workspace must supply the Slurm login's tailnet IPv4 address (100.64.0.0/10)."
  }
}

variable "game_subdomains_json" {
  type     = string
  nullable = false

  validation {
    condition = try(
      length(concat(jsondecode(var.game_subdomains_json), [])) == var.values.game_count &&
      length(distinct(jsondecode(var.game_subdomains_json))) == var.values.game_count &&
      alltrue([for name in jsondecode(var.game_subdomains_json) :
        name == tostring(name) &&
        can(regex("^(\\*\\.)?[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", name)) &&
        !contains(["media", "games"], trimprefix(name, "*.")) &&
        contains(jsondecode(var.game_subdomains_json), trimprefix(name, "*."))
      ]), false
    )
    error_message = "Expected the complete JSON list of unique game labels, with a base record for each wildcard."
  }
}

locals {
  game_subdomains = toset(jsondecode(var.game_subdomains_json))
}
