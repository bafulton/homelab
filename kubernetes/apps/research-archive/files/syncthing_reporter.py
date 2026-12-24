#!/usr/bin/env python3
"""Report this site's Syncthing state as structured log lines.

Runs beside Syncthing in its pod and reads the local REST API (127.0.0.1,
API key from the state directory). It never changes anything: it does not
override, revert or rescan.

Every report is one JSON line per folder ("syncthing folder") and per peer
("syncthing peer"), written when an alerting field changes and at least every
HEARTBEAT seconds, so a silent site is distinguishable from a quiet one.
`level` is "warn" when a line carries evidence an operator should inspect:

  folder  error           folder error (missing marker, missing path, ...)
          pullErrors      files that failed to sync
          localChanged*   receive-only drift: local edits held at this site
          conflicts       conflict copies found in a send-receive folder
  peer    connected       false while the other site is unreachable

Fields are described in the chart README ("Monitoring interfaces").
"""
import datetime
import json
import os
import time
import urllib.error
import urllib.request

API = "http://127.0.0.1:8384"
STATE = "/state/home"
DATA = "/data"
CONFLICT_MARK = ".sync-conflict-"


def log(message, level="info", **fields):
    record = {"time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "level": level, "msg": message, **fields}
    print(json.dumps(record, sort_keys=True), flush=True)


def get(path, key):
    req = urllib.request.Request(API + path, headers={"X-API-Key": key})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.load(resp)


def count_conflicts(root):
    """Conflict copies under root. Reads names only; skips what it can't read."""
    count = 0
    stack = [root]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    if CONFLICT_MARK in entry.name:
                        count += 1
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
        except OSError:
            continue
    return count


def folder_report(site, folder, status, errors, conflicts):
    mode = folder["modes"][site]
    fields = {
        "site": site,
        "folder": folder["id"],
        "path": folder["path"],
        "type": mode,
        "state": status.get("state", ""),
        "error": status.get("error", ""),
        "watchError": status.get("watchError", ""),
        "pullErrors": len(errors),
        "needFiles": status.get("needFiles", 0),
        "needDeletes": status.get("needDeletes", 0),
        "needBytes": status.get("needBytes", 0),
        "globalFiles": status.get("globalFiles", 0),
        "globalBytes": status.get("globalBytes", 0),
        "localChangedFiles": status.get("receiveOnlyChangedFiles", 0),
        "localChangedDeletes": status.get("receiveOnlyChangedDeletes", 0),
        "localChangedBytes": status.get("receiveOnlyChangedBytes", 0),
    }
    if conflicts is not None:
        fields["conflicts"] = conflicts
    warn = (fields["error"] or fields["pullErrors"] or conflicts
            or fields["localChangedFiles"] or fields["localChangedDeletes"])
    return fields, "warn" if warn else "info"


def main():
    site = os.environ["SITE"]
    folders = json.loads(os.environ["FOLDERS"])
    interval = float(os.environ.get("INTERVAL", "60"))
    scan_every = float(os.environ.get("CONFLICT_SCAN_INTERVAL", "3600"))
    heartbeat = float(os.environ.get("HEARTBEAT", "300"))

    conflicts = {}       # folder id -> count, for send-receive folders
    last_scan = 0.0
    last_sent = {}       # line key -> (alerting fields, time sent)
    while True:
        try:
            with open(os.path.join(STATE, "apikey")) as f:
                key = f.read().strip()
            devices = {d["deviceID"]: d["name"] for d in get("/rest/config/devices", key)}
            me = get("/rest/system/status", key)["myID"]
            connections = get("/rest/system/connections", key).get("connections", {})
            statuses = {f["id"]: (get(f"/rest/db/status?folder={f['id']}", key),
                                  get(f"/rest/folder/errors?folder={f['id']}", key).get("errors") or [])
                        for f in folders}
        except (OSError, ValueError, KeyError, urllib.error.URLError) as e:
            log("syncthing unreachable", level="warn", site=site, error=str(e))
            time.sleep(interval)
            continue

        now = time.monotonic()
        if now - last_scan >= scan_every or not last_scan:
            for f in folders:
                if f["modes"][site] == "sendreceive":
                    conflicts[f["id"]] = count_conflicts(os.path.join(DATA, f["path"]))
            last_scan = now

        lines = []
        for f in folders:
            status, errors = statuses[f["id"]]
            fields, level = folder_report(site, f, status, errors, conflicts.get(f["id"]))
            alerting = (level, fields["state"] == "error", fields["error"], fields["watchError"],
                        fields["pullErrors"],
                        fields["localChangedFiles"], fields["localChangedDeletes"],
                        fields.get("conflicts"))
            lines.append(("folder:" + f["id"], "syncthing folder", level, fields, alerting))
        for device, name in devices.items():
            if device == me:
                continue
            conn = connections.get(device, {})
            connected = bool(conn.get("connected"))
            fields = {"site": site, "peer": name, "peerDevice": device, "connected": connected,
                      "address": conn.get("address", ""), "startedAt": conn.get("startedAt", "")}
            level = "info" if connected else "warn"
            lines.append(("peer:" + device, "syncthing peer", level, fields, (level,)))

        for key_, msg, level, fields, alerting in lines:
            previous = last_sent.get(key_)
            if previous is None or previous[0] != alerting or now - previous[1] >= heartbeat:
                log(msg, level=level, **fields)
                last_sent[key_] = (alerting, now)
        time.sleep(interval)


if __name__ == "__main__":
    main()
