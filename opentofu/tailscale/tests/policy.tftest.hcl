# Credential-free checks of the policy's access boundaries and the removal
# guard, against synthetic identities (tests/fixtures). Run from opentofu/tailscale:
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
  # Every device the module reads (research-dns, the Slurm login) gets these.
  mock_data "tailscale_device" {
    defaults = {
      addresses  = ["100.100.100.53", "fd7a:115c:a1e0::35"]
      tags       = ["tag:k8s-research-dns", "tag:k8s-research", "tag:k8s"]
      authorized = true
    }
  }
}

variables {
  import_existing    = false
  memberships_file   = "tests/fixtures/memberships.json"
  membership_max_age = "876000h"
}

run "admins_and_app_groups_stay_out_of_synced_groups" {
  command = plan

  assert {
    condition     = !strcontains(tailscale_acl.policy.acl, "group:role-admins") && strcontains(tailscale_acl.policy.acl, "\"src\": [\"autogroup:admin\"]")
    error_message = "Administrators come from autogroup:admin, never a synced group."
  }
  assert {
    condition     = !strcontains(tailscale_acl.policy.acl, "app-")
    error_message = "app-* groups never reach network policy."
  }
}

run "rejects_stale_memberships" {
  command = plan
  variables { membership_max_age = "1h" }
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
