"""Back up one Overleaf account's projects into a family-storage drive.

olcli lists the account's projects over its browser session, and each
project is a git clone in Projects/<project id>/ on the drive's service
share, mounted at /storage. Git integration (git.overleaf.com with the
account's Git token) is used where Overleaf allows it, and olcli's git remote
helper otherwise. Projects.csv names every project the drive holds. A run
never deletes anything it stored, and a failed run keeps everything fetched
before it failed. See kubernetes/apps/overleaf-backup/README.md.
"""

import csv
import datetime
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.parse

CONFIG = os.environ.get("COLLECTOR_CONFIG", "/config/config.json")
STORAGE = os.environ.get("COLLECTOR_STORAGE", "/storage")
CREDENTIALS = os.environ.get("COLLECTOR_CREDENTIALS", "/secrets/overleaf")
# The collector's own files in the drive: the last listing and run status.
CONTROL = ".collector"
# Work in progress. family-storage hides it from people, Syncthing ignores
# it and the snapshot runner strips it, at any depth.
STAGING = ".staging"
PROJECTS = "Projects"
INDEX = "Projects.csv"
GIT_CREDENTIALS = "/tmp/git-credentials"
# Overleaf's per-project rate limits answer with these. See README.md.
THROTTLED = ("Rate limit exceeded", "429")
# olcli's exit status when the session is missing or expired.
OLCLI_AUTH = 4
GIT_TIMEOUT = 1800


class Throttled(Exception):
    pass


class TokenRefused(Exception):
    """The Git token is expired or wrong: no project can be fetched with it."""


class NoGitAccess(Exception):
    """Overleaf refuses Git for this project; olcli's helper may still work."""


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


def git_env(session):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    if session:
        env["OVERLEAF_SESSION"] = session
    return env


def git(args, session, cwd=None):
    """Run git with the Git token as its only credential. Raises the error
    class Overleaf's answer names; returns normally on success."""
    cmd = ["git", "-c", "credential.helper=",
           "-c", f"credential.helper=store --file={GIT_CREDENTIALS}",
           "-c", "core.hooksPath=/dev/null", *args]
    result = subprocess.run(cmd, cwd=cwd, env=git_env(session), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, timeout=GIT_TIMEOUT)
    if result.returncode == 0:
        return
    err = result.stderr.strip()
    if any(marker in err for marker in THROTTLED):
        raise Throttled(err)
    if "token has expired" in err:
        raise TokenRefused("the Git token has expired: generate a new one in Overleaf")
    if "Git authentication token" in err or "Authentication failed" in err:
        raise TokenRefused("the Git token was refused: check it in Overleaf")
    if "Forbidden" in err or "does not exist" in err or "not supported" in err:
        raise NoGitAccess(err)
    raise RuntimeError(err.splitlines()[-1] if err else f"git exit {result.returncode}")


def list_projects(cfg, session):
    """The account's projects from olcli, or an error saying why not."""
    if not session:
        return None, "no session cookie: sign in with olcli and store it"
    cmd = ["olcli", "list", "--json"]
    if cfg["includeArchived"]:
        cmd += ["--include-archived", "--include-trashed"]
    env = dict(os.environ, OVERLEAF_SESSION=session, NO_COLOR="1")
    result = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, timeout=300)
    if result.returncode == OLCLI_AUTH:
        return None, "the session cookie has expired: sign in with olcli and store it"
    if result.returncode != 0:
        return None, f"listing failed (olcli exit {result.returncode}): {result.stderr.strip()[-300:]}"
    try:
        return json.loads(result.stdout), None
    except ValueError:
        return None, "olcli returned a listing that is not JSON"


def remote_url(cfg, project_id, method):
    if method == "olcli":
        return f"overleaf::{cfg['webUrl']}/project/{project_id}"
    return f"{cfg['gitUrl']}/{project_id}"


def clone_path(project_id):
    return os.path.join(STORAGE, PROJECTS, project_id)


def fetch(cfg, project_id, method, session):
    """Clone a new project, or fast-forward an existing clone. A clone is
    built in staging and renamed into place whole; an update fetches before
    it moves anything, so a failure leaves the previous state."""
    target = clone_path(project_id)
    if os.path.isdir(os.path.join(target, ".git")):
        git(["fetch", "--quiet", "--no-write-fetch-head", "origin"], session, cwd=target)
        git(["merge", "--quiet", "--ff-only", "@{upstream}"], session, cwd=target)
        return
    work = os.path.join(STORAGE, STAGING, "clones", project_id)
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(os.path.dirname(work), exist_ok=True)
    git(["clone", "--quiet", remote_url(cfg, project_id, method), work], session)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    os.rename(work, target)


class Pacer:
    """Spaces requests to Overleaf pauseSeconds apart."""

    def __init__(self, seconds):
        self.seconds = seconds
        self.last = None

    def wait(self):
        if self.last is not None:
            time.sleep(max(0, self.seconds - (time.monotonic() - self.last)))
        self.last = time.monotonic()


def fetch_with_retries(cfg, project_id, method, session, pacer):
    """Fetch, waiting out throttling a bounded number of times."""
    for attempt in range(cfg["throttleRetries"] + 1):
        pacer.wait()
        try:
            fetch(cfg, project_id, method, session)
            return
        except Throttled:
            log("throttled", project=project_id, attempt=attempt + 1)
            if attempt == cfg["throttleRetries"]:
                raise
            time.sleep(cfg["throttleWaitSeconds"] * (attempt + 1))


def back_up(cfg, project, entry, session, token, pacer, fresh_listing):
    """Bring one project up to date. Returns the method used, or None when
    the listing shows it unchanged since its last good fetch. A clone keeps
    the method it was made with: Git and olcli's helper build unrelated
    histories, so one cannot fast-forward the other."""
    pid = project["id"]
    exists = os.path.isdir(os.path.join(clone_path(pid), ".git"))
    if (exists and fresh_listing and entry.get("lastSuccess")
            and entry.get("fetchedUpdated") == project.get("lastUpdated")):
        return None
    if exists:
        method = entry.get("method", "git")
        if method == "git" and not token["ok"]:
            raise RuntimeError(token["error"])
        try:
            fetch_with_retries(cfg, pid, method, session, pacer)
        except NoGitAccess:
            raise RuntimeError("Overleaf no longer allows Git for this project; its clone keeps what it had")
        return method
    if token["configured"]:
        if not token["ok"]:
            raise RuntimeError(token["error"])
        try:
            fetch_with_retries(cfg, pid, "git", session, pacer)
            return "git"
        except NoGitAccess as exc:
            log("no_git_access", project=pid, detail=str(exc)[-200:])
    if not session:
        raise RuntimeError("Git is unavailable for this project and there is no session")
    fetch_with_retries(cfg, pid, "olcli", session, pacer)
    return "olcli"


def write_index(projects, status):
    rows = []
    for pid, info in sorted(projects.items(), key=lambda kv: (kv[1].get("name") or "").lower()):
        entry = status.get(pid, {})
        owner = info.get("owner") or {}
        rows.append({
            "Name": info.get("name", ""),
            "Folder": f"{PROJECTS}/{pid}",
            "Owner": owner.get("email", ""),
            "Archived": "yes" if info.get("archived") else "",
            "Trashed": "yes" if info.get("trashed") else "",
            "On Overleaf": "yes" if info.get("onOverleaf") else "no",
            "Last changed on Overleaf": info.get("lastUpdated", ""),
            "Last backed up": entry.get("lastSuccess", ""),
            "Method": entry.get("method", ""),
        })
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]) if rows else ["Name"])
    writer.writeheader()
    writer.writerows(rows)
    path = os.path.join(STORAGE, INDEX)
    try:
        with open(path) as f:
            if f.read() == out.getvalue():
                return
    except FileNotFoundError:
        pass
    write_atomically(path, out.getvalue())


def main():
    with open(CONFIG) as f:
        cfg = json.load(f)
    started = now()
    token_value = secret("gitToken")
    session = secret("session")
    with open(GIT_CREDENTIALS, "w") as f:
        parts = urllib.parse.urlsplit(cfg["gitUrl"])
        f.write(f"{parts.scheme}://git:{urllib.parse.quote(token_value, safe='')}@{parts.netloc}\n")
    os.chmod(GIT_CREDENTIALS, 0o600)

    control = os.path.join(STORAGE, CONTROL)
    status_path = os.path.join(control, "status.json")
    listing_path = os.path.join(control, "projects.json")
    state = read_json(status_path, {})
    status = state.setdefault("projects", {})
    known = read_json(listing_path, {})
    problems = []

    listed, error = list_projects(cfg, session)
    fresh_listing = listed is not None
    if fresh_listing:
        listed = {p["id"]: p for p in listed}
        known.update(listed)
        for pid, info in known.items():
            info["onOverleaf"] = pid in listed
        write_atomically(listing_path, json.dumps(known, indent=2, sort_keys=True) + "\n")
        state["lastListing"] = started.isoformat()
    else:
        log("listing_failed", error=error)
        problems.append(error)
        # Keep backing up what the last listing named; only discovery waits.
        listed = {pid: p for pid, p in known.items() if p.get("onOverleaf", True)}

    token = {"configured": bool(token_value), "ok": bool(token_value),
             "error": "no Git token is configured"}
    expires = cfg.get("gitTokenExpires")
    if expires:
        days = (datetime.date.fromisoformat(expires) - started.date()).days
        if days <= 14:
            problems.append(f"the Git token expires in {days} days: generate a new one in Overleaf")

    pacer = Pacer(cfg["pauseSeconds"])
    for pid in sorted(listed):
        entry = status.setdefault(pid, {})
        entry.setdefault("firstSeen", started.isoformat())
        try:
            method = back_up(cfg, listed[pid], entry, session, token, pacer, fresh_listing)
            if method:
                entry["method"] = method
                log("project_done", project=pid, method=method)
            entry["lastSuccess"] = started.isoformat()
            if fresh_listing:
                entry["fetchedUpdated"] = listed[pid].get("lastUpdated")
            entry.pop("lastError", None)
        except TokenRefused as exc:
            # No project can use this token; the rest of the run says so
            # without asking Overleaf again.
            token.update(ok=False, error=str(exc))
            problems.append(str(exc))
            log("project_error", project=pid, error=str(exc))
            entry["lastError"] = str(exc)
        except Exception as exc:  # one project's failure must not skip the others
            log("project_error", project=pid, error=str(exc))
            entry["lastError"] = str(exc)
        write_atomically(status_path, json.dumps(state, indent=2, sort_keys=True) + "\n")

    # A project is stale once it has gone too long without a good fetch;
    # throttling or a passing error alone does not fail the run.
    limit = datetime.timedelta(hours=cfg["staleAfterHours"])
    stale = [pid for pid in listed
             if started - datetime.datetime.fromisoformat(
                 status[pid].get("lastSuccess") or status[pid]["firstSeen"]) > limit]
    if stale:
        problems.append(f"{len(stale)} project(s) without a good fetch in {cfg['staleAfterHours']} hours")

    write_index(known, status)
    log("run_done", source=cfg["source"], projects=len(listed), stale=stale, problems=problems)
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
