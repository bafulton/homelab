{{- define "collector.labels" -}}
app.kubernetes.io/name: collector
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "collector.config" -}}
{{- $v := .Values -}}
{{- if eq $v.type "overleaf" -}}
{{- $o := $v.overleaf -}}
{{- dict
      "source" (required "collector: set source" $v.source)
      "gitUrl" $o.gitUrl
      "webUrl" $o.webUrl
      "gitTokenExpires" $o.gitTokenExpires
      "includeArchived" $o.includeArchived
      "pauseSeconds" $o.pauseSeconds
      "throttleRetries" $o.throttleRetries
      "throttleWaitSeconds" $o.throttleWaitSeconds
      "staleAfterHours" $o.staleAfterHours
    | toPrettyJson }}
{{- else if ne $v.type "rsync" -}}
{{- fail "collector: type must be rsync or overleaf" -}}
{{- else -}}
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
{{- end -}}
{{- end }}
