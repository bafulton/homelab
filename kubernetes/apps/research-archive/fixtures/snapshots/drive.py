#!/usr/bin/env python3
"""Disposable-Btrfs fixtures for the research-archive snapshot runner.

Builds the btrbk image from images/btrbk, renders the chart, and runs the
chart's own runner script, btrbk.conf, roots and guard against a loop-mounted
Btrfs laid out by the guard's initializer. The container has no network, and
the runner runs as it does in the pod: root, gid 3000, only SYS_ADMIN, FOWNER
and DAC_OVERRIDE, no new privileges. libfaketime sets the clock for the
runner and btrbk together, so dated fixtures exercise retention across month
and year boundaries. Nothing touches the cluster or the real drives.

    python3 fixtures/snapshots/drive.py            # from the chart directory

Needs Docker (privileged containers with loop devices), Helm and PyYAML.
Prints one PASS/FAIL line per check, exits nonzero on any failure, and leaves
nothing behind but the two local images.
"""
import datetime
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

CHART = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(CHART)))
IMAGE = "btrbk:fixture"
TEST_IMAGE = "btrbk:fixture-test"
DRIVE = "/archive/drive"
FIX = "/fixture"
UTC = datetime.timezone.utc
results = []


def record(ok, name, detail=""):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""), flush=True)
    return ok


# ---------------------------------------------------------------------------
# Host side

def host():
    import yaml
    subprocess.run(["docker", "build", "-q", "-t", IMAGE, os.path.join(REPO, "images", "btrbk")],
                   check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["docker", "build", "-q", "-t", TEST_IMAGE, "-"], check=True,
                   stdout=subprocess.DEVNULL,
                   input=f"FROM {IMAGE}\nRUN apk add --no-cache libfaketime setpriv util-linux-misc device-mapper losetup\n",
                   text=True)
    with tempfile.TemporaryDirectory() as tmp:
        out = subprocess.run(["helm", "template", "research-archive", CHART, "-n", "research-archive"],
                             check=True, capture_output=True, text=True).stdout
        docs = [d for d in yaml.safe_load_all(out) if d]
        cm = {d["metadata"]["name"]: d for d in docs if d["kind"] == "ConfigMap"}
        snap = cm["research-archive-snapshots"]["data"]
        for key in ("archive_snapshots.py", "btrbk.conf", "roots.json"):
            with open(os.path.join(tmp, key), "w") as f:
                f.write(snap[key])
        with open(os.path.join(tmp, "archive_guard.py"), "w") as f:
            f.write(cm["research-archive-guard-script"]["data"]["archive_guard.py"])
        values = yaml.safe_load(open(os.path.join(CHART, "values.yaml")))
        with open(os.path.join(tmp, "directories.json"), "w") as f:
            json.dump(values["directories"], f)
        shutil.copy(os.path.abspath(__file__), os.path.join(tmp, "drive.py"))
        proc = subprocess.run(["docker", "run", "--rm", "--init", "--privileged", "--network", "none",
                               "-v", f"{tmp}:{FIX}:ro", "-e", "FIXTURE_DEBUG=" + os.environ.get("FIXTURE_DEBUG", ""), "--entrypoint", "python3", TEST_IMAGE,
                               "-u", f"{FIX}/drive.py", "inside"])
    return proc.returncode


# ---------------------------------------------------------------------------
# Inside the container: the orchestrator (full root) and the runner steps

def sh(cmd, check=True):
    proc = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if check and proc.returncode:
        raise RuntimeError(f"{cmd}: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc


def ts(text):
    return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).timestamp()


def name_of(leaf, t):
    return f"{leaf}.{datetime.datetime.fromtimestamp(t, UTC):%Y%m%dT%H%M%S}+0000"


def runner_env(at=None, **extra):
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "TZ": "UTC",
           "ARCHIVE_SITE": "home", "ARCHIVE_FILESYSTEM_UUID": FSID,
           "ARCHIVE_FOLDERS": ",".join(r["path"] for r in ROOTS),
           "ARCHIVE_DRIVE_ROOT": DRIVE, "ARCHIVE_GUARD_MODULE": FIX,
           "SNAPSHOT_ROOTS": f"{FIX}/roots.json", "SNAPSHOT_BTRBK_CONFIG": f"{FIX}/btrbk.conf",
           "SNAPSHOT_SCRUB_INTERVAL": "1000000000000", "PYTHONDONTWRITEBYTECODE": "1"}
    if at is not None:
        env["LD_PRELOAD"] = "/usr/lib/faketime/libfaketime.so.1"
        env["FAKETIME"] = "@" + datetime.datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d %H:%M:%S")
        env["FAKETIME_DONT_FAKE_MONOTONIC"] = "1"
    env.update({k: str(v) for k, v in extra.items()})
    return env


# The runner's privileges in the pod.
SETPRIV = ["setpriv", "--reuid=0", "--regid=3000", "--clear-groups", "--inh-caps=-all",
           "--ambient-caps=-all", "--bounding-set=-all,+sys_admin,+fowner,+dac_override",
           "--no-new-privs"]


def step(action, at=None, args=None, **extra):
    """Run one runner step as the pod would; returns (rc, logs, result)."""
    proc = subprocess.run(SETPRIV + ["python3", "-u", f"{FIX}/drive.py", "step", action,
                                     json.dumps(args or {})],
                          capture_output=True, text=True, env=runner_env(at, **extra))
    logs, result = [], None
    for line in proc.stdout.splitlines():
        if line.startswith("RESULT "):
            result = json.loads(line[7:])
        elif line.startswith("{"):
            logs.append(json.loads(line))
    if (proc.returncode and not result) or os.environ.get("FIXTURE_DEBUG"):
        print(proc.stdout[-3000:], proc.stderr[-3000:], file=sys.stderr)
    return proc.returncode, logs, result


def runner_step(action, args):
    """In the restricted runner process."""
    sys.path.insert(0, FIX)
    import archive_snapshots as S
    cfg = S.Config()
    runner = S.Runner(cfg)
    out = {}
    if action == "startup":
        out["problems"] = runner.guard_check()
        if not out["problems"]:
            runner.prepare()
            S.clean_incoming(cfg)
    elif action == "cycle":
        status = S.Status(cfg)
        scrubber = S.Scrubber(cfg, status.data["scrub"])
        runner.cycle(status, scrubber, time.time())
        out["status"] = status.data
    elif action == "capture-twice":
        root = next(r for r in cfg.roots if r.path == args["root"])
        now = time.time()
        out["names"] = [S.capture(root, cfg, now)[0], S.capture(root, cfg, now)[0]]
    elif action == "plan":
        plans = {}
        for root in cfg.roots:
            plan = S.btrbk_plan(cfg, root)
            try:
                deletions = set(S.verified_deletions(cfg, root, plan))
                plans[root.path] = {os.path.basename(p): p in deletions for p, _ in plan}
            except S.PruneRefused as e:
                plans[root.path] = {"refused": str(e)}
        out["plans"] = plans
    elif action == "prune-all":
        out["deleted"] = {r.path: len(S.prune(cfg, r)) for r in cfg.roots}
    elif action == "scrub-with-capture":
        status = S.Status(cfg)
        scrubber = S.Scrubber(cfg, status.data["scrub"])
        paused = []
        original = scrubber.pause

        def pause():
            paused.append(scrubber.running())
            original()
        scrubber.pause = pause
        scrubber.tick(time.time())
        status.save()
        time.sleep(float(args.get("delay", 0.2)))
        runner.cycle(status, scrubber, time.time())
        while scrubber.poll():
            time.sleep(0.1)
        status.save()
        out.update(status=status.data, paused=paused)
    elif action == "scrub-start-and-die":
        status = S.Status(cfg)
        scrubber = S.Scrubber(cfg, status.data["scrub"])
        scrubber.tick(time.time())
        status.save()
        time.sleep(float(args.get("delay", 0.2)))
        os.kill(scrubber.proc.pid, signal.SIGKILL)
        scrubber.proc.wait()
        out["killed"] = True
    elif action == "scrub-finish":
        status = S.Status(cfg)
        scrubber = S.Scrubber(cfg, status.data["scrub"])
        scrubber.tick(time.time())
        while scrubber.poll():
            time.sleep(0.1)
        status.save()
        out["status"] = status.data
    print("RESULT " + json.dumps(out), flush=True)


def snaps(path):
    d = os.path.join(DRIVE, "snapshots", path)
    return sorted(n for n in os.listdir(d) if ".20" in n) if os.path.isdir(d) else []


def subvol(path):
    out = sh(f"btrfs subvolume show '{path}'").stdout
    info = {}
    for line in out.splitlines():
        k, sep, v = line.strip().partition(":")
        if sep:
            info[k.strip()] = v.strip()
    return info


def write(path, text, uid=3000):
    full = os.path.join(DRIVE, "data", path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as f:
        f.write(text)
    os.chown(full, uid, uid)


def as_user(cmd):
    """A shell command as uid/gid 3000 with no capabilities."""
    return subprocess.run(["setpriv", "--reuid=3000", "--regid=3000", "--clear-groups",
                           "--inh-caps=-all", "--bounding-set=-all", "--no-new-privs",
                           "sh", "-c", cmd], capture_output=True, text=True)


def fixture_snapshots(path, times):
    """Dated, read-only snapshots of a root, as earlier captures would be."""
    leaf = path.rsplit("/", 1)[-1]
    src = os.path.join(DRIVE, "data", path)
    dest = os.path.join(DRIVE, "snapshots", path)
    os.makedirs(dest, exist_ok=True)
    with open("/tmp/fixtures.sh", "w") as f:
        f.write("set -e\n" + "\n".join(
            f"btrfs -q subvolume snapshot -r '{src}' '{dest}/{name_of(leaf, t)}'" for t in times))
    sh("sh /tmp/fixtures.sh")


def hours(start, end, step=3600):
    t = ts(start)
    out = []
    while t <= ts(end):
        out.append(t)
        t += step
    return out


# Retention model: btrbk's documented semantics (btrbk.conf(5), "Retention
# Policy"), written out independently. Points nest: a daily point is the first
# of its day (from preserve_hour_of_day 0), a weekly point the first daily of
# its week (from preserve_day_of_week, Sunday), a monthly point the first
# weekly of its month, a yearly point the first monthly of its year; hourly
# points are the first of each hour. A tier "n<unit>" keeps the points of the
# current period and the n before it. snapshot_preserve_min keeps everything
# since the start of the hour (or day) n units back.
def expected_keep(times, now, keep, keep_min):
    times = sorted(times)
    kept = {times[-1]} if times else set()
    nowd = datetime.datetime.fromtimestamp(now, UTC)
    if keep_min != "latest":
        n, unit = int(keep_min[:-1]), keep_min[-1]
        base = nowd.replace(minute=0, second=0) if unit == "h" else \
            nowd.replace(hour=0, minute=0, second=0)
        horizon = base.timestamp() - n * {"h": 3600, "d": 86400}[unit]
        kept |= {t for t in times if t >= horizon}

    def dt(t):
        return datetime.datetime.fromtimestamp(t, UTC)

    def firsts(points, key):
        out = {}
        for t in points:
            out.setdefault(key(dt(t)), t)
        return out

    def week(d):
        return (d.date() - datetime.timedelta(days=(d.weekday() + 1) % 7)).toordinal()

    hourly = firsts(times, lambda d: (d.year, d.month, d.day, d.hour))
    daily = firsts(times, lambda d: d.date().toordinal())
    weekly = firsts(sorted(daily.values()), week)
    monthly = firsts(sorted(weekly.values()), lambda d: (d.year, d.month))
    yearly = firsts(sorted(monthly.values()), lambda d: d.year)
    ago = {
        "h": lambda k: int((nowd.replace(minute=0, second=0)
                            - datetime.datetime(*k, tzinfo=UTC)).total_seconds() // 3600),
        "d": lambda k: nowd.date().toordinal() - k,
        "w": lambda k: (week(nowd) - k) // 7,
        "m": lambda k: (nowd.year - k[0]) * 12 + nowd.month - k[1],
        "y": lambda k: nowd.year - k,
    }
    tiers = {"h": hourly, "d": daily, "w": weekly, "m": monthly, "y": yearly}
    for tier in keep.split():
        n, unit = int(tier[:-1]), tier[-1]
        kept |= {t for k, t in tiers[unit].items() if ago[unit](k) <= n}
    return kept


def inside():
    global FSID, ROOTS
    sys.path.insert(0, FIX)
    import archive_guard as G
    ROOTS = json.load(open(f"{FIX}/roots.json"))
    by_path = {r["path"]: r for r in ROOTS}
    try:
        # dm over a loop device, as the real drive is dm-crypt over a
        # partition: the guard checks the dm device's backing link.
        sh("truncate -s 6G /tmp/drive.img && L=$(losetup -f --show /tmp/drive.img)"
           " && dmsetup create archive-fixture --table \"0 $(blockdev --getsz $L) linear $L 0\""
           f" && mkfs.btrfs -q -f /dev/mapper/archive-fixture && mkdir -p {DRIVE}"
           f" && mount /dev/mapper/archive-fixture {DRIVE}")
        return scenarios(G, by_path)
    finally:
        # Loop and dm devices outlive the container in the Docker VM's kernel.
        sh("pkill -f 'btrfs scrub'", check=False)
        mounts = [line.split()[1] for line in open("/proc/mounts")
                  if line.split()[0] in ("/dev/mapper/archive-fixture", "/dev/dm-0")]
        for m in reversed(mounts):
            sh(f"umount '{m}'", check=False)
        # The kernel can hold the device for a while after the last unmount;
        # a deferred removal completes once it lets go.
        for _ in range(10):
            if sh("dmsetup remove archive-fixture", check=False).returncode == 0:
                break
            time.sleep(1)
        else:
            sh("dmsetup remove --deferred archive-fixture", check=False)
        sh("losetup -D", check=False)


def scenarios(G, by_path):
    global FSID
    FSID = G.read_fsid(DRIVE)
    gcfg = G.Config({"ARCHIVE_SITE": "home", "ARCHIVE_FILESYSTEM_UUID": FSID,
                     "ARCHIVE_DRIVE_ROOT": DRIVE, "ARCHIVE_OWNER": "3000:3000",
                     "ARCHIVE_DIRECTORIES": open(f"{FIX}/directories.json").read()})
    record(G.initialize(gcfg) == [], "the guard's initializer lays out the scratch drive")
    hourly = [r["path"] for r in ROOTS if r["interval"] == 3600]
    daily = [r["path"] for r in ROOTS if r["interval"] == 86400]

    # --- Startup layout ----------------------------------------------------
    T0 = ts("2026-12-01 00:00:30")
    rc, logs, res = step("startup", T0)
    record(rc == 0 and res["problems"] == [], "the guard's check passes for the runner", res)
    st = {p: os.stat(os.path.join(DRIVE, p)) for p in ("snapshots", "snapshots/.incoming", "maintenance")}
    record(oct(st["snapshots"].st_mode & 0o777) == "0o750" and st["snapshots"].st_gid == 3000,
           "snapshots/ is 0750, group 3000 (the archive group reads history)")
    record(oct(st["snapshots/.incoming"].st_mode & 0o777) == "0o700"
           and oct(st["maintenance"].st_mode & 0o777) == "0o700",
           "snapshots/.incoming and maintenance/ are root-only")

    # --- Two captures, UTC names, schedule ---------------------------------
    rc, logs, res = step("cycle", T0)
    names = {r["path"]: snaps(r["path"]) for r in ROOTS}
    record(rc == 0 and all(names[p] == [name_of(p.rsplit("/", 1)[-1], T0)] for p in names),
           "first cycle captures every root once, named <leaf>.<UTC time>+0000",
           names["archive"])
    good = True
    for r in ROOTS:
        info = subvol(os.path.join(DRIVE, "snapshots", r["path"], names[r["path"]][0]))
        src = subvol(os.path.join(DRIVE, "data", r["path"]))
        good &= "readonly" in info["Flags"] and info["Parent UUID"] == src["UUID"]
    record(good, "each snapshot is read-only and a snapshot of its own root's subvolume")
    record(os.listdir(os.path.join(DRIVE, "snapshots", ".incoming")) == [],
           "nothing is left in snapshots/.incoming")
    rc, logs, res = step("cycle", ts("2026-12-01 00:05:00"))
    record(all(len(snaps(r["path"])) == 1 for r in ROOTS), "no capture before a root is due")
    rc, logs, res = step("cycle", ts("2026-12-01 00:15:05"))
    record([r["path"] for r in ROOTS if len(snaps(r["path"])) == 2] == ["archive/active-research"],
           "at 00:15 only the 15-minute root is due")

    # --- Content: staging, nesting, symlinks --------------------------------
    write("archive/notes.txt", "v1")
    write("archive/gone.txt", "soon deleted")
    write("archive/active-research/data.csv", "1,2,3")
    write("archive/sub/.staging/partial", "half a file")
    write("archive/sub/kept.txt", "kept")
    write("backups/google/.staging/run1/part.bin", "partial export")
    write("backups/google/2026-12-01/export.zip", "finished export")
    os.symlink(os.path.join(DRIVE, "data", "archive"), os.path.join(DRIVE, "data", "backups/github/.staging"))
    T1 = ts("2026-12-01 01:00:10")
    rc, logs, res = step("cycle", T1)
    snap = os.path.join(DRIVE, "snapshots", "archive", name_of("archive", T1))
    record(rc == 0 and os.path.isdir(snap), "the hourly capture at 01:00 exists")
    record(open(os.path.join(snap, "notes.txt")).read() == "v1"
           and os.path.exists(os.path.join(snap, "sub", "kept.txt")),
           "the archive snapshot holds the archive's files")
    record(not os.path.exists(os.path.join(snap, "sub", ".staging")),
           "staging is absent from history (archive/sub/.staging)")
    record(os.path.exists(os.path.join(DRIVE, "data/archive/sub/.staging/partial")),
           "live staging is untouched")
    stub = os.path.join(snap, "active-research")
    record(os.path.isdir(stub) and os.listdir(stub) == [],
           "a nested policy root is an empty directory in its parent's snapshot")
    ar = os.path.join(DRIVE, "snapshots", "archive/active-research", name_of("active-research", T1))
    record(open(os.path.join(ar, "data.csv")).read() == "1,2,3",
           "the nested root's own history holds its files (snapshots/archive/active-research)")
    gh = os.path.join(DRIVE, "snapshots", "backups/github", name_of("github", T1))
    record(os.path.islink(os.path.join(gh, ".staging"))
           and os.path.exists(os.path.join(DRIVE, "data/archive/notes.txt")),
           "a symlink named .staging is kept as a link, never followed or emptied")
    record(any(l.get("msg") == "archive snapshot captured" and l.get("root") == "archive"
               and l.get("stagingRemoved") == 1 for l in logs),
           "the capture log reports the staging it removed")
    record(sorted(r["path"] for r in ROOTS if len(snaps(r["path"])) == 2) == sorted(hourly)
           and len(snaps("archive/active-research")) == 3,
           "at 01:00 the hourly and 15-minute roots are due, the daily ones not")

    # --- Overwrite and delete ------------------------------------------------
    write("archive/notes.txt", "v2")
    os.remove(os.path.join(DRIVE, "data/archive/gone.txt"))
    T2 = ts("2026-12-01 02:00:10")
    step("cycle", T2)
    old = os.path.join(DRIVE, "snapshots/archive", name_of("archive", T1))
    new = os.path.join(DRIVE, "snapshots/archive", name_of("archive", T2))
    record(open(os.path.join(old, "notes.txt")).read() == "v1"
           and os.path.exists(os.path.join(old, "gone.txt")),
           "after an overwrite and a delete, the earlier snapshot still has v1 and the deleted file")
    record(open(os.path.join(new, "notes.txt")).read() == "v2"
           and not os.path.exists(os.path.join(new, "gone.txt")),
           "the later snapshot has the new state")

    T3 = ts("2026-12-02 00:00:20")
    step("cycle", T3)
    g = os.path.join(DRIVE, "snapshots/backups/google", name_of("google", T3))
    record(os.path.exists(os.path.join(g, "2026-12-01/export.zip"))
           and not os.path.exists(os.path.join(g, ".staging")),
           "a daily backup snapshot keeps published output and drops its .staging")

    # --- Missed ticks ---------------------------------------------------------
    before = {p: len(snaps(p)) for p in hourly}
    T4 = ts("2026-12-02 05:30:00")
    step("cycle", T4)
    record(all(len(snaps(p)) == before[p] + 1 for p in hourly),
           "after five missed hours, one catch-up capture per hourly root, no backfill")
    rc, logs, res = step("capture-twice", ts("2026-12-02 05:31:00"), {"root": "backups/bitwarden"})
    record(rc == 0 and len(set(res["names"])) == 2,
           "two captures in one second get distinct names", res and res["names"])

    # --- Interrupted capture --------------------------------------------------
    inc = os.path.join(DRIVE, "snapshots/.incoming")
    sh(f"btrfs -q subvolume snapshot {DRIVE}/data/archive {inc}/root-archive.20261202T053000")
    os.mkdir(os.path.join(inc, "mystery"))
    rc, logs, res = step("startup", T4)
    record(sorted(os.listdir(inc)) == ["mystery"],
           "startup removes an interrupted capture and keeps an unknown entry")
    record(any(l.get("level") == "warn" and l.get("entry") == "mystery" for l in logs),
           "the unknown entry is reported")
    os.rmdir(os.path.join(inc, "mystery"))

    # --- Failed capture suppresses pruning ------------------------------------
    old_overleaf = [ts("2024-06-01 00:00:00"), ts("2024-06-02 00:00:00")]
    fixture_snapshots("backups/overleaf", old_overleaf)
    T5 = ts("2026-12-02 06:00:05")
    blockers = [os.path.join(inc, f"root-backups-overleaf.{name_of('x', T5 + d)[2:-5]}") for d in (0, 1, 2)]
    for b in blockers:
        open(b, "w").close()
    rc, logs, res = step("cycle", T5)
    s = res["status"]["roots"]["backups/overleaf"]
    record(all(name_of("overleaf", t) in snaps("backups/overleaf") for t in old_overleaf)
           and s.get("lastFailure") and s.get("failures") == 1,
           "a failed capture records the failure and prunes nothing", s.get("lastError"))
    record(any(l.get("msg") == "archive capture failed; pruning suppressed" for l in logs),
           "the failure is logged as suppressing the prune")
    record(len(snaps("backups/zotero")) == before["backups/zotero"] + 2,
           "other roots still capture during that cycle")
    for b in blockers:
        os.remove(b)
    rc, logs, res = step("cycle", ts("2026-12-02 06:10:00"))
    s = res["status"]["roots"]["backups/overleaf"]
    record(not any(name_of("overleaf", t) in snaps("backups/overleaf") for t in old_overleaf)
           and s.get("failures") == 0 and "lastError" not in s,
           "the next good capture recovers and prunes the expired points")

    # --- A snapshot of another root under this root's name ---------------------
    zold = ts("2024-06-01 00:00:00")
    fixture_snapshots("backups/zotero", [zold])
    decoy = os.path.join(DRIVE, "snapshots/backups/zotero", name_of("zotero", ts("2024-07-01 00:00:00")))
    sh(f"btrfs -q subvolume snapshot -r {DRIVE}/data/backups/github '{decoy}'")
    rc, logs, res = step("cycle", ts("2026-12-02 07:00:10"))
    s = res["status"]["roots"]["backups/zotero"]
    record(os.path.exists(decoy) and name_of("zotero", zold) in snaps("backups/zotero")
           and "not a snapshot of backups/zotero" in (s.get("pruneError") or ""),
           "btrbk plans to delete a foreign snapshot by name; the runner refuses and deletes nothing",
           s.get("pruneError"))
    sh(f"btrfs -q subvolume delete '{decoy}'")
    rc, logs, res = step("cycle", ts("2026-12-02 08:00:10"))
    s = res["status"]["roots"]["backups/zotero"]
    record(name_of("zotero", zold) not in snaps("backups/zotero") and "pruneError" not in s,
           "with the foreign snapshot gone, pruning resumes")

    # --- Retention against dated fixtures ---------------------------------------
    N = ts("2027-01-01 00:20:00")
    plans_fixtures = {
        "archive/active-research": hours("2026-12-29 00:00:00", "2027-01-01 00:15:00", 900),
        "archive": hours("2026-12-28 00:00:00", "2027-01-01 00:00:00")
                   + hours("2024-11-01 00:00:00", "2026-12-27 00:00:00", 86400),
        "archive/completed-projects": hours("2024-11-01 00:00:00", "2027-01-01 00:00:00", 86400),
        "backups/google": hours("2020-11-01 00:00:00", "2027-01-01 00:00:00", 86400),
    }
    for path, times in plans_fixtures.items():
        fixture_snapshots(path, times)
    rc, logs, res = step("plan", N)
    for path, times in plans_fixtures.items():
        r = by_path[path]
        leaf = path.rsplit("/", 1)[-1]
        plan = res["plans"][path]
        everything = sorted(set(times) | {ts_of(n) for n in plan})
        want = {name_of(leaf, t) for t in expected_keep(everything, N, r["keep"], r["keepMin"])}
        got = {n for n, delete in plan.items() if not delete}
        record(got == want, f"{path} ({r['policy']}: keep {r['keep']}, min {r['keepMin']}) keeps"
               f" exactly the policy's points ({len(got)} of {len(plan)})",
               f"extra {sorted(got - want)[:4]} missing {sorted(want - got)[:4]}")
    p = res["plans"]
    record(not p["archive"][name_of("archive", ts("2026-12-31 23:00:00"))]
           and not p["archive"][name_of("archive", ts("2027-01-01 00:00:00"))]
           and not p["archive"][name_of("archive", ts("2026-12-06 00:00:00"))]
           and not p["archive"][name_of("archive", ts("2025-02-02 00:00:00"))]
           and p["archive"][name_of("archive", ts("2025-02-01 00:00:00"))]
           and p["archive"][name_of("archive", ts("2024-12-01 00:00:00"))],
           "month and year boundaries: the last hour of 2026 and 1 January stay; a month's point"
           " is its first Sunday (6 December, 2 February 2025); December 2024 is past 24 months")
    ar = p["archive/active-research"]
    record(all(not ar[name_of("active-research", t)]
               for t in plans_fixtures["archive/active-research"] if t >= N - 86400)
           and all(ar[name_of("active-research", t)]
                   for t in plans_fixtures["archive/active-research"]
                   if t < N - 90000 and datetime.datetime.fromtimestamp(t, UTC).minute != 0),
           "active: every 15-minute point for at least 24 hours, then only the first of each hour")
    gp = p["backups/google"]
    record(not gp[name_of("google", ts("2023-01-01 00:00:00"))]
           and gp[name_of("google", ts("2021-06-06 00:00:00"))]
           and not gp[name_of("google", ts("2026-02-01 00:00:00"))]
           and gp[name_of("google", ts("2026-01-01 00:00:00"))],
           "exports: yearly points (each year's first Sunday) for 5 years, monthly for 12")
    record(all(len(plan) >= 1 and not plan[sorted(plan)[-1]] for plan in p.values()
               if "refused" not in plan),
           "every root keeps its newest point")

    rc, logs, res = step("prune-all", N)
    record(rc == 0 and all(set(snaps(path)) == {n for n, d in p[path].items() if not d}
                           for path in plans_fixtures),
           "pruning at that time deletes exactly the verified plan", res)
    record(all(len(snaps(r["path"])) >= 1 for r in ROOTS), "no root lost its history")

    # --- Read-only access ---------------------------------------------------------
    sh(f"mkdir -p /ro && mount --bind {DRIVE}/snapshots /ro && mount -o remount,bind,ro /ro")
    rel = f"archive/{snaps('archive')[-1]}"
    r1 = as_user(f"cat /ro/{rel}/notes.txt")
    record(r1.returncode == 0 and r1.stdout == "v2", "the archive user reads history through a read-only mount",
           r1.stderr.strip())
    tries = {"write": f"echo x > /ro/{rel}/new.txt", "delete": f"rm /ro/{rel}/notes.txt",
             "rename": f"mv /ro/{rel}/notes.txt /ro/{rel}/moved.txt",
             "snapshot delete": f"btrfs subvolume delete /ro/{rel}"}
    record(all(as_user(c).returncode != 0 for c in tries.values()),
           "the archive user cannot write, delete or rename in history, or delete a snapshot")
    direct = f"{DRIVE}/snapshots/{rel}"
    w = as_user(f"echo x > {direct}/new.txt")
    record(w.returncode != 0 and "Read-only" in w.stderr,
           "even through a writable path, a snapshot refuses writes from its files' owner", w.stderr.strip())
    w = sh(f"echo x > {direct}/new.txt", check=False)
    record(w.returncode != 0 and "Read-only" in w.stderr, "and from full root")
    record(as_user(f"ls {DRIVE}/snapshots/.incoming").returncode != 0
           and as_user(f"ls {DRIVE}/maintenance").returncode != 0,
           "the archive user cannot see incoming captures or the runner's state")
    sh("umount /ro")

    # --- Scrub ----------------------------------------------------------------------
    sh(f"dd if=/dev/zero of={DRIVE}/data/archive/big.bin bs=1M count=2500 status=none && sync")
    S1 = ts("2027-01-01 01:00:30")
    rc, logs, res = step("scrub-with-capture", S1, {"delay": 0.3}, SNAPSHOT_SCRUB_INTERVAL=30 * 86400)
    sc = res["status"]["scrub"] if res else {}
    record(rc == 0 and res["paused"] and res["paused"][0] is True,
           "a capture due during a scrub pauses the running scrub first", res and res["paused"])
    record(name_of("archive", S1) in snaps("archive"), "the capture ran during the paused scrub")
    record(sc.get("lastResult") == "ok" and sc.get("lastSuccess") and "current" not in sc,
           "the scrub resumed and finished without errors", sc.get("lastErrors"))
    record(sc.get("lastBytes", 0) >= 2500 * 2**20,
           "the scrub covered all data across its segments", sc.get("lastBytes"))
    rc, logs, res = step("cycle", ts("2027-01-01 01:10:00"), SNAPSHOT_SCRUB_INTERVAL=30 * 86400)
    record(not any(l.get("msg") == "archive scrub started" for l in logs),
           "no new scrub while the last success is recent")

    rc, logs, res = step("scrub-start-and-die", ts("2027-02-15 00:00:00"), {"delay": 0.3},
                         SNAPSHOT_SCRUB_INTERVAL=30 * 86400)
    st = json.load(open(f"{DRIVE}/maintenance/snapshots.json"))["scrub"]
    record(rc == 0 and "current" in st, "a scrub killed with its pod leaves its progress on the drive")
    rc, logs, res = step("scrub-finish", ts("2027-02-15 00:10:00"), SNAPSHOT_SCRUB_INTERVAL=30 * 86400,
                         SNAPSHOT_RETRY=0)
    sc = res["status"]["scrub"] if res else {}
    record(sc.get("lastResult") == "ok" and sc.get("lastSuccess", 0) >= ts("2027-02-15 00:00:00")
           and not any("starting over" in l.get("msg", "") for l in logs),
           "the next runner resumes the scrub from the drive and finishes it", sc.get("lastFailureReason"))

    # --- The real loop: no network, a lock, SIGTERM ---------------------------------------
    env = runner_env(SNAPSHOT_HEARTBEAT=300)
    p1 = subprocess.Popen(SETPRIV + ["python3", "-u", f"{FIX}/archive_snapshots.py", "run"],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
    time.sleep(4)
    p2 = subprocess.Popen(SETPRIV + ["python3", "-u", f"{FIX}/archive_snapshots.py", "run"],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
    time.sleep(4)
    p1.send_signal(signal.SIGTERM)
    out1, _ = p1.communicate(timeout=60)
    time.sleep(3)
    p2.send_signal(signal.SIGTERM)
    out2, _ = p2.communicate(timeout=60)
    l1 = [json.loads(l) for l in out1.splitlines() if l.startswith("{")]
    l2 = [json.loads(l) for l in out2.splitlines() if l.startswith("{")]
    beats = [l for l in l1 if l["msg"] == "archive snapshot"]
    record(any(l["msg"] == "archive snapshots running" for l in l1)
           and {l["root"] for l in beats} == set(by_path)
           and all({"lastSuccessUnix", "latestUnix", "path", "state", "intervalSeconds"} <= set(l)
                   for l in beats)
           and any(l["msg"] == "archive scrub" for l in l1),
           "the loop runs with no network and reports every root and the scrub",
           [l["msg"] for l in l1][:12])
    record(any(l["msg"] == "archive snapshots stopped" for l in l1), "SIGTERM stops it cleanly")
    first_running = [l for l in l2 if l["msg"] == "archive snapshots running"]
    record(bool(first_running) and datetime.datetime.fromisoformat(first_running[0]["time"]).timestamp()
           > datetime.datetime.fromisoformat([l for l in l1 if l["msg"] == "archive snapshots stopped"][0]["time"]).timestamp(),
           "a second runner on the same drive waits for the lock until the first stops")

    print(f"\n{sum(results)}/{len(results)} checks passed", flush=True)
    return 0 if all(results) else 1


def ts_of(name):
    stamp = name.rsplit(".", 1)[1][:-5]
    return datetime.datetime.strptime(stamp, "%Y%m%dT%H%M%S").replace(tzinfo=UTC).timestamp()


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "inside":
        sys.exit(inside())
    if len(sys.argv) >= 2 and sys.argv[1] == "step":
        runner_step(sys.argv[2], json.loads(sys.argv[3]))
        sys.exit(0)
    sys.exit(host())
