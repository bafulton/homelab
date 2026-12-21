output "instance_id" {
  description = "OCID of the instance."
  value       = oci_core_instance.this.id
}

output "public_ip" {
  description = "Public IP (Tailscale direct path)."
  value       = oci_core_instance.this.public_ip
}

output "private_ip" {
  description = "OCI VCN private IP. Not the Kubernetes node IP - that's the Tailscale address."
  value       = oci_core_instance.this.private_ip
}

output "availability_domain" {
  description = "Full name of the pinned availability domain."
  value       = oci_core_instance.this.availability_domain
}

output "talos_image" {
  description = "The boot image the worker launched from."
  value       = local.image_name
}
