"""Mirror one Google account's My Drive into a family-storage drive.

rclone reads Drive with a read-only OAuth token and copies new and changed
files into Drive/ on the drive's service share, mounted at /storage. Files
gone from Drive move to Removed/<date>/, in their original place; nothing is
deleted. The Takeout folder is left to google-takeout-backup. A failed run
keeps everything it copied, and the next run continues from there. See
kubernetes/apps/google-drive-backup/README.md.
"""

import datetime
import json
import os
import subprocess
import sys

CONFIG = os.environ.get("COLLECTOR_CONFIG", "/config/config.json")
STORAGE = os.environ.get("COLLECTOR_STORAGE", "/storage")
CREDENTIALS = os.environ.get("COLLECTOR_CREDENTIALS", "/secrets/google")
RCLONE_CONFIG = "/tmp/rclone.conf"
# The collector's own files in the drive: run status.
CONTROL = ".collector"
MIRROR = "Drive"
# rclone writes each download beside its destination under this suffix and
# renames it into place once complete. A run stopped mid-file can leave one,
# which the next run clears before it starts.
PARTIAL = ".rclone-partial"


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


def secret(name):
    try:
        with open(os.path.join(CREDENTIALS, name)) as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""


def write_rclone_config(cfg):
    """The account's Drive remote. rclone refreshes the access token from
    the stored refresh token on every run."""
    values = {name: secret(name) for name in ("clientId", "clientSecret", "token")}
    missing = [name for name, value in values.items() if not value]
    if missing:
        return f"missing credentials: {', '.join(missing)}"
    with open(RCLONE_CONFIG, "w") as f:
        f.write("[google]\n"
                "type = drive\n"
                f"client_id = {values['clientId']}\n"
                f"client_secret = {values['clientSecret']}\n"
                f"scope = {cfg['scope']}\n"
                f"token = {values['token']}\n")
    os.chmod(RCLONE_CONFIG, 0o600)
    return None


def clear_partials(root):
    for directory, _, files in os.walk(root):
        for name in files:
            if name.endswith(PARTIAL):
                os.remove(os.path.join(directory, name))


def rclone(cfg, command, *args):
    """Run one rclone pass. Returns (ok, stats, problem): rclone's final
    transfer statistics, and what went wrong in words when it failed."""
    cmd = ["rclone", command, "google:", os.path.join(STORAGE, MIRROR), *args,
           "--config", RCLONE_CONFIG,
           "--exclude", "/Takeout/**",
           # Shortcuts point at files elsewhere, often other people's; the
           # files they point to are backed up by their owners.
           "--drive-skip-shortcuts",
           "--fast-list",
           "--drive-export-formats", cfg["exportFormats"],
           "--partial-suffix", PARTIAL,
           "--modify-window", "2s",
           "--checkers", str(cfg["checkers"]),
           "--transfers", str(cfg["transfers"]),
           "--use-json-log", "--log-level", "NOTICE",
           "--stats", "15m", "--stats-log-level", "NOTICE"]
    for pattern in cfg["excludes"]:
        cmd += ["--exclude", pattern]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            errors="replace")
    stats, errors = {}, []
    for line in proc.stdout:
        try:
            entry = json.loads(line)
        except ValueError:
            entry = {"msg": line.rstrip()}
        if "stats" in entry:
            stats = entry["stats"]
            continue
        msg = entry.get("msg", "")
        if entry.get("level") == "error" or "ERROR" in msg:
            errors.append(msg)
        log("rclone", command=command, level=entry.get("level", ""), object=entry.get("object", ""),
            msg=msg[:500])
    code = proc.wait()
    if code == 0:
        return True, stats, None
    text = " ".join(errors)
    if "invalid_grant" in text or "Token has been expired or revoked" in text:
        return False, stats, "the token was refused: authorize the account again (README, Credentials)"
    if "insufficientPermissions" in text or "ACCESS_TOKEN_SCOPE_INSUFFICIENT" in text:
        return False, stats, "the token lacks read access to Drive: authorize again with the drive.readonly scope"
    first = errors[0] if errors else f"rclone exit {code}"
    return False, stats, f"{command} failed ({len(errors)} errors): {first[:300]}"


def summary(stats):
    keys = ("bytes", "transfers", "checks", "deletes", "renames", "errors")
    return {key: stats.get(key, 0) for key in keys}


def main():
    with open(CONFIG) as f:
        cfg = json.load(f)
    started = now()
    status_path = os.path.join(STORAGE, CONTROL, "status.json")
    state = read_json(status_path, {})
    state["lastAttempt"] = started.isoformat()

    problem = write_rclone_config(cfg)
    passes = {}
    if not problem:
        mirror = os.path.join(STORAGE, MIRROR)
        os.makedirs(mirror, exist_ok=True)
        clear_partials(mirror)
        # Copy first: it never removes anything, so whatever goes wrong
        # afterwards, every new and changed file is already in place.
        ok, stats, problem = rclone(cfg, "copy")
        passes["copy"] = summary(stats)
        if ok:
            # What remains for sync is what Drive no longer has. It moves
            # those files to Removed/<date>/, and rclone skips the moves
            # entirely if anything in the pass failed.
            removed = os.path.join(STORAGE, cfg["removed"], started.date().isoformat())
            ok, stats, problem = rclone(cfg, "sync", "--backup-dir", removed)
            passes["sync"] = summary(stats)

    if problem:
        state["lastError"] = problem
    else:
        state["lastSuccess"] = started.isoformat()
        state.pop("lastError", None)
    state["lastRun"] = passes
    write_atomically(status_path, json.dumps(state, indent=2, sort_keys=True) + "\n")
    log("run_done", source=cfg["source"], passes=passes, problem=problem)
    sys.exit(1 if problem else 0)


if __name__ == "__main__":
    main()
