# Credential-free check that revoking the last researcher applies, against a
# synthetic account file (tests/fixtures). Run from opentofu/slurm-accounts:
#
#   tofu init -backend=false && tofu test

mock_provider "kubernetes" {}

variables {
  accounts_file    = "tests/fixtures/none-active.json"
  accounts_max_age = "876000h"
}

run "revokes_the_last_enabled_researcher" {
  command = plan

  assert {
    condition     = endswith(kubernetes_secret_v1_data.accounts.data["group"], "slurm-login:x:1999:\n")
    error_message = "With every researcher disabled, slurm-login must be empty."
  }
  assert {
    condition     = toset(keys(kubernetes_secret_v1_data.accounts.data)) == toset(["group", "passwd"])
    error_message = "With every researcher disabled, no starter keys remain."
  }
  assert {
    condition     = !strcontains(kubernetes_secret_v1_data.accounts.data["passwd"], "/bin/bash")
    error_message = "With every researcher disabled, every shell is nologin."
  }
}
