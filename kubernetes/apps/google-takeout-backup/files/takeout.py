"""Unpack one Google account's Takeout exports into a family-storage drive.

Takeout delivers each scheduled export to the account's Drive, in the
Takeout folder, as numbered .tgz parts. Once every part of an export has
settled, each part streams from Drive through rclone into staging on the
drive's service share, mounted at /storage. Only files whose contents
changed are kept there. Once every part is in, the export replaces the
previous one in Takeout/: changed files move into place and files it no
longer has are deleted. Its parts are then deleted from Drive. A failed run
leaves Takeout/ as it was, and the next run resumes where it stopped,
skipping the files already staged. See
kubernetes/apps/google-takeout-backup/README.md.
"""

import csv
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import zlib

CONFIG = os.environ.get("COLLECTOR_CONFIG", "/config/config.json")
STORAGE = os.environ.get("COLLECTOR_STORAGE", "/storage")
CREDENTIALS = os.environ.get("COLLECTOR_CREDENTIALS", "/secrets/google")
RCLONE_CONFIG = os.environ.get("COLLECTOR_RCLONE_CONFIG", "/tmp/rclone.conf")
# The collector's own files in the drive: run status, the manifest of every
# file it stored, and the export in progress.
CONTROL = ".collector"
# Work in progress. family-storage hides it from people, Syncthing ignores
# it and the snapshot runner strips it, at any depth.
STAGING = ".staging"
STAGED = os.path.join(STORAGE, STAGING, "takeout")
INDEX = "Exports.csv"
# Every path in an export starts with this folder.
ROOT = "Takeout"
# takeout-20261228T153012Z-001.tgz, or, for an export Takeout splits into
# batches, takeout-20261228T153012Z-3-001.tgz. Every file with the same time
# belongs to one export.
PART = re.compile(r"^(?P<export>takeout-(?P<time>\d{8}T\d{6}Z))(?:-(?P<batch>\d+))?-(?P<part>\d{3})\.(?P<ext>tgz|zip)$")
CHUNK = 1 << 20
# Takeout can file one request under several times a few seconds apart, such
# as archive_browser.html alone and then the rest. Exports this close to the
# previous one are unpacked together, under the newest one's name. Scheduled
# exports are weeks apart.
REQUEST_WINDOW = datetime.timedelta(hours=1)
# How often a part being unpacked records how far it has got, so a run
# stopped inside one resumes there rather than at its start.
CHECKPOINT_SECONDS = 300


def log(event, **fields):
    print(json.dumps({"event": event, **fields}, sort_keys=True), flush=True)


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def write_atomically(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def save_json(path, value):
    write_atomically(path, json.dumps(value, indent=2, sort_keys=True) + "\n")


def control(name):
    return os.path.join(STORAGE, CONTROL, name)


def secret(name):
    try:
        with open(os.path.join(CREDENTIALS, name)) as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""


class Refused(Exception):
    """Google refused the token: no part can be read or removed with it."""


def write_rclone_config(cfg):
    values = {name: secret(name) for name in ("clientId", "clientSecret", "token")}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise Refused(f"missing credentials: {', '.join(missing)}")
    with open(RCLONE_CONFIG, "w") as f:
        f.write("[google]\n"
                "type = drive\n"
                f"client_id = {values['clientId']}\n"
                f"client_secret = {values['clientSecret']}\n"
                f"scope = {cfg['scope']}\n"
                f"token = {values['token']}\n"
                # Parts are deleted outright: trashed ones would count
                # against the account's storage for another 30 days.
                "use_trash = false\n")
    os.chmod(RCLONE_CONFIG, 0o600)


def rclone_args(*args):
    return ["rclone", *args, "--config", RCLONE_CONFIG]


def explain(stderr, what):
    if "invalid_grant" in stderr or "Token has been expired or revoked" in stderr:
        raise Refused("the token was refused: authorize the account again (README, Credentials)")
    if "insufficientPermissions" in stderr or "ACCESS_TOKEN_SCOPE_INSUFFICIENT" in stderr:
        raise Refused("the token cannot change Drive: authorize again with the drive scope")
    lines = [line for line in stderr.strip().splitlines() if line.strip()]
    return RuntimeError(f"{what}: {lines[-1][:300] if lines else 'rclone failed'}")


def list_parts(cfg):
    """The Takeout folder's files, by request: {export: {part number: entry}},
    each part numbered (time, batch, part). A missing folder is an empty
    listing."""
    result = subprocess.run(rclone_args("lsjson", f"google:{cfg['folder']}", "--files-only"),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=600)
    if result.returncode != 0:
        if "directory not found" in result.stderr:
            return {}, []
        raise explain(result.stderr, "listing the Takeout folder failed")
    exports, other = {}, []
    for entry in json.loads(result.stdout):
        match = PART.match(entry["Name"])
        if not match:
            other.append(entry["Name"])
            continue
        entry["ext"] = match["ext"]
        # Numbered by export time, batch (0 when unbatched) and part.
        number = (match["time"], int(match["batch"] or 0), int(match["part"]))
        exports.setdefault(match["export"], {})[number] = entry
    return requests(exports), other


def requests(exports):
    """Merge exports within REQUEST_WINDOW of the previous one into one
    request, named for its newest export."""
    merged, members, last = {}, {}, None
    for export in sorted(exports, key=exported_at):
        if last is not None and exported_at(export) - exported_at(last) > REQUEST_WINDOW:
            merged[last], members = members, {}
        members.update(exports[export])
        last = export
    if last is not None:
        merged[last] = members
    return merged


def modtime(entry):
    # Drive gives milliseconds; other backends give nanoseconds, which
    # fromisoformat does not take.
    text = re.sub(r"(\.\d{6})\d+", r"\1", entry["ModTime"].replace("Z", "+00:00"))
    return datetime.datetime.fromisoformat(text)


def settled(cfg, export, parts, pending, started):
    """A request is complete once each of its exports has batches numbered
    1..m and each batch's parts 1..n, none changed for settleHours, and the
    previous run saw the same parts."""
    times = {}
    for time, batch, part in parts:
        times.setdefault(time, {}).setdefault(batch, []).append(part)
    for time, batches in sorted(times.items()):
        numbers = sorted(batches)
        if numbers != [0] and numbers != list(range(1, len(numbers) + 1)):
            return False, f"{time}: batches {numbers} are not numbered 1..{len(numbers)}"
        for batch, found in sorted(batches.items()):
            found.sort()
            if found != list(range(1, len(found) + 1)):
                return False, f"{time}: batch {batch} parts {found} are not numbered 1..{len(found)}"
    newest = max(modtime(entry) for entry in parts.values())
    if started - newest < datetime.timedelta(hours=cfg["settleHours"]):
        return False, "parts still arriving"
    current = {entry["Name"]: entry["Size"] for entry in parts.values()}
    if pending.get(export) != current:
        return False, "waiting for a second listing with the same parts"
    return True, None


class Counted(io.RawIOBase):
    """Counts the bytes read from rclone's stdout, so a part that ends early
    is caught even if its gzip and tar framing happened to line up."""

    def __init__(self, stream):
        self.stream = stream
        self.count = 0

    def readable(self):
        return True

    def readinto(self, buffer):
        data = self.stream.read(len(buffer))
        self.count += len(data)
        buffer[:len(data)] = data
        return len(data)


def member_path(name):
    """The member's path below the share root, or None to skip it. Only
    relative paths under Takeout/ are written."""
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or parts[0] != ROOT or ".." in parts or name.startswith("/"):
        return None
    return "/".join(parts)


def store(tar, member, path, manifest, staged):
    """Stage one file unless the drive already holds the same contents.
    Returns whether it was staged."""
    source = tar.extractfile(member)
    digest = hashlib.sha256()
    tmp = os.path.join(STAGED, "file.tmp")
    with open(tmp, "wb") as out:
        while True:
            chunk = source.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            out.write(chunk)
    entry = {"size": member.size, "sha256": digest.hexdigest()}
    dest = os.path.join(STAGED, "files", path)
    previous = manifest.get(path)
    if previous == entry and os.path.isfile(os.path.join(STORAGE, path)):
        os.remove(tmp)
        if staged.pop(path, None) is not None:
            os.remove(dest)
        return False
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    os.utime(tmp, (member.mtime, member.mtime))
    os.replace(tmp, dest)
    staged[path] = entry
    return True


def apply_part(cfg, export, entry, manifest, progress):
    """Stream one part from Drive into staging. A part a stopped run was
    unpacking is read again from its start, skipping the members that run
    had already staged."""
    os.makedirs(STAGED, exist_ok=True)
    proc = subprocess.Popen(rclone_args("cat", f"google:{cfg['folder']}/{entry['Name']}"),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    counted = Counted(proc.stdout)
    written = unchanged = 0
    seen = set(progress["seen"])
    staged = dict(progress["staged"])
    resumed = progress.get("part", {})
    skip = resumed.get("members", 0) if resumed.get("name") == entry["Name"] else 0
    if skip:
        written, unchanged = resumed["written"], resumed["unchanged"]
        log("part_resume", export=export, part=entry["Name"], members=skip)
    members = 0
    checkpoint = time.monotonic()
    damaged = None
    try:
        with tarfile.open(fileobj=io.BufferedReader(counted, CHUNK), mode="r|gz") as tar:
            for member in tar:
                members += 1
                if members <= skip:
                    continue
                path = member_path(member.name)
                if path is None or not (member.isfile() or member.isdir()):
                    log("member_skipped", export=export, part=entry["Name"], member=member.name[:200])
                    continue
                if member.isdir():
                    continue
                if path in seen:
                    log("member_repeated", export=export, member=path[:200])
                seen.add(path)
                if store(tar, member, path, manifest, staged):
                    written += 1
                else:
                    unchanged += 1
                if time.monotonic() - checkpoint >= CHECKPOINT_SECONDS:
                    progress.update(seen=sorted(seen), staged=staged,
                                    part={"name": entry["Name"], "members": members,
                                          "written": written, "unchanged": unchanged})
                    save_json(control("progress.json"), progress)
                    checkpoint = time.monotonic()
        # Drain whatever follows the tar's end so the byte count is complete.
        while counted.read(CHUNK):
            pass
    except (tarfile.TarError, EOFError, zlib.error) as exc:
        damaged = exc
    finally:
        if damaged is not None or proc.poll() is None and counted.count < entry["Size"]:
            proc.kill()
        code = proc.wait()
    stderr = proc.stderr.read().decode(errors="replace")
    if code != 0 and stderr.strip():
        # rclone's own failure (a refused token, a dropped connection)
        # explains a stream that ended early better than the tar error.
        raise explain(stderr, f"reading {entry['Name']} failed")
    if damaged is not None:
        raise RuntimeError(f"{entry['Name']} is damaged or incomplete: {damaged}")
    if code != 0:
        raise RuntimeError(f"reading {entry['Name']} failed: rclone exit {code}")
    if counted.count != entry["Size"]:
        raise RuntimeError(f"{entry['Name']}: read {counted.count} bytes of {entry['Size']}")
    progress["seen"] = sorted(seen)
    progress["staged"] = staged
    progress.pop("part", None)
    return written, unchanged


def replace_export(manifest, progress):
    """Make Takeout/ the staged export: delete the files it no longer has,
    then move its changed files into place. Safe to repeat after a failure
    part-way. Returns how many files were deleted."""
    gone = sorted(set(manifest) - set(progress["seen"]))
    for path in gone:
        target = os.path.join(STORAGE, path)
        if os.path.isfile(target):
            os.remove(target)
        del manifest[path]
    for path, entry in sorted(progress["staged"].items()):
        source = os.path.join(STAGED, "files", path)
        target = os.path.join(STORAGE, path)
        if os.path.isfile(source):
            if os.path.isdir(target):
                raise RuntimeError(f"{path} is a folder in the stored export and a file in this one")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            os.replace(source, target)
        manifest[path] = entry
    # Folders the export no longer has, now empty.
    root = os.path.join(STORAGE, ROOT)
    for directory, _, _ in sorted(os.walk(root), reverse=True):
        if directory != root and not os.listdir(directory):
            os.rmdir(directory)
    return len(gone)


def remove_parts(cfg, export, parts):
    for entry in parts.values():
        result = subprocess.run(rclone_args("deletefile", f"google:{cfg['folder']}/{entry['Name']}"),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=600)
        if result.returncode != 0:
            raise explain(result.stderr, f"removing {entry['Name']} from Drive failed")
    log("export_removed_from_drive", export=export, parts=len(parts))


def write_index(applied):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=["Export", "Exported", "Parts", "Bytes", "Unpacked",
                                             "Files", "Written", "Deleted",
                                             "Removed from Drive"])
    writer.writeheader()
    for export, info in sorted(applied.items(), reverse=True):
        writer.writerow({"Export": export, "Exported": info.get("exported", ""),
                         "Parts": info.get("parts", ""), "Bytes": info.get("bytes", ""),
                         "Unpacked": info.get("applied", ""), "Files": info.get("files", ""),
                         "Written": info.get("written", ""), "Deleted": info.get("deleted", ""),
                         "Removed from Drive": info.get("removedFromDrive", "")})
    path = os.path.join(STORAGE, INDEX)
    try:
        with open(path) as f:
            if f.read() == out.getvalue():
                return
    except FileNotFoundError:
        pass
    write_atomically(path, out.getvalue())


def exported_at(export):
    match = PART.match(f"{export}-001.tgz")
    return datetime.datetime.strptime(match["time"], "%Y%m%dT%H%M%SZ").replace(
        tzinfo=datetime.timezone.utc)


def process(cfg, export, parts, state, manifest):
    """Download one complete export into staging, resuming where a failed
    run stopped, replace the stored export with it, then delete it
    from Drive."""
    applied = state.setdefault("applied", {})
    if export not in applied:
        progress = read_json(control("progress.json"), {})
        if progress.get("export") != export:
            shutil.rmtree(STAGED, ignore_errors=True)
            progress = {"export": export, "partsDone": [], "seen": [], "staged": {}}
        for number in sorted(parts):
            entry = parts[number]
            if entry["Name"] in progress["partsDone"]:
                continue
            log("part_start", export=export, part=entry["Name"], bytes=entry["Size"])
            written, unchanged = apply_part(cfg, export, entry, manifest, progress)
            progress["partsDone"].append(entry["Name"])
            save_json(control("progress.json"), progress)
            log("part_done", export=export, part=entry["Name"], changed=written, unchanged=unchanged)
        deleted = replace_export(manifest, progress)
        save_json(control("manifest.json"), manifest)
        applied[export] = {"exported": exported_at(export).isoformat(), "parts": len(parts),
                           "bytes": sum(e["Size"] for e in parts.values()),
                           "applied": now().isoformat(), "files": len(progress["seen"]),
                           "written": len(progress["staged"]), "deleted": deleted}
        state["current"] = export
        save_json(control("status.json"), state)
        os.remove(control("progress.json"))
        shutil.rmtree(STAGED, ignore_errors=True)
        log("export_done", export=export, files=len(progress["seen"]),
            written=len(progress["staged"]), deleted=deleted)
    # Listed parts of an unpacked export are leftovers: a deletion that
    # failed part-way.
    remove_parts(cfg, export, parts)
    applied[export]["removedFromDrive"] = now().isoformat()
    save_json(control("status.json"), state)


def main():
    with open(CONFIG) as f:
        cfg = json.load(f)
    started = now()
    state = read_json(control("status.json"), {})
    state.setdefault("firstRun", started.isoformat())
    state["lastAttempt"] = started.isoformat()
    manifest = read_json(control("manifest.json"), {})
    problems = []

    try:
        write_rclone_config(cfg)
        exports, other = list_parts(cfg)
        if other:
            log("other_files", files=other[:20], count=len(other))
        pending = {}
        for export in sorted(exports, key=exported_at):
            parts = exports[export]
            pending[export] = {e["Name"]: e["Size"] for e in parts.values()}
            if any(e["ext"] != "tgz" for e in parts.values()):
                problems.append(f"{export} is .zip: choose .tgz as the Takeout file type")
                continue
            if export not in state.get("applied", {}):
                ready, why = settled(cfg, export, parts, state.get("pending", {}), started)
                if not ready:
                    log("export_waiting", export=export, reason=why)
                    continue
                newest = max(state.get("applied", {}), key=exported_at, default=None)
                if newest and exported_at(export) < exported_at(newest):
                    problems.append(f"{export} is older than the unpacked {newest}: remove it from Drive by hand")
                    continue
            try:
                process(cfg, export, parts, state, manifest)
            except Refused:
                raise
            except Exception as exc:  # the next run resumes at this part
                problems.append(f"{export}: {exc}")
                log("export_error", export=export, error=str(exc))
                break
        state["pending"] = pending
    except Refused as exc:
        problems.append(str(exc))

    applied = state.get("applied", {})
    latest = max((exported_at(e) for e in applied), default=None)
    since = latest or datetime.datetime.fromisoformat(state["firstRun"])
    age = (started - since).days
    if age > cfg["maxExportAgeDays"]:
        problems.append(f"no new Takeout export in {age} days: check the account's Takeout schedule")

    if problems:
        state["lastError"] = "; ".join(problems)
    else:
        state["lastSuccess"] = started.isoformat()
        state.pop("lastError", None)
    save_json(control("status.json"), state)
    if applied:
        write_index(applied)
    log("run_done", source=cfg["source"], current=state.get("current"),
        latest=latest.isoformat() if latest else None, problems=problems)
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
