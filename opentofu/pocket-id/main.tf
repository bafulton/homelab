terraform {
  required_version = ">= 1.12.0"

  required_providers {
    pocketid = {
      source  = "pocket-id/pocketid"
      version = "= 3.0.0"
    }
  }
}

# POCKETID_API_TOKEN is a Clients-only key. Application secrets stay with the apps.
provider "pocketid" {
  base_url = "https://auth.fultonhuffman.com"
}

# Keep imports alongside the inventory so a blank backend recovers the same IDs.
import {
  for_each = local.clients
  to       = pocketid_client.app[each.key]
  id       = each.value.id
}

import {
  to = pocketid_client.people_sync
  id = local.people_sync.id
}

# Sign-in clients: each one is restricted to a single group.
resource "pocketid_client" "app" {
  for_each = local.clients

  name                = each.value.name
  callback_urls       = each.value.callbacks
  is_public           = each.value.public
  pkce_enabled        = each.value.pkce
  allowed_user_groups = [local.groups[each.value.group]]

  lifecycle {
    prevent_destroy = true

    precondition {
      condition     = length(each.value.callbacks) > 0 && contains(keys(local.groups), each.value.group)
      error_message = "A sign-in client needs callbacks and one of the groups in local.groups."
    }

    postcondition {
      condition     = self.id == each.value.id
      error_message = "The Pocket ID client ID must match the imported application."
    }
  }
}

# People Sync authenticates with client credentials only: it is group restricted
# with no allowed groups, so no person can sign in to it. The provider derives
# the restriction from allowed_user_groups, so any update it sent would lift the
# restriction and open the client to every user. OpenTofu therefore only guards
# it against deletion and replacement; edit it in the admin UI.
resource "pocketid_client" "people_sync" {
  name          = local.people_sync.name
  callback_urls = []
  is_public     = false
  pkce_enabled  = false

  lifecycle {
    prevent_destroy = true
    ignore_changes  = all

    postcondition {
      condition = (
        self.id == local.people_sync.id && !self.is_public &&
        length(self.callback_urls) == 0 && self.allowed_user_groups == null
      )
      error_message = "People Sync must keep its imported ID, stay confidential, and have no callbacks or allowed groups."
    }
  }
}
