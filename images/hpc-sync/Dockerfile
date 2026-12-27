# hpc-sync: two-way synchronization between an HPC cluster's working files
# and a family-storage drive (charts/hpc-sync). rclone bisync does the sync
# over SFTP through the system OpenSSH client, so one multiplexed SSH
# connection carries a whole run. python3 runs the chart's runner script,
# which the chart mounts from a ConfigMap.
#
# rclone's own image is Alpine with a release build of rclone on it. The
# version here is the one the chart's safety behavior was verified against;
# rerun the README's failure checks before deploying a new one.
# renovate: datasource=docker depName=rclone/rclone
FROM rclone/rclone:1.76.1

RUN apk add --no-cache \
      openssh-client-default \
      python3

# Fail the build rather than the cluster if a tool is missing.
RUN rclone version && ssh -V && python3 --version

ENTRYPOINT ["python3", "-u"]
