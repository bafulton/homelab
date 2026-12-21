# Credential-free checks of the policy rendering and the membership guards,
# against synthetic identities (tests/fixtures). Run from opentofu/tailscale:
#
#   tofu init -backend=false && tofu test
#
# The live tailnet's own validation, which runs the policy's tests against
# real users and roles, happens in every plan.

mock_provider "tailscale" {
  # The live policy before this plan: two household members, three researchers.
  mock_data "tailscale_acl" {
    defaults = {
      json = "{\"groups\":{\"group:role-household\":[\"admin@example.test\",\"member@example.test\"],\"group:role-researchers\":[\"admin@example.test\",\"member@example.test\",\"researcher@example.test\"]}}"
    }
  }
  mock_data "tailscale_device" {
    defaults = {
      addresses  = ["100.100.100.53", "fd7a:115c:a1e0::35"]
      tags       = ["tag:k8s-research-dns", "tag:k8s"]
      authorized = true
    }
  }
}

variables {
  import_existing    = false
  memberships_file   = "tests/fixtures/memberships.json"
  membership_max_age = "876000h"
}

run "renders_synced_groups_and_identity_tests" {
  command = plan

  assert {
    condition = jsondecode(regex("\"groups\": (\\{[^\\n]*\\}),", tailscale_acl.policy.acl)[0]) == {
      "group:role-household"   = ["admin@example.test", "member@example.test"]
      "group:role-researchers" = ["admin@example.test", "member@example.test", "researcher@example.test"]
    }
    error_message = "The synced groups must be exactly the enabled Pocket ID members."
  }
  assert {
    condition     = !strcontains(tailscale_acl.policy.acl, "group:role-admins") && strcontains(tailscale_acl.policy.acl, "\"src\": [\"autogroup:admin\"]")
    error_message = "Administrators come from autogroup:admin, never a synced group."
  }
  assert {
    condition     = !strcontains(tailscale_acl.policy.acl, "app-")
    error_message = "app-* groups never reach network policy."
  }
  assert {
    condition = (
      local.identity_tests[0].src == "admin@example.test" &&
      contains(local.identity_tests[0].accept, "tag:k8s-admin:443") &&
      [for test in local.identity_tests : test.src] == ["admin@example.test", "member@example.test", "researcher@example.test"]
    )
    error_message = "Each synced person gets an identity test, administrators first."
  }
  assert {
    condition = (
      contains(local.identity_tests[1].deny, "tag:k8s-admin:443") &&
      contains(local.identity_tests[1].accept, "tag:k8s-apps:80") &&
      contains(local.identity_tests[2].deny, "tag:k8s-apps:80") &&
      contains(local.identity_tests[2].accept, "tag:k8s-research:22")
    )
    error_message = "Non-administrators are denied admin paths and get only their groups' access."
  }
  assert {
    condition     = local.identity_ssh_tests[0].accept == ["root"] && local.identity_ssh_tests[1].deny == ["root"]
    error_message = "Only administrators may Tailscale SSH to nodes and the edge."
  }
  assert {
    condition     = tailscale_dns_split_nameservers.research[0].nameservers == toset(["100.100.100.53"])
    error_message = "Split DNS points at research-dns's tailnet IPv4 address only."
  }
}

run "routes_private_zone_to_cluster_only" {
  command = plan

  override_data {
    target = data.tailscale_device.cluster_dns
    values = {
      addresses  = ["100.100.100.54", "fd7a:115c:a1e0::36"]
      tags       = ["tag:k8s"]
      authorized = true
    }
  }

  assert {
    condition = (
      tailscale_dns_split_nameservers.cluster[0].domain == "catfish-mountain.com" &&
      tailscale_dns_split_nameservers.cluster[0].nameservers == toset(["100.100.100.54"])
    )
    error_message = "The private zone must use only cluster-dns's tailnet IPv4 address."
  }
}

run "bootstrap_needs_no_pocket_id" {
  command = plan

  variables {
    bootstrap        = true
    memberships_file = null
  }

  assert {
    condition     = strcontains(tailscale_acl.policy.acl, "\"groups\": {\"group:role-household\":[],\"group:role-researchers\":[]},")
    error_message = "Bootstrap renders the synced groups empty."
  }
  assert {
    condition     = length(local.identity_tests) == 0 && length(tailscale_dns_split_nameservers.research) == 0 && length(tailscale_dns_split_nameservers.cluster) == 0
    error_message = "Bootstrap has no identity tests and no split DNS."
  }
  assert {
    condition     = strcontains(tailscale_acl.policy.acl, "\"src\": [\"autogroup:admin\"]")
    error_message = "Administrator access never depends on Pocket ID."
  }
}

run "requires_a_memberships_file" {
  command = plan
  variables { memberships_file = null }
  expect_failures = [tailscale_acl.policy]
}

run "rejects_a_missing_file" {
  command = plan
  variables { memberships_file = "tests/fixtures/does-not-exist.json" }
  expect_failures = [tailscale_acl.policy]
}

run "rejects_stale_memberships" {
  command = plan
  variables { membership_max_age = "1h" }
  expect_failures = [tailscale_acl.policy]
}

run "rejects_a_missing_group" {
  command = plan
  variables { memberships_file = "tests/fixtures/missing-group.json" }
  expect_failures = [tailscale_acl.policy]
}

run "rejects_a_malformed_email" {
  command = plan
  variables { memberships_file = "tests/fixtures/malformed-email.json" }
  expect_failures = [tailscale_acl.policy]
}

run "rejects_an_unknown_format" {
  command = plan
  variables { memberships_file = "tests/fixtures/wrong-version.json" }
  expect_failures = [tailscale_acl.policy]
}

run "rejects_an_unexpected_empty_group" {
  command = plan
  variables {
    memberships_file       = "tests/fixtures/empty-researchers.json"
    removal_authorizations = { "role-researchers" = 3 }
  }
  expect_failures = [tailscale_acl.policy]
}

run "allows_an_intended_empty_group" {
  command = plan
  variables {
    memberships_file       = "tests/fixtures/empty-researchers.json"
    allowed_empty_groups   = ["role-researchers"]
    removal_authorizations = { "role-researchers" = 3 }
  }
}

# Revoking the last researcher: one removal (no review needed) and an empty
# group, allowed in the same change. The grant to the SSH proxy then admits
# nobody.
run "revokes_the_last_researcher" {
  command = plan
  variables {
    memberships_file     = "tests/fixtures/empty-researchers.json"
    allowed_empty_groups = ["role-researchers"]
  }

  override_data {
    target = data.tailscale_acl.current
    values = {
      json = "{\"groups\":{\"group:role-household\":[\"admin@example.test\",\"member@example.test\"],\"group:role-researchers\":[\"researcher@example.test\"]}}"
    }
  }

  assert {
    condition     = jsondecode(regex("\"groups\": (\\{[^\\n]*\\}),", tailscale_acl.policy.acl)[0])["group:role-researchers"] == []
    error_message = "With its last member revoked, group:role-researchers must be empty."
  }
}

run "allows_one_person_to_leave" {
  command = plan

  override_data {
    target = data.tailscale_acl.current
    values = {
      json = "{\"groups\":{\"group:role-household\":[\"admin@example.test\",\"member@example.test\",\"former@example.test\"],\"group:role-researchers\":[\"admin@example.test\",\"member@example.test\",\"researcher@example.test\",\"former@example.test\"]}}"
    }
  }
}

run "rejects_a_large_removal" {
  command = plan
  variables { memberships_file = "tests/fixtures/one-member.json" }
  expect_failures = [tailscale_acl.policy]
}

run "allows_a_reviewed_removal" {
  command = plan
  variables {
    memberships_file       = "tests/fixtures/one-member.json"
    removal_authorizations = { "role-household" = 1, "role-researchers" = 2 }
  }
}

run "rejects_a_removal_that_differs_from_its_review" {
  command = plan
  variables {
    memberships_file       = "tests/fixtures/one-member.json"
    removal_authorizations = { "role-researchers" = 2 }
  }
  expect_failures = [tailscale_acl.policy]
}

run "rejects_a_leftover_authorization" {
  command = plan
  variables { removal_authorizations = { "role-household" = 1 } }
  expect_failures = [tailscale_acl.policy]
}

run "rejects_an_untagged_resolver" {
  command = plan

  override_data {
    target = data.tailscale_device.research_dns
    values = {
      addresses  = ["100.100.100.53"]
      tags       = ["tag:k8s"]
      authorized = true
    }
  }

  expect_failures = [tailscale_dns_split_nameservers.research]
}

run "rejects_wrong_cluster_resolver_tag" {
  command = plan

  override_data {
    target = data.tailscale_device.cluster_dns
    values = {
      addresses  = ["100.100.100.53"]
      tags       = ["tag:k8s-research-dns"]
      authorized = true
    }
  }

  expect_failures = [tailscale_dns_split_nameservers.cluster]
}
