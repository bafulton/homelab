{{- define "zotero-backup.labels" -}}
app.kubernetes.io/name: zotero-backup
app.kubernetes.io/instance: {{ .root.Release.Name }}
zotero.homelab.io/account: {{ .account.name }}
{{- end }}

{{- define "zotero-backup.config" -}}
{{- $v := .root.Values -}}
{{- dict
      "source" (printf "zotero-%s" .account.name)
      "apiUrl" $v.apiUrl
      "exports" $v.exports
      "pauseSeconds" $v.pauseSeconds
      "retries" $v.retries
    | toPrettyJson }}
{{- end }}
