variable "accounts_file" {
  description = <<-EOT
    The people-sync output in slurm-accounts mode: {"version": 1,
    "generated_at": ..., "accounts": [{"username", "uid", "active",
    "ssh_keys"}, ...]}. The runner's init container writes it.
  EOT
  type        = string
  nullable    = false
}

variable "accounts_max_age" {
  description = "How old the accounts file may be at plan time."
  type        = string
  default     = "1h"
  nullable    = false
}

variable "allow_no_researchers" {
  description = <<-EOT
    Apply an accounts file with nobody in role-researchers, removing every
    account. Without it an empty group fails the plan, in case the read was
    wrong. Members who are all disabled need no override.
  EOT
  type        = bool
  default     = false
  nullable    = false
}

variable "namespace" {
  description = "The Slurm namespace."
  type        = string
  default     = "slurm"
  nullable    = false
}

variable "secret_name" {
  description = "The Secret the Slurm login pod mounts at /etc/slurm-accounts."
  type        = string
  default     = "slurm-accounts"
  nullable    = false
}
