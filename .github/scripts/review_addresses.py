"""Annotate new address literals on changed lines without blocking intentional allocations."""
from collections import Counter
from ipaddress import ip_interface
import re
import subprocess
import sys

TOKEN = re.compile(
    r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)(?:/\d+)?"
    r"|(?<![\w:])(?:[\da-f]{0,4}:){2,}[\da-f]{0,4}(?![\w:])(?:/\d+)?", re.I)


def addresses(line):
    for match in TOKEN.finditer(line):
        raw = match.group()
        # Python reverse slices such as items[::-1] are not IPv6 hosts.
        if raw == "::" and line[match.end():].startswith("-"):
            continue
        try:
            ip_interface(raw)
        except ValueError:
            continue
        yield raw


def additions(diff):
    # Cancel unchanged literals within a hunk (e.g. a comment or indentation edit).
    removed = Counter()
    line_no = 0
    for line in diff.splitlines():
        if line.startswith("@@ "):
            line_no = int(line.split()[2][1:].split(",")[0])
            removed.clear()
        elif line_no and line.startswith("-"):
            removed.update(addresses(line[1:]))
        elif line_no and line.startswith("+"):
            for value in addresses(line[1:]):
                if removed[value]:
                    removed[value] -= 1
                else:
                    yield line_no, value
            line_no += 1


def review(base):
    args = ["git", "diff", "--no-ext-diff", "--no-textconv", "--diff-filter=ACMR"]
    paths = subprocess.check_output([*args, "--name-only", "-z", base, "HEAD"]).decode()
    for path in paths.split("\0"):
        if not path:
            continue
        diff = subprocess.check_output([*args, "-U0", base, "HEAD", "--", path]).decode(errors="replace")
        escaped = (path.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
                   .replace(":", "%3A").replace(",", "%2C"))
        found = list(additions(diff))
        if not found:
            continue
        # Keep fixtures visible without crowding out runtime annotations.
        if re.search(r"(^|/)(tests?/|fixtures/|test_[^/]+$|[^/]+_test\.)", path):
            literals = ", ".join(sorted({v for _, v in found}))
            print(f"::notice file={escaped},line={found[0][0]}::Review test addresses {literals}")
            continue
        for number, value in found:
            print(f"::warning file={escaped},line={number}::Review {value}. Prefer discovery for clients "
                  "or explain why this address is intentional (AGENTS.md).")


if __name__ == "__main__":
    review(sys.argv[1])
