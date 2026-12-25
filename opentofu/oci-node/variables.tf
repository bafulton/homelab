variable "compartment_ocid" {
  description = "Compartment for every resource here: the root compartment, which is the tenancy. The runner gets it from oci-credentials; env.sh exports it from ~/.oci/config."
  type        = string
  # The tenancy OCID: kept out of public PR plans.
  sensitive = true
}

variable "workers" {
  description = <<-EOT
    Talos workers on OCI, keyed by node name, which is also the tailnet
    hostname. Everything here is fixed at launch: talos_version is the boot
    image (upgrades happen in place, so it stays at the launch version), and a
    changed image, AD or VCN range replaces the instance, which prevent_destroy
    refuses. Each worker needs a machine config in worker_configs.
  EOT
  type = map(object({
    talos_version       = string
    architecture        = optional(string, "arm64")
    availability_domain = number
    fault_domain        = optional(string)
    shape               = optional(string, "VM.Standard.A1.Flex")
    ocpus               = number
    memory_gbs          = number
    boot_volume_gb      = optional(number, 50)
    vcn_cidr            = string
    # Set true to launch past the Always Free A1 allowance. The tenancy is on
    # Pay As You Go, so OCI accepts it and bills.
    billable = optional(bool, false)
  }))

  default = {
    ocifree = {
      talos_version       = "v1.14.4"
      availability_domain = 1
      fault_domain        = "FAULT-DOMAIN-2"
      ocpus               = 2
      memory_gbs          = 12
      vcn_cidr            = "10.21.0.0/24"
    }
  }

  validation {
    condition     = alltrue([for w in values(var.workers) : contains([1, 2, 3], w.availability_domain)])
    error_message = "availability_domain is an AD number: 1, 2 or 3."
  }

  validation {
    condition     = alltrue([for w in values(var.workers) : can(cidrhost(w.vcn_cidr, 0))])
    error_message = "Each vcn_cidr must be a CIDR block."
  }

  validation {
    condition     = length(distinct([for w in values(var.workers) : w.vcn_cidr])) == length(var.workers)
    error_message = "Each worker needs its own vcn_cidr."
  }

  # Always Free Ampere A1: 2 OCPU and 12 GB in total across the tenancy.
  validation {
    condition = (
      sum(concat([0], [for w in values(var.workers) : w.ocpus if w.shape == "VM.Standard.A1.Flex" && !w.billable])) <= 2 &&
      sum(concat([0], [for w in values(var.workers) : w.memory_gbs if w.shape == "VM.Standard.A1.Flex" && !w.billable])) <= 12
    )
    error_message = "Workers not marked billable exceed the Always Free A1 allowance of 2 OCPU and 12 GB. Mark the extra worker billable = true only if it should be paid for."
  }
}

variable "worker_configs" {
  description = "Talos worker machine configs, keyed by worker name. The controller writes them from Bitwarden into workers.auto.tfvars.json; offline, pass a private var file. Never commit them."
  type        = map(string)
  sensitive   = true

  validation {
    condition     = alltrue([for k, v in var.worker_configs : can(regex("^[a-z][a-z0-9-]{0,14}$", k)) && length(v) > 0])
    error_message = "worker_configs keys are worker names and each value is a non-empty machine config."
  }
}
