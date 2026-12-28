# OCI edge forwarder

A free Oracle Cloud micro VM that accepts public HTTPS for a short list of
hostnames (`public_hostnames`) and passes the TLS, unterminated, over Tailscale to the cluster's Traefik gateway.

It exists so Jellyfin can be publicly reachable without routing video through
Cloudflare's CDN (outside their Service-Specific Terms), without opening a port
at home, and without depending on a stable home IP. It also forwards game
servers' plain TCP and UDP, which the Cloudflare Tunnel can't carry: see
[Game servers](#game-servers).

```mermaid
flowchart TD
    viewer[Viewer] -- TLS --> vm["This VM (public IP)<br>Traefik TCP router: HostSNI match, tls.passthrough<br>terminates nothing, reads nothing"]
    vm -- "Tailscale, outbound-dialed" --> gw["cluster-apps.catfish-mountain.ts.net:8443<br>home Traefik, edge listener"]
    gw -- HTTPRoute --> jellyfin["jellyfin:8096"]
```

Viewers need no Tailscale account or client. The tailnet hop is strictly
between the two machines above, both ours.

It also forwards game servers' plain TCP and UDP, by port, to each game's own
Tailscale Service. See [Game servers](#game-servers).

## Reconciliation

The cluster runs this workspace with the Kubernetes backend and applies its
plans automatically. Keep plans private. `prevent_destroy` stops any plan that
would replace the VM, and a Traefik or game-port change is an in-place
metadata update the VM pulls (see [Config pull](#config-pull)).
The runner reads OCI credentials and edge-specific variables from Bitwarden
through External Secrets. Only `public_ip` and `game_subdomains` are published
in `oci-forwarder-outputs` for DNS. The auth key and healthcheck URL are
sensitive even when encoded in cloud-init.

For [recovery](../recovery.md), load the local credentials with `source ./env.sh`.
Use `../workspace oci-forwarder --cluster homelab -- plan` after suspending
reconciliation. Never run a bare apply against an empty local state.

`env.sh` holds no secrets, only lookups. Populate the keychain once:

```sh
security add-generic-password -a "$USER" -s tailscale-oauth-client-id -w
security add-generic-password -a "$USER" -s tailscale-oauth-client-secret -w
```

and the Healthchecks.io Management API key - the project's single read-write
key, shared with `node-health` (BSM: `healthchecks-api-key`):

```sh
security add-generic-password -a "$USER" -s healthchecks-api-key -w
```

The OAuth client needs the `auth_keys` scope **and `tag:edge` in its tag list**.
The Kubernetes operator's client cannot be reused: OAuth clients are
tag-scoped, and that one carries `tag:k8s-operator`.

OCI needs no setup here - that provider reads `~/.oci/config` directly.

Reconcile this module **before** `opentofu/cloudflare`. Verify the published
address and game labels before resuming DNS updates.

## Verifying

Everything below should hold after an apply. Substitute the `public_ip` output.

```sh
# cloud-init finished, Traefik up
ssh ubuntu@edge-forwarder 'sudo cloud-init status; systemctl is-active traefik'

# the tailnet hop is DIRECT, not relayed  (see the warm-up note below)
ssh ubuntu@edge-forwarder 'sudo tailscale ping --c 6 cluster-apps'

# end to end from outside, with the real certificate
curl -sv --resolve media.fultonhuffman.com:443:<public_ip> \
  https://media.fultonhuffman.com/health

# and the forwarder is not a general-purpose door: a different SNI is refused
curl --resolve argocd.catfish-mountain.com:443:<public_ip> \
  https://argocd.catfish-mountain.com      # must fail

# nor is the right SNI with a private Host header: the cluster's edge listener
# accepts only media.fultonhuffman.com
curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: longhorn.catfish-mountain.com' \
  --resolve media.fultonhuffman.com:443:<public_ip> \
  https://media.fultonhuffman.com/         # must be 404
```

Then play an actual video, not just a health check. Sustained bytes are the
point, and transcoding exercises different timing than direct play.

## Monitoring

A dead man's switch. A systemd timer on the edge requests
`https://media.fultonhuffman.com/health` every 2 minutes and pings the
`edge-forwarder` check on Healthchecks.io only if that succeeded. The request
hairpins out through the VM's own public IP, so one probe covers public DNS,
the security list, Traefik, the tailnet hop, home Traefik and Jellyfin.
Healthchecks emails if pings stop for longer than the 5-minute grace period,
whatever the cause - including the whole house being offline, which an
in-cluster probe could never report.

The same run also checks that the edge is not a door into the cluster. It sends
`exposure_canary_host` (Longhorn by default) as the Host header behind the
public SNI and expects a 404. Any other answer pings `/fail` straight away, with
the status code as the ping body, so the email says "exposed" rather than
"down" and doesn't wait out the grace period.

The check lives in `healthchecks.tf`, in the same project as the `beelink` and
`rpi5` checks. Those two belong to `kubernetes/infra/node-health` and must
never be imported here: node-health creates them on first ping and resets
their settings on every pod start, so a second owner would fight it.

The edge pings with its check's UUID URL, never the project ping key - a ping
key can ping every check, so leaking it from this host would let someone fake
"up" for the nodes too.

## Game servers

Game traffic is plain TCP and UDP: no TLS and no SNI, so the forwarder routes
by port alone. Each port in `var.games` gets its own Traefik entrypoint,
forwarding to one Tailscale Service tagged `tag:k8s-games`, and nothing else.

**Minecraft** shares its ports across every server, Java and Bedrock alike.
Minecraft clients send the hostname they connect to, so the minecraft-gateway
(`kubernetes/apps/minecraft-gateway`) routes
`<server>.minecraft.fultonhuffman.com` to that Gameplane server. Gameplane
gives each Minecraft server its name automatically
(`kubernetes/apps/gameplane`, `templates/minecraft-names.yaml`).

```mermaid
flowchart TD
    player[Player] -- "Java TCP 25565<br>Bedrock TCP+UDP 19132, UDP 19133" --> vm[This VM]
    vm -- "Traefik entrypoints, over Tailscale" --> gateway["game-minecraft.catfish-mountain.ts.net<br>(minecraft-gateway)"]
    gateway -- "by hostname" --> server[fulton-fun game pod]
```

**Valheim and Factorio** send no hostname, so each of their servers has
public ports of its own, from its game's range: `valheim` is 2456-2467 and
`factorio` 34197-34202, both to the game-ports gateway
(`kubernetes/apps/game-ports`), which hands the ports out as servers are
created. `game-ports-canary`, UDP 39999, is that app's health check. Their
ranges must match that app's `values.yaml`; CI checks them
(`.github/scripts/check_game_ports.py`).

To make a game public, all in one change:

1. **This module.** Add the game to `games` in `variables.tf`, keyed by its
   public name. The upstream defaults to `game-<key>.catfish-mountain.ts.net`;
   set `upstream` when its Tailscale Service has another name, and
   `subdomains = true` when a router picks the server by hostname. A port
   entry with `to` is a range, such as
   `{ port = 2456, to = 2467, protocol = "udp" }`:
   ```hcl
   minecraft = {
     subdomains = true
     ports = [
       { port = 25565, protocol = "tcp" },
       { port = 19132, protocol = "tcp" },
       { port = 19132, protocol = "udp" },
       { port = 19133, protocol = "udp" },
     ]
   }
   ```
2. **The tailnet grant.** Add the same ports, protocol included, to the
   `tag:edge` → `tag:k8s-games` grant in `opentofu/tailscale/policy.hujson.tftpl`.
3. **The game.** Turn on its own access control - a whitelist or server
   password. These ports are open to the whole internet.

After merging, the controller updates the instance metadata in place and the
VM applies it within about five minutes (see [Config pull](#config-pull)). A
new port adds a Traefik entrypoint, so Traefik restarts once, dropping
connections in flight, Jellyfin included, for a second or two.

Then test from outside the tailnet. For a TCP port:

```sh
nc -vz <game>.fultonhuffman.com <port>
nc -vz fulton-fun.minecraft.fultonhuffman.com 25565    # any name resolves
```

UDP has no handshake, so `nc -u` reports success whether or not anything is
listening. Test UDP by joining the game.

Every player reaches the game from the forwarder's tailnet address, so a
game's own IP bans and per-IP limits see one client. Use account whitelists.

## Config pull

The rendered `traefik.yml`, `dynamic.yml` and game ports reach the running VM
as one custom instance metadata key, `edge_config_v1`: base64 of gzipped JSON
(`local.edge_config` in `cloudinit.tf`). It holds no credentials and nothing
executable. Changing it is an in-place metadata update: same instance, same
public IP, no reboot.

On the VM, `edge-config-pull.timer` runs
[`edge-config-pull`](templates/edge-config-pull) every five minutes. It fetches
only that key over IMDSv2 and validates everything before activating any of it:
schema, sizes, protocols, port ranges and uniqueness, the forwarder's reserved
ports, both YAML documents, and that the Traefik entrypoints match the game
ports. When the files and rules already match it does nothing. Otherwise it
saves the working config to `/var/lib/edge-config/previous`, writes the files,
adds and removes only the iptables rules commented `edge-game`, persists them,
and restarts Traefik only if `traefik.yml` changed (`dynamic.yml` is watched).
If Traefik is then not active and listening on every entrypoint, it restores
the saved files and rules and exits with an error. It does not retry that
payload until the metadata changes.

```sh
ssh ubuntu@edge-forwarder 'systemctl list-timers edge-config-pull.timer; journalctl -u edge-config-pull -n 5 -o cat'
ssh ubuntu@edge-forwarder 'sudo edge-config-pull --check'   # validate the metadata, change nothing
```

To exercise the rollback, give it a copy of the payload with a comment added
to `traefik_dynamic` and `--payload-file FILE --fail-activation`: it writes
the files, fails, and restores them, without restarting Traefik.

The script accepts exactly the fields above. A new field, a new Traefik
provider or another top-level setting needs a new key version and a puller that
understands it. Changing the puller itself is a rebuild, or a one-off copy of
`templates/edge-config-pull*` to `/usr/local/sbin` and `/etc/systemd/system`.
The offline tests run with
`python3 -m unittest opentofu/oci-forwarder/test_edge_config_pull.py`.

## Rebuilding

cloud-init only runs on first boot, and the instance ignores `user_data`
changes, so **editing any other template changes nothing on the running VM**:
only the [config pull](#config-pull) reaches it, and everything else needs a
rebuild. For an intentional replacement, check the boot
image, prepare a fresh enrollment key and remove `prevent_destroy` only for
the reviewed replacement. Reinstate it before resuming reconciliation.

```sh
# Only during a planned rebuild with controller reconciliation suspended.
source ./env.sh
../workspace oci-forwarder --cluster homelab -- apply -replace=oci_core_instance.fwd
# Resume the controller and verify the new IP before reconciling Cloudflare.
```

The edge joins the tailnet as an **ephemeral** node, deliberately: it holds no
state and its recovery is always a rebuild. Tailscale reaps an offline
ephemeral node after roughly 30-60 minutes. If you rebuild before that, remove
the old `edge-forwarder` device in the Tailscale console first, or the new VM
registers as `edge-forwarder-1`. A reaped node cannot rejoin on its own, which
is fine - the dead man's switch reports it, and the fix is a rebuild.

After a rebuild, clear the old host key: `ssh-keygen -R edge-forwarder`.

## Things that cost time to learn

**Always Free micro quota is per availability domain, and uneven.** In
us-ashburn-1 `standard-e2-micro-core-count` was 0 in AD-1 and AD-2 and 2 in
AD-3. Taking the first AD fails with `400-LimitExceeded`, which reads like an
account problem but just means "wrong AD". Keep AD-3 and the boot image
pinned. Check quota and image availability explicitly before a rebuild.

**A fresh host reports DERP before it reports direct.** NAT traversal needs a
moment and some traffic. On first boot `tailscale ping cluster-apps` relayed
through `DERP(iad)`, and only after a handful of real requests plus ~20s did it
upgrade to a direct path via the home public IP. Do not conclude the design is
relay-bound from an immediate check - send traffic, wait, then look again. A
genuinely relay-bound path is not worth shipping, since it would push video
through Tailscale's shared infrastructure.

**`udp:41641` inbound is load-bearing** for that direct path, and ICMP type 3
code 4 is open so path-MTU discovery works. Without the latter, large packets
fail in ways that look like random mid-stream stalls rather than a clean error.

**OCI's Ubuntu images DROP everything but SSH in host iptables**, independently
of the VCN security list, so a port reads as open in the console while nothing
can reach it. cloud-init opens and persists the rules.

**The edge cannot see the cluster nodes, by design.** Tailscale filters a
device's network map to peers its grants permit, so `beelink` and `rpi5`
(`tag:k8s-node`) do not resolve from here at all - name lookups fail with
"server misbehaving". Only `tag:k8s` devices and tailnet members are visible.
That is the restriction in `opentofu/tailscale/policy.hujson.tftpl` working.

**Traefik requires tailscaled**, because the upstream is a MagicDNS name it
cannot resolve before the tunnel is up.

**SNI is the only thing this host can check, so the cluster checks the rest.**
After the cluster terminates TLS, routing follows the Host header, which a
client may set to any name. The upstream is therefore Traefik's dedicated
shared `edge` listener on `:8443`, restricted to `*.fultonhuffman.com`, and
the tailnet grant allows tag:edge nothing but `tcp:8443`. Pointing this host at
`:443` would expose every private route in the cluster.

**HTTPS connections carry the viewer's address.** The passthrough service
opens each upstream connection with a PROXY protocol v2 header, which the
cluster's `edge` entrypoint trusts from the Tailscale proxy pod
(`kubernetes/infra/traefik-apps`). The cluster must accept the header before
this host sends it: a listener that does not expect one reads it as a broken
TLS handshake.

**`websecure` must have no `tls` block.** Passthrough and termination are
mutually exclusive; this host must never terminate.

**The Tailscale API rejects punctuation in an auth key description** with
`description had invalid characters (400)`, on top of a 50-character cap.
Letters and spaces only.

## What is not here

The `media.fultonhuffman.com` DNS record lives in `opentofu/cloudflare`,
keeping all Cloudflare resources in one place. The tailnet policy is the
`opentofu/tailscale` workspace's - do not add a `tailscale_acl` resource here,
it would fight that workspace for ownership of the same document.

## Ingress upstream

The target is now the [apps gateway](../../kubernetes/infra/traefik-apps/README.md),
`cluster-apps.catfish-mountain.ts.net:8443`, tagged `tag:k8s-apps`. The edge never
receives a grant to the admin gateway. Retain the per-hostname SNI listeners and
public exposure canary. Changing `var.upstream` changes `dynamic.yml`, so the
[config pull](#config-pull) applies it to the running VM without a replacement.

## Public PR plans

The branch planner posts this workspace's PR plans as comments on the public
repository. Mark any new value that shouldn't be public `sensitive`, and check
the provider schema: plans print every attribute it doesn't mark sensitive.

The healthchecks ping URL is visible, since it is the check's ID. Anyone
with it can only send pings; recreate the check to rotate it.
