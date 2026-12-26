#!/usr/bin/env python3
"""Archive drive guard and one-time initializer.

Every consumer of an archive drive runs `watch` as a native sidecar with a
shared process namespace. Its consumers start only after the drive passes the
identity check, and it stops them if the drive later fails:

  check  - verify the drive once and exit 0 (healthy) or 1.
  watch  - wait for a healthy, enabled drive, mark the pod ready, then keep
           checking. On a failure, freeze every consumer process (SIGSTOP),
           latch the site as tripped (locally and in the guard ConfigMap),
           and keep consumers frozen until an operator inspects the drive,
           re-enables the site and restarts the pod.
  init   - lay out a blank, freshly formatted drive: identity marker, the
           `data` subvolume, configured directories and their folder markers,
           ownership. Refuses anything that is not empty.
  extend - add newly configured directories to a healthy, enabled drive.
           Refuses a populated path without its marker, or a wrong marker.

A drive is healthy when all of these hold:
  - the drive root is a Btrfs mount of the filesystem's top level, read-write
    at the filesystem level (Btrfs turns read-only after a write error)
  - the filesystem UUID (BTRFS_IOC_FS_INFO) is the expected one
  - every backing block device is still present and has no recorded errors
  - .archive-identity at the top level names this site and filesystem
  - each folder the consumer uses carries a matching .archive-folder marker

Configuration comes from the environment; see the chart README.
"""
import datetime
import fcntl
import json
import os
import signal
import ssl
import struct
import sys
import time
import urllib.error
import urllib.request
import uuid

IDENTITY_FILE = ".archive-identity"
FOLDER_FILE = ".archive-folder"
DATA_SUBVOLUME = "data"
ENABLED = "enabled"

# _IOR(0x94, 31, struct btrfs_ioctl_fs_info_args), 1024 bytes
BTRFS_IOC_FS_INFO = (2 << 30) | (1024 << 16) | (0x94 << 8) | 31
# _IOW(0x94, 14, struct btrfs_ioctl_vol_args), 4096 bytes
BTRFS_IOC_SUBVOL_CREATE = (1 << 30) | (4096 << 16) | (0x94 << 8) | 14

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"


def read_text(path):
    with open(path) as f:
        return f.read()


def log(message, **fields):
    record = {"time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "msg": message, **fields}
    print(json.dumps(record), flush=True)


class Config:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.site = env.get("ARCHIVE_SITE", "")
        self.drive_root = env.get("ARCHIVE_DRIVE_ROOT", "/archive/drive")
        self.filesystem = env.get("ARCHIVE_FILESYSTEM_UUID", "").lower()
        self.folders = [f for f in env.get("ARCHIVE_FOLDERS", "").split(",") if f]
        self.state_dir = env.get("ARCHIVE_STATE_DIR", "/run/archive-guard")
        self.configmap = env.get("ARCHIVE_GUARD_CONFIGMAP", "")
        self.namespace = env.get("ARCHIVE_NAMESPACE", "")
        self.interval = float(env.get("ARCHIVE_INTERVAL", "10"))
        self.pod_name = env.get("ARCHIVE_POD_NAME", "")
        self.pod_uid = env.get("ARCHIVE_POD_UID", "")
        self.mountinfo = env.get("ARCHIVE_MOUNTINFO", "/proc/self/mountinfo")
        self.sysfs = env.get("ARCHIVE_SYSFS", "/sys/fs/btrfs")
        self.directories = json.loads(env.get("ARCHIVE_DIRECTORIES", "[]"))
        owner = env.get("ARCHIVE_OWNER", "")
        self.owner = tuple(int(x) for x in owner.split(":")) if owner else None

    def validate(self):
        problems = []
        if not self.site:
            problems.append("ARCHIVE_SITE is not set")
        try:
            if str(uuid.UUID(self.filesystem)) != self.filesystem:
                raise ValueError
        except ValueError:
            problems.append("ARCHIVE_FILESYSTEM_UUID is not a lowercase UUID")
        return problems


# ---------------------------------------------------------------------------
# Identity

def find_mount(mountinfo_path, mount_point):
    """The last mountinfo entry for mount_point, as a dict, or None."""
    found = None
    with open(mountinfo_path) as f:
        for line in f:
            pre, _, post = line.rstrip("\n").partition(" - ")
            fields, tail = pre.split(), post.split()
            if len(fields) < 6 or len(tail) < 3:
                continue
            if fields[4] == mount_point:
                found = {"root": fields[3], "options": fields[5].split(","),
                         "fstype": tail[0], "source": tail[1],
                         "super": tail[2].split(",")}
    return found


def read_fsid(path):
    """The Btrfs filesystem UUID of the filesystem holding path."""
    buf = bytearray(1024)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.ioctl(fd, BTRFS_IOC_FS_INFO, buf)
    finally:
        os.close(fd)
    return str(uuid.UUID(bytes=bytes(buf[16:32])))


def device_problems(sysfs, fsid):
    """Missing backing devices or nonzero error counters for the filesystem."""
    base = os.path.join(sysfs, fsid)
    if not os.path.isdir(base):
        return [f"no Btrfs sysfs entry for {fsid}"]
    problems = []
    devices = os.listdir(os.path.join(base, "devices"))
    if not devices:
        problems.append("filesystem lists no devices")
    for name in devices:
        dev = os.path.join(base, "devices", name)
        if not os.path.exists(dev):
            problems.append(f"device {name} is gone")
            continue
        slaves = os.path.join(dev, "slaves")
        # The archive's dm-crypt device has exactly one backing partition.
        # When the drive is unplugged, the kernel either leaves that link
        # dangling or removes it, so both mean the drive is gone.
        if os.path.isdir(slaves):
            backing = os.listdir(slaves)
            if not backing:
                problems.append(f"device {name} has no backing device")
            for slave in backing:
                if not os.path.exists(os.path.join(slaves, slave)):
                    problems.append(f"device {name} lost its backing device {slave}")
    devinfo = os.path.join(base, "devinfo")
    for devid in sorted(os.listdir(devinfo)) if os.path.isdir(devinfo) else []:
        path = os.path.join(devinfo, devid, "error_stats")
        try:
            words = read_text(path).split()
        except OSError as e:
            problems.append(f"cannot read error counters for device {devid}: {e}")
            continue
        counters = dict(zip(words[0::2], (int(v) for v in words[1::2])))
        bad = {k: v for k, v in counters.items() if v}
        if bad:
            problems.append(f"device {devid} has recorded errors: {bad}")
    return problems


def read_marker(path):
    values = {}
    with open(path) as f:
        for line in f:
            key, sep, value = line.strip().partition("=")
            if sep:
                values[key] = value
    return values


def check(cfg, require_markers=True):
    """Problems with the drive; empty when it is healthy."""
    problems = cfg.validate()
    if problems:
        return problems
    root = cfg.drive_root
    if not os.path.isdir(root):
        return [f"{root} does not exist"]
    mount = find_mount(cfg.mountinfo, root)
    if mount is None:
        return [f"{root} is not a mount point (the drive is not mounted)"]
    if mount["fstype"] != "btrfs":
        return [f"{root} is {mount['fstype']}, not btrfs"]
    if mount["root"] != "/":
        return [f"{root} mounts {mount['root']} rather than the filesystem top level"]
    if "rw" not in mount["super"]:
        problems.append("the filesystem is read-only (Btrfs stops writing after an error)")
    try:
        fsid = read_fsid(root)
    except OSError as e:
        return problems + [f"cannot read the filesystem UUID: {e}"]
    if fsid != cfg.filesystem:
        return problems + [f"filesystem {fsid} is mounted, expected {cfg.filesystem}"]
    problems += device_problems(cfg.sysfs, fsid)
    if not require_markers:
        return problems
    try:
        identity = read_marker(os.path.join(root, IDENTITY_FILE))
    except OSError as e:
        return problems + [f"cannot read {IDENTITY_FILE}: {e}"]
    if identity.get("site") != cfg.site:
        problems.append(f"drive belongs to site {identity.get('site')!r}, not {cfg.site!r}")
    if identity.get("filesystem") != cfg.filesystem:
        problems.append(f"{IDENTITY_FILE} names filesystem {identity.get('filesystem')!r}")
    for folder in cfg.folders:
        path = os.path.join(root, DATA_SUBVOLUME, folder, FOLDER_FILE)
        try:
            marker = read_marker(path)
        except OSError as e:
            problems.append(f"folder {folder}: cannot read {FOLDER_FILE}: {e}")
            continue
        if marker.get("path") != folder:
            problems.append(f"folder {folder}: marker names {marker.get('path')!r}")
    return problems


# ---------------------------------------------------------------------------
# Latch: a local file in the pod, plus the site's key in the guard ConfigMap,
# which outlives the pod. Only an operator sets the key back to "enabled".

class Cluster:
    def __init__(self, cfg):
        self.cfg = cfg
        host = os.environ.get("KUBERNETES_SERVICE_HOST", "")
        port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        self.url = (f"https://{host}:{port}/api/v1/namespaces/{cfg.namespace}"
                    f"/configmaps/{cfg.configmap}")

    def _request(self, method, body=None, content_type=None, url=None):
        token = read_text(os.path.join(SA_DIR, "token")).strip()
        ctx = ssl.create_default_context(cafile=os.path.join(SA_DIR, "ca.crt"))
        req = urllib.request.Request(url or self.url, method=method,
                                     data=None if body is None else json.dumps(body).encode())
        req.add_header("Authorization", f"Bearer {token}")
        if content_type:
            req.add_header("Content-Type", content_type)
        with urllib.request.urlopen(req, context=ctx, timeout=10) as resp:
            return json.load(resp)

    def delete_pod(self, name, uid):
        """Delete this pod, and only this instance of it (UID precondition).
        Returns once it is deleted or already gone."""
        url = self.url.split("/configmaps/")[0] + f"/pods/{name}"
        body = {"apiVersion": "v1", "kind": "DeleteOptions", "gracePeriodSeconds": 5,
                "preconditions": {"uid": uid}}
        try:
            self._request("DELETE", body, "application/json", url=url)
        except urllib.error.HTTPError as e:
            # 404: already gone; 409: the name now belongs to another pod.
            if e.code not in (404, 409):
                raise

    def state(self):
        """The site's latch value; None when the ConfigMap or key is missing."""
        try:
            data = self._request("GET").get("data") or {}
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise
        return data.get(self.cfg.site)

    def set_state(self, value, create=False):
        patch = {"data": {self.cfg.site: value}}
        try:
            self._request("PATCH", patch, "application/merge-patch+json")
        except urllib.error.HTTPError as e:
            if e.code != 404 or not create:
                raise
            body = {"apiVersion": "v1", "kind": "ConfigMap",
                    "metadata": {"name": self.cfg.configmap}, **patch}
            self._request("POST", body, "application/json", url=self.url.rsplit("/", 1)[0])


def _cgroup(pid):
    try:
        return read_text(f"/proc/{pid}/cgroup")
    except OSError:
        return None


def consumer_pids():
    """Processes of the pod's other containers: not the sandbox, not this
    container (its probes included), found through the shared namespace."""
    mine = _cgroup("self")
    pids = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit() or int(entry) == 1:
            continue
        cgroup = _cgroup(entry)
        if cgroup is not None and cgroup != mine:
            pids.append(int(entry))
    return pids


def freeze(pids):
    """SIGSTOP every consumer. A stopped process cannot be caught or ignore
    it, does nothing more on the drive, and never exits, so kubelet never
    restarts it into a fresh process that could write."""
    for pid in pids:
        try:
            os.kill(pid, signal.SIGSTOP)
        except ProcessLookupError:
            pass


class Guard:
    def __init__(self, cfg, cluster=None, pids=consumer_pids, sleep=time.sleep):
        self.cfg, self.pids, self.sleep = cfg, pids, sleep
        self.cluster = cluster if cluster is not None else Cluster(cfg)
        self.ready = os.path.join(cfg.state_dir, "ready")
        self.tripped = os.path.join(cfg.state_dir, "tripped")

    def drive_problems(self):
        try:
            return check(self.cfg)
        except Exception as exc:
            # A sidecar crash leaves already-running consumers unsupervised.
            # Avoid putting paths or marker contents in the shared latch.
            return [f"drive check failed ({type(exc).__name__})"]

    def startup(self):
        """Block until the drive is healthy and the site is enabled."""
        while True:
            if os.path.exists(self.tripped):
                return False
            problems = self.drive_problems()
            # After a sidecar restart consumers can already be writing.
            # A failed check must freeze them, even without the API.
            if os.path.exists(self.ready):
                if problems:
                    self.trip(problems)
                    return False
                return True
            if not problems:
                try:
                    state = self.cluster.state()
                except Exception as e:  # noqa: BLE001 - fail closed on any error
                    problems = [f"cannot read the guard ConfigMap: {e}"]
                else:
                    if state != ENABLED:
                        problems = [f"site {self.cfg.site} is {state or 'not enabled'};"
                                    " an operator must inspect the drive and enable it"]
            if not problems:
                open(self.ready, "w").close()
                log("drive verified; consumers may start", site=self.cfg.site)
                return True
            log("drive not usable; consumers held", site=self.cfg.site, problems=problems)
            self.sleep(self.cfg.interval)

    def trip(self, problems):
        reason = "; ".join(problems)
        with open(self.tripped, "w") as f:
            f.write(reason + "\n")
        freeze(self.pids())
        log("TRIPPED: consumers frozen", site=self.cfg.site, problems=problems)

    def enforce(self, rounds=None):
        """Keep consumers frozen, publish the trip, then delete this pod.

        Freezing alone leaves a gap: a consumer container that exits anyway
        (a crash loop, a failing init container) is restarted by kubelet and
        runs until the next freeze round. A terminating pod restarts nothing,
        and its replacement is held at startup by the latch, so once the trip
        is recorded the pod deletes itself. Until then (during a partition)
        it keeps freezing, forever or for `rounds`."""
        reason = read_text(self.tripped).strip()
        published = deleted = False
        while rounds is None or rounds > 0:
            freeze(self.pids())
            if not published:
                stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
                try:
                    self.cluster.set_state(f"tripped {stamp}: {reason}")
                    published = True
                    log("trip recorded in the guard ConfigMap", site=self.cfg.site)
                except Exception as e:  # noqa: BLE001 - retried on the next round
                    log("cannot record the trip yet", site=self.cfg.site, error=str(e))
            # Only after the latch says tripped, so the replacement is held.
            if published and not deleted and self.cfg.pod_name and self.cfg.pod_uid:
                try:
                    self.cluster.delete_pod(self.cfg.pod_name, self.cfg.pod_uid)
                    deleted = True
                    log("pod deleted; its replacement is held by the latch",
                        site=self.cfg.site, pod=self.cfg.pod_name)
                except Exception as e:  # noqa: BLE001 - retried on the next round
                    log("cannot delete the pod yet", site=self.cfg.site, error=str(e))
            if rounds is not None:
                rounds -= 1
            self.sleep(0.2)

    def monitor(self, rounds=None):
        while rounds is None or rounds > 0:
            problems = self.drive_problems()
            if problems:
                self.trip(problems)
                return False
            if rounds is not None:
                rounds -= 1
            self.sleep(self.cfg.interval)
        return True

    def run(self):
        os.makedirs(self.cfg.state_dir, exist_ok=True)
        if self.startup() and self.monitor() is not False:
            return
        # Keep freezing through the pod's termination, until SIGKILL.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        self.enforce()


# ---------------------------------------------------------------------------
# One-time initializer

def create_subvolume(parent, name):
    args = bytearray(4096)
    encoded = name.encode()
    if b"/" in encoded or len(encoded) >= 4088:
        raise ValueError(f"invalid subvolume name {name!r}")
    args[8:8 + len(encoded)] = encoded
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.ioctl(fd, BTRFS_IOC_SUBVOL_CREATE, args)
    finally:
        os.close(fd)


def directory_entries(cfg):
    """The configured directories as (path, entry), parents first, or problems."""
    paths = []
    for entry in cfg.directories:
        path = entry["path"].strip("/")
        if not path or ".." in path.split("/"):
            return None, [f"invalid directory path {entry['path']!r}"]
        paths.append((path, entry))
    return sorted(paths, key=lambda p: p[0].count("/")), []


def make_directory(data, path, entry, paths, owner, subvolume, chown, adopt=False):
    """Create one configured directory (a subvolume for a policy root), its
    missing parents, ownership and folder marker. With adopt, the directory
    already exists and is empty; a policy root that is not yet a subvolume is
    replaced by one."""
    uid, gid = owner
    parent = data
    parts = path.split("/")
    for part in parts[:-1]:
        parent = os.path.join(parent, part)
        if not os.path.isdir(parent):
            os.mkdir(parent, 0o750)
            chown(parent, uid, gid)
    target = os.path.join(parent, parts[-1])
    policy_root = bool(entry.get("policy")) and path_is_policy_root(path, paths)
    if adopt:
        if policy_root and os.stat(target).st_ino != 256:
            os.rmdir(target)
            subvolume(parent, parts[-1])
    elif policy_root:
        subvolume(parent, parts[-1])
    else:
        os.mkdir(target, 0o750)
    chown(target, uid, gid)
    os.chmod(target, 0o750)
    marker = os.path.join(target, FOLDER_FILE)
    with open(marker, "x") as f:
        f.write(f"path={path}\n")
    chown(marker, uid, gid)
    os.chmod(marker, 0o440)


def initialize(cfg, cluster=None, subvolume=create_subvolume, chown=os.chown):
    problems = check(cfg, require_markers=False)
    if problems:
        return problems
    if cfg.owner is None:
        return ["ARCHIVE_OWNER is not set"]
    root = cfg.drive_root
    entries = os.listdir(root)
    if entries:
        return [f"refusing: the drive is not empty ({len(entries)} top-level entries);"
                " initialize only approved blank media"]
    paths, problems = directory_entries(cfg)
    if problems:
        return problems

    data = os.path.join(root, DATA_SUBVOLUME)
    subvolume(root, DATA_SUBVOLUME)
    chown(data, *cfg.owner)
    os.chmod(data, 0o750)
    for path, entry in paths:
        make_directory(data, path, entry, paths, cfg.owner, subvolume, chown)

    # Last, so an interrupted run leaves a drive the guard refuses.
    with open(os.path.join(root, IDENTITY_FILE), "w") as f:
        f.write(f"site={cfg.site}\nfilesystem={cfg.filesystem}\n"
                f"created={datetime.datetime.now(datetime.timezone.utc).isoformat()}\n")
    os.chmod(os.path.join(root, IDENTITY_FILE), 0o444)
    os.sync()
    log("drive initialized", site=cfg.site, directories=[p for p, _ in paths])
    if cluster is not None:
        cluster.set_state(ENABLED, create=True)
        log("site enabled in the guard ConfigMap", site=cfg.site)
    return []


def plan_extension(data, paths):
    """The configured directories still to create, as (path, entry, adopt),
    or problems. Reads only; refuses anything it cannot account for."""
    todo, problems = [], []
    for path, entry in paths:
        current = data
        for part in path.split("/"):
            current = os.path.join(current, part)
            if os.path.islink(current) or (os.path.lexists(current)
                                           and not os.path.isdir(current)):
                problems.append(f"{path}: {current} is not a directory")
                break
        else:
            target = os.path.join(data, path)
            marker = os.path.join(target, FOLDER_FILE)
            if os.path.lexists(marker):
                try:
                    found = read_marker(marker).get("path")
                except OSError as e:
                    problems.append(f"{path}: cannot read {FOLDER_FILE}: {e}")
                    continue
                if found != path:
                    problems.append(f"{path}: marker names {found!r}")
            elif not os.path.lexists(target):
                todo.append((path, entry, False))
            elif os.listdir(target):
                problems.append(f"{path} exists without a folder marker and is not empty;"
                                " inspect it")
            else:
                todo.append((path, entry, True))
    return todo, problems


def extend(cfg, cluster=None, subvolume=create_subvolume, chown=os.chown):
    """Add newly configured directories to an initialized, healthy, enabled
    drive. Existing directories must carry their markers; an existing empty
    directory without one is adopted; anything else is refused untouched."""
    problems = check(cfg)
    if problems:
        return problems
    if cfg.owner is None:
        return ["ARCHIVE_OWNER is not set"]
    if cluster is not None:
        state = cluster.state()
        if state != ENABLED:
            return [f"site {cfg.site} is {state or 'not enabled'}; extend only an enabled site"]
    paths, problems = directory_entries(cfg)
    if problems:
        return problems
    data = os.path.join(cfg.drive_root, DATA_SUBVOLUME)
    todo, problems = plan_extension(data, paths)
    if problems:
        return problems
    for path, entry, adopt in todo:
        make_directory(data, path, entry, paths, cfg.owner, subvolume, chown, adopt)
    os.sync()
    log("drive extended", site=cfg.site, created=[p for p, _, a in todo if not a],
        adopted=[p for p, _, a in todo if a])
    return []


def path_is_policy_root(path, paths):
    """A directory with its own snapshot policy gets its own subvolume."""
    return any(p == path and e.get("policy") for p, e in paths)


def main(argv):
    if len(argv) != 2 or argv[1] not in ("check", "watch", "init", "extend"):
        print("usage: archive_guard.py check|watch|init|extend", file=sys.stderr)
        return 2
    cfg = Config()
    if argv[1] == "check":
        problems = check(cfg)
        log("drive healthy" if not problems else "drive not usable",
            site=cfg.site, problems=problems)
        return 1 if problems else 0
    if argv[1] in ("init", "extend"):
        run = initialize if argv[1] == "init" else extend
        problems = run(cfg, Cluster(cfg))
        if problems:
            log(f"{argv[1]} refused", site=cfg.site, problems=problems)
            return 1
        return 0
    Guard(cfg).run()
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
