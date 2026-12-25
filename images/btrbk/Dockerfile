# btrbk: the research archive's snapshot runner. btrbk plans snapshot
# retention, btrfs-progs creates, deletes and scrubs, and python3 runs the
# chart's runner script (kubernetes/apps/research-archive/files/), which the
# chart mounts from a ConfigMap. Baking the tools in keeps the runner
# independent of Alpine's CDN at pod start (images/README.md), which matters
# most during a partition from home, when snapshots must keep running.

# renovate: datasource=docker depName=alpine
FROM alpine:3.25

# coreutils: btrbk calls GNU `readlink -e`, which BusyBox lacks.
RUN apk add --no-cache \
      btrbk \
      btrfs-progs \
      coreutils \
      python3

# btrfs-progs keeps scrub progress in /var/lib/btrfs, which is fixed at build
# time. The runner keeps it on the drive it scrubs, so an interrupted scrub
# resumes after a restart and the root filesystem stays read-only.
RUN rm -rf /var/lib/btrfs \
    && ln -s /archive/drive/maintenance/btrfs /var/lib/btrfs

# Fail the build rather than the cluster if a tool is missing.
RUN btrbk --version && btrfs --version && python3 --version \
    && readlink -e / >/dev/null

ENTRYPOINT ["python3", "-u"]
