"""Single-copy lock follow-ups (1.4.2 pre-Phase-3, owner items 1-2): the Update
bat's --update step takes the same .running lock the GUI does (the bat's
tasklist check only sees the exe, so a copy started from the .py used to be
invisible to it), and a folder that can't be locked at all warns and starts
anyway instead of refusing to start.
"""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import errno
import inspect

from tests._common import (  # noqa: F401
    mock,
    os,
    ripper,
    rr,
    tempfile,
    unittest,
)
from tests.suite_state import StateSandbox, _global_patch, _notes_cleared

REFUSAL = "Close Royal Ripper first, then run the update again."


def _wrote(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class UpdateLockTests(unittest.TestCase):
    """--update under the single-copy lock: refuse a running GUI, change nothing."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = self.tmp.name
        _global_patch(self, rr, "BASE_DIR", self.base)
        _global_patch(self, ripper.lock, "BASE_DIR", self.base)
        _notes_cleared(self)
        self.calls = []
        for name in ("clean_mac_junk", "prune_stale_modules", "headless_update"):
            _global_patch(self, rr, name, self._recorder(name))

    def _recorder(self, name):
        def rec(*a, **k):
            self.calls.append((name,) + tuple(a) + tuple(sorted(k.items())))
            return []
        return rec

    def _done(self):
        return [c for c in self.calls if isinstance(c, tuple)]

    def test_a_running_gui_copy_refuses_the_update_and_changes_nothing(self):
        self.assertTrue(ripper.lock.acquire(self.base))  # the GUI holds the lock
        self.addCleanup(ripper.lock.release, self.base)
        msgs = []
        self.assertFalse(rr.run_update(log=msgs.append))
        self.assertEqual(msgs, [REFUSAL])
        self.assertEqual(self._done(), [], "a refused update must change nothing")
        # the GUI's hold is untouched: a second taker is still refused
        self.assertFalse(ripper.lock.acquire(self.base))

    def test_the_update_runs_and_releases_when_the_folder_is_free(self):
        msgs = []
        self.assertTrue(rr.run_update(log=msgs.append))
        names = [c[0] for c in self._done()]
        self.assertEqual(names, ["clean_mac_junk", "prune_stale_modules", "headless_update"])
        self.assertTrue(ripper.lock.acquire(self.base),
                        "the update's lock must be released afterwards")
        ripper.lock.release(self.base)

    def test_the_full_flag_reaches_headless_update(self):
        rr.run_update(full=True, log=lambda t: None)
        done = self._done()
        self.assertEqual(done[-1][0], "headless_update")
        self.assertIn(("full", True), done[-1])

    def test_the_lock_is_released_even_when_the_update_raises(self):
        def boom(*a, **k):
            raise RuntimeError("the download died")

        _global_patch(self, rr, "headless_update", boom)
        with self.assertRaises(RuntimeError):
            rr.run_update(log=lambda t: None)
        self.assertTrue(ripper.lock.acquire(self.base),
                        "the finally must release the lock even on a raise")
        ripper.lock.release(self.base)

    def test_main_routes_update_through_run_update(self):
        src = inspect.getsource(rr.main)
        i = src.index('"--update"')
        self.assertLess(i, src.index("run_update", i),
                        "the --update branch must go through the locked updater")


class LockFallbackTests(StateSandbox):
    """A folder that can't be locked warns and starts anyway - never refuses."""

    def setUp(self):
        super().setUp()
        self.addCleanup(ripper.lock.release, self.base)

    def test_an_uncreatable_lock_file_starts_anyway_with_a_plain_warning(self):
        with mock.patch("ripper.lock.os.open", side_effect=PermissionError(13, "read-only")):
            self.assertTrue(ripper.lock.acquire(self.base),
                            "a lock file we can't create must not stop the app")
        notes = list(ripper.paths.MIGRATION_NOTES)
        self.assertEqual(len(notes), 1, "one plain line, not a stack of chatter")
        self.assertIn("starting anyway", notes[0])
        self.assertIn(".running", notes[0])

    def test_a_held_lock_still_refuses_and_stays_quiet(self):
        self.assertTrue(ripper.lock.acquire(self.base))
        before = list(ripper.paths.MIGRATION_NOTES)
        self.assertFalse(ripper.lock.acquire(self.base), "a live copy still refuses")
        self.assertEqual(list(ripper.paths.MIGRATION_NOTES), before,
                         "the refusal is the dialog's job, not a log line")

    def test_a_held_lock_is_told_from_a_broken_lock(self):
        # a second handle can't lock either: on Windows the file would be unreadable
        # while a live copy holds it, so a readable file means the FS can't lock.
        _wrote(_os.path.join(self.base, ".running"), "999999\n")
        if ripper.lock.IS_WIN:
            with mock.patch.object(ripper.lock.msvcrt, "locking",
                                   side_effect=OSError(1, "not supported")), \
                 mock.patch.object(ripper.lock, "_read_lock_byte", return_value=b"9"):
                self.assertTrue(ripper.lock.acquire(self.base),
                                "an FS that can't lock must not lock the user out")
        else:
            with mock.patch.object(ripper.lock.fcntl, "flock",
                                   side_effect=OSError(errno.EINVAL, "unsupported")):
                self.assertTrue(ripper.lock.acquire(self.base))
        notes = list(ripper.paths.MIGRATION_NOTES)
        self.assertEqual(len(notes), 1)
        self.assertIn("starting anyway", notes[0])

    def test_a_failed_lock_with_a_live_holder_still_refuses(self):
        if ripper.lock.IS_WIN:
            _wrote(_os.path.join(self.base, ".running"), "999999\n")
            with mock.patch.object(ripper.lock.msvcrt, "locking",
                                   side_effect=OSError(13, "in use")), \
                 mock.patch.object(ripper.lock, "_read_lock_byte",
                                   side_effect=OSError(13, "locked")):
                self.assertFalse(ripper.lock.acquire(self.base),
                                 "an unreadable lock file means a live copy holds it")
        else:
            with mock.patch.object(ripper.lock.fcntl, "flock",
                                   side_effect=OSError(errno.EWOULDBLOCK, "held")):
                self.assertFalse(ripper.lock.acquire(self.base))
        self.assertEqual(list(ripper.paths.MIGRATION_NOTES), [])
