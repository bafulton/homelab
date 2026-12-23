# Pod route MTUs

[Cilium](../cilium/README.md) installs this chained plugin on every node.
Its init container copies the binary before publishing `05-cilium.conflist`.
The plugin runs once after `cilium-cni`. This separate chart keeps the
Flannel-only admission policy available for [rollback](../cilium/cutover.md#reverse-cilium-to-flannel).
It does not modify Cilium pods.
The plugin sets an MTU for selected destinations while leaving the pod
interface and default route unchanged. Linux can then fragment ordinary
UDP datagrams before they reach a smaller link. A socket that forbids
fragmentation can still receive `EMSGSIZE`.

Both cluster CIDRs use the Tailscale MTU because pod IPs and Service IPs can
both lead to remote backends. Adding nodes within the pod CIDR needs no
change. Node routing
still selects the LAN or Tailscale path. Host-network pods bypass CNI.

## Route configuration

Each entry in `values.yaml` pairs an IPv4 `cidr` with its `mtu`. Keep the pod
and Service ranges aligned with `KubeNetworkConfig`. For another network,
add an entry with the smallest MTU supported on its paths from all nodes.
A route cannot exceed the pod interface MTU. See the [plugin configuration
example](../../../images/route-mtu/README.md) for mixed MTUs.

The `routes` format requires version 1.1 or later. If reverting to 1.0,
restore the previous chart configuration and `image.tag` together.

## Flannel fallback

A MutatingAdmissionPolicy prepends an installer to new Flannel pods. The
installer copies its executable to `/opt/cni/bin/route-mtu`, then writes
`/etc/cni/net.d/cbr0/route-mtu.conf`. It publishes each file by atomic rename,
runs as root with all capabilities dropped and exits.

[libcni](https://github.com/containernetworking/cni/blob/v1.3.0/libcni/conf.go)
appends the configuration under the network name `cbr0` after Flannel and
portmap. Flannel writes `10-flannel.conflist` last, triggering
[containerd's directory watcher](https://github.com/containerd/containerd/blob/v2.3.7/internal/cri/server/cni_conf_syncer.go).
A nested file edit alone might not trigger a reload. The installer runs on
each boot because `/etc/cni` is tmpfs.

## Install or upgrade

For the active Cilium path, update the pinned installer in
[`cilium/values.yaml`](../cilium/values.yaml) and the fallback values here
together. Run both charts' `tests/check.sh`. After sync check that
`install-route-mtu` completed on each agent before checking new pods.
Existing sandboxes retain their original routes until recreated.

### Flannel installer

Renovate opens the upgrade PR, which changes `image.tag` (version and
digest together). It is never automerged. Before merging it:

1. Verify [image availability](../../../images/README.md). From the
   repository root, resolve the tag once and check anonymous pulls for both
   architectures.

   ```sh
   (
     set -eu
     work=$(mktemp -d)
     export DOCKER_CONFIG="$work"
     image=ghcr.io/bafulton/route-mtu
     digest=$(crane digest "${image}:$(cat images/route-mtu/VERSION)")
     for arch in amd64 arm64; do
       crane pull --platform "linux/$arch" "$image@$digest" "$work/$arch.tar"
     done
     printf '%s\n' "$digest"
   )
   ```

2. Check that the PR's digest matches the one printed above, the
   multi-platform index. Pre-pull that exact image into the CRI namespace on
   each node. A cache miss during a registry
   outage can block Flannel startup.
3. Sync the chart through GitOps and verify the policy and binding exist.
   Admission runs on pod creation. Recreate existing Flannel pods one node
   at a time, including after initial bootstrap if Flannel preceded GitOps.
4. Before continuing, check that `install-route-mtu` completed before
   `install-config`, the node is Ready and a fresh workload pod has the
   expected routes. Existing workloads retain their routes until their pod
   network namespaces are recreated.

### Check a node

Run from the repository root with `node` set to the Kubernetes node name.
Compare each explicit route MTU with `values.yaml`. The more specific local
subnet, default route and interface MTU should be unchanged.

```sh
: "${node:?Set node to the Kubernetes node name}"
kubectl get node "$node"
kubectl -n kube-system get pods -l 'k8s-app in (flannel,cilium)' --field-selector "spec.nodeName=$node" \
  -o 'custom-columns=NODE:.spec.nodeName,INIT:.spec.initContainers[*].name,EXIT:.status.initContainerStatuses[*].state.terminated.exitCode'
kubectl run "mtu-check-$node" --rm -i --restart=Never \
  --image="ghcr.io/bafulton/homelab-toolbox:$(cat images/homelab-toolbox/VERSION)" \
  --overrides="{\"spec\":{\"nodeName\":\"$node\",\"automountServiceAccountToken\":false}}" \
  --command -- sh -ec 'ip link show eth0 && ip -4 route show'
```

Changing the interface MTU is a separate [Talos operation](../../../talos/README.md#cross-node-pod-networking).
Verify required routes on every node before increasing the interface MTU.

## Flannel recovery

For a regression, restore the previous compatible `image.tag` and settings
together. Recreate Flannel pods one node at a time and repeat the checks.

If the installer blocks Flannel startup, an empty `image.tag` omits the policy
and binding. Verify removal after GitOps sync because Argo CD may refuse to
prune an entire application. Recreate the affected Flannel pod without the
installer. A previously written drop-in remains active until removed or the
node restarts.

Before removing the plugin, ensure the interface MTU is safe for every
path without the extra routes. Follow the Talos procedure if it needs to
change. With the installer removed from Flannel pods, use
`talos/scripts/safe-reboot-node.sh` one node at a time to clear the tmpfs
drop-in and recreate workloads. Keep the binary available for old sandbox
teardown. Verify fresh pods no longer have the plugin's route metrics.

## Compatibility

For Talos upgrades, verify the network name, the `cni` volume, the order of
init containers and support for external plugins in the conflist. The policy
provides its own hostPath because some Talos manifests omit `cni-plugin`.
The kubelet container cannot stat the host's `/opt/cni/bin`, so the installer
checks the directory by writing to it.

Keep the Flannel policy available during the rollback window. Cilium must install the binary
before publishing the Cilium conflist and append the plugin configuration
once after `cilium-cni` via `cni.configMap`. Recheck Service translation,
routing and fragment handling on the selected release.

The image build runs the Linux Go tests. Run
`bash kubernetes/infra/route-mtu/tests/check.sh` from the repo root for the
Helm checks and CIDR comparison.
