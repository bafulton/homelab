# collector: backup collectors for family-storage (charts/collector). rsync
# copies from a source over the system OpenSSH client; git and olcli (which
# brings its git remote helper) back up Overleaf projects. python3 runs the
# chart's runner script, which the chart mounts from a ConfigMap. rclone
# reads Google Drive for google-drive-backup and google-takeout-backup.
# renovate: datasource=docker depName=alpine
FROM alpine:3.25

# renovate: datasource=npm depName=@aloth/olcli
ARG OLCLI_VERSION=1.4.0

RUN apk add --no-cache \
      git \
      nodejs \
      openssh-client-default \
      python3 \
      rclone \
      rsync \
 && apk add --no-cache --virtual .install npm \
 && npm install --global --no-fund --no-audit "@aloth/olcli@${OLCLI_VERSION}" \
 && npm cache clean --force \
 && apk del .install

# Fail the build rather than the cluster if a tool is missing.
RUN rsync --version | head -1 && ssh -V && python3 --version && git --version \
 && olcli --version && command -v git-remote-overleaf && rclone version | head -1

ENTRYPOINT ["python3", "-u"]
