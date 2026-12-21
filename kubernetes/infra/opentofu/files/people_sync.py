"""Write what an OpenTofu workspace needs from Pocket ID, and nothing else.

Runs as an init container of a workspace's runner pod, before OpenTofu plans.
It signs in as Pocket ID's People Sync client (client credentials, users:read)
and reads every user. PEOPLE_SYNC_MODE picks the output:

memberships (default, the tailscale workspace): only the email addresses of
enabled members of each group it is asked for:

    {"version": 1, "generated_at": "<RFC 3339>", "groups": {"role-household": [...], ...}}

slurm-accounts (the slurm-accounts workspace): every member of the one group
it is asked for, enabled or not, with the Unix account Slurm's login node
needs. A disabled member keeps their UID, so their files keep their owner;
only enabled members carry keys:

    {"version": 1, "generated_at": "<RFC 3339>", "accounts": [
        {"username": "...", "uid": 2001, "active": true, "ssh_keys": ["ssh-ed25519 ..."]}, ...]}

The UID is the `uid` custom claim, decimal, 2001-2999. It must be unique among
every user that has one, members or not, so a UID is never handed out twice
while its previous owner is still in Pocket ID. The username must not be a
system account's (RESERVED_USERNAMES). `ssh_keys` is the starter key claim: one
OpenSSH public key per line, with no options, whose encoded key must be
well formed and of the type it names. A group with no members, or with no
enabled ones, is written as it is; the slurm-accounts workspace decides
whether to apply that.

Raw user records, claims and tokens never leave this process. Any doubt about
the data - an HTTP error, an inconsistent page, a duplicate or malformed
record - exits non-zero without writing, so OpenTofu never plans from partial
data. Completeness rests on the pagination totals: the user list's groups carry
a userCount that this endpoint always reports as 0.

Standard library only. Environment:

    POCKET_ID_URL            default https://auth.fultonhuffman.com
    POCKET_ID_CLIENT_ID      People Sync's client ID
    POCKET_ID_CLIENT_SECRET  People Sync's client secret
    PEOPLE_SYNC_MODE         memberships (default) or slurm-accounts
    PEOPLE_SYNC_GROUPS       comma-separated Pocket ID group names (exactly
                             one for slurm-accounts)
    PEOPLE_SYNC_OUTPUT       where to write the output file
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
# Unix login names, as the Slurm login node accepts them.
USERNAME = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
# Names a login image's system accounts and groups use (Debian and Ubuntu base
# accounts, Slurm's, the database's) and the two researcher groups. The login
# node also skips any name its image has; refusing these here fails the run
# instead, so the mistake is seen. Keep in step with opentofu/slurm-accounts.
RESERVED_USERNAMES = frozenset("""
    root daemon bin sys sync games man lp mail news uucp proxy www-data backup
    list irc gnats nobody _apt messagebus sshd systemd-network systemd-resolve
    systemd-timesync ubuntu admin slurm slurmrestd munge mysql mariadb
    role-researchers slurm-login
""".split())
UID_MIN, UID_MAX = 2001, 2999
# One OpenSSH public key: type, base64 blob, optional comment. No options, so
# a claim can never add command= or from= restrictions (or lift them).
SSH_KEY = re.compile(
    r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com"
    r"|sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/]+={0,3}( [ -~]*)?$"
)
# The fields after the type name in each key type's encoding, as
# (exact value or None for any, exact length or None for any).
KEY_FIELDS = {
    "ssh-ed25519": [(None, 32)],
    "sk-ssh-ed25519@openssh.com": [(None, 32), (None, None)],
    "ssh-rsa": [(None, None), (None, None)],
    "ecdsa-sha2-nistp256": [(b"nistp256", None), (None, 65)],
    "ecdsa-sha2-nistp384": [(b"nistp384", None), (None, 97)],
    "ecdsa-sha2-nistp521": [(b"nistp521", None), (None, 133)],
    "sk-ecdsa-sha2-nistp256@openssh.com": [(b"nistp256", None), (None, 65), (None, None)],
}
MIN_RSA_BITS = 2048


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


def checked(users):
    """(index, user, group names) for every record, after checking its shape."""
    ids, out = set(), []
    for index, user in enumerate(users):
        if not isinstance(user, dict):
            raise SyncError(f"user {index} is not an object")
        user_id, disabled, groups = user.get("id"), user.get("disabled"), user.get("userGroups")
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
        out.append((index, user, names))
    return out


def memberships(users, wanted):
    """{group: sorted emails of enabled members}, after checking every record."""
    emails = set()
    result = {group: set() for group in wanted}
    for index, user, names in checked(users):
        email, disabled = user.get("email"), user["disabled"]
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


def claims(index, user):
    """{key: value} of a user's custom claims, all strings, each key once."""
    entries = user.get("customClaims", [])
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        raise SyncError(f"user {index} has malformed customClaims")
    out = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("key"), str) or not isinstance(entry.get("value"), str):
            raise SyncError(f"user {index} has a malformed custom claim")
        if entry["key"] in out:
            raise SyncError(f"user {index} repeats a custom claim")
        out[entry["key"]] = entry["value"]
    return out


def is_public_key(line):
    """One OpenSSH public key line whose encoded key matches the type it names."""
    if not SSH_KEY.match(line):
        return False
    kind, blob = line.split(" ")[:2]
    try:
        data = base64.b64decode(blob, validate=True)
    except ValueError:
        return False
    fields = []
    while data:
        if len(data) < 4 or len(data) < 4 + int.from_bytes(data[:4], "big"):
            return False
        length = int.from_bytes(data[:4], "big")
        fields.append(data[4:4 + length])
        data = data[4 + length:]
    expected = KEY_FIELDS[kind]
    if len(fields) != 1 + len(expected) or fields[0] != kind.encode():
        return False
    for field, (value, length) in zip(fields[1:], expected):
        if not field or (value is not None and field != value) or (length is not None and len(field) != length):
            return False
    if kind.startswith("ecdsa-") or kind.startswith("sk-ecdsa-"):
        return fields[2][0] == 4  # an uncompressed point
    if kind == "ssh-rsa":
        return len(fields[2].lstrip(b"\0")) * 8 >= MIN_RSA_BITS
    return True


def parse_uid(index, value):
    if not re.fullmatch(r"[0-9]{4}", value) or not UID_MIN <= int(value) <= UID_MAX:
        raise SyncError(f"user {index} has a uid claim outside {UID_MIN}-{UID_MAX}")
    return int(value)


def slurm_accounts(users, group):
    """Every member of `group`, enabled or not, sorted by UID, after checking every record."""
    uid_owner, usernames, accounts = {}, set(), []
    for index, user, names in checked(users):
        user_claims = claims(index, user)
        uid = parse_uid(index, user_claims["uid"]) if "uid" in user_claims else None
        if uid is not None:
            if uid in uid_owner:
                raise SyncError(f"users {uid_owner[uid]} and {index} share a uid")
            uid_owner[uid] = index
        if group not in names:
            continue
        if uid is None:
            raise SyncError(f"user {index} is a member of {group} with no uid claim")
        username = user.get("username")
        if not isinstance(username, str) or not USERNAME.match(username):
            raise SyncError(f"user {index} is a member of {group} with no valid Unix username")
        if username in RESERVED_USERNAMES:
            raise SyncError(f"user {index} is a member of {group} with a system account's username")
        if username in usernames:
            raise SyncError(f"user {index} repeats a username")
        usernames.add(username)
        active = not user["disabled"]
        keys = []
        for line in user_claims.get("ssh_keys", "").splitlines():
            line = line.strip()
            if not line:
                continue
            if not is_public_key(line):
                raise SyncError(f"user {index} has an ssh_keys line that is not one valid OpenSSH public key")
            keys.append(line)
        accounts.append({"username": username, "uid": uid, "active": active, "ssh_keys": keys if active else []})
    return sorted(accounts, key=lambda account: account["uid"])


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
        mode = environ.get("PEOPLE_SYNC_MODE", "memberships")
        if mode not in ("memberships", "slurm-accounts"):
            raise SyncError("PEOPLE_SYNC_MODE must be memberships or slurm-accounts")
        wanted = [group.strip() for group in environ.get("PEOPLE_SYNC_GROUPS", "").split(",") if group.strip()]
        if not wanted:
            raise SyncError("PEOPLE_SYNC_GROUPS is empty")
        if mode == "slurm-accounts" and len(wanted) != 1:
            raise SyncError("slurm-accounts takes exactly one group in PEOPLE_SYNC_GROUPS")
        for key in ("POCKET_ID_CLIENT_ID", "POCKET_ID_CLIENT_SECRET", "PEOPLE_SYNC_OUTPUT"):
            if not environ.get(key):
                raise SyncError(f"{key} is not set")
        token = access_token(base_url, environ["POCKET_ID_CLIENT_ID"], environ["POCKET_ID_CLIENT_SECRET"], fetch)
        users = fetch_users(base_url, token, fetch)
        now = now or datetime.datetime.now(datetime.timezone.utc)
        document = {"version": 1, "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
        if mode == "slurm-accounts":
            document["accounts"] = slurm_accounts(users, wanted[0])
            active = sum(account["active"] for account in document["accounts"])
            summary = f"{wanted[0]}: {len(document['accounts'])} accounts, {active} enabled"
        else:
            document["groups"] = memberships(users, wanted)
            summary = "enabled members: " + ", ".join(
                f"{group} {len(members)}" for group, members in document["groups"].items())
        write_atomically(environ["PEOPLE_SYNC_OUTPUT"], document)
    except SyncError as error:
        print(f"people-sync: {error}; nothing written", file=sys.stderr)
        return 1
    print(f"people-sync: {len(users)} users read; {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
