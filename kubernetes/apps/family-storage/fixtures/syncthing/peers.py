#!/usr/bin/env python3
"""Isolated two-site Syncthing fixtures for the family-storage chart.

Runs the chart's own rendered Syncthing configuration, setup script, container
commands and reporter as two Docker peers ("home" and "university") on a
private network, each with a volume laid out like an initialized drive's
data/ subvolume. Nothing touches the cluster or the real drives. Docker
volume subpaths stand in for the pods' subPath mounts; the guard is not run
(it needs a real Btrfs drive), so these fixtures cover Syncthing's own
behavior beneath it.

    python3 fixtures/syncthing/peers.py            # from the chart directory

Needs Docker (with volume subpaths, Engine 26+), Helm and PyYAML. Prints one
PASS/FAIL line per check and leaves nothing behind.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

import yaml

CHART = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PREFIX = "rafix"
NETWORK = f"{PREFIX}-net"
SUBNET = "10.96.0.0/24"          # the chart only accepts addresses in this band
SITES = ("home", "university")
OWNER = "3000:3000"
results = []


def run(*args, check=True, input=None):
    proc = subprocess.run(args, capture_output=True, text=True, input=input)
    if check and proc.returncode:
        raise RuntimeError(f"{' '.join(args)}: {proc.stderr.strip()}")
    return proc


def record(ok, name, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""), flush=True)


def wait(cond, timeout, interval=2):
    end = time.time() + timeout
    while time.time() < end:
        try:
            value = cond()
            if value:
                return value
        except RuntimeError:
            pass
        time.sleep(interval)
    return None


class Peers:
    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix=PREFIX)
        self.values = yaml.safe_load(open(os.path.join(CHART, "values.yaml")))
        self.directories = self.values["drives"] + [{"path": "state/syncthing"}]
        self.ids = {}
        self.rendered = {}

    # -- environment ------------------------------------------------------

    def volume(self, site):
        return f"{PREFIX}-{site}"

    def container(self, site, role):
        return f"{PREFIX}-{site}-{role}"

    def cleanup(self):
        for site in SITES:
            for role in ("syncthing", "reporter", "setup"):
                run("docker", "rm", "-f", self.container(site, role), check=False)
            run("docker", "volume", "rm", "-f", self.volume(site), check=False)
        run("docker", "volume", "rm", "-f", f"{PREFIX}-spare", check=False)
        run("docker", "network", "rm", NETWORK, check=False)

    def admin(self, site, script):
        """Run a shell script as root against the whole volume (at /vol)."""
        return run("docker", "run", "--rm", "-v", f"{self.volume(site)}:/vol",
                   "python:3.15-alpine", "sh", "-c", script)

    def lay_out_drives(self):
        """Create data/ as the initializer would: directories, markers, owner."""
        run("docker", "network", "create", "--subnet", SUBNET, NETWORK)
        script = ["set -e"]
        for entry in self.directories:
            path = entry["path"]
            script += [f"mkdir -p /vol/{path}",
                       f"printf 'path={path}\\n' > /vol/{path}/.archive-folder",
                       f"chmod 0440 /vol/{path}/.archive-folder"]
        script += [f"chown -R {OWNER} /vol", "chmod -R u+rwX,g+rX,o-rwx /vol",
                   "find /vol -name .archive-folder -exec chmod 0440 {} +"]
        for site in SITES:
            run("docker", "volume", "create", self.volume(site))
            self.admin(site, "\n".join(script))

    # -- the chart --------------------------------------------------------

    def render(self, ids):
        sets = ["syncthing.allowedNetworks={%s}" % SUBNET,
                "syncthing.reporter.interval=3",
                "syncthing.reporter.conflictScanInterval=5"]
        for site in SITES:
            sets += [f"syncthing.sites.{site}.enabled=true",
                     f"syncthing.sites.{site}.deviceID={ids.get(site, '')}"]
        out = run("helm", "template", "family-storage", CHART, "-n", "family-storage",
                  "--include-crds", *sum((["--set", s] for s in sets), [])).stdout
        docs = [d for d in yaml.safe_load_all(out) if d]
        for site in SITES:
            config = next(d for d in docs if d["kind"] == "ConfigMap"
                          and d["metadata"]["name"] == f"family-storage-syncthing-{site}")
            deploy = next(d for d in docs if d["kind"] == "Deployment"
                          and d["metadata"]["name"] == f"family-storage-syncthing-{site}")
            service = next(d for d in docs if d["kind"] == "Service"
                           and d["metadata"]["name"] == f"family-storage-syncthing-{site}")
            confdir = os.path.join(self.tmp, site, "config")
            os.makedirs(confdir, exist_ok=True)
            for key, text in config["data"].items():
                with open(os.path.join(confdir, key), "w") as f:
                    f.write(text)
            repdir = os.path.join(self.tmp, "reporter")
            os.makedirs(repdir, exist_ok=True)
            shutil.copy(os.path.join(CHART, "files", "syncthing_reporter.py"), repdir)
            spec = deploy["spec"]["template"]["spec"]
            containers = {c["name"]: c for c in spec["initContainers"] + spec["containers"]}
            self.rendered[site] = {"containers": containers, "config": confdir,
                                   "reporter": repdir, "ip": service["spec"]["clusterIP"]}

    def docker_args(self, site, container, readonly_data=False):
        args = ["--user", OWNER, "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges"]
        for env in container.get("env", []):
            if "value" in env:
                args += ["-e", f"{env['name']}={env['value']}"]
        for m in container.get("volumeMounts", []):
            ro = ",readonly" if m.get("readOnly") else ""
            if m["name"] == "archive-data":
                args += ["--mount", f"type=volume,src={self.volume(site)},dst={m['mountPath']},"
                                    f"volume-subpath={m['subPath']}{ro}"]
            elif m["name"] == "config":
                args += ["--mount", f"type=bind,src={self.rendered[site]['config']},dst={m['mountPath']},readonly"]
            elif m["name"] == "reporter-script":
                args += ["--mount", f"type=bind,src={self.rendered[site]['reporter']},dst={m['mountPath']},readonly"]
            elif m["name"] == "tmp":
                args += ["--tmpfs", m["mountPath"]]
        return args

    def setup(self, site, override_env=None):
        c = dict(self.rendered[site]["containers"]["setup"])
        if override_env:
            c["env"] = [e for e in c["env"] if e["name"] not in override_env] + \
                       [{"name": k, "value": v} for k, v in override_env.items()]
        run("docker", "rm", "-f", self.container(site, "setup"), check=False)
        return run("docker", "run", "--name", self.container(site, "setup"), "--network", "none",
                   *self.docker_args(site, c), "--entrypoint", c["command"][0], c["image"],
                   *c["command"][1:], check=False)

    def start(self, site):
        proc = self.setup(site)
        if proc.returncode:
            raise RuntimeError(f"setup {site}: {proc.stderr.strip()}")
        for role in ("syncthing", "reporter"):
            run("docker", "rm", "-f", self.container(site, role), check=False)
        st = self.rendered[site]["containers"]["syncthing"]
        run("docker", "run", "-d", "--name", self.container(site, "syncthing"),
            "--network", NETWORK, "--ip", self.rendered[site]["ip"],
            *self.docker_args(site, st), "--entrypoint", st["command"][0], st["image"],
            *st["command"][1:])
        rep = self.rendered[site]["containers"]["reporter"]
        run("docker", "run", "-d", "--name", self.container(site, "reporter"),
            "--network", f"container:{self.container(site, 'syncthing')}",
            *self.docker_args(site, rep), "--entrypoint", rep["command"][0], rep["image"],
            *rep["command"][1:])
        wait(lambda: self.api(site, "/rest/noauth/health"), 60)

    def stop(self, site):
        for role in ("reporter", "syncthing"):
            run("docker", "stop", "-t", "30", self.container(site, role), check=False)
            run("docker", "rm", "-f", self.container(site, role), check=False)

    # -- interaction ------------------------------------------------------

    def sh(self, site, script, check=True):
        return run("docker", "exec", "-u", OWNER, self.container(site, "syncthing"),
                   "sh", "-c", script, check=check)

    def api(self, site, path, method="GET"):
        out = self.sh(site, f'curl -fsS -m 5 -X {method} -H "X-API-Key: $(cat /state/home/apikey)" '
                            f'"http://127.0.0.1:8384{path}"').stdout
        return json.loads(out) if out.strip() else {}

    def read(self, site, path):
        proc = self.sh(site, f"cat '/data/{path}'", check=False)
        return proc.stdout if proc.returncode == 0 else None

    def write(self, site, path, text):
        self.sh(site, f"mkdir -p \"$(dirname '/data/{path}')\" && printf %s '{text}' > '/data/{path}'")

    def ls(self, site, folder):
        return sorted(self.sh(site, f"cd '/data/{folder}' && find . -type f | sort").stdout.split())

    def status(self, site, folder):
        return self.api(site, f"/rest/db/status?folder={folder}")

    def connected(self, site):
        peer = self.ids[SITES[1 - SITES.index(site)]]
        return self.api(site, "/rest/system/connections")["connections"].get(peer, {}).get("connected")

    def scan(self, site, folder):
        """Ask for a rescan; a folder in error refuses it, which is fine."""
        try:
            self.api(site, f"/rest/db/scan?folder={folder}", method="POST")
        except RuntimeError:
            pass

    def idle(self, folder):
        def done():
            for s in SITES:
                st = self.status(s, folder)
                if st["state"] != "idle" or st["needTotalItems"]:
                    return False
            return True
        return wait(done, 120)

    def reporter_lines(self, site):
        out = run("docker", "logs", self.container(site, "reporter")).stdout
        return [json.loads(line) for line in out.splitlines() if line.startswith("{")]

    def partition(self, site):
        run("docker", "network", "disconnect", NETWORK, self.container(site, "syncthing"))

    def heal(self, site):
        run("docker", "network", "connect", "--ip", self.rendered[site]["ip"], NETWORK,
            self.container(site, "syncthing"))


def scenarios(p):
    # Identity: first start creates it and stops; restarts keep it; a wrong
    # or missing identity is refused.
    p.render({})
    for site in SITES:
        proc = p.setup(site)
        m = re.search(r"new identity for site \w+: ([A-Z0-9-]{63})", proc.stderr)
        record(proc.returncode == 1 and m is not None, f"{site}: first start creates an identity and stops",
               m.group(1)[:7] if m else proc.stderr.strip())
        p.ids[site] = m.group(1)
    p.render(p.ids)
    for site in SITES:
        p.start(site)
    for site in SITES:
        record(p.api(site, "/rest/system/status")["myID"] == p.ids[site], f"{site}: runs as its recorded device")
    # The guard reads every guarded folder's marker as root with only the
    # archive group and no capabilities; Syncthing must not take that away.
    for site in SITES:
        markers = [f"/vol/{e['path']}/.archive-folder" for e in p.directories]
        proc = run("docker", "run", "--rm", "--user", "0:3000", "--cap-drop", "ALL",
                   "-v", f"{p.volume(site)}:/vol:ro", "python:3.15-alpine", "cat", *markers, check=False)
        record(proc.returncode == 0, f"{site}: the guard can still read every folder marker",
               proc.stderr.strip()[:120])
    p.stop("university")
    p.start("university")
    record(p.api("university", "/rest/system/status")["myID"] == p.ids["university"],
           "university: identity survives a restart")
    proc = p.setup("home", {"EXPECTED_DEVICE_ID": p.ids["university"]})
    record(proc.returncode == 1 and "refusing: identity" in proc.stderr, "a different identity is refused")
    run("docker", "volume", "create", f"{PREFIX}-spare")
    run("docker", "run", "--rm", "-v", f"{PREFIX}-spare:/vol", "python:3.15-alpine",
        "chown", OWNER, "/vol")
    spare = dict(p.rendered["home"]["containers"]["setup"])
    proc = run("docker", "run", "--rm", "--network", "none",
               *[a.replace(f"src={p.volume('home')},dst=/state", f"src={PREFIX}-spare,dst=/state")
                  .replace(",volume-subpath=state/syncthing", "")
                 for a in p.docker_args("home", spare)],
               "--entrypoint", spare["command"][0], spare["image"], *spare["command"][1:], check=False)
    record(proc.returncode == 1 and "holds no identity" in proc.stderr,
           "a recorded device with no identity on the drive is refused")

    # Pairing over the fixed addresses only.
    record(bool(wait(lambda: p.connected("home") and p.connected("university"), 90)),
           "peers connect over their fixed addresses")
    conns = p.api("home", "/rest/system/connections")["connections"][p.ids["university"]]
    record(conns.get("address", "").startswith("10.96.0.") and conns.get("type", "").startswith("tcp"),
           "connection is direct TCP on the private network", f"{conns.get('type')} {conns.get('address')}")
    cfg = p.api("home", "/rest/config")
    o = cfg["options"]
    record(not o["globalAnnounceEnabled"] and not o["localAnnounceEnabled"] and not o["relaysEnabled"]
           and not o["natEnabled"] and o["urAccepted"] == -1,
           "discovery, relays, NAT and usage reporting are off")
    folders = {f["id"]: f for f in cfg["folders"]}
    record(all(f["versioning"]["type"] == "" and f["maxConflicts"] == -1
               and f["markerName"] == ".archive-folder" for f in folders.values()),
           "every folder: no versioning, unlimited conflicts, archive marker")
    record(folders["archive"]["type"] == "sendreceive" and all(folders["hpc-" + key]["type"] == "sendreceive"
                                                       for key in ("wfu", "personal"))
           and folders["backups-emilie-overleaf"]["type"] == "sendonly",
           "home folder types follow directories", ", ".join(f"{k}={v['type']}" for k, v in sorted(folders.items())))
    gui = p.api("home", "/rest/config/gui")
    record(gui["address"] == "127.0.0.1:8384", "management API listens only inside the pod")

    # Ordinary convergence, and what stays local.
    p.write("home", "archive/notes/one.txt", "one")
    p.write("home", "archive/.staging/partial.txt", "half")
    p.write("home", "archive/sub/.staging/partial.txt", "half")
    record(wait(lambda: p.read("university", "archive/notes/one.txt") == "one", 90) is not None,
           "a home edit reaches the university")
    p.idle("archive")
    uni = p.ls("university", "archive")
    record(not any(".staging" in f for f in uni), "staging stays local at any depth")
    record(p.read("university", "archive/.stignore") is not None and "./.stignore" not in
           p.api("home", "/rest/db/browse?folder=archive&levels=0"), "managed .stignore present, not synced")

    # Partition: independent edits, a simultaneous edit, delete versus edit.
    p.write("home", "archive/both.txt", "base")
    p.write("home", "archive/delete-edit.txt", "base")
    wait(lambda: p.read("university", "archive/delete-edit.txt") == "base", 90)
    p.idle("archive")
    p.partition("university")
    cut = time.time()
    # The cut-off side notices at once (its writes fail); the other only at
    # Syncthing's 300 s receive timeout, checked every 150 s.
    lost = wait(lambda: not p.connected("home") and not p.connected("university"), 540, interval=5)
    record(bool(lost), "partition: both sites see the peer disconnected", f"after {time.time() - cut:.0f}s")
    p.write("home", "archive/home-only.txt", "h")
    p.write("university", "archive/uni-only.txt", "u")
    p.write("home", "archive/both.txt", "home edit")
    p.write("university", "archive/both.txt", "university edit")
    p.sh("home", "rm /data/archive/delete-edit.txt")
    p.write("university", "archive/delete-edit.txt", "edited during partition")
    for s in SITES:
        p.scan(s, "archive")
    time.sleep(5)
    healed = time.time()
    p.heal("university")
    ok = wait(lambda: p.connected("home") and p.connected("university"), 180, interval=1)
    record(bool(ok), "reconnection after the partition heals", f"{time.time() - healed:.0f}s")
    # Peers report idle for a moment after reconnecting, before indexes are
    # exchanged, so each check waits for its own outcome.
    record(bool(wait(lambda: p.read("home", "archive/uni-only.txt") == "u"
                     and p.read("university", "archive/home-only.txt") == "h", 120)),
           "delayed convergence of independent edits")

    def conflict_state():
        copies = {s: [f for f in p.ls(s, "archive") if f.startswith("./both.sync-conflict-")] for s in SITES}
        texts = {s: p.read(s, "archive/both.txt") for s in SITES}
        return copies, texts

    def converged():
        copies, texts = conflict_state()
        return (len(copies["home"]) == 1 and copies["home"] == copies["university"]
                and texts["home"] == texts["university"])
    ok = wait(converged, 120)
    copies, texts = conflict_state()
    record(bool(ok), "simultaneous edit: one winner and one visible conflict copy at both sites",
           f"winner {texts['home']!r}, copies {copies}")
    # The newer change wins. A delete scanned after the edit wins, and the
    # edit is then kept as a conflict copy rather than removed.
    expected = "edited during partition"

    def edit_kept():
        found = {}
        for s in SITES:
            names = [f[2:] for f in p.ls(s, "archive") if f.startswith("./delete-edit")]
            found[s] = sorted(n for n in names if p.read(s, f"archive/{n}") == expected)
        return found if found["home"] and found["home"] == found["university"] else None
    kept = wait(edit_kept, 120)
    record(bool(kept), "delete versus edit: the edited content is kept at both sites",
           json.dumps(kept) if kept else "")
    rep = wait(lambda: [l for l in p.reporter_lines("home")
                        if l.get("folder") == "archive" and l.get("conflicts")], 60)
    record(bool(rep) and rep[-1]["level"] == "warn", "reporter flags the conflict copy",
           f"conflicts={rep[-1]['conflicts']}" if rep else "")
    peer_down = [l for l in p.reporter_lines("home") if l["msg"] == "syncthing peer" and not l["connected"]]
    record(bool(peer_down) and peer_down[0]["level"] == "warn", "reporter flags the disconnected peer")

    # One-way folders: a destination edit stays local and shows as drift.
    p.write("home", "backups/emilie/overleaf/export.txt", "v1")
    record(wait(lambda: p.read("university", "backups/emilie/overleaf/export.txt") == "v1", 90) is not None,
           "one-way: the writer's file reaches the receive-only peer")
    p.idle("backups-emilie-overleaf")
    p.write("university", "backups/emilie/overleaf/export.txt", "tampered")
    p.write("university", "backups/emilie/overleaf/rogue.txt", "rogue")
    p.scan("university", "backups-emilie-overleaf")
    drift = wait(lambda: p.status("university", "backups-emilie-overleaf")["receiveOnlyChangedFiles"] >= 2, 60)
    time.sleep(5)
    record(bool(drift) and p.read("home", "backups/emilie/overleaf/export.txt") == "v1"
           and p.read("home", "backups/emilie/overleaf/rogue.txt") is None,
           "one-way: an unauthorized destination edit stays local")
    rep = wait(lambda: [l for l in p.reporter_lines("university")
                        if l.get("folder") == "backups-emilie-overleaf" and l.get("localChangedFiles", 0) >= 2], 60)
    record(bool(rep) and rep[-1]["level"] == "warn", "one-way: reporter emits drift evidence",
           f"localChangedFiles={rep[-1]['localChangedFiles']}" if rep else "")
    p.write("home", "backups/emilie/overleaf/export.txt", "v2")
    time.sleep(30)
    after = {"university copy": p.read("university", "backups/emilie/overleaf/export.txt"),
             "rogue kept": p.read("university", "backups/emilie/overleaf/rogue.txt") is not None,
             "drift": p.status("university", "backups-emilie-overleaf")["receiveOnlyChangedFiles"],
             "writer needs": p.status("home", "backups-emilie-overleaf")["needTotalItems"]}
    record(after["rogue kept"] and after["drift"] >= 1, "one-way: drift is held, never reverted automatically",
           json.dumps(after))

    # Missing marker: the folder stops instead of treating content as deleted.
    before = p.ls("home", "archive")
    uni_before = p.ls("university", "archive")
    p.admin("university", "mkdir /vol/archive-hidden && mv /vol/archive/* /vol/archive/.[!.]* "
                          "/vol/archive-hidden/ 2>/dev/null; ls -A /vol/archive | wc -l")
    p.scan("university", "archive")
    err = wait(lambda: p.status("university", "archive")["state"] == "error"
               and p.status("university", "archive"), 60)
    time.sleep(15)
    record(bool(err) and "marker" in err.get("error", ""), "missing marker: the folder stops with an error",
           err.get("error", "") if err else "")
    record(p.ls("home", "archive") == before, "missing marker: nothing is deleted at the peer")
    rep = wait(lambda: [l for l in p.reporter_lines("university")
                        if l.get("folder") == "archive" and l.get("error")], 60)
    record(bool(rep) and rep[-1]["level"] == "warn", "missing marker: reporter flags the folder error")
    p.admin("university", "mv /vol/archive-hidden/* /vol/archive-hidden/.[!.]* /vol/archive/ 2>/dev/null; "
                          "rmdir /vol/archive-hidden")
    p.scan("university", "archive")
    record(bool(wait(lambda: p.status("university", "archive")["state"] == "idle", 120)) and
           p.ls("university", "archive") == uni_before, "missing marker: restored content resumes unchanged")

    # Mac content: extended attributes, unusual names and package directories.
    run("docker", "run", "--rm", "--user", OWNER, "--mount",
        f"type=volume,src={p.volume('home')},dst=/a,volume-subpath=archive", "python:3.15-alpine",
        "python3", "-c",
        "import os\n"
        "os.makedirs('/a/mac/Thing.app/Contents', exist_ok=True)\n"
        "open('/a/mac/Thing.app/Contents/Info.plist','w').write('plist')\n"
        "open('/a/mac/Icon\\r','w').write('')\n"
        "p='/a/mac/Re\\u0301sume\\u0301 \\u2014 notes.txt'\n"
        "open(p,'w').write('nfd')\n"
        "os.setxattr(p, 'user.com.apple.FinderInfo', b'\\x00'*32)\n"
        "os.setxattr(p, 'user.DosStream.AFP_AfpInfo:$DATA', b'\\x01'*60)\n")
    p.scan("home", "archive")
    got = wait(lambda: run("docker", "run", "--rm", "--user", OWNER, "--mount",
                           f"type=volume,src={p.volume('university')},dst=/a,volume-subpath=archive,readonly",
                           "python:3.15-alpine", "python3", "-c",
                           "import os,json,unicodedata\n"
                           "names=sorted(os.listdir('/a/mac'))\n"
                           "f=[n for n in names if 'sum' in n]\n"
                           "x=sorted(os.listxattr('/a/mac/'+f[0])) if f else []\n"
                           "print(json.dumps({'names':names,'xattrs':x,"
                           "'plist':os.path.exists('/a/mac/Thing.app/Contents/Info.plist')}))",
                           check=False).stdout.strip() or None, 90)
    info = json.loads(got) if got else {}
    record(info.get("plist") and "Icon\r" in info.get("names", []), "Mac package directory and Icon\\r arrive")
    record(any("sum" in n for n in info.get("names", [])), "accented, non-ASCII name arrives",
           json.dumps(info.get("names")))
    record(set(info.get("xattrs", [])) >= {"user.com.apple.FinderInfo", "user.DosStream.AFP_AfpInfo:$DATA"},
           "user.* extended attributes arrive", json.dumps(info.get("xattrs")))


def main():
    p = Peers()
    p.cleanup()
    try:
        p.lay_out_drives()
        scenarios(p)
    except Exception as e:  # noqa: BLE001 - report and clean up
        record(False, "fixtures aborted", str(e))
    finally:
        if os.environ.get("KEEP") != "1":
            p.cleanup()
        shutil.rmtree(p.tmp, ignore_errors=True)
    print(f"\n{results.count(True)} passed, {results.count(False)} failed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
