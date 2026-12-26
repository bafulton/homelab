variable "compartment_ocid" {
  description = "Compartment for the worker's instance and network."
  type        = string
  sensitive   = true
}

variable "name" {
  description = "Instance and network resource name, VNIC hostname and tailnet hostname. Also the VCN DNS label, with hyphens removed."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,14}$", var.name)) && !endswith(var.name, "-")
    error_message = "A worker name is a DNS label of at most 15 characters: lowercase letters, digits and hyphens, starting with a letter."
  }
}

variable "talos_version" {
  description = "Talos version of the boot image, for example v1.14.4. Used only at launch: upgrades happen in place, so this stays at the version the worker was launched with."
  type        = string

  validation {
    condition     = can(regex("^v[0-9]+\\.[0-9]+\\.[0-9]+$", var.talos_version))
    error_message = "talos_version must look like v1.14.4."
  }
}

variable "architecture" {
  description = "Boot image architecture, the last part of the image name talos-<version>-<architecture>."
  type        = string
}

variable "availability_domain" {
  description = "Availability domain number in the region. Changing it replaces the instance."
  type        = number
}

variable "fault_domain" {
  description = "Fault domain, for example FAULT-DOMAIN-2. Null lets OCI choose at launch."
  type        = string
  default     = null
}

variable "shape" {
  description = "Instance shape."
  type        = string
}

variable "ocpus" {
  description = "Flex shape OCPUs."
  type        = number
}

variable "memory_gbs" {
  description = "Flex shape memory in GB."
  type        = number
}

variable "boot_volume_gb" {
  description = "Boot volume size in GB."
  type        = number
}

variable "vcn_cidr" {
  description = "The worker's own VCN range, also used whole for its one subnet."
  type        = string
}

variable "machine_config" {
  description = "Talos worker machine config, delivered once as launch user_data. Later edits are applied with talosctl."
  type        = string
  sensitive   = true
}
