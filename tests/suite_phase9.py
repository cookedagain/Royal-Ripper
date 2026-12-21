"""Phase 9 (update path robustness, plan L97-102): the power cut and the app
killed at each step of an update - download, verify, unzip, copy, the update
bats - a corrupt or truncated zip, a SHA mismatch, a locked file mid-copy.
After each one the install must be fully old or fully new, still start, and
the next update attempt must succeed. The staging side is faked (fetch writes
a real release-shaped zip locally); the copy side runs the generated
install-update.bat for real - robocopy ships with Windows. No real network.

Owner follow-up (2026-12-18): a copy interrupted mid-robocopy leaves a MIXED
install, and the app must never crash on import from one. MixedInstallTests
builds every half-copied combination and starts it through the REAL launcher
bat, which re-runs the copy from the staging before Python starts (robocopy
copies a folder's own files before its subfolders, so both launcher bats and
the app module land before ripper/ does - the rescue is present exactly when
a partial ripper/ can exist)."""

import ctypes
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time as time_mod
import tkinter as tk

import ripper.update

from tests._common import (BASE, _holders, _patch_owners, hashlib, mock,
                           ripper, rr, unittest, zipfile)

GOOD_VERSION = "9.9.9"          # what the fake release ships (the tree is 1.4.3)
OLD_TOP = b'VERSION = "1.4.1"\n'
OLD_NET = b"old net\n"
NEW_NET = b"new net\n"


def _release_bytes(version=GOOD_VERSION):
    """A release-shaped zip in memory: the RoyalRipper/ folder with the app
    module and two ripper modules - enough for a real robocopy to move."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("RoyalRipper/royalripper.py", 'VERSION = "%s"\n' % version)
        z.writestr("RoyalRipper/ripper/net.py", NEW_NET.decode())
        z.writestr("RoyalRipper/ripper/jobs.py", "new jobs\n")
    return buf.getvalue()


def _fake_dialogs():
    """The smoke's recorded dialogs: every messagebox call is noted, none is
    ever shown, the asks answer yes."""
    popped = []
    mb = type("FakeMB", (), {n: staticmethod((lambda __n=n: lambda *a, **k:
                                              popped.append(__n) or True)(n))
                             for n in ("showinfo", "showwarning", "showerror",
                                       "askyesno", "askokcancel")})
    sd = type("FakeSD", (), {"askstring": staticmethod(lambda *a, **k: None)})
    return mb, sd, popped


def _install_untouched(inst):
    """The old install's own files, byte for byte what they were."""
    with open(os.path.join(inst, "royalripper.py"), "rb") as f:
        assert f.read() == OLD_TOP, "the install's app module changed"
    with open(os.path.join(inst, "ripper", "net.py"), "rb") as f:
        assert f.read() == OLD_NET, "the install's ripper module changed"


# ---- the mixed-install trees -------------------------------------------------
# A miniature of the real startup order (royalripper.py imports ripper.update,
# prunes stale modules per ripper/MANIFEST.txt, then imports the GUI): two
# versions whose ripper/ differs the way 1.4.1 -> 1.4.2 really did - a new
# module (saver.py) that the new GUI imports, an old one (legacy.py) the new
# MANIFEST no longer lists, and a new VERSION in ripper/paths.py.
ENTRY_TEMPLATE = '''\
VERSION = "%s"
import ripper.update
ripper.update.prune_stale_modules()
import ripper.gui.window
from ripper.paths import VERSION as PV
with open("started.txt", "w") as f:
    f.write("entry=%%s paths=%%s" %% (VERSION, PV))
'''
OLD_ENTRY = ENTRY_TEMPLATE % "1.4.1"
NEW_ENTRY = ENTRY_TEMPLATE % "9.9.9"
OLD_PATHS = 'VERSION = "1.4.1"\nBASE_DIR = "old"\n'
NEW_PATHS = 'VERSION = "9.9.9"\nBASE_DIR = "new"\n'
OLD_WINDOW = "from ripper.legacy import OLD\nfrom ripper.paths import BASE_DIR, VERSION\n"
NEW_WINDOW = "from ripper.saver import NEW\nfrom ripper.paths import BASE_DIR, VERSION\n"
OLD_MANIFEST = ("MANIFEST.txt\n__init__.py\nlegacy.py\npaths.py\nupdate.py\n"
                "gui/__init__.py\ngui/window.py\n")
NEW_MANIFEST = ("MANIFEST.txt\n__init__.py\npaths.py\nupdate.py\nsaver.py\n"
                "gui/__init__.py\ngui/window.py\n")
MINI_PRUNE = r"""import os


def prune_stale_modules(log=lambda t: None):
    pkg = os.path.dirname(os.path.abspath(__file__))
    manifest = os.path.join(pkg, "MANIFEST.txt")
    if not os.path.isfile(manifest):
        return
    with open(manifest, encoding="utf-8") as f:
        keep = {line.strip().replace("\\", "/") for line in f
                if line.strip() and not line.startswith("#")}
    for dirpath, _dirs, filenames in os.walk(pkg):
        for fn in filenames:
            if fn == "MANIFEST.txt" or not fn.endswith(".py"):
                continue
            rel = os.path.relpath(os.path.join(dirpath, fn), pkg).replace("\\", "/")
            if rel not in keep:
                os.remove(os.path.join(dirpath, fn))
"""


def _write_tree_file(root, rel, text):
    path = os.path.join(root, rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def _old_tree(root):
    _write_tree_file(root, "royalripper.py", OLD_ENTRY)
    _write_tree_file(root, "ripper/__init__.py", "")
    _write_tree_file(root, "ripper/legacy.py", 'OLD = "the old helper"\n')
    _write_tree_file(root, "ripper/paths.py", OLD_PATHS)
    _write_tree_file(root, "ripper/update.py", MINI_PRUNE)
    _write_tree_file(root, "ripper/MANIFEST.txt", OLD_MANIFEST)
    _write_tree_file(root, "ripper/gui/__init__.py", "")
    _write_tree_file(root, "ripper/gui/window.py", OLD_WINDOW)


def _new_tree(root):
    _write_tree_file(root, "royalripper.py", NEW_ENTRY)
    _write_tree_file(root, "ripper/__init__.py", "")
    _write_tree_file(root, "ripper/paths.py", NEW_PATHS)
    _write_tree_file(root, "ripper/update.py", MINI_PRUNE)
    _write_tree_file(root, "ripper/saver.py", 'NEW = "the new helper"\n')
    _write_tree_file(root, "ripper/MANIFEST.txt", NEW_MANIFEST)
    _write_tree_file(root, "ripper/gui/__init__.py", "")
    _write_tree_file(root, "ripper/gui/window.py", NEW_WINDOW)


class PrepareKillsTests(unittest.TestCase):
    """Kills during prepare_app_update: the staging side. The real install
    must come out untouched every time, and the next attempt must succeed."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rr-p9-prep-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for o, attr in _patch_owners("BASE_DIR"):
            p = mock.patch.object(o, attr, self.tmp)
            p.start()
            self.addCleanup(p.stop)
        self.upd = os.path.join(self.tmp, "bin", ".app-update")
        self.pending = os.path.join(self.tmp, "bin", ".update-pending.json")
        for attr, val in (("APP_UPDATE_DIR", self.upd), ("PENDING_UPDATE_FILE", self.pending)):
            for o, a in _patch_owners(attr):
                p = mock.patch.object(o, a, val)
                p.start()
                self.addCleanup(p.stop)
        # the install as it stands: an old app module and an old ripper module
        os.makedirs(os.path.join(self.tmp, "ripper"))
        with open(os.path.join(self.tmp, "royalripper.py"), "wb") as f:
            f.write(OLD_TOP)
        with open(os.path.join(self.tmp, "ripper", "net.py"), "wb") as f:
            f.write(OLD_NET)
        for o, a in _patch_owners("fetch") + _patch_owners("checksum_from_sumfile"):
            self.addCleanup(setattr, o, a, getattr(o, a))

    def _good_fetch(self, url, dest, log):
        with open(dest, "wb") as f:
            f.write(_release_bytes())

    def _good_checksum(self, sum_url, asset_name):
        with open(os.path.join(self.upd, "release.zip"), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    def _prepare(self, fetch=None, checksum=None):
        if fetch:
            ripper.update.fetch = fetch
        if checksum:
            ripper.update.checksum_from_sumfile = checksum
        return ripper.update.prepare_app_update(
            {"zip": "https://example/RoyalRipper-%s.zip" % GOOD_VERSION,
             "version": GOOD_VERSION}, lambda t: None)

    def test_the_launcher_rescue_re_runs_the_same_copy_prepare_staged(self):
        """The launcher bat's interrupted-update rescue must robocopy the SAME
        folder the generated install bat copies - the zip's tree inside
        bin/.app-update. prepare extracts to .app-update/new, which holds the
        zip's own RoyalRipper/ folder, so the copy's source is one level of
        'new' plus that folder deeper than the staging root: staged wrong, the
        rescue copies to the wrong place and a half-copied install still dies
        on import (the bug the old matrix's too-shallow staging masked)."""
        script = self._prepare(self._good_fetch, self._good_checksum)
        src = None
        for line in open(script, encoding="utf-8"):
            if "robocopy" in line:
                src = line.split('"')[1]   # the first quoted path is the copy's source
                break
        self.assertTrue(src, "the generated install bat copies nothing")
        want = os.path.join(self.upd, "new", "RoyalRipper")
        self.assertEqual(os.path.normcase(src), os.path.normcase(want),
                         "prepare stages the new tree somewhere else than assumed")
        bat = open(os.path.join(BASE, "RoyalRipper.bat"), encoding="utf-8").read()
        self.assertIn('robocopy "bin\\.app-update\\new\\RoyalRipper" "."', bat,
                      "the launcher's rescue doesn't re-run prepare's own copy")

    def test_a_leftover_locked_staging_does_not_break_the_next_attempt(self):
        """A previous attempt left bin/.app-update behind with a file that
        couldn't be removed (the failed copy's console was still open there).
        The next update must still prepare, not raise on the leftover."""
        os.makedirs(self.upd)
        junk = os.path.join(self.upd, "junk.txt")
        with open(junk, "w") as f:
            f.write("left over")
        os.chmod(junk, stat.S_IREAD)   # Windows: an unlink against this fails
        try:
            script = self._prepare(self._good_fetch, self._good_checksum)
        finally:
            os.chmod(junk, stat.S_IWRITE)
        self.assertTrue(os.path.isfile(script), "the next attempt didn't prepare")

    def test_a_truncated_zip_refuses_and_leaves_the_old_install_running(self):
        data = _release_bytes()

        def fetch(url, dest, log):     # the download stopped halfway
            with open(dest, "wb") as f:
                f.write(data[:int(len(data) * 0.6)])

        with self.assertRaises(Exception) as cm:
            self._prepare(fetch, self._good_checksum)
        self.assertIn("zip", str(cm.exception).lower())
        _install_untouched(self.tmp)
        self.assertTrue(os.path.isfile(self._prepare(self._good_fetch, self._good_checksum)),
                        "the next attempt didn't succeed after the truncated zip")

    def test_a_checksum_mismatch_refuses_and_leaves_the_old_install_running(self):
        with self.assertRaises(RuntimeError) as cm:
            self._prepare(self._good_fetch, lambda *a, **k: "f" * 64)
        self.assertIn("doesn't match the published checksum", str(cm.exception))
        _install_untouched(self.tmp)
        self.assertTrue(os.path.isfile(self._prepare(self._good_fetch, self._good_checksum)),
                        "the next attempt didn't succeed after the mismatch")

    def test_a_download_cut_in_half_leaves_the_next_attempt_clean(self):
        def fetch(url, dest, log):
            with open(dest, "wb") as f:
                f.write(b"PK\x03\x04partial")
            raise RuntimeError("the connection dropped")

        with self.assertRaises(RuntimeError):
            self._prepare(fetch, self._good_checksum)
        _install_untouched(self.tmp)
        self.assertTrue(os.path.isfile(self._prepare(self._good_fetch, self._good_checksum)),
                        "the next attempt didn't succeed after the dead download")

    def test_the_pending_marker_lands_with_the_script(self):
        """From the moment the install script is written the update is
        'pending': the marker names the version this install is becoming, so a
        copy that dies halfway can be told apart from a finished one."""
        script = self._prepare(self._good_fetch, self._good_checksum)
        self.assertTrue(os.path.isfile(script))
        with open(self.pending, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"version": GOOD_VERSION})
        _install_untouched(self.tmp)   # preparing alone never touches the install

    def test_the_install_script_says_what_a_failed_copy_means(self):
        script = self._prepare(self._good_fetch, self._good_checksum)
        with open(script, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("robocopy", text)
        self.assertIn("if errorlevel 8 goto failed", text)
        self.assertIn("Your settings and downloads are untouched", text)
        self.assertIn("Update RoyalRipper.bat", text)


class InstallScriptTests(unittest.TestCase):
    """The generated install-update.bat, run for real: robocopy copies the
    new files over the install, then the chain reaches Update
    RoyalRipper.bat; a locked file must fail politely and keep the old file."""

    def setUp(self):
        self.inst = tempfile.mkdtemp(prefix="rr-p9-inst-")
        self.addCleanup(shutil.rmtree, self.inst, True)
        self.src = tempfile.mkdtemp(prefix="rr-p9-new-")
        self.addCleanup(shutil.rmtree, self.src, True)
        os.makedirs(os.path.join(self.inst, "ripper"))
        with open(os.path.join(self.inst, "royalripper.py"), "wb") as f:
            f.write(OLD_TOP)
        with open(os.path.join(self.inst, "ripper", "net.py"), "wb") as f:
            f.write(OLD_NET)
        with open(os.path.join(self.inst, "Update RoyalRipper.bat"), "w",
                  encoding="utf-8", newline="") as f:
            f.write('@echo off\r\necho done > "%~dp0update-bat-ran.txt"\r\n')
        os.makedirs(os.path.join(self.src, "ripper"))
        with open(os.path.join(self.src, "royalripper.py"), "wb") as f:
            f.write(b'VERSION = "9.9.9"\n')
        with open(os.path.join(self.src, "ripper", "net.py"), "wb") as f:
            f.write(NEW_NET)
        for o, attr in _patch_owners("BASE_DIR"):
            p = mock.patch.object(o, attr, self.inst)
            p.start()
            self.addCleanup(p.stop)
        self.text = ripper.update._install_script(self.src, GOOD_VERSION, pids=[])
        self.bat = os.path.join(self.inst, "install-update.bat")

    def _run(self):
        with open(self.bat, "w", encoding="utf-8", newline="") as f:
            f.write(self.text)
        return subprocess.run(["cmd", "/c", self.bat], cwd=self.inst,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              creationflags=0x08000000, timeout=300)

    def _sentinel(self):
        return os.path.join(self.inst, "update-bat-ran.txt")

    def _wait_for_sentinel(self, limit=20.0):
        end = time_mod.monotonic() + limit
        while time_mod.monotonic() < end:
            if os.path.isfile(self._sentinel()):
                return True
            time_mod.sleep(0.2)
        return False

    def test_the_real_install_script_copies_and_starts_the_update_bat(self):
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(self.inst, "royalripper.py"), encoding="utf-8") as f:
            self.assertIn(GOOD_VERSION, f.read(), "the new app module didn't land")
        with open(os.path.join(self.inst, "ripper", "net.py"), encoding="utf-8") as f:
            self.assertEqual(f.read(), NEW_NET.decode(), "the new ripper module didn't land")
        self.assertTrue(self._wait_for_sentinel(),
                        "the copy succeeded but Update RoyalRipper.bat never started")

    def test_a_locked_file_fails_the_copy_and_the_next_run_succeeds(self):
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                    ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                    ctypes.c_void_p]
        target = os.path.join(self.inst, "ripper", "net.py")
        h = k32.CreateFileW(target, 0x80000000, 0, None, 3, 0x80, None)  # OPEN_EXISTING
        self.assertNotIn(h, (None, 0xFFFFFFFFFFFFFFFF), "couldn't hold the lock for the test")
        self.addCleanup(k32.CloseHandle, h)
        r = self._run()                       # robocopy retries 5 x 2 s, then gives up
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("Couldn't copy the new files", r.stdout + r.stderr)
        k32.CloseHandle(h)                    # the test reads the file with its own handle
        with open(target, "rb") as f:
            self.assertEqual(f.read(), OLD_NET, "the locked file was clobbered")
        self.assertFalse(os.path.isfile(self._sentinel()),
                         "a failed copy went on to start the update bat")
        r2 = self._run()                      # the lock is gone: the next attempt succeeds
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        with open(target, "rb") as f:
            self.assertEqual(f.read(), NEW_NET, "the retry didn't finish the copy")
        self.assertTrue(self._wait_for_sentinel(), "the retry never reached the update bat")


class PendingUpdateTests(unittest.TestCase):
    """finish_pending_update: the marker prepare_app_update leaves is
    resolved at the next start - finished updates are tidied with one plain
    line, interrupted ones stay pending so the update is offered again.
    A markerless staging (an install updated FROM 1.4.1, whose prepare
    predates the marker) is resolved from the staged tree's own VERSION."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rr-p9-pend-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.pending = os.path.join(self.tmp, ".update-pending.json")
        self.upd = os.path.join(self.tmp, "app-update")
        for attr, val in (("PENDING_UPDATE_FILE", self.pending), ("APP_UPDATE_DIR", self.upd),
                          ("VERSION", "1.4.1")):
            for o, a in _patch_owners(attr):
                p = mock.patch.object(o, a, val)
                p.start()
                self.addCleanup(p.stop)

    def _marker(self, version):
        with open(self.pending, "w", encoding="utf-8") as f:
            json.dump({"version": version}, f)

    def test_a_finished_update_clears_its_marker_and_tidies_the_staging(self):
        self._marker("9.9.9")
        for o, a in _patch_owners("VERSION"):
            p = mock.patch.object(o, a, "9.9.9")   # this install IS the target
            p.start()
            self.addCleanup(p.stop)
        os.makedirs(self.upd)
        with open(os.path.join(self.upd, "release.zip"), "w") as f:
            f.write("staging")
        notes = []
        ripper.update.finish_pending_update(notes.append)
        self.assertFalse(os.path.isfile(self.pending), "the finished marker stayed")
        self.assertFalse(os.path.isdir(self.upd), "the staging wasn't tidied")
        self.assertEqual(notes, ["The update to v9.9.9 finished."])

    def test_a_markerless_staging_that_matches_this_version_says_finished(self):
        """An install updated FROM 1.4.1 has no marker (that prepare predates
        it): the staged tree alone says the copy just finished - same plain
        line, staging tidied."""
        staged = os.path.join(self.upd, "new", "RoyalRipper")
        os.makedirs(staged)
        with open(os.path.join(staged, "royalripper.py"), "w", encoding="utf-8") as f:
            f.write('VERSION = "1.4.1"\n')   # setUp's VERSION: this install IS the target
        notes = []
        ripper.update.finish_pending_update(notes.append)
        self.assertEqual(notes, ["The update to v1.4.1 finished."])
        self.assertFalse(os.path.isdir(self.upd), "the staging wasn't tidied")

    def test_a_markerless_staging_from_another_version_says_nothing(self):
        """A staged tree that doesn't match this install (a stale leftover)
        is the sweep's job, not the resolver's: no line, no tidy."""
        staged = os.path.join(self.upd, "new", "RoyalRipper")
        os.makedirs(staged)
        with open(os.path.join(staged, "royalripper.py"), "w", encoding="utf-8") as f:
            f.write('VERSION = "9.9.9"\n')
        notes = []
        ripper.update.finish_pending_update(notes.append)
        self.assertEqual(notes, [])
        self.assertTrue(os.path.isdir(self.upd), "the resolver tidied a leftover it said nothing about")

    def test_an_interrupted_update_keeps_its_marker_and_says_it_will_offer_again(self):
        self._marker("9.9.9")
        notes = []
        ripper.update.finish_pending_update(notes.append)
        self.assertTrue(os.path.isfile(self.pending),
                        "an unfinished update lost its marker - the offer would vanish")
        self.assertEqual(len(notes), 1)
        self.assertIn("didn't finish installing", notes[0])
        self.assertIn("9.9.9", notes[0])

    def test_a_corrupt_or_stale_marker_is_tidied_away_silently(self):
        with open(self.pending, "w", encoding="utf-8") as f:
            f.write("not json at all")
        notes = []
        ripper.update.finish_pending_update(notes.append)
        self.assertFalse(os.path.isfile(self.pending))
        self.assertEqual(notes, [])
        self._marker("0.9.0")          # older than this install: stale
        notes = []
        ripper.update.finish_pending_update(notes.append)
        self.assertFalse(os.path.isfile(self.pending), "the stale marker stayed")
        self.assertEqual(notes, [])


class ExeRebuildTests(unittest.TestCase):
    """The exe rebuild step of Update RoyalRipper.bat: the build itself
    overwrites the exe, so deleting it first only loses the exe when the
    build fails - and then no later run rebuilds it (the 'if exist' gate)."""

    def test_a_failed_exe_build_no_longer_loses_the_exe(self):
        with open(os.path.join(BASE, "Update RoyalRipper.bat"), encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn('del /q "RoyalRipper.exe"', text,
                         "the bat still deletes the exe before building it")
        self.assertIn("royalripper.py --build", text, "the rebuild step vanished")


class WiringTests(unittest.TestCase):
    """The real App resolves the pending-update marker at startup (the same
    place it tidies the staging), the Phase 7 way: withdrawn root, recorded
    dialogs, the auto-checkers parked."""

    @classmethod
    def setUpClass(cls):
        cls._bin_was = [(m, m.BIN_DIR) for m in _holders("BIN_DIR")]
        for m, _v in cls._bin_was:
            m.BIN_DIR = r"Z:\scratch rip\bin"     # the real tools, the smoke's way
        mb, sd, cls.popped = _fake_dialogs()
        cls.tmp = tempfile.mkdtemp(prefix="rr-p9-wire-")
        cls.pending = os.path.join(cls.tmp, ".update-pending.json")
        cls.upd = os.path.join(cls.tmp, "app-update")
        with open(cls.pending, "w", encoding="utf-8") as f:
            json.dump({"version": GOOD_VERSION}, f)    # 9.9.9 > 1.4.1: interrupted
        real = ripper.gui.window.finish_pending_update   # the wiring under test
        cls.seen = []

        def spy(log):
            cls.seen.append(1)
            return real(log)

        cls._contexts = [mock.patch.object(m, "messagebox", mb) for m in _holders("messagebox")]
        cls._contexts += [mock.patch.object(m, "simpledialog", sd) for m in _holders("simpledialog")]
        cls._contexts += [
            mock.patch.object(rr.App, "_size_soon", lambda self, iid: None),
            mock.patch.object(rr.App, "_check_tools", lambda self: None),
            mock.patch.object(rr.App, "_auto_app_check", lambda self: None),
            mock.patch.object(rr.App, "_auto_keys_refresh", lambda self: None),
        ]
        cls._contexts += [mock.patch.object(o, a, cls.pending)
                          for o, a in _patch_owners("PENDING_UPDATE_FILE")]
        cls._contexts += [mock.patch.object(o, a, cls.upd)
                          for o, a in _patch_owners("APP_UPDATE_DIR")]
        cls._contexts.append(mock.patch.object(ripper.gui.window, "finish_pending_update", spy))
        for c in cls._contexts:
            c.start()
        cls.root = tk.Tk()
        cls.root.withdraw()                       # never a window on screen
        cls.app = rr.App(cls.root)
        for _ in range(4):
            cls.root.update()

    @classmethod
    def tearDownClass(cls):
        try:
            ripper.saver.close_all()
        except Exception:
            pass
        cls.app.stop_flag = True
        cls.root.update()
        for aid in cls.root.tk.call("after", "info"):
            cls.root.after_cancel(aid)     # park the app's own timer chains (pump, clock)
        cls.root.destroy()
        for c in reversed(cls._contexts):
            c.stop()
        for m, v in cls._bin_was:
            m.BIN_DIR = v
        shutil.rmtree(cls.tmp, True)

    def test_the_app_resolves_a_pending_update_at_startup(self):
        self.assertEqual(len(self.seen), 1,
                         "the app start didn't resolve the pending update")
        self.assertTrue(os.path.isfile(self.pending),
                        "an interrupted update's marker was thrown away at startup")


class MarkerlessWiringTests(unittest.TestCase):
    """The real App on an install updated FROM 1.4.1: no pending marker, but
    the staged tree is still there (that prepare predates the marker). The
    resolver must run before the leftover sweep, see the staged VERSION
    matches this install and give the copy the same plain line a markered
    one gets - otherwise a rescued mixed install starts silently."""

    @classmethod
    def setUpClass(cls):
        cls._bin_was = [(m, m.BIN_DIR) for m in _holders("BIN_DIR")]
        for m, _v in cls._bin_was:
            m.BIN_DIR = r"Z:\scratch rip\bin"     # the real tools, the smoke's way
        mb, sd, cls.popped = _fake_dialogs()
        cls.tmp = tempfile.mkdtemp(prefix="rr-p9-wire2-")
        cls.pending = os.path.join(cls.tmp, ".update-pending.json")   # never written
        cls.upd = os.path.join(cls.tmp, "app-update")
        staged = os.path.join(cls.upd, "new", "RoyalRipper")
        os.makedirs(staged)
        with open(os.path.join(staged, "royalripper.py"), "w", encoding="utf-8") as f:
            f.write('VERSION = "%s"\n' % rr.VERSION)   # the copy just finished: same version
        real = ripper.gui.window.finish_pending_update   # the wiring under test
        cls.seen = []

        def spy(log):
            real(lambda line: cls.seen.append(line))

        cls._contexts = [mock.patch.object(m, "messagebox", mb) for m in _holders("messagebox")]
        cls._contexts += [mock.patch.object(m, "simpledialog", sd) for m in _holders("simpledialog")]
        cls._contexts += [
            mock.patch.object(rr.App, "_size_soon", lambda self, iid: None),
            mock.patch.object(rr.App, "_check_tools", lambda self: None),
            mock.patch.object(rr.App, "_auto_app_check", lambda self: None),
            mock.patch.object(rr.App, "_auto_keys_refresh", lambda self: None),
        ]
        cls._contexts += [mock.patch.object(o, a, cls.pending)
                          for o, a in _patch_owners("PENDING_UPDATE_FILE")]
        cls._contexts += [mock.patch.object(o, a, cls.upd)
                          for o, a in _patch_owners("APP_UPDATE_DIR")]
        cls._contexts.append(mock.patch.object(ripper.gui.window, "finish_pending_update", spy))
        for c in cls._contexts:
            c.start()
        cls.root = tk.Tk()
        cls.root.withdraw()                       # never a window on screen
        cls.app = rr.App(cls.root)
        for _ in range(4):
            cls.root.update()

    @classmethod
    def tearDownClass(cls):
        try:
            ripper.saver.close_all()
        except Exception:
            pass
        cls.app.stop_flag = True
        cls.root.update()
        for aid in cls.root.tk.call("after", "info"):
            cls.root.after_cancel(aid)     # park the app's own timer chains (pump, clock)
        cls.root.destroy()
        for c in reversed(cls._contexts):
            c.stop()
        for m, v in cls._bin_was:
            m.BIN_DIR = v
        shutil.rmtree(cls.tmp, True)

    def test_the_app_says_finished_for_a_markerless_copy(self):
        self.assertEqual(self.seen, ["The update to v%s finished." % rr.VERSION],
                         "the markerless copy never got its plain line")
        self.assertFalse(os.path.isdir(self.upd),
                         "the staged tree outlived the start that resolved it")


class MixedInstallTests(unittest.TestCase):
    """A copy interrupted mid-robocopy leaves a half-new install, and the app
    must never crash on import from one. robocopy copies a folder's own files
    before its subfolders (observed, Windows robocopy /E), so the release zip's
    root files - both launcher bats and royalripper.py - land BEFORE ripper/:
    every state with a partial ripper/ has the new launcher bat, and the bat
    re-runs the copy from prepare's staging (bin/.app-update/new/RoyalRipper -
    the zip's own folder inside the unpack dir, what the install bat copies)
    before Python starts. Every combination below is started through the REAL
    launcher bat; the started app module reports which tree it imported via
    started.txt."""

    def setUp(self):
        self.inst = tempfile.mkdtemp(prefix="rr-p9-mix-")
        self.addCleanup(self._cleanup)
        _old_tree(self.inst)
        staging = os.path.join(self.inst, "bin", ".app-update", "new", "RoyalRipper")
        os.makedirs(staging, exist_ok=True)   # where prepare_app_update really leaves it
        _new_tree(staging)
        with open(os.path.join(self.inst, "bin", ".update-pending.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"version": GOOD_VERSION}, f)
        shutil.copy2(os.path.join(BASE, "RoyalRipper.bat"),
                     os.path.join(self.inst, "RoyalRipper.bat"))
        # a real python for the launcher's bundled-python path: a junction so
        # bin\python\pythonw.exe really exists - the entry it starts is the test
        r = subprocess.run(["cmd", "/c", "mklink", "/J",
                            os.path.join(self.inst, "bin", "python"), sys.base_prefix],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def _cleanup(self):
        for j in (os.path.join(self.inst, "Extractors"),      # the bat makes this one
                  os.path.join(self.inst, "bin", "python")):  # this test made this one
            try:
                os.rmdir(j)           # a junction: removes the link, not the target
            except OSError:
                pass
        shutil.rmtree(self.inst, True)

    def _start(self):
        return subprocess.run(["cmd", "/c", "RoyalRipper.bat"], cwd=self.inst,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              creationflags=0x08000000, timeout=300)

    def _sentinel(self, limit=30.0):
        path = os.path.join(self.inst, "started.txt")
        end = time_mod.monotonic() + limit
        while time_mod.monotonic() < end:
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as f:
                    return f.read()
            time_mod.sleep(0.2)
        return None

    def _assert_rescued(self):
        text = self._sentinel()
        self.assertTrue(text, "the app never started from the mixed install")
        self.assertIn("paths=9.9.9", text,
                      "the launcher didn't finish the copy before Python started")
        self.assertTrue(os.path.isfile(os.path.join(self.inst, "bin", ".update-pending.json")),
                        "the launcher threw the pending marker away (the app resolves it)")
        self.assertTrue(os.path.isdir(os.path.join(self.inst, "bin", ".app-update")),
                        "the launcher tidied the staging (that's the app's job)")

    def test_a_new_entry_with_old_modules_is_completed_by_the_launcher(self):
        """The entry (a root file) landed, the ripper/ copy never started."""
        _write_tree_file(self.inst, "royalripper.py", NEW_ENTRY)
        self._start()
        self._assert_rescued()

    def test_an_old_entry_with_new_modules_still_starts(self):
        """A manual unzip's order: every module is new, the entry isn't yet.
        The old entry imports the new tree fine and the version it reports is
        the old one - the update is simply offered again."""
        _new_tree(self.inst)
        _write_tree_file(self.inst, "royalripper.py", OLD_ENTRY)
        self._start()
        self._assert_rescued()

    def test_a_half_copied_ripper_is_completed_by_the_launcher(self):
        """The worst single-pass mix: the new gui/window.py landed but the
        ripper/saver.py it imports didn't. Without the launcher's re-copy the
        app dies with ModuleNotFoundError before the window ever opens."""
        _write_tree_file(self.inst, "royalripper.py", OLD_ENTRY)
        _write_tree_file(self.inst, "ripper/gui/window.py", NEW_WINDOW)
        _write_tree_file(self.inst, "ripper/MANIFEST.txt", NEW_MANIFEST)
        self._start()
        self._assert_rescued()

    def test_a_new_manifest_with_old_modules_is_rescued_before_the_prune(self):
        """Only ripper/MANIFEST.txt landed. The startup prune deletes every
        module the new manifest doesn't list - legacy.py here - so the still-
        old GUI would import its own deleted helper. The launcher finishes the
        copy first, so the prune runs against a whole new tree."""
        _write_tree_file(self.inst, "ripper/MANIFEST.txt", NEW_MANIFEST)
        self._start()
        self._assert_rescued()

    def test_a_staging_without_a_marker_is_still_rescued(self):
        """The first rescue-carrying release updates FROM 1.4.1, whose
        prepare predates the pending marker: the staged tree alone says the
        copy never finished. The launcher must still re-run the copy."""
        os.remove(os.path.join(self.inst, "bin", ".update-pending.json"))
        self._start()
        text = self._sentinel()
        self.assertTrue(text, "the app never started from the mixed install")
        self.assertIn("paths=9.9.9", text,
                      "the launcher skipped the rescue because the marker was missing")
        self.assertFalse(os.path.isfile(os.path.join(self.inst, "bin", ".update-pending.json")),
                         "the launcher invented a pending marker")
        self.assertTrue(os.path.isdir(os.path.join(self.inst, "bin", ".app-update")),
                        "the launcher tidied the staging (that's the app's job)")

    def test_a_normal_start_without_a_pending_update_is_untouched(self):
        """No marker, no staging: the launcher's rescue must not touch
        anything - the app starts on exactly the modules it shipped with."""
        os.remove(os.path.join(self.inst, "bin", ".update-pending.json"))
        shutil.rmtree(os.path.join(self.inst, "bin", ".app-update"))
        self._start()
        text = self._sentinel()
        self.assertTrue(text, "the plain launcher didn't start the app")
        self.assertIn("paths=1.4.1", text, "a normal start ran the wrong modules")


class RollbackRescueTests(unittest.TestCase):
    """Phase 5b: the launcher's interrupted-copy rescue must not undo a roll-back.
    A staged NEWER tree is copied (today's interrupted-update rescue); a leftover
    OLDER staging is deleted instead of copied unless the roll-back marker names
    that staged version as the chosen target; a staged tree with no readable
    VERSION is left alone (copied, as before). Every case runs the REAL launcher
    bat on a miniature install whose royalripper.py writes started.txt."""

    INSTALLED = ('VERSION = "1.4.2"\n'
                 'with open("started.txt", "w") as f:\n    f.write("install")\n')

    def setUp(self):
        self.inst = tempfile.mkdtemp(prefix="rr-p9-rb-")
        self.addCleanup(self._cleanup)
        self._write("royalripper.py", self.INSTALLED)
        shutil.copy2(os.path.join(BASE, "RoyalRipper.bat"),
                     os.path.join(self.inst, "RoyalRipper.bat"))
        os.makedirs(os.path.join(self.inst, "bin"), exist_ok=True)
        r = subprocess.run(["cmd", "/c", "mklink", "/J",
                            os.path.join(self.inst, "bin", "python"), sys.base_prefix],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.stage = os.path.join(self.inst, "bin", ".app-update", "new", "RoyalRipper")
        os.makedirs(self.stage, exist_ok=True)
        self.marker = os.path.join(self.inst, "bin", ".app-update", "rollback.json")

    def _cleanup(self):
        for j in (os.path.join(self.inst, "Extractors"),
                  os.path.join(self.inst, "bin", "python")):
            try:
                os.rmdir(j)
            except OSError:
                pass
        shutil.rmtree(self.inst, True)

    def _write(self, rel, text, root=None):
        path = os.path.join(root or self.inst, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def _stage(self, version="1.4.0", readable=True):
        head = 'VERSION = "%s"\n' % version if readable else ""
        body = ('with open("started.txt", "w") as f:\n    f.write("%s")\n'
                % ("staged" if readable else "staged-no-v"))
        self._write("royalripper.py", head + body, root=self.stage)
        self._write("staged-marker.txt", "from the staged tree\n", root=self.stage)

    def _rollback_marker(self, target="1.4.0"):
        with open(self.marker, "w", encoding="utf-8") as f:
            json.dump({"version": target, "from": "1.4.2"}, f, indent=2)

    def _start_and_wait(self):
        try:
            os.remove(os.path.join(self.inst, "started.txt"))
        except OSError:
            pass
        subprocess.run(["cmd", "/c", "RoyalRipper.bat"], cwd=self.inst,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       encoding="utf-8", errors="replace",
                       creationflags=0x08000000, timeout=300)
        path = os.path.join(self.inst, "started.txt")
        end = time_mod.monotonic() + 30.0
        while time_mod.monotonic() < end:
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as f:
                    return f.read()
            time_mod.sleep(0.2)
        return None

    def test_a_staged_newer_tree_is_still_copied(self):
        self._stage("1.4.3")
        self.assertEqual(self._start_and_wait(), "staged")
        self.assertTrue(os.path.isfile(os.path.join(self.inst, "staged-marker.txt")))

    def test_a_staged_tree_equal_to_the_install_is_copied(self):
        # a forward update interrupted after its new royalripper.py landed:
        # both versions read the same, and the rest of the new tree still needs copying
        self._stage("1.4.2")
        self.assertEqual(self._start_and_wait(), "staged")
        self.assertTrue(os.path.isfile(os.path.join(self.inst, "staged-marker.txt")))

    def test_a_leftover_older_staging_without_a_marker_is_deleted_not_copied(self):
        self._stage("1.4.0")
        self.assertEqual(self._start_and_wait(), "install")
        self.assertFalse(os.path.exists(os.path.join(self.inst, "staged-marker.txt")))
        self.assertFalse(os.path.exists(self.stage))

    def test_a_leftover_older_staging_with_the_wrong_marker_version_is_deleted(self):
        self._stage("1.4.0")
        self._rollback_marker("1.4.1")
        self.assertEqual(self._start_and_wait(), "install")
        self.assertFalse(os.path.exists(os.path.join(self.inst, "staged-marker.txt")))
        self.assertFalse(os.path.exists(self.marker))

    def test_a_staged_older_tree_named_by_the_rollback_marker_is_copied(self):
        self._stage("1.4.0")
        self._rollback_marker("1.4.0")
        self.assertEqual(self._start_and_wait(), "staged")
        self.assertTrue(os.path.isfile(os.path.join(self.inst, "staged-marker.txt")))

    def test_a_staged_tree_with_no_readable_version_is_left_alone_as_before(self):
        self._stage(readable=False)
        self.assertEqual(self._start_and_wait(), "staged-no-v")
        self.assertTrue(os.path.isdir(self.stage))

    def test_the_rescue_hands_off_to_a_temp_helper_that_cleans_up(self):
        """Q6-2: the rescue copy replaces RoyalRipper.bat itself, so the launcher
        starts a %TEMP% helper (copy, relaunch the fresh launcher, delete itself)
        and exits; the console carries no cmd parse errors from the handoff."""
        self._stage("1.4.3")
        tmp = tempfile.gettempdir()
        before = {f for f in os.listdir(tmp)
                  if f.startswith("RoyalRipper-rescue-") and f.endswith(".bat")}
        p = subprocess.run(["cmd", "/c", "RoyalRipper.bat"], cwd=self.inst,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           creationflags=0x08000000, timeout=300)
        sentinel = os.path.join(self.inst, "started.txt")
        end = time_mod.monotonic() + 30.0
        got = None
        while time_mod.monotonic() < end:
            if os.path.isfile(sentinel):
                with open(sentinel, encoding="utf-8") as f:
                    got = f.read()
                break
            time_mod.sleep(0.2)
        self.assertEqual(got, "staged")
        self.assertTrue(os.path.isfile(os.path.join(self.inst, "staged-marker.txt")),
                        "the helper's robocopy didn't copy the staged tree")
        out = ((p.stdout or "") + (p.stderr or "")).lower()
        for bad in ("is not recognized", "cannot find the batch file", "syntax of the command"):
            self.assertNotIn(bad, out, "cmd printed a handoff error: %r" % out)
        end = time_mod.monotonic() + 10.0
        left = before
        while time_mod.monotonic() < end:
            left = {f for f in os.listdir(tmp)
                    if f.startswith("RoyalRipper-rescue-") and f.endswith(".bat")} - before
            if not left:
                break
            time_mod.sleep(0.2)
        self.assertEqual(left, set(), "the rescue helper bat deleted itself")
