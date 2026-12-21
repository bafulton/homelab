terraform {
  required_version = ">= 1.8.0"

  required_providers {
    oci = { source = "oracle/oci" }
  }
}

# The runner uses OCI_* environment variables. The workstation uses ~/.oci/config.
# Same key as opentofu/oci-forwarder (the tenancy's only API signing key).
provider "oci" {}

module "worker" {
  source   = "./modules/oci-talos-worker"
  for_each = var.workers

  compartment_ocid    = var.compartment_ocid
  name                = each.key
  talos_version       = each.value.talos_version
  architecture        = each.value.architecture
  availability_domain = each.value.availability_domain
  fault_domain        = each.value.fault_domain
  shape               = each.value.shape
  ocpus               = each.value.ocpus
  memory_gbs          = each.value.memory_gbs
  boot_volume_gb      = each.value.boot_volume_gb
  vcn_cidr            = each.value.vcn_cidr
  machine_config      = lookup(var.worker_configs, each.key, "")
}

# Addresses from before the worker module, so older state backups still plan
# cleanly.
moved {
  from = oci_core_vcn.node
  to   = module.worker["ocifree"].oci_core_vcn.this
}

moved {
  from = oci_core_internet_gateway.node
  to   = module.worker["ocifree"].oci_core_internet_gateway.this
}

moved {
  from = oci_core_route_table.node
  to   = module.worker["ocifree"].oci_core_route_table.this
}

moved {
  from = oci_core_security_list.node
  to   = module.worker["ocifree"].oci_core_security_list.this
}

moved {
  from = oci_core_dhcp_options.node
  to   = module.worker["ocifree"].oci_core_dhcp_options.this
}

moved {
  from = oci_core_subnet.node
  to   = module.worker["ocifree"].oci_core_subnet.this
}

moved {
  from = oci_core_instance.node
  to   = module.worker["ocifree"].oci_core_instance.this
}
