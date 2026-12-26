#!/usr/bin/env python3
"""Archive snapshots: scheduled capture, retention and scrubbing of one drive.

One long-running process per site, a guarded consumer of its drive. It needs
no API server, controller or network: its schedule comes from the snapshots
already on the drive, so it keeps capturing through a partition and catches up
after a restart.

  run     - the scheduler. Captures each policy root when its interval comes
            due, prunes that root's history after a good capture, and scrubs
            the filesystem when the last complete scrub is old enough.
  plan    - print the retention plan (btrbk's dry run, as verified here) for
            every root, deleting nothing.
  status  - print the persisted status.

Capture, prune and scrub never overlap: the work runs in this one process,
and a running scrub is paused (cancelled with its progress saved, then
resumed) while a root is captured and pruned.

A capture snapshots the root's live subvolume (writable) into
snapshots/.incoming, removes every .staging directory from that copy, then
renames it into snapshots/<root>/<leaf>.<UTC time> and seals it read-only.
History never shows staging or a partial snapshot.

btrbk plans retention from the rendered btrbk.conf. btrbk chooses snapshots
by name within the snapshot directory, so each planned deletion is verified
here (a read-only snapshot of this root's subvolume, in this root's
directory, and never the newest) and deleted here; a plan that fails any
check deletes nothing.

Configuration comes from the environment; see the chart README.
"""
import datetime
import fcntl
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time

SNAPSHOTS = "snapshots"
INCOMING = ".incoming"
MAINTENANCE = "maintenance"
STATUS_FILE = "snapshots.json"
LOCK_FILE = "snapshots.lock"
SCRUB_STATE = "btrfs"  # maintenance/btrfs is /var/lib/btrfs in the image
STAGING = ".staging"
DATA = "data"

STAMP_FORMAT = "%Y%m%dT%H%M%S"
NAME_RE = re.compile(r"^(?P<leaf>.+)\.(?P<stamp>\d{8}T\d{6})\+0000$")
SCRUB_ERRORS = ("read_errors", "csum_errors", "verify_errors", "super_errors",
                "uncorrectable_errors", "unverified_errors", "malloc_errors")


def log(message, **fields):
    record = {"time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "msg": message, **fields}
    print(json.dumps(record), flush=True)


def stamp(t):
    return datetime.datetime.fromtimestamp(int(t), datetime.timezone.utc).strftime(STAMP_FORMAT)


def parse_stamp(text):
    return datetime.datetime.strptime(text, STAMP_FORMAT).replace(
        tzinfo=datetime.timezone.utc).timestamp()


class Config:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.site = env.get("ARCHIVE_SITE", "")
        self.drive_root = env.get("ARCHIVE_DRIVE_ROOT", "/archive/drive")
        self.btrbk_config = env.get("SNAPSHOT_BTRBK_CONFIG", "/etc/archive-snapshots/btrbk.conf")
        with open(env.get("SNAPSHOT_ROOTS", "/etc/archive-snapshots/roots.json")) as f:
            self.roots = [Root(r) for r in json.load(f)]
        self.scrub_interval = float(env.get("SNAPSHOT_SCRUB_INTERVAL", str(30 * 86400)))
        self.scrub_retry = float(env.get("SNAPSHOT_SCRUB_RETRY", "86400"))
        self.heartbeat = float(env.get("SNAPSHOT_HEARTBEAT", "300"))
        self.retry = float(env.get("SNAPSHOT_RETRY", "300"))
        self.guard_module = env.get("ARCHIVE_GUARD_MODULE", "/guard")

    def path(self, *parts):
        return os.path.join(self.drive_root, *parts)


class Root:
    """A policy root: a configured directory with its own subvolume."""

    def __init__(self, spec):
        self.path = spec["path"]
        self.drive_id = spec.get("id", self.path)
        self.policy = spec["policy"]
        self.interval = int(spec["interval"])
        self.group = spec["group"]
        self.leaf = self.path.rsplit("/", 1)[-1]

    def source(self, cfg):
        return cfg.path(DATA, self.path)

    def snapshot_dir(self, cfg):
        return cfg.path(SNAPSHOTS, self.path)

    def due(self, latest, now):
        """Due when no snapshot exists in the current interval slot."""
        return latest is None or latest // self.interval < now // self.interval

    def next_due(self, now):
        return (now // self.interval + 1) * self.interval


# ---------------------------------------------------------------------------
# Btrfs

def btrfs(*args, check=True):
    proc = subprocess.run(["btrfs", *args], capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(f"btrfs {' '.join(args)}: {(proc.stderr or proc.stdout).strip()}")
    return proc


def subvolume_info(path):
    """UUID, parent UUID and read-only flag of the subvolume at path, or None
    when path is not a subvolume."""
    if not os.path.isdir(path) or os.path.islink(path) or os.stat(path).st_ino != 256:
        return None
    out = btrfs("subvolume", "show", path).stdout
    info = {}
    for line in out.splitlines():
        key, sep, value = line.strip().partition(":")
        if sep:
            info[key.strip()] = value.strip()
    return {"uuid": info.get("UUID"),
            "parent": None if info.get("Parent UUID") in (None, "-") else info["Parent UUID"],
            "readonly": "readonly" in info.get("Flags", "")}


def snapshots_of(root, cfg):
    """This root's snapshots by name, newest last: [(time, name)]."""
    found = []
    try:
        entries = os.listdir(root.snapshot_dir(cfg))
    except FileNotFoundError:
        return []
    for name in entries:
        m = NAME_RE.match(name)
        if m and m.group("leaf") == root.leaf:
            found.append((parse_stamp(m.group("stamp")), name))
    return sorted(found)


def strip_staging(top):
    """Remove every .staging directory below top, a writable snapshot.
    Never follows symlinks."""
    removed = 0
    # os.walk can silently skip unreadable directories and failed type
    # checks. Either makes the snapshot unsafe to publish.
    pending = [top]
    try:
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    if entry.name == STAGING:
                        shutil.rmtree(entry.path)
                        removed += 1
                    else:
                        pending.append(entry.path)
    except OSError as exc:
        raise CaptureError(f"staging scan failed (errno {exc.errno})") from exc
    return removed


def ensure_dir(path, mode):
    """Create path and any missing parents (group from the process), mode
    applied to each created directory."""
    missing = []
    while not os.path.isdir(path):
        missing.append(path)
        path = os.path.dirname(path)
    for p in reversed(missing):
        os.mkdir(p, mode)
        os.chmod(p, mode)


# ---------------------------------------------------------------------------
# Capture and prune

class CaptureError(Exception):
    pass


def capture(root, cfg, now):
    """Snapshot root at time now; returns the snapshot's name."""
    source = root.source(cfg)
    src = subvolume_info(source)
    if src is None:
        raise CaptureError(f"{source} is not a subvolume")
    if src["readonly"]:
        raise CaptureError(f"{source} is read-only")
    target_dir = root.snapshot_dir(cfg)
    ensure_dir(target_dir, 0o750)
    t = int(now)
    existing = {name for _, name in snapshots_of(root, cfg)}
    while f"{root.leaf}.{stamp(t)}+0000" in existing:
        t += 1  # a second capture within one second gets the next second
    name = f"{root.leaf}.{stamp(t)}+0000"
    incoming = cfg.path(SNAPSHOTS, INCOMING, f"{root.group}.{stamp(t)}")
    btrfs("subvolume", "snapshot", source, incoming)
    info = subvolume_info(incoming)
    if info is None or info["parent"] != src["uuid"] or info["readonly"]:
        raise CaptureError(f"{incoming} is not a writable snapshot of {source}")
    try:
        removed = strip_staging(incoming)
        # Btrfs cannot rename a read-only subvolume, so it is sealed in place.
        os.rename(incoming, os.path.join(target_dir, name))
    except Exception:
        if subvolume_info(incoming) is not None:
            btrfs("subvolume", "delete", incoming, check=False)
        raise
    btrfs("property", "set", "-ts", os.path.join(target_dir, name), "ro", "true")
    final = subvolume_info(os.path.join(target_dir, name))
    if final is None or not final["readonly"] or final["parent"] != src["uuid"]:
        raise CaptureError(f"{name} did not land as a read-only snapshot of {source}")
    return name, removed


def clean_incoming(cfg):
    """Finish what an interrupted capture left. A writable snapshot of a known
    root in .incoming was not yet staging-free: delete it. One already in its
    root's history was: seal it read-only. Anything else in .incoming is
    reported and kept."""
    incoming = cfg.path(SNAPSHOTS, INCOMING)
    sources = {}
    for root in cfg.roots:
        info = subvolume_info(root.source(cfg))
        if not info:
            continue
        sources[info["uuid"]] = root
        for _, name in snapshots_of(root, cfg):
            path = os.path.join(root.snapshot_dir(cfg), name)
            snap = subvolume_info(path)
            if snap and not snap["readonly"] and snap["parent"] == info["uuid"]:
                btrfs("property", "set", "-ts", path, "ro", "true")
                log("sealed an interrupted capture", site=cfg.site, root=root.path, snapshot=name)
    if not os.path.isdir(incoming):
        return
    for name in sorted(os.listdir(incoming)):
        path = os.path.join(incoming, name)
        info = subvolume_info(path)
        if info and not info["readonly"] and info["parent"] in sources:
            btrfs("subvolume", "delete", path)
            log("removed an interrupted capture", site=cfg.site, entry=name)
        else:
            log("unexpected entry in snapshots/.incoming; left in place",
                site=cfg.site, entry=name, level="warn")


def btrbk_plan(cfg, root):
    """btrbk's retention decisions for root: [(path, delete?)]."""
    cmd = ["btrbk", "-c", cfg.btrbk_config, "--dry-run", "--print-schedule",
           "--format=raw", "prune", root.group]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          env={**os.environ, "TZ": "UTC"})
    if proc.returncode != 0:
        raise RuntimeError(f"btrbk plan failed ({proc.returncode}): "
                           f"{(proc.stderr or proc.stdout).strip()[-500:]}")
    plan = []
    for line in proc.stdout.splitlines():
        if not line.startswith('format="schedule"'):
            continue
        fields = dict(f.split("=", 1) for f in shlex.split(line))
        if fields.get("topic") == "snapshot":
            plan.append((fields["path"], fields.get("action") == "delete"))
    return plan


class PruneRefused(Exception):
    pass


def verified_deletions(cfg, root, plan):
    """The plan's deletions after checking every one; raises PruneRefused,
    deleting nothing, if any planned deletion is not safe."""
    names = snapshots_of(root, cfg)
    if not names:
        raise PruneRefused("no snapshots to keep")
    newest = os.path.join(root.snapshot_dir(cfg), names[-1][1])
    planned = {os.path.normpath(p) for p, _ in plan}
    if newest not in planned:
        raise PruneRefused(f"the plan does not account for the newest snapshot {names[-1][1]}")
    src = subvolume_info(root.source(cfg))
    if src is None:
        raise PruneRefused(f"{root.source(cfg)} is not a subvolume")
    deletions = []
    for path, delete in plan:
        if not delete:
            continue
        path = os.path.normpath(path)
        name = os.path.basename(path)
        m = NAME_RE.match(name)
        if os.path.dirname(path) != root.snapshot_dir(cfg) or not m or m.group("leaf") != root.leaf:
            raise PruneRefused(f"{path} is not one of this root's snapshot names")
        if path == newest:
            raise PruneRefused(f"the plan deletes the newest snapshot {name}")
        info = subvolume_info(path)
        if info is None:
            raise PruneRefused(f"{name} is not a subvolume")
        if not info["readonly"]:
            raise PruneRefused(f"{name} is writable, not a snapshot this runner made")
        if info["parent"] != src["uuid"]:
            raise PruneRefused(f"{name} is not a snapshot of {root.path}")
        deletions.append(path)
    return deletions


def prune(cfg, root):
    deletions = verified_deletions(cfg, root, btrbk_plan(cfg, root))
    for path in deletions:
        btrfs("subvolume", "delete", path)
    return [os.path.basename(p) for p in deletions]


# ---------------------------------------------------------------------------
# Scrub: one at a time, paused around captures, resumed after restarts

def parse_scrub(text):
    """Status and counters from `btrfs scrub ... -R` output."""
    result = {"status": None, "counters": {}}
    for line in text.splitlines():
        key, sep, value = line.strip().partition(":")
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        if key == "Status":
            result["status"] = value
        elif value.isdigit():
            result["counters"][key] = int(value)
    return result


class Scrubber:
    def __init__(self, cfg, state):
        self.cfg = cfg
        self.state = state  # persisted dict, shared with the status file
        self.proc = None
        self.pausing = False

    def running(self):
        return self.proc is not None

    def _launch(self, verb):
        self.proc = subprocess.Popen(["btrfs", "scrub", verb, "-B", "-R", self.cfg.drive_root],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def _accumulate(self, counters):
        total = self.state.setdefault("current", {}).setdefault("counters", {})
        for key, value in counters.items():
            if key.endswith("_errors") or key.endswith("bytes_scrubbed"):
                total[key] = total.get(key, 0) + value

    def pause(self):
        if not self.proc:
            return
        self.pausing = True
        btrfs("scrub", "cancel", self.cfg.drive_root, check=False)
        self.poll(wait=True)

    def poll(self, wait=False):
        """Collect a finished scrub process. Returns True while one runs."""
        if not self.proc:
            return False
        if not wait and self.proc.poll() is None:
            return True
        out, _ = self.proc.communicate()
        rc, self.proc = self.proc.returncode, None
        parsed = parse_scrub(out)
        self._accumulate(parsed["counters"])
        now = time.time()
        current = self.state.setdefault("current", {})
        if parsed["status"] == "finished" and rc == 0:
            errors = {k: v for k, v in current.get("counters", {}).items()
                      if k in SCRUB_ERRORS and v}
            self.state.update(lastFinished=now, lastSuccess=now,
                              lastResult="errors" if errors else "ok",
                              lastErrors=errors, lastBytes=current.get("counters", {}).get(
                                  "data_bytes_scrubbed", 0))
            self.state.pop("current", None)
            log("archive scrub finished", site=self.cfg.site, errors=errors,
                level="error" if errors else "info")
        elif self.pausing and parsed["status"] in ("aborted", "interrupted"):
            current["paused"] = True
        elif rc == 2 and "nothing to resume" in out:
            # The saved progress is gone: start the scrub over.
            self.state.pop("current", None)
            log("scrub progress lost; starting over", site=self.cfg.site, level="warn")
        else:
            current["paused"] = True
            self.state["lastFailure"] = now
            self.state["lastFailureReason"] = (out.strip().splitlines() or ["no output"])[-1][:300]
            log("archive scrub stopped", site=self.cfg.site, status=parsed["status"],
                rc=rc, reason=self.state["lastFailureReason"], level="warn")
        self.pausing = False
        return False

    def tick(self, now):
        """Start or resume a scrub when one is due and none runs."""
        if self.proc:
            return
        current = self.state.get("current")
        if current:
            if now - self.state.get("lastFailure", 0) >= self.cfg.retry:
                current["paused"] = False
                self._launch("resume")
            return
        if now - self.state.get("lastSuccess", 0) < self.cfg.scrub_interval:
            return
        if now - self.state.get("lastFailure", 0) < self.cfg.scrub_retry:
            return
        self.state["current"] = {"started": now, "counters": {}, "paused": False}
        self._launch("start")
        log("archive scrub started", site=self.cfg.site)

    def stop(self):
        """Pause for shutdown; the next start resumes."""
        self.pause()


# ---------------------------------------------------------------------------
# Status

class Status:
    def __init__(self, cfg):
        self.cfg = cfg
        self.path = cfg.path(MAINTENANCE, STATUS_FILE)
        try:
            with open(self.path) as f:
                self.data = json.load(f)
        except FileNotFoundError:
            self.data = {}
        self.data.setdefault("roots", {})
        self.data.setdefault("scrub", {})
        self.last_report = {}

    def root(self, root):
        return self.data["roots"].setdefault(root.path, {})

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.rename(tmp, self.path)

    def report(self, roots, scrubber, now, force=False):
        """One line per root and one for the scrub, on change and at least
        every heartbeat."""
        lines = []
        for root in roots:
            s = self.root(root)
            names = snapshots_of(root, self.cfg)
            failing = s.get("lastFailure", 0) > s.get("lastSuccess", 0)
            fields = {"site": self.cfg.site, "root": root.path, "policy": root.policy,
                      "intervalSeconds": root.interval,
                      "path": f"{SNAPSHOTS}/{root.path}",
                      "snapshots": len(names), "latest": names[-1][1] if names else None,
                      "latestUnix": int(names[-1][0]) if names else None,
                      "lastSuccessUnix": s.get("lastSuccess"),
                      "state": "failing" if failing else ("ok" if names else "pending"),
                      "error": s.get("lastError") if failing else None,
                      "failures": s.get("failures", 0),
                      "pruneError": s.get("pruneError"),
                      "level": "warn" if failing or s.get("pruneError") else "info"}
            lines.append(("archive snapshot", root.path, fields))
        sc = self.data["scrub"]
        current = sc.get("current")
        fields = {"site": self.cfg.site,
                  "state": ("running" if scrubber.running() else
                            "paused" if current else "idle"),
                  "lastSuccessUnix": sc.get("lastSuccess"),
                  "lastResult": sc.get("lastResult"),
                  "errors": sc.get("lastErrors", {}),
                  "lastFailureUnix": sc.get("lastFailure"),
                  "level": "error" if sc.get("lastResult") == "errors" else "info"}
        lines.append(("archive scrub", "scrub", fields))
        if os.environ.get("METRICS_FILE"):
            try:
                self.write_metrics(roots, lines, now)
            except (OSError, RuntimeError, ValueError) as exc:
                log("maintenance telemetry unavailable", level="warn", error=str(exc))
        for msg, key, fields in lines:
            previous = self.last_report.get(key)
            stale = previous is None or now - previous[0] >= self.cfg.heartbeat
            changed = previous is None or previous[1] != fields
            if force or stale or changed:
                log(msg, **fields)
                self.last_report[key] = (now, fields)

    def write_metrics(self, roots, lines, now):
        # Only publish counters. The HTTP sidecar has no drive mount.
        samples = []

        def gauge(key, value, drive=None):
            labels = f'site="{self.cfg.site}"'
            if drive:
                labels += f',drive="{drive}"'
            samples.append(f'family_storage_{key}{{{labels}}} {int(value)}\n')

        gauge("maintenance_observed_seconds", now)
        stats = btrfs("device", "stats", self.cfg.drive_root).stdout.splitlines()
        if not stats:
            raise ValueError("no device statistics")
        gauge("device_errors", sum(int(line.split()[-1]) for line in stats))
        disk = os.statvfs(self.cfg.drive_root)
        gauge("free_bytes", disk.f_bavail * disk.f_frsize)
        scrub = self.data["scrub"]
        last = scrub.get("lastSuccess") or 0
        gauge("scrub_success_seconds", last)
        gauge("scrub_problem", scrub.get("lastResult") == "errors" or
              scrub.get("lastFailure", 0) > last)
        for root, (_, _, fields) in zip(roots, lines):
            latest = fields["latestUnix"] or 0
            gauge("snapshot_seconds", latest, root.drive_id)
            gauge("snapshot_problem", fields["level"] == "warn" or
                  now - latest > 2 * root.interval, root.drive_id)
        path = os.environ["METRICS_FILE"]
        with open(path + ".tmp", "w") as f:
            f.writelines(samples)
        os.replace(path + ".tmp", path)


# ---------------------------------------------------------------------------
# The scheduler

class Runner:
    def __init__(self, cfg, guard_check=None):
        self.cfg = cfg
        self.guard_check = guard_check or self._guard_check
        self.retry_at = {}
        self.stopping = False

    def _guard_check(self):
        sys.path.insert(0, self.cfg.guard_module)
        import archive_guard
        guard_cfg = archive_guard.Config()
        guard_cfg.folders = [r.path for r in self.cfg.roots]
        return archive_guard.check(guard_cfg)

    def prepare(self):
        """Layout outside data/: snapshots/ for history (the archive group
        reads it), maintenance/ for this runner's state (root only)."""
        ensure_dir(self.cfg.path(SNAPSHOTS), 0o750)
        ensure_dir(self.cfg.path(SNAPSHOTS, INCOMING), 0o700)
        ensure_dir(self.cfg.path(MAINTENANCE), 0o700)
        ensure_dir(self.cfg.path(MAINTENANCE, SCRUB_STATE), 0o700)

    def cycle(self, status, scrubber, now):
        """Capture and prune every due root, then tend the scrub."""
        due = []
        for root in self.cfg.roots:
            names = snapshots_of(root, self.cfg)
            latest = names[-1][0] if names else None
            if root.due(latest, now) and now >= self.retry_at.get(root.path, 0):
                due.append(root)
        if due:
            scrubber.pause()
        for root in due:
            if self.stopping:
                break
            self.work(root, status, now)
        status.save()
        scrubber.tick(now)
        status.save()

    def work(self, root, status, now):
        s = status.root(root)
        s["lastAttempt"] = now
        try:
            name, removed = capture(root, self.cfg, now)
        except Exception as e:  # noqa: BLE001 - any failure suppresses the prune
            s.update(lastFailure=now, lastError=str(e)[:500], failures=s.get("failures", 0) + 1)
            self.retry_at[root.path] = now + min(self.cfg.retry, root.interval)
            log("archive capture failed; pruning suppressed", site=self.cfg.site,
                root=root.path, error=s["lastError"], level="warn")
            return
        s.update(lastSuccess=now, lastSnapshot=name, failures=0)
        s.pop("lastError", None)
        log("archive snapshot captured", site=self.cfg.site, root=root.path, snapshot=name,
            stagingRemoved=removed)
        try:
            pruned = prune(self.cfg, root)
        except Exception as e:  # noqa: BLE001
            s["pruneError"] = str(e)[:500]
            log("archive prune refused", site=self.cfg.site, root=root.path,
                error=s["pruneError"], level="warn")
            return
        s.pop("pruneError", None)
        s["lastPrune"] = now
        if pruned:
            log("archive snapshots pruned", site=self.cfg.site, root=root.path, deleted=pruned)

    def sleep_until(self, now):
        nxt = min([r.next_due(now) for r in self.cfg.roots] +
                  [now + 30] + [t for t in self.retry_at.values() if t > now])
        end = nxt + 1
        while not self.stopping and time.time() < end:
            time.sleep(min(1, max(0, end - time.time())))

    def run(self):
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "stopping", True))
        problems = self.guard_check()
        while problems and not self.stopping:
            log("drive not usable; waiting", site=self.cfg.site, problems=problems, level="warn")
            time.sleep(10)
            problems = self.guard_check()
        if self.stopping:
            return 0
        self.prepare()
        # One runner per drive, whatever starts it.
        lock = os.open(self.cfg.path(MAINTENANCE, LOCK_FILE), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        clean_incoming(self.cfg)
        status = Status(self.cfg)
        scrubber = Scrubber(self.cfg, status.data["scrub"])
        log("archive snapshots running", site=self.cfg.site,
            roots=[{"path": r.path, "policy": r.policy, "intervalSeconds": r.interval}
                   for r in self.cfg.roots])
        while not self.stopping:
            now = time.time()
            problems = self.guard_check()
            if problems:
                # The guard trips the site; do nothing to the drive meanwhile.
                scrubber.pause()
                log("drive not usable; holding", site=self.cfg.site, problems=problems,
                    level="warn")
                time.sleep(10)
                continue
            self.cycle(status, scrubber, now)
            scrubber.poll()
            status.save()
            status.report(self.cfg.roots, scrubber, time.time())
            self.sleep_until(time.time())
            scrubber.poll()
        scrubber.stop()
        status.save()
        log("archive snapshots stopped", site=self.cfg.site)
        return 0


def plan_all(cfg):
    for root in cfg.roots:
        try:
            plan = btrbk_plan(cfg, root)
            deletions = set(verified_deletions(cfg, root, plan))
            for path, _ in plan:
                print(f"{root.path}\t{'delete' if path in deletions else 'keep'}\t"
                      f"{os.path.basename(path)}")
        except PruneRefused as e:
            print(f"{root.path}\trefused\t{e}")
    return 0


def main(argv):
    if len(argv) != 2 or argv[1] not in ("run", "plan", "status"):
        print("usage: archive_snapshots.py run|plan|status", file=sys.stderr)
        return 2
    cfg = Config()
    if argv[1] == "plan":
        return plan_all(cfg)
    if argv[1] == "status":
        with open(cfg.path(MAINTENANCE, STATUS_FILE)) as f:
            print(f.read())
        return 0
    return Runner(cfg).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
