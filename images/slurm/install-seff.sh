#!/bin/sh
set -eu
version=26.05.6
sha256=a36aa250f506989bb13abec1279026f16af3a423d376453790df4ca7efc42bee
installed=$(dpkg-query -W -f='${Version}' slurm-smd)
[ "${installed%.*}" = "${version%.*}" ] || {
    echo "Update seff source for Slurm $installed" >&2
    exit 1
}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
tag=slurm-$(echo "$version" | tr . -)-1
curl -fsSL --connect-timeout 10 --max-time 90 --retry 3 "https://codeload.github.com/SchedMD/slurm/tar.gz/refs/tags/$tag" -o source.tgz
echo "$sha256  source.tgz" | sha256sum -c -
python3 -m tarfile -e source.tgz .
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
