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

`errorAgeSeconds` is how long the oldest of the folder's errors has persisted
unchanged. A file error starts aging only once the file stops changing, so a
file still being written never ages. Syncthing retries at least hourly, so an
old error is one its retries have not cleared.

Fields are described in the chart README ("Monitoring interfaces").
"""
import datetime
import http.server
import threading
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
    """Conflict copies under root. An incomplete scan cannot clear a conflict."""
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
            return None
    return count


def error_age(folder, status, errors, scan, seen, now):
    """Age in seconds of the folder's oldest persistent error; updates seen.

    seen maps each error to when it was first observed. Errors that clear are
    forgotten, so one that returns starts again from zero.
    """
    current = {("folder", "", status.get("error", "")),
               ("watcher", "", status.get("watchError", ""))}
    current.update(("file", e.get("path", ""), e.get("error", "")) for e in errors)
    if scan and scan.get("conflictScanIncomplete"):
        current.add(("scan", "", "conflict walk incomplete"))
    current = {(folder["id"],) + c for c in current if c[2]}
    for k in [k for k in seen if k[0] == folder["id"] and k not in current]:
        del seen[k]
    oldest = 0
    for k in current:
        since = seen.setdefault(k, now)
        if k[1] == "file":
            try:
                changed = os.stat(os.path.join(DATA, folder["path"], k[2])).st_ctime
                since = max(since, changed)
            except OSError:
                pass
        oldest = max(oldest, now - since)
    return int(oldest)


def folder_report(site, folder, status, errors, scan):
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
        "needTotalItems": status.get("needTotalItems"),
        "localChangedItems": status.get("receiveOnlyTotalItems"),
        "needFiles": status.get("needFiles", 0),
        "needDeletes": status.get("needDeletes", 0),
        "needBytes": status.get("needBytes", 0),
        "globalFiles": status.get("globalFiles", 0),
        "globalBytes": status.get("globalBytes", 0),
        "localChangedFiles": status.get("receiveOnlyChangedFiles", 0),
        "localChangedDeletes": status.get("receiveOnlyChangedDeletes", 0),
        "localChangedBytes": status.get("receiveOnlyChangedBytes", 0),
    }
    if scan is not None:
        fields.update(scan)
    warn = (fields["error"] or fields["watchError"] or fields["pullErrors"]
            or fields["state"] == "error" or fields.get("conflicts")
            or fields.get("conflictScanIncomplete") or fields["localChangedItems"]
            or fields["localChangedFiles"] or fields["localChangedDeletes"])
    return fields, "warn" if warn else "info"


class Metrics(http.server.BaseHTTPRequestHandler):
    """Serve only a precomputed, bounded set of gauges. No REST proxy."""
    payload = b""

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/metrics" or not self.payload:
            self.send_error(404 if self.path != "/metrics" else 503)
            return
        body = self.payload
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def publish(site, observed, lines, expected_peers):
    samples = []

    def gauge(name, value, drive=None):
        if value is None:
            return
        labels = f'site="{site}"'
        if drive:
            labels += f',drive="{drive}"'
        samples.append(f"family_storage_{name}{{{labels}}} {int(value)}")

    gauge("sync_observed_seconds", observed)
    connected = 0
    for _, msg, level, fields, _ in lines:
        if msg == "syncthing peer":
            connected += int(fields["connected"])
            continue
        drive = fields["folder"]
        gauge("sync_problem", level == "warn", drive)
        gauge("sync_busy", fields["state"] != "idle", drive)
        gauge("pending_items", fields["needTotalItems"], drive)
        gauge("pending_bytes", fields["needBytes"], drive)
        gauge("drift_items", fields["localChangedItems"], drive)
        gauge("sync_error_age_seconds", fields["errorAgeSeconds"], drive)
        gauge("conflicts", fields.get("conflicts"), drive)
        gauge("conflict_scan_incomplete", fields.get("conflictScanIncomplete"), drive)
        gauge("conflict_scan_seconds", fields.get("conflictScanUnix"), drive)
    if expected_peers:
        gauge("peers_connected", connected == expected_peers)
    Metrics.payload = ("\n".join(samples) + "\n").encode()


def main():
    site = os.environ["SITE"]
    folders = json.loads(os.environ["FOLDERS"])
    interval = float(os.environ.get("INTERVAL", "60"))
    scan_every = float(os.environ.get("CONFLICT_SCAN_INTERVAL", "3600"))
    heartbeat = float(os.environ.get("HEARTBEAT", "300"))

    if os.environ.get("METRICS_PORT"):
        server = http.server.ThreadingHTTPServer(("", int(os.environ["METRICS_PORT"])), Metrics)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    expected_peers = len(json.loads(os.environ.get("PEERS", "[]")))
    conflicts = {}
    last_scan = 0.0
    last_sent = {}       # line key -> (alerting fields, time sent)
    error_seen = {}      # (folder, kind, path, error) -> first observed
    while True:
        try:
            with open(os.path.join(STATE, "apikey")) as f:
                key = f.read().strip()
            devices = {d["deviceID"]: d["name"] for d in get("/rest/config/devices", key)}
            me = get("/rest/system/status", key)["myID"]
            connections = get("/rest/system/connections", key).get("connections", {})
            observed = int(time.time())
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
                    scan = conflicts.setdefault(f["id"], {})
                    count = count_conflicts(os.path.join(DATA, f["path"]))
                    scan["conflictScanIncomplete"] = count is None
                    if count is not None:
                        scan.update(conflicts=count, conflictScanUnix=int(time.time()))
            last_scan = now

        lines = []
        for f in folders:
            status, errors = statuses[f["id"]]
            fields, level = folder_report(site, f, status, errors, conflicts.get(f["id"]))
            fields["errorAgeSeconds"] = error_age(f, status, errors, conflicts.get(f["id"]),
                                                  error_seen, time.time())
            alerting = (level, fields["state"], fields["error"], fields["watchError"],
                        fields["pullErrors"],
                        fields["localChangedFiles"], fields["localChangedDeletes"],
                        fields.get("conflicts"), fields.get("conflictScanIncomplete"))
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

        publish(site, observed, lines, expected_peers)
        for key_, msg, level, fields, alerting in lines:
            previous = last_sent.get(key_)
            if previous is None or previous[0] != alerting or now - previous[1] >= heartbeat:
                log(msg, level=level, **fields)
                last_sent[key_] = (alerting, now)
        time.sleep(interval)


if __name__ == "__main__":
    main()
