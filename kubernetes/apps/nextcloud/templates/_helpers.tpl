{{/* The reconciliation's input (files/reconcile.php). */}}
{{- define "nextcloud-homelab.desired" -}}
{{- $people := list }}
{{- if .Values.smb.enabled }}
{{- range .Values.people }}
{{- if not (regexMatch "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$" .uid) }}
{{- fail (printf "nextcloud: people.%s.uid must be a Pocket ID user ID" .name) }}
{{- end }}
{{- $mounts := list }}
{{- range .mounts }}
{{- if not (regexMatch "^/[^/]+(/[^/]+)*$" .path) }}
{{- fail (printf "nextcloud: mount path %s must be absolute, without a trailing slash" .path) }}
{{- end }}
{{- $mounts = append $mounts (dict "path" .path "login" .login "readOnly" (.readOnly | default false)) }}
{{- end }}
{{- $people = append $people (dict "uid" .uid "mounts" $mounts) }}
{{- end }}
{{- end }}
{{- $oidc := dict
  "identifier" .Values.oidc.identifier
  "clientId" (required "nextcloud: oidc.clientId" .Values.oidc.clientId)
  "clientSecretFile" "/var/run/nextcloud-oidc/client-secret"
  "discoveryUri" .Values.oidc.discoveryUri }}
{{- dict "apps" .Values.apps "appConfig" .Values.appConfig "oidc" $oidc "smb" (dict "host" .Values.smb.host) "people" $people | toPrettyJson }}
{{- end -}}
