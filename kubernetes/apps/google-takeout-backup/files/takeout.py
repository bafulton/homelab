"""Unpack one Google account's Takeout exports into a family-storage drive.

Takeout delivers each scheduled export to the account's Drive, in the
Takeout folder, as numbered .tgz parts. Once every part of an export has
settled, each part streams from Drive through rclone straight into the
drive's service share, mounted at /storage, which then holds the latest
export unpacked in Takeout/. A file is written only when its contents
changed. Files a newer export no longer has move to Removed/<date>/. Once
the whole export is in place, its parts move to the Drive trash. A failed
run keeps everything already stored, and the next run resumes at the part
it stopped in. See kubernetes/apps/google-takeout-backup/README.md.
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
INDEX = "Exports.csv"
# Every path in an export starts with this folder.
ROOT = "Takeout"
# takeout-20261228T153012Z-001.tgz, or with a batch number before the part:
# takeout-20261228T153012Z-3-001.tgz.
PART = re.compile(r"^(?P<export>takeout-(?P<time>\d{8}T\d{6}Z)(?:-\d+)?)-(?P<part>\d{3})\.(?P<ext>tgz|zip)$")
CHUNK = 1 << 20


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
                f"use_trash = {'true' if cfg['useTrash'] else 'false'}\n")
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
    """The Takeout folder's files, by export: {export: {part number: entry}}.
    A missing folder is an empty listing."""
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
        exports.setdefault(match["export"], {})[int(match["part"])] = entry
    return exports, other


def modtime(entry):
    # Drive gives milliseconds; other backends give nanoseconds, which
    # fromisoformat does not take.
    text = re.sub(r"(\.\d{6})\d+", r"\1", entry["ModTime"].replace("Z", "+00:00"))
    return datetime.datetime.fromisoformat(text)


def settled(cfg, export, parts, pending, started):
    """An export is complete once its parts are numbered 1..n, none changed
    for settleHours, and the previous run saw the same parts."""
    numbers = sorted(parts)
    if numbers != list(range(1, len(numbers) + 1)):
        return False, f"parts {numbers} are not numbered 1..{len(numbers)}"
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


def store(tar, member, path, manifest, tmp):
    """Write one file unless the manifest shows the same contents. Returns
    whether it wrote."""
    source = tar.extractfile(member)
    digest = hashlib.sha256()
    with open(tmp, "wb") as out:
        while True:
            chunk = source.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            out.write(chunk)
    entry = {"size": member.size, "sha256": digest.hexdigest()}
    target = os.path.join(STORAGE, path)
    previous = manifest.get(path)
    if previous and previous["size"] == entry["size"] and previous["sha256"] == entry["sha256"] \
            and os.path.isfile(target):
        os.remove(tmp)
        return False
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.isdir(target):
        raise RuntimeError(f"{path} is a folder in the stored export and a file in this one")
    os.utime(tmp, (member.mtime, member.mtime))
    os.replace(tmp, target)
    manifest[path] = entry
    return True


def apply_part(cfg, export, entry, manifest, progress):
    """Stream one part from Drive into the share."""
    tmp = os.path.join(STORAGE, STAGING, "takeout", "file.tmp")
    os.makedirs(os.path.dirname(tmp), exist_ok=True)
    proc = subprocess.Popen(rclone_args("cat", f"google:{cfg['folder']}/{entry['Name']}"),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    counted = Counted(proc.stdout)
    written = unchanged = 0
    seen = set(progress["seen"])
    damaged = None
    try:
        with tarfile.open(fileobj=io.BufferedReader(counted, CHUNK), mode="r|gz") as tar:
            for member in tar:
                path = member_path(member.name)
                if path is None or not (member.isfile() or member.isdir()):
                    log("member_skipped", export=export, part=entry["Name"], member=member.name[:200])
                    continue
                if member.isdir():
                    os.makedirs(os.path.join(STORAGE, path), exist_ok=True)
                    continue
                if path in seen:
                    log("member_repeated", export=export, member=path[:200])
                seen.add(path)
                if store(tar, member, path, manifest, tmp):
                    written += 1
                else:
                    unchanged += 1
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
    return written, unchanged


def remove_missing(manifest, seen, started):
    """Move every stored file the export no longer has to Removed/<date>/."""
    removed_root = os.path.join(STORAGE, "Removed", started.date().isoformat())
    moved = 0
    for path in sorted(set(manifest) - seen):
        source = os.path.join(STORAGE, path)
        if os.path.isfile(source):
            target = os.path.join(removed_root, path)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            os.replace(source, target)
            moved += 1
        del manifest[path]
    # Folders the export no longer has, now empty.
    for directory, _, _ in sorted(os.walk(os.path.join(STORAGE, ROOT)), reverse=True):
        if directory != os.path.join(STORAGE, ROOT) and not os.listdir(directory):
            os.rmdir(directory)
    return moved


def remove_parts(cfg, export, parts):
    for entry in parts.values():
        result = subprocess.run(rclone_args("deletefile", f"google:{cfg['folder']}/{entry['Name']}"),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=600)
        if result.returncode != 0:
            raise explain(result.stderr, f"removing {entry['Name']} from Drive failed")
    log("export_removed_from_drive", export=export, parts=len(parts), trash=cfg["useTrash"])


def write_index(applied):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=["Export", "Exported", "Parts", "Bytes", "Unpacked",
                                             "Files", "Written", "Moved to Removed",
                                             "Removed from Drive"])
    writer.writeheader()
    for export, info in sorted(applied.items(), reverse=True):
        writer.writerow({"Export": export, "Exported": info.get("exported", ""),
                         "Parts": info.get("parts", ""), "Bytes": info.get("bytes", ""),
                         "Unpacked": info.get("applied", ""), "Files": info.get("files", ""),
                         "Written": info.get("written", ""), "Moved to Removed": info.get("moved", ""),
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


def process(cfg, export, parts, state, manifest, started):
    """Unpack one complete export, resuming at the part a failed run stopped
    in, then remove it from Drive."""
    applied = state.setdefault("applied", {})
    if export not in applied:
        progress = read_json(control("progress.json"), {})
        if progress.get("export") != export:
            progress = {"export": export, "partsDone": [], "seen": [], "written": 0}
        for number in sorted(parts):
            entry = parts[number]
            if entry["Name"] in progress["partsDone"]:
                continue
            log("part_start", export=export, part=entry["Name"], bytes=entry["Size"])
            written, unchanged = apply_part(cfg, export, entry, manifest, progress)
            progress["partsDone"].append(entry["Name"])
            progress["written"] += written
            save_json(control("manifest.json"), manifest)
            save_json(control("progress.json"), progress)
            log("part_done", export=export, part=entry["Name"], written=written, unchanged=unchanged)
        seen = set(progress["seen"])
        moved = remove_missing(manifest, seen, started)
        save_json(control("manifest.json"), manifest)
        applied[export] = {"exported": exported_at(export).isoformat(), "parts": len(parts),
                           "bytes": sum(e["Size"] for e in parts.values()),
                           "applied": now().isoformat(), "files": len(seen),
                           "written": progress["written"], "moved": moved}
        state["current"] = export
        save_json(control("status.json"), state)
        os.remove(control("progress.json"))
        shutil.rmtree(os.path.join(STORAGE, STAGING, "takeout"), ignore_errors=True)
        log("export_done", export=export, files=len(seen), written=progress["written"], moved=moved)
    # Listed parts of an unpacked export are leftovers: a removal that
    # failed part-way, or parts restored from the trash.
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
                process(cfg, export, parts, state, manifest, started)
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
