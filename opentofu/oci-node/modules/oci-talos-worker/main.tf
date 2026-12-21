terraform {
  required_providers {
    oci = { source = "oracle/oci" }
  }
}

locals {
  # The custom Talos boot image built and imported by build-oci-image.sh.
  image_name = "talos-${var.talos_version}-${var.architecture}"
  dns_label  = replace(var.name, "-", "")
}

data "oci_identity_availability_domains" "ads" {
  compartment_id = var.compartment_ocid
}

data "oci_core_images" "talos" {
  compartment_id = var.compartment_ocid
  display_name   = local.image_name
  state          = "AVAILABLE"
}

locals {
  # Resolves the tenancy-specific AD prefix from the pinned number.
  availability_domain = one([
    for ad in data.oci_identity_availability_domains.ads.availability_domains :
    ad.name if endswith(ad.name, "-AD-${var.availability_domain}")
  ])
}
