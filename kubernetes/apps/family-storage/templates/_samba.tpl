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
{{- $accounts := deepCopy .root.Values.samba.users -}}
{{- range .root.Values.drives -}}
{{- range .services -}}
{{- if eq .site $.site }}{{ $_ := set $accounts .login . }}{{ end -}}
{{- end -}}
{{- end -}}
{{- range $name, $u := $accounts -}}
{{- if or (has $name (list "root" "nobody" "archive")) (not (regexMatch "^[a-z][a-z0-9]{0,30}$" $name)) -}}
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
Generate one mount tree per authenticated login. A Finder share groups
drive IDs, never grants access. Users without a grant get no mount for
that drive. Live data and history always use the same visibility rules.
*/}}
{{- define "family-storage.sambaShares" -}}
{{- $root := .root -}}
{{- $sv := $root.Values.samba -}}
{{- $history := $sv.earlierVersions.name -}}
{{- if not (regexMatch "^[A-Za-z0-9][A-Za-z0-9 _'-]*$" $history) -}}
{{- fail "family-storage: history must be a single folder name" -}}
{{- end -}}
{{- $drives := dict -}}
{{- range $root.Values.drives }}{{ $_ := set $drives .id . }}{{ end -}}
{{- $shares := list -}}
{{- $seen := dict -}}
{{- $shared := dict -}}
{{- range $name, $items := $sv.shares -}}
{{- if or (not (regexMatch "^[A-Za-z][A-Za-z0-9_-]*$" $name)) (hasKey $seen (lower $name)) (has (lower $name) (list "global" "homes" "printers")) -}}
{{- fail (printf "family-storage: invalid or duplicate SMB share %q" $name) -}}
{{- end -}}
{{- $_ := set $seen (lower $name) true -}}
{{- $users := dict -}}
{{- $writers := dict -}}
{{- $paths := dict -}}
{{- $folders := list -}}
{{- $mounts := list -}}
{{- range $items -}}
{{- $d := index $drives .drive -}}
{{- if or (not $d) (hasKey $shared .drive) -}}
{{- fail (printf "family-storage: unknown or repeated SMB drive %q" .drive) -}}
{{- end -}}
{{- $_ := set $shared .drive true -}}
{{- $label := default $d.name .as -}}
{{- if or (not (regexMatch "^[A-Za-z0-9][A-Za-z0-9 _'-]*$" $label)) (eq (lower $label) (lower $history)) -}}
{{- fail (printf "family-storage: invalid SMB folder name %q" $label) -}}
{{- end -}}
{{- $folders = append $folders (dict "path" $d.path) -}}
{{- range $user, $mode := $d.users -}}
{{- if not (hasKey $sv.users $user) -}}
{{- fail (printf "family-storage: no SMB account for %s" $user) -}}
{{- end -}}
{{- $base := printf "/srv/%s/%s" $name $user -}}
{{- $dest := printf "%s/%s" $base $label -}}
{{- if hasKey $paths (lower $dest) }}{{ fail (printf "family-storage: duplicate SMB mount %s" $dest) }}{{ end -}}
{{- $_ := set $paths (lower $dest) true -}}
{{- $_ := set $users $user true -}}
{{- if eq $mode "rw" }}{{ $_ := set $writers $user true }}{{ end -}}
{{- $mounts = append $mounts (dict "claim" "data" "subPath" $d.path "mountPath" $dest "readOnly" (ne $mode "rw")) -}}
{{- if and $sv.earlierVersions.enabled (ne $d.policy "none") -}}
{{- $mounts = append $mounts (dict "claim" "drive" "subPath" (printf "snapshots/%s" $d.path) "mountPath" (printf "%s/%s/%s" $base $history $label) "readOnly" true) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- if $users -}}
{{- $shares = append $shares (dict "name" $name "users" (keys $users | sortAlpha) "writers" (keys $writers | sortAlpha) "folders" $folders "mounts" $mounts) -}}
{{- end -}}
{{- end -}}
{{- /* Like Finder, give smbd a traversable root at disconnect. Only Files is a drive. */ -}}
{{- range $drive := $root.Values.drives -}}
{{- range $drive.services -}}
{{- if eq .site $.site -}}
{{- $name := printf "svc-%s" .login -}}
{{- if hasKey $seen $name }}{{ fail (printf "family-storage: reserved service share %s" $name) }}{{ end -}}
{{- $path := printf "/srv/%s/%s/Files" $name .login -}}
{{- $mount := dict "claim" "data" "subPath" $drive.path "mountPath" $path "readOnly" (eq .access "ro") -}}
{{- $writers := ternary (list .login) (list) (eq .access "rw") -}}
{{- $shares = append $shares (dict "name" $name "service" .login "publisher" (and $drive.writer (eq .access "rw")) "users" (list .login) "writers" $writers "folders" (list (dict "path" $drive.path)) "mounts" (list $mount)) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- if not $shares }}{{ fail "family-storage: no authorized SMB views" }}{{ end -}}
{{- toJson $shares -}}
{{- end -}}

{{/*
The Samba ConfigMap data for one site: smb.conf, the account files and the
setup script. Input: dict with root, site and shares.
*/}}
{{- define "family-storage.sambaConfig" -}}
{{- $root := .root -}}
{{- $sv := $root.Values.samba -}}
{{- $users := include "family-storage.sambaUsers" . | fromJsonArray -}}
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
  # Only a backup publisher may enter .staging. Keep the same veto list
  # for every other control file, even on its private share.
  {{- $veto := "/.archive-folder/.stignore/.syncthing.*.tmp/.staging/.guard-test/.incoming/" }}
  # Never shown, at any depth: folder markers, Syncthing's ignore file and
  # in-flight files, collector staging, the guard's writer and in-progress
  # snapshots. A folder that holds one cannot be deleted from a Mac.
  veto files = {{ $veto }}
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
  # Report the drive's space, not the in-memory share root's. A Mac checks
  # a copy against the free space before it starts.
  dfree command = /etc/samba/dfree
  log level = 1
  {{- range .shares }}

  [{{ .name }}]
  path = /srv/{{ .name }}/%U
  valid users = {{ join " " .users }}
  {{- if .publisher }}
  veto files = {{ replace "/.staging/" "/" $veto }}
  {{- end }}
  read only = yes
  {{- with .writers }}
  write list = {{ join " " . }}
  {{- end }}
  force user = archive
  force group = archive
  # Filter Finder's volume picker with the same valid users list.
  access based share enum = yes
  browseable = {{ if .service }}no{{ else }}yes{{ end }}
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
dfree: |
  #!/bin/sh
  # Samba's dfree command: total and free 1K blocks for the queried
  # directory. Each share root is on the in-memory skeleton, so for a root
  # it reports the first drive mounted beneath it. All of a site's folders
  # are on that site's drive.
  dir="${1:-.}"
  for d in "$dir" "$dir"/*/; do
    df -Pk "$d" 2>/dev/null | awk '
      NR == 2 && $6 != "/srv" { print $2, $4; found = 1 }
      END { exit !found }' && exit 0
  done
  df -Pk "$dir" | awk 'NR == 2 { print $2, $4 }'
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
