{{/*
Names of the sites that run Samba, as a JSON list. A Samba site needs its
archive site enabled and a fixed address.
*/}}
{{- define "family-storage.sambaSites" -}}
{{- $sites := list -}}
{{- $enabled := include "family-storage.enabledSites" . | fromJsonArray -}}
{{- range $name, $s := .Values.samba.sites -}}
{{- if $s.enabled -}}
{{- if not (has $name $enabled) -}}
{{- fail (printf "family-storage: samba.sites.%s needs sites.%s enabled" $name $name) -}}
{{- end -}}
{{- if not (regexMatch "^10\\.96\\.0\\.([1-9][0-9]?|1[0-9][0-9]|2[0-4][0-9]|25[0-4])$" (toString $s.address)) -}}
{{- fail (printf "family-storage: samba.sites.%s.address must be a fixed ClusterIP in 10.96.0.0/24" $name) -}}
{{- end -}}
{{- $sites = append $sites $name -}}
{{- end -}}
{{- end -}}
{{- toJson $sites -}}
{{- end -}}

{{/*
The Samba accounts, validated, as a JSON list of {name, uid}. Each person
signs in as themselves, and every share then acts as the archive owner, so
files keep one owner whoever wrote them.
*/}}
{{- define "family-storage.sambaUsers" -}}
{{- $users := list -}}
{{- $uids := list -}}
{{- range $name, $u := .Values.samba.users -}}
{{- if not (regexMatch "^[a-z][a-z0-9]{0,30}$" $name) -}}
{{- fail (printf "family-storage: samba user %q must be a lowercase login name" $name) -}}
{{- end -}}
{{- $uid := int $u.uid -}}
{{- if or (lt $uid 3001) (gt $uid 3999) -}}
{{- fail (printf "family-storage: samba.users.%s.uid must be in 3001-3999, beside the archive owner" $name) -}}
{{- end -}}
{{- if has $uid $uids -}}
{{- fail (printf "family-storage: samba.users.%s.uid is already used" $name) -}}
{{- end -}}
{{- $uids = append $uids $uid -}}
{{- $users = append $users (dict "name" $name "uid" $uid) -}}
{{- end -}}
{{- toJson $users -}}
{{- end -}}

{{/*
The shares, validated, as a JSON list of {key, name, writable, users,
folders: [{path, name}], mounts: [{claim, subPath, mountPath, readOnly}]}.
A share's root is generated and read-only; each folder is mounted into it at
its display name, and its snapshot history at "Earlier Versions/<name>". A
writable share holds only folders that synchronize both ways, since a write
to a receive-only copy would stay at that site.
Input: dict with root and site.
*/}}
{{- define "family-storage.sambaShares" -}}
{{- $root := .root -}}
{{- $site := .site -}}
{{- $sv := $root.Values.samba -}}
{{- $history := $sv.earlierVersions.name -}}
{{- $userNames := list -}}
{{- range include "family-storage.sambaUsers" $root | fromJsonArray }}{{ $userNames = append $userNames .name }}{{ end -}}
{{- $dirs := dict -}}
{{- range $root.Values.directories }}{{ $_ := set $dirs (trimAll "/" .path) . }}{{ end -}}
{{- $shares := list -}}
{{- $shareNames := list -}}
{{- range $key, $s := $sv.shares -}}
{{- if not (regexMatch "^[A-Za-z0-9][A-Za-z0-9 _-]*$" (toString $s.name)) -}}
{{- fail (printf "family-storage: samba.shares.%s.name must be letters, digits, spaces, _ or -" $key) -}}
{{- end -}}
{{- if has (lower $s.name) $shareNames -}}
{{- fail (printf "family-storage: two shares are named %q" $s.name) -}}
{{- end -}}
{{- $shareNames = append $shareNames (lower $s.name) -}}
{{- if not $s.users -}}
{{- fail (printf "family-storage: samba.shares.%s needs users" $key) -}}
{{- end -}}
{{- range $s.users -}}
{{- if not (has . $userNames) -}}
{{- fail (printf "family-storage: samba.shares.%s: user %q is not in samba.users" $key .) -}}
{{- end -}}
{{- end -}}
{{- $folders := list -}}
{{- $mounts := list -}}
{{- $names := list -}}
{{- range $s.folders -}}
{{- $path := trimAll "/" .path -}}
{{- $dir := index $dirs $path -}}
{{- if not $dir -}}
{{- fail (printf "family-storage: samba.shares.%s: folder %q is not in directories" $key $path) -}}
{{- end -}}
{{- if hasPrefix "state/" (printf "%s/" $path) -}}
{{- fail (printf "family-storage: samba.shares.%s: application state (%s) is never shared" $key $path) -}}
{{- end -}}
{{- $name := trimAll "/" (toString .name) -}}
{{- range splitList "/" $name -}}
{{- if or (not (regexMatch "^[A-Za-z0-9][A-Za-z0-9 ._()&,'-]*$" .)) (eq . $history) -}}
{{- fail (printf "family-storage: samba.shares.%s: folder name %q needs letters, digits and simple punctuation in each part, must not start with a dot, and must not be %q" $key $name $history) -}}
{{- end -}}
{{- end -}}
{{- range $names -}}
{{- if or (eq . $name) (hasPrefix (printf "%s/" .) $name) (hasPrefix (printf "%s/" $name) .) -}}
{{- fail (printf "family-storage: samba.shares.%s: folder names %q and %q overlap" $key . $name) -}}
{{- end -}}
{{- end -}}
{{- $names = append $names $name -}}
{{- if and $s.writable (ne (toString $dir.sync) "bidirectional") -}}
{{- fail (printf "family-storage: samba.shares.%s is writable, so %q must sync both ways" $key $path) -}}
{{- end -}}
{{- if not $dir.policy -}}
{{- fail (printf "family-storage: samba.shares.%s: %q needs its own snapshot policy for %s" $key $path $history) -}}
{{- end -}}
{{- $folders = append $folders (dict "path" $path "name" $name) -}}
{{- $mounts = append $mounts (dict "claim" "data" "subPath" $path "mountPath" (printf "/srv/%s/%s" $s.name $name) "readOnly" (not $s.writable)) -}}
{{- if $sv.earlierVersions.enabled -}}
{{- $mounts = append $mounts (dict "claim" "drive" "subPath" (printf "snapshots/%s" $path) "mountPath" (printf "/srv/%s/%s/%s" $s.name $history $name) "readOnly" true) -}}
{{- end -}}
{{- end -}}
{{- if not $folders -}}
{{- fail (printf "family-storage: samba.shares.%s needs folders" $key) -}}
{{- end -}}
{{- $shares = append $shares (dict "key" $key "name" $s.name "writable" (eq (toString $s.writable) "true") "users" $s.users "folders" $folders "mounts" $mounts) -}}
{{- end -}}
{{- toJson $shares -}}
{{- end -}}

{{/*
The Samba ConfigMap data for one site: smb.conf, the account files and the
setup script. Input: dict with root, site and shares.
*/}}
{{- define "family-storage.sambaConfig" -}}
{{- $root := .root -}}
{{- $sv := $root.Values.samba -}}
{{- $users := include "family-storage.sambaUsers" $root | fromJsonArray -}}
smb.conf: |
  # Rendered by the family-storage chart; see README.md ("File sharing").
  [global]
  server role = standalone server
  security = user
  # Only these accounts, each with its own password. No guests.
  map to guest = never
  restrict anonymous = 2
  netbios name = archive-{{ .site }}
  server string = Family storage ({{ .site }})
  # SMB 2.1 and later on 445 only; no NetBIOS, no discovery, no printers.
  server min protocol = SMB2_10
  disable netbios = yes
  smb ports = 445
  multicast dns register = no
  load printers = no
  printcap name = /dev/null
  disable spoolss = yes
  # Samba runs in a pod, so it would advertise the pod IP as its only
  # interface. A Mac that dialed the tailnet address then drops the session
  # it just reconnected. Single-channel reconnects cleanly.
  server multi channel support = no
  # Durable handles let a Mac that sleeps or roams reclaim its open files.
  # Samba grants them only when all three of these are "no".
  durable handles = yes
  kernel oplocks = no
  kernel share modes = no
  posix locking = no
  # macOS: Apple extensions, Finder metadata and resource forks kept as
  # user.* extended attributes and AppleDouble files, which Syncthing carries
  # between sites. The fruit module needs streams_xattr after it.
  vfs objects = catia fruit streams_xattr
  fruit:aapl = yes
  fruit:metadata = stream
  fruit:resource = file
  # Lets fruit create the "._" files that hold resource forks. When on, it
  # also refuses fruit's own, and every resource fork write fails.
  fruit:veto_appledouble = no
  fruit:model = MacSamba
  fruit:posix_rename = yes
  fruit:wipe_intentionally_left_blank_rfork = yes
  fruit:delete_empty_adfiles = yes
  ea support = yes
  # Never shown, at any depth: folder markers, Syncthing's ignore file and
  # in-flight files, collector staging, the guard's writer and in-progress
  # snapshots. A folder that holds one cannot be deleted from a Mac.
  veto files = /.archive-folder/.stignore/.syncthing.*.tmp/.staging/.guard-test/.incoming/
  delete veto files = no
  # A symlink resolves only inside its own share.
  follow symlinks = yes
  wide links = no
  allow insecure wide links = no
  unix extensions = no
  # Other files appear with their real permissions; new ones are the archive
  # owner's, readable by the archive group.
  create mask = 0664
  directory mask = 0775
  log level = 1
  {{- range .shares }}

  [{{ .name }}]
  path = /srv/{{ .name }}
  valid users = {{ join " " .users }}
  read only = {{ .writable | ternary "no" "yes" }}
  force user = archive
  force group = archive
  browseable = yes
  {{- end }}
passwd: |
  root:x:0:0:root:/root:/sbin/nologin
  archive:x:{{ $root.Values.owner.uid }}:{{ $root.Values.owner.gid }}:Family storage owner:/nonexistent:/sbin/nologin
  {{- range $users }}
  {{ .name }}:x:{{ .uid }}:{{ $root.Values.owner.gid }}:{{ .name }}:/nonexistent:/sbin/nologin
  {{- end }}
  nobody:x:65534:65534:nobody:/nonexistent:/sbin/nologin
group: |
  root:x:0:
  archive:x:{{ $root.Values.owner.gid }}:{{ range $i, $u := $users }}{{ if $i }},{{ end }}{{ $u.name }}{{ end }}
  nogroup:x:65534:
mountpoints: |
  {{- range .shares }}
  {{- range .mounts }}
  {{ .mountPath }}
  {{- end }}
  {{- end }}
snapshot-dirs: |
  {{- range .shares }}
  {{- range .mounts }}
  {{- if eq .claim "drive" }}
  {{ .subPath }}
  {{- end }}
  {{- end }}
  {{- end }}
setup.sh: |
  # Runs before smbd, every start. It never writes to the drive.
  set -eu
  # Every history directory must already exist: the kubelet would otherwise
  # create a missing subPath on the drive when it starts smbd.
  while IFS= read -r dir; do
    [ -n "$dir" ] || continue
    if [ ! -d "/archive/drive/$dir" ]; then
      echo "samba: /$dir is missing on the drive; snapshots must create it before it can be shared" >&2
      exit 1
    fi
  done < /config/snapshot-dirs
  # The share roots: a skeleton of root-owned mount points. Every share acts
  # as the archive owner, who cannot write to them, so nothing can be saved
  # beside the folders.
  while IFS= read -r point; do
    [ -n "$point" ] || continue
    mkdir -p "$point"
  done < /config/mountpoints
  find /srv -type d -exec chmod 0755 {} +
  # The accounts: one password each, from the Secret. They live in memory
  # and are rebuilt on every start, so a site needs no API server for them.
  mkdir -p /var/lib/samba/private /var/lib/samba/lock /var/cache/samba /run/samba
  chmod 0700 /var/lib/samba/private
  {{- range $users }}
  if [ ! -s /accounts/{{ .name }} ]; then
    echo "samba: no password for {{ .name }}" >&2
    exit 1
  fi
  pw="$(cat /accounts/{{ .name }})"
  printf '%s\n%s\n' "$pw" "$pw" | smbpasswd -c /etc/samba/smb.conf -s -a {{ .name }} >/dev/null
  {{- end }}
  testparm -s /etc/samba/smb.conf >/dev/null
  echo "samba: ready for site {{ .site }}"
{{- end -}}

{{/* Samba's container security context: root with only what smbd needs. */}}
{{- define "family-storage.sambaSecurityContext" -}}
runAsUser: 0
runAsGroup: 0
runAsNonRoot: false
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: [ALL]
{{- with . }}
  add: {{ toJson . }}
{{- end }}
{{- end -}}
