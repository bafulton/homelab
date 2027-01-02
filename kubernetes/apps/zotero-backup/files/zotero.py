"""Back up one Zotero account's personal library into a family-storage drive.

The library comes from the Zotero web API with a read-only API key: every
item, collection and saved search as the API returns it, every attachment
file stored on zotero.org, and readable exports. Runs are incremental: the
API lists what changed since the library version the last run finished at,
and attachment files download again only when their MD5 changes. The drive's
service share is mounted at /storage. A run never deletes anything it stored:
items deleted on zotero.org move to Removed/<date>/. A failed run keeps
everything stored before it failed, and the next run starts again from the
last finished version. See kubernetes/apps/zotero-backup/README.md.
"""

import csv
import datetime
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

CONFIG = os.environ.get("COLLECTOR_CONFIG", "/config/config.json")
STORAGE = os.environ.get("COLLECTOR_STORAGE", "/storage")
CREDENTIALS = os.environ.get("COLLECTOR_CREDENTIALS", "/secrets/zotero")
# The collector's own files in the drive: raw API data, the index and run
# status. Read-only for people, like the rest of the drive.
CONTROL = ".collector"
# Work in progress. family-storage hides it from people, Syncthing ignores
# it and the snapshot runner strips it, at any depth.
STAGING = ".staging"
FILES = "Files"
REMOVED = "Removed"
INDEX_CSV = "Library.csv"
# Export formats and the file each is saved as.
EXPORTS = {"biblatex": "Library.bib", "csljson": "Library.json"}
# Attachments whose file is stored on zotero.org. Linked files stay on the
# computer that linked them.
STORED = ("imported_file", "imported_url")
BATCH = 50
PAGE = 100
CHUNK = 1 << 20
TIMEOUT = 120


class Refused(Exception):
    """The API key is missing, wrong or lacks a permission: needs a person."""


class Missing(Exception):
    """The server has no file for an attachment."""


class Changed(Exception):
    """The library changed during the run; sync again from the same version."""


def log(event, **fields):
    print(json.dumps({"event": event, **fields}, sort_keys=True), flush=True)


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def write_atomically(path, data):
    """Write text or bytes through a temporary file, and skip the write when
    the file already holds exactly this content."""
    raw = data.encode() if isinstance(data, str) else data
    try:
        with open(path, "rb") as f:
            if f.read() == raw:
                return False
    except FileNotFoundError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return True


def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def dump(obj):
    return json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def control(*parts):
    return os.path.join(STORAGE, CONTROL, *parts)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Api:
    """The Zotero web API, paced, honoring Backoff and Retry-After. Redirects
    are followed by hand so the API key never goes to the file host."""

    def __init__(self, cfg, key):
        self.base = cfg["apiUrl"].rstrip("/")
        self.key = key
        self.pause = cfg["pauseSeconds"]
        self.retries = cfg["retries"]
        self.not_before = 0.0
        self.opener = urllib.request.build_opener(NoRedirect)

    def _wait(self):
        time.sleep(max(0.0, self.not_before - time.monotonic()))

    def _note_backoff(self, headers, floor):
        delay = floor
        for name in ("Backoff", "Retry-After"):
            try:
                delay = max(delay, float(headers.get(name) or 0))
            except ValueError:
                pass
        self.not_before = time.monotonic() + delay

    def open(self, path, params=None, headers=None):
        """A response object for a 2xx or 3xx answer. 304 and errors raise
        urllib.error.HTTPError after the retries are spent."""
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        for attempt in range(self.retries + 1):
            self._wait()
            req = urllib.request.Request(url, headers={"Zotero-API-Version": "3", **(headers or {})})
            req.add_unredirected_header("Zotero-API-Key", self.key)
            try:
                resp = self.opener.open(req, timeout=TIMEOUT)
                self._note_backoff(resp.headers, self.pause)
                return resp
            except urllib.error.HTTPError as exc:
                if 300 <= exc.code < 400 and exc.code != 304:
                    self._note_backoff(exc.headers, self.pause)
                    return exc
                self._note_backoff(exc.headers, self.pause)
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.retries:
                    log("retry", path=path, status=exc.code, attempt=attempt + 1)
                    self._note_backoff(exc.headers, 30 * (attempt + 1))
                    continue
                if exc.code in (401, 403):
                    raise Refused("the API key was refused: check it on zotero.org") from exc
                raise
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                if attempt < self.retries:
                    log("retry", path=path, error=str(exc), attempt=attempt + 1)
                    self.not_before = time.monotonic() + 30 * (attempt + 1)
                    continue
                raise RuntimeError(f"zotero.org unreachable: {exc}") from exc
        raise RuntimeError("unreachable")

    def json(self, path, **params):
        """Decoded JSON and the library version the answer reflects."""
        resp = self.open(path, params)
        with resp:
            body = json.load(resp)
            version = resp.headers.get("Last-Modified-Version")
        return body, int(version) if version else None

    def text(self, path, **params):
        resp = self.open(path, params)
        with resp:
            return resp.read().decode("utf-8"), resp.headers


def check_key(api):
    """The key's user ID, after checking it can read the library and files."""
    try:
        info, _ = api.json("/keys/current")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise Refused("the API key does not exist: create one on zotero.org") from exc
        raise
    access = (info.get("access") or {}).get("user") or {}
    if not access.get("library"):
        raise Refused("the API key cannot read the personal library")
    if not access.get("files"):
        raise Refused("the API key cannot read files: allow file access on zotero.org")
    if not access.get("notes"):
        log("key_warning", detail="the API key cannot read notes, so notes are not backed up")
    if access.get("write"):
        log("key_warning", detail="the API key can write; a read-only key is enough")
    return info["userID"]


def fetch_objects(api, path, param, keys, expected):
    """Full objects for keys, BATCH at a time. Raises Changed when the
    library moves past the version the listing was taken at."""
    out = {}
    keys = sorted(keys)
    for i in range(0, len(keys), BATCH):
        part = keys[i:i + BATCH]
        objs, version = api.json(path, **{param: ",".join(part), "includeTrashed": 1,
                                          "limit": BATCH, "format": "json"})
        if version != expected:
            raise Changed()
        for obj in objs:
            out[obj["key"]] = obj
    return out


class Library:
    """What the drive holds: raw objects under .collector, an index of items,
    and the files under Files/."""

    def __init__(self):
        self.state = read_json(control("state.json"), {})
        self.index = read_json(control("index.json"), {})
        self.collections = read_json(control("collections.json"), {})
        self.searches = read_json(control("searches.json"), {})

    def save(self):
        write_atomically(control("index.json"), dump(self.index))
        write_atomically(control("collections.json"), dump(self.collections))
        write_atomically(control("searches.json"), dump(self.searches))
        write_atomically(control("state.json"), dump(self.state))


def summarize(obj):
    """The parts of an item the index, the CSV and the file pass need."""
    d = obj.get("data", {})
    creators = []
    for c in d.get("creators", []):
        name = c.get("name") or ", ".join(p for p in (c.get("lastName"), c.get("firstName")) if p)
        if name:
            creators.append(name)
    meta = obj.get("meta", {})
    return {
        "version": obj.get("version"),
        "itemType": d.get("itemType"),
        "title": d.get("title") or re.sub(r"<[^>]+>", " ", d.get("note", "")).strip()[:80],
        "creators": "; ".join(creators),
        "year": meta.get("parsedDate", "")[:4],
        "collections": d.get("collections", []),
        "parentItem": d.get("parentItem"),
        "deleted": bool(d.get("deleted")),
        "linkMode": d.get("linkMode"),
        "filename": d.get("filename"),
        "md5": d.get("md5"),
        "mtime": d.get("mtime"),
        "dateModified": d.get("dateModified"),
    }


def move_aside(relpath, date):
    """Move a path in the drive to Removed/<date>/, in its original place."""
    src = os.path.join(STORAGE, relpath)
    if not os.path.lexists(src):
        return False
    dest = os.path.join(STORAGE, REMOVED, date, relpath)
    if os.path.lexists(dest):
        dest += f".{int(time.time())}"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    os.rename(src, dest)
    return True


def sync(api, prefix, lib, date):
    """Bring the raw objects and the index to the library's current version.
    Returns the counts; the version only advances once every step is stored."""
    since = lib.state.get("version", 0)
    if not lib.index:
        since = 0
    for attempt in range(3):
        try:
            items, version = api.json(f"{prefix}/items", since=since, format="versions", includeTrashed=1)
            if version is not None and version < since:
                # The library restarted at a lower version (a reset on
                # zotero.org): fetch everything again. Nothing is removed.
                log("version_reset", stored=since, server=version)
                since = 0
                continue
            colls, v2 = api.json(f"{prefix}/collections", since=since, format="versions")
            searches, v3 = api.json(f"{prefix}/searches", since=since, format="versions")
            if not version == v2 == v3:
                raise Changed()
            if version == since:
                return {"changed": 0, "deleted": 0, "version": version}

            lib.collections.update(fetch_objects(api, f"{prefix}/collections", "collectionKey", colls, version))
            lib.searches.update(fetch_objects(api, f"{prefix}/searches", "searchKey", searches, version))
            objs = fetch_objects(api, f"{prefix}/items", "itemKey", items, version)
            for key, obj in objs.items():
                write_atomically(control("items", f"{key}.json"), dump(obj))
                lib.index[key] = summarize(obj)

            deleted, v4 = api.json(f"{prefix}/deleted", since=since)
            if v4 != version:
                raise Changed()
            gone = 0
            for key in deleted.get("items", []):
                if key in lib.index or os.path.exists(control("items", f"{key}.json")):
                    move_aside(os.path.join(CONTROL, "items", f"{key}.json"), date)
                    move_aside(os.path.join(FILES, key), date)
                    lib.index.pop(key, None)
                    gone += 1
            for key in deleted.get("collections", []):
                lib.collections.pop(key, None)
            for key in deleted.get("searches", []):
                lib.searches.pop(key, None)

            lib.state["version"] = version
            lib.save()
            return {"changed": len(objs), "deleted": gone, "version": version}
        except Changed:
            log("library_changed", attempt=attempt + 1)
            lib.save()
    raise RuntimeError("the library kept changing during the run; the next run continues")


def safe_name(name):
    name = "".join("_" if c in "/\\\0" or ord(c) < 32 else c for c in (name or "")).strip()
    if name in ("", ".", ".."):
        name = "file"
    if len(name.encode()) > 200:
        stem, ext = os.path.splitext(name)
        stem = stem.encode()[:200 - len(ext.encode())].decode(errors="ignore")
        name = stem + ext
    return name


def download(api, prefix, key, md5, dest):
    """Download an attachment's file to dest and verify its MD5."""
    resp = api.open(f"{prefix}/items/{key}/file")
    location = resp.headers.get("Location")
    if location:
        resp.close()
        host = urllib.parse.urlsplit(location).hostname
        try:
            resp = urllib.request.urlopen(urllib.request.Request(location), timeout=TIMEOUT)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"the file host {host} answered {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            # A host the network policy does not allow fails here. Add it to
            # fileHosts.
            raise RuntimeError(f"the file host {host} is unreachable: {exc}") from exc
    digest = hashlib.md5()
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with resp, open(dest, "wb") as f:
        while chunk := resp.read(CHUNK):
            digest.update(chunk)
            f.write(chunk)
        f.flush()
        os.fsync(f.fileno())
    if digest.hexdigest() != md5:
        os.unlink(dest)
        raise RuntimeError("the downloaded file does not match its item's MD5")


def collect_files(api, prefix, lib, date):
    """Download every stored attachment whose file is new or changed.
    Returns (downloaded, missing, failed)."""
    # Records of items gone from the library: their files are in Removed/.
    have = {k: v for k, v in read_json(control("files.json"), {}).items() if k in lib.index}
    downloaded, missing, failed = 0, [], {}
    dirty = 0
    for key in sorted(lib.index):
        item = lib.index[key]
        if item["itemType"] != "attachment" or item["linkMode"] not in STORED or not item["md5"]:
            continue
        name = safe_name(item["filename"])
        target = os.path.join(FILES, key, name)
        prev = have.get(key)
        if (prev and prev["md5"] == item["md5"] and prev["filename"] == name
                and os.path.exists(os.path.join(STORAGE, target))):
            continue
        work = os.path.join(STORAGE, STAGING, "files", key)
        try:
            download(api, prefix, key, item["md5"], work)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                missing.append(key)
                continue
            failed[key] = f"HTTP {exc.code}"
            log("file_error", item=key, error=failed[key])
            continue
        except Refused:
            raise
        except Exception as exc:  # one file's failure must not skip the others
            failed[key] = str(exc)
            log("file_error", item=key, error=str(exc))
            continue
        if prev and prev["filename"] != name:
            move_aside(os.path.join(FILES, key, prev["filename"]), date)
        os.makedirs(os.path.dirname(os.path.join(STORAGE, target)), exist_ok=True)
        os.replace(work, os.path.join(STORAGE, target))
        if item["mtime"]:
            seconds = int(item["mtime"]) / 1000
            os.utime(os.path.join(STORAGE, target), (seconds, seconds))
        have[key] = {"md5": item["md5"], "filename": name}
        downloaded += 1
        dirty += 1
        if dirty >= 20:
            write_atomically(control("files.json"), dump(have))
            dirty = 0
    write_atomically(control("files.json"), dump(have))
    if missing:
        log("files_missing", items=missing[:50], count=len(missing))
    return downloaded, missing, failed


def export(api, prefix, fmt, version):
    """One export of the library's top-level items, all pages. Raises
    Changed if the library moves while it is read."""
    if fmt == "csljson":
        rows = []
        start = 0
        while True:
            page, v = api.json(f"{prefix}/items/top", format=fmt, limit=PAGE, start=start)
            if v is not None and v != version:
                raise Changed()
            got = page.get("items", [])
            rows.extend(got)
            start += PAGE
            if len(got) < PAGE:
                break
        return dump(rows)
    parts = []
    start = 0
    while True:
        body, headers = api.text(f"{prefix}/items/top", format=fmt, limit=PAGE, start=start)
        v = headers.get("Last-Modified-Version")
        if v is not None and int(v) != version:
            raise Changed()
        parts.append(body.strip())
        start += PAGE
        total = int(headers.get("Total-Results") or 0)
        if start >= total:
            break
    return "\n\n".join(p for p in parts if p) + "\n"


def collection_paths(collections):
    names = {}

    def path(key, seen=()):
        if key in names:
            return names[key]
        data = (collections.get(key) or {}).get("data", {})
        parent = data.get("parentCollection")
        name = data.get("name", key)
        full = f"{path(parent, seen + (key,))}/{name}" if parent and parent not in seen else name
        names[key] = full
        return full

    return {k: path(k) for k in collections}


def write_csv(lib, have):
    """Library.csv: one row per top-level item, with its backed-up files."""
    paths = collection_paths(lib.collections)
    children = {}
    for key, item in lib.index.items():
        if item["parentItem"]:
            children.setdefault(item["parentItem"], []).append(key)

    def files_of(key):
        stored, linked = [], []
        for k in [key] + sorted(children.get(key, [])):
            item = lib.index.get(k, {})
            if item.get("itemType") != "attachment":
                continue
            if k in have:
                stored.append(f"{FILES}/{k}/{have[k]['filename']}")
            elif item.get("linkMode") == "linked_file":
                linked.append(item.get("filename") or item.get("title") or k)
        return stored, linked

    rows = []
    for key, item in lib.index.items():
        if item["parentItem"]:
            continue
        stored, linked = files_of(key)
        rows.append({
            "Title": item["title"] or "",
            "Creators": item["creators"],
            "Year": item["year"],
            "Type": item["itemType"],
            "Collections": "; ".join(sorted(paths.get(c, c) for c in item["collections"])),
            "Files": "; ".join(stored),
            "Linked files (not on zotero.org)": "; ".join(linked),
            "In trash": "yes" if item["deleted"] else "",
            "Modified": item["dateModified"] or "",
            "Key": key,
        })
    rows.sort(key=lambda r: (r["Title"].lower(), r["Key"]))
    out = io.StringIO()
    fields = ["Title", "Creators", "Year", "Type", "Collections", "Files",
              "Linked files (not on zotero.org)", "In trash", "Modified", "Key"]
    writer = csv.DictWriter(out, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
    write_atomically(os.path.join(STORAGE, INDEX_CSV), out.getvalue())


def main():
    with open(CONFIG) as f:
        cfg = json.load(f)
    started = now()
    date = started.date().isoformat()
    try:
        with open(os.path.join(CREDENTIALS, "apiKey")) as f:
            key = f.read().strip()
    except FileNotFoundError:
        key = ""
    status_path = control("status.json")
    status = read_json(status_path, {})
    status["lastAttempt"] = started.isoformat()
    problems = []
    result = {}

    api = Api(cfg, key)
    lib = Library()
    try:
        if not key:
            raise Refused("no API key is configured")
        user = check_key(api)
        prefix = f"/users/{user}"
        result.update(sync(api, prefix, lib, date))
        log("synced", **result)

        downloaded, missing, failed = collect_files(api, prefix, lib, date)
        result.update(downloaded=downloaded, missing=len(missing), failed=len(failed))
        if failed:
            problems.append(f"{len(failed)} file(s) failed to download")

        version = lib.state.get("version")
        exported = lib.state.get("exported", {})
        for fmt in cfg["exports"]:
            if exported.get(fmt) == version and os.path.exists(os.path.join(STORAGE, EXPORTS[fmt])):
                continue
            try:
                write_atomically(os.path.join(STORAGE, EXPORTS[fmt]), export(api, prefix, fmt, version))
                exported[fmt] = version
            except Changed:
                log("export_deferred", format=fmt, detail="the library changed; the next run exports it")
        lib.state["exported"] = exported
        lib.save()
        write_csv(lib, read_json(control("files.json"), {}))
    except Refused as exc:
        problems.append(str(exc))
    except Exception as exc:
        problems.append(f"{type(exc).__name__}: {exc}")

    if problems:
        status["lastError"] = "; ".join(problems)
    else:
        status["lastSuccess"] = started.isoformat()
        status.pop("lastError", None)
    status["lastResult"] = result
    write_atomically(status_path, dump(status))
    log("run_done", source=cfg["source"], problems=problems, **result)
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
