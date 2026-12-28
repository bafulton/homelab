"""Back up directories from a remote host into a family-storage drive.

Each configured path is mirrored with rsync over SSH into a folder of the
drive's service share, mounted at /storage. A run never deletes anything it
stored: files that are gone from the source move to Removed/<date>/, and an
interrupted run keeps everything it copied, with partial transfers parked in
.staging to resume. See charts/collector/README.md.
"""

import datetime
import json
import os
import shutil
import subprocess
import sys
import time

CONFIG = os.environ.get("COLLECTOR_CONFIG", "/config/config.json")
STORAGE = os.environ.get("COLLECTOR_STORAGE", "/storage")
SSH_KEY = os.environ.get("COLLECTOR_SSH_KEY", "/secrets/ssh/privateKey")
SSH_DIR = "/tmp/ssh"
# The collector's own files in the drive: manifests and run status.
CONTROL = ".collector"
# Work in progress. family-storage hides it from people, Syncthing ignores
# it and the snapshot runner strips it, at any depth.
STAGING = ".staging"
# rsync writes each file here before moving it into place, so a run that
# dies mid-file leaves nothing in the mirror. Cleared at the start of a run;
# runs never overlap.
TEMP = os.path.join(STORAGE, STAGING, "rsync-tmp")
# rsync: some source files vanished during the transfer. Normal for a tree
# that is in use; the next run copies whatever replaced them.
VANISHED = 24


def log(event, **fields):
    print(json.dumps({"event": event, **fields}, sort_keys=True), flush=True)


def prepare_ssh():
    """ssh rejects a key that others can read, and Secret volumes are not
    private to the pod user, so copy the key into a private directory."""
    os.makedirs(SSH_DIR, mode=0o700, exist_ok=True)
    key = os.path.join(SSH_DIR, "id")
    shutil.copyfile(SSH_KEY, key)
    os.chmod(key, 0o600)


def rsync(*args):
    """Run rsync over the configured ssh, returning (exit code, stdout)."""
    cmd = ["rsync", "-e", "ssh -F /config/ssh_config", *args]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            errors="surrogateescape")
    if result.stderr:
        sys.stdout.write(result.stderr)
        sys.stdout.flush()
    return result.returncode, result.stdout, result.stderr


def connection_problem(stderr):
    """Name why the source could not be reached: a refused login needs a
    person, anything else clears up on its own."""
    if "Permission denied" in stderr or "Host key verification failed" in stderr:
        return "login refused: check the key on the source and the pinned host key"
    return "source unreachable: retrying next run"


def filter_args(cfg, path):
    args = []
    for pattern in cfg["excludes"] + path.get("exclude", []):
        args += ["--exclude", pattern]
    return args


def source(cfg, path):
    return "remote:" + path["remote"].rstrip("/") + "/"


def list_source(cfg, path):
    """The complete source listing: one entry per file, directory and
    symlink, with its mode, size and time, and a symlink's target. Saved as
    the manifest; its paths decide what is no longer on the source."""
    code, out, err = rsync("--recursive", "--links", "--list-only",
                           *filter_args(cfg, path), source(cfg, path))
    if code == 255:
        raise RuntimeError(connection_problem(err))
    if code not in (0, VANISHED):
        raise RuntimeError(f"listing the source failed (rsync exit {code})")
    return out


def listed_paths(listing):
    """Paths in an rsync --list-only listing. Each line is
    `<mode> <size> <date> <time> <path>`, with ` -> <target>` after a
    symlink's path."""
    paths = set()
    for line in listing.splitlines():
        fields = line.split(None, 4)
        if len(fields) < 5:
            continue
        name = fields[4]
        if fields[0].startswith("l"):
            name = name.split(" -> ", 1)[0]
        if name != ".":
            paths.add(name)
    return paths


def write_atomically(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", errors="surrogateescape") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def local_entries(root):
    """Every path in the mirror, relative to it, except work in progress."""
    found = set()
    for top, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != STAGING]
        rel = os.path.relpath(top, root)
        for name in dirs + files:
            found.add(name if rel == "." else os.path.join(rel, name))
    return found


def move_removed(cfg, path, mirror, present, day):
    """Move whatever is no longer on the source out of the mirror, into
    Removed/<date>/<path>/, keeping its place in the tree. Only the topmost
    removed entry of a subtree moves, which takes its contents along."""
    gone = sorted(local_entries(mirror) - present)
    moved = []
    for rel in gone:
        if any(rel.startswith(p + os.sep) for p in moved):
            continue
        target = os.path.join(STORAGE, cfg["removed"], day, path["local"], rel)
        if os.path.lexists(target):
            target += "." + datetime.datetime.now(datetime.timezone.utc).strftime("%H%M%S")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        os.rename(os.path.join(mirror, rel), target)
        moved.append(rel)
    return moved


def back_up(cfg, path, day):
    name = path["name"]
    mirror = os.path.join(STORAGE, path["local"])
    os.makedirs(mirror, exist_ok=True)

    log("path_start", path=name)
    started = time.monotonic()

    # A source directory that lists empty while its mirror is not is almost
    # always a filesystem that is not mounted. Leave the mirror alone.
    code, out, err = rsync("--list-only", source(cfg, path))
    if code == 255:
        raise RuntimeError(connection_problem(err))
    if code not in (0, VANISHED):
        raise RuntimeError(f"cannot list the source directory (rsync exit {code})")
    if not listed_paths(out) and local_entries(mirror):
        log("source_empty", path=name)
        return False

    # Copy new and changed files. Nothing in the mirror is deleted here, and
    # a transfer that stops part-way leaves its partial file in .staging,
    # where the next run resumes it. Symlinks are not copied (the share
    # cannot hold them); the manifest records them.
    code, out, err = rsync("--recursive", "--times", "--itemize-changes",
                           f"--partial-dir={STAGING}/rsync-partial", f"--temp-dir={TEMP}",
                           *filter_args(cfg, path), source(cfg, path), mirror + "/")
    copied = sum(1 for line in out.splitlines() if line.startswith(">f"))
    if code == 255:
        raise RuntimeError(connection_problem(err))
    if code not in (0, VANISHED):
        log("path_done", path=name, exit=code, copied=copied,
            seconds=round(time.monotonic() - started, 1))
        return False

    # List after copying: a file deleted at the source meanwhile is then
    # missing from the listing and moves to Removed, and one created
    # meanwhile is in the listing but not yet copied, which the next run
    # fixes. Either way nothing in the mirror is lost.
    listing = list_source(cfg, path)
    write_atomically(os.path.join(STORAGE, CONTROL, "manifests", f"{name}.txt"), listing)
    moved = move_removed(cfg, path, mirror, listed_paths(listing), day)

    log("path_done", path=name, exit=code, copied=copied, removed=len(moved),
        seconds=round(time.monotonic() - started, 1))
    return True


def main():
    with open(CONFIG) as f:
        cfg = json.load(f)
    prepare_ssh()
    shutil.rmtree(TEMP, ignore_errors=True)
    os.makedirs(TEMP, exist_ok=True)
    now = datetime.datetime.now(datetime.timezone.utc)
    day = now.strftime("%Y-%m-%d")
    status_path = os.path.join(STORAGE, CONTROL, "status.json")
    try:
        with open(status_path) as f:
            status = json.load(f)
    except (FileNotFoundError, ValueError):
        status = {}

    failed = []
    for path in cfg["paths"]:
        entry = status.setdefault(path["name"], {})
        entry["lastAttempt"] = now.isoformat()
        try:
            ok = back_up(cfg, path, day)
        except Exception as exc:  # one path's failure must not skip the others
            log("path_error", path=path["name"], error=str(exc))
            entry["lastError"] = str(exc)
            ok = False
        if ok:
            entry["lastSuccess"] = now.isoformat()
            entry.pop("lastError", None)
        else:
            failed.append(path["name"])
        write_atomically(status_path, json.dumps(status, indent=2, sort_keys=True) + "\n")
    log("run_done", source=cfg["source"], failed=failed)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
