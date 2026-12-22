# The Slurm login node: Slinky's login image plus rsync.
#
# Researchers move results with rsync, which needs its binary on both ends of
# the SSH connection, and the Slinky image ships without it. Nothing else
# changes: the entrypoint, sshd, sackd and supervisord are Slinky's.
#
# The base's Slurm version must match the slurm chart's other images. Renovate
# updates this FROM in the same group as the Slinky charts (renovate.json).
FROM ghcr.io/slinkyproject/login:26.05-ubuntu26.04

RUN apt-get update \
    && apt-get install -y --no-install-recommends rsync \
    && rm -rf /var/lib/apt/lists/* \
    && rsync --version | head -1
