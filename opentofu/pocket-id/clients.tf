# Reference the existing groups by ID. This keeps the API key limited to Clients.
locals {
  groups = {
    app-betrayal      = "c2a08f34-996f-40b7-ac46-23446f686288"
    app-bottleship    = "840fab09-21b3-4d36-b435-7825da016535"
    app-gameplane     = "a8acdae8-9c45-4de1-a2b2-5add9e4fb492"
    app-homeassistant = "4c9c113b-992e-413d-91db-a8bc4ada811a"
    app-jellyfin      = "6b96a913-38fa-466c-bf97-38694480a304"
    app-nextcloud     = "e1c4f17e-29d2-48f8-8bf0-7df4d38fa671"
    role-admins       = "51134ee5-4ce4-42fe-98e8-04fe1029d89e"
  }

  clients = {
    argocd = {
      id     = "c2bfeb4f-3334-406b-8121-77360cd444ab"
      name   = "Argo CD"
      public = false
      pkce   = true
      group  = "role-admins"
      callbacks = [
        "https://argocd.catfish-mountain.com/auth/callback",
      ]
    }
    betrayal = {
      id     = "32ab41a8-83c7-4139-abcf-cdcfadc3ed80"
      name   = "Betrayal at House on the Hill"
      public = false
      pkce   = true
      group  = "app-betrayal"
      callbacks = [
        "https://betrayal.fultonhuffman.com/oauth2/callback",
      ]
    }
    bottleship = {
      id     = "f68e152c-9856-4afe-b75b-50fcc90b6f5e"
      name   = "Bottleship"
      public = false
      pkce   = true
      group  = "app-bottleship"
      callbacks = [
        "https://games.fultonhuffman.com/oauth2/callback",
        "https://games.local/oauth2/callback",
      ]
    }
    gameplane = {
      id     = "25ababfd-3f02-44fa-bc06-e351c7727316"
      name   = "GamePlane"
      public = false
      pkce   = false
      group  = "app-gameplane"
      callbacks = [
        "https://server-admin.fultonhuffman.com/auth/oidc/helm/callback",
      ]
    }
    home-assistant = {
      id     = "d3c70646-fc9c-44de-97eb-1b36f31a319d"
      name   = "Home Assistant"
      public = true
      pkce   = true
      group  = "app-homeassistant"
      callbacks = [
        "https://home.fultonhuffman.com/auth/oidc/callback",
        "http://home.local/auth/oidc/callback",
      ]
    }
    jellyfin = {
      id     = "79af15e1-ddad-4498-a3f9-7d44dedca171"
      name   = "Jellyfin"
      public = false
      pkce   = false
      group  = "app-jellyfin"
      callbacks = [
        "https://media.fultonhuffman.com/sso/OID/redirect/pocket-id",
        "http://media.local/sso/OID/redirect/pocket-id",
      ]
    }
    mcp = {
      id     = "269d7535-0051-4152-8cc6-9f29b8766523"
      name   = "Claude and Codex"
      public = true
      pkce   = true
      group  = "role-admins"
      callbacks = [
        "http://127.0.0.1:8765/callback",
        "http://localhost:8765/callback",
        "http://127.0.0.1:8766/callback",
      ]
    }
    nextcloud = {
      id     = "f811d391-fc37-4787-af3b-9c7fbaa7ea5f"
      name   = "Nextcloud"
      public = false
      pkce   = true
      group  = "app-nextcloud"
      callbacks = [
        "https://files.fultonhuffman.com/apps/user_oidc/code",
      ]
    }
  }

  # Non-interactive; managed separately in main.tf.
  people_sync = {
    id   = "79405ae8-1ff4-41ee-86b2-dddf676760fb"
    name = "People Sync"
  }
}
