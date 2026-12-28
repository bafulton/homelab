{{- define "google-drive-backup.labels" -}}
app.kubernetes.io/name: google-drive-backup
app.kubernetes.io/instance: {{ .root.Release.Name }}
google.homelab.io/account: {{ .account.name }}
{{- end }}

{{- define "google-drive-backup.config" -}}
{{- $v := .root.Values -}}
{{- dict
      "source" (printf "google-drive-%s" .account.name)
      "scope" $v.scope
      "excludes" ($v.excludes | default list)
      "removed" $v.removed
      "exportFormats" $v.exportFormats
      "checkers" $v.checkers
      "transfers" $v.transfers
    | toPrettyJson }}
{{- end }}
