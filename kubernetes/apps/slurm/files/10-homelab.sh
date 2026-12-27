#!/bin/sh
# Runs in the login container before sshd starts (the image's entrypoint.d).
set -eu

# SSH host keys: generated once, then reused, so clients never see the host
# key change. The volume is backed up with slurm-state.
keys=/etc/ssh/homelab-host-keys
for type in ed25519 rsa; do
  if [ ! -s "$keys/ssh_host_${type}_key" ]; then
    rm -f "$keys/ssh_host_${type}_key" "$keys/ssh_host_${type}_key.pub"
    ssh-keygen -q -t "$type" -N '' -C "anticommute.fultonhuffman.com" -f "$keys/ssh_host_${type}_key"
  fi
done
chmod 600 "$keys"/ssh_host_*_key

# The shared directories on the research volume. results/ is writable by
# every researcher; the setgid bit keeps new files in role-researchers.
mkdir -p /home /research/results
chown 0:0 /home
chmod 755 /home
chown 0:2000 /research/results
chmod 2775 /research/results

mkdir -p /etc/ssh/homelab-authorized-keys
chmod 755 /etc/ssh/homelab-authorized-keys

# Accounts before sshd accepts its first connection.
/opt/homelab/apply-accounts.sh

# interact and the login notice run from the ConfigMap's directory mount, so
# updates to them reach the running pod without a restart.
ln -sfn /opt/homelab/interact /usr/local/bin/interact
ln -sfn /opt/homelab/login-notice.sh /etc/profile.d/homelab-login-notice.sh
