"""Phase 9 (update path robustness, plan L97-102): the power cut and the app
killed at each step of an update - download, verify, unzip, copy, the update
bats - a corrupt or truncated zip, a SHA mismatch, a locked file mid-copy.
After each one the install must be fully old or fully new, still start, and
the next update attempt must succeed. The staging side is faked (fetch writes
a real release-shaped zip locally); the copy side runs the generated
install-update.bat for real - robocopy ships with Windows. No real network."""

import ctypes
import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import time as time_mod
import tkinter as tk

import ripper.update

from tests._common import (BASE, _holders, _patch_owners, hashlib, mock,
                           ripper, rr, unittest, zipfile)

GOOD_VERSION = "9.9.9"          # what the fake release ships (the tree is 1.4.1)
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
    line, interrupted ones stay pending so the update is offered again."""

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
