# collector: backup collectors for family-storage (charts/collector). rsync
# copies from a source over the system OpenSSH client, and python3 runs the
# chart's runner script, which the chart mounts from a ConfigMap.
# renovate: datasource=docker depName=alpine
FROM alpine:3.25

RUN apk add --no-cache \
      openssh-client-default \
      python3 \
      rsync

# Fail the build rather than the cluster if a tool is missing.
RUN rsync --version | head -1 && ssh -V && python3 --version

ENTRYPOINT ["python3", "-u"]
