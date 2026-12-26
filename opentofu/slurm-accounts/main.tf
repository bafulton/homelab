terraform {
  required_version = ">= 1.12.0"

  required_providers {
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "= 3.6.0"
    }
  }
}

# The runner's own service account, in-cluster. It may only read and patch
# the one Secret below (a Role in kubernetes/apps/slurm).
provider "kubernetes" {}

locals {
  # Every read of identity data is wrapped so that a failure reports only a
  # precondition, never the values: diagnostics end up in runner logs.
  people = try(jsondecode(file(var.accounts_file)), null)

  # Malformed input becomes an empty list here and fails the preconditions.
  accounts = try([
    for account in local.people.accounts : {
      username = tostring(account.username)
      uid      = tonumber(account.uid)
      active   = tobool(account.active)
      ssh_keys = [for key in account.ssh_keys : tostring(key)]
    }
  ], [])
  usernames = [for account in local.accounts : account.username]
  # System accounts' and the researcher groups' names; see RESERVED_USERNAMES
  # in people_sync.py, which this keeps in step with.
  reserved_usernames = [
    "root", "daemon", "bin", "sys", "sync", "games", "man", "lp", "mail", "news",
    "uucp", "proxy", "www-data", "backup", "list", "irc", "gnats", "nobody", "_apt",
    "messagebus", "sshd", "systemd-network", "systemd-resolve", "systemd-timesync",
    "ubuntu", "admin", "slurm", "slurmrestd", "munge", "mysql", "mariadb",
    "role-researchers", "slurm-login",
  ]
  uids   = [for account in local.accounts : account.uid]
  active = [for account in local.accounts : account.username if account.active]

  # people-sync checks all of this already, and each key's encoding as well;
  # checking again here means a bad file can never reach the login node,
  # whoever wrote it.
  people_valid = try(
    local.people.version == 1 &&
    length(local.accounts) == length(local.people.accounts) &&
    length(distinct(local.usernames)) == length(local.usernames) &&
    length(distinct(local.uids)) == length(local.uids) &&
    alltrue([
      for account in local.accounts :
      can(regex("^[a-z_][a-z0-9_-]{0,31}$", account.username)) &&
      !contains(local.reserved_usernames, account.username) &&
      account.uid >= 2001 && account.uid <= 2999 && floor(account.uid) == account.uid &&
      (account.active || length(account.ssh_keys) == 0) &&
      alltrue([for key in account.ssh_keys : can(regex("^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\\.com|sk-ecdsa-sha2-nistp256@openssh\\.com) [A-Za-z0-9+/]+={0,3}( [ -~]*)?$", key))])
    ]),
    false
  )
  people_fresh = try(
    timecmp(timeadd(local.people.generated_at, var.accounts_max_age), plantimestamp()) >= 0 &&
    timecmp(local.people.generated_at, timeadd(plantimestamp(), "5m")) <= 0,
    false
  )

  # The files kubernetes/apps/slurm/files/apply-accounts.sh applies. Everyone's
  # primary group is role-researchers (2000); sshd admits only slurm-login.
  passwd = join("", [
    for account in local.accounts :
    "${account.username}:x:${account.uid}:2000:${account.username}:/home/${account.username}:${account.active ? "/bin/bash" : "/usr/sbin/nologin"}\n"
  ])
  group = "role-researchers:x:2000:${join(",", local.usernames)}\nslurm-login:x:1999:${join(",", local.active)}\n"
  keys = {
    for account in local.accounts :
    "authorized_keys.${account.username}" => join("", [for key in account.ssh_keys : "${key}\n"])
    if account.active && length(account.ssh_keys) > 0
  }
}

# The Secret itself belongs to the slurm app; this fills in its data. A key
# that leaves the data (someone's starter key) is removed from the Secret.
resource "kubernetes_secret_v1_data" "accounts" {
  metadata {
    name      = var.secret_name
    namespace = var.namespace
  }

  # The provider doesn't mark Secret data sensitive, and plans are public.
  data          = sensitive(merge({ passwd = local.passwd, group = local.group }, local.keys))
  field_manager = "opentofu-slurm-accounts"
  force         = true

  lifecycle {
    precondition {
      condition     = local.people_valid
      error_message = "The accounts file is malformed: an invalid username, UID or key, or a repeated username or UID."
    }
    precondition {
      condition     = local.people_fresh
      error_message = "The accounts file is older than accounts_max_age (or from the future). Rerun people-sync."
    }
    # Members who are all disabled are a real answer, and apply (that is how
    # the last researcher is revoked). No members at all may be a bad read.
    precondition {
      condition     = length(local.accounts) > 0 || var.allow_no_researchers
      error_message = "Pocket ID lists nobody in role-researchers. Set allow_no_researchers only if that is intended; the last applied accounts stay in place."
    }
  }
}
