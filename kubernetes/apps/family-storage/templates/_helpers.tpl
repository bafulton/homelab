{{/* Names of the enabled sites, as a JSON list. */}}
{{- define "family-storage.enabledSites" -}}
{{- $sites := list -}}
{{- range $name, $site := .Values.sites -}}
{{- if $site.enabled -}}
{{- if not (regexMatch "^[a-z][a-z0-9-]*$" $name) -}}
{{- fail (printf "family-storage: site name %q must be a DNS label" $name) -}}
{{- end -}}
{{- if not $site.node -}}
{{- fail (printf "family-storage: sites.%s.node is required" $name) -}}
{{- end -}}
{{- if not (regexMatch "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$" (toString $site.filesystemUUID)) -}}
{{- fail (printf "family-storage: sites.%s.filesystemUUID must be the drive's lowercase Btrfs UUID before the site is enabled" $name) -}}
{{- end -}}
{{- $sites = append $sites $name -}}
{{- end -}}
{{- end -}}
{{- toJson $sites -}}
{{- end -}}

{{/* Where Talos mounts each archive drive. */}}
{{- define "family-storage.mountPath" -}}{{ required "family-storage: mountPath is required" .Values.mountPath }}{{- end -}}

{{/* Claim names for a site. Input: the site name. */}}
{{- define "family-storage.driveClaim" -}}family-storage-{{ . }}-drive{{- end -}}
{{- define "family-storage.dataClaim" -}}family-storage-{{ . }}-data{{- end -}}

{{/* The guard's ConfigMap: each site's latch ("enabled" or "tripped ..."). */}}
{{- define "family-storage.latchConfigMap" -}}family-storage-guard{{- end -}}

{{/*
Pin a pod to a site's node and keep it there through a partition from the
control plane, at a priority that keeps it from being preempted off the one
node it can run on. The node's archive.homelab.io/drive=ready label gates every
pod that mounts the drive: talos/scripts/recover-archive-drive.sh removes it
while a replugged drive is reopened, so no pod can hold the dead mount.
Input: dict with root (the chart context) and site (its name).
*/}}
{{- define "family-storage.placement" -}}
{{- $site := index .root.Values.sites .site -}}
{{- with .root.Values.priorityClassName }}
priorityClassName: {{ . }}
{{- end }}
nodeSelector:
  kubernetes.io/hostname: {{ $site.node }}
  archive.homelab.io/drive: ready
tolerations:
  - key: node.kubernetes.io/unreachable
    operator: Exists
    effect: NoExecute
  - key: node.kubernetes.io/not-ready
    operator: Exists
    effect: NoExecute
{{- end -}}

{{/*
The guard sidecar, for a consumer pod's initContainers. The pod must also set
shareProcessNamespace: true, use the guard ServiceAccount, and include the
volumes from family-storage.guardVolumes. Consumers mount the data claim
with a subPath for each folder they use, and list those folders here.
Input: dict with root (the chart context), site (its name) and folders (the
directory paths, as initialized on disk, that the pod mounts).
*/}}
{{- define "family-storage.guard" -}}
{{- $root := .root -}}
{{- $site := index $root.Values.sites .site -}}
{{- $known := list -}}
{{- range include "family-storage.directories" $root | fromJsonArray }}{{ $known = append $known .path }}{{ end -}}
{{- range .folders }}
{{- if not (has . $known) }}
{{- fail (printf "family-storage: guarded folder %q is not declared" .) }}
{{- end }}
{{- end }}
- name: archive-guard
  image: "{{ $root.Values.guard.image.repository }}:{{ $root.Values.guard.image.tag }}"
  # A native sidecar: the pod's containers start only after its startup
  # probe passes, and it keeps running beside them.
  restartPolicy: Always
  command: [python3, /guard/archive_guard.py, watch]
  env:
    - { name: ARCHIVE_SITE, value: {{ .site | quote }} }
    - { name: ARCHIVE_FILESYSTEM_UUID, value: {{ $site.filesystemUUID | quote }} }
    - { name: ARCHIVE_FOLDERS, value: {{ join "," .folders | quote }} }
    - { name: ARCHIVE_DRIVE_ROOT, value: /archive/drive }
    - { name: ARCHIVE_STATE_DIR, value: /run/archive-guard }
    - { name: ARCHIVE_GUARD_CONFIGMAP, value: {{ include "family-storage.latchConfigMap" $root }} }
    - name: ARCHIVE_NAMESPACE
      valueFrom: { fieldRef: { fieldPath: metadata.namespace } }
    - name: ARCHIVE_POD_NAME
      valueFrom: { fieldRef: { fieldPath: metadata.name } }
    - name: ARCHIVE_POD_UID
      valueFrom: { fieldRef: { fieldPath: metadata.uid } }
    - { name: ARCHIVE_INTERVAL, value: {{ $root.Values.guard.interval | quote }} }
    - { name: PYTHONDONTWRITEBYTECODE, value: "1" }
  startupProbe:
    exec:
      command: [test, -f, /run/archive-guard/ready]
    periodSeconds: 5
    failureThreshold: 720
  readinessProbe:
    exec:
      command: [sh, -c, "test -f /run/archive-guard/ready && test ! -f /run/archive-guard/tripped"]
    periodSeconds: 10
  resources:
    requests:
      cpu: 5m
      memory: 32Mi
    limits:
      memory: 64Mi
  securityContext:
    # Root with only CAP_KILL: enough to freeze consumers running as any user,
    # nothing else. It reads data/ through the archive group's permissions,
    # and the drive is mounted read-only.
    runAsUser: 0
    runAsGroup: {{ $root.Values.owner.gid }}
    runAsNonRoot: false
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    capabilities:
      drop: [ALL]
      add: [KILL]
  volumeMounts:
    {{- if .projectGuardToken }}
    - { name: guard-api, mountPath: /var/run/secrets/kubernetes.io/serviceaccount, readOnly: true }
    {{- end }}
    - { name: archive-guard-script, mountPath: /guard, readOnly: true }
    - { name: archive-guard-state, mountPath: /run/archive-guard }
    - { name: archive-drive, mountPath: /archive/drive, readOnly: true }
{{- end -}}

{{/* The guard's volumes. Input: the site name; consumers add the data claim. */}}
{{- define "family-storage.guardVolumes" -}}
{{- include "family-storage.guardVolumesFor" (dict "site" . "writable" false) }}
{{- end -}}

{{/* The same, with the drive volume writable, for the one pod that writes
the drive's top level. The guard's own mount stays read-only. A pod claims
the drive in exactly one volume: two volumes of one claim with different
readOnly settings are set up as one by the kubelet, which can then present
the writable one read-only. Input: dict of site and writable. */}}
{{- define "family-storage.guardVolumesFor" -}}
- name: archive-guard-script
  configMap:
    name: family-storage-guard-script
- name: archive-guard-state
  emptyDir:
    medium: Memory
    sizeLimit: 1Mi
- name: archive-drive
  persistentVolumeClaim:
    claimName: {{ include "family-storage.driveClaim" .site }}
    {{- if not .writable }}
    readOnly: true
    {{- end }}
{{- end -}}

{{- define "family-storage.guardToken" -}}
- name: guard-api
  projected:
    defaultMode: 0400
    sources:
      - serviceAccountToken:
          path: token
          expirationSeconds: 3600
      - configMap:
          name: kube-root-ca.crt
          items:
            - { key: ca.crt, path: ca.crt }
{{- end -}}
