"""updates tests (split out of tests/test_royalripper.py, step 13)."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from tests._common import (  # noqa: F401
    BASE,
    SimpleNamespace,
    _holders,
    hashlib,
    json,
    mock,
    os,
    re,
    ripper,
    rr,
    shutil,
    tempfile,
    time,
    unittest,
    zipfile,
)


class InstallSelfCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = self.tmp.name
        for attr in ("INSTALL_CHECK_FILE", "APP_UPDATE_DIR"):
            self.addCleanup(setattr, ripper.update, attr, getattr(ripper.update, attr))
        ripper.update.INSTALL_CHECK_FILE = os.path.join(self.base, "bin", ".install-check.json")
        ripper.update.APP_UPDATE_DIR = os.path.join(self.base, "bin", ".app-update")
        marker = "rem RoyalRipper-bat-version: %s\r\n" % rr.VERSION
        self.ship("RoyalRipper.bat", "@echo off\r\n" + marker)
        self.ship("Update RoyalRipper.bat", "@echo off\r\n" + marker)
        self.ship("ripper/MANIFEST.txt", "# rehearsal manifest\n")
        self.ship("RoyalRipper-AV-fix.bat", "@echo off\r\n")
        self.ship("bin/engines/yt-dlp-iView-beta.exe", "MZ-iView")
        self.ship("bin/engines/yt-dlp-modified.exe", "MZ-mod")
        self.ship("bin/yt-dlp-plugins/sbsfix2026/source.json", "{}")
        self.ship("bin/yt-dlp-plugins/sbsfix2026/yt_dlp_plugins/extractor/sbsfix.py", "x = 1")
        self.engines_file = os.path.join(self.base, "engines.json")
        with open(self.engines_file, "w", encoding="utf-8") as f:
            json.dump(ripper.tools.DEFAULT_ENGINES, f)

    def ship(self, rel, text):
        p = os.path.join(self.base, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def path(self, rel):
        return os.path.join(self.base, *rel.split("/"))

    def test_healthy_install_passes_offline_and_marks_itself_checked(self):
        self.assertTrue(ripper.update._install_check_due())
        notes = []
        ripper.update.install_selfcheck(notes.append, base=self.base)
        self.assertEqual(notes, ["The installation looks complete (v%s)." % rr.VERSION])
        self.assertFalse(ripper.update._install_check_due())

    def test_corrupt_state_files_are_kept_as_broken_and_reset(self):
        self.ship("settings.json", "{ not json")
        self.ship("queue.json", "[")
        self.ship("engines.json", "}}}")
        notes = ripper.update.install_selfcheck(lambda t: None, base=self.base)
        self.assertTrue(os.path.exists(self.path("settings.json.broken")))
        self.assertTrue(os.path.exists(self.path("queue.json.broken")))
        self.assertFalse(os.path.exists(self.path("settings.json")))
        with open(self.engines_file, encoding="utf-8") as f:
            self.assertEqual(json.load(f), ripper.tools.DEFAULT_ENGINES)
        self.assertEqual(sum("didn't parse" in n for n in notes), 3)

    def test_zero_byte_tool_stub_is_deleted(self):
        os.makedirs(self.path("bin"), exist_ok=True)
        stub = self.path("bin/yt-dlp" + ripper.paths.EXE)
        open(stub, "wb").close()
        notes = ripper.update.install_selfcheck(lambda t: None, base=self.base)
        self.assertFalse(os.path.exists(stub))
        self.assertTrue(any("0-byte" in n and "yt-dlp" in n for n in notes))

    def test_old_launcher_is_replaced_from_the_release_tag(self):
        self.ship("RoyalRipper.bat", "@echo off\r\nrem RoyalRipper-bat-version: 1.1.0\r\n")
        fetched = []

        def fake_fetch(url, dest, log):
            fetched.append(url)
            with open(dest, "w", encoding="utf-8", newline="") as f:
                f.write("@echo off\r\nrem RoyalRipper-bat-version: %s\r\n" % rr.VERSION)

        self.addCleanup(setattr, ripper.update, "fetch", ripper.update.fetch)
        ripper.update.fetch = fake_fetch
        notes = []
        ripper.update.install_selfcheck(notes.append, base=self.base)
        self.assertEqual(len(fetched), 1)
        self.assertIn("/v%s/RoyalRipper.bat" % rr.VERSION, fetched[0])
        with open(self.path("RoyalRipper.bat"), encoding="utf-8") as f:
            self.assertIn("rem RoyalRipper-bat-version: %s" % rr.VERSION, f.read())
        self.assertTrue(os.path.exists(self.path("RoyalRipper.bat.bak")))
        self.assertTrue(any("was from an older version" in n for n in notes))

    def _patch_fetch(self):
        """The engine download runs through ripper.tools.ensure_engines, which holds
        its own by-value fetch binding - patch every holder (R4), not just update's."""
        saved = [(o, getattr(o, "fetch")) for o in _holders("fetch")]
        self.addCleanup(lambda: [setattr(o, "fetch", v) for o, v in saved])
        return saved

    def test_missing_engine_is_downloaded_by_the_install_check(self):
        os.remove(self.path("bin/engines/yt-dlp-modified.exe"))
        data = b"MZ-fixed"

        def fake_fetch(url, dest, log):
            with open(dest, "wb") as f:
                f.write(data)

        self._patch_fetch()
        for o in _holders("fetch"):
            o.fetch = fake_fetch
        saved_ed = ripper.tools.ENGINE_DOWNLOADS
        self.addCleanup(setattr, ripper.tools, "ENGINE_DOWNLOADS", saved_ed)
        ripper.tools.ENGINE_DOWNLOADS = {"yt-dlp-modified.exe": ("https://example/modified.exe",
                                                       hashlib.sha256(data).hexdigest())}
        notes = []
        ripper.update.install_selfcheck(notes.append, base=self.base)
        with open(self.path("bin/engines/yt-dlp-modified.exe"), "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertTrue(any("downloaded and SHA-256 verified" in n for n in notes))

    def test_missing_engine_without_a_url_only_gets_a_note(self):
        os.remove(self.path("bin/engines/yt-dlp-modified.exe"))
        self._patch_fetch()
        for o in _holders("fetch"):
            o.fetch = lambda url, dest, log: None
        saved_ed = ripper.tools.ENGINE_DOWNLOADS
        self.addCleanup(setattr, ripper.tools, "ENGINE_DOWNLOADS", saved_ed)
        ripper.tools.ENGINE_DOWNLOADS = {"yt-dlp-modified.exe": ("", "f" * 64)}
        fetched = []

        def fake_fetch(url, dest, log):
            fetched.append(url)

        for o in _holders("fetch"):
            o.fetch = fake_fetch
        notes = []
        ripper.update.install_selfcheck(notes.append, base=self.base)  # this engine's URL is empty
        self.assertEqual(fetched, [])  # no URL -> no download attempt
        self.assertFalse(os.path.exists(self.path("bin/engines/yt-dlp-modified.exe")))
        self.assertTrue(any("by hand" in n for n in notes))

class RestoreShippedTests(unittest.TestCase):
    """_restore_shipped replaces release-shipped files missing from the install, verified
    against the release's SHA256SUMS the same way an update is - never unverified."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = self.tmp.name
        self.udir = os.path.join(self.base, "app-update")
        self.addCleanup(setattr, ripper.update, "APP_UPDATE_DIR", getattr(ripper.update, "APP_UPDATE_DIR"))
        ripper.update.APP_UPDATE_DIR = self.udir

    def _asset(self):
        return [{"name": "RoyalRipper-v%s.zip" % rr.VERSION,
                 "browser_download_url": "https://example.invalid/RoyalRipper-v%s.zip" % rr.VERSION}]

    def _zip(self, dest):
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("RoyalRipper/RoyalRipper.bat", "@echo off\r\nrem restored\r\n")
        with open(dest, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    def test_refuses_to_restore_when_no_checksum_is_available(self):
        notes = []

        def fake_fetch(url, dest, log):
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            self._zip(dest)

        with mock.patch.object(ripper.update, "gh_json", return_value={"assets": self._asset()}), \
             mock.patch.object(ripper.update, "fetch", side_effect=fake_fetch), \
             mock.patch.object(ripper.update, "checksum_from_sumfile", return_value=None):
            ripper.update._restore_shipped(["RoyalRipper.bat"], notes.append, self.base)
        self.assertFalse(os.path.exists(os.path.join(self.base, "RoyalRipper.bat")),
                         "an unverified file was restored")
        self.assertTrue(any("checksum" in n for n in notes), notes)

    def test_restores_a_missing_file_when_the_checksum_matches(self):
        notes = []
        sha = []

        def fake_fetch(url, dest, log):
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            sha.append(self._zip(dest))

        with mock.patch.object(ripper.update, "gh_json", return_value={"assets": self._asset()}), \
             mock.patch.object(ripper.update, "fetch", side_effect=fake_fetch), \
             mock.patch.object(ripper.update, "checksum_from_sumfile",
                               side_effect=lambda *a, **k: sha[0]):
            ripper.update._restore_shipped(["RoyalRipper.bat"], notes.append, self.base)
        got = os.path.join(self.base, "RoyalRipper.bat")
        self.assertTrue(os.path.isfile(got))
        with open(got, encoding="utf-8") as f:
            self.assertIn("rem restored", f.read())
        self.assertTrue(any("restored RoyalRipper.bat" in n for n in notes), notes)


class PluginSafetyTests(unittest.TestCase):
    """Plugin installs pin a commit, ask first (default No), and extract with the updater's
    zip-safety checks."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="plugins-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # post-split, ripper.plugins (and the GUI mixins) hold PLUGIN_DIR / gh_json /
        # fetch as their own by-value bindings - patch every holder, not just paths
        self.saved = []
        seen = set()
        for name in ("PLUGIN_DIR", "gh_json", "fetch"):
            for owner in _holders(name):
                if id(owner) in seen:
                    continue
                seen.add(id(owner))
                self.saved.append((owner, name, getattr(owner, name)))
        self.addCleanup(lambda: [setattr(o, a, v) for o, a, v in self.saved])
        for o, a, _v in self.saved:
            if a == "PLUGIN_DIR":
                setattr(o, a, self.tmp)

    def _zip(self, path, members):
        with zipfile.ZipFile(path, "w") as z:
            for n, data in members:
                z.writestr(n, data)

    def test_install_pins_the_branch_commit_and_records_it(self):
        commits, urls = [], []

        def gh_json(url):
            commits.append(url)
            if "/commits/" in url:
                return {"sha": "a" * 40}
            return {"default_branch": "main"}

        def fetch(url, dest, log):
            urls.append(url)
            self._zip(dest, [("repo-a" + "a" * 7 + "/yt_dlp_plugins/extractor/x.py", "x = 1")])

        ripper.plugins.gh_json, ripper.plugins.fetch = gh_json, fetch
        notes = []
        ripper.plugins.install_plugin("owner/repo", "main", notes.append)
        self.assertIn("%s/repos/owner/repo/commits/main" % ripper.paths.GITHUB_API, commits)
        self.assertEqual(urls, ["https://github.com/owner/repo/archive/%s.zip" % ("a" * 40)])
        with open(os.path.join(self.tmp, "owner.repo", "source.json"), encoding="utf-8") as f:
            src = json.load(f)
        self.assertEqual(src["commit"], "a" * 40)
        self.assertEqual(src["branch"], "main")
        self.assertEqual(len(src["zip_sha256"]), 64)

    def test_install_falls_back_to_the_branch_when_the_commit_lookup_fails(self):
        def gh_json(url):
            if "/commits/" in url:
                raise RuntimeError("rate limited")
            return {"default_branch": "main"}

        urls = []
        ripper.plugins.gh_json = gh_json

        def fetch(url, dest, log):
            urls.append(url)
            self._zip(dest, [("r/yt_dlp_plugins/a.py", "x = 1")])

        ripper.plugins.fetch = fetch
        notes = []
        ripper.plugins.install_plugin("owner/repo", None, notes.append)
        self.assertEqual(urls, ["https://github.com/owner/repo/archive/refs/heads/main.zip"])
        self.assertTrue(any("branch head" in n for n in notes))

    def test_extract_plugin_refuses_traversal_drive_letters_and_bombs(self):
        zpath = os.path.join(self.tmp, "p.zip")
        out = os.path.join(self.tmp, "out")
        self._zip(zpath, [("r/yt_dlp_plugins/../RP.py", "x"), ("r/yt_dlp_plugins/ok.py", "x")])
        with self.assertRaises(RuntimeError):
            ripper.plugins.extract_plugin(zpath, out)
        self.assertFalse(os.path.exists(os.path.join(out, "ok.py")))
        self._zip(zpath, [("r/yt_dlp_plugins/C:/RP.py", "x")])
        with self.assertRaises(RuntimeError):
            ripper.plugins.extract_plugin(zpath, out)
        self._zip(zpath, [("r/yt_dlp_plugins/ok.py", "A" * 16)])
        with self.assertRaises(RuntimeError):
            ripper.plugins.extract_plugin(zpath, out, max_total=8)

    def test_extract_plugin_installs_a_good_plugin(self):
        zpath = os.path.join(self.tmp, "p.zip")
        self._zip(zpath, [("repo-main/yt_dlp_plugins/extractor/x.py", "x = 1"),
                          ("repo-main/README.md", "readme")])
        out = os.path.join(self.tmp, "out")
        self.assertEqual(ripper.plugins.extract_plugin(zpath, out), 1)
        self.assertTrue(os.path.isfile(os.path.join(out, "yt_dlp_plugins", "extractor", "x.py")))
        self.assertFalse(os.path.exists(os.path.join(out, "README.md")))

    def test_install_prompt_names_the_owner_and_defaults_to_no(self):
        asks, started = [], []

        class FakeMB:
            @staticmethod
            def askyesno(*a, **k):
                asks.append((a, k))
                return False

            showinfo = staticmethod(lambda *a, **k: None)

        saved = ripper.gui.plugins.messagebox
        ripper.gui.plugins.messagebox = FakeMB  # the plugins mixin reads its own binding
        self.addCleanup(setattr, ripper.gui.plugins, "messagebox", saved)
        app = SimpleNamespace(running=False, p_status=None,
                              _bg=lambda fn, tag: started.append(1), log=lambda t: None)
        rr.App._plugin_install(app, "RP/repo", "main")
        self.assertEqual(len(asks), 1)
        msg, kwargs = asks[0][0], asks[0][1]
        self.assertIn("runs code written by RP", " ".join(str(x) for x in msg))
        self.assertIn("hasn't checked it", " ".join(str(x) for x in msg))
        self.assertEqual(kwargs.get("default"), "no")
        self.assertEqual(started, [])

    def test_bundled_plugins_show_as_built_in(self):
        bundled = os.path.join(self.tmp, "tackons2026")
        os.makedirs(os.path.join(bundled, "yt_dlp_plugins"), exist_ok=True)
        with open(os.path.join(bundled, "source.json"), "w", encoding="utf-8") as f:
            json.dump({"repo": "cookedagain/Royal-Ripper", "installed": "2026-12-09", "bundled": True}, f)
        other = os.path.join(self.tmp, "someone.else")
        os.makedirs(os.path.join(other, "yt_dlp_plugins"), exist_ok=True)
        with open(os.path.join(other, "source.json"), "w", encoding="utf-8") as f:
            json.dump({"repo": "someone/else", "installed": "2026-12-01"}, f)
        rows = {name: (repo, date) for name, repo, date in ripper.plugins.installed_plugins()}
        self.assertEqual(rows["tackons2026"], (ripper.paths.BUNDLED_PLUGIN_SOURCE, "2026-12-09"))
        self.assertEqual(rows["someone.else"], ("someone/else", "2026-12-01"))

    def test_bundled_plugins_are_never_offered_a_github_update(self):
        bundled = os.path.join(self.tmp, "tackons2026")
        os.makedirs(os.path.join(bundled, "yt_dlp_plugins"), exist_ok=True)
        with open(os.path.join(bundled, "source.json"), "w", encoding="utf-8") as f:
            json.dump({"repo": "cookedagain/Royal-Ripper", "bundled": True}, f)
        shown = []

        class FakeMB:
            showinfo = staticmethod(lambda *a, **k: shown.append(a))
            askyesno = staticmethod(lambda *a, **k: shown.append(("ask", a)))

        saved = ripper.gui.plugins.messagebox
        ripper.gui.plugins.messagebox = FakeMB  # the plugins mixin reads its own binding
        self.addCleanup(setattr, ripper.gui.plugins, "messagebox", saved)

        def gh_json(url):
            raise AssertionError("a bundled plugin must not be looked up on GitHub: " + url)

        ripper.plugins.gh_json = gh_json
        app = SimpleNamespace(_selected_installed=lambda: ("tackons2026", ripper.paths.BUNDLED_PLUGIN_SOURCE, "2026-12-09"))
        rr.App.plugin_update(app)
        self.assertEqual(len(shown), 1)
        msg = " ".join(str(x) for x in shown[0])
        self.assertIn("built in", msg)
        self.assertIn("updated when Royal Ripper", msg)

class UpdateChecksumTests(unittest.TestCase):
    """App updates refuse to install without a checksum; third-party tools only WARN."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="updchk-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # APP_UPDATE_DIR / fetch / checksum_from_sumfile are held by several modules
        # after the split - save and patch every holder, never rr's re-exports
        self.saved = []
        seen = set()
        for name in ("APP_UPDATE_DIR", "fetch", "checksum_from_sumfile"):
            for owner in _holders(name):
                if id(owner) in seen:
                    continue
                seen.add(id(owner))
                self.saved.append((owner, name, getattr(owner, name)))
        self.addCleanup(lambda: [setattr(o, a, v) for o, a, v in self.saved])
        for o, a, _v in self.saved:
            if a == "APP_UPDATE_DIR":
                setattr(o, a, self.tmp)

    @staticmethod
    def _zip(path, version="9.9.9"):
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("RoyalRipper/royalripper.py", 'VERSION = "%s"\n' % version)

    def test_update_without_a_checksum_refuses_to_install(self):
        def fetch(url, dest, log):
            self._zip(dest)

        ripper.update.fetch, ripper.update.checksum_from_sumfile = fetch, (lambda *a, **k: None)
        with self.assertRaises(RuntimeError) as cm:
            ripper.update.prepare_app_update({"zip": "https://example/RoyalRipper-9.9.9.zip", "version": "9.9.9"},
                                  lambda t: None)
        self.assertIn("has no checksum, so it wasn't installed", str(cm.exception))
        self.assertIn("Download it by hand", str(cm.exception))

    def test_a_beta_without_a_checksum_refuses_to_install_too(self):
        def fetch(url, dest, log):
            self._zip(dest)

        ripper.update.fetch, ripper.update.checksum_from_sumfile = fetch, (lambda *a, **k: None)
        with self.assertRaises(RuntimeError) as cm:
            ripper.update.prepare_app_update({"zip": "https://example/RoyalRipper-v9.9.9.zip", "version": "9.9.9",
                                   "prerelease": True}, lambda t: None)
        self.assertIn("has no checksum, so it wasn't installed", str(cm.exception))

    def test_update_with_a_good_checksum_installs(self):
        def fetch(url, dest, log):
            self._zip(dest)

        ripper.update.fetch = fetch
        ripper.update.checksum_from_sumfile = lambda *a, **k: hashlib.sha256(
            open(os.path.join(self.tmp, "release.zip"), "rb").read()).hexdigest()
        notes = []
        script = ripper.update.prepare_app_update({"zip": "https://example/RoyalRipper-9.9.9.zip", "version": "9.9.9"},
                                       notes.append)
        self.assertTrue(os.path.isfile(script))
        self.assertTrue(any("SHA-256 verified" in n for n in notes))

    def test_verify_download_warns_when_no_checksum_is_published(self):
        ripper.tools.checksum_from_sumfile = lambda *a, **k: None
        path = os.path.join(self.tmp, "tool.exe")
        with open(path, "wb") as f:
            f.write(b"tool")
        notes = []
        ripper.tools.verify_download(path, "https://example/SHA2-256SUMS", "tool.exe", notes.append, "yt-dlp")
        self.assertTrue(any("WARNING" in n and "no checksum file" in n for n in notes))

    def test_verify_download_fails_on_a_mismatch(self):
        ripper.tools.checksum_from_sumfile = lambda *a, **k: "f" * 64
        path = os.path.join(self.tmp, "tool.exe")
        with open(path, "wb") as f:
            f.write(b"tool")
        with self.assertRaises(RuntimeError):
            ripper.tools.verify_download(path, "https://example/SHA2-256SUMS", "tool.exe", lambda t: None, "yt-dlp")

class BetaUpdateTests(unittest.TestCase):
    """'Get beta updates' on offers GitHub pre-releases (highest wins, a stable beats an
    equal-version prerelease), off offers only stable releases, drafts never count.
    All mocked - nothing here touches the network."""

    def setUp(self):
        self.saved = (ripper.update.gh_json, ripper.update.load_settings)
        self.addCleanup(setattr, ripper.update, "gh_json", self.saved[0])
        self.addCleanup(setattr, ripper.update, "load_settings", self.saved[1])
        self.urls = []
        self.settings = {}
        self.releases = []  # what /releases?per_page=20 returns (a list)
        self.latest = {}    # what /releases/latest returns (an object)
        ripper.update.gh_json = self._gh
        ripper.update.load_settings = lambda: dict(self.settings)

    def _gh(self, url):
        self.urls.append(url)
        return self.releases if "per_page" in url else self.latest

    @staticmethod
    def _rel(tag, prerelease=False, draft=False):
        name = "RoyalRipper-%s.zip" % tag
        return {"tag_name": tag, "prerelease": prerelease, "draft": draft,
                "html_url": "https://github.com/cookedagain/Royal-Ripper/releases/tag/" + tag,
                "assets": [{"name": name, "browser_download_url": "https://example/" + name}],
                "body": "notes for %s" % tag}

    def test_off_ignores_a_newer_prerelease(self):
        self.settings = {"beta_updates": False}
        self.latest = self._rel("v1.4.0", prerelease=True)
        self.assertIsNone(ripper.update.check_app_update())
        self.assertEqual(self.urls, [ripper.paths.GITHUB_API + "/repos/" + ripper.update.APP_REPO + "/releases/latest"])

    def test_on_offers_a_newer_prerelease(self):
        self.settings = {"beta_updates": True}
        self.releases = [self._rel("v1.3.2"), self._rel("v1.5.0", prerelease=True)]
        info = ripper.update.check_app_update()
        self.assertEqual(info["version"], "1.5.0")
        self.assertTrue(info["prerelease"])
        self.assertEqual(info["zip"], "https://example/RoyalRipper-v1.5.0.zip")
        self.assertIn("/releases?per_page=20", self.urls[0])
        self.assertEqual(info["notes"], "notes for v1.5.0")

    def test_on_prefers_a_newer_stable_over_the_prerelease(self):
        self.settings = {"beta_updates": True}
        self.releases = [self._rel("v1.5.0", prerelease=True), self._rel("v1.5.1")]
        info = ripper.update.check_app_update()
        self.assertEqual(info["version"], "1.5.1")
        self.assertFalse(info["prerelease"])

    def test_drafts_are_never_offered(self):
        self.settings = {"beta_updates": True}
        self.releases = [self._rel("v1.9.9", draft=True), self._rel("v1.5.0", prerelease=True)]
        self.assertEqual(ripper.update.check_app_update()["version"], "1.5.0")
        self.settings = {"beta_updates": False}
        self.latest = self._rel("v1.9.9", draft=True)
        self.assertIsNone(ripper.update.check_app_update())

class LauncherPinTests(unittest.TestCase):
    """RoyalRipper.bat pins exactly which Python artifacts it will run, and refuses others."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(BASE, "RoyalRipper.bat"), encoding="utf-8") as f:
            cls.text = f.read()

    def test_the_installer_hash_is_a_full_sha256(self):
        m = re.search(r'^set "PYTHON_INSTALLER_SHA256=([0-9a-f]{64})"', self.text, re.M)
        self.assertTrue(m, "PYTHON_INSTALLER_SHA256 must be pinned as 64 hex chars")
        self.assertNotIn("PLACEHOLDER", self.text)

    def test_the_installer_is_hash_checked_before_it_runs(self):
        self.assertIn("Get-FileHash ($env:TEMP+'\\python-setup.exe') -Algorithm SHA256", self.text)
        self.assertIn("$g -ne $env:PYTHON_INSTALLER_SHA256", self.text)
        # a mismatched installer is deleted, not executed
        self.assertRegex(self.text, r"if errorlevel 1 \(\r?\n  del \"%TEMP%\\python-setup\.exe\"")

    def test_the_installer_url_comes_from_the_pin(self):
        self.assertIn("set \"PYTHON_INSTALLER_URL=https://www.python.org/ftp/python/", self.text)
        self.assertNotIn("Invoke-WebRequest -Uri 'https://www.python.org", self.text)

    def test_the_portable_python_release_is_pinned_not_latest(self):
        self.assertRegex(self.text, r'(?m)^set "PYBS_TAG=\d{8}"')
        self.assertNotIn("releases/latest", self.text)
        self.assertIn("releases/tags/' + $env:PYBS_TAG", self.text)
        self.assertIn("releases/download/'+$env:PYBS_TAG+'/SHA256SUMS", self.text)

    def test_the_pinned_downloads_come_from_https(self):
        self.assertIn("https://www.python.org/ftp/python/", self.text)
        self.assertIn("https://api.github.com/repos/astral-sh/python-build-standalone", self.text)


class _FakeVar:
    def __init__(self, value=""):
        self.value = value
    def get(self):
        return self.value
    def set(self, v):
        self.value = v


class _FakeTree:
    def __init__(self):
        self.rows = []
    def get_children(self, _p=""):
        return []
    def delete(self, *a):
        self.rows = []
    def insert(self, _p, _i, values):
        self.rows.append(values)
    def selection(self):
        return []


class PluginStartupQuietTests(unittest.TestCase):
    """Startup and the scheduled check must never show a plugin dialog or install
    anything (the popups bug walked the installed plugins and asked Yes/No): with a
    bundled plugin AND an outdated store plugin in the folder, building the plugin
    view and running the scheduled check stay completely silent."""
    def setUp(self):
        import ripper.gui.updates  # noqa: F401 - make sure its by-value bindings are loaded
        self.tmp = tempfile.mkdtemp(prefix="quiet-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        saved = []
        seen = set()
        for name in ("PLUGIN_DIR", "LAST_APP_CHECK_FILE", "install_plugin"):
            for owner in _holders(name):
                if id(owner) in seen:
                    continue
                seen.add(id(owner))
                saved.append((owner, name, getattr(owner, name)))
        self.addCleanup(lambda: [setattr(o, a, v) for o, a, v in saved])
        for o, a, _v in saved:
            if a == "PLUGIN_DIR":
                setattr(o, a, self.tmp)
            elif a == "LAST_APP_CHECK_FILE":  # a fresh stamp: the check reschedules silently
                setattr(o, a, os.path.join(self.tmp, ".last-app-check"))
        with open(os.path.join(self.tmp, ".last-app-check"), "w", encoding="utf-8") as f:
            f.write(str(time.time()))  # stamp_age reads an epoch float from the file
        bundled = os.path.join(self.tmp, "tackons2026")
        os.makedirs(os.path.join(bundled, "yt_dlp_plugins"), exist_ok=True)
        with open(os.path.join(bundled, "source.json"), "w", encoding="utf-8") as f:
            json.dump({"repo": "cookedagain/Royal-Ripper", "installed": "2026-12-09", "bundled": True}, f)
        store = os.path.join(self.tmp, "someone.else")
        os.makedirs(os.path.join(store, "yt_dlp_plugins"), exist_ok=True)
        with open(os.path.join(store, "source.json"), "w", encoding="utf-8") as f:
            json.dump({"repo": "someone/else", "installed": "2026-12-01",
                       "commit": "b" * 40, "branch": "main"}, f)
        self.dialogs, self.installs = [], []
        mb = type("FakeMB", (), {n: staticmethod((lambda __n=n: lambda *a, **k: self.dialogs.append(__n)
                                                  or (True if "ask" in __n else "ok"))(n))
                                 for n in ("showinfo", "showwarning", "showerror", "askyesno")})
        self.saved_mb = ripper.gui.plugins.messagebox
        ripper.gui.plugins.messagebox = mb
        self.addCleanup(setattr, ripper.gui.plugins, "messagebox", self.saved_mb)
        for o, a, _v in saved:
            if a == "install_plugin":
                o.install_plugin = lambda full, branch, log: self.installs.append(full)

    def _app(self):
        return SimpleNamespace(running=False, catalog=[], catalog_loading=False,
                               log=lambda t: None, p_status=_FakeVar(), p_term=_FakeVar(),
                               p_tree=_FakeTree(), p_inst=_FakeTree(), plugin_rows={},
                               v={"app_updates": _FakeVar(True)},
                               _sort_state={},  # nothing sorted: the fills' re-sort is a no-op
                               _resort=lambda name: None,
                               _auto_app_check=lambda force=False: None,
                               root=SimpleNamespace(after=lambda *a, **k: None))

    def test_building_the_plugins_view_shows_both_and_stays_silent(self):
        app = self._app()
        rr.App.refresh_installed(app)
        rr.App._show_catalog(app)
        self.assertEqual(sorted(r[0] for r in app.p_inst.rows), ["someone.else", "tackons2026"])
        self.assertEqual(self.dialogs, [])   # no dialog of any kind
        self.assertEqual(self.installs, [])  # nothing installed without a click

    def test_the_scheduled_check_is_silent_too(self):
        app = self._app()
        rr.App.refresh_installed(app)
        rr.App._auto_app_check(app)  # stamp is fresh -> just reschedules
        self.assertEqual(self.dialogs, [])
        self.assertEqual(self.installs, [])


class PruneStaleModulesTests(unittest.TestCase):
    """ripper/MANIFEST.txt names every module this version ships: on startup the app
    deletes ripper/*.py an older layout left behind (and its __pycache__ entry),
    and nothing outside ripper/ is touched."""
    def _tree(self):
        root = tempfile.mkdtemp(prefix="prune-")
        self.addCleanup(shutil.rmtree, root, True)
        pkg = os.path.join(root, "ripper")
        os.makedirs(os.path.join(pkg, "gui"))
        with open(os.path.join(pkg, "MANIFEST.txt"), "w", encoding="utf-8") as f:
            f.write("# comment line stays a comment\nMANIFEST.txt\n__init__.py\npaths.py\ngui/window.py\n")
        for rel in ("__init__.py", "paths.py", "gui/window.py", "old_module.py"):
            with open(os.path.join(pkg, rel.replace("/", os.sep)), "w", encoding="utf-8") as f:
                f.write("# module\n")
        cache = os.path.join(pkg, "__pycache__")
        os.makedirs(cache)
        for name in ("paths.cpython-312.pyc", "old_module.cpython-312.pyc"):
            with open(os.path.join(cache, name), "w", encoding="utf-8") as f:
                f.write("x")
        with open(os.path.join(root, "settings.json"), "w", encoding="utf-8") as f:
            f.write("{}")  # outside ripper/: must survive
        return root, pkg, cache

    def _prune(self, pkg):
        saved = ripper.update.__file__
        ripper.update.__file__ = os.path.join(pkg, "update.py")
        self.addCleanup(setattr, ripper.update, "__file__", saved)
        return ripper.update.prune_stale_modules(lambda t: None)

    def test_stale_module_and_its_pycache_entry_go_the_shipped_stay(self):
        root, pkg, cache = self._tree()
        removed = self._prune(pkg)
        self.assertEqual(sorted(removed), ["__pycache__/old_module.cpython-312.pyc", "old_module.py"])
        self.assertFalse(os.path.exists(os.path.join(pkg, "old_module.py")))
        self.assertFalse(os.path.exists(os.path.join(cache, "old_module.cpython-312.pyc")))
        # shipped modules and their pycache stay; MANIFEST.txt stays
        self.assertTrue(os.path.isfile(os.path.join(pkg, "paths.py")))
        self.assertTrue(os.path.isfile(os.path.join(cache, "paths.cpython-312.pyc")))
        self.assertTrue(os.path.isfile(os.path.join(pkg, "MANIFEST.txt")))
        self.assertTrue(os.path.isfile(os.path.join(pkg, "gui", "window.py")))
        # nothing outside ripper/ was touched
        self.assertTrue(os.path.isfile(os.path.join(root, "settings.json")))

    def test_no_manifest_means_prune_nothing(self):
        root, pkg, cache = self._tree()
        os.remove(os.path.join(pkg, "MANIFEST.txt"))
        self.assertEqual(self._prune(pkg), [])
        self.assertTrue(os.path.isfile(os.path.join(pkg, "old_module.py")))
        self.assertTrue(os.path.isfile(os.path.join(root, "settings.json")))

    def test_an_empty_pycache_dir_is_tidyed_away(self):
        root, pkg, cache = self._tree()
        os.remove(os.path.join(cache, "paths.cpython-312.pyc"))
        self._prune(pkg)
        self.assertFalse(os.path.isdir(cache))  # empty after the stale entry went


class RollbackListTests(unittest.TestCase):
    """Phase 5: the release list for Tools > Install a different version ...:
    stable releases only, newest first, the running version marked, and the
    v1.4.0 floor (older releases greyed 'too old to roll back to')."""

    @staticmethod
    def _rel(tag, prerelease=False, draft=False, zip_name=None):
        name = zip_name or "RoyalRipper-%s.zip" % tag
        return {"tag_name": tag, "prerelease": prerelease, "draft": draft,
                "html_url": "https://github.com/cookedagain/Royal-Ripper/releases/tag/" + tag,
                "assets": [{"name": name, "browser_download_url": "https://example/" + name}],
                "body": "notes for %s" % tag}

    def test_the_floor_is_1_4_0(self):
        self.assertEqual(ripper.update.ROLLBACK_FLOOR, (1, 4, 0))
        out = ripper.update.rollback_releases(
            [self._rel("v1.4.0"), self._rel("v1.3.2")], current="1.4.2")
        by = {r["version"]: r for r in out}
        self.assertTrue(by["1.4.0"]["selectable"])
        self.assertFalse(by["1.4.0"]["too_old"])
        self.assertTrue(by["1.3.2"]["too_old"])
        self.assertFalse(by["1.3.2"]["selectable"])
        self.assertEqual(by["1.3.2"]["why"], "too old to roll back to")

    def test_stable_only_newest_first_with_current_marked(self):
        rels = [self._rel("v1.4.3"), self._rel("v1.4.4", prerelease=True),
                self._rel("v1.4.5", draft=True), self._rel("v1.4.2"),
                self._rel("v1.4.0"), self._rel("v1.3.2")]
        out = ripper.update.rollback_releases(rels, current="1.4.2")
        self.assertEqual([r["version"] for r in out], ["1.4.3", "1.4.2", "1.4.0", "1.3.2"])
        by = {r["version"]: r for r in out}
        self.assertTrue(by["1.4.2"]["current"])
        self.assertFalse(by["1.4.2"]["selectable"])
        self.assertEqual(by["1.4.2"]["why"], "this one")
        self.assertTrue(by["1.4.3"]["selectable"])
        self.assertEqual(by["1.4.3"]["why"], "")
        self.assertEqual(by["1.4.3"]["zip"], "https://example/RoyalRipper-v1.4.3.zip")

    def test_a_release_with_no_zip_is_not_selectable(self):
        rel = self._rel("v1.4.3")
        rel["assets"] = []
        out = ripper.update.rollback_releases([rel], current="1.4.2")
        self.assertFalse(out[0]["selectable"])
        self.assertTrue(out[0]["why"])

    def test_no_list_asks_github_for_the_releases_and_reads_it(self):
        saved_gh = ripper.update.gh_json
        self.addCleanup(setattr, ripper.update, "gh_json", saved_gh)
        urls = []

        def fake_gh(url):
            urls.append(url)
            return [self._rel("v1.4.3"), self._rel("v1.4.4", prerelease=True),
                    self._rel("v1.4.2"), self._rel("v1.3.2")]
        ripper.update.gh_json = fake_gh
        out = ripper.update.rollback_releases(current="1.4.2")
        self.assertEqual([r["version"] for r in out], ["1.4.3", "1.4.2", "1.3.2"])
        self.assertTrue(urls and urls[0].endswith("/releases?per_page=100"))


class RollbackPrepareTests(unittest.TestCase):
    """Phase 5: staging a rollback reuses prepare_app_update, verifies the hash,
    refuses on mismatch or missing sumfile, backs up settings before staging and
    leaves a rollback marker naming the chosen target."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rr-rollback-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.upd = os.path.join(self.tmp, "bin", ".app-update")
        self.pending = os.path.join(self.tmp, "bin", ".update-pending.json")
        self.settings = os.path.join(self.tmp, "settings.json")
        for attr, val in (("APP_UPDATE_DIR", self.upd), ("PENDING_UPDATE_FILE", self.pending),
                          ("SETTINGS_FILE", self.settings)):
            p = mock.patch.object(ripper.update, attr, val)
            p.start()
            self.addCleanup(p.stop)
        self.calls = []
        self.good_checksum = None
        self._patch("fetch", self._fetch)
        self._patch("checksum_from_sumfile", self._checksum)

    def _patch(self, name, value):
        p = mock.patch.object(ripper.update, name, value)
        p.start()
        self.addCleanup(p.stop)

    def _release_bytes(self, version="1.4.0"):
        path = os.path.join(self.tmp, "src-%s.zip" % version)
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("RoyalRipper/royalripper.py", 'VERSION = "%s"\n' % version)
            z.writestr("RoyalRipper/ripper/paths.py", 'VERSION = "%s"\n' % version)
        with open(path, "rb") as f:
            return f.read()

    def _fetch(self, url, dest, log):
        self.calls.append(("fetch", url))
        with open(dest, "wb") as f:
            f.write(self._release_bytes(self._zip_version))

    _zip_version = "1.4.0"

    def _checksum(self, sum_url, asset_name):
        if self.good_checksum is None:
            with open(os.path.join(self.upd, "release.zip"), "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()
        return self.good_checksum

    def _write_settings(self, obj):
        with open(self.settings, "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def test_a_rollback_stages_the_older_release_backs_up_settings_and_marks_the_target(self):
        original = {"template": "Show / Season folders", "quality": "720p"}
        self._write_settings(original)
        notes = []
        script = ripper.update.prepare_app_update(
            {"zip": "https://example/RoyalRipper-v1.4.0.zip", "version": "1.4.0"},
            notes.append, rollback=True)
        self.assertTrue(os.path.isfile(script))
        backup = self.settings + ".pre-rollback"
        with open(backup, encoding="utf-8") as f:
            self.assertEqual(json.load(f), original)
        with open(backup + ".version", encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), ripper.paths.VERSION)
        marker = os.path.join(self.upd, ripper.update.ROLLBACK_MARKER_NAME)
        with open(marker, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"version": "1.4.0", "from": ripper.paths.VERSION})
        with open(self.pending, encoding="utf-8") as f:
            pend = json.load(f)
        self.assertEqual(pend["version"], "1.4.0")
        self.assertTrue(pend.get("rollback"))
        self.assertTrue(any("SHA-256 verified" in n for n in notes))

    def test_a_hash_mismatch_refuses_with_plain_words_and_writes_no_backup(self):
        original = {"template": "Show / Season folders"}
        self._write_settings(original)
        self.good_checksum = "f" * 64
        with self.assertRaises(RuntimeError) as cm:
            ripper.update.prepare_app_update(
                {"zip": "https://example/RoyalRipper-v1.4.0.zip", "version": "1.4.0"},
                lambda t: None, rollback=True)
        self.assertIn("doesn't match the published checksum", str(cm.exception))
        self.assertFalse(os.path.exists(self.settings + ".pre-rollback"))
        self.assertFalse(os.path.exists(os.path.join(self.upd, "install-update.bat")))
        self.assertFalse(os.path.exists(self.pending))

    def test_a_release_without_a_checksum_refuses_with_plain_words(self):
        self._write_settings({"template": "Title"})
        self.good_checksum = ""  # checksum_from_sumfile returns falsy -> no sumfile
        with self.assertRaises(RuntimeError) as cm:
            ripper.update.prepare_app_update(
                {"zip": "https://example/RoyalRipper-v1.4.0.zip", "version": "1.4.0"},
                lambda t: None, rollback=True)
        self.assertIn("has no checksum, so it wasn't installed", str(cm.exception))
        self.assertFalse(os.path.exists(self.settings + ".pre-rollback"))

    def test_the_running_version_cannot_be_reinstalled(self):
        with self.assertRaises(RuntimeError) as cm:
            ripper.update.prepare_app_update(
                {"zip": "https://example/RoyalRipper-v%s.zip" % ripper.paths.VERSION,
                 "version": ripper.paths.VERSION}, lambda t: None, rollback=True)
        self.assertIn("already", str(cm.exception))
        self.assertEqual(self.calls, [])  # refused before any download

    def test_below_the_floor_is_refused_before_downloading(self):
        with self.assertRaises(RuntimeError) as cm:
            ripper.update.prepare_app_update(
                {"zip": "https://example/RoyalRipper-v1.3.2.zip", "version": "1.3.2"},
                lambda t: None, rollback=True)
        self.assertIn("too old to roll back to", str(cm.exception))
        self.assertEqual(self.calls, [])

    def test_an_older_zip_is_still_refused_for_a_normal_update(self):
        self._zip_version = "1.4.0"
        with self.assertRaises(RuntimeError) as cm:
            ripper.update.prepare_app_update(
                {"zip": "https://example/RoyalRipper-v1.4.0.zip", "version": "1.4.0"},
                lambda t: None)
        self.assertIn("isn't newer than this version", str(cm.exception))


class RollbackRestoreTests(unittest.TestCase):
    """Phase 5: the next forward update after a rollback brings back the settings
    the older version dropped or reset - and only then."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rr-restore-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.settings = os.path.join(self.tmp, "settings.json")
        self.backup = self.settings + ".pre-rollback"
        p = mock.patch.object(ripper.update, "SETTINGS_FILE", self.settings)
        p.start()
        self.addCleanup(p.stop)

    def _write(self, path, obj):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def _read(self, path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def _version(self, text):
        with open(self.backup + ".version", "w", encoding="utf-8") as f:
            f.write(text)

    def test_1_4_3_naming_comes_back_after_rollback_to_1_4_0_and_update_to_1_4_3(self):
        # what 1.4.3 saved before the roll-back (copied aside as the backup)
        self._write(self.backup, {"template": "Show / Season folders", "quality": "720p",
                                  "size_estimates": False, "clipboard_offer": True,
                                  "outdir": self.tmp})
        self._version("1.4.3")
        # what 1.4.0 left after running: naming reset to its default, newer keys dropped
        self._write(self.settings, {"template": "Title", "quality": "720p", "outdir": self.tmp})
        lines = []
        did = ripper.update.restore_rollback_settings(lines.append, current="1.4.3")
        self.assertTrue(did)
        got = self._read(self.settings)
        self.assertEqual(got["template"], "Show / Season folders")
        self.assertIs(got["size_estimates"], False)
        self.assertIs(got["clipboard_offer"], True)
        self.assertEqual(got["quality"], "720p")
        self.assertEqual(got["outdir"], self.tmp)
        self.assertEqual(len(lines), 1)  # one plain line
        self.assertIn("settings", lines[0].lower())
        self.assertFalse(os.path.exists(self.backup))
        self.assertTrue(os.path.isfile(self.backup + ".restored"))
        self.assertEqual(self._read(self.backup + ".restored")["template"],
                         "Show / Season folders")
        # the next start has nothing left to do and says nothing
        more = []
        self.assertFalse(ripper.update.restore_rollback_settings(more.append, current="1.4.3"))
        self.assertEqual(more, [])

    def test_a_setting_changed_by_hand_on_the_older_version_is_kept(self):
        self._write(self.backup, {"template": "Show / Season folders", "quality": "720p",
                                  "outdir": self.tmp})
        self._version("1.4.3")
        self._write(self.settings, {"template": "Title", "quality": "480p", "outdir": self.tmp})
        ripper.update.restore_rollback_settings(lambda t: None, current="1.4.3")
        got = self._read(self.settings)
        self.assertEqual(got["template"], "Show / Season folders")  # reset -> restored
        self.assertEqual(got["quality"], "480p")                    # chosen by hand -> kept

    def test_a_backup_from_an_older_version_than_this_one_is_left_alone(self):
        self._write(self.backup, {"template": "Show / Season folders"})
        self._version("1.4.1")
        before = {"template": "Title"}
        self._write(self.settings, before)
        lines = []
        self.assertFalse(ripper.update.restore_rollback_settings(lines.append, current="1.4.3"))
        self.assertEqual(self._read(self.settings), before)
        self.assertTrue(os.path.isfile(self.backup))
        self.assertEqual(lines, [])

    def test_no_backup_means_nothing_happens(self):
        self._write(self.settings, {"template": "Title"})
        self.assertFalse(ripper.update.restore_rollback_settings(lambda t: None, current="1.4.3"))

    def test_the_app_restores_before_loading_settings(self):
        import inspect
        src = inspect.getsource(rr.App.__init__)
        self.assertIn("restore_rollback_settings", src)
        self.assertLess(src.index("restore_rollback_settings"), src.index("load_settings("))
        head = inspect.getsource(ripper.update.headless_update)
        self.assertLess(head.index("restore_rollback_settings"), head.index("load_settings("))


class RollbackDialogTests(unittest.TestCase):
    """Phase 5: Tools > 'Install a different version ...' is wired, refuses while
    downloads/recordings are running with plain words, and reuses the update path."""

    def test_tools_offers_install_a_different_version(self):
        import inspect
        src = inspect.getsource(rr.App._build)
        self.assertIn('label="Install a different version ..."', src)
        self.assertIn("command=self.rollback_dialog", src)
        import ripper.gui.updates as upd_mod
        mixin = inspect.getsource(upd_mod.UpdatesMixin)
        self.assertIn("def rollback_dialog", mixin)
        self.assertIn("rollback=rollback", inspect.getsource(upd_mod.UpdatesMixin._install_app_update))
        self.assertIn("rollback=True", inspect.getsource(upd_mod.UpdatesMixin._show_rollback_dialog))

    def test_rollback_refuses_while_work_is_running_with_plain_words(self):
        import ripper.gui.updates as upd_mod
        shown = []
        saved = upd_mod.messagebox
        upd_mod.messagebox = SimpleNamespace(showinfo=lambda *a, **k: shown.append(a),
                                             showerror=lambda *a, **k: None,
                                             showwarning=lambda *a, **k: None)
        self.addCleanup(setattr, upd_mod, "messagebox", saved)
        fake = SimpleNamespace(running=True, live_procs={}, busy_tools=False, log=lambda t: None)
        upd_mod.UpdatesMixin.rollback_dialog(fake)
        self.assertTrue(shown)
        self.assertIn("Wait for downloads, recordings and tool updates to finish first.",
                      shown[0][1])
        fake2 = SimpleNamespace(running=False, live_procs={"live": 1}, busy_tools=False,
                                log=lambda t: None)
        upd_mod.UpdatesMixin.rollback_dialog(fake2)
        self.assertEqual(len(shown), 2)

    def test_the_dialog_plain_words_say_what_happens(self):
        import inspect
        import ripper.gui.updates as upd_mod
        src = (inspect.getsource(upd_mod.UpdatesMixin.rollback_dialog)
               + inspect.getsource(upd_mod.UpdatesMixin._show_rollback_dialog))
        self.assertIn("settings, queue, history and downloads are kept", src)
        self.assertIn("settings.json.pre-rollback", src)
        self.assertIn("offer the newer one again", src)


class PredecessorNameTests(unittest.TestCase):
    """Phase 5a: the blunt find/replace that renamed TasRip to 'the Rip Pack'
    inside code broke old-install migration and TasRip release asset matching."""

    CODE_FILES = ("ripper/jobs.py", "ripper/sites.py", "ripper/tools.py", "ripper/paths.py",
                  "ripper/update.py", "ripper/gui/dialogs.py", "ripper/gui/queue.py",
                  "royalripper.py")

    def test_old_names_are_the_real_predecessors(self):
        self.assertEqual(ripper.update.OLD_NAMES, ("TasRip", "MediaRipper"))

    def test_asset_matches_royalripper_and_tasrip_but_not_the_broken_name(self):
        pat = ripper.update.APP_ASSET
        self.assertTrue(re.match(pat, "TasRip-v1.3.0.zip", re.I))
        self.assertTrue(re.match(pat, "RoyalRipper-v1.4.2.zip", re.I))
        self.assertIsNone(re.match(pat, "the Rip Pack-v1.3.zip", re.I))
        self.assertIsNone(re.match(pat, "RoyalRipper-v1.4.2.zip.exe", re.I))

    def _tmp_root(self):
        tmp = tempfile.mkdtemp(prefix="rr-5a-")
        self.addCleanup(shutil.rmtree, tmp, True)
        base = os.path.join(tmp, "Royal-Ripper")
        os.makedirs(base)
        for attr, val in (("BASE_DIR", base),
                          ("SETTINGS_FILE", os.path.join(base, "settings.json")),
                          ("BIN_DIR", os.path.join(base, "bin"))):
            p = mock.patch.object(ripper.update, attr, val)
            p.start()
            self.addCleanup(p.stop)
        return tmp, base

    def test_migrate_finds_a_sibling_tasrip_folder(self):
        tmp, base = self._tmp_root()
        old = os.path.join(tmp, "TasRip 1.3.0")
        os.makedirs(old)
        with open(os.path.join(old, "settings.json"), "w", encoding="utf-8") as f:
            json.dump({"template": "Show / Season folders"}, f)
        with open(os.path.join(old, "archive.txt"), "w", encoding="utf-8") as f:
            f.write("abc\n")
        notes = []
        copied = ripper.update.migrate_old_install(notes.append)
        self.assertIn("settings.json", copied)
        self.assertIn("archive.txt", copied)
        with open(os.path.join(base, "settings.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["template"], "Show / Season folders")
        self.assertTrue(any("TasRip" in n for n in notes), notes)

    def test_a_folder_with_the_broken_name_is_not_an_old_install(self):
        tmp, base = self._tmp_root()
        old = os.path.join(tmp, "the Rip Pack 1.3.0")
        os.makedirs(old)
        with open(os.path.join(old, "settings.json"), "w", encoding="utf-8") as f:
            json.dump({"template": "Title"}, f)
        self.assertEqual(ripper.update.migrate_old_install(lambda t: None), [])
        self.assertFalse(os.path.exists(os.path.join(base, "settings.json")))

    def test_the_real_name_is_back_in_code_docstrings_and_comments(self):
        hits = []
        for rel in self.CODE_FILES:
            with open(os.path.join(BASE, rel), encoding="utf-8") as f:
                text = f.read()
            if "the Rip Pack" in text:
                hits.append(rel)
        self.assertEqual(hits, [])
        for rel in self.CODE_FILES:
            with open(os.path.join(BASE, rel), encoding="utf-8") as f:
                self.assertNotIn("the the ", f.read(), rel)

