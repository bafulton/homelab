#!/usr/bin/env python3
"""Regression checks for the family-storage snapshot runner's key risks.

Each check guards a safety boundary (live data and history are never
deleted, history stays read-only) or an external contract (btrbk's retention
semantics and name-only selection). Everything else was validated live.

Builds the btrbk image from images/btrbk, renders the chart, and runs the
chart's own runner script, btrbk.conf, roots and guard against a Btrfs on a
loop device laid out by the guard's initializer. The container has no
network, and the runner runs as it does in the pod: root, gid 3000, only
SYS_ADMIN, FOWNER and DAC_OVERRIDE, no new privileges. libfaketime sets the
clock for the runner and btrbk together, for dated retention points across
month and year boundaries. Nothing touches the cluster or the real drives.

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
NESTED = "fixture/nested"   # separate fixture drive with a multi-component path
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
        values = yaml.safe_load(open(os.path.join(CHART, "values.yaml")))
        # Snapshot-only copies of the first drive. Service logins are unique
        # per drive, so the copies have none.
        values["drives"].append(dict(values["drives"][0], id="fixture-nested",
                                     path=NESTED, name="Fixture", services=[]))
        # Hourly control for the interrupted capture and staging scenarios.
        values["drives"].append(dict(values["drives"][0], id="control",
                                     path="control", name="Control", services=[]))
        with open(os.path.join(tmp, "fixture-values.yaml"), "w") as f:
            yaml.safe_dump({"drives": values["drives"],
                            "snapshots": {"sites": {"home": {"enabled": True}}}}, f)
        out = subprocess.run(["helm", "template", "family-storage", CHART, "-n", "family-storage",
                              "--include-crds", "-f", os.path.join(tmp, "fixture-values.yaml")],
                             check=True, capture_output=True, text=True).stdout
        docs = [d for d in yaml.safe_load_all(out) if d]
        cm = {d["metadata"]["name"]: d for d in docs if d["kind"] == "ConfigMap"}
        snap = cm["family-storage-snapshots"]["data"]
        for key in ("archive_snapshots.py", "btrbk.conf", "roots.json"):
            with open(os.path.join(tmp, key), "w") as f:
                f.write(snap[key])
        with open(os.path.join(tmp, "archive_guard.py"), "w") as f:
            f.write(cm["family-storage-guard-script"]["data"]["archive_guard.py"])
        with open(os.path.join(tmp, "directories.json"), "w") as f:
            json.dump(values["drives"] + [{"path": "state/syncthing"}], f)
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
    """Regression checks for the runner's key risks, one or two each."""
    global FSID
    FSID = G.read_fsid(DRIVE)
    gcfg = G.Config({"ARCHIVE_SITE": "home", "ARCHIVE_FILESYSTEM_UUID": FSID,
                     "ARCHIVE_DRIVE_ROOT": DRIVE, "ARCHIVE_OWNER": "3000:3000",
                     "ARCHIVE_DIRECTORIES": open(f"{FIX}/directories.json").read()})
    if G.initialize(gcfg):
        raise RuntimeError("the guard's initializer refused the scratch drive")
    T0 = ts("2026-12-01 00:00:30")
    for action in ("startup", "cycle"):
        rc, _, res = step(action, T0)
        if rc or not res:
            raise RuntimeError(f"runner {action} failed")

    # Safety: staging is removed from history by deleting inside a fresh
    # snapshot. A regression that follows a symlink, or works on the live
    # subvolume, deletes live data.
    write("archive/sub/.staging/partial", "half a file")
    write("archive/sub/kept.txt", "kept")
    os.symlink(os.path.join(DRIVE, "data", "archive"), os.path.join(DRIVE, "data", "control/.staging"))
    T1 = ts("2026-12-01 01:00:10")
    step("cycle", T1)
    snap = os.path.join(DRIVE, "snapshots/archive", name_of("archive", T1))
    record(os.path.exists(os.path.join(snap, "sub/kept.txt"))
           and not os.path.exists(os.path.join(snap, "sub/.staging")),
           "staging never reaches history")
    record(os.path.exists(os.path.join(DRIVE, "data/archive/sub/.staging/partial"))
           and os.path.exists(os.path.join(DRIVE, "data/archive/sub/kept.txt"))
           and os.path.islink(os.path.join(DRIVE, "snapshots/control", name_of("control", T1), ".staging")),
           "removing staging never touches live data, even through a symlink named .staging")

    # Safety: a failed capture must not shorten history.
    expired = [ts("2024-06-01 00:00:00"), ts("2024-06-02 00:00:00")]
    fixture_snapshots("control", expired)
    T2 = ts("2026-12-01 02:00:05")
    inc = os.path.join(DRIVE, "snapshots/.incoming")
    blockers = [os.path.join(inc, f"root-control.{name_of('x', T2 + d)[2:-5]}") for d in (0, 1, 2)]
    for b in blockers:
        open(b, "w").close()
    step("cycle", T2)
    record(all(name_of("control", t) in snaps("control") for t in expired),
           "a failed capture prunes nothing")
    for b in blockers:
        os.remove(b)

    # Safety, external contract: btrbk selects snapshots to delete by name
    # alone, so a snapshot of another subvolume under this root's name must
    # stop the prune.
    nold = ts("2024-06-01 00:00:00")
    fixture_snapshots(NESTED, [nold])
    decoy = os.path.join(DRIVE, "snapshots", NESTED, name_of("nested", ts("2024-07-01 00:00:00")))
    sh(f"btrfs -q subvolume snapshot -r {DRIVE}/data/control '{decoy}'")
    rc, _, res = step("cycle", ts("2026-12-01 03:00:10"))
    record(os.path.exists(decoy) and name_of("nested", nold) in snaps(NESTED)
           and "not a snapshot of" in (res["status"]["roots"][NESTED].get("pruneError") or ""),
           "a foreign snapshot under a root's name stops that root's prune; nothing is deleted")
    sh(f"btrfs -q subvolume delete '{decoy}'")

    # External contract: btrbk's retention semantics, which a btrbk upgrade
    # could change, against dated points across month and year boundaries.
    N = ts("2027-01-01 00:20:00")
    dated = {
        "archive": hours("2026-12-28 00:00:00", "2027-01-01 00:00:00")
                   + hours("2024-11-01 00:00:00", "2026-12-27 00:00:00", 86400),
        "backups/emilie/overleaf": hours("2020-11-01 00:00:00", "2027-01-01 00:00:00", 86400),
    }
    for path, times in dated.items():
        fixture_snapshots(path, times)
    rc, _, res = step("plan", N)
    plans = res["plans"]
    for path in dated:
        r = by_path[path]
        leaf = path.rsplit("/", 1)[-1]
        plan = plans[path]
        want = {name_of(leaf, t) for t in expected_keep(sorted(ts_of(n) for n in plan), N,
                                                         r["keep"], r["keepMin"])}
        got = {n for n, delete in plan.items() if not delete}
        record(got == want, f"policy {r['policy']} ({r['keep']}) keeps exactly its documented points"
               f" ({len(got)} of {len(plan)})",
               f"extra {sorted(got - want)[:4]} missing {sorted(want - got)[:4]}")
    rc, _, res = step("prune-all", N)
    record(rc == 0 and all(set(snaps(path)) == {n for n, d in plans[path].items() if not d}
                           for path in dated),
           "the prune deletes exactly the verified plan")

    # Safety: history is read-only to the archive user, as Samba serves it.
    sh(f"mkdir -p /ro && mount --bind {DRIVE}/snapshots /ro && mount -o remount,bind,ro /ro")
    rel = f"archive/{snaps('archive')[-1]}"
    record(as_user(f"cat /ro/{rel}/sub/kept.txt").stdout == "kept"
           and all(as_user(c).returncode != 0 for c in (
               f"echo x > /ro/{rel}/new.txt", f"rm /ro/{rel}/sub/kept.txt",
               f"echo x > {DRIVE}/snapshots/{rel}/new.txt", f"ls {DRIVE}/snapshots/.incoming"))
           and as_user(f"btrfs subvolume delete {DRIVE}/snapshots/{rel}").returncode != 0,
           "the archive user reads history but cannot change or delete it")
    sh("umount /ro")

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
