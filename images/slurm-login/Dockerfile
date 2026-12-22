# The Slurm login node: Slinky's login image plus rsync, without sssd.
#
# Researchers move results with rsync, which needs its binary on both ends of
# the SSH connection, and the Slinky image ships without it.
#
# sssd is for accounts from a directory (LDAP and the like). Here accounts are
# local files that the slurm app's apply-accounts.sh writes, so sssd has no
# configuration, fails at start and leaves FATAL lines in the log. Its
# supervisord program is removed. NSS and PAM still list sss, after the local
# files, which answer first.
#
# Everything else (the entrypoint, sshd, sackd, supervisord) is Slinky's.
#
# The base's Slurm version must match the slurm chart's other images. Renovate
# updates this FROM in the same group as the Slinky charts (renovate.json).
FROM ghcr.io/slinkyproject/login:26.11-ubuntu26.04

RUN apt-get update \
    && apt-get install -y --no-install-recommends rsync \
    && rm -rf /var/lib/apt/lists/* \
    && rsync --version | head -1 \
    && rm /etc/supervisor/conf.d/sssd.conf
