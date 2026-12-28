{{- define "overleaf-backup.labels" -}}
app.kubernetes.io/name: overleaf-backup
app.kubernetes.io/instance: {{ .root.Release.Name }}
overleaf.homelab.io/account: {{ .account.name }}
{{- end }}

{{- define "overleaf-backup.config" -}}
{{- $v := .root.Values -}}
{{- dict
      "source" (printf "overleaf-%s" .account.name)
      "gitUrl" $v.gitUrl
      "webUrl" $v.webUrl
      "gitTokenExpires" (.account.gitTokenExpires | default "")
      "includeArchived" $v.includeArchived
      "pauseSeconds" $v.pauseSeconds
      "throttleRetries" $v.throttleRetries
      "throttleWaitSeconds" $v.throttleWaitSeconds
      "staleAfterHours" $v.staleAfterHours
    | toPrettyJson }}
{{- end }}
