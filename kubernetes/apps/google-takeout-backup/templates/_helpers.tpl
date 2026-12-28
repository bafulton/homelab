{{- define "google-takeout-backup.labels" -}}
app.kubernetes.io/name: google-takeout-backup
app.kubernetes.io/instance: {{ .root.Release.Name }}
google.homelab.io/account: {{ .account.name }}
{{- end }}

{{- define "google-takeout-backup.config" -}}
{{- $v := .root.Values -}}
{{- dict
      "source" (printf "google-takeout-%s" .account.name)
      "scope" $v.scope
      "folder" $v.folder
      "useTrash" $v.useTrash
      "settleHours" $v.settleHours
      "maxExportAgeDays" $v.maxExportAgeDays
    | toPrettyJson }}
{{- end }}
