resource "oci_core_instance" "this" {
  availability_domain = local.availability_domain
  fault_domain        = var.fault_domain
  compartment_id      = var.compartment_ocid
  display_name        = var.name
  shape               = var.shape

  shape_config {
    ocpus         = var.ocpus
    memory_in_gbs = var.memory_gbs
  }

  source_details {
    source_type             = "image"
    source_id               = data.oci_core_images.talos.images[0].id
    boot_volume_size_in_gbs = var.boot_volume_gb
  }

  create_vnic_details {
    subnet_id        = oci_core_subnet.this.id
    hostname_label   = var.name
    assign_public_ip = true # enables direct Tailscale paths
  }

  # Talos has no SSH user and no cloud-init; the 'oracle' platform reads the
  # machine config from user_data. The node joins over Tailscale via the
  # beelink API endpoint baked into the config.
  metadata = sensitive({
    user_data = base64encode(var.machine_config)
  })

  lifecycle {
    # A worker is replaced only deliberately: a changed image, AD, subnet or
    # VNIC detail fails the plan here instead of reprovisioning the node.
    prevent_destroy = true

    # The launch user_data is immutable. Config changes are applied with
    # talosctl, so a regenerated config never reaches the running instance.
    ignore_changes = [metadata["user_data"]]

    precondition {
      condition     = length(data.oci_core_images.talos.images) == 1
      error_message = "Expected exactly one AVAILABLE OCI image named '${local.image_name}'. Run opentofu/oci-node/build-oci-image.sh for that Talos version first."
    }

    precondition {
      condition     = local.availability_domain != null
      error_message = "Availability domain ${var.availability_domain} does not exist in this region."
    }

    precondition {
      condition     = length(var.machine_config) > 0
      error_message = "No Talos machine config for worker '${var.name}'. Add it to worker_configs."
    }
  }
}
