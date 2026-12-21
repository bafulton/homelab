"""Write the tailnet's Pocket ID group memberships for the tailscale workspace.

Runs as an init container of the tailscale workspace's runner pod, before
OpenTofu plans. It signs in as Pocket ID's People Sync client (client
credentials, users:read), reads every user, and writes only the email
addresses of enabled members of each group it is asked for:

    {"version": 1, "generated_at": "<RFC 3339>", "groups": {"role-household": [...], ...}}

Raw user records, claims and tokens never leave this process. Any doubt about
the data - an HTTP error, an inconsistent page, a duplicate or malformed
record - exits non-zero without writing, so OpenTofu never plans from partial
data. Completeness rests on the pagination totals: the user list's groups carry
a userCount that this endpoint always reports as 0.

Standard library only. Environment:

    POCKET_ID_URL            default https://auth.fultonhuffman.com
    POCKET_ID_CLIENT_ID      People Sync's client ID
    POCKET_ID_CLIENT_SECRET  People Sync's client secret
    PEOPLE_SYNC_GROUPS       comma-separated Pocket ID group names
    PEOPLE_SYNC_OUTPUT       where to write the memberships file
"""

import base64
import datetime
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

PAGE_SIZE = 100
MAX_PAGES = 100
USER_AGENT = "homelab-people-sync"
# Tailscale login names are email addresses.
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class SyncError(Exception):
    """The data cannot be trusted; nothing is written."""


def http_json(method, url, headers, body=None, timeout=30):
    request = urllib.request.Request(url, data=body, method=method, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise SyncError(f"{method} {urllib.parse.urlsplit(url).path}: HTTP {response.status}")
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise SyncError(f"{method} {urllib.parse.urlsplit(url).path}: HTTP {error.code}") from None
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        raise SyncError(f"{method} {urllib.parse.urlsplit(url).path}: {type(error).__name__}") from None


def access_token(base_url, client_id, client_secret, fetch=http_json):
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    body = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "scope": "users:read",
        "resource": f"{base_url}/api",
    }).encode()
    token = fetch("POST", f"{base_url}/api/oidc/token", {
        "Authorization": f"Basic {basic}",
        "Content-Type": "application/x-www-form-urlencoded",
    }, body)
    if not isinstance(token, dict) or not isinstance(token.get("access_token"), str) or not token["access_token"]:
        raise SyncError("token response has no access_token")
    if str(token.get("token_type", "")).lower() != "bearer":
        raise SyncError("token response is not a bearer token")
    return token["access_token"]


def fetch_users(base_url, token, fetch=http_json, page_size=PAGE_SIZE):
    """Every user, following Pocket ID's pagination and checking each page against the first."""
    users, first = [], None
    page = 1
    while True:
        query = urllib.parse.urlencode({"pagination[page]": page, "pagination[limit]": page_size})
        body = fetch("GET", f"{base_url}/api/admin/users?{query}", {"Authorization": f"Bearer {token}"})
        if not isinstance(body, dict) or not isinstance(body.get("data"), list) or not isinstance(body.get("pagination"), dict):
            raise SyncError(f"page {page}: not a paginated user list")
        meta = body["pagination"]
        for key in ("totalPages", "totalItems", "currentPage", "itemsPerPage"):
            if not isinstance(meta.get(key), int) or isinstance(meta.get(key), bool) or meta[key] < 0:
                raise SyncError(f"page {page}: pagination.{key} is missing or invalid")
        if meta["currentPage"] != page:
            raise SyncError(f"asked for page {page}, got page {meta['currentPage']}")
        # The server may not honor the requested limit; trust what it reports,
        # but it must report the same thing on every page.
        if first is None:
            first = meta
            if meta["itemsPerPage"] < 1:
                raise SyncError("pagination.itemsPerPage is zero")
            expected_pages = -(-meta["totalItems"] // meta["itemsPerPage"])
            if meta["totalPages"] != expected_pages and not (meta["totalItems"] == 0 and meta["totalPages"] in (0, 1)):
                raise SyncError("pagination.totalPages disagrees with totalItems and itemsPerPage")
            if meta["totalPages"] > MAX_PAGES:
                raise SyncError(f"more than {MAX_PAGES} pages of users")
        elif any(meta[key] != first[key] for key in ("totalPages", "totalItems", "itemsPerPage")):
            raise SyncError(f"page {page}: totals changed while paging")
        data = body["data"]
        last = page >= max(first["totalPages"], 1)
        expected = first["totalItems"] - (page - 1) * first["itemsPerPage"] if last else first["itemsPerPage"]
        if len(data) != expected:
            raise SyncError(f"page {page}: {len(data)} users, expected {expected}")
        users.extend(data)
        if last:
            break
        page += 1
    if len(users) != first["totalItems"]:
        raise SyncError(f"read {len(users)} users, Pocket ID reports {first['totalItems']}")
    return users


def memberships(users, wanted):
    """{group: sorted emails of enabled members}, after checking every record."""
    ids, emails = set(), set()
    result = {group: set() for group in wanted}
    for index, user in enumerate(users):
        if not isinstance(user, dict):
            raise SyncError(f"user {index} is not an object")
        user_id, email, disabled, groups = user.get("id"), user.get("email"), user.get("disabled"), user.get("userGroups")
        if not isinstance(user_id, str) or not user_id:
            raise SyncError(f"user {index} has no id")
        if user_id in ids:
            raise SyncError(f"user {index} repeats an id")
        ids.add(user_id)
        if not isinstance(disabled, bool):
            raise SyncError(f"user {index} has no disabled flag")
        if not isinstance(groups, list):
            raise SyncError(f"user {index} has no userGroups")
        names = set()
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("name"), str) or not group["name"]:
                raise SyncError(f"user {index} has a malformed group")
            if group["name"] in names:
                raise SyncError(f"user {index} lists group {group['name']} twice")
            names.add(group["name"])
        if disabled or not names & set(wanted):
            continue
        if not isinstance(email, str) or not EMAIL.match(email):
            raise SyncError(f"user {index} is a member of a synced group with no valid email")
        if email.lower() in emails:
            raise SyncError(f"user {index} repeats an email")
        emails.add(email.lower())
        for group in names & set(wanted):
            result[group].add(email)
    return {group: sorted(members) for group, members in result.items()}


def write_atomically(path, document):
    directory = os.path.dirname(os.path.abspath(path))
    fd, temporary = tempfile.mkstemp(dir=directory, prefix=".people-sync-")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(document, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def main(environ=os.environ, fetch=http_json, now=None):
    try:
        base_url = environ.get("POCKET_ID_URL", "https://auth.fultonhuffman.com").rstrip("/")
        if not base_url.startswith("https://"):
            raise SyncError("POCKET_ID_URL must be https")
        wanted = [group.strip() for group in environ.get("PEOPLE_SYNC_GROUPS", "").split(",") if group.strip()]
        if not wanted:
            raise SyncError("PEOPLE_SYNC_GROUPS is empty")
        for key in ("POCKET_ID_CLIENT_ID", "POCKET_ID_CLIENT_SECRET", "PEOPLE_SYNC_OUTPUT"):
            if not environ.get(key):
                raise SyncError(f"{key} is not set")
        token = access_token(base_url, environ["POCKET_ID_CLIENT_ID"], environ["POCKET_ID_CLIENT_SECRET"], fetch)
        users = fetch_users(base_url, token, fetch)
        groups = memberships(users, wanted)
        now = now or datetime.datetime.now(datetime.timezone.utc)
        write_atomically(environ["PEOPLE_SYNC_OUTPUT"], {
            "version": 1,
            "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "groups": groups,
        })
    except SyncError as error:
        print(f"people-sync: {error}; nothing written", file=sys.stderr)
        return 1
    summary = ", ".join(f"{group} {len(members)}" for group, members in groups.items())
    print(f"people-sync: {len(users)} users read; enabled members: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
