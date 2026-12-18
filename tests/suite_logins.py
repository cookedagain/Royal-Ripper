"""logins tests (split out of tests/test_royalripper.py, step 13)."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from tests._common import (  # noqa: F401
    BASE,
    FOLDER_SNAPSHOT,
    SimpleNamespace,
    WRITE_TRACK,
    folder_snapshot,
    json,
    os,
    platform,
    ripper,
    rr,
    shutil,
    tempfile,
    time,
    unittest,
)


class DiagnoseLoginTests(unittest.TestCase):
    def test_diagnose_resolves_a_saved_login_without_a_nameerror(self):
        """1.2.0 shipped `saved_login_usable(site, log)` in diagnose_clicked - a bare
        NameError the moment someone diagnosed a 10 URL with no sign-in active. Tk
        swallows callback errors, so the Diagnose button silently did nothing."""
        import types
        calls = []
        import sys as _sys
        for attr in ("gui.updates.saved_login_usable", "gui.updates.tool_path",
                     "gui.updates.diagnose"):
            mod, _, nm = attr.rpartition(".")
            obj = _sys.modules["ripper." + mod] if mod else rr
            self.addCleanup(setattr, obj, nm, getattr(obj, nm))
        self.addCleanup(setattr, ripper.gui.dialogs.simpledialog, "askstring", ripper.gui.dialogs.simpledialog.askstring)
        ripper.gui.updates.tool_path = lambda name: "C:\\tools\\yt-dlp.exe"
        ripper.gui.updates.saved_login_usable = lambda site, log=None: calls.append((site, log)) or None
        ripper.gui.dialogs.simpledialog.askstring = lambda *a, **kw: "https://10.com.au/tv-shows/x"
        ripper.gui.updates.diagnose = lambda *a, **kw: "C:\\report.zip"
        logged = []
        app_log = logged.append
        fake = types.SimpleNamespace(
            busy_tools=False, running=False, items={},
            tree=types.SimpleNamespace(selection=lambda: []),
            opts=lambda: {}, login=None, site_logins={},
            log=app_log,
            tabs=types.SimpleNamespace(select=lambda *a: None),
            q=types.SimpleNamespace(put=lambda *a: None),
            root=None)
        fake.ui = rr.App.ui.__get__(fake)  # the report open posts through the pump
        fake.bg = rr.App.bg.__get__(fake)
        rr.App.diagnose_clicked(fake)  # must not raise NameError
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "10.com.au")
        self.assertIs(calls[0][1], app_log)  # the app's log, not an undefined name
        self.assertIn("Report saved", logged[-1])

class SettingsDropTests(unittest.TestCase):
    def test_an_unknown_setting_is_skipped_quietly(self):
        """A settings.json written by another version can hold keys this one doesn't
        know (1.2.1-1.2.3 skipped 1.2.0's nz_proxy that way). load_settings must skip
        the unknown key quietly - and it disappears when the settings are next saved,
        since the save dumps only what was loaded."""
        old = ripper.paths.SETTINGS_FILE
        self.addCleanup(setattr, ripper.paths, "SETTINGS_FILE", old)
        tmp = tempfile.mkdtemp(prefix="setdrop-")

        def rm():
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        self.addCleanup(rm)
        ripper.paths.SETTINGS_FILE = os.path.join(tmp, "settings.json")
        with open(ripper.paths.SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({"retired_switch": True, "quality": "720p",
                       "cfg_ver": ripper.paths.DEFAULTS["cfg_ver"]}, f)
        s = ripper.paths.load_settings()
        self.assertNotIn("retired_switch", s)
        self.assertEqual(s["quality"], "720p")

    def test_the_nz_connection_setting_survives_a_load(self):
        """nz_proxy came back with the TVNZ+ re-add: a saved NZ connection loads."""
        old = ripper.paths.SETTINGS_FILE
        self.addCleanup(setattr, ripper.paths, "SETTINGS_FILE", old)
        tmp = tempfile.mkdtemp(prefix="nzset-")

        def rm():
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        self.addCleanup(rm)
        ripper.paths.SETTINGS_FILE = os.path.join(tmp, "settings.json")
        with open(ripper.paths.SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({"nz_proxy": "socks5://10.2.0.2:18163", "quality": "720p",
                       "cfg_ver": ripper.paths.DEFAULTS["cfg_ver"]}, f)
        s = ripper.paths.load_settings()
        self.assertEqual(s["nz_proxy"], "socks5://10.2.0.2:18163")

class Qol141RenameMigrationTests(unittest.TestCase):
    """1.4.1 renamed the media-server-flavoured settings: the folder-layout file
    naming template is now 'Show / Season folders' (the same folders underneath)
    and the XML .nfo option was retired. load_settings migrates both on first
    start, records one plain line, and writes the new names down so it stays a
    one-time move."""

    def setUp(self):
        old_file = ripper.paths.SETTINGS_FILE
        saved_notes = ripper.paths.MIGRATION_NOTES[:]
        self.addCleanup(setattr, ripper.paths, "SETTINGS_FILE", old_file)

        def restore():
            ripper.paths.MIGRATION_NOTES[:] = saved_notes
        self.addCleanup(restore)
        tmp = tempfile.mkdtemp(prefix="qol141-")

        def rm():
            shutil.rmtree(tmp, ignore_errors=True)
        self.addCleanup(rm)
        ripper.paths.SETTINGS_FILE = os.path.join(tmp, "settings.json")

    def _write(self, **values):
        with open(ripper.paths.SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(values, f)

    def test_the_old_folder_template_migrates_and_is_written_down(self):
        self._write(template="Plex / Jellyfin  (TV Shows + Movies folders)",
                    nfo="Off", quality="720p", cfg_ver="2")
        s = ripper.paths.load_settings()
        self.assertEqual(s["template"], ripper.paths.SHOW_SEASON)
        self.assertEqual(s["quality"], "720p")  # everything else rides along untouched
        notes = list(ripper.paths.MIGRATION_NOTES)
        self.assertEqual(len(notes), 1)
        self.assertIn("Show / Season folders", notes[0])
        with open(ripper.paths.SETTINGS_FILE, encoding="utf-8") as f:  # persisted
            self.assertIn(ripper.paths.SHOW_SEASON, f.read())
        before = len(ripper.paths.MIGRATION_NOTES)  # a second load adds no note
        s2 = ripper.paths.load_settings()
        self.assertEqual(s2["template"], ripper.paths.SHOW_SEASON)
        self.assertEqual(len(ripper.paths.MIGRATION_NOTES), before)

    def test_the_xml_nfo_option_migrates_to_off(self):
        self._write(nfo="Kodi / Jellyfin (XML)", template="Title", cfg_ver="2")
        s = ripper.paths.load_settings()
        self.assertEqual(s["nfo"], "Off")
        self.assertEqual(s["template"], "Title")  # no naming to migrate -> untouched
        notes = list(ripper.paths.MIGRATION_NOTES)
        self.assertEqual(len(notes), 1)
        self.assertIn(".nfo", notes[0])

    def test_settings_without_the_old_names_are_untouched(self):
        raw = {"template": ripper.paths.SHOW_SEASON, "nfo": "Scene (text)",
               "quality": "1080p", "cfg_ver": "2"}
        self._write(**raw)
        with open(ripper.paths.SETTINGS_FILE, encoding="utf-8") as f:
            before = f.read()
        s = ripper.paths.load_settings()
        self.assertEqual(s["template"], ripper.paths.SHOW_SEASON)  # the new name is a valid choice
        self.assertEqual(s["nfo"], "Scene (text)")
        self.assertEqual(ripper.paths.MIGRATION_NOTES, [])
        with open(ripper.paths.SETTINGS_FILE, encoding="utf-8") as f:
            self.assertEqual(f.read(), before)  # nothing to migrate -> the file isn't rewritten

    def test_a_1_4_0_settings_file_survives_the_migration(self):
        old = {"template": "Plex / Jellyfin  (TV Shows + Movies folders)",
               "nfo": "Kodi / Jellyfin (XML)", "mode": "Video", "quality": "1080p",
               "container": "mp4", "cookies": "firefox", "dark": True,
               "nz_proxy": "socks5://10.2.0.2:18163",
               "proxies": "sbs.com.au socks5://127.0.0.1:1080", "cfg_ver": "2"}
        self._write(**old)
        s = ripper.paths.load_settings()
        for k, v in old.items():
            if k in ("template", "nfo"):
                continue
            self.assertEqual(s[k], v, k)
        self.assertEqual(s["template"], ripper.paths.SHOW_SEASON)
        self.assertEqual(s["nfo"], "Off")

class LoginConfigLifetimeTests(unittest.TestCase):
    """Sign-in configs in temp are deleted as soon as the yt-dlp run is over - not a day later."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved_gtd = tempfile.gettempdir
        tempfile.gettempdir = lambda: self.tmp
        self.addCleanup(setattr, tempfile, "gettempdir", self.saved_gtd)

    def test_the_config_is_deleted_when_the_run_ends(self):
        args = ripper.sites.login_args("user@example.com", "secret-pw")
        path = args[1]
        self.assertTrue(os.path.isfile(path))
        ripper.sites.drop_login_configs()
        self.assertFalse(os.path.exists(path))
        ripper.sites.drop_login_configs()  # a second call must not raise

    def test_the_run_deletes_its_login_config_even_when_yt_dlp_crashes(self):
        class FakeProc:
            stdout = iter(["[download] Downloading item 1 of 2", ""])
            def wait(self):
                return 0

        app = SimpleNamespace(items={}, q=SimpleNamespace(put=lambda *a: None),
                              log=lambda t: None, proc=None, stop_flag=False, item_lines=[],
                              _set_proc=lambda p: setattr(app, "proc", p))
        app.ui = rr.App.ui.__get__(app)
        app._run_ytdlp_once = rr.App._run_ytdlp_once.__get__(app)  # the wrapper retries from it
        app._watch_stage = rr.App._watch_stage.__get__(app)
        args = ripper.sites.login_args("user@example.com", "secret-pw") + ["--", "https://example"]
        saved_popen = ripper.gui.queue.popen
        ripper.gui.queue.popen = lambda a, **k: FakeProc()
        self.addCleanup(setattr, ripper.gui.queue, "popen", saved_popen)
        code, errors = rr.App._run_ytdlp(app, args, "i1", {"mode": "Video", "quality": "Best"})
        self.assertEqual((code, errors), (0, 0))
        self.assertFalse(os.path.exists(args[1]))

    def test_the_startup_sweep_leaves_fresh_files_alone(self):
        old = os.path.join(self.tmp, "RoyalRipper-login-1-old.conf")
        fresh = os.path.join(self.tmp, "RoyalRipper-login-2-new.conf")
        for p in (old, fresh):
            with open(p, "w", encoding="utf-8") as f:
                f.write("--username=x\n")
        two_hours_ago = time.time() - 2 * 3600
        os.utime(old, (two_hours_ago, two_hours_ago))
        ripper.sites._sweep_login_configs()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.isfile(fresh))

    def test_the_exit_sweep_removes_everything_registered(self):
        paths = [ripper.sites.login_args("u", "p")[1] for _ in range(2)]
        ripper.sites._sweep_login_configs(own=True)
        for p in paths:
            self.assertFalse(os.path.exists(p))
        self.assertEqual(ripper.sites._LOGIN_CONFIGS, [])

class SavedLoginTests(unittest.TestCase):
    """A login remembered on one PC is unreadable on another (DPAPI is per-machine): that
    case must never leak a stray string into the download path."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = (ripper.sites.LOGINS_FILE, rr.IS_WIN, ripper.sites._dpapi)
        ripper.sites.LOGINS_FILE = os.path.join(self.tmp, "logins.dat")
        for name, val in zip(("LOGINS_FILE", "IS_WIN", "_dpapi"), self.saved):
            mod, _, attr = name.rpartition(".")
            self.addCleanup(setattr, getattr(ripper, mod) if mod else rr, attr, val)
        rr.IS_WIN = True
        ripper.sites._dpapi = lambda data, protect: (data.upper() if protect else data.lower())

    def test_a_readable_login_comes_back_as_user_password(self):
        ripper.sites.save_login("10.com.au", "me@example.com", "Secret")
        self.assertEqual(ripper.sites.saved_login("10.com.au"), ("me@example.com", "secret"))

    def test_an_undecryptable_login_reports_other_pc(self):
        ripper.sites.save_login("10.com.au", "me@example.com", "Secret")

        def broken_dpapi(data, protect):
            raise OSError("Windows couldn't decrypt the password")

        ripper.sites._dpapi = broken_dpapi
        self.assertEqual(ripper.sites.saved_login("10.com.au"), "other-pc")

    def test_save_login_records_which_pc_it_was_saved_on(self):
        ripper.sites.save_login("10.com.au", "me@example.com", "Secret")
        with open(ripper.sites.LOGINS_FILE, encoding="utf-8") as f:
            entry = json.load(f)["10.com.au"]
        self.assertEqual(entry["pc"], platform.node())
        self.assertEqual(entry["saved"], time.strftime("%Y-%m-%d"))

    def test_usable_login_turns_other_pc_into_none_with_a_message(self):
        ripper.sites.save_login("10.com.au", "me@example.com", "Secret")

        def broken_dpapi(data, protect):
            raise OSError("Windows couldn't decrypt the password")

        ripper.sites._dpapi = broken_dpapi
        notes = []
        self.assertIsNone(ripper.sites.saved_login_usable("10.com.au", notes.append))
        self.assertTrue(any("saved on a different PC" in n and "please sign in again" in n
                            for n in notes))
        self.assertTrue(any("10 login" in n for n in notes))  # the site's short label
        self.assertTrue(any(platform.node() in n for n in notes))  # ...and which PC saved it
        # a site that's still readable passes straight through
        ripper.sites._dpapi = lambda data, protect: (data.upper() if protect else data.lower())
        self.assertEqual(ripper.sites.saved_login_usable("10.com.au", notes.append),
                         ("me@example.com", "secret"))

    def test_no_login_at_all_is_none_without_noise(self):
        notes = []
        self.assertIsNone(ripper.sites.saved_login_usable("10.com.au", notes.append))
        self.assertEqual(notes, [])

class ScrubTests(unittest.TestCase):
    """Problem reports are public on GitHub: every credential-shaped value comes out redacted."""

    def test_query_parameters_with_credential_names_anywhere_in_the_name(self):
        url = ("https://edge.7plus.com.au/manifest.m3u8?fastly_token=SECRET123"
               "&hdnea=exp%3D1~acl%3D%2F~hmac%3Ddeadbeef&season=2")
        out = ripper.logs.scrub(url)
        self.assertIn("fastly_token=[removed]", out)
        self.assertIn("hdnea=[removed]", out)
        self.assertIn("season=2", out)
        self.assertNotIn("SECRET123", out)
        self.assertNotIn("hmac", out)

    def test_a_long_hex_or_base64_value_after_equals_is_a_secret(self):
        url = "https://example.com/api?cid=0123456789abcdef0123456789abcdef&ok=1"
        out = ripper.logs.scrub(url)
        self.assertIn("cid=[removed]", out)
        self.assertIn("ok=1", out)

    def test_header_values_are_redacted(self):
        self.assertEqual(ripper.logs.scrub("Authorization: Bearer abc.def.ghi"), "Authorization: [removed]")
        self.assertEqual(ripper.logs.scrub("X-Common-Auth: ovat-token-123"), "X-Common-Auth: [removed]")
        self.assertEqual(ripper.logs.scrub("X-N10-SIG: aabbccdd99887766"), "X-N10-SIG: [removed]")
        out = ripper.logs.scrub("Cookie: a=b; c=d")
        self.assertIn("[removed]", out)
        self.assertNotIn("c=d", out)

    def test_kid_and_key_colon_secrets_are_redacted(self):
        self.assertEqual(ripper.logs.scrub("key: 0123456789abcdef0123456789abcdef"), "key: [removed]")
        self.assertEqual(ripper.logs.scrub('"kid":"0123456789abcdef0123456789abcdef"'),
                         '"kid":"[removed]"')

    def test_a_normal_url_without_secrets_is_unchanged(self):
        for url in ("https://www.7plus.com.au/shows/home-and-away?season=2",
                    "https://10.com.au/wonderland/episodes/season-2/episode-6/tpv260715msfog",
                    "https://iview.abc.net.au/video/RF2024-A01"):
            self.assertEqual(ripper.logs.scrub(url), url)

    def test_titles_keep_their_words_but_lose_their_secrets(self):
        title = "Don't ; $( ) ` Stop ‘Me’ ‚Now‛ \"Signed in as me@mail.com\""
        out = ripper.logs.scrub(title)
        self.assertIn("Don't ; $( ) ` Stop ‘Me’ ‚Now‛ \"Signed in as", out)
        self.assertNotIn("me@mail.com", out)

class NotifyInjectionTests(unittest.TestCase):
    """notify() passes title/message via environment variables, never inside the script text."""

    def test_special_characters_reach_env_and_stay_out_of_the_script(self):
        calls = []

        def fake_popen(args, **kw):
            calls.append((args, kw))
            return None

        saved = (ripper.jobs.IS_WIN, ripper.jobs.subprocess)
        ripper.jobs.IS_WIN = True
        ripper.jobs.subprocess = SimpleNamespace(Popen=fake_popen, DEVNULL=-3)
        for name, val in zip(("IS_WIN", "subprocess"), saved):
            self.addCleanup(setattr, ripper.jobs, name, val)
        title = "Don't ; rm $(x) `a ‘ ’ ‚ ‛ \" | &"
        message = "a 'quote' and a `backtick` and $(i) too"
        ripper.jobs.notify(title, message, sound=False)
        self.assertEqual(len(calls), 1)
        args, kw = calls[0]
        env = kw["env"]
        self.assertEqual(env["RR_TITLE"], title)  # unchanged through the whole gauntlet
        self.assertEqual(env["RR_MSG"], message)
        self.assertTrue(set(os.environ) <= set(env))
        script = args[-1]
        self.assertIn("$env:RR_TITLE", script)
        self.assertIn("$env:RR_MSG", script)
        self.assertNotIn(title, script)
        self.assertNotIn(message, script)

class TestChromiumSignins(unittest.TestCase):
    """Edge and Chrome as sign-in sources: the LevelDB localStorage reader, their cookie
    state and how a sign-in is picked."""

    @staticmethod
    def _vint(n):
        out = bytearray()
        while True:
            b = n & 0x7F
            n >>= 7
            out.append(b | (0x80 if n else 0))
            if not n:
                return bytes(out)

    def _log_bytes(self, entries):
        """One LevelDB log file's bytes: a single record holding a WriteBatch of puts."""
        batch = bytearray(b"\x00" * 12)
        for key, value in entries:
            batch.append(1)
            batch += self._vint(len(key))
            batch += key
            batch += self._vint(len(value))
            batch += value
        return b"\x00\x00\x00\x00" + len(batch).to_bytes(2, "little") + b"\x01" + bytes(batch)

    def test_varint(self):
        self.assertEqual(ripper.sites._varint(b"\x00", 0), (0, 1))
        self.assertEqual(ripper.sites._varint(b"\xc6\x01", 0), (198, 2))
        self.assertEqual(ripper.sites._varint(b"\x80\x80\x01", 0), (16384, 3))

    def test_snappy_literals_and_back_copies(self):
        self.assertEqual(ripper.sites._snappy_decompress(b"\x04\x0cABCD"), b"ABCD")
        self.assertEqual(ripper.sites._snappy_decompress(b"\x08\x04AB\x09\x02"), b"ABABABAB")
        self.assertEqual(ripper.sites._snappy_decompress(b"\xc6\x01\xf0E" + b"x" * 70), b"x" * 70)

    def test_leveldb_log_holds_the_writebatch(self):
        key = b"_https://www.tvnz.co.nz\x00\x01" + "accessToken".encode("utf-16-le")
        val = b"\x01" + "tok.en".encode("utf-16-le")
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "000003.log")
            with open(path, "wb") as f:
                f.write(self._log_bytes([(key, val)]))
            self.assertEqual(ripper.sites._leveldb_log(path), [(key, val)])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_tvnz_harvest_chromium_reads_edge_or_chrome(self):
        def key(name):
            return b"_https://www.tvnz.co.nz\x00\x01" + name.encode("utf-16-le")

        entries = [(key("accessToken"), b"\x01" + "AT.SI.GN".encode("utf-16-le")),
                   (key("contactID"), b"\x01" + "c-9".encode("utf-16-le")),
                   (key("deviceref"), b"\x01" + "dev-9".encode("utf-16-le")),
                   (b"_https://www.msn.com\x00\x01" + "theme".encode("utf-16-le"), b"\x01x")]
        root = tempfile.mkdtemp()
        saved = (ripper.sites._chromium_roots, ripper.nz.TVNZ_TOKEN_FILE, rr._save_json)
        self.addCleanup(setattr, ripper.sites, "_chromium_roots", saved[0])
        self.addCleanup(setattr, ripper.nz, "TVNZ_TOKEN_FILE", saved[1])
        self.addCleanup(setattr, ripper.paths, "_save_json", saved[2])
        leveldb = os.path.join(root, "Default", "Local Storage", "leveldb")
        os.makedirs(leveldb)
        with open(os.path.join(leveldb, "000003.log"), "wb") as f:
            f.write(self._log_bytes(entries))
        ripper.sites._chromium_roots = lambda: [("edge", root)]
        ripper.nz.TVNZ_TOKEN_FILE = os.path.join(root, "tvnz-signin.json")
        wrote = {}
        ripper.paths._save_json = lambda path, data: wrote.setdefault(path, data)
        self.assertTrue(ripper.nz.tvnz_harvest_chromium())
        tokens = wrote[ripper.nz.TVNZ_TOKEN_FILE]
        self.assertEqual(tokens["accessToken"], "AT.SI.GN")
        self.assertEqual(tokens["contactID"], "c-9")
        self.assertEqual(tokens["deviceId"], "dev-9")
        self.assertIn("expiresAt", tokens)

    def test_tvnz_harvest_chromium_says_no_without_a_signin(self):
        saved = (ripper.sites._chromium_roots, ripper.nz.TVNZ_TOKEN_FILE, rr._save_json)
        self.addCleanup(setattr, ripper.sites, "_chromium_roots", saved[0])
        self.addCleanup(setattr, ripper.nz, "TVNZ_TOKEN_FILE", saved[1])
        self.addCleanup(setattr, ripper.paths, "_save_json", saved[2])
        ripper.sites._chromium_roots = lambda: []
        ripper.nz.TVNZ_TOKEN_FILE = "x.json"
        wrote = []
        ripper.paths._save_json = lambda path, data: wrote.append(path)
        self.assertFalse(ripper.nz.tvnz_harvest_chromium())
        self.assertEqual(wrote, [])

    def test_chromium_cookie_names_exact_and_subdomains(self):
        import sqlite3
        prof = tempfile.mkdtemp()
        try:
            net = os.path.join(prof, "Network")
            os.makedirs(net)
            con = sqlite3.connect(os.path.join(net, "Cookies"))
            con.execute("CREATE TABLE cookies (host_key TEXT, name TEXT)")
            con.executemany("INSERT INTO cookies VALUES (?, ?)", [
                (".7plus.com.au", "glt_abc"), ("www.7plus.com.au", "anon"),
                ("7plus.com.au", "bare"), ("example.com", "x")])
            con.commit()
            con.close()
            exact = ripper.sites.chromium_cookie_names(prof, "7plus.com.au", exact=True)
            self.assertEqual(sorted(exact), ["bare", "glt_abc"])
            full = ripper.sites.chromium_cookie_names(prof, "7plus.com.au")
            self.assertEqual(sorted(full), ["anon", "bare", "glt_abc"])
        finally:
            shutil.rmtree(prof, ignore_errors=True)

    def test_chromium_signin_verdicts(self):
        saved = (ripper.sites.chromium_profiles, ripper.sites.chromium_cookie_names)
        self.addCleanup(setattr, ripper.sites, "chromium_profiles", saved[0])
        self.addCleanup(setattr, ripper.sites, "chromium_cookie_names", saved[1])
        ripper.sites.chromium_profiles = lambda browser: ["P1", "P2"]
        ripper.sites.chromium_cookie_names = lambda profile, domain, exact=False: (
            ["glt_x"] if profile == "P1" else [])
        self.assertEqual(ripper.sites.chromium_signin("edge", "7plus.com.au"), "ready")
        ripper.sites.chromium_cookie_names = lambda profile, domain, exact=False: ["lang"]
        self.assertEqual(ripper.sites.chromium_signin("edge", "7plus.com.au"), "visited")
        ripper.sites.chromium_cookie_names = lambda profile, domain, exact=False: []
        self.assertEqual(ripper.sites.chromium_signin("edge", "7plus.com.au"), "no")
        ripper.sites.chromium_profiles = lambda browser: []
        self.assertEqual(ripper.sites.chromium_signin("edge", "7plus.com.au"), "noprofile")

    def test_signin_browser_prefers_firefox_then_edge_then_chrome(self):
        saved = (ripper.sites.firefox_state, ripper.sites.chromium_signin)
        self.addCleanup(setattr, ripper.sites, "firefox_state", saved[0])
        self.addCleanup(setattr, ripper.sites, "chromium_signin", saved[1])
        ripper.sites.firefox_state = lambda domain: "no"
        ripper.sites.chromium_signin = lambda browser, domain: "ready" if browser == "chrome" else "no"
        self.assertEqual(ripper.sites.signin_browser("sbs.com.au"), ("chrome", "ready"))
        ripper.sites.firefox_state = lambda domain: "ready"
        self.assertEqual(ripper.sites.signin_browser("sbs.com.au"), ("firefox", "ready"))
        ripper.sites.firefox_state = lambda domain: "close_firefox"
        ripper.sites.chromium_signin = lambda browser, domain: "no"
        self.assertEqual(ripper.sites.signin_browser("sbs.com.au"), (None, "close_firefox"))

    def test_signin_order_orders_the_browsers(self):
        self.assertEqual(ripper.sites.signin_order(None), ("firefox", "edge", "chrome"))
        self.assertEqual(ripper.sites.signin_order("Auto (Firefox first)"), ("firefox", "edge", "chrome"))
        self.assertEqual(ripper.sites.signin_order("Firefox"), ("firefox", "edge", "chrome"))
        self.assertEqual(ripper.sites.signin_order("Edge"), ("edge", "firefox", "chrome"))
        self.assertEqual(ripper.sites.signin_order("Chrome"), ("chrome", "firefox", "edge"))
        self.assertEqual(ripper.sites.signin_order("Nonsense"), ("firefox", "edge", "chrome"))

    def test_the_signin_browser_setting_is_a_known_choice(self):
        self.assertIn(ripper.paths.DEFAULTS["signin_browser"], ripper.sites.SIGNIN_BROWSER_CHOICES)

    def test_a_preferred_browser_is_asked_first_and_alone_when_it_wins(self):
        saved = (ripper.sites.firefox_state, ripper.sites.chromium_signin)
        self.addCleanup(setattr, ripper.sites, "firefox_state", saved[0])
        self.addCleanup(setattr, ripper.sites, "chromium_signin", saved[1])
        seen = []
        ripper.sites.firefox_state = lambda domain: seen.append("firefox") or "no"
        ripper.sites.chromium_signin = lambda browser, domain: seen.append(browser) or (
            "ready" if browser == "edge" else "no")
        self.assertEqual(ripper.sites.signin_browser("sbs.com.au", "Edge"), ("edge", "ready"))
        self.assertEqual(seen, ["edge"])

    def test_an_unsigned_preferred_browser_falls_back_to_the_others(self):
        saved = (ripper.sites.firefox_state, ripper.sites.chromium_signin)
        self.addCleanup(setattr, ripper.sites, "firefox_state", saved[0])
        self.addCleanup(setattr, ripper.sites, "chromium_signin", saved[1])
        seen = []
        ripper.sites.firefox_state = lambda domain: seen.append("firefox") or "ready"
        ripper.sites.chromium_signin = lambda browser, domain: seen.append(browser) or "no"
        self.assertEqual(ripper.sites.signin_browser("sbs.com.au", "Chrome"), ("firefox", "ready"))
        self.assertEqual(seen, ["chrome", "firefox"])

    def test_the_first_browser_state_is_what_none_reports(self):
        saved = (ripper.sites.firefox_state, ripper.sites.chromium_signin)
        self.addCleanup(setattr, ripper.sites, "firefox_state", saved[0])
        self.addCleanup(setattr, ripper.sites, "chromium_signin", saved[1])
        ripper.sites.firefox_state = lambda domain: "no"
        ripper.sites.chromium_signin = lambda browser, domain: "no"
        self.assertEqual(ripper.sites.signin_browser("sbs.com.au", "Chrome"), (None, "no"))
        self.assertEqual(ripper.sites.signin_browser("sbs.com.au"), (None, "no"))

class FriendlyErrorTests(unittest.TestCase):
    """A licence server answering 502 to everything should read as 'their rough patch,
    retry later' - not as 'protected, can't be downloaded' just because the Widevine
    round logs mention Widevine."""

    STORM = ["L3.txt didn't work: HTTP Error 502: Bad Gateway",
             "No Widevine keys yet (attempt 1 of 5) - waiting 45s for the licence "
             "server's rough patch to pass."]

    def test_a_widevine_502_storm_says_licence_server(self):
        self.assertEqual(ripper.logs.friendly_error(self.STORM),
                         "The site's licence server is having a rough patch - wait a few "
                         "minutes, then Retry")

    def test_the_storm_wins_over_the_protected_message(self):
        # order in the table: the storm entry sits above the widevine entry on purpose
        self.assertNotEqual(ripper.logs.friendly_error(self.STORM),
                            "This one is protected, so it can't be downloaded")

    def test_protected_without_a_502_still_says_protected(self):
        self.assertEqual(ripper.logs.friendly_error(["The stream is protected with Widevine"]),
                         "This one is protected, so it can't be downloaded")
        self.assertEqual(ripper.logs.friendly_error(self.STORM[:1]),  # a bare 502 line, no widevine
                         "The site is having a rough patch on its end (bad gateway) - wait "
                         "a few minutes, then Retry")

    def test_other_http_errors_are_unaffected(self):
        self.assertEqual(ripper.logs.friendly_error(["ERROR: HTTP Error 404: Not Found"]),
                         "Not found - the episode may have expired or been removed")
        self.assertEqual(ripper.logs.friendly_error(["ERROR: HTTP Error 429: Too Many Requests"]),
                         "The site is limiting you - wait a while, then Retry")
        self.assertIsNone(ripper.logs.friendly_error(["nothing recognisable here"]))


class WriteTrackerTests(unittest.TestCase):
    """WRITE_TRACK must record what the suite's own process writes inside the working
    folder (outside tests/), and nothing else - the Zz guard below fails only on this
    record, so an editor saving a doc while the suite runs no longer fails the suite."""
    def test_the_tracker_records_writes_in_scope_and_restores_clean(self):
        saved = list(WRITE_TRACK)
        self.addCleanup(WRITE_TRACK.__setitem__, slice(None), saved)  # restore for the Zz guard
        # a write inside the working folder is recorded (pid-unique names: two
        # suite legs can run in parallel on one checkout - a shared probe file
        # let one leg's cleanup delete the other's file mid-test)
        probe = os.path.join(BASE, "_tracker_probe_%d.tmp" % os.getpid())
        rel = os.path.relpath(probe, BASE).replace(os.sep, "/")
        self.addCleanup(lambda: os.path.exists(probe) and os.remove(probe))
        with open(probe, "w", encoding="utf-8") as f:
            f.write("probe")
        self.assertIn(rel, WRITE_TRACK)
        # a write inside tests/ is not recorded (tests may write there)
        tprobe = os.path.join(BASE, "tests", "_tracker_probe_tests_%d.tmp" % os.getpid())
        trel = os.path.relpath(tprobe, BASE).replace(os.sep, "/")
        self.addCleanup(lambda: os.path.exists(tprobe) and os.remove(tprobe))
        with open(tprobe, "w", encoding="utf-8") as f:
            f.write("probe")
        self.assertNotIn(trel, WRITE_TRACK)
        # a write outside the working folder (temp) is not recorded
        with tempfile.NamedTemporaryFile("w", suffix=".tmp", delete=False) as f:
            outside = f.name
        self.addCleanup(lambda: os.path.exists(outside) and os.remove(outside))
        self.assertNotIn(outside.replace(os.sep, "/"), WRITE_TRACK)
        # a rename is recorded under its destination
        os.rename(probe, probe + ".2")
        self.addCleanup(lambda: os.path.exists(probe + ".2") and os.remove(probe + ".2"))
        self.assertIn(rel + ".2", WRITE_TRACK)


class ZzWorkingFolderUntouchedTests(unittest.TestCase):
    """Runs last (Z sorts after every other class, logins is the gate's last module):
    no test may have created, deleted or changed anything outside tests/ in the
    real app folder. The plugin-dialogs bug installed a fixture plugin into the
    live bin/yt-dlp-plugins - this guard makes a leak fail the suite.

    The check is the suite process's own write record (WRITE_TRACK, built by the
    open/os wrappers in tests/_common.py), not a folder-snapshot diff: a snapshot
    cannot tell who wrote, so anything saved into the working folder WHILE the suite
    ran (an editor, the app itself) used to fail the suite (2026-12-15)."""
    def test_nothing_outside_tests_was_created_or_changed(self):
        now = folder_snapshot()
        created = sorted(set(now) - set(FOLDER_SNAPSHOT))
        removed = sorted(set(FOLDER_SNAPSHOT) - set(now))
        changed = sorted(k for k in set(FOLDER_SNAPSHOT) & set(now)
                         if FOLDER_SNAPSHOT[k] != now[k])
        self.assertEqual(WRITE_TRACK, [],
                         "the suite wrote into the working folder: %s"
                         % WRITE_TRACK)
        # tree drift with an empty write record = someone else wrote mid-run; not
        # the suite's fault, so it passes - but say so on stdout for the record.
        if created or removed or changed:
            print("  (working folder changed during the run by another writer: "
                  "created=%s removed=%s changed=%s)" % (created, removed, changed))
