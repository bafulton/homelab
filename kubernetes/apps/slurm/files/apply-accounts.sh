#!/bin/sh
# Applies the slurm-accounts Secret (mounted at /etc/slurm-accounts) to the
# login pod: researcher entries in /etc/passwd and /etc/group, starter keys in
# /etc/ssh/homelab-authorized-keys, and a home directory for each account.
#
# The Secret, written by the slurm-accounts OpenTofu workspace, holds:
#   passwd                 name:x:UID:2000:name:/home/name:SHELL, one per
#                          researcher; disabled ones get /usr/sbin/nologin
#   group                  role-researchers:x:2000:<everyone>
#                          slurm-login:x:1999:<active researchers>
#   authorized_keys.<name> the starter key(s) for an active researcher
#
# Only lines of exactly that shape are applied, so nothing in the Secret can
# change a system account. Without the Secret, or with a file missing, the
# accounts already applied stay as they are.
set -eu

src=/etc/slurm-accounts
keys=/etc/ssh/homelab-authorized-keys
name_re='[a-z_][a-z0-9_-]{0,31}'

# The image's own entries, saved on the first run of this container.
[ -f /etc/passwd.image ] || cp -p /etc/passwd /etc/passwd.image
[ -f /etc/group.image ] || cp -p /etc/group /etc/group.image

[ -f "$src/passwd" ] && [ -f "$src/group" ] || exit 0

# Writes stdin to $1 only when it differs, by rename so readers never see a
# partial file.
replace() {
  tmp="$(mktemp "$1.XXXXXX")"
  cat >"$tmp"
  chmod "$2" "$tmp"
  if cmp -s "$tmp" "$1"; then rm -f "$tmp"; else mv -f "$tmp" "$1"; fi
}

# The name check is spelled out for awk, which may be mawk (no {m,n}).
passwd="$(awk -F: '
  NF == 7 && length($1) <= 32 && $1 ~ /^[a-z_][a-z0-9_-]*$/ && $2 == "x" &&
  $3 ~ /^[0-9]+$/ && $3 >= 2001 && $3 <= 2999 &&
  $4 == "2000" && $5 == $1 && $6 == "/home/" $1 &&
  ($7 == "/bin/bash" || $7 == "/usr/sbin/nologin") { print }
' "$src/passwd")"
group="$(grep -E "^(role-researchers:x:2000|slurm-login:x:1999):(${name_re}(,${name_re})*)?\$" "$src/group" || true)"

{ cat /etc/passwd.image; [ -z "$passwd" ] || printf '%s\n' "$passwd"; } | replace /etc/passwd 644
{ cat /etc/group.image; [ -z "$group" ] || printf '%s\n' "$group"; } | replace /etc/group 644

# Starter keys for active researchers only; anyone else's file is removed.
active="$(printf '%s\n' "$group" | awk -F: '$1 == "slurm-login" { gsub(",", " ", $4); print $4 }')"
for file in "$keys"/*; do
  [ -e "$file" ] || continue
  case " $active " in *" ${file##*/} "*) ;; *) rm -f "$file" ;; esac
done
for name in $active; do
  if [ -f "$src/authorized_keys.$name" ]; then
    replace "$keys/$name" 644 <"$src/authorized_keys.$name"
  else
    rm -f "$keys/$name"
  fi
done

# A home directory for each account, created once and never changed after,
# so a researcher's own files and keys are left alone.
printf '%s\n' "$passwd" | while IFS=: read -r name _ uid gid _ home _; do
  [ -n "$name" ] && [ ! -e "$home" ] || continue
  mkdir -m 700 "$home"
  mkdir -m 700 "$home/.ssh"
  chown -R "$uid:$gid" "$home"
  echo "homelab-accounts: created $home"
done
