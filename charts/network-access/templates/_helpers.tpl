{{/* Entities an app may name directly. Broad ones such as world, cluster
and all are left out: public egress uses the internet peer, and pod peers
name their labels. */}}
{{- define "network-access.entities" -}}
{{- list "host" "remote-node" "kube-apiserver" | toJson -}}
{{- end -}}

{{/* Turn a pod selection into labels. A selection is either name, for
app.kubernetes.io/name, optionally narrowed by component, for
app.kubernetes.io/component; or labels, a full label map for charts whose
pods those two cannot single out. Callers reject other fields.
Input: dict with selection (the map) and what (its description, for errors).
Output: JSON label map.
*/}}
{{- define "network-access.match" -}}
{{- $s := .selection -}}
{{- if eq (hasKey $s "name") (hasKey $s "labels") -}}
{{- fail (printf "network-access: %s takes exactly one of name or labels" .what) -}}
{{- end -}}
{{- if hasKey $s "labels" -}}
{{- if hasKey $s "component" -}}
{{- fail (printf "network-access: %s takes component only with name" .what) -}}
{{- end -}}
{{- if or (not (kindIs "map" $s.labels)) (not $s.labels) -}}
{{- fail (printf "network-access: %s needs nonempty labels; a whole namespace is never selected" .what) -}}
{{- end -}}
{{- range $k, $_ := $s.labels -}}
{{- if contains "io.kubernetes.pod.namespace" $k -}}
{{- fail (printf "network-access: %s sets its namespace with namespace, not a label" $.what) -}}
{{- end -}}
{{- end -}}
{{- $s.labels | toJson -}}
{{- else -}}
{{- $labels := dict -}}
{{- range $field := list "name" "component" -}}
{{- if hasKey $s $field -}}
{{- $v := get $s $field -}}
{{- if or (not (kindIs "string" $v)) (not $v) -}}
{{- fail (printf "network-access: %s needs a nonempty %s" $.what $field) -}}
{{- end -}}
{{- $_ := set $labels (printf "app.kubernetes.io/%s" $field) $v -}}
{{- end -}}
{{- end -}}
{{- $labels | toJson -}}
{{- end -}}
{{- end -}}

{{/* Resolve one peer to a Cilium selector.
Input: dict with namespace (the policy's) and peer (a peer name or a pods,
entities or cidrs map).
Output: JSON object {"kind": "Endpoints"|"Entities"|"CIDRSet", "value": [...]}.
*/}}
{{- define "network-access.peer" -}}
{{- $peer := .peer -}}
{{- $named := false -}}
{{- if kindIs "string" $peer -}}
{{- $found := get (include "network-access.peers" . | fromYaml) $peer -}}
{{- if not $found -}}{{- fail (printf "network-access: unknown peer %q" $peer) -}}{{- end -}}
{{- $peer = $found -}}
{{- $named = true -}}
{{- end -}}
{{- if not (kindIs "map" $peer) -}}
{{- fail "network-access: a peer is a peer name or a map with pods, entities or cidrs" -}}
{{- end -}}
{{- $allowed := ternary (list "endpoints" "entities" "cidrs") (list "pods" "entities" "cidrs") $named -}}
{{- if ne (len (keys $peer)) 1 -}}
{{- fail "network-access: a peer has exactly one of pods, entities or cidrs" -}}
{{- end -}}
{{- $key := keys $peer | first -}}
{{- if not (has $key $allowed) -}}
{{- fail (printf "network-access: unsupported peer field %q" $key) -}}
{{- end -}}
{{- $value := get $peer $key -}}
{{- if eq $key "endpoints" -}}
{{- dict "kind" "Endpoints" "value" (list (dict "matchLabels" $value)) | toJson -}}
{{- else if eq $key "pods" -}}
{{- if not (kindIs "map" $value) -}}{{- fail "network-access: pods takes namespace, and name or labels" -}}{{- end -}}
{{- range $k, $_ := $value -}}
{{- if not (has $k (list "namespace" "name" "component" "labels")) -}}
{{- fail (printf "network-access: unsupported pods field %q" $k) -}}
{{- end -}}
{{- end -}}
{{- $labels := include "network-access.match" (dict "selection" (omit $value "namespace") "what" "a pods peer") | fromJson -}}
{{- $match := merge (dict "k8s:io.kubernetes.pod.namespace" ($value.namespace | default $.namespace)) $labels -}}
{{- dict "kind" "Endpoints" "value" (list (dict "matchLabels" $match)) | toJson -}}
{{- else if eq $key "entities" -}}
{{- if or (not (kindIs "slice" $value)) (not $value) -}}{{- fail "network-access: entities must be a nonempty list" -}}{{- end -}}
{{- if not $named -}}
{{- $permitted := include "network-access.entities" . | fromJsonArray -}}
{{- range $value -}}
{{- if not (has . $permitted) -}}
{{- fail (printf "network-access: entity %q is not allowed; use a named peer" .) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- dict "kind" "Entities" "value" $value | toJson -}}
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
Input: nonempty list of ports, each an integer or "port/PROTOCOL".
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
{{- if not (regexMatch "^[0-9]+$" $port) -}}{{- fail (printf "network-access: invalid port %q" (toString .)) -}}{{- end -}}
{{- if or (lt (atoi $port) 1) (gt (atoi $port) 65535) -}}{{- fail (printf "network-access: port %s out of range" $port) -}}{{- end -}}
{{- if not (has $protocol (list "TCP" "UDP" "SCTP")) -}}
{{- fail (printf "network-access: protocol %q must be TCP, UDP or SCTP" $protocol) -}}
{{- end -}}
{{- $ports = append $ports (dict "port" $port "protocol" $protocol) -}}
{{- end -}}
{{- if $ports -}}
{{- list (dict "ports" $ports) | toJson -}}
{{- else -}}
{{- list | toJson -}}
{{- end -}}
{{- end -}}

{{/* Translate one direction's rules.
Input: dict with namespace, rules, direction ("ingress" or "egress").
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
{{- if hasKey . "ports" -}}
{{- if or (not (kindIs "slice" .ports)) (not .ports) -}}
{{- fail "network-access: ports must be a nonempty list; omit it to allow every port" -}}
{{- end -}}
{{- $ports = include "network-access.ports" .ports | fromJsonArray -}}
{{- end -}}
{{- range $peers -}}
{{- $peer := include "network-access.peer" (dict "namespace" $namespace "peer" .) | fromJson -}}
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
  selector:  a pod selection: name with optional component, or labels
  ingress, egress: rule lists as in values.yaml; at least one nonempty
Output: one YAML document, starting with its separator.
*/}}
{{- define "network-access.policy" -}}
{{- $name := .name -}}
{{- if not (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" (toString $name)) -}}
{{- fail (printf "network-access: policy name %q must be a DNS label" (toString $name)) -}}
{{- end -}}
{{- if not (kindIs "map" .selector) -}}
{{- fail (printf "network-access: policy %q needs a selector with name or labels" $name) -}}
{{- end -}}
{{- range $k, $_ := .selector -}}
{{- if not (has $k (list "name" "component" "labels")) -}}
{{- fail (printf "network-access: unsupported selector field %q" $k) -}}
{{- end -}}
{{- end -}}
{{- $selector := include "network-access.match" (dict "selection" .selector "what" (printf "policy %q selector" $name)) | fromJson -}}
{{- if not (or .ingress .egress) -}}
{{- fail (printf "network-access: policy %q needs ingress or egress rules" $name) -}}
{{- end -}}
{{- $ingress := include "network-access.rules" (dict "namespace" .namespace "rules" (.ingress | default list) "direction" "ingress") | fromJsonArray -}}
{{- $egress := include "network-access.rules" (dict "namespace" .namespace "rules" (.egress | default list) "direction" "egress") | fromJsonArray }}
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
