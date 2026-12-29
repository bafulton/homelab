{{/* Entities an app may name directly. Broad ones such as world, cluster
and all are left out: public egress uses the internet peer, and pod peers
name their labels. */}}
{{- define "network-access.entities" -}}
{{- list "host" "remote-node" "kube-apiserver" | toJson -}}
{{- end -}}

{{/* Validate a pod selector: a nonempty label map that leaves the
namespace to the policy or the peer's namespace field.
Input: dict with selector (the map) and what (its description, for errors).
Output: the selector as JSON.
*/}}
{{- define "network-access.selector" -}}
{{- if or (not (kindIs "map" .selector)) (not .selector) -}}
{{- fail (printf "network-access: %s needs a nonempty selector; a whole namespace is never selected" .what) -}}
{{- end -}}
{{- range $k, $_ := .selector -}}
{{- if contains "io.kubernetes.pod.namespace" $k -}}
{{- fail (printf "network-access: %s cannot use a namespace label; the namespace comes from the policy or a pods peer's namespace" $.what) -}}
{{- end -}}
{{- end -}}
{{- .selector | toJson -}}
{{- end -}}

{{/* Resolve one peer to a Cilium selector.
Input: dict with namespace (the policy's), workloads (the release's workload
selectors by name, possibly empty) and peer (a workload or peer name, or a
pods, entities, cidrs or fqdns map).
Output: JSON object {"kind": "Endpoints"|"Entities"|"CIDRSet"|"FQDNs", "value": [...]}.
*/}}
{{- define "network-access.peer" -}}
{{- $peer := .peer -}}
{{- $named := false -}}
{{- if kindIs "string" $peer -}}
{{- $workloads := .workloads | default dict -}}
{{- if hasKey $workloads $peer -}}
{{- $peer = dict "endpoints" (merge (dict "k8s:io.kubernetes.pod.namespace" .namespace) (get $workloads $peer)) -}}
{{- else -}}
{{- $found := get (include "network-access.peers" . | fromYaml) $peer -}}
{{- if not $found -}}{{- fail (printf "network-access: unknown peer %q; name a shared peer or a workload of this release" $peer) -}}{{- end -}}
{{- $peer = $found -}}
{{- end -}}
{{- $named = true -}}
{{- end -}}
{{- if not (kindIs "map" $peer) -}}
{{- fail "network-access: a peer is a peer name or a map with pods, entities, cidrs or fqdns" -}}
{{- end -}}
{{- $allowed := ternary (list "endpoints" "entities" "cidrs" "cidrGroupLabels") (list "pods" "entities" "cidrs" "fqdns") $named -}}
{{- if ne (len (keys $peer)) 1 -}}
{{- fail "network-access: a peer has exactly one of pods, entities, cidrs or fqdns" -}}
{{- end -}}
{{- $key := keys $peer | first -}}
{{- if not (has $key $allowed) -}}
{{- fail (printf "network-access: unsupported peer field %q" $key) -}}
{{- end -}}
{{- $value := get $peer $key -}}
{{- if eq $key "endpoints" -}}
{{- dict "kind" "Endpoints" "value" (list (dict "matchLabels" $value)) | toJson -}}
{{- else if eq $key "pods" -}}
{{- if not (kindIs "map" $value) -}}{{- fail "network-access: pods takes selector and an optional namespace" -}}{{- end -}}
{{- range $k, $_ := $value -}}
{{- if not (has $k (list "namespace" "selector")) -}}
{{- fail (printf "network-access: unsupported pods field %q" $k) -}}
{{- end -}}
{{- end -}}
{{- $labels := include "network-access.selector" (dict "selector" $value.selector "what" "a pods peer") | fromJson -}}
{{- $match := merge (dict "k8s:io.kubernetes.pod.namespace" ($value.namespace | default $.namespace)) $labels -}}
{{- dict "kind" "Endpoints" "value" (list (dict "matchLabels" $match)) | toJson -}}
{{- else if eq $key "entities" -}}
{{- if or (not (kindIs "slice" $value)) (not $value) -}}{{- fail "network-access: entities must be a nonempty list" -}}{{- end -}}
{{- if not $named -}}
{{- $permitted := include "network-access.entities" . | fromJsonArray -}}
{{- range $value -}}
{{- if not (has . $permitted) -}}
{{- fail (printf "network-access: entity %q is not allowed; use a shared peer" .) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- dict "kind" "Entities" "value" $value | toJson -}}
{{- else if eq $key "cidrGroupLabels" -}}
{{- dict "kind" "CIDRSet" "value" (list (dict "cidrGroupSelector" (dict "matchLabels" $value))) | toJson -}}
{{- else if eq $key "fqdns" -}}
{{- if or (not (kindIs "slice" $value)) (not $value) -}}{{- fail "network-access: fqdns must be a nonempty list" -}}{{- end -}}
{{- $names := list -}}
{{- range $value -}}
{{- $name := toString . -}}
{{- if regexMatch "^\\*\\.([a-z0-9]([-a-z0-9]*[a-z0-9])?\\.)+[a-z]([-a-z0-9]*[a-z0-9])?$" $name -}}
{{- /* One leading wildcard label over a name with at least two labels. */ -}}
{{- $names = append $names (dict "matchPattern" $name) -}}
{{- else if regexMatch "^([a-z0-9]([-a-z0-9]*[a-z0-9])?\\.)+[a-z]([-a-z0-9]*[a-z0-9])?$" $name -}}
{{- $names = append $names (dict "matchName" $name) -}}
{{- else -}}
{{- fail (printf "network-access: fqdns entry %q must be a lowercase hostname, optionally with one leading *. label" $name) -}}
{{- end -}}
{{- end -}}
{{- dict "kind" "FQDNs" "value" $names | toJson -}}
{{- else -}}
{{- if or (not (kindIs "slice" $value)) (not $value) -}}{{- fail "network-access: cidrs must be a nonempty list" -}}{{- end -}}
{{- range $value -}}
{{- if or (not (kindIs "map" .)) (not .cidr) -}}{{- fail "network-access: each cidrs entry needs cidr" -}}{{- end -}}
{{- range $k, $_ := . -}}
{{- if not (has $k (list "cidr" "except")) -}}
{{- fail (printf "network-access: unsupported cidrs field %q" $k) -}}
{{- end -}}
{{- end -}}
{{- if and (eq .cidr "0.0.0.0/0") (not $named) -}}
{{- fail "network-access: use the internet peer for public egress" -}}
{{- end -}}
{{- end -}}
{{- dict "kind" "CIDRSet" "value" $value | toJson -}}
{{- end -}}
{{- end -}}

{{/* Translate a rule's ports.
Input: nonempty list of ports, each an integer, "port/PROTOCOL", or a
range "first-last" or "first-last/PROTOCOL".
Output: JSON list with one Cilium toPorts entry.
*/}}
{{- define "network-access.ports" -}}
{{- $ports := list -}}
{{- range . -}}
{{- $port := toString . -}}
{{- $protocol := "TCP" -}}
{{- if contains "/" $port -}}
{{- $parts := splitList "/" $port -}}
{{- if ne (len $parts) 2 -}}{{- fail (printf "network-access: invalid port %q" $port) -}}{{- end -}}
{{- $port = index $parts 0 -}}
{{- $protocol = index $parts 1 -}}
{{- end -}}
{{- $end := "" -}}
{{- if regexMatch "^[0-9]+-[0-9]+$" $port -}}
{{- $bounds := splitList "-" $port -}}
{{- $port = index $bounds 0 -}}
{{- $end = index $bounds 1 -}}
{{- end -}}
{{- if not (regexMatch "^[0-9]+$" $port) -}}{{- fail (printf "network-access: invalid port %q" (toString .)) -}}{{- end -}}
{{- range (compact (list $port $end)) -}}
{{- if or (lt (atoi .) 1) (gt (atoi .) 65535) -}}{{- fail (printf "network-access: port %s out of range" .) -}}{{- end -}}
{{- end -}}
{{- if and $end (le (atoi $end) (atoi $port)) -}}
{{- fail (printf "network-access: port range %s-%s must end above its start" $port $end) -}}
{{- end -}}
{{- if not (has $protocol (list "TCP" "UDP" "SCTP")) -}}
{{- fail (printf "network-access: protocol %q must be TCP, UDP or SCTP" $protocol) -}}
{{- end -}}
{{- $entry := dict "port" $port "protocol" $protocol -}}
{{- if $end -}}{{- $_ := set $entry "endPort" (atoi $end) -}}{{- end -}}
{{- $ports = append $ports $entry -}}
{{- end -}}
{{- if $ports -}}
{{- list (dict "ports" $ports) | toJson -}}
{{- else -}}
{{- list | toJson -}}
{{- end -}}
{{- end -}}

{{/* Translate one direction's rules.
Input: dict with namespace, workloads, rules, direction ("ingress" or "egress").
Output: JSON list of Cilium rules, one per peer.
*/}}
{{- define "network-access.rules" -}}
{{- $namespace := .namespace -}}
{{- $field := ternary "from" "to" (eq .direction "ingress") -}}
{{- $out := list -}}
{{- range .rules -}}
{{- if not (kindIs "map" .) -}}{{- fail (printf "network-access: each %s rule is a map" $.direction) -}}{{- end -}}
{{- range $k, $_ := . -}}
{{- if not (has $k (list $field "ports")) -}}
{{- fail (printf "network-access: unsupported %s rule field %q" $.direction $k) -}}
{{- end -}}
{{- end -}}
{{- $peers := get . $field -}}
{{- if or (not (kindIs "slice" $peers)) (not $peers) -}}
{{- fail (printf "network-access: each %s rule needs a nonempty %s list" $.direction $field) -}}
{{- end -}}
{{- $ports := list -}}
{{- if and (eq $.direction "egress") (not (hasKey . "ports")) -}}
{{- fail "network-access: egress rules list their ports; every port would include DNS, which comes only from the cluster-wide baseline" -}}
{{- end -}}
{{- if hasKey . "ports" -}}
{{- if or (not (kindIs "slice" .ports)) (not .ports) -}}
{{- fail "network-access: ports must be a nonempty list; omit it to allow every port" -}}
{{- end -}}
{{- $ports = include "network-access.ports" .ports | fromJsonArray -}}
{{- if eq $.direction "egress" -}}
{{- range (index $ports 0).ports -}}
{{- if and (le (atoi .port) 53) (ge (int (.endPort | default (atoi .port))) 53) -}}
{{- fail "network-access: DNS comes only from the cluster-wide baseline; do not allow egress on port 53" -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- range $peers -}}
{{- $peer := include "network-access.peer" (dict "namespace" $namespace "workloads" $.workloads "peer" .) | fromJson -}}
{{- if and (eq $peer.kind "FQDNs") (ne $.direction "egress") -}}
{{- fail "network-access: fqdns peers are for egress only" -}}
{{- end -}}
{{- $rule := dict (printf "%s%s" $field $peer.kind) $peer.value -}}
{{- if $ports -}}{{- $_ := set $rule "toPorts" $ports -}}{{- end -}}
{{- $out = append $out $rule -}}
{{- end -}}
{{- end -}}
{{- $out | toJson -}}
{{- end -}}

{{/* Render one allow-only CiliumNetworkPolicy. Other shared charts call this
to ship policies for the workloads they create; the app then lists
network-access among its dependencies, beside them.
Input: dict with
  name:      metadata.name, a DNS label
  namespace: the policy's namespace, also the default for pods peers
  owner:     value of the homelab.io/network-access label, normally the release
  selector:  pod labels, nonempty, without a namespace label
  ingress, egress: rule lists as in values.yaml; at least one nonempty
  workloads: optional; workload selectors by name, which rules may name as
             peers in this namespace
Output: one YAML document, starting with its separator.
*/}}
{{- define "network-access.policy" -}}
{{- $name := .name -}}
{{- if not (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" (toString $name)) -}}
{{- fail (printf "network-access: policy name %q must be a DNS label" (toString $name)) -}}
{{- end -}}
{{- $selector := include "network-access.selector" (dict "selector" .selector "what" (printf "policy %q" $name)) | fromJson -}}
{{- if not (or .ingress .egress) -}}
{{- fail (printf "network-access: policy %q needs ingress or egress rules" $name) -}}
{{- end -}}
{{- $workloads := .workloads | default dict -}}
{{- $ingress := include "network-access.rules" (dict "namespace" .namespace "workloads" $workloads "rules" (.ingress | default list) "direction" "ingress") | fromJsonArray -}}
{{- $egress := include "network-access.rules" (dict "namespace" .namespace "workloads" $workloads "rules" (.egress | default list) "direction" "egress") | fromJsonArray -}}
{{- /* fqdns peers need the workload's DNS answers. This rule sends its
queries to kube-dns through Cilium's DNS proxy, which learns the addresses
behind each allowed name. Every name may still be resolved; only connections
are limited. */ -}}
{{- $fqdns := false -}}
{{- range $egress -}}{{- if hasKey . "toFQDNs" -}}{{- $fqdns = true -}}{{- end -}}{{- end -}}
{{- if $fqdns -}}
{{- $egress = append $egress (include "network-access.dns-proxy" . | fromYaml) -}}
{{- end }}
---
apiVersion: cilium.io/v2
kind: CiliumNetworkPolicy
metadata:
  name: {{ $name }}
  namespace: {{ .namespace }}
  labels:
    homelab.io/network-access: {{ .owner }}
spec:
  endpointSelector:
    matchLabels:
      {{- toYaml $selector | nindent 6 }}
  # Allow rules only. Default deny comes from the cluster-wide baseline.
  enableDefaultDeny:
    ingress: false
    egress: false
  {{- with $ingress }}
  ingress:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  {{- with $egress }}
  egress:
    {{- toYaml . | nindent 4 }}
  {{- end }}
{{- end -}}

{{/* Render the gateway's side of a path to a backend: a policy in the
gateway's namespace that lets its Traefik pods reach the backend's pods.
Callers render it beside the backend's own ingress rule, so the two sides of
every route stay together and a gateway reaches only the pods its routes
name.
Input: dict with
  gateway:   admin-gateway or apps-gateway
  name:      a name unique in the backend's namespace, normally the
             backend's own policy name
  namespace: the backend's namespace
  owner:     value of the homelab.io/network-access label
  selector:  the backend pods' labels
  ports:     the backend's container ports
Output: one YAML document, named <namespace>-<name> in the gateway's
namespace.
*/}}
{{- define "network-access.gateway-egress" -}}
{{- $peers := include "network-access.peers" . | fromYaml -}}
{{- if not (has .gateway (list "admin-gateway" "apps-gateway")) -}}
{{- fail (printf "network-access: gateway %q must be admin-gateway or apps-gateway" (toString .gateway)) -}}
{{- end -}}
{{- $labels := deepCopy (get $peers .gateway).endpoints -}}
{{- $gatewayNamespace := get $labels "k8s:io.kubernetes.pod.namespace" -}}
{{- $_ := unset $labels "k8s:io.kubernetes.pod.namespace" -}}
{{- $name := printf "%s-%s" .namespace .name -}}
{{- if gt (len $name) 63 -}}
{{- fail (printf "network-access: gateway policy name %q is longer than 63 characters; shorten the route or backend name" $name) -}}
{{- end -}}
{{- include "network-access.policy" (dict
      "name" $name
      "namespace" $gatewayNamespace
      "owner" .owner
      "selector" $labels
      "egress" (list (dict "to" (list (dict "pods" (dict "namespace" .namespace "selector" .selector))) "ports" .ports))) }}
{{- end -}}
