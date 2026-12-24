#!/usr/bin/env python3
"""Fixture tests for files/archive_guard.py.

Each test builds a fake drive: a directory, a mountinfo file describing it, a
Btrfs sysfs tree and a filesystem UUID. The real ioctls, process killing and
API calls are replaced; everything else runs as in the pod.
"""
import importlib.util
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "files" / "archive_guard.py"
spec = importlib.util.spec_from_file_location("archive_guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

FSID = "bb9489a2-fa4e-4b15-b87b-f13e8798e465"
OTHER = "0f0f0f0f-0000-4000-8000-000000000000"


def stopped(pid):
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                           capture_output=True, text=True).stdout.strip()
    return state.startswith("T")


class FakeCluster:
    def __init__(self, state=guard.ENABLED, fail=False):
        self.value, self.fail, self.writes = state, fail, []

    def state(self):
        if self.fail:
            raise OSError("API unreachable")
        return self.value

    def set_state(self, value, create=False):
        if self.fail:
            raise OSError("API unreachable")
        self.value = value
        self.writes.append(value)


class Drive:
    """A fake archive drive under a temporary directory."""

    def __init__(self, tmp, fsid=FSID, mounted=True, fstype="btrfs", superopts="rw"):
        self.tmp = pathlib.Path(tmp)
        self.root = self.tmp / "drive"
        self.root.mkdir()
        self.fsid = fsid
        self.mountinfo = self.tmp / "mountinfo"
        lines = ["22 1 0:21 / / rw,relatime - overlay overlay rw\n"]
        if mounted:
            lines.append(f"40 22 0:45 / {self.root} ro,relatime - {fstype} /dev/dm-0 "
                         f"{superopts},space_cache=v2,subvolid=5,subvol=/\n")
        self.mountinfo.write_text("".join(lines))
        self.sysfs = self.tmp / "sysfs"
        blockdev = self.tmp / "block" / "dm-0"
        (blockdev / "slaves").mkdir(parents=True)
        self.slave_target = self.tmp / "block" / "sdb1"
        self.slave_target.mkdir()
        (blockdev / "slaves" / "sdb1").symlink_to(self.slave_target)
        fs = self.sysfs / fsid
        (fs / "devices").mkdir(parents=True)
        (fs / "devices" / "dm-0").symlink_to(blockdev)
        (fs / "devinfo" / "1").mkdir(parents=True)
        self.set_errors(0)

    def set_errors(self, write_errs):
        (self.sysfs / self.fsid / "devinfo" / "1" / "error_stats").write_text(
            f"write_errs {write_errs}\nread_errs 0\nflush_errs 0\n"
            "corruption_errs 0\ngeneration_errs 0\n")

    def mark(self, site="university", filesystem=FSID, folders=("archive",)):
        (self.root / guard.IDENTITY_FILE).write_text(f"site={site}\nfilesystem={filesystem}\n")
        for folder in folders:
            path = self.root / guard.DATA_SUBVOLUME / folder
            path.mkdir(parents=True, exist_ok=True)
            (path / guard.FOLDER_FILE).write_text(f"path={folder}\n")

    def config(self, **overrides):
        env = {
            "ARCHIVE_SITE": "university",
            "ARCHIVE_DRIVE_ROOT": str(self.root),
            "ARCHIVE_FILESYSTEM_UUID": FSID,
            "ARCHIVE_FOLDERS": "archive",
            "ARCHIVE_STATE_DIR": str(self.tmp / "state"),
            "ARCHIVE_MOUNTINFO": str(self.mountinfo),
            "ARCHIVE_SYSFS": str(self.sysfs),
            "ARCHIVE_INTERVAL": "0",
            "ARCHIVE_OWNER": f"{os.getuid()}:{os.getgid()}",
            "ARCHIVE_DIRECTORIES": "[]",
        }
        env.update(overrides)
        (self.tmp / "state").mkdir(exist_ok=True)
        return guard.Config(env)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        patcher = mock.patch.object(guard, "read_fsid", side_effect=lambda path: self.fsid)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        self.fsid = FSID

    def drive(self, **kw):
        d = Drive(self.tmp, **kw)
        self.fsid = d.fsid
        return d


class CheckFixtures(Base):
    def test_valid(self):
        d = self.drive()
        d.mark()
        self.assertEqual(guard.check(d.config()), [])

    def test_absent_mount_point(self):
        d = self.drive()
        cfg = d.config(ARCHIVE_DRIVE_ROOT=str(d.root / "missing"))
        self.assertIn("does not exist", guard.check(cfg)[0])

    def test_empty_directory_at_the_right_path(self):
        d = self.drive(mounted=False)
        self.assertIn("not a mount point", guard.check(d.config())[0])

    def test_wrong_filesystem_type(self):
        d = self.drive(fstype="xfs")
        self.assertIn("not btrfs", guard.check(d.config())[0])

    def test_swapped_drive_by_uuid(self):
        d = self.drive()
        d.mark()
        self.fsid = OTHER
        self.assertIn(f"filesystem {OTHER} is mounted", guard.check(d.config())[0])

    def test_swapped_drive_by_site_marker(self):
        d = self.drive()
        d.mark(site="home")
        self.assertTrue(any("belongs to site 'home'" in p for p in guard.check(d.config())))

    def test_blank_drive_has_no_identity(self):
        d = self.drive()
        self.assertIn(guard.IDENTITY_FILE, guard.check(d.config())[0])

    def test_missing_folder_marker(self):
        d = self.drive()
        d.mark(folders=())
        problems = guard.check(d.config(ARCHIVE_FOLDERS="archive"))
        self.assertTrue(any("folder archive" in p for p in problems))

    def test_read_only_filesystem(self):
        d = self.drive(superopts="ro")
        d.mark()
        self.assertTrue(any("read-only" in p for p in guard.check(d.config())))

    def test_recorded_device_errors(self):
        d = self.drive()
        d.mark()
        d.set_errors(3)
        self.assertTrue(any("recorded errors" in p for p in guard.check(d.config())))

    def test_lost_backing_device(self):
        d = self.drive()
        d.mark()
        d.slave_target.rmdir()
        self.assertTrue(any("lost its backing device" in p for p in guard.check(d.config())))

    def test_unset_uuid_is_refused(self):
        d = self.drive()
        d.mark()
        self.assertIn("ARCHIVE_FILESYSTEM_UUID", guard.check(d.config(ARCHIVE_FILESYSTEM_UUID=""))[0])


class WatchFixtures(Base):
    def consumer(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: proc.poll() is None and (proc.kill(), proc.wait()))
        return proc

    def test_startup_waits_for_enable(self):
        d = self.drive()
        d.mark()
        cluster = FakeCluster(state=None)
        sleeps = []

        def sleep(_):
            sleeps.append(1)
            if len(sleeps) == 2:
                cluster.value = guard.ENABLED

        g = guard.Guard(d.config(), cluster, pids=list, sleep=sleep)
        self.assertTrue(g.startup())
        self.assertEqual(len(sleeps), 2)
        self.assertTrue(os.path.exists(g.ready))

    def test_startup_fails_closed_without_the_api(self):
        d = self.drive()
        d.mark()
        g = guard.Guard(d.config(), FakeCluster(fail=True), pids=list,
                        sleep=mock.Mock(side_effect=[None, StopIteration]))
        with self.assertRaises(StopIteration):
            g.startup()
        self.assertFalse(os.path.exists(g.ready))

    def test_startup_refuses_a_tripped_site(self):
        d = self.drive()
        d.mark()
        g = guard.Guard(d.config(), FakeCluster(state="tripped: lost mount"), pids=list,
                        sleep=mock.Mock(side_effect=[StopIteration]))
        with self.assertRaises(StopIteration):
            g.startup()

    def test_restarted_sidecar_needs_no_api(self):
        d = self.drive()
        d.mark()
        cfg = d.config()
        open(os.path.join(cfg.state_dir, "ready"), "w").close()
        g = guard.Guard(cfg, FakeCluster(fail=True), pids=list, sleep=lambda _: None)
        self.assertTrue(g.startup())

    def test_runtime_failure_stops_consumers_and_latches(self):
        d = self.drive()
        d.mark()
        proc = self.consumer()
        cluster = FakeCluster()
        g = guard.Guard(d.config(), cluster, pids=lambda: [proc.pid] if proc.poll() is None else [],
                        sleep=lambda _: None)
        self.assertTrue(g.startup())
        self.assertTrue(g.monitor(rounds=2))
        d.set_errors(1)  # e.g. the drive was pulled mid-write
        self.assertFalse(g.monitor(rounds=5))
        self.assertTrue(stopped(proc.pid), "the consumer is frozen, not killed")
        self.assertIsNone(proc.poll(), "a frozen consumer never exits, so it is never restarted")
        self.assertTrue(os.path.exists(g.tripped))
        g.enforce(rounds=1)
        self.assertTrue(cluster.value.startswith("tripped "))
        # A new pod is held until an operator re-enables the site, even once
        # the drive looks healthy again.
        d.set_errors(0)
        g2 = guard.Guard(d.config(ARCHIVE_STATE_DIR=os.path.join(self.tmp, "state2")),
                         cluster, pids=list, sleep=mock.Mock(side_effect=[StopIteration]))
        os.makedirs(g2.cfg.state_dir)
        with self.assertRaises(StopIteration):
            g2.startup()

    def test_lost_mount_at_runtime(self):
        d = self.drive()
        d.mark()
        g = guard.Guard(d.config(), FakeCluster(), pids=list, sleep=lambda _: None)
        self.assertTrue(g.startup())
        d.mountinfo.write_text("22 1 0:21 / / rw - overlay overlay rw\n")
        self.assertFalse(g.monitor(rounds=1))
        self.assertIn("not a mount point", open(g.tripped).read())

    def test_enforce_freezes_new_processes(self):
        d = self.drive()
        d.mark()
        proc = self.consumer()
        g = guard.Guard(d.config(), FakeCluster(), pids=lambda: [proc.pid], sleep=lambda _: None)
        open(g.tripped, "w").write("mismatch\n")
        g.enforce(rounds=1)
        self.assertTrue(stopped(proc.pid))

    def test_enforce_retries_the_api(self):
        d = self.drive()
        d.mark()
        cluster = FakeCluster(fail=True)
        g = guard.Guard(d.config(), cluster, pids=list, sleep=lambda _: None)
        open(g.tripped, "w").write("lost mount\n")
        g.enforce(rounds=2)
        self.assertEqual(cluster.writes, [])
        cluster.fail = False
        g.enforce(rounds=1)
        self.assertEqual(len(cluster.writes), 1)

    def test_a_tripped_pod_never_restarts_consumers(self):
        d = self.drive()
        d.mark()
        g = guard.Guard(d.config(), FakeCluster(), pids=list, sleep=lambda _: None)
        open(g.tripped, "w").write("mismatch\n")
        self.assertFalse(g.startup())


class InitFixtures(Base):
    DIRS = ('[{"path": "archive", "sync": "bidirectional", "policy": "default"},'
            ' {"path": "archive/active-research", "policy": "active"},'
            ' {"path": "backups/clusters/wfu", "writer": "university"}]')

    def init(self, d, **overrides):
        made = []

        def subvolume(parent, name):
            made.append(os.path.relpath(os.path.join(parent, name), d.root))
            os.mkdir(os.path.join(parent, name))

        cluster = FakeCluster(state=None)
        problems = guard.initialize(d.config(ARCHIVE_DIRECTORIES=self.DIRS, **overrides),
                                    cluster, subvolume=subvolume, chown=lambda *a: None)
        return problems, made, cluster

    def test_lays_out_a_blank_drive(self):
        d = self.drive()
        problems, made, cluster = self.init(d)
        self.assertEqual(problems, [])
        self.assertEqual(made, ["data", "data/archive", "data/archive/active-research"])
        self.assertTrue((d.root / "data/backups/clusters/wfu").is_dir())
        self.assertEqual(cluster.value, guard.ENABLED)
        cfg = d.config(ARCHIVE_FOLDERS="archive,archive/active-research,backups/clusters/wfu")
        self.assertEqual(guard.check(cfg), [])

    def test_refuses_a_populated_drive(self):
        d = self.drive()
        (d.root / "someone's-files").mkdir()
        problems, made, cluster = self.init(d)
        self.assertIn("not empty", problems[0])
        self.assertEqual(made, [])
        self.assertIsNone(cluster.value)

    def test_refuses_an_unmounted_path(self):
        d = self.drive(mounted=False)
        problems, made, _ = self.init(d)
        self.assertIn("not a mount point", problems[0])
        self.assertEqual(os.listdir(d.root), [])

    def test_refuses_the_wrong_drive(self):
        d = self.drive()
        self.fsid = OTHER
        problems, made, _ = self.init(d)
        self.assertIn("expected", problems[0])
        self.assertEqual(made, [])

    def test_refuses_a_missing_identity(self):
        d = self.drive()
        problems, _, _ = self.init(d, ARCHIVE_FILESYSTEM_UUID="")
        self.assertIn("ARCHIVE_FILESYSTEM_UUID", problems[0])

    def test_refuses_path_traversal(self):
        d = self.drive()
        problems = guard.initialize(
            d.config(ARCHIVE_DIRECTORIES='[{"path": "../escape"}]'), FakeCluster(),
            subvolume=lambda *a: None, chown=lambda *a: None)
        self.assertIn("invalid directory path", problems[0])
        self.assertEqual(os.listdir(d.root), [])


if __name__ == "__main__":
    unittest.main()
