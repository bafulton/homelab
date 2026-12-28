# nextcloud: the official Nextcloud image plus the PHP smbclient extension,
# which its SMB external storage needs to read the family-storage drives
# (kubernetes/apps/nextcloud). Without it Nextcloud falls back to the smbclient
# binary, which the image also lacks and which fails downloads over ~512 MB.
# Baking it in keeps every start independent of PECL and Debian's mirrors
# (images/README.md).

# renovate: datasource=docker depName=nextcloud
FROM nextcloud:35.0.4-apache

# PECL's newest release, which it marks stable despite the name. It builds
# against the base's PHP 8.5. Not tracked by Renovate: check
# https://pecl.php.net/package/smbclient when bumping the base.
ARG SMBCLIENT_VERSION=1.2.0dev

# Build against libsmbclient's headers, then keep only its runtime library.
RUN set -eux; \
    savedAptMark="$(apt-mark showmanual)"; \
    apt-get update; \
    apt-get install -y --no-install-recommends libsmbclient-dev; \
    pecl install "channel://pecl.php.net/smbclient-${SMBCLIENT_VERSION}"; \
    docker-php-ext-enable smbclient; \
    rm -rf /tmp/pear; \
    apt-mark auto '.*' > /dev/null; \
    apt-mark manual $savedAptMark; \
    ldd "$(php -r 'echo ini_get("extension_dir");')/smbclient.so" \
      | awk '/=>/ { print $3 }' | xargs -r realpath | xargs -r dpkg-query --search \
      | cut -d: -f1 | sort -u | xargs -r apt-mark manual; \
    apt-get purge -y --auto-remove -o APT::AutoRemove::RecommendsImportant=false; \
    apt-get dist-clean

# user_oidc signs people in through Pocket ID. It ships outside Nextcloud's
# own tree, at /usr/src/user_oidc: the chart copies it into custom_apps on
# every start, so a new image updates the app without waiting for a
# Nextcloud release, and no pod fetches from the app store. A Renovate bump
# fails the checksum until USER_OIDC_SHA256 is updated with it.
# renovate: datasource=github-releases depName=nextcloud-releases/user_oidc
ARG USER_OIDC_VERSION=8.13.0
ARG USER_OIDC_SHA256=6f13fa0477144a6812d8648626c64cee91807d1d0b60ca41424543086b9e2775
RUN set -eux; \
    curl -fsSL -o /tmp/user_oidc.tar.gz \
      "https://github.com/nextcloud-releases/user_oidc/releases/download/v${USER_OIDC_VERSION}/user_oidc-v${USER_OIDC_VERSION}.tar.gz"; \
    echo "${USER_OIDC_SHA256}  /tmp/user_oidc.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/user_oidc.tar.gz -C /usr/src; \
    rm /tmp/user_oidc.tar.gz; \
    chown -R root:root /usr/src/user_oidc; \
    grep -q "<version>${USER_OIDC_VERSION}</version>" /usr/src/user_oidc/appinfo/info.xml

# Fail the build rather than the cluster if the extension does not load.
RUN php -m | grep -qx smbclient
