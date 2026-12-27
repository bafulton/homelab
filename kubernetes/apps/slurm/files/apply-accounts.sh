#!/bin/sh
# Applies the slurm-accounts Secret (mounted at /etc/slurm-accounts) to the
# login pod: researcher entries in /etc/passwd, /etc/group and /etc/shadow,
# starter keys in /etc/ssh/homelab-authorized-keys, and a home directory for
# each account.
#
# With ACCOUNTS_NSS_DIR set, as in the controller's accounts sidecar, it writes
# only passwd and group, this container's image entries plus the researchers,
# into that directory, and stops. slurmctld mounts them as its /etc/passwd and
# /etc/group so it can resolve a job's user (see values.yaml).
#
# The Secret, written by the slurm-accounts OpenTofu workspace, holds:
#   passwd                 name:x:UID:2000:name:/home/name:SHELL, one per
#                          researcher; disabled ones get /usr/sbin/nologin
#   group                  role-researchers:x:2000:<everyone>
#                          slurm-login:x:1999:<active researchers>
#   authorized_keys.<name> the starter key(s) for an active researcher
#
# Only lines of exactly that shape are applied, and never one whose name or ID
# the image already uses, so nothing in the Secret can change, or log in as, a
# system account. Without the Secret, or with a file missing, the accounts
# already applied stay as they are.
set -eu

src=/etc/slurm-accounts
keys=/etc/ssh/homelab-authorized-keys
nss_dir="${ACCOUNTS_NSS_DIR:-}"

if [ -n "$nss_dir" ]; then
  # This container's own files are the image's: nothing here changes them.
  base_passwd=/etc/passwd
  base_group=/etc/group
else
  # The image's own entries, saved on the first run of this container.
  [ -f /etc/passwd.image ] || cp -p /etc/passwd /etc/passwd.image
  [ -f /etc/group.image ] || cp -p /etc/group /etc/group.image
  [ -f /etc/shadow.image ] || cp -p /etc/shadow /etc/shadow.image
  base_passwd=/etc/passwd.image
  base_group=/etc/group.image
fi

# Writes stdin to $1 in place, only when it differs. slurmctld mounts each
# file on its own, and a single-file mount keeps the file it started with, so
# a rename would never reach it.
write_in_place() {
  tmp="$(mktemp "$nss_dir/.new.XXXXXX")"
  cat >"$tmp"
  cmp -s "$tmp" "$1" || cat "$tmp" >"$1"
  rm -f "$tmp"
}

if [ ! -f "$src/passwd" ] || [ ! -f "$src/group" ]; then
  # Without the Secret: the controller still needs the image's entries.
  if [ -n "$nss_dir" ]; then
    write_in_place "$nss_dir/passwd" <"$base_passwd"
    write_in_place "$nss_dir/group" <"$base_group"
  fi
  exit 0
fi

# Writes stdin to $1 with mode $2 (and group $3, if given) only when it
# differs, by rename so readers never see a partial file.
replace() {
  tmp="$(mktemp "$1.XXXXXX")"
  cat >"$tmp"
  chmod "$2" "$tmp"
  [ -z "${3:-}" ] || chgrp "$3" "$tmp"
  if cmp -s "$tmp" "$1"; then rm -f "$tmp"; else mv -f "$tmp" "$1"; fi
}

# A researcher whose name or UID the image already has (slurm, say) is
# skipped: sshd and NSS would resolve the name to the image's account, so the
# group membership and starter key would reach it. The name check is spelled
# out for awk, which may be mawk (no {m,n}).
passwd="$(awk -F: '
  FNR == NR { taken_name[$1] = 1; taken_uid[$3] = 1; next }
  NF == 7 && length($1) <= 32 && $1 ~ /^[a-z_][a-z0-9_-]*$/ && $2 == "x" &&
  $3 ~ /^[0-9]+$/ && $3 >= 2001 && $3 <= 2999 &&
  $4 == "2000" && $5 == $1 && $6 == "/home/" $1 &&
  ($7 == "/bin/bash" || $7 == "/usr/sbin/nologin") {
    if ($1 in taken_name || $3 in taken_uid || $1 in seen_name || $3 in seen_uid) {
      print "homelab-accounts: skipped " $1 ": name or UID already in use" > "/dev/stderr"
      next
    }
    seen_name[$1] = 1; seen_uid[$3] = 1
    print
  }
' "$base_passwd" "$src/passwd")"
users=" $(printf '%s\n' "$passwd" | cut -d: -f1 | tr '\n' ' ') "

# The two researcher groups, unless the image already has the name or GID,
# with members limited to the accounts above.
group="$(awk -F: -v users="$users" '
  FNR == NR { taken_name[$1] = 1; taken_gid[$3] = 1; next }
  NF == 4 && $2 == "x" && !($1 in seen) &&
  (($1 == "role-researchers" && $3 == "2000") || ($1 == "slurm-login" && $3 == "1999")) {
    seen[$1] = 1
    if ($1 in taken_name || $3 in taken_gid) {
      print "homelab-accounts: skipped group " $1 ": name or GID already in use" > "/dev/stderr"
      next
    }
    n = split($4, member, ","); members = ""
    for (i = 1; i <= n; i++)
      if (index(users, " " member[i] " ")) members = members (members == "" ? "" : ",") member[i]
    print $1 ":x:" $3 ":" members
  }
' "$base_group" "$src/group")"

if [ -n "$nss_dir" ]; then
  { cat "$base_passwd"; [ -z "$passwd" ] || printf '%s\n' "$passwd"; } | write_in_place "$nss_dir/passwd"
  { cat "$base_group"; [ -z "$group" ] || printf '%s\n' "$group"; } | write_in_place "$nss_dir/group"
  exit 0
fi

{ cat "$base_passwd"; [ -z "$passwd" ] || printf '%s\n' "$passwd"; } | replace /etc/passwd 644
{ cat "$base_group"; [ -z "$group" ] || printf '%s\n' "$group"; } | replace /etc/group 644

# A shadow entry for each account: "*" is no password, without locking the
# account. pam_unix's account check fails for a user whose passwd entry
# points at shadow ("x") but who has no shadow entry, and refuses the login.
shadow="$(printf '%s\n' "$passwd" | awk -F: '$1 != "" { print $1 ":*:::::::" }')"
{ cat /etc/shadow.image; [ -z "$shadow" ] || printf '%s\n' "$shadow"; } | replace /etc/shadow 640 shadow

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

# Researchers' default umask is 002 (pam_umask reads login.defs for every
# SSH session, scp and sftp included, and jobs inherit it from submission),
# so what they write to /research/results stays group-writable. Their homes
# are 700, so nothing there becomes visible.
grep -q '^UMASK[[:space:]]' /etc/login.defs || printf 'UMASK\t\t002\n' >>/etc/login.defs

# A home directory for each account, created once and never changed after,
# so a researcher's own files and keys are left alone. It starts from the
# image's /etc/skel, whose .profile loads .bashrc for SSH login shells.
printf '%s\n' "$passwd" | while IFS=: read -r name _ uid gid _ home _; do
  [ -n "$name" ] && [ ! -e "$home" ] || continue
  mkdir -m 700 "$home"
  cp -R /etc/skel/. "$home/"
  mkdir -p -m 700 "$home/.ssh"
  chown -R "$uid:$gid" "$home"
  echo "homelab-accounts: created $home"
done
