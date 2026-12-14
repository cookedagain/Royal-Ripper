"""gui tests (split out of tests/test_royalripper.py, step 13)."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from tests._common import (  # noqa: F401
    BASE,
    glob,
    SimpleNamespace,
    _rr_src,
    builtins,
    json,
    mock,
    os,
    re,
    ripper,
    rr,
    shutil,
    sys,
    tempfile,
    time,
    unittest,
)


class SplitGuards(unittest.TestCase):
    """Invariants of the module split (docs/PROPOSAL-module-split.md)."""

    def test_version_literal_matches_paths(self):
        # 1.3.2's updater reads ^VERSION = " out of the zip's royalripper.py and
        # RoyalRipper.bat findstr's it, so the literal must stay in royalripper.py
        # and must match the copy the package's paths module carries.
        src = open(os.path.join(BASE, "royalripper.py"), encoding="utf-8").read()
        m = re.search(r'^VERSION = "([\d.]+)"', src, re.M)
        self.assertIsNotNone(m, "the literal VERSION line must stay in royalripper.py")
        import ripper.paths
        self.assertEqual(ripper.paths.VERSION, m.group(1))
        self.assertEqual(rr.VERSION, ripper.paths.VERSION)

    def test_importing_twice_gives_one_module(self):
        # ripper modules do "from royalripper import ..." for the protected-stream
        # helpers: that must reuse the running module, not load the file a second
        # time (two copies of every lock and cache).
        import royalripper as again
        self.assertIs(again, rr)

    def test_every_ripper_module_imports_alone(self):
        # each module must import in a fresh interpreter with royalripper NOT loaded:
        # no ImportError, and no NameError from relying on an injected name
        import subprocess
        import sys as _sys
        pkg = os.path.join(BASE, "ripper")
        mods = sorted(f[:-3] for f in os.listdir(pkg)
                      if f.endswith(".py") and f != "__init__.py")
        self.assertTrue(mods, "no ripper modules found")
        for m in mods:
            code = ("import sys; sys.path.insert(0, %r); "
                    "assert 'royalripper' not in sys.modules; import ripper.%s" % (BASE, m))
            p = subprocess.run([_sys.executable, "-c", code], capture_output=True,
                               text=True, timeout=120)
            self.assertEqual(p.returncode, 0, "ripper.%s: %s" % (m, p.stderr))

    def test_importing_royalripper_installs_the_doh_fallback(self):
        # _install_doh_fallback runs at ripper.net's import (so at royalripper's
        # import, before anything can fetch) - the same moment it always ran
        import socket
        self.assertTrue(ripper.net._doh_state["on"])
        self.assertEqual(getattr(socket.getaddrinfo, "__module__", ""), "ripper.net")
        self.assertIsNotNone(ripper.net._doh_state["orig"])

    def test_protected_block_is_verbatim(self):
        # The protected (Widevine) block must stay byte-for-byte the pre-split
        # text: from its start banner to the next section banner, hashed and
        # compared against the constant recorded from pre-split main.
        import hashlib
        PROTECTED_BLOCK_SHA256 = "d7cd4ce4b85435c11a3a3844fb05b397abfffd7777dc5ca7f7453ea6f1ac4a67"
        src = open(os.path.join(BASE, "royalripper.py"), encoding="utf-8").read()
        lines = src.splitlines(keepends=True)
        a = next(n for n, l in enumerate(lines) if "Protected (Widevine) streams" in l)
        z = next(n for n in range(a + 1, len(lines)) if "already-downloaded archive" in lines[n])
        block = "".join(lines[a:z])
        self.assertEqual(hashlib.sha256(block.encode("utf-8")).hexdigest(),
                         PROTECTED_BLOCK_SHA256,
                         "the protected (Widevine) block changed - it must stay verbatim")

    def test_protected_block_hash_matches_the_pre_split_text(self):
        # Self-check for the constant above: extract the same banner-to-banner
        # block straight out of the pre-split commit and hash it. Skipped when
        # git (or the commit) isn't available, e.g. in a shipped zip.
        import hashlib
        import subprocess
        PROTECTED_BLOCK_SHA256 = "d7cd4ce4b85435c11a3a3844fb05b397abfffd7777dc5ca7f7453ea6f1ac4a67"
        try:
            p = subprocess.run(["git", "show", "fc58dfd:royalripper.py"],
                               capture_output=True, cwd=BASE, timeout=30)
        except OSError:
            self.skipTest("git not available")
        if p.returncode != 0:
            self.skipTest("pre-split commit fc58dfd not available: %s"
                          % p.stderr.decode("utf-8", "replace").strip())
        lines = p.stdout.decode("utf-8").splitlines(keepends=True)
        a = next(n for n, l in enumerate(lines) if "Protected (Widevine) streams" in l)
        z = next(n for n in range(a + 1, len(lines)) if "already-downloaded archive" in lines[n])
        block = "".join(lines[a:z])
        self.assertEqual(hashlib.sha256(block.encode("utf-8")).hexdigest(),
                         PROTECTED_BLOCK_SHA256,
                         "the recorded constant no longer matches the pre-split text")


    def test_rr_patch_targets_exist(self):
        # Every rr.NAME the tests rebind must exist on the royalripper module and
        # still be owned by it - a name that only sits there as a re-export of a
        # ripper module has to be patched as ripper.<module>.NAME instead.
        # (step 13: the tests live in tests/suite_*.py now - scan all of them)
        src = ""
        for path in sorted(glob.glob(os.path.join(BASE, "tests", "suite_*.py"))):
            with open(path, encoding="utf-8") as f:
                src += f.read()
        names = set(re.findall(r"\brr\.(\w+)\s*=", src))
        names |= set(re.findall(r'setattr\(rr, "(\w+)"', src))
        names |= set(re.findall(r'\._patch\("(\w+)"', src))
        for tup in re.findall(r"zip\(\((.*?)\)", src, re.S):
            names |= set(re.findall(r'"(\w+)"', tup))
        self.assertTrue(names, "the scan found no patch targets")
        for name in sorted(names):
            mod, _, attr = name.rpartition(".")
            obj = getattr(ripper, mod) if mod else rr
            self.assertTrue(hasattr(obj, attr), "patch target missing: rr.%s" % name)
            val = getattr(obj, attr)
            if callable(val) and not isinstance(val, type):
                homes = ("royalripper", "__main__") + tuple(
                    "ripper." + m for m in ("paths", "logs", "net", "tools", "sites", "nz",
                                            "jobs", "library", "plugins",
                                            "update", "checkup"))
                self.assertIn(getattr(val, "__module__", ""), homes,
                              "rr.%s is a re-export now - patch ripper.<module>.%s" % (name, name))

class OpenUrlTests(unittest.TestCase):
    """The Windows default-browser reader behind every clickable link in the GUI."""

    class _FakeWinreg:
        HKEY_CURRENT_USER, HKEY_CLASSES_ROOT = "hkcu", "hkcr"
        ERROR = OSError(2, "not found")

        def __init__(self, progid="FirefoxURL-TEST", command='"C:\\brw.exe" -osint -url "%1"'):
            self.progid, self.command = progid, command

        class _Key:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def OpenKey(self, root, path):
            if root == self.HKEY_CURRENT_USER and path.endswith("UserChoice") and self.progid:
                return self._Key()
            raise self.ERROR

        def QueryValueEx(self, key, name):
            if name == "ProgId":
                return (self.progid, 1)
            raise self.ERROR

        def QueryValue(self, root, path):
            if root == self.HKEY_CLASSES_ROOT and path == self.progid + r"\shell\open\command":
                return self.command
            raise self.ERROR

    def run_open(self, winreg=None, firefox=None, popen=None, url="https://example.com/bug", is_win=True):
        """Drive ripper.tools.open_url with a fake registry, Firefox and process spawner."""
        popen_calls = []

        def default_popen(*a, **k):
            popen_calls.append(a)
            return True

        class FakeSubprocess:
            DEVNULL = -3
            Popen = staticmethod(popen or default_popen)

        class FakeWebbrowser:
            open = staticmethod(lambda u: popen_calls.append(("webbrowser", u)) or True)

        saved = (ripper.sites.firefox_exe, rr.subprocess, rr.webbrowser, rr.IS_WIN)
        self.addCleanup(setattr, rr, "firefox_exe", saved[0])
        self.addCleanup(setattr, rr, "subprocess", saved[1])
        self.addCleanup(setattr, rr, "webbrowser", saved[2])
        self.addCleanup(setattr, rr, "IS_WIN", saved[3])
        ripper.sites.firefox_exe = lambda: firefox
        rr.subprocess = FakeSubprocess()
        rr.webbrowser = FakeWebbrowser()
        rr.IS_WIN = is_win
        if winreg is not None:
            sys.modules["_rr_fake_winreg"] = winreg
            self.addCleanup(sys.modules.pop, "_rr_fake_winreg", None)
            real_import = builtins.__import__

            def fake_import(name, *a, **k):
                if name == "winreg":
                    return winreg
                return real_import(name, *a, **k)
            builtins.__import__ = fake_import
            self.addCleanup(setattr, builtins, "__import__", real_import)
        return ripper.tools.open_url(url), popen_calls

    def test_uses_the_registered_default_browser_with_the_url(self):
        ok, calls = self.run_open(winreg=self._FakeWinreg())
        self.assertTrue(ok)
        self.assertEqual(calls[0][0], '"C:\\brw.exe" -osint -url "https://example.com/bug"')

    def test_command_without_placeholder_gets_the_url_appended(self):
        ok, calls = self.run_open(winreg=self._FakeWinreg(command="C:\\brw.exe"))
        self.assertTrue(ok)
        self.assertEqual(calls[0][0], 'C:\\brw.exe "https://example.com/bug"')

    def test_falls_back_to_firefox_when_the_registry_is_empty(self):
        ok, calls = self.run_open(winreg=self._FakeWinreg(progid=""), firefox="C:\\ff.exe")
        self.assertTrue(ok)
        self.assertEqual(calls[0][0], ["C:\\ff.exe", "https://example.com/bug"])

    def test_falls_back_to_firefox_when_the_registered_command_fails_to_start(self):
        calls = []

        def failing_popen(*a, **k):
            calls.append(a)
            raise OSError("broken association")

        ok, _ = self.run_open(winreg=self._FakeWinreg(), firefox="C:\\ff.exe", popen=failing_popen)
        self.assertTrue(ok)
        self.assertEqual(calls[0][0], '"C:\\brw.exe" -osint -url "https://example.com/bug"')
        self.assertEqual(calls[1][0], ["C:\\ff.exe", "https://example.com/bug"])

    def test_webbrowser_is_the_last_resort(self):
        ok, calls = self.run_open(winreg=None, firefox=None, is_win=False)
        self.assertTrue(ok)
        self.assertEqual(calls, [("webbrowser", "https://example.com/bug")])

class ScaleMathTests(unittest.TestCase):
    """The display-scaling maths (no window needed): design pixels x Windows' DPI scale
    x the display's resolution, clamped to [0.75, 2.0] for the UI and 94%/90% for windows."""

    def test_reference_points(self):
        # 1080p at 100%: design pixels are already right
        self.assertEqual(rr._scale_for(1.0, 1080), 1.0)
        # a 3200x2000 laptop panel at 200%: capped at 2x
        self.assertEqual(rr._scale_for(2.0, 2000), 2.0)
        # a 1440p desktop at 125%: both factors apply
        self.assertAlmostEqual(rr._scale_for(1.25, 1440), 1.25 * 1440 / 1080)
        # a 4K panel at 100%: the resolution factor alone, capped at 1.5
        self.assertEqual(rr._scale_for(1.0, 2160), 1.5)

    def test_clamped_both_ends(self):
        self.assertEqual(rr._scale_for(0.25, 720), 0.75)   # tiny screen, tiny scale
        self.assertEqual(rr._scale_for(4.0, 4320), 2.0)    # never insane
        self.assertEqual(rr._scale_for(1.0, None), 1.0)    # unknown height: DPI only

    def test_any_resolution_lands_sensibly(self):
        # there is no table of known screens - the mapping is a smooth ratio, so odd
        # and extreme resolutions all land where the maths puts them
        for h, expect in ((480, 0.75), (576, 0.75), (600, 0.75), (720, 0.75), (768, 0.75),
                          (800, 0.75), (900, 0.83), (1024, 0.95), (1050, 0.97),
                          (1080, 1.0), (1200, 1.11), (1366, 1.26), (1440, 1.33),
                          (1600, 1.48), (2160, 1.5), (2880, 1.5), (4320, 1.5)):
            self.assertAlmostEqual(rr._scale_for(1.0, h), expect, places=2, msg=h)

    def test_monotonic_and_bounded_everywhere(self):
        # every DPI x every height: inside the clamps, and never shrinking as the
        # screen grows - the property any real resolution has to satisfy
        heights = sorted(set(range(240, 5001, 37))
                         | {480, 576, 600, 720, 768, 800, 900, 1024, 1050, 1080, 1200,
                            1366, 1440, 1600, 2160, 2880, 4320})
        for dpi in (0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 4.0):
            prev = None
            for h in heights:
                s = rr._scale_for(dpi, h)
                self.assertGreaterEqual(s, rr._SCALE_MIN, (dpi, h))
                self.assertLessEqual(s, rr._SCALE_MAX, (dpi, h))
                if prev is not None:
                    self.assertGreaterEqual(s, prev, (dpi, h))
                prev = s

    def test_nonsense_dpi_is_rejected(self):
        # remote-desktop / virtual display drivers can return 0 or garbage
        for bad in (0, 0.0, 0.3, 0.49, 4.01, 9.0, -1.5):
            self.assertFalse(rr._sane_dpi(bad), bad)
        for good in (1.0, 1.25, 1.5, 2.0, 2.5, 4.0):
            self.assertTrue(rr._sane_dpi(good), good)

    def test_total_detection_failure_still_scales_by_resolution(self):
        # every DPI source failed: dpi 1.0, and the screen's own resolution
        # still sizes the interface - the generic fallback
        self.assertEqual(rr.ui_scale(None, 2160, dpi=1.0), 1.5)   # 4K: readable
        self.assertEqual(rr.ui_scale(None, 720, dpi=1.0), 0.75)   # 720p: compact
        self.assertEqual(rr.ui_scale(None, 1080, dpi=1.0), 1.0)   # design screen

    def test_window_size_reference_points(self):
        # design size on a 1080p screen at 100%
        self.assertEqual(rr._window_size(1.0, 1920, 1080), (1100, 820))
        # the 3200x2000 @ 200% laptop: 2x, still inside the screen
        self.assertEqual(rr._window_size(2.0, 3200, 2000), (2200, 1640))

    def test_window_size_never_oversizes_or_inverts(self):
        for sw, sh in ((640, 480), (800, 600), (1280, 720), (1366, 768), (1920, 1080),
                       (2560, 1080), (2560, 1440), (3440, 1440), (3200, 2000),
                       (3840, 2160), (5120, 2880), (7680, 4320)):
            for scale in (0.75, 1.0, 1.25, 1.5, 2.0):
                w, h = rr._window_size(scale, sw, sh)
                self.assertLessEqual(w, int(sw * 0.94), (sw, sh, scale))
                self.assertLessEqual(h, int(sh * 0.90), (sw, sh, scale))
                self.assertGreater(w, 0)
                self.assertGreater(h, 0)

    def test_ui_scale_without_a_display(self):
        # dpi passed in, no root: pure maths, no Tk needed
        self.assertEqual(rr.ui_scale(None, 1080, dpi=1.0), 1.0)
        self.assertEqual(rr.ui_scale(None, 2000, dpi=2.0), 2.0)

    @unittest.skipUnless(rr.IS_WIN, "Windows registry")
    def test_registry_dpi_scale_reads_applied_dpi(self):
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop\WindowMetrics") as k:
                applied, _ = winreg.QueryValueEx(k, "AppliedDPI")
        except OSError:
            self.skipTest("no AppliedDPI value in the registry")
        self.assertAlmostEqual(rr._registry_dpi_scale(), applied / 96.0)

class LogNoiseTests(unittest.TestCase):
    def test_iview_hls_subtitle_warning_is_dropped(self):
        warning = ("WARNING: [abc.net.au:iview] Ignoring subtitle tracks found in the HLS manifest; "
                   "if any subtitle tracks are missing, please report this issue")
        self.assertTrue(rr.is_noisy_warning(warning))
        for kept in ("WARNING: Ignoring something else entirely", "ERROR: [iview] geo-blocked",
                     "Note: the site thinks this connection is outside Australia.",
                     "Ignoring subtitle tracks found in the DASH manifest"):
            self.assertFalse(rr.is_noisy_warning(kept))

class HardExitTests(unittest.TestCase):
    """hard_exit ends the process outright instead of winding Python down over
    the browser's live Widevine threads (a mid-CDM close wedged the normal
    shutdown, leaving a zombie that locked the work files and froze the queue)."""

    def test_hard_exit_ends_the_process_with_zero(self):
        seen = []
        with mock.patch.object(rr.os, "_exit", lambda code: seen.append(code)):
            rr.hard_exit()
        self.assertEqual(seen, [0])

class CloseAppTests(unittest.TestCase):
    """close_app = the window's close, with the queue saved first and every
    step guarded, so a close in the middle of a CDM download can't skip the
    queue save, hang on a kill, or leave a dead window behind."""

    @staticmethod
    def _app(calls, **over):
        app = SimpleNamespace(
            running=True,
            live_procs={"iid": SimpleNamespace(pid=1)},
            items={"iid": {"url": "https://x/v", "opts": {}, "status": "Working"}},
            stop_flag=False,
            save_settings=lambda: calls.append("settings"),
            _kill_all=lambda: calls.append("kill_all"),
            root=SimpleNamespace(destroy=lambda: calls.append("destroy")),
        )
        for k, v in over.items():
            setattr(app, k, v)
        return app

    def test_close_saves_first_then_kills_then_exits(self):
        calls = []
        app = self._app(calls)
        with mock.patch.object(rr, "save_queue", lambda items: calls.append("queue")), \
                mock.patch.object(rr, "kill_tree", lambda p: calls.append("kill_tree")), \
                mock.patch.object(rr, "hard_exit", lambda: calls.append("exit")):
            rr.close_app(app)
        self.assertEqual(calls[:4], ["settings", "queue", "kill_all", "kill_tree"])
        self.assertEqual(calls[-2:], ["destroy", "exit"])  # the hard exit is the last thing
        self.assertTrue(app.stop_flag)

    def test_a_raising_step_skips_nothing(self):
        calls = []

        def boom():
            raise RuntimeError("broken")

        app = self._app(calls, save_settings=boom, _kill_all=boom,
                        root=SimpleNamespace(destroy=lambda: calls.append("destroy")))
        with mock.patch.object(rr, "save_queue", lambda items: calls.append("queue")), \
                mock.patch.object(rr, "kill_tree", lambda p: calls.append("kill_tree")), \
                mock.patch.object(rr, "hard_exit", lambda: calls.append("exit")):
            rr.close_app(app)  # must not raise
        for step in ("queue", "kill_tree", "destroy", "exit"):
            self.assertIn(step, calls)

    def test_close_without_recordings_or_the_item_map_still_works(self):
        calls = []
        app = SimpleNamespace(running=False, stop_flag=False, items={},
                              save_settings=lambda: calls.append("settings"),
                              _kill_all=lambda: calls.append("kill_all"),
                              root=SimpleNamespace(destroy=lambda: calls.append("destroy")))
        # no live_procs attribute at all: the close must still save and hard-exit
        with mock.patch.object(rr, "save_queue", lambda items: calls.append("queue")), \
                mock.patch.object(rr, "kill_tree", lambda p: calls.append("kill_tree")), \
                mock.patch.object(rr, "hard_exit", lambda: calls.append("exit")):
            rr.close_app(app)
        self.assertEqual(calls[:2], ["settings", "queue"])
        self.assertEqual(calls[-1], "exit")

    def test_save_queue_turns_a_working_item_back_into_queued(self):
        d = tempfile.mkdtemp()
        try:
            qfile = os.path.join(d, "queue.json")
            with mock.patch.object(rr, "QUEUE_FILE", qfile):
                ripper.jobs.save_queue([{"url": "https://x/v", "opts": {"quality": "Best"},
                                "status": "Working", "title": "T", "shown": "s"},
                               {"url": "https://x/2", "opts": {}, "status": "Done",
                                "title": "", "shown": ""}])
                with open(qfile, encoding="utf-8") as f:
                    saved = json.load(f)
            self.assertEqual([s["status"] for s in saved], ["Queued"])
        finally:
            shutil.rmtree(d, ignore_errors=True)

class NudgesTests(unittest.TestCase):
    """The small words that surface before something bites: how long the TVNZ+
    sign-in still has, and the save-drive heads-up before a queue starts."""

    def setUp(self):
        self._tokens = ripper.nz._tvnz_tokens

    def tearDown(self):
        ripper.nz._tvnz_tokens = self._tokens

    def test_the_signin_expiry_reads_in_plain_words(self):
        ripper.nz._tvnz_tokens = lambda: {"expiresAt": time.time() + 3 * 86400}
        self.assertEqual(ripper.nz.tvnz_signin_expires_text(), "about 3 days")
        ripper.nz._tvnz_tokens = lambda: {"expiresAt": time.time() + 3700}
        self.assertEqual(ripper.nz.tvnz_signin_expires_text(), "about 1 h")
        ripper.nz._tvnz_tokens = lambda: {"expiresAt": time.time() + 300}
        self.assertEqual(ripper.nz.tvnz_signin_expires_text(), "under 5 min")
        ripper.nz._tvnz_tokens = lambda: {}
        self.assertEqual(ripper.nz.tvnz_signin_expires_text(), "")
        ripper.nz._tvnz_tokens = lambda: {"expiresAt": time.time() - 10}
        self.assertEqual(ripper.nz.tvnz_signin_expires_text(), "")

    def test_the_checkup_tells_you_to_refresh_when_its_soon(self):
        real_sites, real_state = ripper.sites.SIGNIN_SITES, ripper.sites.signin_state
        ripper.sites.SIGNIN_SITES = (("TVNZ+", "https://www.tvnz.co.nz/", "tvnz.co.nz"),)
        ripper.sites.signin_state = lambda domain, pref, *a, **k: ("tvnz", "ready")
        ripper.nz._tvnz_tokens = lambda: {"expiresAt": time.time() + 3700}
        try:
            states = rr.checkup_signins()
        finally:
            ripper.sites.SIGNIN_SITES, ripper.sites.signin_state = real_sites, real_state
        self.assertTrue(any("runs out in about 1 h - sign in again to refresh it" in s
                            for s in states), states)

    def test_the_drive_note_appears_only_under_the_limit(self):
        self.assertIsNone(ripper.jobs.start_disk_note(400.0, 5.0))
        self.assertIsNone(ripper.jobs.start_disk_note(None, 5.0))
        self.assertIsNone(ripper.jobs.start_disk_note(2.0, 0))     # no minimum set
        note = ripper.jobs.start_disk_note(2.4, 5)
        self.assertIn("Only 2.4 GB free", note)
        self.assertIn("Start anyway?", note)

    def test_the_minimum_parses_loosely(self):
        self.assertEqual(ripper.jobs.disk_minimum_gb("5"), 5.0)
        self.assertEqual(ripper.jobs.disk_minimum_gb(""), 0)
        self.assertEqual(ripper.jobs.disk_minimum_gb("nonsense"), 0)
        self.assertEqual(ripper.jobs.disk_minimum_gb(None), 0)

class CheckupTests(unittest.TestCase):
    """The app checkup: a read-only mechanic's report. Every check answers in
    plain words with an OK/NOTE/FIX verdict, one bad probe can't sink the
    report, and the copied text is scrubbed like a problem report."""

    TITLES = ("The download tools", "The optional tools", "The sign-ins", "The sites",
              "The NZ connection", "Room on the drive", "The download folder",
              "The settings file", "Updates")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="checkup-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _patch(self, name, value):
        mod, _, attr = name.rpartition(".")  # "paths.load_settings" -> patch the owner
        obj = getattr(ripper, mod) if mod else rr
        self.addCleanup(setattr, obj, attr, getattr(obj, attr))
        setattr(obj, attr, value)

    def test_a_report_composes_and_a_bad_check_cant_sink_it(self):
        def boom():
            raise RuntimeError("socket exploded")
        checks = (("Good", lambda: ("OK", "all fine")),
                  ("Sad", lambda: ("FIX", "it broke")),
                  ("Boom", boom))
        rows = rr.app_checkup(checks)
        self.assertEqual([r[1] for r in rows], ["Good", "Sad", "Boom"])
        self.assertEqual(rows[0], ("OK", "Good", "all fine"))
        self.assertEqual(rows[1], ("FIX", "Sad", "it broke"))
        self.assertEqual(rows[2], ("FIX", "Boom", "the check itself didn't run (socket exploded)"))
        self.assertTrue(all(r[0] in ("OK", "NOTE", "FIX") for r in rows))

    def test_the_default_list_runs_end_to_end_with_fakes(self):
        self._patch("tools.tool_path", lambda name: "X:\\bin\\%s.exe" % name)
        self._patch("subprocess", SimpleNamespace(run=lambda a, **kw: SimpleNamespace(
            returncode=0, stdout="1.2.3 (2026-12-01)", stderr="")))
        self._patch("tools.tool_version", lambda name: "%s 1.2.3   (X:\\bin\\%s.exe)" % (name, name))
        self._patch("sites.signin_state", lambda domain, pref=None, log=None: ("chrome", "ready"))
        self._patch("sites.saved_login_usable", lambda site, log=None: True)
        self._patch("site_status", lambda target: ("fine", "answers quick"))
        self._patch("nz.nz_connection_test",
                    lambda proxy=None: "The NZ connection works: 1.2.3.4 answers from New Zealand. "
                                       "TVNZ+ will play.")
        self._patch("paths.load_settings", lambda: {"outdir": self.tmp, "min_free_gb": "5",
                                              "signin_browser": ""})
        self._patch("disk_free_gb", lambda path: 100.0)
        self._patch("check_app_update", lambda: None)
        self._patch("library.stamp_age", lambda path: 100.0)
        sfile = os.path.join(self.tmp, "settings.json")
        self._patch("SETTINGS_FILE", sfile)
        with open(sfile, "w", encoding="utf-8") as f:
            json.dump({"outdir": self.tmp}, f)
        rows = rr.app_checkup()
        self.assertEqual([r[1] for r in rows], list(self.TITLES))
        self.assertTrue(all(r[0] in ("OK", "NOTE", "FIX") for r in rows))
        self.assertEqual(rows[0][0], "OK")            # the tools run
        self.assertIn("all four run", rows[0][2])
        self.assertEqual(rows[1][0], "OK")            # the optional tools are here
        self.assertEqual(rows[2][0], "OK")            # 6 of 6 signed in
        self.assertIn("6 of 6 signed in", rows[2][2])
        self.assertEqual(rows[3][0], "OK")            # the sites answer
        self.assertIn("all 7 answering fine", rows[3][2])
        self.assertEqual(rows[4][0], "OK")            # the NZ connection
        self.assertEqual(rows[6], ("OK", "The download folder", "takes writes"))
        self.assertEqual(rows[7], ("OK", "The settings file", "it reads"))
        self.assertEqual(os.listdir(self.tmp), ["settings.json"])  # the write probe tidied itself

    def test_every_probe_failing_still_produces_the_full_report(self):
        def dead(*a, **kw):
            raise RuntimeError("no machine")
        for name in ("tools.tool_path", "tools.tool_version", "signin_state", "saved_login_usable",
                     "site_status", "nz_connection_test", "paths.load_settings", "check_app_update"):
            self._patch(name, dead)
        self._patch("disk_free_gb", dead)
        self._patch("SETTINGS_FILE", os.path.join(self.tmp, "gone.json"))
        rows = rr.app_checkup()
        self.assertEqual([r[1] for r in rows], list(self.TITLES))  # every check still reports
        self.assertTrue(all(r[2] for r in rows))                   # each in plain words
        self.assertTrue(all(r[0] in ("OK", "NOTE", "FIX") for r in rows))
        self.assertTrue(any("the check itself didn't run" in r[2] for r in rows))
        self.assertEqual(rows[7], ("OK", "The settings file",
                                   "no settings file yet - the defaults are in use"))

    def test_the_copied_report_is_scrubbed(self):
        lines = [("OK", "The download tools", "ready for me@example.com at C:\\Users\\demo\\bin"),
                 ("NOTE", "The sites", "TVNZ+: rough (HTTP 403 at https://edge.x/i.mpd?token=%s)"
                  % ("T" * 40))]
        text = rr.checkup_report_text(lines)
        self.assertNotIn("@example.com", text)
        self.assertIn("[email]", text)
        self.assertNotIn("demo", text)          # the Windows user name never rides along
        self.assertIn("[user]", text)
        self.assertNotIn("T" * 40, text)         # nor a query token
        self.assertIn("token=[removed]", text)
        for line in text.splitlines():
            self.assertTrue(line.startswith(("OK  ", "NOTE", "FIX ")), line)

    def test_the_writable_probe_takes_a_write_and_tidies_it(self):
        self._patch("paths.load_settings", lambda: {"outdir": self.tmp, "min_free_gb": "5"})
        self.assertEqual(rr.checkup_writable(), ("OK", "takes writes"))
        self.assertEqual(os.listdir(self.tmp), [])  # nothing written, the probe is spent
        gone = os.path.join(self.tmp, "nope")
        self._patch("paths.load_settings", lambda: {"outdir": gone, "min_free_gb": "5"})
        self.assertEqual(rr.checkup_writable(),
                         ("FIX", "%s doesn't exist (Settings > General)" % gone))

    def test_the_drive_check_says_room_plainly(self):
        self._patch("paths.load_settings", lambda: {"outdir": self.tmp, "min_free_gb": "999999"})
        self.assertEqual(rr.checkup_disk()[0], "FIX")
        self.assertIn("minimum", rr.checkup_disk()[1])
        self._patch("paths.load_settings", lambda: {"outdir": self.tmp, "min_free_gb": ""})
        self.assertEqual(rr.checkup_disk()[0], "OK")
        self._patch("disk_free_gb", lambda path: None)
        self.assertEqual(rr.checkup_disk(),
                         ("NOTE", "couldn't measure the drive under %s" % self.tmp))

    def test_the_settings_file_and_nz_checks_say_it_plainly(self):
        sfile = os.path.join(self.tmp, "settings.json")
        self._patch("SETTINGS_FILE", sfile)
        with open(sfile, "w", encoding="utf-8") as f:
            json.dump({"outdir": self.tmp}, f)
        self.assertEqual(rr.checkup_settings_file(), ("OK", "it reads"))
        with open(sfile, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(rr.checkup_settings_file()[0], "FIX")
        self.assertIn("running on its defaults", rr.checkup_settings_file()[1])
        os.remove(sfile)
        self.assertEqual(rr.checkup_settings_file(),
                         ("OK", "no settings file yet - the defaults are in use"))
        self._patch("nz.nz_connection_test", lambda proxy=None: "The NZ connection works: 1.2.3.4 "
                                                             "answers from New Zealand. TVNZ+ will play.")
        self.assertEqual(rr.checkup_nz()[0], "OK")
        self._patch("nz.nz_connection_test", lambda proxy=None: "The NZ connection answers from AU "
                                                             "(1.2.3.4), not New Zealand - TVNZ+ will still refuse.")
        self.assertEqual(rr.checkup_nz()[0], "NOTE")
        self._patch("nz.nz_connection_test", lambda proxy=None: "The NZ connection didn't work "
                                                             "(timed out). Check the proxy address.")
        self.assertEqual(rr.checkup_nz()[0], "FIX")

    def test_the_menu_offers_it_and_the_report_stays_read_only(self):
        src = _rr_src()
        self.assertIn('label="App checkup ..."', src)
        self.assertLess(src.index('label="App checkup ..."'), src.index('label="Check the installation"'))
        self.assertIn("rows = app_checkup()", src)  # the dialog runs the read-only checks
        self.assertIn("self.root.clipboard_append(checkup_report_text(lines))", src)
        self.assertIn("command=self.install_check", src)  # the repair door stays its own item

class ExplainRowTests(unittest.TestCase):
    """'Why is it doing this?': every phase the queue rows show has plain words,
    an unknown phrase falls back honestly, and the item's own log lines ride
    along - the worker's live log while it runs, the final one when it's done."""

    KNOWN = ("Queued", "Starting", "Working", "Reading page", "Reading protected stream",
             "Choosing streams", "Reading the stream list", "Starting the download",
             "Downloading", "Downloading (browser DRM)", "Signing the licence",
             "Waiting for the licence server", "Getting keys", "Keys granted",
             "Decrypting", "Retrying", "Waiting for the CDN", "Getting subs",
             "Muxing", "Verifying", "Finding the stream", "Recording", "Scheduled",
             "Merging segments", "Finishing", "Waiting - drive low on space",
             "Finding the season", "Finding seasons", "Finding episodes",
             "Downloading video 3/230", "Downloading audio 12/457",
             "Crawling segments video 3/230", "Crawling segments audio 12/457",
             "Waiting for the site to settle (try 2)", "Recording 5/30 min",
             "Encoding 40% (2/3)",
             "Done \u2713", "Done \u2713 (decode-verified)",
             "Done \u2713 - the site's copy is identical; kept the copy you had",
             "Failed", "Stopped", "Skipped (archive)", "Skipped (filter)")

    def test_every_phase_the_rows_show_maps(self):
        for text in self.KNOWN:
            words = rr.phase_explain(text)
            self.assertTrue(words, "no plain words for %r" % text)
            self.assertNotIn("None", words)  # honest paragraphs, not placeholders

    def test_an_unknown_phrase_falls_back_honestly(self):
        self.assertIsNone(rr.phase_explain("Mystery phase"))
        self.assertIsNone(rr.phase_explain(""))
        para, _lines = ripper.jobs.explain_row_text("Mystery", "Mystery phase", [])
        self.assertIn("Mystery phase", para)  # the raw text, named as-is
        self.assertIn("log", para.lower())
        # an unknown row text with a known state word still gets real words
        para, _lines = ripper.jobs.explain_row_text("Working", "Mystery phase", [])
        self.assertIn("running", para)

    def test_a_failed_row_explains_via_its_state_word(self):
        """Failed rows show free-text reasons ('HTTP Error 404 - ...'), which no
        table entry matches - the item's own state word carries the answer."""
        para, _lines = ripper.jobs.explain_row_text("Failed", "HTTP Error 404 - double-click "
                                           "for a report", [])
        self.assertIn("Retry", para)
        self.assertNotIn("404", para)

    def test_the_log_tail_is_the_items_own_lines(self):
        para, lines = ripper.jobs.explain_row_text("Working", "Downloading video 3/230",
                                          ["old line", "12:00:01  segment 3 done"])
        self.assertIn("segments are coming down", para)
        self.assertEqual(lines, ["old line", "12:00:01  segment 3 done"])
        big = ["line %d" % n for n in range(50)]
        _para, tail = ripper.jobs.explain_row_text("Working", "Downloading", big)
        self.assertEqual(tail, big[-30:])  # the freshest 30, not the first
        self.assertEqual(ripper.jobs.explain_row_text("Queued", "Queued", None)[1], [])

    def test_the_menu_offers_it_always_enabled(self):
        src = _rr_src()
        self.assertIn('label="Why is it doing this?"', src)
        menu_at = src.index('label="Why is it doing this?"')
        self.assertNotIn("state=", src[menu_at:menu_at + 120])  # never greyed out
        self.assertIn('item["log"] = self.item_log  # live: the row menu reads it '
                      "while it runs", src)  # running rows read the worker's live log

class SiteStatusTests(unittest.TestCase):
    """The site status panel: each service asked politely (one cheap probe, the
    same kinds the weather-aware retries use), with TVNZ+'s NZ connection asked
    too - the tunnel is the usual culprit there."""

    def setUp(self):
        saved = ripper.nz._NZ_PROXY[0]
        self.addCleanup(ripper.nz._NZ_PROXY.__setitem__, 0, saved)

    def _probe(self, results):
        calls = []

        def probe(url, kind="site", timeout=20):
            calls.append((url, kind))
            return results.pop(0)
        self.addCleanup(setattr, rr, "weather_probe", ripper.jobs.weather_probe)
        ripper.jobs.weather_probe = probe
        return calls

    def test_plain_verdicts_in_plain_words(self):
        ripper.nz._NZ_PROXY[0] = ""
        self._probe([(True, "HTTP 200"), (False, "HTTP 502"), (False, "timed out")])
        self.assertEqual(ripper.jobs.site_status(("9Now", "https://www.9now.com.au", "site")),
                         ("fine", "HTTP 200"))
        self.assertEqual(ripper.jobs.site_status(("SBS On Demand", "https://www.sbs.com.au", "site")),
                         ("rough right now", "HTTP 502"))
        self.assertEqual(ripper.jobs.site_status(("10", "https://10.com.au", "site")),
                         ("no answer", "timed out"))

    def test_tvnz_without_an_nz_connection_says_so(self):
        ripper.nz._NZ_PROXY[0] = ""
        self._probe([(True, "HTTP 200")])
        verdict, detail = ripper.jobs.site_status(("TVNZ+", ripper.nz.TVNZ_EV, "licence"))
        self.assertEqual(verdict, "fine")
        self.assertIn("no NZ connection set", detail)

    def test_tvnz_with_a_working_connection_reports_both(self):
        ripper.nz._NZ_PROXY[0] = "socks5://10.2.0.2:1"
        self._probe([(True, "HTTP 200")])
        self.addCleanup(setattr, rr, "nz_connection_test", ripper.nz.nz_connection_test)
        ripper.nz.nz_connection_test = lambda: "The NZ connection works: 1.2.3.4 answers from New Zealand."
        self.assertEqual(ripper.jobs.site_status(("TVNZ+", ripper.nz.TVNZ_EV, "licence")),
                         ("fine", "HTTP 200 - the NZ connection checks out"))

    def test_tvnz_through_a_tunnel_in_the_wrong_country(self):
        ripper.nz._NZ_PROXY[0] = "socks5://10.2.0.2:1"
        self._probe([(True, "HTTP 200")])
        self.addCleanup(setattr, rr, "nz_connection_test", ripper.nz.nz_connection_test)
        ripper.nz.nz_connection_test = lambda: "The NZ connection answers from AU (1.2.3.4), not New Zealand - TVNZ+ will still refuse."
        self.assertEqual(ripper.jobs.site_status(("TVNZ+", ripper.nz.TVNZ_EV, "licence"))[0], "rough right now")

    def test_tvnz_through_a_dead_tunnel(self):
        ripper.nz._NZ_PROXY[0] = "socks5://10.2.0.2:1"
        self._probe([(False, "timed out")])
        self.addCleanup(setattr, rr, "nz_connection_test", ripper.nz.nz_connection_test)
        ripper.nz.nz_connection_test = lambda: "The NZ connection didn't work (timed out). Check the proxy address..."
        verdict, detail = ripper.jobs.site_status(("TVNZ+", ripper.nz.TVNZ_EV, "licence"))
        self.assertEqual((verdict, detail), ("no answer", ripper.nz.nz_connection_test()))

    def test_every_supported_service_has_a_row(self):
        names = [t[0] for t in ripper.jobs.STATUS_TARGETS]
        for label, _, _ in ripper.sites.SIGNIN_SITES:
            self.assertIn(label, names)
        self.assertIn("ThreeNow", names)
        self.assertEqual(len(names), len(set(names)))

class SigninStateTests(unittest.TestCase):
    """One shared checker answers the sign-in dialog's Check and Check-all buttons and
    the Sign-in status dialog alike, browser preference included."""

    def test_tvnz_reports_harvested_tokens(self):
        saved = (ripper.nz.tvnz_signin_state, ripper.nz.tvnz_harvest_firefox, ripper.nz.tvnz_harvest_chromium)
        self.addCleanup(setattr, rr, "tvnz_signin_state", saved[0])
        self.addCleanup(setattr, rr, "tvnz_harvest_firefox", saved[1])
        self.addCleanup(setattr, rr, "tvnz_harvest_chromium", saved[2])
        asked = []
        ripper.nz.tvnz_signin_state = lambda: asked.append("state") or "idle"
        ripper.nz.tvnz_harvest_firefox = lambda log: asked.append("firefox") or {"token": "t"}
        ripper.nz.tvnz_harvest_chromium = lambda log: asked.append("chrome")
        self.assertEqual(ripper.sites.signin_state("tvnz.co.nz"), ("tvnz", "ready"))
        self.assertEqual(asked, ["state", "firefox"])  # firefox's tokens win, chrome never asked

    def test_tvnz_without_tokens_anywhere(self):
        saved = (ripper.nz.tvnz_signin_state, ripper.nz.tvnz_harvest_firefox, ripper.nz.tvnz_harvest_chromium)
        self.addCleanup(setattr, rr, "tvnz_signin_state", saved[0])
        self.addCleanup(setattr, rr, "tvnz_harvest_firefox", saved[1])
        self.addCleanup(setattr, rr, "tvnz_harvest_chromium", saved[2])
        ripper.nz.tvnz_signin_state = lambda: "idle"
        ripper.nz.tvnz_harvest_firefox = lambda log: None
        ripper.nz.tvnz_harvest_chromium = lambda log: None
        self.assertEqual(ripper.sites.signin_state("tvnz.co.nz"), ("tvnz", "no"))
        ripper.nz.tvnz_signin_state = lambda: "ready"  # tokens saved by an earlier harvest still count
        self.assertEqual(ripper.sites.signin_state("tvnz.co.nz"), ("tvnz", "ready"))

    def test_other_sites_go_through_the_browser_order(self):
        saved = ripper.sites.signin_browser
        self.addCleanup(setattr, rr, "signin_browser", saved)
        ripper.sites._FF_CACHE["sbs.com.au"] = (time.time(), "stale")
        seen = []
        ripper.sites.signin_browser = lambda domain, pref=None: seen.append((domain, pref)) or ("edge", "ready")
        self.assertEqual(ripper.sites.signin_state("sbs.com.au", "Edge"), ("edge", "ready"))
        self.assertEqual(seen, [("sbs.com.au", "Edge")])
        self.assertNotIn("sbs.com.au", ripper.sites._FF_CACHE)  # a stale cached verdict is dropped first
