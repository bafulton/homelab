output "public_ip" {
  description = "Ephemeral public IP published by tofu-controller for Cloudflare."
  value       = oci_core_instance.fwd.public_ip
}

output "availability_domain" {
  description = "Which AD the instance landed in, for when capacity forces a change."
  value       = local.availability_domain
}

output "image_name" {
  description = "Pinned Ubuntu image used to create the VM."
  value       = data.oci_core_images.ubuntu.images[0].display_name
}

output "game_subdomains" {
  description = "Public game names under fultonhuffman.com: var.games keys, and *.<key> for games with subdomains. opentofu/cloudflare reads this for their DNS-only A records."
  value = sort(concat(
    keys(var.games),
    [for name, game in var.games : "*.${name}" if game.subdomains],
  ))
}
