# Credential-free checks of the rendered account files and the guards,
# against synthetic accounts (tests/fixtures). Run from opentofu/slurm-accounts:
#
#   tofu init -backend=false && tofu test

mock_provider "kubernetes" {}

variables {
  accounts_file    = "tests/fixtures/accounts.json"
  accounts_max_age = "876000h"
}

run "renders_the_account_files" {
  command = plan

  assert {
    condition = kubernetes_secret_v1_data.accounts.data["passwd"] == join("", [
      "alice:x:2001:2000:alice:/home/alice:/bin/bash\n",
      "bob:x:2002:2000:bob:/home/bob:/usr/sbin/nologin\n",
      "carol:x:2003:2000:carol:/home/carol:/bin/bash\n",
    ])
    error_message = "Every researcher gets an entry; a disabled one gets nologin."
  }
  assert {
    condition     = kubernetes_secret_v1_data.accounts.data["group"] == "role-researchers:x:2000:alice,bob,carol\nslurm-login:x:1999:alice,carol\n"
    error_message = "slurm-login must hold exactly the enabled researchers."
  }
  assert {
    condition     = toset(keys(kubernetes_secret_v1_data.accounts.data)) == toset(["authorized_keys.alice", "group", "passwd"])
    error_message = "Only enabled researchers with a starter key get a key file."
  }
  assert {
    condition     = length(split("\n", trimspace(kubernetes_secret_v1_data.accounts.data["authorized_keys.alice"]))) == 2
    error_message = "Each starter key is one line."
  }
}

run "revokes_the_last_enabled_researcher" {
  command = plan
  variables {
    accounts_file = "tests/fixtures/none-active.json"
  }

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

run "refuses_an_empty_group" {
  command = plan
  variables {
    accounts_file = "tests/fixtures/empty.json"
  }
  expect_failures = [kubernetes_secret_v1_data.accounts]
}

run "applies_an_empty_group_when_allowed" {
  command = plan
  variables {
    accounts_file        = "tests/fixtures/empty.json"
    allow_no_researchers = true
  }

  assert {
    condition = (
      toset(keys(kubernetes_secret_v1_data.accounts.data)) == toset(["group", "passwd"]) &&
      kubernetes_secret_v1_data.accounts.data["passwd"] == "" &&
      kubernetes_secret_v1_data.accounts.data["group"] == "role-researchers:x:2000:\nslurm-login:x:1999:\n"
    )
    error_message = "An allowed empty group removes every account and key."
  }
}

run "refuses_a_system_username" {
  command = plan
  variables {
    accounts_file = "tests/fixtures/reserved-name.json"
  }
  expect_failures = [kubernetes_secret_v1_data.accounts]
}

run "refuses_a_repeated_uid" {
  command = plan
  variables {
    accounts_file = "tests/fixtures/duplicate-uid.json"
  }
  expect_failures = [kubernetes_secret_v1_data.accounts]
}

run "refuses_a_system_uid" {
  command = plan
  variables {
    accounts_file = "tests/fixtures/root-uid.json"
  }
  expect_failures = [kubernetes_secret_v1_data.accounts]
}

run "refuses_key_options" {
  command = plan
  variables {
    accounts_file = "tests/fixtures/key-options.json"
  }
  expect_failures = [kubernetes_secret_v1_data.accounts]
}

run "refuses_an_unknown_version" {
  command = plan
  variables {
    accounts_file = "tests/fixtures/wrong-version.json"
  }
  expect_failures = [kubernetes_secret_v1_data.accounts]
}

run "refuses_a_missing_file" {
  command = plan
  variables {
    accounts_file = "tests/fixtures/does-not-exist.json"
  }
  expect_failures = [kubernetes_secret_v1_data.accounts]
}

run "refuses_a_stale_file" {
  command = plan
  variables {
    accounts_max_age = "1h"
  }
  expect_failures = [kubernetes_secret_v1_data.accounts]
}
