# samba: the research archive's file server. The chart supplies smb.conf,
# the account files and the startup script (kubernetes/apps/research-archive/),
# so this image only has to carry Samba with the macOS (fruit) and stream
# modules. Baking them in keeps a site serving during a partition from home,
# when nothing can be fetched at start (images/README.md).

# renovate: datasource=docker depName=alpine
FROM alpine:3.25

# samba carries smbd and the VFS modules (fruit, streams_xattr, catia);
# samba-common-tools carries smbpasswd and pdbedit.
RUN apk add --no-cache \
      samba \
      samba-common-tools

# Fail the build rather than the cluster if a module or tool is missing.
RUN smbd --version \
    && command -v smbpasswd pdbedit testparm >/dev/null \
    && for m in fruit streams_xattr catia; do \
         test -f "/usr/lib/samba/vfs/$m.so" || { echo "missing VFS module $m" >&2; exit 1; }; \
       done
