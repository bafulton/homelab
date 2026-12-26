variable "bootstrap" {
  description = <<-EOT
    Plan the policy with no Pocket ID at all: synced groups empty, no
    identity tests, no split DNS. For standing up a new tailnet only; never
    apply it to a live one, where it would empty the household and research
    groups. Administrators keep access either way through autogroup:admin.
  EOT
  type        = bool
  default     = false
  nullable    = false
}

variable "memberships_file" {
  description = <<-EOT
    The people-sync output: {"version": 1, "generated_at": ..., "groups":
    {"role-admins": [...], "role-household": [...], "role-researchers": [...], "role-storage": [...]}}.
    The runner's init container writes it; a workstation run writes it with
    the same script (see README.md). Required unless bootstrap.
  EOT
  type        = string
  default     = null
}

variable "membership_max_age" {
  description = "How old the memberships file may be at plan time."
  type        = string
  default     = "1h"
  nullable    = false
}

variable "allowed_empty_groups" {
  description = "Synced groups, by Pocket ID name, that may intentionally have no members."
  type        = set(string)
  default     = []
  nullable    = false
}

variable "max_unreviewed_removals" {
  description = "People who may leave the synced groups in one plan without removal_authorizations."
  type        = number
  default     = 1
  nullable    = false
}

variable "removal_authorizations" {
  description = <<-EOT
    Reviewed removals larger than max_unreviewed_removals, as {"<Pocket ID
    group>" = <exact number of members leaving it>}. While set, every synced
    group's removals must match it exactly (a group it omits must lose
    nobody), so remove it once the change has applied: a leftover entry fails
    the next plan.
  EOT
  type        = map(number)
  default     = {}
  nullable    = false
}

variable "import_existing" {
  description = "Adopt the tailnet's existing policy and split DNS entries. Off only in tofu test, which cannot import."
  type        = bool
  default     = true
  nullable    = false
}
