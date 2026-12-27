{{- define "hpc-sync.labels" -}}
app.kubernetes.io/name: hpc-sync
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "hpc-sync.config" -}}
{{- $v := .Values -}}
{{- if not $v.pairs }}{{ fail "hpc-sync: list at least one pair" }}{{ end -}}
{{- range $v.pairs }}
{{- if not (and .name .remote .local) }}{{ fail "hpc-sync: every pair needs name, remote and local" }}{{ end }}
{{- end -}}
{{- dict
      "cluster" (required "hpc-sync: set cluster" $v.cluster)
      "pairs" $v.pairs
      "excludes" $v.excludes
      "marker" $v.marker
      "maxDeletePercent" $v.maxDeletePercent
      "maxLock" $v.maxLock
      "backups" $v.backups
      "resync" $v.resync
      "force" $v.force
      "dryRun" $v.dryRun
    | toPrettyJson }}
{{- end }}
