output "workers" {
  description = "Per worker: instance OCID, public and private IPs, availability domain, boot image and tailnet hostname."
  value = {
    for name, w in module.worker : name => {
      instance_id         = w.instance_id
      public_ip           = w.public_ip
      private_ip          = w.private_ip
      availability_domain = w.availability_domain
      talos_image         = w.talos_image
      tailnet_hostname    = "${name}.catfish-mountain.ts.net"
    }
  }
  sensitive = true
}

# ocifree's values under the original single-worker output names. Addresses
# and instance IDs are sensitive so public PR plans omit them; `tofu output
# -raw` still prints them.

output "instance_id" {
  description = "OCID of the ocifree instance."
  value       = module.worker["ocifree"].instance_id
  sensitive   = true
}

output "public_ip" {
  description = "ocifree's public IP (Tailscale direct path)."
  value       = module.worker["ocifree"].public_ip
  sensitive   = true
}

output "private_ip" {
  description = "ocifree's OCI VCN private IP. Not the Kubernetes node IP - that's the Tailscale address."
  value       = module.worker["ocifree"].private_ip
  sensitive   = true
}

output "availability_domain" {
  description = "ocifree's availability domain."
  value       = module.worker["ocifree"].availability_domain
}

output "tailnet_hostname" {
  description = "How to reach ocifree once Tailscale is up: talosctl -n ocifree.catfish-mountain.ts.net"
  value       = "ocifree.catfish-mountain.ts.net"
}

output "talos_image" {
  description = "The boot image ocifree launched from."
  value       = module.worker["ocifree"].talos_image
}
