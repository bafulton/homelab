# oci-node

Talos workers on Oracle Cloud that join the homelab cluster over Tailscale.
Today that is one worker, **`ocifree`**: an Always Free Ampere A1 VM (2 OCPU /
12 GB, arm64) in AD-1, in its own VCN `10.21.0.0/24`.

Each entry in `workers` (`variables.tf`) is one instance of the
[`oci-talos-worker`](modules/oci-talos-worker/) module at
`module.worker["<name>"]`: the instance plus its own VCN, internet gateway,
route table, security list, DHCP options and subnet. The name is the node
name, the VNIC hostname and the tailnet hostname.

## Reconciliation

The cluster runs this workspace with the Kubernetes backend and applies its
plans automatically. Plans stay private. The runner gets OCI credentials and
`compartment_ocid` from `oci-credentials`, and writes the machine configs from
the Bitwarden secret "OpenTofu OCI Talos Worker Configs" into
`workers.auto.tfvars.json` in the workspace (`oci-node-worker-configs`, via
`fileMappings`). See [`kubernetes/infra/opentofu`](../../kubernetes/infra/opentofu/README.md).

Root PKI, config generation and Tailscale credentials stay outside OpenTofu:
`talos/generate-configs.sh` produces each worker's config from
`talos/secrets.yaml` and `talos/.env`, and only the generated worker config is
stored in Bitwarden, as `{"worker_configs": {"<name>": "<worker YAML>"}}`.

## What stays fixed

Everything about a worker is set at launch and kept:

- **Boot image.** `talos_version` names the image `talos-<version>-arm64`,
  built by `build-oci-image.sh`. It is the version the worker launched with,
  not the fleet's: Talos and Kubernetes upgrades happen in place via tuppr.
  The plan requires exactly one available image by that name.
- **Placement.** `availability_domain` is pinned by number, and
  `fault_domain` where it was recorded.
- **Machine config.** The launch `user_data` is immutable and ignored after
  launch. Config changes are applied with `talosctl`. Instance metadata is
  sensitive.
- **Replacement is refused.** `prevent_destroy` on the instance, VCN and
  subnet fails any plan that would replace or remove them, including a changed
  image, AD, VCN range or VNIC detail, or a worker removed from `workers`.

Shape changes (OCPUs, memory) are in-place updates and reboot the instance.

## Capacity

The tenancy is on Pay As You Go, so OCI accepts launches beyond the Always
Free allowance and bills them (see [the budget](../README.md#oracle-cloud-free-tier-budget)).
`workers` is validated against the A1 allowance of 2 OCPU / 12 GB in total.
`ocifree` uses all of it, so a second A1 worker must be marked
`billable = true`, a deliberate choice to pay. Placement is never chosen by
remaining quota.

## Adding a worker

1. Add the node to `talos/cluster.yaml` and `talos/patches/nodes/`, run
   `talos/generate-configs.sh`, and add its generated worker config to the
   Bitwarden secret under its name.
2. Build its boot image: `./build-oci-image.sh vX.Y.Z`.
3. Add it to `workers` with that `talos_version`, an AD, a VCN range of its
   own, and its shape and size.

The plan proposes only the new worker's seven resources and leaves existing
workers unchanged. Merging launches it.

## Workstation use

For [recovery](../recovery.md) only, with reconciliation suspended. `source
./env.sh` exports `TF_VAR_compartment_ocid` from `~/.oci/config`, which the
provider also reads. Supply the machine configs from a private var file
outside the repo, by absolute path:

```sh
umask 077
# $recovery is a private directory on encrypted storage
../workspace oci-node --offline "$recovery" -- plan -var-file="$recovery/workers.tfvars.json"
```

The var file has the same shape as the Bitwarden secret. Never commit it;
`*.tfvars.json` under `opentofu/` is gitignored. Never run a bare apply
against an empty state.

## Networking (two planes)

- **Management / join:** Tailscale (the node IP is the Tailscale address; the
  API endpoint is `beelink.catfish-mountain.ts.net`).
- **Pod mesh:** Tailscale subnet routes. The node runs `--accept-routes
  --snat-subnet-routes=false` and advertises its own pod `/24`, so cross-location
  pod traffic rides Tailscale directly — which handles NAT traversal, the home's
  dynamic IP, and dual-stack, and egresses on `41641/udp` (already open). No
  extra inbound port is needed. The home nodes additionally advertise their node
  `/32` so this node can reach the apiserver ClusterIP. See `talos/README.md`
  "Cross-node pod networking" and `infra/subnet-route-steering`.

Each VCN's DHCP options have no SearchDomain, so pods resolve external names
(see the comment in `modules/oci-talos-worker/network.tf`).

## Post-join: nothing to wire up

Everything is declarative in the Talos config, so the node is reachable and its
pod routes are advertised the instant it registers. A new worker boots from its
image, the tailscale extension connects, and it joins via the beelink API
endpoint and goes `Ready` as a `homelab.io/location=remote` worker.

Validate: the goldpinger graph (`goldpinger.catfish-mountain.com`) shows the
worker healthy to both home nodes, and a pod on it resolves CoreDNS and reaches
an off-node ClusterIP.

## Public PR plans

The branch planner posts this workspace's PR plans as comments on the public
repository. Mark any new value that shouldn't be public `sensitive`, and check
the provider schema: plans print every attribute it doesn't mark sensitive.

The tenancy OCID and the workers' addresses are sensitive.
