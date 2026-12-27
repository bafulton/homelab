terraform {
  required_version = ">= 1.12.0"

  required_providers {
    tailscale = {
      source  = "tailscale/tailscale"
      version = "= 0.30.0"
    }
  }
}

# TAILSCALE_OAUTH_CLIENT_ID, TAILSCALE_OAUTH_CLIENT_SECRET and TAILSCALE_TAILNET
# come from the environment: a trust credential with Policy File Write and DNS
# Write, plus the device read access those depend on.
provider "tailscale" {}

locals {
  # Pocket ID groups whose members become tailnet groups of the same name.
  # Nothing else in Pocket ID reaches network policy: administrators are
  # autogroup:admin, and app-* groups never grant network access.
  synced_groups = ["role-household", "role-researchers"]
  # Read for the identity tests only (see policy.hujson.tftpl). It grants
  # nothing: every Pocket ID administrator must already be a tailnet admin.
  test_groups = ["role-admins"]

  # Every read of identity data is wrapped so that a failure reports only a
  # precondition, never the values: diagnostics end up in runner logs.
  people        = var.bootstrap ? null : try(jsondecode(file(var.memberships_file)), null)
  people_groups = try(local.people.groups, null)

  # Malformed input becomes an empty list here and fails the preconditions.
  members = {
    for group in concat(local.synced_groups, local.test_groups) : group => (
      var.bootstrap ? [] : sort(distinct(try(tolist(local.people_groups[group]), [])))
    )
  }

  people_valid = var.bootstrap || try(
    local.people.version == 1 &&
    alltrue([
      for group in concat(local.synced_groups, local.test_groups) :
      alltrue([for email in tolist(local.people_groups[group]) : can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", email))])
    ]),
    false
  )
  people_fresh = var.bootstrap || try(
    timecmp(timeadd(local.people.generated_at, var.membership_max_age), plantimestamp()) >= 0 &&
    timecmp(local.people.generated_at, timeadd(plantimestamp(), "5m")) <= 0,
    false
  )
  unexpected_empty = [
    for group in concat(local.synced_groups, local.test_groups) : group
    if !var.bootstrap && length(local.members[group]) == 0 && !contains(var.allowed_empty_groups, group)
  ]

  # The previous membership, from the live policy, to catch large removals.
  current_groups = try(jsondecode(one(data.tailscale_acl.current[*].json)).groups, null)
  removals = {
    for group in local.synced_groups : group => (
      var.bootstrap ? [] : tolist(setsubtract(
        toset(try(tolist(local.current_groups["group:${group}"]), [])),
        toset(local.members[group]),
      ))
    )
  }
  # Someone leaving the household usually leaves both groups: count people.
  removed_people = distinct(flatten(values(local.removals)))
  # Without authorizations, a few people may leave. With them, the plan's
  # removals must be exactly what was reviewed, group by group.
  removals_allowed = length(var.removal_authorizations) == 0 ? length(local.removed_people) <= var.max_unreviewed_removals : (
    alltrue([for group in keys(var.removal_authorizations) : contains(local.synced_groups, group)]) &&
    alltrue([for group, removed in local.removals : length(removed) == lookup(var.removal_authorizations, group, 0)])
  )

  household   = toset(local.members["role-household"])
  researchers = toset(local.members["role-researchers"])
  admins      = toset(local.members["role-admins"])

  policy = templatefile("${path.module}/policy.hujson.tftpl", {
    groups = jsonencode({
      for group in local.synced_groups : "group:${group}" => local.members[group]
    })
    identity_tests     = join("", [for test in local.identity_tests : "${jsonencode(test)},\n"])
    identity_ssh_tests = join("", [for test in local.identity_ssh_tests : "${jsonencode(test)},\n"])
  })

  # Each synced person is tested as themselves, against their real tailnet
  # role, so a Pocket ID administrator who is not a tailnet admin, or a tailnet
  # admin Pocket ID does not list as one, fails the plan.
  identity_tests = concat(
    [
      for email in local.admins : {
        src = email
        accept = concat(
          [
            "tag:k8s-admin:443",
            "tag:k8s-node:6443",
            "tag:k8s-node:50000",
            "tag:k8s-operator:443",
            "tag:k8s:53",
            "tag:edge:22",
            "tag:k8s-games:25565",
            "tag:k8s-research:22",
            "tag:k8s-research-dns:53",
          ],
          contains(local.household, email) ? ["tag:k8s-apps:80"] : [],
          contains(local.household, email) ? ["tag:k8s-archive:445"] : [],
        )
        deny = concat(
          ["tag:k8s-admin:80", "tag:k8s-admin:8080", "tag:k8s-admin:8443", "tag:k8s-apps:443", "tag:k8s-archive:139"],
          contains(local.household, email) ? [] : ["tag:k8s-archive:445"],
        )
      }
    ],
    [
      for email in sort(setsubtract(setunion(local.household, local.researchers), local.admins)) : {
        src = email
        accept = concat(
          contains(local.household, email) ? ["tag:k8s-apps:80", "tag:k8s:53"] : [],
          contains(local.researchers, email) ? ["tag:k8s-research:22", "tag:k8s-research-dns:53"] : [],
          contains(local.household, email) ? ["tag:k8s-archive:445"] : [],
        )
        deny = concat(
          [
            "tag:k8s-admin:443",
            "tag:k8s-node:22",
            "tag:k8s-node:6443",
            "tag:k8s-node:50000",
            "tag:k8s-operator:443",
            "tag:k8s:80",
            "tag:edge:22",
            "tag:k8s-games:25565",
            "tag:k8s-research:80",
            "tag:k8s-research:6817",
            "tag:k8s-research:6818",
            "tag:k8s-research-dns:22",
            "tag:k8s-archive:139",
            "tag:k8s-archive:22",
          ],
          contains(local.household, email) ? [] : ["tag:k8s-archive:445"],
          contains(local.household, email) ? [] : ["tag:k8s-apps:80", "tag:k8s:53"],
          contains(local.researchers, email) ? [] : ["tag:k8s-research:22", "tag:k8s-research-dns:53"],
        )
      }
    ],
  )
  identity_ssh_tests = concat(
    [for email in local.admins : { src = email, dst = ["tag:k8s-node", "tag:edge"], accept = ["root"] }],
    [
      for email in sort(setsubtract(setunion(local.household, local.researchers), local.admins)) :
      { src = email, dst = ["tag:k8s-node", "tag:edge"], deny = ["root"] }
    ],
  )
}

data "tailscale_acl" "current" {
  count = var.bootstrap ? 0 : 1
}

# The policy and split DNS entries predate this workspace, and a blank state
# recovers them the same way.
import {
  for_each = var.import_existing ? toset(["acl"]) : toset([])
  to       = tailscale_acl.policy
  id       = each.value
}

resource "tailscale_acl" "policy" {
  acl = local.policy

  lifecycle {
    prevent_destroy = true

    precondition {
      condition     = var.bootstrap || var.memberships_file != null
      error_message = "Set memberships_file, or bootstrap = true for a new tailnet."
    }
    precondition {
      condition     = local.people_valid
      error_message = "The memberships file is malformed or lacks one of the synced groups."
    }
    precondition {
      condition     = local.people_fresh
      error_message = "The memberships file is older than membership_max_age (or from the future). Rerun people-sync."
    }
    precondition {
      condition     = length(local.unexpected_empty) == 0
      error_message = "Pocket ID lists no members for ${join(", ", local.unexpected_empty)}. Add a group to allowed_empty_groups only if that is intended."
    }
    precondition {
      condition     = local.removals_allowed
      error_message = "${length(local.removed_people)} person(s) would leave synced groups (${join(", ", [for group, removed in local.removals : "${group}: ${length(removed)}"])}): more than max_unreviewed_removals, or not exactly what removal_authorizations allows. See README.md, \"Removals\"."
    }
  }
}

# The Slurm login proxy (kubernetes/apps/slurm, slurm-login-tailscale). Its
# tailnet address is published as an output for the cloudflare workspace's
# anticommute.fultonhuffman.com record, so the record follows the device.
data "tailscale_device" "slurm_login" {
  count = var.bootstrap ? 0 : 1
  name  = "anticommute.catfish-mountain.ts.net"
}

output "slurm_login_ip" {
  description = "The Slurm login proxy's tailnet IPv4 address."
  value       = var.bootstrap ? "" : one([for address in data.tailscale_device.slurm_login[0].addresses : address if can(regex("^100\\.", address))])

  precondition {
    condition = var.bootstrap || (
      contains(data.tailscale_device.slurm_login[0].tags, "tag:k8s-research") &&
      data.tailscale_device.slurm_login[0].authorized &&
      length([for address in data.tailscale_device.slurm_login[0].addresses : address if can(regex("^100\\.", address))]) == 1
    )
    error_message = "The Slurm login proxy must be an authorized device tagged tag:k8s-research with one tailnet IPv4 address."
  }
}

# anticommute.fultonhuffman.com, the Slurm login, resolves only through the research-dns proxy
# (kubernetes/infra/research-dns). Its address follows the proxy device.
data "tailscale_device" "research_dns" {
  count = var.bootstrap ? 0 : 1
  name  = "research-dns.catfish-mountain.ts.net"
}

import {
  for_each = var.import_existing && !var.bootstrap ? toset(["anticommute.fultonhuffman.com"]) : toset([])
  to       = tailscale_dns_split_nameservers.anticommute[0]
  id       = each.value
}

resource "tailscale_dns_split_nameservers" "anticommute" {
  count       = var.bootstrap ? 0 : 1
  domain      = "anticommute.fultonhuffman.com"
  nameservers = [for address in data.tailscale_device.research_dns[0].addresses : address if can(regex("^100\\.", address))]

  lifecycle {
    prevent_destroy = true

    precondition {
      condition = (
        contains(data.tailscale_device.research_dns[0].tags, "tag:k8s-research-dns") &&
        data.tailscale_device.research_dns[0].authorized &&
        length([for address in data.tailscale_device.research_dns[0].addresses : address if can(regex("^100\\.", address))]) == 1
      )
      error_message = "research-dns must be an authorized device tagged tag:k8s-research-dns with one tailnet IPv4 address."
    }
  }
}

# catfish-mountain.com resolves only through the cluster-dns proxy
# (kubernetes/infra/coredns). Its address follows the proxy device.
data "tailscale_device" "cluster_dns" {
  count = var.bootstrap ? 0 : 1
  name  = "cluster-dns.catfish-mountain.ts.net"
}

import {
  for_each = var.import_existing && !var.bootstrap ? toset(["catfish-mountain.com"]) : toset([])
  to       = tailscale_dns_split_nameservers.cluster[0]
  id       = each.value
}

resource "tailscale_dns_split_nameservers" "cluster" {
  count       = var.bootstrap ? 0 : 1
  domain      = "catfish-mountain.com"
  nameservers = [for address in data.tailscale_device.cluster_dns[0].addresses : address if can(regex("^100\\.", address))]

  lifecycle {
    prevent_destroy = true

    precondition {
      condition = (
        contains(data.tailscale_device.cluster_dns[0].tags, "tag:k8s") &&
        data.tailscale_device.cluster_dns[0].authorized &&
        length([for address in data.tailscale_device.cluster_dns[0].addresses : address if can(regex("^100\\.", address))]) == 1
      )
      error_message = "cluster-dns must be an authorized device tagged tag:k8s with one tailnet IPv4 address."
    }
  }
}
