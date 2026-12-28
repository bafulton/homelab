{{- define "collector.labels" -}}
app.kubernetes.io/name: collector
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "collector.config" -}}
{{- $v := .Values -}}
{{- if not $v.paths }}{{ fail "collector: list at least one path" }}{{ end -}}
{{- range $v.paths }}
{{- if not (and .name .remote .local) }}{{ fail "collector: every path needs name, remote and local" }}{{ end }}
{{- if or (eq .local $v.removed) (hasPrefix "." .local) }}{{ fail "collector: a path's local folder must not be the removed folder or hidden" }}{{ end }}
{{- end -}}
{{- dict
      "source" (required "collector: set source" $v.source)
      "paths" $v.paths
      "excludes" $v.excludes
      "removed" $v.removed
    | toPrettyJson }}
{{- end }}

{{- define "collector.bindingName" -}}
{{- default (printf "%s-storage" .Release.Name) .Values.storage.bindingName -}}
{{- end }}
