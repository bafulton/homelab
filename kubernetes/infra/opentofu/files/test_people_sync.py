"""Tests for people_sync.py against synthetic Pocket ID responses.

    python3 -m unittest discover -s kubernetes/infra/opentofu/files
"""

import datetime
import json
import os
import tempfile
import unittest
import urllib.parse

import people_sync

BASE = "https://pocket-id.example.test"
NOW = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)


def user(index, *groups, disabled=False, **overrides):
    record = {
        "id": f"id-{index}",
        "email": f"person{index}@example.test",
        "disabled": disabled,
        # Pocket ID's user list reports every group's userCount as 0.
        "userGroups": [{"name": group, "userCount": 0} for group in groups],
        "customClaims": [{"key": "secret-claim", "value": "never-written"}],
    }
    record.update(overrides)
    return record


class FakePocketID:
    """Serves users in pages of `per_page`, whatever limit is asked for."""

    def __init__(self, users, per_page=2, token=None, pages=None):
        self.users, self.per_page = users, per_page
        self.token = token if token is not None else {"access_token": "t", "token_type": "Bearer"}
        self.pages = pages or {}
        self.requests = []

    def __call__(self, method, url, headers, body=None):
        self.requests.append((method, url))
        path, _, query = url.partition("?")
        if path == f"{BASE}/api/oidc/token":
            assert method == "POST" and headers["Authorization"].startswith("Basic ")
            form = urllib.parse.parse_qs(body.decode())
            assert form["grant_type"] == ["client_credentials"] and form["scope"] == ["users:read"]
            return self.token
        assert path == f"{BASE}/api/admin/users" and headers["Authorization"] == "Bearer t"
        page = int(urllib.parse.parse_qs(query)["pagination[page]"][0])
        if page in self.pages:
            return self.pages[page]
        start = (page - 1) * self.per_page
        total = len(self.users)
        return {
            "data": self.users[start:start + self.per_page],
            "pagination": {
                "totalPages": -(-total // self.per_page),
                "totalItems": total,
                "currentPage": page,
                "itemsPerPage": self.per_page,
            },
        }


class PeopleSyncTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.output = os.path.join(self.directory.name, "memberships.json")
        self.environ = {
            "POCKET_ID_URL": BASE,
            "POCKET_ID_CLIENT_ID": "client",
            "POCKET_ID_CLIENT_SECRET": "secret",
            "PEOPLE_SYNC_GROUPS": "role-admins,role-household,role-researchers",
            "PEOPLE_SYNC_OUTPUT": self.output,
        }

    def tearDown(self):
        self.directory.cleanup()

    def run_sync(self, fake):
        return people_sync.main(self.environ, fetch=fake, now=NOW)

    def written(self):
        with open(self.output) as handle:
            return json.load(handle)

    def assert_fails(self, fake, message):
        with self.subTest(message=message):
            self.assertEqual(self.run_sync(fake), 1)
            self.assertFalse(os.path.exists(self.output), "nothing may be written on failure")

    def test_follows_every_page_and_ignores_the_requested_limit(self):
        users = list([
            user(1, "role-admins", "role-household", "role-researchers", "app-jellyfin"),
            user(2, "role-household", "role-researchers"),
            user(3, "role-household"),
            user(4, "app-jellyfin"),
            user(5, "role-researchers"),
        ])
        fake = FakePocketID(users, per_page=2)
        self.assertEqual(self.run_sync(fake), 0)
        self.assertEqual(sum(1 for method, _ in fake.requests if method == "GET"), 3)
        self.assertEqual(self.written(), {
            "version": 1,
            "generated_at": "2026-01-02T03:04:05Z",
            "groups": {
                "role-admins": ["person1@example.test"],
                "role-household": ["person1@example.test", "person2@example.test", "person3@example.test"],
                "role-researchers": ["person1@example.test", "person2@example.test", "person5@example.test"],
            },
        })

    def test_writes_only_memberships(self):
        fake = FakePocketID(list([user(1, "role-household")]))
        self.assertEqual(self.run_sync(fake), 0)
        with open(self.output) as handle:
            text = handle.read()
        for leaked in ("secret-claim", "never-written", "id-1", "app-"):
            self.assertNotIn(leaked, text)

    def test_disabled_users_are_left_out(self):
        users = list([user(1, "role-household"), user(2, "role-household", disabled=True)])
        self.assertEqual(self.run_sync(FakePocketID(users)), 0)
        self.assertEqual(self.written()["groups"]["role-household"], ["person1@example.test"])

    def test_groups_nobody_is_in_are_written_empty(self):
        self.assertEqual(self.run_sync(FakePocketID(list([user(1, "role-household")]))), 0)
        self.assertEqual(self.written()["groups"]["role-researchers"], [])

    def test_no_users(self):
        self.assertEqual(self.run_sync(FakePocketID([])), 0)
        self.assertEqual(self.written()["groups"], {"role-admins": [], "role-household": [], "role-researchers": []})

    def test_unsynced_members_need_no_email(self):
        users = list([user(1, "role-household"), user(2, "app-jellyfin", email="")])
        self.assertEqual(self.run_sync(FakePocketID(users)), 0)

    def test_rejects_untrustworthy_data(self):
        good = lambda: list([user(1, "role-household"), user(2, "role-household"), user(3, "role-researchers")])
        page = lambda data, **meta: {"data": data, "pagination": {
            "totalPages": 2, "totalItems": 3, "currentPage": 2, "itemsPerPage": 2, **meta}}
        cases = {
            "token refused": FakePocketID(good(), token={"error": "invalid_client"}),
            "not a bearer token": FakePocketID(good(), token={"access_token": "t", "token_type": "mac"}),
            "short page": FakePocketID(good(), pages={2: page([])}),
            "wrong page number": FakePocketID(good(), pages={2: page(good()[2:], currentPage=1)}),
            "totals change while paging": FakePocketID(good(), pages={2: page(good()[2:], totalItems=4)}),
            "missing pagination": FakePocketID(good(), pages={2: {"data": good()[2:]}}),
            "duplicate id": FakePocketID(list([user(1, "role-household"), user(1, "role-household")])),
            "duplicate email": FakePocketID(list([user(1, "role-household"), user(2, "role-household", email="PERSON1@example.test")])),
            "missing id": FakePocketID(list([user(1, "role-household", id="")])),
            "missing disabled flag": FakePocketID(list([user(1, "role-household", disabled=None)])),
            "missing groups": FakePocketID([user(1, userGroups=None)]),
            "malformed group": FakePocketID([user(1, userGroups=[{"userCount": 0}])]),
            "group listed twice": FakePocketID([user(1, "role-household", "role-household")]),
            "synced member without email": FakePocketID(list([user(1, "role-household", email=None)])),
        }
        for message, fake in cases.items():
            self.assert_fails(fake, message)

    def test_http_failures(self):
        def outage(method, url, headers, body=None):
            raise people_sync.SyncError(f"{method}: HTTP 503")
        self.assert_fails(outage, "outage")

    def test_configuration(self):
        base = dict(self.environ)
        for key, value in [("POCKET_ID_URL", "http://pocket-id.example.test"), ("PEOPLE_SYNC_GROUPS", " , "),
                           ("POCKET_ID_CLIENT_SECRET", ""), ("PEOPLE_SYNC_OUTPUT", "")]:
            with self.subTest(key=key):
                self.environ = base | {key: value}
                self.assertEqual(self.run_sync(FakePocketID([])), 1)
                self.assertFalse(os.path.exists(self.output))

if __name__ == "__main__":
    unittest.main()


# Real public keys, generated for these tests; the private halves were discarded.
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDax/Ss0cykf/fc7MjnhIoHpjlShe6FDRMtQ+/vVEWih person@example.test"
RSA_KEY = "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQDEfJ/285iQTWbd3IjRiH7CSTcIhdrNRPRsyEokHNVOtlcglEORYktGsSmTOcdENzneUHpwqkszvuDBLg5+fucvhgMFfnVFbn//hDde+LKC5Y6fh85VDKpD+URG6kcIOM0/fN50YtGN0PZKDimZfnaJrcSR0+Be+3O7ezX+YP8Z7XCHsQ0+TAF+DPdCn9+tw5XcNij+P4JhjTtIJC95LxWwVxQbdNyLAc8x+AIsiHpv5O7nd6/1pErYmKISvLoeZBqjSx4TcDPguhxwjF/9mFEld20OznZJ6GCiJPIiyU0XXfVlo73TypX6ik2/tJFX0kEAqW6d68tOAil7J9wEqlSYJzXVhWxDDPZSMZk5EmL9zEC3KKar6ekZnZTstF0ciI9NRCAfHsV+KyAq3XiwSGO0a3kCf5R2pa3R+AnvbnZxXri9dx+QlkN6XWEijjuPgdrD8Hbj1iqaGU1YL7tiD1HUBKi0WjuycOju1jfCjv3wfk9LpP9nfEblB51HU6eRNL8="
ECDSA_KEY = "ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBFNx0F1IM9jWm54N4C3SmSD4hfImLvfQUhlphXy7q+6mBVYhSh4p1IQLqa11tVAzeGTV9ajaWB76mEPuK/js5Nc="
ECDSA_521_KEY = "ecdsa-sha2-nistp521 AAAAE2VjZHNhLXNoYTItbmlzdHA1MjEAAAAIbmlzdHA1MjEAAACFBAA6M7YY3RjiI0oDThdZzHmpPZywYxuSXSyrwlGopi94+EJs9HNXzLD+5zvWne96y8Y9Xpcfa2eZ2Y8seZzSBp0OnADYYlengwQg/clMCPNe4mxT4d9FtMR1n3IUGHByCbamgRnS08F/0k1vhz0b4kRSTOhOW4a1LX2hZBd0SBn6fARMgg=="


def researcher(index, uid, username=None, keys=KEY, disabled=False, groups=("role-researchers",)):
    custom = [{"key": "uid", "value": str(uid)}]
    if keys is not None:
        custom.append({"key": "ssh_keys", "value": keys})
    return user(index, *groups, disabled=disabled, username=username or f"person{index}", customClaims=custom)


class SlurmAccountsTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.output = os.path.join(self.directory.name, "accounts.json")
        self.environ = {
            "POCKET_ID_URL": BASE,
            "POCKET_ID_CLIENT_ID": "client",
            "POCKET_ID_CLIENT_SECRET": "secret",
            "PEOPLE_SYNC_MODE": "slurm-accounts",
            "PEOPLE_SYNC_GROUPS": "role-researchers",
            "PEOPLE_SYNC_OUTPUT": self.output,
        }

    def tearDown(self):
        self.directory.cleanup()

    def run_sync(self, users):
        return people_sync.main(self.environ, FakePocketID(users), NOW)

    def accounts(self, users):
        self.assertEqual(self.run_sync(users), 0)
        with open(self.output) as handle:
            document = json.load(handle)
        self.assertEqual(set(document), {"version", "generated_at", "accounts"})
        return document["accounts"]

    def assert_rejected(self, users):
        self.assertEqual(self.run_sync(users), 1)
        self.assertFalse(os.path.exists(self.output))

    def test_writes_members_sorted_by_uid(self):
        accounts = self.accounts([
            researcher(1, 2002, keys=KEY + "\n\n" + KEY.replace("person", "laptop")),
            researcher(2, 2001),
            user(3, "role-household"),
        ])
        self.assertEqual([a["username"] for a in accounts], ["person2", "person1"])
        self.assertEqual(accounts[1]["ssh_keys"], [KEY, KEY.replace("person", "laptop")])
        self.assertTrue(all(a["active"] for a in accounts))
        self.assertNotIn("email", json.dumps(accounts))

    def test_disabled_members_keep_their_uid_but_no_keys(self):
        accounts = self.accounts([researcher(1, 2001), researcher(2, 2002, disabled=True)])
        self.assertEqual(accounts[1], {"username": "person2", "uid": 2002, "active": False, "ssh_keys": []})

    def test_a_member_without_a_starter_key_is_fine(self):
        self.assertEqual(self.accounts([researcher(1, 2001, keys=None)])[0]["ssh_keys"], [])

    def test_accepts_each_key_type(self):
        keys = "\n".join([KEY, RSA_KEY, ECDSA_KEY, ECDSA_521_KEY])
        self.assertEqual(self.accounts([researcher(1, 2001, keys=keys)])[0]["ssh_keys"], keys.split("\n"))

    def test_rejects_a_short_rsa_key(self):
        # The modulus is the last field: keep its length prefix honest but make it 1024 bits.
        import base64
        blob = base64.b64decode(RSA_KEY.split(" ")[1])
        e_end = 4 + 7 + 4 + int.from_bytes(blob[11:15], "big")
        short = blob[:e_end] + (129).to_bytes(4, "big") + b"\0" + b"\xff" * 128
        self.assert_rejected([researcher(1, 2001, keys="ssh-rsa " + base64.b64encode(short).decode())])

    def test_last_enabled_member_disabled_writes_no_active_accounts(self):
        # Revoking the last researcher must apply, not leave their access in place.
        accounts = self.accounts([researcher(1, 2001, disabled=True)])
        self.assertEqual(accounts, [{"username": "person1", "uid": 2001, "active": False, "ssh_keys": []}])

    def test_an_empty_group_is_written_empty(self):
        # Whether to apply no researchers at all is the workspace's decision.
        self.assertEqual(self.accounts([user(1, "role-household")]), [])

    def test_uids_are_unique_across_every_user(self):
        # Someone who left the group keeps their claim, so their UID stays taken.
        self.assert_rejected([researcher(1, 2001), researcher(2, 2001, groups=("role-household",))])

    def test_rejects_untrustworthy_accounts(self):
        cases = {
            "system account's username": [researcher(1, 2001, username="slurm")],
            "group's name as a username": [researcher(1, 2001, username="slurm-login")],
            "no uid": [user(1, "role-researchers", username="person1")],
            "uid too low": [researcher(1, 1000)],
            "uid too high": [researcher(1, 3000)],
            "uid not decimal": [researcher(1, "0x7d1")],
            "username with a capital": [researcher(1, 2001, username="Person")],
            "username too long": [researcher(1, 2001, username="p" * 33)],
            "repeated username": [researcher(1, 2001, username="same"), researcher(2, 2002, username="same")],
            "key with options": [researcher(1, 2001, keys='command="/bin/sh" ' + KEY)],
            "not a key": [researcher(1, 2001, keys="hello")],
            "empty key": [researcher(1, 2001, keys="ssh-ed25519 AAAA")],
            "truncated key": [researcher(1, 2001, keys=KEY.split(" ")[0] + " " + KEY.split(" ")[1][:-8])],
            "key of another type": [researcher(1, 2001, keys="ssh-ed25519 " + ECDSA_KEY.split(" ")[1])],
            "bad base64": [researcher(1, 2001, keys="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA=")],
            "repeated claim": [user(1, "role-researchers", username="person1", customClaims=[
                {"key": "uid", "value": "2001"}, {"key": "uid", "value": "2002"}])],
            "claim value not a string": [user(1, "role-researchers", username="person1", customClaims=[
                {"key": "uid", "value": 2001}])],
        }
        for name, users in cases.items():
            with self.subTest(name):
                self.assert_rejected(users)

    def test_one_group_only(self):
        self.environ["PEOPLE_SYNC_GROUPS"] = "role-researchers,role-admins"
        self.assert_rejected([researcher(1, 2001)])

    def test_memberships_mode_ignores_claims(self):
        # The tailscale workspace must keep working whatever the Slurm claims say.
        self.environ["PEOPLE_SYNC_MODE"] = "memberships"
        self.assertEqual(self.run_sync([researcher(1, "bogus")]), 0)
        with open(self.output) as handle:
            self.assertNotIn("uid", handle.read())

    def test_unknown_mode(self):
        self.environ["PEOPLE_SYNC_MODE"] = "everything"
        self.assert_rejected([researcher(1, 2001)])
