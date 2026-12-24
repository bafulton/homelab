{{/*
Names of the sites that run Syncthing, as a JSON list. A Syncthing site needs
its archive site enabled, a fixed address and, when set, a valid device ID.
*/}}
{{- define "research-archive.syncthingSites" -}}
{{- $sites := list -}}
{{- $enabled := include "research-archive.enabledSites" . | fromJsonArray -}}
{{- range $name, $st := .Values.syncthing.sites -}}
{{- if $st.enabled -}}
{{- if not (has $name $enabled) -}}
{{- fail (printf "research-archive: syncthing.sites.%s needs sites.%s enabled" $name $name) -}}
{{- end -}}
{{- if not (regexMatch "^10\\.96\\.0\\.([1-9][0-9]?|1[0-9][0-9]|2[0-4][0-9]|25[0-4])$" (toString $st.address)) -}}
{{- fail (printf "research-archive: syncthing.sites.%s.address must be a fixed ClusterIP in 10.96.0.0/24" $name) -}}
{{- end -}}
{{- with $st.deviceID -}}
{{- if not (regexMatch "^[A-Z2-7]{7}(-[A-Z2-7]{7}){7}$" (toString .)) -}}
{{- fail (printf "research-archive: syncthing.sites.%s.deviceID is not a Syncthing device ID" $name) -}}
{{- end -}}
{{- end -}}
{{- $sites = append $sites $name -}}
{{- end -}}
{{- end -}}
{{- if and $sites (not (has .Values.syncthing.dialer $sites)) -}}
{{- fail "research-archive: syncthing.dialer must name a site that runs Syncthing" -}}
{{- end -}}
{{- toJson $sites -}}
{{- end -}}

{{/*
The Syncthing folders, as a JSON list of {id, path, modes: {site: type}}.
`sync: bidirectional` is send-receive everywhere; a `writer` sends only and
every other site receives only. Folders never nest, and every folder is a
configured directory, so it carries a folder marker the guard and Syncthing
both check.
*/}}
{{- define "research-archive.syncthingFolders" -}}
{{- $folders := list -}}
{{- $siteNames := keys .Values.sites -}}
{{- range .Values.directories -}}
{{- $path := trimAll "/" .path -}}
{{- if and .sync .writer -}}
{{- fail (printf "research-archive: directory %q sets both sync and writer" $path) -}}
{{- end -}}
{{- if and .sync (ne .sync "bidirectional") -}}
{{- fail (printf "research-archive: directory %q: sync must be bidirectional (use writer for one-way)" $path) -}}
{{- end -}}
{{- if and .writer (not (has .writer $siteNames)) -}}
{{- fail (printf "research-archive: directory %q: writer %q is not a site" $path .writer) -}}
{{- end -}}
{{- if or .sync .writer -}}
{{- $modes := dict -}}
{{- range $siteNames -}}
{{- $_ := set $modes . "sendreceive" -}}
{{- end -}}
{{- $writer := .writer -}}
{{- if $writer -}}
{{- range $siteNames -}}
{{- $_ := set $modes . (eq . $writer | ternary "sendonly" "receiveonly") -}}
{{- end -}}
{{- end -}}
{{- $folders = append $folders (dict "id" (replace "/" "-" $path) "path" $path "modes" $modes) -}}
{{- end -}}
{{- end -}}
{{- range $a := $folders -}}
{{- range $b := $folders -}}
{{- if and (ne $a.path $b.path) (hasPrefix (printf "%s/" $a.path) $b.path) -}}
{{- fail (printf "research-archive: Syncthing folder %q is nested in %q; sync roots never nest" $b.path $a.path) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- toJson $folders -}}
{{- end -}}

{{/* Where Syncthing keeps its identity, index and API key on each drive. */}}
{{- define "research-archive.syncthingState" -}}state/syncthing{{- end -}}

{{/*
The Syncthing ConfigMap data for one site: config.xml, the ignore patterns
and the setup script. Input: dict with root, site, peers and folders.
*/}}
{{- define "research-archive.syncthingConfig" -}}
{{- $root := .root -}}
{{- $name := .site -}}
{{- $peers := .peers -}}
{{- $folders := .folders -}}
{{- $st := index $root.Values.syncthing.sites $name -}}
config.xml: |
  <configuration version="52">
  {{- with $st.deviceID }}
      <device id="{{ . }}" name="{{ $name }}" compression="metadata" introducer="false" skipIntroductionRemovals="false" introducedBy="">
          <address>dynamic</address>
          <autoAcceptFolders>false</autoAcceptFolders>
      </device>
  {{- end }}
  {{- range $peer := $peers }}
  {{- $p := index $root.Values.syncthing.sites $peer }}
  {{- with $p.deviceID }}
      <device id="{{ . }}" name="{{ $peer }}" compression="metadata" introducer="false" skipIntroductionRemovals="false" introducedBy="">
          {{- if eq $name $root.Values.syncthing.dialer }}
          <address>tcp://{{ $p.address }}:22000</address>
          {{- else }}
          <!-- Only the dialer site dials; this site waits for it. -->
          <address>dynamic</address>
          {{- end }}
          <!-- allowedNetwork also gates the dial address, not only callers. -->
          <allowedNetwork>{{ $p.address }}/32</allowedNetwork>
          {{- range $root.Values.syncthing.allowedNetworks }}
          <allowedNetwork>{{ . }}</allowedNetwork>
          {{- end }}
          <paused>false</paused>
          <autoAcceptFolders>false</autoAcceptFolders>
          <untrusted>false</untrusted>
      </device>
  {{- end }}
  {{- end }}
  {{- range $folders }}
      <folder id="{{ .id }}" label="{{ .path }}" path="/data/{{ .path }}" type="{{ index .modes $name }}" rescanIntervalS="3600" fsWatcherEnabled="true" fsWatcherDelayS="10" ignorePerms="false" autoNormalize="true">
          <filesystemType>basic</filesystemType>
          {{- range $peer := $peers }}
          {{- with (index $root.Values.syncthing.sites $peer).deviceID }}
          <device id="{{ . }}" introducedBy=""></device>
          {{- end }}
          {{- end }}
          <minDiskFree unit="%">{{ $root.Values.syncthing.minDiskFree }}</minDiskFree>
          <versioning></versioning>
          <maxConflicts>-1</maxConflicts>
          <markerName>.archive-folder</markerName>
          <ignoreDelete>false</ignoreDelete>
          <paused>false</paused>
          <syncOwnership>false</syncOwnership>
          <sendOwnership>false</sendOwnership>
          <syncXattrs>true</syncXattrs>
          <sendXattrs>true</sendXattrs>
          <xattrFilter>
              <entry match="user.*" permit="true"></entry>
              <maxSingleEntrySize>{{ $root.Values.syncthing.xattrs.maxSingleEntrySize }}</maxSingleEntrySize>
              <maxTotalSize>{{ $root.Values.syncthing.xattrs.maxTotalSize }}</maxTotalSize>
          </xattrFilter>
      </folder>
  {{- end }}
      <gui enabled="true" tls="false">
          <address>127.0.0.1:8384</address>
          <metricsWithoutAuth>false</metricsWithoutAuth>
      </gui>
      <options>
          <listenAddress>tcp://0.0.0.0:22000</listenAddress>
          <globalAnnounceEnabled>false</globalAnnounceEnabled>
          <localAnnounceEnabled>false</localAnnounceEnabled>
          <relaysEnabled>false</relaysEnabled>
          <natEnabled>false</natEnabled>
          <announceLANAddresses>false</announceLANAddresses>
          <stunKeepaliveStartS>0</stunKeepaliveStartS>
          <reconnectionIntervalS>20</reconnectionIntervalS>
          <startBrowser>false</startBrowser>
          <urAccepted>-1</urAccepted>
          <autoUpgradeIntervalH>0</autoUpgradeIntervalH>
          <crashReportingEnabled>false</crashReportingEnabled>
          <setLowPriority>false</setLowPriority>
          <minHomeDiskFree unit="%">{{ $root.Values.syncthing.minDiskFree }}</minHomeDiskFree>
      </options>
  </configuration>
# Installed as .stignore at the root of every folder at both ends. Never
# synchronized: these paths stay local to each drive.
stignore: |
  // Managed by the research-archive chart; replaced on every start.
  // Each drive's own folder markers, at every policy root.
  .archive-folder
  // Collector staging, at any depth. Publish by renaming out of it.
  .staging
  // The guard's validation writer.
  /.guard-test
setup.sh: |
  #!/bin/sh
  # Verify this site's Syncthing identity (creating it only on first
  # start), then install the managed configuration and ignore patterns.
  # Syncthing keeps its home at 0700, so it lives in a subdirectory and the
  # guarded state folder keeps the archive group's access.
  set -eu
  home=/state/home
  mkdir -p -m 0700 "$home"
  if [ ! -s "$home/cert.pem" ] || [ ! -s "$home/key.pem" ]; then
    if [ -n "$EXPECTED_DEVICE_ID" ]; then
      echo "refusing: $home holds no identity, but syncthing.sites.$SITE.deviceID is set." \
        "This is not the state the device was created with; inspect the drive." >&2
      exit 1
    fi
    syncthing generate --home="$home" --no-port-probing >/dev/null
  fi
  id=$(syncthing device-id --home="$home")
  if [ -z "$EXPECTED_DEVICE_ID" ]; then
    echo "new identity for site $SITE: $id. Record it as syncthing.sites.$SITE.deviceID." >&2
    exit 1
  fi
  if [ "$id" != "$EXPECTED_DEVICE_ID" ]; then
    echo "refusing: identity $id is not syncthing.sites.$SITE.deviceID ($EXPECTED_DEVICE_ID)" >&2
    exit 1
  fi
  if [ ! -s "$home/apikey" ]; then
    (umask 077; head -c 48 /dev/urandom | base64 | tr -dc A-Za-z0-9 | head -c 32 > "$home/apikey.tmp")
    mv "$home/apikey.tmp" "$home/apikey"
  fi
  (umask 077; cp /config/config.xml "$home/config.xml.tmp")
  mv "$home/config.xml.tmp" "$home/config.xml"
  for dir in $FOLDERS; do
    (umask 027; cp /config/stignore "/data/$dir/.stignore.tmp")
    mv "/data/$dir/.stignore.tmp" "/data/$dir/.stignore"
  done
  echo "identity $id verified; configuration installed"
{{- end -}}

{{/* A container running as the archive owner with nothing else. */}}
{{- define "research-archive.ownerSecurityContext" -}}
runAsUser: {{ .Values.owner.uid }}
runAsGroup: {{ .Values.owner.gid }}
runAsNonRoot: true
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: [ALL]
{{- end -}}
