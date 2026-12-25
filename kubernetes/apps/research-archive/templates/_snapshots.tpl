{{/*
Names of the sites that run snapshots, as a JSON list. A snapshot site needs
its archive site enabled.
*/}}
{{- define "research-archive.snapshotSites" -}}
{{- $sites := list -}}
{{- $enabled := include "research-archive.enabledSites" . | fromJsonArray -}}
{{- range $name, $s := .Values.snapshots.sites -}}
{{- if $s.enabled -}}
{{- if not (has $name $enabled) -}}
{{- fail (printf "research-archive: snapshots.sites.%s needs sites.%s enabled" $name $name) -}}
{{- end -}}
{{- $sites = append $sites $name -}}
{{- end -}}
{{- end -}}
{{- toJson $sites -}}
{{- end -}}

{{/*
Seconds in a duration of one unit: 15m, 1h, 24h, 30d.
Input: dict with value and what (for the error message).
*/}}
{{- define "research-archive.seconds" -}}
{{- $v := toString .value -}}
{{- if not (regexMatch "^[1-9][0-9]*[mhd]$" $v) -}}
{{- fail (printf "research-archive: %s must be a duration such as 15m, 1h or 30d, not %q" .what $v) -}}
{{- end -}}
{{- $n := trimSuffix "m" (trimSuffix "h" (trimSuffix "d" $v)) | atoi -}}
{{- $unit := dict "m" 60 "h" 3600 "d" 86400 -}}
{{- mul $n (index $unit (substr (int (sub (len $v) 1)) (len $v) $v)) -}}
{{- end -}}

{{/*
The policy roots: every directory with its own `policy`, which the
initializer made its own subvolume. An ordinary directory inherits its
nearest configured ancestor's policy by being part of that subvolume. JSON
list of {path, policy, interval, group, keep, keepMin}.
*/}}
{{- define "research-archive.snapshotRoots" -}}
{{- $roots := list -}}
{{- $groups := list -}}
{{- range .Values.directories -}}
{{- if .policy -}}
{{- $policy := index $.Values.policies .policy -}}
{{- if not $policy -}}
{{- fail (printf "research-archive: directory %s names unknown policy %q" .path .policy) -}}
{{- end -}}
{{- $leaf := last (splitList "/" .path) -}}
{{- if regexMatch "\\.[0-9]{8}T[0-9]{6}\\+0000$" $leaf -}}
{{- fail (printf "research-archive: directory %s looks like a snapshot name" .path) -}}
{{- end -}}
{{- $keep := toString $policy.keep -}}
{{- if not (regexMatch "^[1-9][0-9]*[hdwmy]( [1-9][0-9]*[hdwmy])*$" $keep) -}}
{{- fail (printf "research-archive: policies.%s.keep must be btrbk tiers such as \"72h 90d 52w 24m\"" .policy) -}}
{{- end -}}
{{- $keepMin := "latest" -}}
{{- with $policy.keepAll -}}
{{- if not (regexMatch "^[1-9][0-9]*[hdwmy]$" (toString .)) -}}
{{- fail "research-archive: a policy's keepAll must be one duration such as 24h" -}}
{{- end -}}
{{- $keepMin = toString . -}}
{{- end -}}
{{- $group := printf "root-%s" (replace "/" "-" .path) -}}
{{- if has $group $groups -}}
{{- fail (printf "research-archive: directories %s and another map to the same snapshot group" .path) -}}
{{- end -}}
{{- $groups = append $groups $group -}}
{{- $interval := include "research-archive.seconds" (dict "value" $policy.interval "what" (printf "policies.%s.interval" .policy)) | atoi -}}
{{- $roots = append $roots (dict "path" .path "policy" .policy "interval" $interval "group" $group "keep" $keep "keepMin" $keepMin) -}}
{{- end -}}
{{- end -}}
{{- toJson $roots -}}
{{- end -}}

{{/*
btrbk.conf: one local-only section per policy root (no targets), so btrbk
plans each root's retention independently. Input: the roots list.
*/}}
{{- define "research-archive.btrbkConfig" -}}
# Rendered by the research-archive chart from `directories` and `policies`.
# Local snapshots only. btrbk plans retention; the runner captures, verifies
# each planned deletion and deletes. Names carry UTC times.
timestamp_format       long-iso
preserve_hour_of_day   0
preserve_day_of_week   sunday
snapshot_create        no

volume /archive/drive
{{- range . }}

  # {{ .path }}: policy {{ .policy }}
  subvolume data/{{ .path }}
    group                  {{ .group }}
    snapshot_dir           snapshots/{{ .path }}
    snapshot_name          {{ last (splitList "/" .path) }}
    snapshot_preserve_min  {{ .keepMin }}
    snapshot_preserve      {{ .keep }}
{{- end }}
{{ end -}}
