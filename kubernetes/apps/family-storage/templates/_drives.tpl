{{/* Storage metadata only. Never put user or service grants into the initializer. */}}
{{- define "family-storage.directories" -}}
{{- $entries := list -}}
{{- range .Values.drives -}}
{{- $entries = append $entries (dict "path" .path "policy" .policy) -}}
{{- end -}}
{{- append $entries (dict "path" (include "family-storage.syncthingState" .)) | toJson -}}
{{- end -}}

{{/* Cross-field constraints that cannot be expressed in values.schema.json.
Run even during maintenance, when no consumers are enabled. */}}
{{- define "family-storage.validateDrives" -}}
{{- $ids := dict -}}
{{- $paths := dict -}}
{{- range $d := .Values.drives -}}
{{- if or (hasKey $ids $d.id) (hasKey $paths $d.path) -}}
{{- fail (printf "family-storage: duplicate drive ID or path for %s" $d.id) -}}
{{- end -}}
{{- $_ := set $ids $d.id true -}}
{{- $_ := set $paths $d.path true -}}
{{- if eq (first (splitList "/" $d.path)) "state" -}}
{{- fail "family-storage: state is reserved for private application files" -}}
{{- end -}}
{{- if ne $d.diskGroup $.Values.diskGroup -}}
{{- fail (printf "family-storage: %s belongs to a different diskGroup" $d.id) -}}
{{- end -}}
{{- if and (ne $d.policy "none") (not (hasKey $.Values.policies $d.policy)) -}}
{{- fail (printf "family-storage: unknown policy %s on %s" $d.policy $d.id) -}}
{{- end -}}
{{- if and $d.writer (not (hasKey $.Values.sites $d.writer)) -}}
{{- fail (printf "family-storage: unknown writer site on %s" $d.id) -}}
{{- end -}}
{{- if and $d.writer (has "rw" (values ($d.users | default dict))) -}}
{{- fail (printf "family-storage: single-writer drive %s cannot grant users rw" $d.id) -}}
{{- end -}}
{{- $accounts := dict -}}
{{- range $d.services -}}
{{- $key := printf "%s/%s/%s" .site .namespace .serviceAccount -}}
{{- if or (hasKey $accounts $key) (not (hasKey $.Values.sites .site)) -}}
{{- fail (printf "family-storage: repeated service or unknown site %s on %s" $key $d.id) -}}
{{- end -}}
{{- $_ := set $accounts $key true -}}
{{- if and $d.writer (eq .access "rw") (ne .site $d.writer) -}}
{{- fail (printf "family-storage: %s can only be written at %s" $d.id $d.writer) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
