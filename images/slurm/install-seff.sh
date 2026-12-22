#!/bin/sh
set -eu
# The version bot pins the archive checksum for the exact Slurm package.
installed=$(dpkg-query -W -f='${Version}' slurm-smd)
tag=slurm-$(echo "$installed" | tr . -)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
curl -fsSL --connect-timeout 10 --max-time 90 --retry 3 "https://codeload.github.com/SchedMD/slurm/tar.gz/refs/tags/$tag" -o "$tag.tgz"
sha256sum -c /tmp/seff.sha256
python3 -m tarfile -e "$tag.tgz" .
cd "slurm-$tag"
./configure --quiet --disable-slurmrestd --without-munge --prefix=/usr --libdir="/usr/lib/$(gcc -print-multiarch)"
for module in libslurm libslurmdb; do
    (
        cd "contribs/perlapi/$module/perl"
        perl Makefile.PL
        make
        make install
    )
done
install -m 755 contribs/seff/seff /usr/local/bin/seff
# MakeMaker put the bindings in Perl's standard site directory.
sed -i '/^use lib .*FindBin/d' /usr/local/bin/seff
