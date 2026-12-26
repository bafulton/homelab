#!/usr/bin/env bash
set -euo pipefail

# Recover a family-storage drive that was unplugged and plugged back in.
# Usage: ./recover-archive-drive.sh <site>      (home or university)
#
# Talos never notices a vanished drive: its volume stays "ready" on the dead
# device, and a replugged drive returns under a new name. This script:
#   1. checks that the drive is back and the live machine config matches Git
#   2. removes the node's archive.homelab.io/drive=ready label and deletes the
#      site's pods, so nothing holds the dead mount (recreated pods wait)
#   3. removes the archive volume from the live config, so Talos unmounts the
#      dead filesystem, then re-applies the config generated from this repo,
#      so Talos reopens the drive with its node key
#   4. runs the guard's check against the reopened drive: same filesystem,
#      identity and folder markers, no recorded errors
#   5. re-enables the site in the guard latch and restores the label
#
# It refuses anything but the same, undamaged drive. A site tripped for any
# other reason, a different or damaged drive, or a failed step stops with the
# label removed and the latch untouched, for the operator to inspect.

SITE="${1:-}"
if [[ $# -ne 1 || -z "$SITE" ]]; then
  echo "Usage: $0 <site>" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TALOS_DIR="$SCRIPT_DIR/.."
VALUES="$SCRIPT_DIR/../../kubernetes/apps/family-storage/values.yaml"
NS=family-storage
LATCH=family-storage-guard
LABEL=archive.homelab.io/drive
VOLUME=u-archive
TIMEOUT=180

fail() { echo "Error: $*" >&2; exit 1; }
step() { echo "==> $*"; }
kube() { kubectl --context homelab "$@"; }

NODE=$(yq -r ".sites.\"$SITE\".node // \"\"" "$VALUES")
UUID=$(yq -r ".sites.\"$SITE\".filesystemUUID // \"\"" "$VALUES")
[[ -n "$NODE" ]] || fail "unknown site '$SITE' (see $VALUES)"
[[ "$UUID" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] \
  || fail "site '$SITE' has no filesystemUUID; it was never commissioned"
FOLDERS=$(yq -r '[.drives[].path] | join(",")' "$VALUES")
[[ -n "$FOLDERS" ]] || fail "no logical drives in $VALUES"
FOLDERS="$FOLDERS,state/syncthing"
GID=$(yq -r '.owner.gid' "$VALUES")
IMAGE="$(yq -r '.guard.image.repository' "$VALUES"):$(yq -r '.guard.image.tag' "$VALUES")"
talos() { talosctl --context homelab -n "$NODE.catfish-mountain.ts.net" "$@"; }

# The drive's by-id path, from the same .env the Talos config is built from.
DISK_VAR="$(printf %s "$NODE" | tr 'a-z-' 'A-Z_')_ARCHIVE_DISK"
DISK=$(set -a; source "$TALOS_DIR/.env"; printf %s "${!DISK_VAR:-}")
[[ -n "$DISK" ]] || fail "$DISK_VAR is not set in talos/.env"

step "Checking site $SITE on $NODE"
STATE=$(kube -n "$NS" get configmap "$LATCH" -o jsonpath="{.data.$SITE}")
case "$STATE" in
  enabled) echo "Latch: enabled (no guarded consumer was running)" ;;
  "tripped "*"lost its backing device"*|"tripped "*"has no backing device"*)
    echo "Latch: tripped by the lost drive" ;;
  *) fail "site $SITE is '$STATE'; only a lost drive is recovered automatically. Inspect it (kubernetes/apps/family-storage/README.md)" ;;
esac

DISK_ID=$(talos get disks -o json | jq -rs --arg d "$DISK" \
  '[.[] | select((.spec.symlinks // []) | index($d))][0].metadata.id // ""')
[[ -n "$DISK_ID" ]] || fail "the drive ($DISK_VAR) is not attached to $NODE; plug it in first"
PART=$(talos get discoveredvolumes -o json | jq -rs --arg d "$DISK_ID" --arg l "$VOLUME" \
  '[.[] | select(.spec.partition_label == $l and .spec.parent == $d)][0].metadata.id // ""')
[[ -n "$PART" ]] || fail "/dev/$DISK_ID has no $VOLUME partition; this is not the commissioned drive"
LOCATION=$(talos get volumestatus "$VOLUME" -o jsonpath='{.spec.location}' 2>/dev/null || true)
if [[ "$LOCATION" == "/dev/$PART" ]]; then
  echo "Talos already has $VOLUME on /dev/$PART: the volume is not stale."
  [[ "$STATE" == enabled ]] && { kube label node "$NODE" "$LABEL=ready" --overwrite >/dev/null; echo "Nothing to recover."; exit 0; }
  fail "the site is tripped but the volume is live; inspect it (README)"
fi
echo "Drive is back as /dev/$PART; Talos still holds ${LOCATION:-no volume}"

step "Checking the live machine config against Git"
GEN=$(cd "$TALOS_DIR" && echo n | ./generate-configs.sh 2>&1) || { echo "$GEN" >&2; fail "generate-configs.sh failed"; }
CONFIG="$TALOS_DIR/clusterconfig/homelab-$NODE.yaml"
DRIFT=$(talos apply-config --mode=no-reboot --dry-run -f "$CONFIG" 2>&1 \
  | grep -E '^[+-]' | grep -v -E '^(\+\+\+|---)' || true)
if [[ -n "$DRIFT" ]]; then
  grep -v -i -E 'passphrase|secret|token|key:|crt:' <<<"$DRIFT" >&2 || true
  fail "$NODE's live config differs from Git; reconcile it before recovering"
fi

step "Releasing the dead mount"
kube label node "$NODE" "$LABEL-" >/dev/null 2>&1 || true
site_pods() {
  kube -n "$NS" get pods -o json | jq -r --arg n "$NODE" --arg s "family-storage-$SITE-" '
    .items[] | select(.spec.nodeName == $n)
    | select(any(.spec.volumes[]?; (.persistentVolumeClaim.claimName // "") | startswith($s)))
    | .metadata.name'
}
PODS=$(site_pods)
[[ -z "$PODS" ]] || kube -n "$NS" delete pod $PODS --wait=true --timeout="${TIMEOUT}s" >/dev/null
[[ -z "$(site_pods)" ]] || fail "pods still hold the drive on $NODE: $(site_pods | tr '\n' ' ')"
echo "No pod holds the drive; recreated pods wait for the $LABEL label"

step "Reopening the drive through Talos"
DELETE=$(mktemp)
trap 'rm -f "$DELETE"' EXIT
printf 'apiVersion: v1alpha1\nkind: UserVolumeConfig\nname: archive\n$patch: delete\n' > "$DELETE"
OUT=$(talos patch machineconfig --mode=no-reboot -p "@$DELETE" 2>&1) || { echo "$OUT" >&2; fail "could not remove the archive volume from the live config"; }
SECONDS=0
while talos get volumestatus "$VOLUME" >/dev/null 2>&1 || talos get mountstatus "$VOLUME" >/dev/null 2>&1; do
  (( SECONDS < TIMEOUT )) || fail "Talos did not release $VOLUME in ${TIMEOUT}s; re-apply $CONFIG after inspecting"
  sleep 5
done
OUT=$(talos apply-config --mode=no-reboot -f "$CONFIG" 2>&1) \
  || { grep -v -i -E 'passphrase|secret|token|key:|crt:' <<<"$OUT" >&2; fail "could not re-apply $CONFIG"; }
SECONDS=0
until [[ "$(talos get volumestatus "$VOLUME" -o jsonpath='{.spec.phase}' 2>/dev/null)" == ready ]] \
  && talos get mountstatus "$VOLUME" >/dev/null 2>&1; do
  (( SECONDS < TIMEOUT )) || fail "Talos did not reopen $VOLUME in ${TIMEOUT}s: $(talos get volumestatus "$VOLUME" -o jsonpath='{.spec.errorMessage}' 2>/dev/null)"
  sleep 5
done
LOCATION=$(talos get volumestatus "$VOLUME" -o jsonpath='{.spec.location}')
[[ "$LOCATION" == "/dev/$PART" ]] || fail "Talos opened $LOCATION, expected /dev/$PART"
echo "Mounted /var/mnt/archive from $LOCATION"

step "Verifying it is the same, undamaged drive"
CHECK=family-storage-recover-check-$SITE
kube -n "$NS" delete pod "$CHECK" --ignore-not-found >/dev/null
kube -n "$NS" apply -f - >/dev/null 2>&1 <<EOF
apiVersion: v1
kind: Pod
metadata:
  name: $CHECK
spec:
  nodeName: $NODE
  restartPolicy: Never
  containers:
    - name: check
      image: "$IMAGE"
      command: [python3, /guard/archive_guard.py, check]
      env:
        - { name: ARCHIVE_SITE, value: "$SITE" }
        - { name: ARCHIVE_FILESYSTEM_UUID, value: "$UUID" }
        - { name: ARCHIVE_FOLDERS, value: "$FOLDERS" }
        - { name: ARCHIVE_DRIVE_ROOT, value: /archive/drive }
        - { name: PYTHONDONTWRITEBYTECODE, value: "1" }
      securityContext:
        runAsUser: 0
        runAsGroup: $GID
        runAsNonRoot: false
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities: { drop: [ALL] }
      volumeMounts:
        - { name: script, mountPath: /guard, readOnly: true }
        - { name: drive, mountPath: /archive/drive, readOnly: true }
  volumes:
    - name: script
      configMap: { name: family-storage-guard-script }
    - name: drive
      persistentVolumeClaim: { claimName: family-storage-$SITE-drive, readOnly: true }
EOF
SECONDS=0
until PHASE=$(kube -n "$NS" get pod "$CHECK" -o jsonpath='{.status.phase}') && [[ "$PHASE" =~ ^(Succeeded|Failed)$ ]]; do
  (( SECONDS < TIMEOUT )) || fail "the check pod did not finish in ${TIMEOUT}s"
  sleep 3
done
kube -n "$NS" logs "$CHECK"
kube -n "$NS" delete pod "$CHECK" >/dev/null
[[ "$PHASE" == Succeeded ]] || fail "the drive failed the guard check; inspect it before re-enabling (README)"

step "Re-enabling site $SITE"
kube -n "$NS" patch configmap "$LATCH" --type merge -p "{\"data\":{\"$SITE\":\"enabled\"}}" >/dev/null
kube label node "$NODE" "$LABEL=ready" --overwrite >/dev/null
echo "Done: the site's pods schedule again and their guards re-verify the drive."
