# Cilium migration record

On 2026-12-23, the four nodes moved to Cilium 1.20.6. The
cutover separated the allocators on each node and kept the control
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

- **Hubble** used only the local socket during cutover. The later
  [Relay deployment](README.md#hubble) enables mutual TLS on 4244.
  Verify local flows and the admin UI instead of expecting a closed port.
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

Run `python3 scripts/network-isolation/check.py --context homelab` without
`--enforce`. Run before waking Slurm's worker, which can reserve nearly all
memory on research. Check DNS and all four client results. Check the
[remaining LAN tests](https://linear.app/catfish-mountain/issue/CAT-166)
from the home LAN.

## Reverse: Cilium to Flannel

This is a planned reversal for Talos v1.14.8 and Kubernetes v1.37.4.
The staging objects passed server dry-run. The reversal has **not** been
exercised. Never uninstall the active CNI before draining storage. If
the API, Cilium or Longhorn already cannot support a drain, stop here and
restore [administrative access](../../../docs/local-break-glass-access.md)
and service health first. Do not force a reboot or restore etcd for an
ordinary CNI change.

### Prepare while Cilium is healthy

Run the blocks individually in one Bash session from a clean main checkout. Check both direct LAN endpoints with
the workstation off Tailscale, then reconnect it for the homelab contexts
and remote nodes. Coordinate a quiet window. Keep a fresh private snapshot.
The private recovery folder contains secrets. Its staging file contains
the eight pruned Talos objects with runtime metadata removed and both
DaemonSets restricted to nodes labeled `flannel`. Stop on a version,
topology or digest mismatch. Regenerate from matching Talos manifests
before attempting this after an upgrade.

```sh
set -eo pipefail
umask 077
R="$HOME/cilium-rollback-20261223"
K8S=v1.37.4
test "$(kubectl config current-context)" = homelab
kubectl get nodes -o wide -L homelab.io/cutover
kubectl get nodes -o json | jq -e '(.items|length)==4 and all(.items[];
  .status.nodeInfo.kubeletVersion=="v1.37.4" and
  (.status.nodeInfo.osImage|contains("v1.14.8")) and
  .metadata.labels["homelab.io/cutover"]==null)'
echo "7335856c7e981b2db9ca8f468cc073fb69aecf86ae2b351e08c3a199a690c76e  $R/stage-flannel.json" | shasum -a 256 -c -
kubectl create --dry-run=server -f "$R/stage-flannel.json" -o name
kubectl get mutatingadmissionpolicy,mutatingadmissionpolicybinding flannel-route-mtu
git apply --check talos/scripts/flannel-rollback.patch
cpctl() { talosctl --context homelab -e 192.168.1.86 -n 192.168.1.86 "$@"; }
cpctl etcd snapshot "$R/before-reversal-$(date +%s).snapshot"
python3 scripts/network-isolation/check.py --context homelab
```

Check the staged images and cache them on each node. Include the
installer injected by the Flannel admission policy.

```sh
{
  jq -r '.items[] | select(.kind=="DaemonSet") | .spec.template.spec |
    (.containers[], .initContainers[]?) | .image' "$R/stage-flannel.json"
  yq '.image.repository + ":" + .image.tag' kubernetes/infra/route-mtu/values.yaml
} | sort -u > "$R/rollback-images"
cat "$R/rollback-images"
for ip in 192.168.1.86 192.168.1.84 100.70.43.110 100.93.4.84; do
  while read -r image; do
    talosctl --context homelab -n "$ip" image pull "$image"
  done < "$R/rollback-images"
done
```

Confirm no concurrent upgrade, sync or Slurm job is running.
Prepare the Talos revert in Git but do **not** apply it to beelink yet.
Review the diff before pushing. Leave peer routes on for now.

```sh
git revert --no-commit ca7fe17f
yq -i '.syncPolicy.autoSync = false' kubernetes/infra/cilium/values.yaml
git add kubernetes/infra/cilium/values.yaml
git diff --cached
git commit -m 'Pause Cilium and prepare Talos networking reversal'
git push origin main
(cd talos && echo n | ./generate-configs.sh)
talosctl validate --mode metal --config talos/clusterconfig/homelab-beelink.yaml
```

Wait for the ApplicationSet. The check below must pass. Keep the Cilium
application paused even after rollback. Never manually sync it. The
restored Talos patch also makes bootstrap skip Cilium. The saved
`$R/clusterconfig/homelab-beelink.yaml` is a comparison copy from Dec 23,
which may predate other changes.

### Stage Flannel and kube-proxy with zero desired pods

```sh
paused() {
  kubectl -n argocd get application cilium -o json | jq -e '
    .spec.syncPolicy.automated.enabled==false and .operation==null and
    .status.operationState.phase!="Running"'
}
paused
ks() { kubectl -n kube-system "$@"; }
kubectl label nodes beelink rpi5 ocifree research homelab.io/cutover=cilium
ks patch ds cilium --type=merge -p '{"spec":{"updateStrategy":{"type":"OnDelete","rollingUpdate":null},"template":{"spec":{"nodeSelector":{"homelab.io/cutover":"cilium"}}}}}'
ks scale deployment cilium-operator --replicas=0
ks rollout status deployment/cilium-operator --timeout=120s
kubectl create -f "$R/stage-flannel.json"
ks get ds cilium kube-proxy kube-flannel -o wide
git apply talos/scripts/flannel-rollback.patch
```

Require Cilium 4/4 and Flannel and proxy 0/0. Scaling down the operator
prevents unmanaged pod restarts during mixed operation. The local patch
keeps all Slurm and Longhorn guards. It labels a drained node `transition`,
waits for old network pods to leave, then waits for a changed boot ID before
enabling Flannel and kube-proxy. It checks both pods and the route-mtu
installer on that node and leaves it cordoned. Retain old CNI binaries
for teardown. Reboot clears tmpfs CNI files, BPF and old kernel rules.
Never flush firewall tables or Tailscale rules.

After creating the Flannel service account, check admission before
draining anything. Expect `install-route-mtu` first and `install-config`
second. This probe must remain a server dry run.

```sh
ks get ds kube-flannel -o json | jq '
  . as $ds | .spec.template | .apiVersion="v1" | .kind="Pod" |
  .metadata.name="flannel-admission-check" |
  .metadata.ownerReferences=[{apiVersion:"apps/v1",kind:"DaemonSet",
    name:"kube-flannel",uid:$ds.metadata.uid,controller:true}]' |
  ks create --dry-run=server -f - -o json |
  jq -e '[.spec.initContainers[].name][:2]==["install-route-mtu","install-config"]'
```

### Move one node at a time

Run this block once for **ocifree**, then **research**. Before repeating
for **rpi5** and **beelink**, follow the home steps below. Stop on any
failure. Inspect the boot ID, label and pods before resuming a partially
completed node. Never relabel a running node directly between CNIs.

```sh
node=ocifree  # change for each invocation
paused
talos/scripts/safe-reboot-node.sh "$node"
ks get pods --field-selector "spec.nodeName=$node" -l 'k8s-app in (flannel,kube-proxy,cilium)' -o wide
kubectl get node "$node" -o wide
```

For the Pi add the temporary return routes below **before** checking
connectivity. On each node run the [fresh pod check](../route-mtu/README.md#check-a-node)
with the same `node`. Require interface MTU 1450, pod and Service routes
1280, successful installer and a Ready node. Then run the following.

```sh
kubectl uncordon "$node"
python3 scripts/network-isolation/check.py --context homelab
kubectl -n longhorn get volumes.longhorn.io -o json | jq -e '
  all(.items[]; .status.state=="detached" or
    (.status.state=="attached" and .status.robustness=="healthy"))'
```

Compare attached volumes and workloads to the baseline. Wait for all
expected attachments and replicas to recover before the next drain.

### Home steps

Before the Pi drain, protect both LAN paths with temporary, more specific
routes. These commands assume the Dec 23 CIDRs and interfaces. Inspect
`ip -4 route show table main` first. Stop if conflicting /25s exist.
Use `add`, never `replace`. Keep steering itself enabled for rule 5260.

```sh
lan() {
  local pod
  pod=$(ks get pods -l app.kubernetes.io/name=subnet-route-steering --field-selector "spec.nodeName=$1" -o name)
  shift
  ks exec "$pod" -- ip -4 route "$@"
}
pi_routes() {
  for half in 0 128; do
    lan rpi5 "$1" "10.244.0.$half/25" via 192.168.1.86 dev end0 proto static
  done
}
lan beelink show table main
lan rpi5 show table main
for half in 0 128; do
  lan beelink add "10.244.1.$half/25" via 192.168.1.84 dev enp1s0 proto static
done
pi_routes add
yq -i '.peerRoutes.enabled = false' kubernetes/infra/subnet-route-steering/values.yaml
git commit -m 'Return home peer routes to Flannel' -- kubernetes/infra/subnet-route-steering/values.yaml
git push origin main
```

Wait for steering to sync. Require `lan beelink show proto 242` and
`lan rpi5 show proto 242` empty and both /25 pairs still present.
Run the node block for rpi5. Its reboot clears its temporary routes.
Once the Pi steering pod is Running, run `pi_routes add` again to override
any stale VXLAN path to beelink. Check both directions with
`lan rpi5 get 10.244.0.10` and `lan beelink get 10.244.1.10`. Finish the
Pi checks and uncordon before starting beelink.

Run the node block for beelink. Expect the single API to disappear briefly.
When both home nodes show the other /24 via `flannel.1` in the main table,
run `pi_routes del`. Beelink's temporary routes disappeared on reboot.
Verify the same lookups now select Flannel and remote /24s still select
`tailscale0`. Finish the beelink checks.

### Return ownership to Talos

Proceed only with zero Cilium agents and four Ready Flannel and proxy pods
each. Remove only the temporary selector. Inspect the dry run for unrelated
changes before executing the same-version refresh. Allow each rollout to
finish before continuing.

```sh
paused
ks get ds cilium kube-flannel kube-proxy
for ds in kube-flannel kube-proxy; do
  ks patch ds "$ds" --type=json -p '[{"op":"remove","path":"/spec/template/spec/nodeSelector/homelab.io~1cutover"}]'
done
cpctl apply-config --mode=no-reboot -f talos/clusterconfig/homelab-beelink.yaml
refresh_network() {
  cpctl upgrade-k8s --from "$K8S" --to "$K8S" --upgrade-kubelet=false --pre-pull-images=false "$@"
}
refresh_network --dry-run
```

```sh
refresh_network
cpctl get manifests | grep -Ei 'flannel|proxy'
ks rollout status ds/kube-flannel --timeout=5m
ks rollout status ds/kube-proxy --timeout=5m
ks get ds cilium kube-flannel kube-proxy
ks get pods -l 'k8s-app in (cilium,flannel,kube-proxy)' -o wide
python3 scripts/network-isolation/check.py --context homelab
```

Verify Talos ownership and no residual selectors before removing Cilium.
Helm's original release predates Relay and UI. Suspend the later cert job
and stop those deployments separately. Leave the admin route unavailable
while rolled back. Preserve certificates and CRDs for investigation.

```sh
paused
ks get ds cilium -o json | jq -e '.status.desiredNumberScheduled==0 and .status.currentNumberScheduled==0'
ks patch cronjob hubble-generate-certs --type=merge -p '{"spec":{"suspend":true}}'
ks scale deployment hubble-relay hubble-ui --replicas=0
helm uninstall cilium -n kube-system --wait
kubectl label nodes beelink rpi5 ocifree research homelab.io/cutover-
git apply -R talos/scripts/flannel-rollback.patch
ks get ds
kubectl get nodes
python3 scripts/network-isolation/check.py --context homelab
```

Expect the paused Cilium application to be OutOfSync. Verify no Cilium
agents return, all nodes and attached volumes are healthy, and fresh pods
on every node have the split MTU. Check API access, DNS, ingress and Slurm.
