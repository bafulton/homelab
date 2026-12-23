# Cilium migration record

On 2026-12-23, the four nodes moved to Cilium 1.20.6. The original plan
below describes a simultaneous change. **Do not run it verbatim.** The
actual cutover separated the allocators on each node and kept the control
plane available until the workers had passed connectivity checks.

1. Saved an etcd snapshot, generated both Talos configurations and cached
   the chart and images. Kept Cilium auto-sync paused. Installed the chart
   with an agent selector of `homelab.io/cutover: cilium` matching no nodes.
   Temporarily disabled the operator's unmanaged pod restarts and node taint
   handling. Flannel and kube-proxy used OnDelete and excluded nodes labeled
   `transition` or `cilium` under the same key.
2. Used the safe reboot script with temporary cutover steps, in order
   ocifree, research, rpi5, beelink. After drain and volume detachment,
   labeled the node `transition`, waited for the old networking pods to
   leave, then rebooted. Only after a changed boot ID did we label it
   `cilium`. Check the agent on that specific node and node readiness before
   uncordoning. DaemonSet rollout status can still reflect the old node count.
3. Enabled peer routes independently before the Pi reboot. Existing Flannel
   routes were left alone. While the Pi restarted, two temporary /25 routes
   on beelink covered the Pi's /24 via 192.168.1.84 on enp1s0, overriding
   stale VXLAN. Beelink's reboot cleared them. Verified both protocol 242
   routes and waited for healthy Longhorn replicas before draining beelink.
4. Applied the Talos change without reboot before the last drain. Refreshed
   manifests at the same Kubernetes version once all four agents were up
   and both old DaemonSets had zero desired pods.
5. Applied the steady-state chart with Helm while auto-sync was paused.
   Waited for all four agents, removed the temporary node labels and
   enabled Argo CD auto-sync.

For a future reversal, plan the same separation in reverse. Verify live
GitOps reconciliation is paused, keep working networking through each
storage drain and ensure only one allocator serves a node's pod range.
Account for asymmetric home routes during mixed operation. The historical
cluster-wide uninstall sequence below was never exercised and can break
the very storage controllers needed to drain. Use independent LAN access
where available. This cutover used the Talos extension over Tailscale with
an accepted risk of losing remote access.

## Original proposal (historical)

Moving the cluster from Talos-managed Flannel and kube-proxy to Cilium, and
back. This is a direct cutover in a downtime window, not a rolling migration.
Pod networking is unreliable between installing Cilium and the last node
reboot.

Each direction ends with a safe rolling reboot of every node. A reboot clears
everything the old datapath left in the kernel: kube-proxy's nftables tables,
Flannel's `flannel.1` and `cni0` links and routes, Cilium's BPF programs and
`CILIUM_*` iptables chains, and the CNI configs in tmpfs `/etc/cni`. It also
recreates every pod on the new CNI. Tailscale and Talos firewall state come
back from the node's own configuration, so no shared rule is ever flushed by
hand.

Commands run from the repository root unless they `cd talos`. `$K8S` is the
running Kubernetes version, `v1.37.4` from `talos/cluster.yaml`.

## Before the window

1. **Be on the home LAN and prove local API access.** Run the checks in
   [local break-glass access](../../../docs/local-break-glass-access.md) for
   beelink (`192.168.1.86:50000` and `:6443`) and the Pi
   (`192.168.1.84:50000`), with Tailscale off on the workstation. Don't start
   if either fails: it is the way back if the tailnet path to the nodes
   breaks mid-cutover.
2. **Merged ahead of time:** the paused `cilium` app, `subnet-route-steering`
   with `peerRoutes.enabled: false`, and the bootstrap step. Check the
   `cilium` Application is OutOfSync with no resources applied.
3. **Recheck compatibility.** Read the Cilium release notes and open issues for
   the pinned release against the running Kubernetes version, especially
   native routing, kube-proxy replacement and socket LB.
4. **Pre-pull images** onto every node so a registry hiccup can't stall the
   agents. Take the digests from a render:

   ```sh
   helm dependency update kubernetes/infra/cilium
   helm template cilium kubernetes/infra/cilium -n kube-system |
     yq -N '.. | select(has("image")) | .image' | sort -u
   for ip in 192.168.1.86 192.168.1.84 100.70.43.110 100.93.4.84; do
     for image in <each image above>; do talosctl -n "$ip" image pull "$image"; done
   done
   ```

5. **Keep both configurations local.** Generate the current (Flannel) machine
   configs and keep a copy outside the repo, along with this file:

   ```sh
   (cd talos && echo n | ./generate-configs.sh) &&
     cp -R talos/clusterconfig ~/cilium-rollback-clusterconfig
   ```

6. **Baseline.** Run the [connectivity check](../../../scripts/network-isolation/README.md)
   and save its output. Note pods that are already not Running:
   `kubectl get pods -A --field-selector=status.phase!=Running,status.phase!=Succeeded`.
   Enforcement stays `never` throughout, so the existing NetworkPolicies keep
   having no effect.

## Forward: Flannel to Cilium

1. **Stop Talos deploying Flannel and kube-proxy.** Merge the Talos PR that
   removes `KubeFlannelCNIConfig` and sets `cluster.proxy.disabled`. Then
   generate, apply to the control plane, and refresh manifests:

   ```sh
   git pull
   cd talos && echo n | ./generate-configs.sh
   talosctl -n 192.168.1.86 -e 192.168.1.86 apply-config -f clusterconfig/homelab-beelink.yaml
   talosctl -n 192.168.1.86 -e 192.168.1.86 upgrade-k8s --from "$K8S" --to "$K8S" --dry-run
   talosctl -n 192.168.1.86 -e 192.168.1.86 upgrade-k8s --from "$K8S" --to "$K8S"
   cd ..
   ```

   Talos-owned objects are not in Argo CD, so check them directly:

   ```sh
   talosctl -n 192.168.1.86 -e 192.168.1.86 get manifests | grep -Ei 'flannel|proxy'  # expect nothing
   kubectl -n kube-system get ds kube-flannel kube-proxy
   ```

   If Talos left either DaemonSet behind, delete it, along with Flannel's
   `kube-flannel-cfg` ConfigMap. Existing pods keep working on the stale
   rules for now.

2. **Install Cilium** with the same chart and values the Application renders.
   This doesn't depend on Argo CD working mid-cutover:

   ```sh
   helm dependency update kubernetes/infra/cilium
   helm upgrade --install cilium kubernetes/infra/cilium -n kube-system --wait --timeout 10m
   kubectl -n kube-system rollout status ds/cilium
   ```

   Each agent installs `cilium-cni` and `route-mtu` in `/opt/cni/bin`, then
   publishes `05-cilium.conflist` and sets aside every other conflist
   (`cni.exclusive`). New pods get Cilium; old pods stay on `cni0` until
   their node reboots.

3. **Hand both apps to GitOps.** In one commit, remove `syncPolicy` from
   `kubernetes/infra/cilium/values.yaml` and set `peerRoutes.enabled: true` in
   `kubernetes/infra/subnet-route-steering/values.yaml`. Push, then wait for
   `cilium` to be Synced with no diff against what Helm installed.

   Steering leaves Flannel's `flannel.1` routes in place ("leaving foreign
   route" in its log) until the reboot removes them. If Argo CD can't sync
   yet, carry on: its pods come back on Cilium after their node reboots.

4. **Reboot every node**, one at a time, with
   `talos/scripts/safe-reboot-node.sh <node>`: rpi5, beelink, research,
   ocifree. Before moving on, check the node is Ready, its Cilium agent is
   healthy (below), and on home nodes the steering pod logged `added route`
   for the peer.

5. **Verify**, then run the connectivity check and compare with the baseline.

## Checks

```sh
for agent in $(kubectl -n kube-system get pod -l k8s-app=cilium -o name); do
  kubectl -n kube-system exec "$agent" -c cilium-agent -- cilium-dbg status |
    grep -E '^(Kubernetes|KubeProxyReplacement|Routing|Masquerading|Cluster health):'
done
```

Expect `Kubernetes: Ok` on all four, `KubeProxyReplacement: True`,
`Routing: Network: Native Host: Legacy` and `Masquerading: IPTables`. Repeat after 15 minutes and check agent restart counts stay flat:
that is the tailnet API path holding up on the remote nodes.

- **No Hubble TCP listener:** nothing listens on 4244 on any node
  (`talosctl -n <ip> netstat -l | grep 4244`).
- **Home peer routes**, on beelink and rpi5 respectively:

  ```sh
  talosctl -n 192.168.1.86 get routes | grep '10.244.1.0/24'  # via 192.168.1.84, enp1s0
  talosctl -n 192.168.1.84 get routes | grep '10.244.0.0/24'  # via 192.168.1.86, end0
  ```

  Remote `/24`s appear only in table 52 on `tailscale0`.
- **Fresh pod MTUs**, on each node: use the node check in
  [Pod route MTUs](../route-mtu/README.md#check-a-node). Expect `eth0` at
  1450, the default route unchanged, and `10.244.0.0/16` and `10.96.0.0/12`
  at `mtu 1280`.
- **No Flannel leftovers:** no `flannel.1` or `cni0` in
  `talosctl -n <ip> get links`. kube-proxy's nftables tables went with the
  reboot, and nothing recreates them now that Talos no longer deploys it.

Application smoke tests (Home Assistant, games, media, Time Machine) come
after these.

## Reverse: Cilium to Flannel

Restores Flannel and kube-proxy as they were before the cutover, with the
same split MTU: Flannel `backendMTU: 1500` for 1450-byte pod interfaces, and
route-mtu's 1280 routes from its Flannel installer.

1. **Take steering's routes out and stop GitOps reinstalling Cilium.** In
   one commit, set `peerRoutes.enabled: false` and put back
   `syncPolicy: {autoSync: false}` in `kubernetes/infra/cilium/values.yaml`.
   Push and sync. Confirm each home steering pod logged `deleted obsolete
   route`, so Flannel can add its own routes. If Argo CD can't sync, the
   routes go when the node reboots in step 4.
2. **Remove Cilium.** The Application no longer syncs, and deleting it would
   not delete its resources, so uninstall the release Helm installed:

   ```sh
   helm uninstall cilium -n kube-system --wait
   ```

   Leave `cilium-cni` in `/opt/cni/bin`: kubelet needs it to tear down pods
   that still have Cilium sandboxes.
3. **Bring Flannel and kube-proxy back.** First confirm the route-mtu
   installer is still registered, so new Flannel pods get it:

   ```sh
   kubectl get mutatingadmissionpolicy,mutatingadmissionpolicybinding flannel-route-mtu
   ```

   Then revert the Talos commit, regenerate, apply and refresh manifests
   exactly as in forward step 1. If the repo isn't usable, apply
   `~/cilium-rollback-clusterconfig/homelab-beelink.yaml` instead. Check
   `kube-flannel` and `kube-proxy` are back and that the Flannel pods list
   `install-route-mtu` among their init containers.
4. **Reboot every node** with `talos/scripts/safe-reboot-node.sh`, in the same
   order. This clears Cilium's BPF and iptables state and its conflist, and
   recreates every pod on Flannel.
5. **Verify** with the route-mtu node check (`flannel.1`, `cni0`, 1450-byte
   interfaces, 1280 routes) and the connectivity check.

`talos/bootstrap.sh` follows the Talos patches. After the revert it skips
Cilium again, so a fresh bootstrap gets Flannel.
