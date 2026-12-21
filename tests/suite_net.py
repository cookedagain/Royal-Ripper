"""net tests (split out of tests/test_royalripper.py, step 13)."""
import inspect
import threading
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from tests._common import (  # noqa: F401
    BASE,
    _holders,
    contextlib,
    http,
    io,
    json,
    os,
    ripper,
    rr,
    ssl,
    tempfile,
    unittest,
    urllib,
)


def _open_site_holders():
    """Every loaded module (royalripper + ripper*) carrying `open_site` - main and
    the ripper modules each hold their own by-value import, and _fetch_bytes /
    _post_licence read main's copy, so every binding has to be patched."""
    objs = []
    for name, m in list(_sys.modules.items()):
        if name in ("royalripper", "ripper") or name.startswith("ripper."):
            if hasattr(m, "open_site"):
                objs.append(m)
    return objs


def open_site_everywhere(fake):
    """Patch open_site on every holder module and return a restore callable -
    main and the ripper modules each hold their own by-value import."""
    saved = [(o, getattr(o, "open_site")) for o in _open_site_holders()]
    for o, _ in saved:
        o.open_site = fake
    return lambda: [setattr(o, "open_site", v) for o, v in saved]


class ProxyTests(unittest.TestCase):
    def setUp(self):
        ripper.net.set_proxies("")
        self.addCleanup(ripper.net.set_proxies, "")

    def test_parse_and_lookup(self):
        kept, problems = ripper.net.set_proxies("# a comment\n"
                                        "sbs.com.au socks5://127.0.0.1:1080\n"
                                        "abc.net.au = http://192.168.1.20:8080\n")
        self.assertEqual((kept, problems), (2, []))
        self.assertEqual(rr.proxy_for("https://www.sbs.com.au/show/x"), "socks5://127.0.0.1:1080")
        self.assertEqual(rr.proxy_for("https://iview.abc.net.au/live"), "http://192.168.1.20:8080")
        self.assertIsNone(rr.proxy_for("https://7plus.com.au/x"))

    def test_longest_suffix_wins(self):
        ripper.net.set_proxies("com.au http://a:1\nwww.sbs.com.au socks5://b:2")
        self.assertEqual(rr.proxy_for("https://www.sbs.com.au/x"), "socks5://b:2")
        self.assertEqual(rr.proxy_for("https://other.com.au/x"), "http://a:1")

    def test_bad_lines_are_reported_not_crashes(self):
        kept, problems = ripper.net.set_proxies("sbs.com.au\nlocalhost http://x:1\n"
                                        "sbs.com.au ftp://y:2\nok.tv http://z:1")
        self.assertEqual(kept, 1)
        self.assertEqual(len(problems), 3)
        self.assertEqual(rr.proxy_for("https://ok.tv/x"), "http://z:1")

    def test_build_args_injects_proxy(self):
        ripper.net.set_proxies("sbs.com.au http://127.0.0.1:8080")
        args = ripper.jobs.build_args("yt-dlp", "https://www.sbs.com.au/episode", dict(ripper.paths.DEFAULTS))
        i = args.index("--proxy")
        self.assertEqual(args[i + 1], "http://127.0.0.1:8080")
        self.assertNotIn("--proxy", ripper.jobs.build_args("yt-dlp", "https://7plus.com.au/x",
                                                  dict(ripper.paths.DEFAULTS)))

    def test_the_table_is_swapped_whole_never_half_emptied(self):
        """F1-7, the owner's call: the map is built and assigned in one step.
        clear()+update() left a window between the two calls where a request in
        flight read an empty table and went out unproxied."""
        src = inspect.getsource(ripper.net.set_proxies)
        self.assertNotIn(".clear()", src,
                         "set_proxies must swap the table whole, not clear it and refill it")

    def test_a_request_mid_swap_never_loses_its_proxy(self):
        ripper.net.set_proxies("sbs.com.au http://10.0.0.1:1")
        stop = threading.Event()
        misses = []

        def reader():
            while not stop.is_set():
                if rr.proxy_for("https://www.sbs.com.au/show/x") is None:
                    misses.append("a mid-swap request saw no proxy at all")

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        try:
            for _ in range(500):
                ripper.net.set_proxies("sbs.com.au http://10.0.0.2:2")
                ripper.net.set_proxies("sbs.com.au http://10.0.0.1:1")
        finally:
            stop.set()
            t.join(5)
        self.assertEqual(misses, [],
                         "a request during a table swap must see the old table or "
                         "the new one whole, never an empty half")
        self.assertEqual(rr.proxy_for("https://www.sbs.com.au/x"), "http://10.0.0.1:1")

class SecurityTests(unittest.TestCase):
    """Regression tests for the hardening added in 1.1.3 (no network, no window)."""

    def test_login_args_hide_password_from_argv(self):
        user, pw = "me@example.com", "secret 'quoted' pass"
        args = ripper.sites.login_args(user, pw)
        self.assertEqual(args, ["--config-location", args[1]])
        self.assertTrue(all(pw not in a and user not in a for a in args))
        try:
            with open(args[1], encoding="utf-8") as f:
                body = f.read()
            self.assertIn("--username=%s" % ripper.paths.shlex.quote(user), body)
            self.assertIn("--password=%s" % ripper.paths.shlex.quote(pw), body)
        finally:
            ripper.sites._sweep_login_configs(own=True)
        self.assertFalse(os.path.isfile(args[1]), "the sign-in config must be deleted")

    def test_sweep_keeps_fresh_files_and_removes_old_ones(self):
        fd, old = tempfile.mkstemp(prefix="RoyalRipper-login-999-", suffix=".conf")
        os.close(fd)
        fd, fresh = tempfile.mkstemp(prefix="RoyalRipper-login-999-", suffix=".conf")
        os.close(fd)
        two_days_ago = rr.time.time() - 48 * 3600
        os.utime(old, (two_days_ago, two_days_ago))
        try:
            ripper.sites._sweep_login_configs(own=False)
            self.assertFalse(os.path.exists(old), "a day-old sign-in config must be swept")
            self.assertTrue(os.path.exists(fresh), "a fresh sign-in config must be kept")
        finally:
            for p in (old, fresh):
                if os.path.exists(p):
                    os.remove(p)

    def test_scrub_hides_proxy_logins_and_passwords(self):
        self.assertEqual(ripper.logs.scrub("https://user:secret@proxy.example:8080/w"), "https://[login]@proxy.example:8080/w")
        self.assertEqual(ripper.logs.scrub("--password hunter2"), "--password [removed]")
        self.assertEqual(ripper.logs.scrub("--password=hunter2"), "--password=[removed]")
        self.assertEqual(ripper.logs.scrub("--username bob"), "--username [removed]")
        self.assertIn("[email]", ripper.logs.scrub("write to me@example.com now"))
        self.assertEqual(ripper.logs.scrub("nothing to hide"), "nothing to hide")

    def test_scrub_hides_short_and_named_password_options(self):
        for raw, want in (
                ("yt-dlp -p secret https://x", "yt-dlp -p [removed] https://x"),
                ("yt-dlp -p=secret https://x", "yt-dlp -p=[removed] https://x"),
                ("yt-dlp -u user:pass https://x", "yt-dlp -u [removed] https://x"),
                ("yt-dlp -u=user:pass https://x", "yt-dlp -u=[removed] https://x"),
                ("--video-password=hunter2", "--video-password=[removed]"),
                ("--http-password hunter2", "--http-password [removed]"),
                ("--archive-password 'two words'", "--archive-password [removed]"),
        ):
            self.assertEqual(ripper.logs.scrub(raw), want, raw)
        self.assertEqual(ripper.logs.scrub("no options here"), "no options here")

    def test_mask_args_still_stars_account_values(self):
        self.assertEqual(ripper.logs.mask_args(["--username", "u", "--password", "p", "url"]),
                         ["--username", "****", "--password", "****", "url"])

    def make_zip(self, names_and_data, tmpdir):
        import zipfile
        path = os.path.join(tmpdir, "t.zip")
        with zipfile.ZipFile(path, "w") as z:
            for name, data in names_and_data:
                z.writestr(name, data)
        return path

    def test_extract_zip_safe_extracts_a_normal_zip(self):
        with tempfile.TemporaryDirectory() as d:
            z = self.make_zip([("a/b.txt", "hello"), ("c.txt", "world")], d)
            dest = os.path.join(d, "out")
            ripper.tools.extract_zip_safe(z, dest)
            self.assertEqual(open(os.path.join(dest, "a", "b.txt"), encoding="utf-8").read(), "hello")
            self.assertEqual(open(os.path.join(dest, "c.txt"), encoding="utf-8").read(), "world")

    def test_extract_zip_safe_rejects_traversal_and_absolute_paths(self):
        with tempfile.TemporaryDirectory() as d:
            for bad in (("../RP.txt", "x"), ("a/../../RP.txt", "x"), ("C:/RP.txt", "x"),
                        ("/abs.txt", "x")):
                z = self.make_zip([bad], d)
                with self.assertRaises(RuntimeError, msg=bad):
                    ripper.tools.extract_zip_safe(z, os.path.join(d, "out"))
                self.assertFalse(os.path.exists(os.path.join(d, "RP.txt")))

    def test_extract_zip_safe_rejects_zip_bombs_by_declared_size(self):
        with tempfile.TemporaryDirectory() as d:
            z = self.make_zip([("big.txt", "x" * 100)], d)
            with self.assertRaises(RuntimeError):
                ripper.tools.extract_zip_safe(z, os.path.join(d, "out"), max_total=10)

    def test_zip_member_parts_shared_traversal_check(self):
        """The one traversal check the updater, the plugin installer and extract_zip_safe
        all share: safe members come back as their path parts, escape attempts as None."""
        self.assertEqual(ripper.tools.zip_member_parts("a/b.txt"), ["a", "b.txt"])
        self.assertEqual(ripper.tools.zip_member_parts("a\\b\\c.txt"), ["a", "b", "c.txt"])
        self.assertEqual(ripper.tools.zip_member_parts("./a/./b.txt"), ["a", "b.txt"])
        self.assertIsNone(ripper.tools.zip_member_parts("../RP.txt"))
        self.assertIsNone(ripper.tools.zip_member_parts("a/../../RP.txt"))
        self.assertIsNone(ripper.tools.zip_member_parts("a/../b.txt"))  # .. is rejected before normalizing
        self.assertIsNone(ripper.tools.zip_member_parts("C:/RP.txt"))
        self.assertIsNone(ripper.tools.zip_member_parts("/abs.txt"))
        self.assertIsNone(ripper.tools.zip_member_parts(""))

    def test_checksum_from_sumfile(self):
        h = "a" * 64
        self.assertEqual(ripper.tools.checksum_from_sumfile("u", "x.zip", fetcher=lambda u, timeout=30: "%s  x.zip\n" % h), h)
        self.assertEqual(ripper.tools.checksum_from_sumfile("u", "x.zip", fetcher=lambda u, timeout=30: "%s *x.zip" % h.upper()), h)
        self.assertEqual(ripper.tools.checksum_from_sumfile("u", "x.zip", fetcher=lambda u, timeout=30: h), h)
        self.assertIsNone(ripper.tools.checksum_from_sumfile("u", "other.zip", fetcher=lambda u, timeout=30: "%s  x.zip\n" % h))
        self.assertIsNone(ripper.tools.checksum_from_sumfile("u", "x.zip", fetcher=lambda u, timeout=30: "nothex  x.zip\n"))
        self.assertIsNone(ripper.tools.checksum_from_sumfile("u", "x.zip", fetcher=lambda u, timeout=30: (_ for _ in ()).throw(OSError())))

    def test_sha_check(self):
        self.assertTrue(ripper.tools._sha_check("a" * 64, "a" * 64, "thing"))
        with self.assertRaises(RuntimeError):
            ripper.tools._sha_check("a" * 64, "b" * 64, "thing")
        self.assertFalse(ripper.tools._sha_check("a" * 64, "b" * 64, "thing", strict=False))

    def test_pins_files_are_well_formed(self):
        # _PYWIDEVINE_PINS is an R1 name: it lives in royalripper.py beside the
        # protected route (SplitGuards enforces that; this checks the pins' shape)
        for pins in (ripper.tools._PYINSTALLER_PINS, rr._PYWIDEVINE_PINS):
            for line in pins.strip().splitlines():
                if line.startswith("--hash="):
                    self.assertRegex(line, r"^--hash=sha256:[0-9a-f]{64}$")
                else:
                    self.assertRegex(line, r"^[\w.-]+==[\d.]+(?: --hash=sha256:[0-9a-f]{64})+$")
        self.assertIn("pywidevine==1.9.0", rr._PYWIDEVINE_PINS)
        self.assertIn("construct==2.8.8", rr._PYWIDEVINE_PINS)
        self.assertRegex(ripper.tools.SEVENZIP_SHA256, r"^[0-9a-f]{64}$")

    def test_defender_exclusion_is_gone(self):
        self.assertFalse(hasattr(rr, "defender_exclusion_command"))
        src = open(os.path.join(BASE, "royalripper.py"), encoding="utf-8").read()
        self.assertNotIn("Add-MpPreference", src)
        self.assertNotIn("-ExclusionPath", src)

    def test_version_bumped(self):
        self.assertEqual(rr.VERSION, "1.4.3")

class FetchResilienceTests(unittest.TestCase):
    """_fetch_bytes survives the CDN's mid-connection cuts by resuming with Range,
    and _post_licence rides out the licence edge's 502 bursts."""

    class FakeResp:
        def __init__(self, status, chunks, headers=None):
            self.status = status
            self._chunks = list(chunks)
            self.headers = dict(headers or {})

        def read(self, n=-1):
            return self._chunks.pop(0) if self._chunks else b""

    def patch_open(self, fake):
        saved = [(o, getattr(o, "open_site")) for o in _open_site_holders()]
        self.addCleanup(lambda: [setattr(o, "open_site", v) for o, v in saved])
        for o, _ in saved:
            o.open_site = fake

    def test_fetch_bytes_resumes_a_truncated_body_with_range(self):
        calls = []

        def fake(req, timeout=15):
            calls.append(req)
            if len(calls) == 1:  # a 200 that stops 6 bytes into a 10-byte body
                return contextlib.nullcontext(self.FakeResp(
                    200, [b"hello-"], {"Content-Length": "10"}))
            return contextlib.nullcontext(self.FakeResp(
                206, [b"world!"], {"Content-Length": "6"}))

        self.patch_open(fake)
        self.assertEqual(rr._fetch_bytes("https://c/seg", "https://p/"), b"hello-world!")
        self.assertEqual(calls[1].headers.get("Range"), "bytes=6-")

    def test_fetch_bytes_takes_416_as_we_already_have_it(self):
        calls = []

        def fake(req, timeout=15):
            calls.append(req)
            if len(calls) == 1:
                return contextlib.nullcontext(self.FakeResp(
                    200, [b"abc"], {"Content-Length": "9"}))
            raise urllib.error.HTTPError("https://c/seg", 416, "range not satisfiable",
                                         {}, io.BytesIO(b""))

        self.patch_open(fake)
        self.assertEqual(rr._fetch_bytes("https://c/seg", "https://p/"), b"abc")

    def test_fetch_bytes_http_errors_pass_through_unretried(self):
        calls = []

        def fake(req, timeout=15):
            calls.append(req)
            raise urllib.error.HTTPError("https://c/seg", 404, "gone", {}, io.BytesIO(b""))

        self.patch_open(fake)
        self.assertRaises(urllib.error.HTTPError, rr._fetch_bytes,
                          "https://c/seg", "https://p/")
        self.assertEqual(len(calls), 1)

    def test_fetch_bytes_rides_out_a_403_wave(self):
        calls, lines = [], []

        def fake(req, timeout=15):
            calls.append(req)
            if len(calls) == 1:  # the CDN's refusal wave, gone by the next try
                raise urllib.error.HTTPError("https://c/seg", 403, "forbidden",
                                             {}, io.BytesIO(b""))
            return contextlib.nullcontext(self.FakeResp(
                200, [b"fine"], {"Content-Length": "4"}))

        self.patch_open(fake)
        self.assertEqual(rr._fetch_bytes("https://c/seg", "https://p/", log=lines.append),
                         b"fine")
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(lines), 1)
        self.assertIn("refused the fetch (403)", lines[0])
        self.assertIn("try 2 of 8", lines[0])

    def test_fetch_bytes_announces_its_retries_when_given_a_log(self):
        calls, lines = [], []

        def fake(req, timeout=15):
            calls.append(req)
            if len(calls) == 1:
                return contextlib.nullcontext(self.FakeResp(
                    200, [b"hel"], {"Content-Length": "6"}))
            return contextlib.nullcontext(self.FakeResp(
                206, [b"lo!"], {"Content-Length": "3"}))

        self.patch_open(fake)
        self.assertEqual(rr._fetch_bytes("https://c/seg", "https://p/", log=lines.append),
                         b"hello!")
        self.assertEqual(len(lines), 1)
        self.assertIn("resuming from there", lines[0])
        self.assertIn("try 2 of 8", lines[0])

    def test_fetch_bytes_stays_silent_on_a_clean_fetch(self):
        lines = []

        def fake(req, timeout=15):
            return contextlib.nullcontext(self.FakeResp(
                200, [b"ok"], {"Content-Length": "2"}))

        self.patch_open(fake)
        self.assertEqual(rr._fetch_bytes("https://c/seg", "https://p/", log=lines.append),
                         b"ok")
        self.assertEqual(lines, [])

    def test_the_keepalive_connection_is_reused_then_dropped_on_a_cut(self):
        made = []

        class R:
            def __init__(self, body):
                self.status, self.headers = 200, {"Content-Length": str(len(body))}
                self._b = body

            def read(self, n=-1):
                out, self._b = self._b, b""
                return out

            def close(self):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

        class C:
            def __init__(self, *a, **k):
                self.requests, self.closed = [], False
                made.append(self)

            def request(self, method, path, headers=None):
                self.requests.append(path)

            def getresponse(self):
                if len(made) == 1 and len(self.requests) == 3:
                    raise http.client.IncompleteRead(b"z", 1)  # the CDN cut it
                if made[0] is self and len(self.requests) == 1:
                    return R(b"ab")
                return R(b"cd")

            def close(self):
                self.closed = True

        real = rr.http.client.HTTPSConnection
        self.addCleanup(setattr, rr.http.client, "HTTPSConnection", real)
        rr.http.client.HTTPSConnection = C
        self.addCleanup(rr._seg_drop)
        self.assertEqual(rr._fetch_bytes("https://c/a", "https://p/", keepalive=True), b"ab")
        self.assertEqual(len(made), 1)  # one connection...
        self.assertEqual(rr._fetch_bytes("https://c/b", "https://p/", keepalive=True), b"cd")
        self.assertEqual(len(made), 1)  # ...reused for the next segment
        self.assertFalse(made[0].closed)
        self.assertEqual(rr._fetch_bytes("https://c/c", "https://p/", keepalive=True), b"cd")
        self.assertEqual(len(made), 2)  # the cut body got a fresh connection
        self.assertTrue(made[0].closed)  # and the cut one was dropped

    def test_post_licence_retries_5xx_but_not_4xx(self):
        calls = []

        def fake(req, timeout=15):
            calls.append(req)
            if len(calls) < 3:
                raise urllib.error.HTTPError("https://l", 502, "bad gateway", {},
                                             io.BytesIO(b""))
            return contextlib.nullcontext(self.FakeResp(
                200, [b"LICENCE"], {"Content-Type": "application/octet-stream"}))

        self.patch_open(fake)
        body, ctype = rr._post_licence("https://l", b"challenge", {})
        self.assertEqual(body, b"LICENCE")
        self.assertEqual(ctype, "application/octet-stream")
        self.assertEqual(len(calls), 3)

        calls.clear()

        def fake4xx(req, timeout=15):
            calls.append(req)
            raise urllib.error.HTTPError("https://l", 403, "forbidden", {}, None)

        self.patch_open(fake4xx)
        self.assertRaises(urllib.error.HTTPError, rr._post_licence,
                          "https://l", b"challenge", {})
        self.assertEqual(len(calls), 1)  # a 403 is an answer - no retry

    def test_post_licence_announces_retries_and_paces_with_the_given_wait(self):
        saved_sleep = rr.time.sleep
        self.addCleanup(setattr, rr.time, "sleep", saved_sleep)
        naps, lines = [], []
        rr.time.sleep = naps.append
        calls = []

        def fake(req, timeout=15):
            calls.append(req)
            if len(calls) < 3:
                raise urllib.error.HTTPError("https://l", 502, "bad gateway", {},
                                             io.BytesIO(b""))
            return contextlib.nullcontext(self.FakeResp(200, [b"K"], {}))

        self.patch_open(fake)
        body, _ = rr._post_licence("https://l", b"c", {}, wait=0.01, log=lines.append)
        self.assertEqual(body, b"K")
        self.assertEqual(naps, [0.01, 0.01])  # paced with the caller's gap, not hard-coded
        self.assertEqual(len(lines), 2)
        self.assertIn("attempt 2 of 3", lines[0])
        self.assertIn("attempt 3 of 3", lines[1])
        self.assertIn("502", lines[0])  # the announcement says what happened

    def test_post_licence_rides_a_deeper_net_when_asked(self):
        """The hosted route passes tries=5: the TVNZ-era edge bursts outlasted the
        default 3 tries x 1.5 s, and one unriden 502 burned a whole download attempt."""
        saved_sleep = rr.time.sleep
        self.addCleanup(setattr, rr.time, "sleep", saved_sleep)
        rr.time.sleep = lambda s: None
        calls = []

        def fake(req, timeout=15):
            calls.append(req)
            raise urllib.error.HTTPError("https://l", 502, "bad gateway", {},
                                         io.BytesIO(b""))

        self.patch_open(fake)
        lines = []
        self.assertRaises(urllib.error.HTTPError, rr._post_licence,
                          "https://l", b"c", {}, tries=5, wait=0.01, log=lines.append)
        self.assertEqual(len(calls), 5)
        self.assertEqual(len(lines), 4)  # announced every retry, none after the last
        self.assertIn("attempt 5 of 5", lines[-1])

class LoadJsonBomTests(unittest.TestCase):
    def test_a_bom_on_a_saved_json_file_no_longer_resets_the_app(self):
        """settings.json written by something else (PowerShell's ConvertTo-Json,
        some editors) may carry a UTF-8 BOM. _load_json read plain utf-8, so
        json.load threw and every load silently returned defaults - the app ran
        with default settings and then overwrote the real ones on save. utf-8-sig
        reads both shapes; the working copy's own settings.json hit this."""
        tmp = tempfile.mkdtemp(prefix="bomjson-")

        def rm():
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        self.addCleanup(rm)
        with open(os.path.join(tmp, "bom.json"), "wb") as f:
            f.write(b"\xef\xbb\xbf" + json.dumps({"quality": "1080p", "outdir": "X:/t"}).encode("utf-8"))
        self.assertEqual(rr._load_json(os.path.join(tmp, "bom.json"), {}), {"quality": "1080p", "outdir": "X:/t"})
        # and a plain utf-8 file (what the app itself writes) still loads
        with open(os.path.join(tmp, "plain.json"), "w", encoding="utf-8") as f:
            json.dump({"quality": "720p"}, f)
        self.assertEqual(rr._load_json(os.path.join(tmp, "plain.json"), {}), {"quality": "720p"})
        # and broken/absent files still fall back to the default
        self.assertEqual(rr._load_json(os.path.join(tmp, "nope.json"), {"d": 1}), {"d": 1})

    def test_install_selfcheck_leaves_a_bomd_settings_alone(self):
        """The install check had its own plain-utf-8 parse: on the first start of a
        version it renamed a BOM'd settings.json to settings.json.broken, started
        fresh default settings, and the user's real settings only survived by luck
        of the .broken copy. With the same utf-8-sig read as _load_json it now
        leaves the file in place."""
        tmp = tempfile.mkdtemp(prefix="bomself-")

        def rm():
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        self.addCleanup(rm)
        # everything the check expects of a complete install, so it restores nothing
        with open(os.path.join(tmp, "settings.json"), "wb") as f:
            f.write(b"\xef\xbb\xbf" + json.dumps({"quality": "1080p"}).encode("utf-8"))
        for bat in ripper.update.APP_BATS:
            with open(os.path.join(tmp, bat), "w", encoding="utf-8") as f:
                f.write("@echo off\r\nrem RoyalRipper-bat-version: %s\r\n" % rr.VERSION)
        for rel in ripper.update.SHIPPED_FILES:
            p = os.path.join(tmp, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write("{}")
        notes = []
        # the check stamps the real INSTALL_CHECK_FILE at the end - keep it in tmp
        for o in _holders("INSTALL_CHECK_FILE"):
            saved = getattr(o, "INSTALL_CHECK_FILE")
            self.addCleanup(setattr, o, "INSTALL_CHECK_FILE", saved)
            o.INSTALL_CHECK_FILE = os.path.join(tmp, "bin", ".install-check.json")
        ripper.update.install_selfcheck(log=notes.append, base=tmp)
        self.assertFalse(os.path.exists(os.path.join(tmp, "settings.json.broken")))
        self.assertFalse([n for n in notes if "didn't parse" in n])
        self.assertEqual(rr._load_json(os.path.join(tmp, "settings.json"), {}),
                         {"quality": "1080p"})

class MpdFetchRetryTests(unittest.TestCase):
    """Some CDNs hang up mid-download (observed live on TVNZ+ before it left the app:
    short reads on ~1 in 3 fetches of the same manifest) - the fetch retries instead
    of giving up, but a 4xx answer is definitive and is not retried."""

    def setUp(self):
        self.mpd = (b'<MPD mediaPresentationDuration="PT1S"><Period>'
                    b'<AdaptationSet mimeType="video/mp4">'
                    b'<cenc:pssh>AAAACHBzc2g=</cenc:pssh>'
                    b'<Representation id="1" height="1080" bandwidth="1"></Representation>'
                    b'</AdaptationSet></Period></MPD>')

    def test_short_read_is_retried(self):
        import http.client
        calls = []
        class FakeReply:
            def __init__(self, body): self.body = body
            def read(self): return self.body
            def __enter__(self): return self
            def __exit__(self, *a): return False
        real_open_site = ripper.net.open_site
        self.addCleanup(open_site_everywhere(real_open_site))
        def flaky(req, timeout, *a, **kw):
            calls.append(1)
            if len(calls) < 3:
                raise http.client.IncompleteRead(b"ab", 10)
            return FakeReply(self.mpd)
        open_site_everywhere(flaky)
        pssh, heights, text = rr.mpd_pssh_and_heights("https://vod-origin-cdn.cms-api.tvnz.co.nz/x.mpd",
                                                      "https://www.tvnz.co.nz/player/x", None)
        self.assertEqual(len(calls), 3)
        self.assertEqual(pssh, "AAAACHBzc2g=")
        self.assertEqual(heights, [1080])
        self.assertTrue(text.startswith("<MPD"))

    def test_a_4xx_is_not_retried(self):
        import urllib.error
        calls = []
        real_open_site = ripper.net.open_site
        self.addCleanup(open_site_everywhere(real_open_site))
        def gone(req, timeout, *a, **kw):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 404, "gone", {}, io.BytesIO(b""))
        open_site_everywhere(gone)
        pssh, heights, text = rr.mpd_pssh_and_heights("https://vod-origin-cdn.cms-api.tvnz.co.nz/x.mpd",
                                                      "https://www.tvnz.co.nz/player/x", None)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(pssh)
        self.assertEqual(heights, [])
        self.assertEqual(text, "")

    def test_the_widevine_box_wins_over_playreadys(self):
        # TVNZ+'s manifests list PlayReady's init data first and Widevine's second;
        # the Widevine licence server only accepts its own system's box, so the
        # selection has to look at the system id inside each box.
        import base64
        import struct

        def pssh_box(sysid_hex, data=b""):
            body = b"\x00\x00\x00\x00" + bytes.fromhex(sysid_hex) \
                + struct.pack(">I", len(data)) + data
            return struct.pack(">I", 8 + len(body)) + b"pssh" + body

        pr = pssh_box("9a04f07998404286ab92e65be0885f95", b"WRMHEADER-ish")
        wv = pssh_box("edef8ba979d64acea3c827dcd51d21ed", b"\x12\x10" + b"k" * 16)
        mpd = (b'<MPD><Period><AdaptationSet mimeType="video/mp4">'
               b'<cenc:pssh>' + base64.b64encode(pr) + b'</cenc:pssh>'
               b'<cenc:pssh>' + base64.b64encode(wv) + b'</cenc:pssh>'
               b'<Representation id="1" height="1080" bandwidth="1"></Representation>'
               b'</AdaptationSet></Period></MPD>')
        pssh, heights, text = rr.mpd_pssh_and_heights("https://x.mpd", None, mpd.decode())
        self.assertEqual(pssh, base64.b64encode(wv).decode())
        self.assertEqual(heights, [1080])

    def test_without_a_widevine_box_the_first_pssh_still_wins(self):
        import base64
        import struct

        def pssh_box(sysid_hex, data=b""):
            body = b"\x00\x00\x00\x00" + bytes.fromhex(sysid_hex) \
                + struct.pack(">I", len(data)) + data
            return struct.pack(">I", 8 + len(body)) + b"pssh" + body

        pr = pssh_box("9a04f07998404286ab92e65be0885f95", b"WRMHEADER-ish")
        mpd = (b'<MPD><Period><AdaptationSet mimeType="video/mp4">'
               b'<cenc:pssh>' + base64.b64encode(pr) + b'</cenc:pssh>'
               b'<Representation id="1" height="1080" bandwidth="1"></Representation>'
               b'</AdaptationSet></Period></MPD>')
        pssh, heights, text = rr.mpd_pssh_and_heights("https://x.mpd", None, mpd.decode())
        self.assertEqual(pssh, base64.b64encode(pr).decode())

class DohTests(unittest.TestCase):
    """When the system resolver refuses a name (filtered networks, some VPN tunnels),
    the app falls back to public DoH - over IP-literal endpoints, so it can't recurse."""

    def setUp(self):
        self._cache = dict(ripper.net._doh_cache)
        self.addCleanup(ripper.net._doh_cache.clear)
        self.addCleanup(ripper.net._doh_cache.update, self._cache)
        self.addCleanup(setattr, ripper.net, "_doh_query", ripper.net._doh_query)

    def test_the_doh_endpoints_are_ip_literals(self):
        for template in ripper.net._DOH_RESOLVERS:
            host = template.split("//", 1)[1].split("/", 1)[0]
            self.assertRegex(host, r"^\d+\.\d+\.\d+\.\d+$")

    def test_doh_resolve_uses_the_second_resolver_when_the_first_dies(self):
        calls = []
        ripper.net._doh_query = lambda template, host: calls.append(template) or (
            [] if "1.1.1.1" in template else ["1.2.3.4", "5.6.7.8"])
        self.assertEqual(ripper.net.doh_resolve("blocked.example"), ["1.2.3.4", "5.6.7.8"])
        self.assertEqual(ripper.net.doh_resolve("blocked.example"), ["1.2.3.4", "5.6.7.8"])
        self.assertEqual(len(calls), 2)  # the second ask came from the cache

    def test_nxdomain_is_cached_so_the_resolvers_arent_hammered(self):
        calls = []
        ripper.net._doh_query = lambda template, host: calls.append(1) or []
        self.assertEqual(ripper.net.doh_resolve("gone.example"), [])
        self.assertEqual(ripper.net.doh_resolve("gone.example"), [])
        self.assertEqual(len(calls), 2)

    def test_blank_or_busy_lookups_answer_nothing(self):
        self.assertEqual(ripper.net.doh_resolve(""), [])
        self.assertEqual(ripper.net.doh_resolve(None), [])
        ripper.net._doh_local.busy = True
        try:
            self.assertEqual(ripper.net.doh_resolve("x.example"), [])
        finally:
            ripper.net._doh_local.busy = False

    def test_three_threads_resolving_at_once_all_get_answers(self):
        barrier = threading.Barrier(3)

        def fake(template, host):
            barrier.wait(timeout=5)
            return ["10.0.0." + host.split(".")[0].lstrip("t")]
        ripper.net._doh_query = fake
        results = {}

        def work(n):
            results[n] = ripper.net.doh_resolve("t%d.example" % n)
        ts = [threading.Thread(target=work, args=(n,)) for n in (1, 2, 3)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=15)
        self.assertEqual(results, {1: ["10.0.0.1"], 2: ["10.0.0.2"], 3: ["10.0.0.3"]})

    def test_re_entry_on_the_same_thread_answers_nothing_without_a_lookup(self):
        seen, nested = [], []

        def fake(template, host):
            seen.append(host)
            if host == "outer.example":
                nested.append(ripper.net.doh_resolve("inner.example"))
                return ["1.2.3.4"]
            return ["9.9.9.9"]
        ripper.net._doh_query = fake
        self.assertEqual(ripper.net.doh_resolve("outer.example"), ["1.2.3.4"])
        self.assertEqual(nested, [[]])
        self.assertEqual(seen, ["outer.example"])
        self.assertNotIn("inner.example", ripper.net._doh_cache)

    def test_the_fallback_is_logged_once_per_session(self):
        import socket as socket_mod
        real_orig, real_resolve = ripper.net._doh_state["orig"], ripper.net.doh_resolve
        self.addCleanup(ripper.net._doh_state.__setitem__, "orig", real_orig)
        self.addCleanup(setattr, ripper.net, "doh_resolve", real_resolve)
        self.addCleanup(ripper.net._doh_state.__setitem__, "noted",
                        ripper.net._doh_state.get("noted"))
        self.addCleanup(ripper.net._doh_state.__setitem__, "log",
                        ripper.net._doh_state.get("log"))

        def refused(host, port, *a, **kw):
            raise socket_mod.gaierror(11001, "lookup failed")
        ripper.net._doh_state["orig"] = refused
        ripper.net._doh_state["noted"] = False
        lines = []
        ripper.net.set_doh_log(lines.append)
        ripper.net.doh_resolve = lambda host: ["203.0.113.9"]
        socket_mod.getaddrinfo("one.example", 443)
        socket_mod.getaddrinfo("two.example", 443)
        self.assertEqual(len(lines), 1)
        self.assertIn("DNS", lines[0])

    def test_doh_fallback_setting_defaults_on_and_off_uninstalls_it(self):
        import socket as socket_mod
        self.assertIs(ripper.paths.DEFAULTS["doh_fallback"], True)
        self.addCleanup(ripper.net.set_doh_fallback, True)
        self.assertTrue(ripper.net._doh_state["on"])
        ripper.net.set_doh_fallback(False)
        self.assertFalse(ripper.net._doh_state["on"])
        self.assertIs(socket_mod.getaddrinfo, ripper.net._doh_state["orig"])
        ripper.net.set_doh_fallback(True)
        self.assertTrue(ripper.net._doh_state["on"])
        self.assertEqual(getattr(socket_mod.getaddrinfo, "__module__", ""), "ripper.net")

    def test_the_workaround_setting_is_wired_into_the_app_and_settings_dialog(self):
        import inspect
        import ripper.gui.dialogs
        import ripper.gui.updates
        src = inspect.getsource(ripper.gui.dialogs.DialogsMixin.settings_dialog)
        self.assertIn("Work around blocked DNS", src)
        self.assertIn('self.v["doh_fallback"]', src)
        self.assertIn("_doh_changed", src)
        self.assertIn("set_doh_fallback", inspect.getsource(rr.App.__init__))
        self.assertIn("set_doh_log", inspect.getsource(rr.App.__init__))
        self.assertIn("set_doh_fallback", inspect.getsource(ripper.update.headless_update))

    def test_a_failed_lookup_falls_back_to_doh(self):
        import socket as socket_mod
        real_orig, real_resolve = ripper.net._doh_state["orig"], ripper.net.doh_resolve
        self.addCleanup(ripper.net._doh_state.__setitem__, "orig", real_orig)
        self.addCleanup(setattr, ripper.net, "doh_resolve", real_resolve)
        def refused(host, port, *a, **kw):
            raise socket_mod.gaierror(11001, "lookup failed")
        ripper.net._doh_state["orig"] = refused
        ripper.net.doh_resolve = lambda host: ["203.0.113.9"]
        answer = socket_mod.getaddrinfo("blocked.example", 443)
        self.assertEqual(answer[0][4][0], "203.0.113.9")
        self.assertEqual(answer[0][4][1], 443)

    def test_a_dohless_failure_still_raises(self):
        import socket as socket_mod
        real_orig, real_resolve = ripper.net._doh_state["orig"], ripper.net.doh_resolve
        self.addCleanup(ripper.net._doh_state.__setitem__, "orig", real_orig)
        self.addCleanup(setattr, ripper.net, "doh_resolve", real_resolve)
        def refused(host, port, *a, **kw):
            raise socket_mod.gaierror(11001, "lookup failed")
        ripper.net._doh_state["orig"] = refused
        ripper.net.doh_resolve = lambda host: []
        with self.assertRaises(socket_mod.gaierror):
            socket_mod.getaddrinfo("still-broken.example", 443)

    def test_a_working_resolver_is_untouched(self):
        import socket
        real_orig = ripper.net._doh_state["orig"]
        asked = []
        self.addCleanup(ripper.net._doh_state.__setitem__, "orig", real_orig)
        def fine(host, port, *a, **kw):
            asked.append(host)
            return real_orig(host, port, *a, **kw)
        ripper.net._doh_state["orig"] = fine
        socket.getaddrinfo("localhost", 0)
        self.assertEqual(asked, ["localhost"])

class MpdManifestPatienceTests(unittest.TestCase):
    """The rig flaps in bursts lasting minutes, and a request that slips out
    misrouted answers 403 - one unlucky moment must not fail a whole item as
    'no PSSH'. The manifest fetch waits it out while an NZ connection is set;
    without one, a 403 stays the definitive geo-wall it always was."""

    def setUp(self):
        self.mpd = (b'<MPD mediaPresentationDuration="PT1S"><Period>'
                    b'<AdaptationSet mimeType="video/mp4">'
                    b'<Representation id="1" height="1080" bandwidth="1" '
                    b'cenc:default_KID="b5f357ba-36cd-5d5d-bbc1-883140fd46a1">'
                    b'</Representation></AdaptationSet></Period></MPD>')
        ripper.nz.set_nz_proxy("")
        self.addCleanup(ripper.nz.set_nz_proxy, "")
        real_sleep = rr.time.sleep
        self.addCleanup(setattr, rr.time, "sleep", real_sleep)
        rr.time.sleep = lambda s: None

    def _run_with(self, opener):
        real_open_site = ripper.net.open_site
        self.addCleanup(open_site_everywhere(real_open_site))
        open_site_everywhere(opener)
        return rr.mpd_pssh_and_heights(
            "https://vod-origin-cdn.cms-api.tvnz.co.nz/x.mpd",
            "https://www.tvnz.co.nz/player/x", None)

    def test_a_misrouted_403_is_waited_out_while_the_nz_connection_is_set(self):
        import base64
        import urllib.error
        calls = []

        class FakeReply:
            def __init__(self, body): self.body = body
            def read(self): return self.body
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def flaky(req, timeout, *a, **kw):
            calls.append(1)
            if len(calls) < 3:
                raise urllib.error.HTTPError(req.full_url, 403, "forbidden", {}, io.BytesIO(b""))
            return FakeReply(self.mpd)

        ripper.nz.set_nz_proxy("http://127.0.0.1:18163")
        pssh, heights, text = self._run_with(flaky)
        self.assertEqual(len(calls), 3)
        self.assertIn(b"pssh", base64.b64decode(pssh))
        self.assertEqual(heights, [1080])
        self.assertTrue(text.startswith("<MPD"))

    def test_a_403_stays_final_without_an_nz_connection(self):
        import urllib.error
        calls = []

        def walled(req, timeout, *a, **kw):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 403, "forbidden", {}, io.BytesIO(b""))

        pssh, heights, text = self._run_with(walled)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(pssh)
        self.assertEqual(heights, [])
        self.assertEqual(text, "")

    def test_a_404_is_final_even_with_the_nz_connection(self):
        import urllib.error
        calls = []

        def gone(req, timeout, *a, **kw):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 404, "gone", {}, io.BytesIO(b""))

        ripper.nz.set_nz_proxy("http://127.0.0.1:18163")
        pssh, _heights, _text = self._run_with(gone)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(pssh)

    def test_dropped_connections_get_more_patience(self):
        import base64
        import http.client
        calls = []

        class FakeReply:
            def __init__(self, body): self.body = body
            def read(self): return self.body
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def flaky(req, timeout, *a, **kw):
            calls.append(1)
            if len(calls) < 5:
                raise http.client.IncompleteRead(b"ab", 10)
            return FakeReply(self.mpd)

        pssh, heights, _text = self._run_with(flaky)
        self.assertEqual(len(calls), 5)
        self.assertIn(b"pssh", base64.b64decode(pssh))
        self.assertEqual(heights, [1080])

class SegmentRetryWaitTests(unittest.TestCase):
    """TVNZ+'s edge refuses an exit IP for a stretch after a burst of segment
    requests (pass-6/7: a couple of MB of HD segments, then every connection
    403s for minutes while the licence endpoint stays fine), and the tunnel
    cuts surfaces as SSL EOFs, resets - which OpenSSL on Windows reports as
    the bizarre "[Errno 2] No such file or directory" - and hung-up bodies.
    Both families get real patience; a definitive answer only a breath."""

    def test_a_403_and_connection_failures_wait_twenty_seconds(self):
        import http.client
        e = urllib.error.HTTPError("https://x", 403, "forbidden", {}, io.BytesIO(b""))
        self.assertEqual(rr._segment_retry_wait(e), 20.0)
        self.assertEqual(rr._segment_retry_wait(OSError(2, "no such file")), 20.0)
        self.assertEqual(rr._segment_retry_wait(
            urllib.error.URLError(ssl.SSLEOFError(1, "eof"))), 20.0)
        self.assertEqual(rr._segment_retry_wait(
            http.client.RemoteDisconnected("hung up")), 20.0)

    def test_other_4xx_wait_three(self):
        e = urllib.error.HTTPError("https://x", 404, "gone", {}, io.BytesIO(b""))
        self.assertEqual(rr._segment_retry_wait(e), 3.0)

    def test_a_parse_failure_stays_quick(self):
        self.assertEqual(rr._segment_retry_wait(ValueError("bad box")), 3.0)
