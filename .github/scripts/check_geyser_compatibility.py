"""Check that the gateway's Geyser speaks a Java version stable Paper runs.

Geyser connects Bedrock players to the servers as a Java client of exactly
one version, and the Minecraft servers run stable Paper (`latest-paper`).
A Geyser newer than stable Paper is refused by every server, so this fails
a pull request that moves the gateway to one, which holds Renovate's
automerge until Paper catches up.
"""

import io
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
import zipfile

VALUES = "kubernetes/apps/minecraft-gateway/values.yaml"
IMAGE = "images/geyser-standalone"


def fetch(url: str) -> str:
    with urlopen(url, timeout=20) as response:
        return response.read().decode()


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def image_tag(values: str) -> str:
    match = re.search(r"repository: ghcr\.io/bafulton/geyser-standalone\n(?:\s*#.*\n)*\s*tag: \"([^\"]+)\"", values)
    if not match:
        raise ValueError(f"{VALUES}: no geyser-standalone image tag")
    return match.group(1)


def geyser_release(tag: str) -> str:
    """The Geyser build in image `tag`: the Dockerfile as of the commit that set VERSION to it."""
    for commit in git("log", "--format=%H", "--", f"{IMAGE}/VERSION").split():
        if git("show", f"{commit}:{IMAGE}/VERSION").strip() == tag:
            dockerfile = git("show", f"{commit}:{IMAGE}/Dockerfile")
            release = re.search(r"^ARG GEYSER_RELEASE=(\S+)$", dockerfile, re.M)
            if not release:
                raise ValueError(f"{IMAGE}/Dockerfile at {commit[:10]}: no GEYSER_RELEASE")
            return release.group(1)
    raise ValueError(f"no commit sets {IMAGE}/VERSION to {tag}")


def geyser_java(release: str) -> str:
    """The Java version a Geyser build speaks, read from the protocol codec in its jar."""
    version, build = release.rsplit("-", 1)
    url = f"https://download.geysermc.org/v2/projects/geyser/versions/{version}/builds/{build}/downloads/standalone"
    with urlopen(url, timeout=120) as response:
        jar = zipfile.ZipFile(io.BytesIO(response.read()))
    codec = jar.read("org/geysermc/mcprotocollib/protocol/codec/MinecraftCodec.class")
    # Class-file UTF-8 constants: tag 1, a two-byte length, then the text.
    found = {
        match.group(2).decode()
        for match in re.finditer(rb"\x01\x00([\x03-\x08])(\d+\.\d+(?:\.\d+)?)", codec)
        if match.group(1)[0] == len(match.group(2))
    }
    if len(found) != 1:
        raise ValueError(f"Geyser {release}: expected one Java version in its codec, found {sorted(found)}")
    return found.pop()


def paper_stable() -> str:
    """The newest Minecraft version with a stable Paper build, which `latest-paper` installs."""
    project = json.loads(fetch("https://fill.papermc.io/v3/projects/paper"))
    for versions in project["versions"].values():
        for version in versions:
            builds = json.loads(fetch(f"https://fill.papermc.io/v3/projects/paper/versions/{version}/builds"))
            if any(build["channel"] == "STABLE" for build in builds):
                return version
    raise ValueError("no Paper version has a stable build")


def parse(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def check(base: str) -> None:
    tag = image_tag(Path(VALUES).read_text())
    if tag == image_tag(git("show", f"{base}:{VALUES}")):
        print(f"Geyser image {tag} is unchanged")
        return
    release = geyser_release(tag)
    java, paper = geyser_java(release), paper_stable()
    if parse(java) > parse(paper):
        raise ValueError(
            f"Geyser {release} (image {tag}) speaks Java {java}, but stable Paper is {paper}: "
            "the servers would refuse Bedrock players. This passes once Paper has a stable build for it"
        )
    print(f"Geyser {release} (image {tag}) speaks Java {java}; stable Paper is {paper}")


if __name__ == "__main__":
    try:
        check(sys.argv[1])
    except (ValueError, KeyError, HTTPError, URLError, TimeoutError, subprocess.CalledProcessError) as error:
        print(f"::error::Geyser compatibility could not be confirmed: {error}", file=sys.stderr)
        sys.exit(1)
