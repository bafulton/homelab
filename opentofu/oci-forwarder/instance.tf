data "oci_identity_availability_domains" "ads" {
  compartment_id = var.compartment_ocid
}

data "oci_core_images" "ubuntu" {
  compartment_id = var.compartment_ocid
  display_name   = var.image_name
}

# Resolve the tenancy-specific prefix without choosing a new AD when quota changes.
locals {
  availability_domain = one([
    for ad in data.oci_identity_availability_domains.ads.availability_domains :
    ad.name if endswith(ad.name, "-AD-${var.ad_number}")
  ])
}

resource "oci_core_instance" "fwd" {
  availability_domain = local.availability_domain
  compartment_id      = var.compartment_ocid
  display_name        = var.name
  shape               = var.instance_shape

  source_details {
    source_type             = "image"
    source_id               = data.oci_core_images.ubuntu.images[0].id
    boot_volume_size_in_gbs = var.boot_volume_gb
  }

  create_vnic_details {
    subnet_id        = oci_core_subnet.fwd.id
    hostname_label   = replace(var.name, "-", "")
    assign_public_ip = true
  }

  metadata = sensitive({
    ssh_authorized_keys = var.ssh_authorized_key
    user_data           = data.cloudinit_config.fwd.rendered
    # Pulled by the running VM every few minutes (templates/edge-config-pull), so
    # Traefik and game-port changes are an in-place metadata update.
    edge_config_v1 = local.edge_config
  })

  # OCI requires both launch-only fields to be sent back byte-for-byte on
  # metadata updates. Even trailing whitespace on the SSH key is significant.
  lifecycle {
    prevent_destroy = true
    ignore_changes = [
      metadata["user_data"],
      metadata["ssh_authorized_keys"],
      source_details[0].source_id,
    ]

    precondition {
      condition     = local.availability_domain != null
      error_message = "The pinned availability domain does not exist in this region."
    }

    precondition {
      condition = (
        length(local.edge_config) + length(data.cloudinit_config.fwd.rendered) +
        length(var.ssh_authorized_key) < 32000
      )
      error_message = "OCI limits all instance metadata together to 32,000 bytes."
    }
  }
}
