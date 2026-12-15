# Pod route MTUs (CAT-120)

Pinning the [image](../../../images/route-mtu) digest installs a policy for
new Flannel pods. An empty digest renders no policy. Raising the interface
MTU is a separate Talos change.

The target is a 1450-byte pod interface with two routes via the pod's existing
IPv4 gateway, both with MTU 1280. One covers pod IPs and one covers ClusterIPs
before Service translation. This gives a connected UDP sender the smaller MTU
on the first packet. Linux can fragment ordinary UDP locally. Applications that
explicitly forbid fragmentation can still get EMSGSIZE. External packets have
room for Cloudflare's QUIC handshake and Tailscale proxy encapsulation.

The rules follow the cluster CIDRs, so adding nodes needs no plugin change.
Flannel's directly connected same-node /24 still takes precedence. The existing
LAN steering rules and Tailscale subnet advertisements still choose the path.
Host-network pods bypass CNI.

## Installation

A built-in MutatingAdmissionPolicy adds an init container to the kube-flannel
DaemonSet's pods before install-config. It copies its own static executable to
/opt/cni/bin/route-mtu, then writes /etc/cni/net.d/cbr0/route-mtu.conf. Each
file is published by atomic rename. The installer needs root to write these
host directories, drops all capabilities and exits. There is no controller.

[libcni](https://github.com/containernetworking/cni/blob/v1.3.0/libcni/conf.go)
appends the configuration under the network name cbr0 after flannel and
portmap when reading 10-flannel.conflist. Flannel writes that file last, which
triggers [containerd's directory watcher](https://github.com/containerd/containerd/blob/v2.3.7/internal/cri/server/cni_conf_syncer.go).
A nested file edit alone might not trigger a reload. /etc/cni is tmpfs, so
the installer must run on every boot. The plugin enters each new pod network
namespace on ADD and verifies the routes on CHECK. The primary CNI removes
the interface and its routes on DEL.

## Rollout

1. After the image workflow publishes the version in images/route-mtu/VERSION,
   make the package public as described in [images](../../../images/README.md).
   Verify unauthenticated access to both linux/amd64 and linux/arm64. Pin the
   **multi-platform index digest** in values.yaml. A cache miss while the
   registry is unreachable blocks Flannel startup. Pre-pull the pinned image
   into the CRI namespace on each node before rolling it out.

   From the repository root, verify both images with an empty credential
   directory. Resolve the tag once so both pulls use the same index.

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

2. Merge the pinned chart with Flannel still at backendMTU 1330. Wait
   for the policy and binding to sync. On a new cluster GitOps runs after
   bootstrap, so also perform the next step there.
3. Recreate Flannel pods one node at a time, starting with ocifree. Check
   that install-route-mtu completed before install-config and the node is Ready.
   Use a fresh toolbox pod on each node to check both explicit route metrics.
   Existing pods keep their network namespace. Repeat after plugin upgrades.

```sh
kubectl -n kube-system get pods -l k8s-app=flannel -o wide
kubectl -n kube-system get pods -l k8s-app=flannel \
  -o 'custom-columns=NODE:.spec.nodeName,INIT:.spec.initContainers[*].name,EXIT:.status.initContainerStatuses[*].state.terminated.exitCode'
# Substitute the node being checked. Run from the repository root.
node=ocifree
kubectl run "mtu-check-$node" --rm -i --restart=Never \
  --image="ghcr.io/bafulton/homelab-toolbox:$(cat images/homelab-toolbox/VERSION)" \
  --overrides="{\"spec\":{\"nodeName\":\"$node\",\"automountServiceAccountToken\":false}}" \
  --command -- sh -ec 'ip link show eth0
    ip -4 route show exact 10.244.0.0/16 | grep "mtu 1280"
    ip -4 route show exact 10.96.0.0/12 | grep "mtu 1280"'
```

4. Only after every node passes, set backendMTU to 1500 in the control-plane
   patch. Follow the [Talos MTU procedure](../../../talos/README.md#cross-node-pod-networking)
   including the same-version Kubernetes manifest refresh and
   `talos/scripts/safe-reboot-node.sh` one node at a time. Verify eth0 is 1450
   and both routes are still 1280 after each reboot.
5. Verify cross-site TCP and connected UDP via pod IP and Service, the LAN
   path, the public canary, Jellyfin, QUIC and Valheim per CAT-120. Test large
   echoes with a receiver sized for them. The public canary reads only 2048
   bytes. Keep the HTTP/2 workaround until QUIC passes on every node.

## Recovery and migration

If the installer blocks pod creation, disable the binding and recreate the
affected Flannel pod. Reconcile the change in GitOps. Verify the binding is
actually gone, since Argo CD can refuse to prune an entire application.
A previously written drop-in remains active until removed or the node restarts.

For a planned rollback, first restore backendMTU 1330 if it was raised. Refresh
the manifest, disable the binding, recreate the Flannel pods without the
installer and perform the safe rolling reboot. This clears the tmpfs drop-in
and recreates the workloads. Keep the binary available for old sandbox teardown.
Confirm new pods have 1280-byte interfaces and no explicit Service route.

For Talos upgrades, verify the network name, the cni volume and install-config
order, and that the conflist allows external plugins. A fresh Talos 1.14.7
install lacks the older cni-plugin volume. The policy adds its own hostPath
without a kubelet type check because the kubelet container cannot stat the
host's /opt/cni/bin. The installer fails if the directory is missing.

For Cilium, retire this Flannel policy and arrange binary installation before
the Cilium conflist is published. Append the same plugin configuration once
after cilium-cni using cni.configMap. Recheck routing, Service translation
and fragment handling on the selected release.

## Verification

The image build runs the Linux Go tests. Run
`bash kubernetes/infra/route-mtu/tests/check.sh` from the repo root for the
Helm checks and CIDR comparison. An arm64 Talos 1.14.7 VM with Kubernetes
1.37.3 and containerd 2.3.7 recovered the two routes after a cold start with
the installer registry offline and its image cached. SELinux was permissive.
The compiled plugin also passed two-node Cilium 1.20.5 tests with simulated
1280-byte inter-node routes, including Traefik 3.8.2 and both socket LB modes.
These tests did not exercise the homelab's actual Tailscale paths.
