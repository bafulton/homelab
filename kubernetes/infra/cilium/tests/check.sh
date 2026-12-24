#!/usr/bin/env bash
# Run from the repository root using Helm, jq and mikefarah/yq v4.
set -euo pipefail
chart=kubernetes/infra/cilium
kube_version=$(yq -r '.kubernetesVersion' talos/cluster.yaml)

helm dependency update "$chart" >/dev/null
helm lint "$chart"

render() {
  helm template cilium "$chart" -n kube-system --include-crds --kube-version "${kube_version#v}"
}
first=$(render)
# Bootstrap and Argo CD must produce the same objects, so nothing may be
# generated at render time.
if ! cmp -s <(printf '%s\n' "$first") <(render); then
  echo "Two renders differ; bootstrap and Argo CD would disagree" >&2
  exit 1
fi

network=$(yq -o=json 'select(.kind == "KubeNetworkConfig")' talos/patches/all.yaml)
flannel_routes=$(yq -o=json '.routes' kubernetes/infra/route-mtu/values.yaml)
printf '%s\n' "$first" | yq -o=json '.' | jq -es \
  --argjson net "$network" --argjson flannel "$flannel_routes" '
  def one(kind; name): [.[] | select(.kind == kind and .metadata.name == name)] |
    if length == 1 then .[0] else error("expected one \(kind)/\(name)") end;
  one("ConfigMap"; "cilium-config").data as $config |
  one("ConfigMap"; "cilium-cni-config").data["cni-config"] as $conflist |
  one("DaemonSet"; "cilium").spec.template.spec as $agent |
  ($agent.initContainers | map(select(.name == "install-route-mtu")) | .[0]) as $installer |
  ($installer.command[2] | fromjson) as $installed |
  ($conflist | fromjson) as $cni |
  [.[] | select(.kind == "DaemonSet" or .kind == "Deployment") |
    .spec.template.spec | (.initContainers // []) + .containers | .[].image] as $images |

  # The published conflist chains route-mtu after cilium-cni with exactly the
  # installed configuration.
  ($cni.plugins | map(.type)) == ["cilium-cni", "route-mtu"] and
  $cni.plugins[1] == $installed and
  ($config["read-cni-conf"] | endswith("/cni-config")) and
  $config["cni-exclusive"] == "true" and

  # Both cluster ranges stay at the Tailscale MTU, in step with the Flannel
  # installer while it remains the rollback path.
  ([$net.podSubnets[], $net.serviceSubnets[]] -
    [$installed.routes[] | select(.mtu == 1280) | .cidr] | length == 0) and
  $installed.routes == $flannel and
  $config["ipv4-native-routing-cidr"] == $net.podSubnets[0] and
  $config.mtu == "1450" and

  # The Hubble listener requires mutual TLS from certgen certificates, and
  # Relay and the UI stay ClusterIP-only. Policies are enforced, config
  # changes roll the agents, and the DNS proxy runs without an Envoy
  # DaemonSet.
  $config["hubble-listen-address"] == ":4244" and
  $config["hubble-disable-tls"] == "false" and
  ($config["hubble-tls-client-ca-files"] | length > 0) and
  ([.[] | select(.kind == "Job" or .kind == "CronJob") | .metadata.name |
    select(startswith("hubble-generate-certs"))] | length == 2) and
  ([.[] | select(.kind == "Service" and
    (.metadata.name == "hubble-relay" or .metadata.name == "hubble-ui")) |
    .spec.type] == ["ClusterIP", "ClusterIP"]) and
  $config["enable-policy"] == "default" and
  $config["policy-audit-mode"] == "false" and
  (one("DaemonSet"; "cilium").spec.template.metadata.annotations["cilium.io/cilium-configmap-checksum"] | length > 0) and
  (one("Deployment"; "cilium-operator").spec.template.metadata.annotations["cilium.io/cilium-configmap-checksum"] | length > 0) and
  $config["enable-l7-proxy"] == "false" and
  $config["external-envoy-proxy"] == "false" and
  ([.[] | select(.kind == "DaemonSet" and .metadata.name == "cilium-envoy")] | length == 0) and
  $config["kube-proxy-replacement"] == "true" and

  # Every workload image runs by digest.
  ($images | length > 0) and
  all($images[]; test("@sha256:[a-f0-9]{64}$"))
' >/dev/null || { echo "Cilium render failed its checks; see the comments in $0" >&2; exit 1; }
