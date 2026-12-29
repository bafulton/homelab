# Talos Linux Bootstrap Guide

This guide covers bootstrapping a homelab Kubernetes cluster using Talos Linux
with Tailscale for secure node-to-node communication.

## Architecture Overview

This setup creates a Kubernetes cluster where:
- Networking runs on **two planes** — a LAN data plane and a Tailscale
  control/reach plane (see [Networking model](#networking-model-two-planes))
- The control plane node also runs workloads (no taint)
- GitOps-driven via ArgoCD

Example configuration:
| Node | Role | Architecture | Hostname |
|------|------|--------------|----------|
| Mini PC | Control Plane + Worker | amd64 | beelink |
| Raspberry Pi | Worker | arm64 | rpi5 |

Beelink boots Talos from eMMC. Its EPHEMERAL volume (`/var`, including etcd and
containerd) is a fixed 150 GiB partition on `/dev/nvme0n1`; the remaining NVMe
space is the XFS `u-nvme` user volume mounted at `/var/mnt/nvme` for Longhorn.
Both volumes are declared in `patches/nodes/beelink.yaml`. Resetting beelink's
EPHEMERAL volume requires an etcd snapshot and recovery; the two NVMe
partitions are separate from the eMMC boot disk.

## Networking model (two planes)

The cluster deliberately runs on two network planes. Keeping them separate is
what lets LAN services stay fast while the cluster stays reachable — and
joinable — from anywhere.

**LAN data plane — `192.168.1.0/24`.** Carries pod-to-pod traffic (Cilium,
direct over the LAN) and the LAN-facing load balancers. Each node's Kubernetes
`InternalIP` is its LAN address, because **MetalLB runs in L2 mode** and
ARP-announces its service VIPs (Traefik gateway `192.168.1.200`, time-machine
`.201`, mosquitto `.202`) on this subnet — L2/ARP only works when the speakers
hold LAN-adjacent node addresses. Set in each home node's patch
(`patches/nodes/<node>.yaml`) via `kubelet.nodeIP.validSubnets`, LAN subnet listed first.

**Tailscale control / reach plane — `catfish-mountain.ts.net` (`100.64.0.0/10`).**
Carries the Kubernetes API endpoint (`https://beelink.catfish-mountain.ts.net:6443`),
MagicDNS (`100.100.100.100`), and `talosctl` / `kubectl` management. Every node
runs the Tailscale system extension and also holds a `100.x` address. This plane
is what lets you:
- manage the cluster from anywhere on the tailnet with no public `6443` exposure
  and no router port-forwarding, and
- join a node that is **not** on the home LAN — how rpi5 joined while remote, and
  the foundation for adding a cloud node (see `~/Desktop/oci-node-plan.md`).

**Why both.** The two planes carry the two jobs a flat setup would conflate:
MetalLB pins the data plane to the LAN, while Tailscale provides secure
cross-network reach for management and off-LAN nodes. Neither plane can do the
other's job — a LAN-only API endpoint can't serve a remote node, and a
Tailscale-only node address breaks MetalLB L2.

**Consequence for node-mesh overlays.** Because Tailscale is a real interface on
every node, its `100.x` address is part of each node's address set. Any overlay
that tries to *be* the node mesh (e.g. Talos KubeSpan) discovers that Tailscale
address and prefers it, routing even LAN-adjacent nodes over Tailscale
(WireGuard-in-WireGuard) — measured ~130 Mbit/s vs ~910 direct on the LAN.
`filters.endpoints` doesn't prevent it (peers rebuild the endpoint from the raw
address the discovery service propagates). So cross-site connectivity for a
remote node is handled at the reach plane rather than by flattening both planes
into one mesh. Full analysis in `~/Desktop/oci-node-plan.md`.

## Cross-node pod networking

```text
                     Home LAN
       +------------------------------------+
       |   beelink <---------------> rpi5   |
       |      |      Cilium over LAN   |    |
       +------|------------------------|----+
              |                        |
              +-----------+------------+
                          |
                Tailscale subnet routes
                          |
              +-----------+------------+
              |                        |
           ocifree                 research
             OCI                 University
```

Read the lines as paths between pods. The Tailscale branch represents
routes between sites. For example, traffic between two remote workers
doesn't need a home node as a gateway. The [route-steering DaemonSet](../kubernetes/infra/subnet-route-steering/)
keeps traffic between home nodes on the LAN.

Pod-to-pod traffic *between locations* (home ↔ the cloud node) rides Tailscale
**subnet routes**, not a separate overlay. Every node runs `--accept-routes
--snat-subnet-routes=false` and advertises its own pod `/24` (auto-approved for
`tag:k8s-node` by `opentofu/tailscale/policy.hujson.tftpl`). The route-steering DaemonSet sets
the advertised routes from the Node's pod CIDR, plus each home node's current LAN address as a
`/32`; `TS_EXTRA_ARGS` keeps an empty `--advertise-routes=`. Each node then installs the
others' pod `/24`s into Tailscale's routing table 52 and cross-node pod traffic
flows natively — `--snat-subnet-routes=false` preserves the real pod source IP.

The home pair must stay on the **bare LAN** and keep working through an
internet outage, but `--accept-routes` is all-or-nothing, so each home node would
otherwise pull the other's advertised `/24` onto Tailscale. The
`subnet-route-steering` DaemonSet (`kubernetes/infra/subnet-route-steering/`)
closes that gap: it adds an `ip rule` at priority 5260 — before
Tailscale's table-52 rule (5270) — pinning each *other* local node's pod `/24` to
the `main` table, where the protocol 242 route via the peer's LAN IP wins. Remote `/24`s have no such rule,
so they ride Tailscale. During an outage Tailscale drops its routes and table 52
empties, so local↔local still uses the main table. On every node, the same
DaemonSet also sends pod-sourced traffic past Tailscale's fwmark rules, which a
Cilium identity mark can otherwise match.

**Pod interfaces use 1450 bytes. Pod and Service routes use 1280.**
[Cilium](../kubernetes/infra/cilium/README.md) sets `MTU: 1450` on every node.
This fits the outer WireGuard packets reaching Tailscale proxy pods
and the 1308-byte Cloudflare QUIC handshake packets that failed at 1280.

The [route-mtu plugin](../kubernetes/infra/cilium/README.md#pod-route-mtus) sets the MTU
for `10.244.0.0/16` and `10.96.0.0/12` to match the cross-site Tailscale
link. Linux can fragment ordinary UDP at the sender before Traefik gets a
“message too long” error that would end a player's session.
Home-to-home traffic keeps its LAN path.

### Changing the pod MTU

1. Check the smallest link on each path. If a destination needs a smaller
   MTU than the proposed pod interface, install its route first. Follow
   [Check a node](../kubernetes/infra/cilium/README.md#check-a-node) to verify the
   explicit routes in a new pod on every node. Keep each route MTU at or
   below the interface MTU throughout the rollout.
2. Change `cilium.MTU` in the Cilium wrapper and run
   `bash kubernetes/infra/cilium/tests/check.sh` from the repository root. Sync via Argo CD and verify agent readiness.
3. Recreate pod sandboxes one node at a time using
   `scripts/safe-reboot-node.sh`. Verify fresh pod links and routes, home LAN
   routing, cross-site TCP and connected UDP before proceeding.

For rollback, restore the previous values through Git, then repeat the
rollout. Keep routes needed by either size until all nodes have converged.

## Local vs remote node profile

Nodes fall into two profiles. The split is deliberate — a remote cloud node has a
different failure and recovery model than a machine on the home LAN, so a few
settings flip by role. Everything in this table is **provider-agnostic** (it is
Talos-layer config); the provider-specific pieces — instance, network, custom-image
import — live in a per-provider OpenTofu module such as `opentofu/oci-node/`.

| Setting | Local node (home LAN) | Remote node (cloud) |
|---|---|---|
| `homelab.io/location` label | `local` | `remote` |
| Tailscale registration | **non-ephemeral** (`?ephemeral=false`) | **ephemeral** for a cloud node (default — drop the suffix); **non-ephemeral** for a fixed machine such as the research worker |
| kubelet `nodeIP.validSubnets` | LAN `192.168.1.0/24` + Tailscale `100.64.0.0/10` | Tailscale `100.64.0.0/10` only |
| Cross-node pod overlay | advertises its pod `/24` as a Tailscale subnet route (set by `subnet-route-steering`; `--advertise-routes=` empty, `--snat-subnet-routes=false`, `--accept-routes`), plus the `subnet-route-steering` DaemonSet to keep local↔local on the LAN (see [Cross-node pod networking](#cross-node-pod-networking)) | same TS args; the steering DaemonSet adds only its pod-traffic rule (no local peer to protect) |
| `iscsi-tools` extension | yes (Longhorn storage node) | only if the node must mount Longhorn PVCs (open-iscsi is needed on any node that attaches a volume) |
| Longhorn node `allowScheduling` | `true` (holds replicas) | `false` — no replicas on an ephemeral node, set in `infra/longhorn` `nodeConfig`; `longhorn-manager` + `iscsi-tools` still run so pods here can mount PVCs whose replicas live at home |
| Provider DNS search domain | keep (home router's domain NXDOMAINs cleanly) | **strip it** at the provider — a cloud VCN search domain can SERVFAIL and break libc resolution (see below) |

**Why cloud nodes are ephemeral.** A home node's disconnect is almost always a
reboot or power blip — the same machine returns, so its tailnet identity should
survive (non-ephemeral). A remote node offline for more than ~30–60 min has almost
certainly been terminated or reclaimed by the provider, and the fix is to
**provision a new one**. A non-ephemeral dead node lingers as a stale device, so
the replacement registers as `ocifree-1` and breaks the `ocifree.catfish-mountain.ts.net`
name the cluster depends on (the node IP *is* the Tailscale IP). Ephemeral means
Tailscale reaps the dead node (~30–60 min after last activity — far longer than any
routine reboot, so upgrades don't trigger it) and the replacement reclaims the name
cleanly. Set per remote node by overriding the all-nodes tailscale
`ExtensionServiceConfig` to drop the `?ephemeral=false` suffix (OAuth clients default
to ephemeral). Home nodes keep the suffix. Note: ephemeral vs non-ephemeral is fixed
at **registration**, so flipping it only takes effect on the node's next (re)join.

**Fixed remote machines stay permanent.** The ephemeral choice is about how a
node is replaced, not where it is. The `research` worker (the workstation at the
university) is a physical machine: when it is offline it is rebooting or its
network is down, and the same machine comes back. So it keeps
`?ephemeral=false` like the home nodes, while taking the rest of the remote
profile (location label, Tailscale-only node IP, pod `/24` advertisement).
Its disk layout and backup rules are in
[docs/research-node-storage.md](../docs/research-node-storage.md).

**Why remote nodes strip the provider DNS search domain.** A cloud provider's DHCP
hands the node a VCN search domain (OCI: `<vcn-dns-label>.oraclevcn.com`). Its internal
resolver returns **SERVFAIL** (not NXDOMAIN) for bogus names under that suffix — and
because the pod resolver uses `ndots:5`, every libc `getaddrinfo` tries
`<name>.<vcn-domain>` first, hits SERVFAIL, and aborts the whole lookup. Pods on that
node then can't resolve external names at all (git clones, healthchecks.io pings, …),
while small direct queries that skip the search list (e.g. `dig`) still work, which
makes it look intermittent. A home router's search domain NXDOMAINs instead, so libc
falls through to the bare name — which is why only remote nodes hit this. Fix it at the
source in the provider module: give the subnet a DHCP options set with the Internet+VCN
resolver but **no SearchDomain** (see `opentofu/oci-node/modules/oci-talos-worker/network.tf`), then re-lease
(reboot) once. The node leases a clean `resolv.conf` (cluster.local searches only) and
resolves like any home node. Note: Talos's `machine.network.disableSearchDomain` does
**not** fix this — it only suppresses the hostname-derived search domain, not the
explicit DHCP domain-search option the provider sends.

**Adding a remote node on a new provider (AWS, GCP, …).** The profile above is
unchanged; only two things are provider-specific: a new OpenTofu module modeled on
`opentofu/oci-node/` (instance + network + custom-image import, with that provider's
quirks — e.g. OCI needs a streamOptimized-VMDK import forced to UEFI firmware, and a
DHCP options set with no SearchDomain so pods can resolve external names), and
the platform image from Image Factory (`aws`, `gcp`, … instead of `oracle`). The
Talos profile — ephemeral, location label, pod-CIDR subnet-route advertisement,
Tailscale-only node IP — carries over as-is. It lives in `patches/nodes/ocifree.yaml`
today; a second remote node is the point to move it into a shared remote-node patch.

## Prerequisites

### Local Tools

- [talosctl](https://www.talos.dev/latest/introduction/getting-started/#talosctl) - `brew install siderolabs/tap/talosctl`
- [yq](https://github.com/mikefarah/yq) - `brew install yq`
- envsubst - `brew install gettext`
- [kubectl](https://kubernetes.io/docs/tasks/tools/) - `brew install kubectl`

### Tailscale Setup

You'll need two sets of credentials from Tailscale:

1. **Auth Key** - For nodes to join your tailnet at the OS level
2. **OAuth Client** - For the in-cluster Tailscale Operator to manage services

#### 1. Create an Auth Key

Go to [Tailscale Admin → Settings → Keys](https://login.tailscale.com/admin/settings/keys) and create an auth key:

- **Reusable**: Yes (so you can use it for multiple nodes)
- **Ephemeral**: No (nodes should persist in your tailnet)
- **Tags**: Add a tag like `tag:k8s-node` (you'll need to define this in ACLs first)

Save this key - you'll enter it during `generate-configs.sh`.

#### 2. Configure ACLs

Go to [Tailscale Admin → Access Controls](https://login.tailscale.com/admin/acls/file) and ensure you have the required tags and SSH rules. Minimal example:

```jsonc
{
  "tagOwners": {
    "tag:k8s-operator": [],
    "tag:k8s": ["tag:k8s-operator"],
    "tag:k8s-node": []
  },
  "grants": [
    {
      "src": ["*"],
      "dst": ["*"],
      "ip": ["*"]
    }
  ],
  "ssh": [
    {
      "action": "accept",
      "src": ["autogroup:member"],
      "dst": ["tag:k8s-node"],
      "users": ["root"]
    }
  ]
}
```

- `tag:k8s-node` - Applied to cluster nodes via the auth key
- `tag:k8s-operator` - Used by the in-cluster operator's OAuth client
- `tag:k8s` - Owned by the operator, applied to services it exposes

#### 3. Create OAuth Client Credentials

Go to [Tailscale Admin → Settings → OAuth clients](https://login.tailscale.com/admin/settings/oauth) and create a new OAuth client:

- **Description**: Something like "Kubernetes Operator"
- **Tags**: Select `tag:k8s-operator` (devices created by the operator will get this tag)
- **Scopes**: The operator needs write access to create devices

Save the **Client ID** and **Client Secret** - you'll need to add these to Bitwarden Secrets Manager (see next section).

#### 4. Add OAuth Credentials to Bitwarden Secrets Manager

The Tailscale operator credentials are managed via External Secrets, pulling from Bitwarden Secrets Manager. Before running `bootstrap.sh`, you need to:

1. **Create two secrets in Bitwarden Secrets Manager:**
   - One containing the OAuth Client ID
   - One containing the OAuth Client Secret

2. **Update `kubernetes/infra/tailscale-operator/values.yaml`** with the Bitwarden secret UUIDs:
   ```yaml
   oauth:
     bitwardenSecretIds:
       clientId: "<uuid-of-client-id-secret>"
       clientSecret: "<uuid-of-client-secret-secret>"
   ```

3. **Commit and push** the values.yaml change before bootstrapping

During bootstrap, you'll also be prompted for a **Bitwarden Secrets Manager Access Token**. Create this at [Bitwarden → Secrets Manager → Machine Accounts](https://vault.bitwarden.com) with read access to the project containing your secrets.

## Step 1: Generate and Download Images from Talos Image Factory

Go to https://factory.talos.dev and create and download an image for each device architecture in your cluster.

### Required Extensions

| Extension | Purpose |
|-----------|---------|
| `siderolabs/tailscale` | **Required.** Establishes mesh network before Kubernetes starts. |

### Optional Extensions

| Extension | When needed |
|-----------|-------------|
| `siderolabs/iscsi-tools` | Required if using **Longhorn** for storage |
| `siderolabs/util-linux-tools` | Required if using **Longhorn** (provides `nsenter`) |
| `siderolabs/intel-ucode` | Optional. CPU microcode updates for Intel CPUs |
| `siderolabs/amd-ucode` | Optional. CPU microcode updates for AMD CPUs |

### Important: Copy the Schematic ID

After configuring your image, the Image Factory will display a **schematic ID** like:
```
Your image schematic ID is: 012427dcde4d2c4eff11f55adf2f20679292fcdffb76b5700dd022c813908b07
```

**Copy this ID** - you'll need to add it to `cluster.yaml` so Talos installs the correct image with your extensions. The schematic goes in each node's `schematic` field:

```yaml
nodes:
  - name: beelink
    schematic: <your-schematic-id>  # generate-configs.sh appends :<talosVersion>
```

## Step 2: Flash Images

Use [balenaEtcher](https://etcher.balena.io/) to flash Talos images.

### Raspberry Pi (and other SBCs)

1. Download the **raw disk image** (`.raw.xz`) from Image Factory
2. Flash directly to the SD card with balenaEtcher
3. Insert the SD card and boot - Talos runs from the SD card

**Pi 4/5 only:** Update the bootloader firmware first (one-time):
1. Open **Raspberry Pi Imager**
2. Choose OS → **Misc utility images** → **Bootloader** → **SD Card Boot**
3. Flash to an SD card, insert into Pi, power on
4. Wait 10+ seconds - green LED blinks rapidly on success
5. Power off, remove SD card, then flash Talos

Pi 3 models can skip the EEPROM update.

### PCs (Mini PCs, NUCs, servers)

For PCs with internal drives (NVMe, SSD), use the ISO to boot and install:

1. Download the **ISO** from Image Factory
2. Flash the ISO to a USB drive with balenaEtcher

When you boot from the USB in Step 4, Talos will run in maintenance mode. After applying configs, it installs to the internal drive and reboots - then you can remove the USB.

Each node's install disk is its `installDisk` in `cluster.yaml` (e.g. `/dev/nvme0n1`); find it with `talosctl get disks --insecure -n <ip>` while the node is in maintenance mode.

## Step 3: Generate Machine Configs

`generate-configs.sh` builds each node's config with `talosctl gen config`, from three inputs:

- `cluster.yaml` - cluster name, endpoint, Talos/Kubernetes versions, and per-node role, install disk and image schematic
- `patches/` - the machine config: `all.yaml` (every node), `controlplane.yaml` (control plane only) and `nodes/<node>.yaml`, applied in that order
- `.env` - Tailscale credentials and disk paths, substituted into the patches as `${VAR}`

The configs use the v1.13 document layout (`configLayout` in `cluster.yaml`), which the nodes run.

### Config layout: staying on v1.13

Decided 2026-10-25, while the cluster runs Talos v1.14.4. Talos v1.14 introduced
a new config layout: most `machine.*` and `cluster.*` settings move into ~30
dedicated documents (`KubeletConfig`, `KubeNodeConfig`, `ResolverConfig`,
`UserVolumeConfig`, ...). We stay on the v1.13 layout because:

- **It is supported.** Talos marks the old fields deprecated but honored, and an
  existing config keeps working across upgrades. No removal version is announced.
- **A full move isn't possible yet.** `machine.kubelet.extraMounts`, which
  Longhorn needs on every node, has no equivalent in the new documents. A
  deprecated field and its replacement document are rejected together, so a
  partial move needs care.
- **Generating v1.14 changes behavior, not just layout.** A v1.14 `gen config`
  also turns on defaults the nodes don't have today: `SecurityProfileConfig`
  workload isolation (which disables the in-tree iSCSI volume plugin), weekly
  `FilesystemTrimConfig` (already covered by the `fstrim-*` CronJobs), a
  stricter `KubeAuthenticationConfig`, an explicit control-plane `NoSchedule`
  taint, and flannel on VXLAN port 4789. Each would need pinning back to current
  behavior.

Cluster networking already uses `KubeNetworkConfig` in `patches/all.yaml`.
That patch deletes the conflicting legacy `cluster.network` section.
The control plane omits `KubeFlannelCNIConfig` and disables kube-proxy.
[Bootstrap](bootstrap.sh) installs Cilium before Argo CD. See
[Cilium ownership](../kubernetes/infra/cilium/README.md#ownership).

Revisit when Talos announces a removal date for the old fields, or when the new
documents cover kubelet extra mounts. The migration then means translating every
patch, pinning each new default, and comparing what the nodes actually run
(kubelet spec, static pod flags, network config) before and after, one node at
a time.

### Configure your environment

Create a `.env` file with your secrets:

```bash
cd talos/
cp .env.example .env
```

Edit `.env` to add your Tailscale OAuth client and the nodes' by-id disk paths (see the comments in `.env.example`).

### Customize cluster.yaml and patches (if needed)

- **Nodes** - each entry in `cluster.yaml` `nodes:` needs a matching `patches/nodes/<name>.yaml` (hostname, labels, disks, Tailscale)
- **Talos/Kubernetes versions** - `talosVersion` and `kubernetesVersion` in `cluster.yaml` (Renovate bumps these)
- **Machine config** - edit the patch that covers the nodes you mean to change

### Generate configs

Run the generator script:

```bash
./generate-configs.sh
```

Example output:
```
==> Loading environment from .env file

==> Using existing secrets from secrets.yaml

==> Generating Talos configs with talosctl

Generated configs in clusterconfig/

Install talosconfig to /Users/you/.talos/config? [Y/n] y

==> talosconfig installed and configured for beelink.catfish-mountain.ts.net

==> Config generation complete!
```

This creates:
- `clusterconfig/homelab-<hostname>.yaml` - Machine config for each node
- `clusterconfig/talosconfig` - Your talosctl client config
- `secrets.yaml` - Cluster secrets (CA certs, keys, tokens), created on the first run only

**Important**: The `clusterconfig/` directory and `secrets.yaml` contain secrets and should NOT be committed to git. They're backed up in the Bitwarden item "Homelab Bootstrap Secrets" (with `.env`), the only copy outside this machine. You'll need `secrets.yaml` for disaster recovery or regenerating configs. `generate-configs.sh` notes this at the top of each file it writes and reminds you to update the item: `talosconfig` gets a new client certificate on every run.

### Adding a new node later

To add a new worker node:

1. Add the node to `cluster.yaml`:
   ```yaml
   nodes:
     # ... existing nodes ...
     - name: new-node
       role: worker
       installDisk: /dev/mmcblk0  # or appropriate disk
       schematic: <schematic-id>
   ```
   and create `patches/nodes/new-node.yaml` with its `HostnameConfig`, labels and Tailscale `ExtensionServiceConfig`, modeled on `rpi5.yaml`.

2. Regenerate configs: `./generate-configs.sh`
3. Flash and boot the new device with Talos
4. Apply the new config: `talosctl apply-config --insecure -n <ip> -f clusterconfig/homelab-new-node.yaml`

## Step 4: Boot Nodes and Apply Configs

Discovery and safe reboot require Python 3 for IPv4 subnet selection.
Check the proposed scan range before accepting it. Discovery tries every
host in the chosen prefix. Use a smaller subnet for large networks.

Boot all nodes. They'll get DHCP addresses on your local network initially.

**Note:** If reinstalling on a system that previously had Talos, you'll see a boot menu:
- Select **"Talos (Reset system disk)"** to wipe the existing installation
- Then reboot and select **"Talos"** to enter maintenance mode

Run the apply script - it will scan for Talos nodes and show their MAC addresses and disks to help identify them:

```bash
./apply-configs.sh
```

Example output:
```
==> Found configs for: beelink rpi5

==> Scanning for Talos nodes on 192.168.1.0/24
  Found: 192.168.1.52 | MAC: 2c:cf:67:xx:xx:xx | Disks: mmcblk0 (64GB)
  Found: 192.168.1.50 | MAC: dc:a6:32:xx:xx:xx | Disks: mmcblk0 (62 GB) nvme0n1 (2 TB)

==> Match nodes to configs
Which node is 'beelink'?
  [1] 192.168.1.50 | MAC: dc:a6:32:xx:xx:xx | Disks: mmcblk0 (62 GB) nvme0n1 (2 TB)
  ...
```

After applying, **remove the USB drive** and the node will reboot into Talos from the internal drive.

Wait 2-3 minutes for Tailscale to connect, then verify the node is reachable via Tailscale:

```bash
talosctl health
```

## Step 5: Bootstrap the Cluster

Run the bootstrap script to initialize the cluster and set up GitOps:

```bash
./bootstrap.sh
```

The script will:
1. Bootstrap the Talos cluster (`talosctl bootstrap`)
2. Retrieve and install kubeconfig
3. Install Cilium via Helm from `kubernetes/infra/cilium` and wait
   for the nodes to become Ready. The `cilium` Application adopts the same
   objects later.
4. Prompt for secrets (ArgoCD admin password and Bitwarden access token)
5. Create the required Kubernetes secrets
6. Install core ArgoCD via Helm using `argocd-bootstrap-values.yaml`. The
   bootstrap render omits HTTPRoutes and ExternalSecrets, whose CRDs do not
   exist yet on a clean cluster.
7. Apply the root GitOps application. Its infra ApplicationSet starts the
   `traefik-crds` and `external-secrets` apps, which install the Gateway API
   and External Secrets CRDs.
8. Wait for those CRDs and for the full `argocd` Application to sync. The
   GitOps app then adds ArgoCD's HTTPRoutes and webhook ExternalSecret.
9. Verify the deployment.

The bootstrap secret `argocd/argocd-secret` holds the bcrypt hash of the admin
password you enter. Keep the password in your password manager; it cannot be
recovered from that hash. The optional `external-secrets/bitwarden-access-token`
secret holds the Bitwarden Secrets Manager machine account token. If you skip
it, add it before expecting Bitwarden-backed secrets to sync.

If bootstrap stops before the root Application is created, rerun the script;
Helm will upgrade the partial core installation. Once the root Application
exists, rerunning the script leaves the ArgoCD Helm release alone and waits
for GitOps to finish the handoff. Check `kubectl get applications -n argocd`
and `kubectl describe application argocd -n argocd` if the handoff times out.

Once complete, access the UI while connected to Tailscale:
- `https://argocd.catfish-mountain.com`
- Username: `admin`
- Password: (what you entered during bootstrap)

---

## Maintenance Commands

For administration without Tailscale or public login, see the
[local break-glass runbook](../docs/local-break-glass-access.md).

### Check node status
```bash
talosctl health
talosctl services
```

### View logs
```bash
talosctl logs kubelet
talosctl logs ext-tailscale  # Tailscale extension service
```

### Apply a config change

Apply over the node's LAN IP rather than its Tailscale hostname, so the
Tailscale extension restarting mid-apply can't cut the connection. Home
workers take their addresses from DHCP (beelink is static, `192.168.1.50`);
`kubectl get nodes -o wide` shows the current ones:

```bash
talosctl -n <node-lan-ip> -e 192.168.1.50 apply-config -f clusterconfig/homelab-<node>.yaml
```

### Upgrade Talos

Routine upgrades run through tuppr - see `kubernetes/infra/tuppr/README.md`.
To upgrade a node by hand (with tuppr's Talos gate off), upgrade the local
`talosctl` first (`brew upgrade siderolabs/tap/talosctl`).
Then drain the node exactly as for a reboot - steps 1-5 of
`scripts/safe-reboot-node.sh` (cordon, wait for Slurm jobs, drain, wait for
Longhorn volumes to detach) - and upgrade it over its LAN IP, so the Tailscale extension restarting
mid-upgrade can't cut the connection:

```bash
talosctl -n <node-lan-ip> -e 192.168.1.50 upgrade --drain=false \
  --image factory.talos.dev/installer/<schematic-id>:vX.Y.Z
kubectl wait --for=condition=Ready node/<node> --timeout=900s
kubectl uncordon <node>
```

Keep the endpoint (`-e`) on beelink, the control-plane node: `talosctl`
fetches its kubeconfig from the endpoint, and a worker serves none.
`--drain=false` hands the drain to the `kubectl` step above. The `tuppr` pod
tolerates cordoned nodes and may stay on the node through the drain; it is
stateless, so leave it.

### Restore etcd from a snapshot

`etcd-backup` in `kubernetes/infra/cluster-maintenance` snapshots etcd daily
to rpi5's USB SSD (`/var/mnt/usb/etcd-backups`, 7 days) and to Garage (30
days). To rebuild the control plane from one, e.g. after losing beelink's
`/var`:

```bash
# Find rpi5's current DHCP lease using docs/local-break-glass-access.md.
# Beelink has a static LAN address.
printf 'Verified rpi5 LAN address? '
read -r RPI5_IP
# 1. Fetch the newest snapshot straight from rpi5 (works with the API down)
talosctl -n "$RPI5_IP" -e "$RPI5_IP" ls /var/mnt/usb/etcd-backups
talosctl -n "$RPI5_IP" -e "$RPI5_IP" cp /var/mnt/usb/etcd-backups/<file> .

# 2. Once beelink is back in maintenance/booting with etcd waiting for
#    bootstrap, recover from it instead of a plain bootstrap
talosctl -n 192.168.1.50 -e 192.168.1.50 bootstrap --recover-from=./<file>
```

Longhorn volumes, PV bindings and every other live object come back as they
were at the snapshot; ArgoCD then reconciles anything newer from Git.

### Reset a node (wipe and rejoin)
```bash
talosctl reset --nodes <node>.<tailnet>.ts.net --graceful=false
```

### Safe Node Reboots (CRITICAL for Longhorn)

**⚠️ NEVER USE `talosctl reboot` DIRECTLY ON NODES WITH LONGHORN VOLUMES**

Direct reboots can cause filesystem corruption because:
- Longhorn volumes remain attached during the reboot
- Pending writes are not flushed before shutdown
- Volumes are not cleanly unmounted
- Result: XFS corruption, data loss, volumes stuck in "faulted" state

**Always use the safe reboot script:**

```bash
./scripts/safe-reboot-node.sh <node-name>

# Example
./scripts/safe-reboot-node.sh beelink
```

Reboot one node at a time, and let beelink settle (pods Running, NVMe idle)
before the next disruptive change; see "Pace the disruptive steps" in
`kubernetes/infra/tuppr/README.md`.

The script performs these steps automatically:
1. Validates the node against `cluster.yaml` and pins the Kubernetes and Talos
   `homelab` contexts to the configured endpoint, regardless of the current context.
2. Cordons the node, then **waits for its Slurm jobs to finish**, with no
   time limit, printing which jobs it is waiting on every minute. Cordoning
   drains the Slurm node, so no new jobs start meanwhile. Nodes without Slurm
   pass straight through.
3. Drains the node (5-minute drain timeout).
4. **Waits for Longhorn's observed attachment state to clear**. A pending
   detachment, failed or malformed API response, or timeout aborts the reboot.
5. Aborts if any pod with a PVC still runs on the node, including DaemonSet pods.
   There is no storage-user exception; remove or relocate the pod before retrying.
6. Reboots via talosctl and waits for a changed boot ID and Ready condition.
7. Uncordons only after successful recovery. Any failure after cordoning leaves
   the node cordoned for inspection and a deliberate retry.

The detach wait defaults to 180 seconds and the reboot recovery wait to 600
seconds. `SAFE_REBOOT_DETACH_TIMEOUT` and `SAFE_REBOOT_RECOVERY_TIMEOUT` can
override these whole-second limits (also used by the mocked tests). Run the
offline behavior suite with `python3 -m unittest discover -s talos/scripts/tests`.

#### Manual Safe Reboot Procedure

If you need to do it manually:

```bash
# 1. Cordon the node
kubectl cordon <node-name>

# 2. Drain the node
kubectl drain <node-name> --ignore-daemonsets --delete-emptydir-data --timeout=300s --grace-period=120

# 3. CRITICAL: Verify all Longhorn volumes are detached
kubectl get volumes.longhorn.io -n longhorn -o json | \
  jq -r '.items[] | select(.spec.nodeID == "<node-name>") | .metadata.name'
# Output should be empty. If not, wait until all volumes detach.

# 4. Reboot the node
talosctl -n <node-name>.catfish-mountain.ts.net reboot

# 5. Wait for node to become Ready
kubectl wait --for=condition=Ready node/<node-name> --timeout=600s

# 6. Uncordon the node
kubectl uncordon <node-name>
```

**Why this matters:** The USB disk showing 11 unsafe shutdowns and the NVME showing 37 unsafe shutdowns in SMART data directly correlates with volume corruption. Each improper reboot risks filesystem damage.

---

## Troubleshooting

### Tailscale not connecting
```bash
talosctl logs ext-tailscale --nodes <node>
```

### Kubernetes API unreachable
Make sure you're using the Tailscale hostname/IP, not the LAN IP:
```bash
talosctl config endpoint <controlplane>.<tailnet>.ts.net
```

### Node not joining cluster
Check kubelet logs:
```bash
talosctl logs kubelet --nodes <node>
```

### Longhorn issues
If using Longhorn, verify iSCSI is loaded (requires `iscsi-tools` extension in your Talos image):
```bash
talosctl read /proc/modules --nodes <node> | grep iscsi
```
