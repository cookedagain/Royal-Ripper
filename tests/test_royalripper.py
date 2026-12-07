#!/usr/bin/env python3
"""Unit tests for the pure helpers in royalripper.py - no network, no window, stdlib only.

Run from the repo root:   python tests\\test_royalripper.py
or:                       python -m unittest discover -s tests -p "test_*.py"
"""
import builtins
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import royalripper as rr  # noqa: E402

MANIFEST = "https://manifest.prod.boltdns.net/manifest/vos/v1/abc/manifest.mpd"
LICENCE = "https://manifest.prod.boltdns.net/license/v1/cenc/widevine/abc"


def playback_object(src=MANIFEST, licence=LICENCE, widevine=True):
    systems = {"com.widevine.alpha": {"license_url": licence}} if widevine else {}
    return {"src": src, "key_systems": systems}


class BoltUrlTests(unittest.TestCase):
    def test_accepts_manifest_and_licence_hosts(self):
        self.assertTrue(rr.bolt_url(MANIFEST, "/manifest/"))
        self.assertTrue(rr.bolt_url(LICENCE, "/license/v1/cenc/widevine/"))

    def test_rejects_http_userinfo_wrong_host_wrong_path(self):
        self.assertFalse(rr.bolt_url("http://manifest.prod.boltdns.net/manifest/x", "/manifest/"))
        self.assertFalse(rr.bolt_url("https://user:pw@manifest.prod.boltdns.net/manifest/x", "/manifest/"))
        self.assertFalse(rr.bolt_url("https://evil.example/manifest/x", "/manifest/"))
        self.assertFalse(rr.bolt_url("https://manifest.prod.boltdns.net/other", "/manifest/"))

    def test_empty_and_broken_urls_are_false_not_crashes(self):
        self.assertFalse(rr.bolt_url("", "/manifest/"))
        self.assertFalse(rr.bolt_url(None, "/manifest/"))
        self.assertFalse(rr.bolt_url("https://[", "/manifest/"))


class ProtectedSourceTests(unittest.TestCase):
    def page_data(self, src=MANIFEST, licence=LICENCE, widevine=True):
        return {"media": {"sources": [playback_object(src, licence, widevine)],
                          "text_tracks": [{"url": "https://example.com/captions.vtt", "lang": "en"}]}}

    def test_finds_the_playback_object(self):
        self.assertEqual(rr._find_protected_source(self.page_data()),
                         playback_object())

    def test_needs_the_widevine_key_system(self):
        self.assertIsNone(rr._find_protected_source(self.page_data(widevine=False)))

    def test_rejects_non_boltdns_src_and_licence(self):
        self.assertIsNone(rr._find_protected_source(self.page_data(src="https://evil.example/x.mpd")))
        self.assertIsNone(rr._find_protected_source(self.page_data(licence="https://evil.example/lic")))

    def test_finds_text_tracks_sibling(self):
        tt = rr._find_text_tracks(self.page_data())
        self.assertEqual(tt, [{"url": "https://example.com/captions.vtt", "lang": "en"}])
        self.assertIsNone(rr._find_text_tracks({"a": {"b": 1}}))

    def test_scans_json_and_html_dumps(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "playback.dump"), "w", encoding="utf-8") as f:
                json.dump(self.page_data(), f)
            found, tt = rr.protected_source_from_pages(tmp)
            self.assertEqual(found, playback_object())
            self.assertEqual(len(tt), 1)
        with tempfile.TemporaryDirectory() as tmp:
            html = ('<html><script>var p=' + json.dumps(playback_object(), separators=(",", ":"))
                    + ';</script></html>')
            with open(os.path.join(tmp, "page.html"), "w", encoding="utf-8") as f:
                f.write(html)
            found, tt = rr.protected_source_from_pages(tmp)
            self.assertEqual(found, playback_object())
            self.assertEqual(tt, [])
        with tempfile.TemporaryDirectory() as tmp:  # nothing usable -> (None, [])
            self.assertEqual(rr.protected_source_from_pages(tmp), (None, []))


class SevenRenditionsTests(unittest.TestCase):
    def behaviour_url(self, behaviour):
        return ("https://manifest.prod.boltdns.net/dash/live-baseurl/bccenc/x/manifest.mpd"
                "?behavior_id=" + behaviour)

    def test_passthrough_off_7plus(self):
        m = self.behaviour_url("site")
        self.assertEqual(rr.seven_renditions(m, "https://9now.com.au/x"), m)

    def test_rewrites_to_the_browser_behaviour(self):
        m = self.behaviour_url("site")
        want = m.replace("behavior_id=", "behavior_id=" + rr.SEVEN_BROWSER_BEHAVIOUR, 1)
        self.assertEqual(rr.seven_renditions(m, "https://7plus.com.au/show"), want)

    def test_keeps_an_existing_browser_behaviour(self):
        m = self.behaviour_url(rr.SEVEN_BROWSER_BEHAVIOUR)
        self.assertEqual(rr.seven_renditions(m, "https://7plus.com.au/show"), m)

    def test_keeps_non_enc_manifests_untouched(self):
        m = "https://manifest.prod.boltdns.net/dash/plain/x/manifest.mpd?behavior_id=site"
        self.assertEqual(rr.seven_renditions(m, "https://7plus.com.au/show"), m)


class HexOrB64Tests(unittest.TestCase):
    def test_hex_passthrough_lowercased(self):
        self.assertEqual(rr._hex_or_b64("00BA0A7853FD423C90EDEA64D5EBA61B"),
                         "00ba0a7853fd423c90edea64d5eba61b")

    def test_64_hex_digits_accepted(self):
        h = "ab" * 32
        self.assertEqual(rr._hex_or_b64(h), h)

    def test_base64_decodes_to_hex(self):
        import base64
        raw = bytes(range(16))
        self.assertEqual(rr._hex_or_b64(base64.urlsafe_b64encode(raw).decode()), raw.hex())


class BuildAssetTests(unittest.TestCase):
    def test_version_resource_matches_app_version(self):
        text = rr._version_resource()
        self.assertIn(rr.VERSION, text)
        m = re.search(r"filevers=\(([^)]*)\)", text)
        self.assertEqual(len(m.group(1).split(",")), 4)

    def test_ico_structure(self):
        data = rr._icon_ico(sizes=(16, 32))
        self.assertEqual(struct.unpack("<HHH", data[:6]), (0, 1, 2))
        off = 6
        for s in (16, 32):
            w, h, _, _, planes, bits, size, img_off = struct.unpack("<BBBBHHII", data[off:off + 16])
            self.assertEqual((w, h, planes, bits), (s, s, 1, 32))
            img = data[img_off:img_off + size]
            self.assertEqual(len(img), size)
            self.assertEqual(struct.unpack("<I", img[:4])[0], 40)          # BITMAPINFOHEADER
            self.assertEqual(struct.unpack("<ii", img[4:12]), (s, s * 2))  # height doubles for the mask
            off += 16

    def test_crown_is_actually_drawn(self):
        data = rr._icon_ico(sizes=(32,))
        size = struct.unpack("<I", data[14:18])[0]
        px = data[22 + 40:22 + size]

        def at(x, y):
            i = (y * 32 + x) * 4
            return px[i + 3], px[i + 2], px[i + 1], px[i]  # alpha, R, G, B

        self.assertEqual(at(0, 0)[0], 0)            # corner stays transparent
        bg = at(16, 4)
        self.assertEqual(bg[0], 255)                # opaque background
        golds = sum(1 for y in range(32) for x in range(32)
                    if at(x, y)[1] > 200 and at(x, y)[2] > 150)
        self.assertGreater(golds, 100)              # the crown occupies a real area


class ProxyTests(unittest.TestCase):
    def setUp(self):
        rr.set_proxies("")
        self.addCleanup(rr.set_proxies, "")

    def test_parse_and_lookup(self):
        kept, problems = rr.set_proxies("# a comment\n"
                                        "tvnz.co.nz socks5://127.0.0.1:1080\n"
                                        "threenow.co.nz = http://192.168.1.20:8080\n")
        self.assertEqual((kept, problems), (2, []))
        self.assertEqual(rr.proxy_for("https://www.tvnz.co.nz/show/x"), "socks5://127.0.0.1:1080")
        self.assertEqual(rr.proxy_for("https://threenow.co.nz/live"), "http://192.168.1.20:8080")
        self.assertIsNone(rr.proxy_for("https://7plus.com.au/x"))

    def test_longest_suffix_wins(self):
        rr.set_proxies("co.nz http://a:1\nwww.tvnz.co.nz socks5://b:2")
        self.assertEqual(rr.proxy_for("https://www.tvnz.co.nz/x"), "socks5://b:2")
        self.assertEqual(rr.proxy_for("https://other.co.nz/x"), "http://a:1")

    def test_bad_lines_are_reported_not_crashes(self):
        kept, problems = rr.set_proxies("tvnz.co.nz\nlocalhost http://x:1\n"
                                        "tvnz.co.nz ftp://y:2\nok.tv http://z:1")
        self.assertEqual(kept, 1)
        self.assertEqual(len(problems), 3)
        self.assertEqual(rr.proxy_for("https://ok.tv/x"), "http://z:1")

    def test_build_args_injects_proxy(self):
        rr.set_proxies("tvnz.co.nz http://127.0.0.1:8080")
        args = rr.build_args("yt-dlp", "https://www.tvnz.co.nz/episode", dict(rr.DEFAULTS))
        i = args.index("--proxy")
        self.assertEqual(args[i + 1], "http://127.0.0.1:8080")
        self.assertNotIn("--proxy", rr.build_args("yt-dlp", "https://7plus.com.au/x",
                                                  dict(rr.DEFAULTS)))


class SecurityTests(unittest.TestCase):
    """Regression tests for the hardening added in 1.1.3 (no network, no window)."""

    def test_login_args_hide_password_from_argv(self):
        user, pw = "me@example.com", "secret 'quoted' pass"
        args = rr.login_args(user, pw)
        self.assertEqual(args, ["--config-location", args[1]])
        self.assertTrue(all(pw not in a and user not in a for a in args))
        try:
            with open(args[1], encoding="utf-8") as f:
                body = f.read()
            self.assertIn("--username=%s" % rr.shlex.quote(user), body)
            self.assertIn("--password=%s" % rr.shlex.quote(pw), body)
        finally:
            rr._sweep_login_configs(own=True)
        self.assertFalse(os.path.isfile(args[1]), "the sign-in config must be deleted")

    def test_sweep_keeps_fresh_files_and_removes_old_ones(self):
        fd, old = tempfile.mkstemp(prefix="RoyalRipper-login-999-", suffix=".conf")
        os.close(fd)
        fd, fresh = tempfile.mkstemp(prefix="RoyalRipper-login-999-", suffix=".conf")
        os.close(fd)
        two_days_ago = rr.time.time() - 48 * 3600
        os.utime(old, (two_days_ago, two_days_ago))
        try:
            rr._sweep_login_configs(own=False)
            self.assertFalse(os.path.exists(old), "a day-old sign-in config must be swept")
            self.assertTrue(os.path.exists(fresh), "a fresh sign-in config must be kept")
        finally:
            for p in (old, fresh):
                if os.path.exists(p):
                    os.remove(p)

    def test_scrub_hides_proxy_logins_and_passwords(self):
        self.assertEqual(rr.scrub("https://user:secret@proxy.example:8080/w"), "https://[login]@proxy.example:8080/w")
        self.assertEqual(rr.scrub("--password hunter2"), "--password [removed]")
        self.assertEqual(rr.scrub("--password=hunter2"), "--password=[removed]")
        self.assertEqual(rr.scrub("--username bob"), "--username [removed]")
        self.assertIn("[email]", rr.scrub("write to me@example.com now"))
        self.assertEqual(rr.scrub("nothing to hide"), "nothing to hide")

    def test_mask_args_still_stars_account_values(self):
        self.assertEqual(rr.mask_args(["--username", "u", "--password", "p", "url"]),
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
            rr.extract_zip_safe(z, dest)
            self.assertEqual(open(os.path.join(dest, "a", "b.txt"), encoding="utf-8").read(), "hello")
            self.assertEqual(open(os.path.join(dest, "c.txt"), encoding="utf-8").read(), "world")

    def test_extract_zip_safe_rejects_traversal_and_absolute_paths(self):
        with tempfile.TemporaryDirectory() as d:
            for bad in (("../evil.txt", "x"), ("a/../../evil.txt", "x"), ("C:/evil.txt", "x"),
                        ("/abs.txt", "x")):
                z = self.make_zip([bad], d)
                with self.assertRaises(RuntimeError, msg=bad):
                    rr.extract_zip_safe(z, os.path.join(d, "out"))
                self.assertFalse(os.path.exists(os.path.join(d, "evil.txt")))

    def test_extract_zip_safe_rejects_zip_bombs_by_declared_size(self):
        with tempfile.TemporaryDirectory() as d:
            z = self.make_zip([("big.txt", "x" * 100)], d)
            with self.assertRaises(RuntimeError):
                rr.extract_zip_safe(z, os.path.join(d, "out"), max_total=10)

    def test_checksum_from_sumfile(self):
        h = "a" * 64
        self.assertEqual(rr.checksum_from_sumfile("u", "x.zip", fetcher=lambda u, timeout=30: "%s  x.zip\n" % h), h)
        self.assertEqual(rr.checksum_from_sumfile("u", "x.zip", fetcher=lambda u, timeout=30: "%s *x.zip" % h.upper()), h)
        self.assertEqual(rr.checksum_from_sumfile("u", "x.zip", fetcher=lambda u, timeout=30: h), h)
        self.assertIsNone(rr.checksum_from_sumfile("u", "other.zip", fetcher=lambda u, timeout=30: "%s  x.zip\n" % h))
        self.assertIsNone(rr.checksum_from_sumfile("u", "x.zip", fetcher=lambda u, timeout=30: "nothex  x.zip\n"))
        self.assertIsNone(rr.checksum_from_sumfile("u", "x.zip", fetcher=lambda u, timeout=30: (_ for _ in ()).throw(OSError())))

    def test_sha_check(self):
        self.assertTrue(rr._sha_check("a" * 64, "a" * 64, "thing"))
        with self.assertRaises(RuntimeError):
            rr._sha_check("a" * 64, "b" * 64, "thing")
        self.assertFalse(rr._sha_check("a" * 64, "b" * 64, "thing", strict=False))

    def test_pins_files_are_well_formed(self):
        for pins in (rr._PYINSTALLER_PINS, rr._PYWIDEVINE_PINS):
            for line in pins.strip().splitlines():
                if line.startswith("--hash="):
                    self.assertRegex(line, r"^--hash=sha256:[0-9a-f]{64}$")
                else:
                    self.assertRegex(line, r"^[\w.-]+==[\d.]+(?: --hash=sha256:[0-9a-f]{64})+$")
        self.assertIn("pywidevine==1.9.0", rr._PYWIDEVINE_PINS)
        self.assertIn("construct==2.8.8", rr._PYWIDEVINE_PINS)
        self.assertRegex(rr.SEVENZIP_SHA256, r"^[0-9a-f]{64}$")

    def test_defender_exclusion_is_gone(self):
        self.assertFalse(hasattr(rr, "defender_exclusion_command"))
        src = open(os.path.join(BASE, "royalripper.py"), encoding="utf-8").read()
        self.assertNotIn("Add-MpPreference", src)
        self.assertNotIn("-ExclusionPath", src)

    def test_version_bumped(self):
        self.assertEqual(rr.VERSION, "1.1.8")


class ShowListingTests(unittest.TestCase):
    """The show-page readers added so search results and channel tests can list episodes."""

    def setUp(self):
        self._saved = (rr._api_json, rr.fetch_text)
        for name, fn in zip(("_api_json", "fetch_text"), self._saved):
            self.addCleanup(setattr, rr, name, fn)

    # -- routing ------------------------------------------------------------
    def test_show_urls_route_to_their_reader(self):
        for rx, url in ((rr.SEVENPLUS_SHOW, "https://7plus.com.au/home-and-away"),
                        (rr.SEVENPLUS_SHOW, "http://7plus.com.au/big-brother/"),
                        (rr.NINENOW_SHOW, "https://www.9now.com.au/a-current-affair"),
                        (rr.SBS_SHOW, "https://www.sbs.com.au/ondemand/tv-program/insight"),
                        (rr.SBS_SHOW, "https://www.sbs.com.au/ondemand/tv-series/alone-australia"),
                        (rr.IVIEW_SHOW, "https://iview.abc.net.au/show/gardening-australia")):
            self.assertRegex(url, rx, url)

    def test_episode_urls_do_not_route(self):
        for rx, url in ((rr.SEVENPLUS_SHOW, "https://7plus.com.au/home-and-away?episode-id=HAAW39-100"),
                        (rr.NINENOW_SHOW, "https://www.9now.com.au/a-current-affair/season-2026/episode-266"),
                        (rr.SBS_SHOW, "https://www.sbs.com.au/ondemand/video/2449014339963"),
                        (rr.SBS_SHOW, "https://www.sbs.com.au/ondemand/tv-program/insight/2449014339963"),
                        (rr.IVIEW_SHOW, "https://iview.abc.net.au/video/RA2505V016S00"),
                        (rr.SBS_SHOW, "https://www.sbs.com.au/ondemand")):
            self.assertIsNone(rx.search(url), url)

    def test_index_pages_yield_empty_lists_not_crashes(self):
        rr._api_json = lambda url, headers=None, timeout=15: (_ for _ in ()).throw(OSError("404"))
        self.assertEqual(rr.sevenplus_episodes("shows", lambda t: None), [])

    # -- 7plus --------------------------------------------------------------
    def test_sevenplus_episodes_from_cdn_content(self):
        rr._api_json = lambda url, headers=None, timeout=15: {
            "title": "Home and Away", "items": [
                {"title": "Ep 2 - 03 Dec", "contentLink": {"url": "/home-and-away?episode-id=HAAW39-104"}},
                {"title": "Ep 1 - 02 Dec", "contentLink": {"url": "/home-and-away?episode-id=HAAW39-103"}},
                {"title": "dup", "contentLink": "/home-and-away?episode-id=HAAW39-104"},
                {"title": "no id", "contentLink": "/home-and-away"},
            ]}
        eps = rr.sevenplus_episodes("home-and-away", lambda t: None)
        self.assertEqual([e[1] for e in eps],
                         ["https://7plus.com.au/home-and-away?episode-id=HAAW39-104",
                          "https://7plus.com.au/home-and-away?episode-id=HAAW39-103"])
        self.assertEqual(eps[0][0], "Ep 2 - 03 Dec")

    def test_sevenplus_survives_a_failed_fetch(self):
        def boom(url, headers=None, timeout=15):
            raise OSError("offline")
        rr._api_json = boom
        logs = []
        self.assertEqual(rr.sevenplus_episodes("x", logs.append), [])
        self.assertTrue(logs)

    # -- 9Now ---------------------------------------------------------------
    def test_ninenow_episodes_from_tv_series_api(self):
        rr._api_json = lambda url, headers=None, timeout=15: {
            "data": {"getTvSeriesPage": {"sections": {"content": {"tabs": [{"cards": [
                {"primaryTitle": {"metadata": [{"text": "Saturday 5 December"}]},
                 "primaryActions": [{"onClick": [{"data": {"a": "my-show/season-2026/episode-266"}}]}]},
                {"primaryTitle": {"metadata": [{"text": "Friday 4 December"}]},
                 "primaryActions": [{"onClick": [{"data": {"a": "my-show/season-2026/episode-265"}}]}]},
                {"primaryTitle": {"metadata": [{"text": "Stray slug"}]},
                 "primaryActions": [{"onClick": [{"data": {"a": "other-show/season-1/episode-1"}}]}]},
            ]}]}}}}}
        eps = rr.ninenow_episodes("my-show", lambda t: None)
        self.assertEqual(eps, [("Saturday 5 December", "https://www.9now.com.au/my-show/season-2026/episode-266"),
                               ("Friday 4 December", "https://www.9now.com.au/my-show/season-2026/episode-265")])

    def test_ninenow_finds_slugs_outside_cards(self):
        rr._api_json = lambda url, headers=None, timeout=15: {
            "misc": {"latest": "my-show/season-3/episode-9"}}
        eps = rr.ninenow_episodes("my-show", lambda t: None)
        self.assertEqual(eps, [("episode-9", "https://www.9now.com.au/my-show/season-3/episode-9")])

    # -- SBS ----------------------------------------------------------------
    def test_sbs_episodes_via_search_then_catalogue(self):
        calls = []

        def fake(url, headers=None, timeout=15):
            calls.append(url)
            if "content-search" in url:
                self.assertEqual(headers.get("x-api-key"), rr.SBS_API_KEY)
                return {"items": [{"entityType": "TV_SERIES", "slug": "my-show", "id": "uuid-1"},
                                  {"entityType": "TV_SERIES", "slug": "not-it", "id": "uuid-2"}]}
            return {"seasons": [{"episodes": [{"mpxMediaID": 2172633667830, "title": "Fired Up"},
                                              {"mpxMediaID": 2172633667831, "title": "Unforced Error"}]},
                                {"episodes": [{"mpxMediaID": 2172633667829, "title": "The Drop"}]}]}

        rr._api_json = fake
        eps = rr.sbs_episodes("tv-series", "my-show", lambda t: None)
        self.assertEqual(eps, [("Fired Up", "https://www.sbs.com.au/ondemand/video/2172633667830"),
                               ("Unforced Error", "https://www.sbs.com.au/ondemand/video/2172633667831"),
                               ("The Drop", "https://www.sbs.com.au/ondemand/video/2172633667829")])
        self.assertEqual(len(calls), 2)
        self.assertIn("/tv-series/uuid-1", calls[1])

    def test_sbs_falls_back_to_tv_programs_for_programmes(self):
        def fake(url, headers=None, timeout=15):
            if "content-search" in url:
                return {"items": [{"entityType": "TV_PROGRAM", "slug": "insight", "id": "uuid-9"}]}
            if "/tv-series/uuid-9" in url:
                raise OSError("404")
            return {"featured": {"mpxMediaID": "2449014339963", "title": "Insight"}}

        rr._api_json = fake
        logs = []
        eps = rr.sbs_episodes("tv-program", "insight", logs.append)
        self.assertEqual(eps, [("Insight", "https://www.sbs.com.au/ondemand/video/2449014339963")])

    def test_sbs_returns_empty_for_an_unknown_slug(self):
        rr._api_json = lambda url, headers=None, timeout=15: {"items": []}
        self.assertEqual(rr.sbs_episodes("tv-series", "who-is-this", lambda t: None), [])

    # -- iView --------------------------------------------------------------
    def test_iview_show_episodes_scrape_video_ids_and_titles(self):
        rr.fetch_text = lambda url, headers=None, timeout=30: (
            '<html><a href="/video/RA2505V016S00">1</a><a href="/video/RA2505V015S00">2</a>'
            '<a href="/video/RA2505V014S00">3</a>'
            '<script>{\\"items\\":[{\\"id\\":\\"RA2505V016S00\\",\\"key\\":\\"item-x\\",'
            '\\"title\\":\\"Gardening Australia\\",\\"subtitle\\":\\"Episode 16 Helping Hands\\"},'
            '{\\"id\\":\\"RA2505V015S00\\",\\"key\\":\\"item-y\\",'
            '\\"title\\":\\"Gardening Australia\\",\\"subtitle\\":\\"\\"},'
            '{\\"id\\":\\"RA2505V014S00\\",\\"key\\":\\"item-z\\",\\"title\\":\\"Episode 14\\"}]}</script></html>')
        eps = rr.iview_show_episodes("gardening-australia", lambda t: None)
        self.assertEqual(eps, [("Episode 16 Helping Hands", "https://iview.abc.net.au/video/RA2505V016S00"),
                               ("Gardening Australia", "https://iview.abc.net.au/video/RA2505V015S00"),
                               ("Episode 14", "https://iview.abc.net.au/video/RA2505V014S00")])

    def test_iview_show_deduplicates_video_ids(self):
        rr.fetch_text = lambda url, headers=None, timeout=30: (
            '<a href="/video/RA1">a</a><a href="/video/RA1">b</a><a href="/video/RA2">c</a>')
        eps = rr.iview_show_episodes("x", lambda t: None)
        self.assertEqual([e[1] for e in eps],
                         ["https://iview.abc.net.au/video/RA1", "https://iview.abc.net.au/video/RA2"])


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
        """Drive rr.open_url with a fake registry, Firefox and process spawner."""
        popen_calls = []

        def default_popen(*a, **k):
            popen_calls.append(a)
            return True

        class FakeSubprocess:
            DEVNULL = -3
            Popen = staticmethod(popen or default_popen)

        class FakeWebbrowser:
            open = staticmethod(lambda u: popen_calls.append(("webbrowser", u)) or True)

        saved = (rr.firefox_exe, rr.subprocess, rr.webbrowser, rr.IS_WIN)
        self.addCleanup(setattr, rr, "firefox_exe", saved[0])
        self.addCleanup(setattr, rr, "subprocess", saved[1])
        self.addCleanup(setattr, rr, "webbrowser", saved[2])
        self.addCleanup(setattr, rr, "IS_WIN", saved[3])
        rr.firefox_exe = lambda: firefox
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
        return rr.open_url(url), popen_calls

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


def _mkbox(typ, payload):
    return struct.pack(">I", 8 + len(payload)) + typ + payload


def _mkfull(typ, flags, version, payload):
    return _mkbox(typ, bytes([version]) + flags.to_bytes(3, "big") + payload)


KID = bytes(range(16))


def _mk_init(track_id=1, iv_size=8):
    """A minimal encrypted init segment: one encv (avc1) and one enca (mp4a) track."""
    def entry(fourcc, fresh):
        tenc = _mkfull(b"tenc", 0, 1, bytes([1, iv_size]) + KID)
        sinf = _mkbox(b"sinf", _mkbox(b"schi", tenc))
        return _mkbox(fourcc, b"\x00" * 6 + b"\x00\x01" + _mkbox(b"frma", fresh) + sinf)

    def trak(tid, fourcc, fresh):
        tkhd = _mkfull(b"tkhd", 3, 0, b"\x00" * 8 + struct.pack(">I", tid) + b"\x00" * 60)
        stsd = _mkfull(b"stsd", 0, 0, struct.pack(">I", 1) + entry(fourcc, fresh))
        return _mkbox(b"trak", tkhd + _mkbox(b"mdia", _mkbox(b"minf", _mkbox(b"stbl", stsd))))

    return _mkbox(b"moov", trak(track_id, b"encv", b"avc1") + trak(track_id + 1, b"enca", b"mp4a"))


def _mk_seg(track_id, samples, shorten_mdat=0):
    """A minimal media segment: moof(traf(tfhd+trun+senc)) + mdat.

    samples: [(iv8, subs_or_None, payload)] where subs are (clear, protected) pairs.
    |shorten_mdat| trims the mdat payload to break the sizes-sum check on purpose.
    """
    sizes = [len(p) for _iv, _subs, p in samples]
    payload = b"".join(p for _iv, _subs, p in samples)[:sum(sizes) - shorten_mdat]
    tfhd = _mkfull(b"tfhd", 0, 0, struct.pack(">I", track_id))
    trun = _mkfull(b"trun", 0x201, 0, struct.pack(">I", len(samples))
                   + struct.pack(">i", 0) + b"".join(struct.pack(">I", s) for s in sizes))
    senc = _mkfull(b"senc", 2, 0, struct.pack(">I", len(samples)) + b"".join(
        iv + (struct.pack(">H", len(subs))
              + b"".join(struct.pack(">HI", c, p) for c, p in subs) if subs is not None
              else struct.pack(">H", 0))
        for iv, subs, _p in samples))
    traf = _mkbox(b"traf", tfhd + trun + senc)
    moof = _mkbox(b"moof", traf)
    # trun's data_offset points from the moof start to the mdat payload
    doff = len(moof) + 8
    trun = _mkfull(b"trun", 0x201, 0, struct.pack(">I", len(samples)) + struct.pack(">i", doff)
                   + b"".join(struct.pack(">I", s) for s in sizes))
    traf = _mkbox(b"traf", tfhd + trun + senc)
    moof = _mkbox(b"moof", traf)
    return moof + _mkbox(b"mdat", payload)


MPD_URL = "https://manifest.prod.boltdns.net/manifest/vos/v1/abc/manifest.mpd?fastly_token=tok123"
MPD = """<?xml version="1.0" encoding="utf-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" mediaPresentationDuration="PT1M">
 <Period>
  <BaseURL>https://cdn.example.com/media/v1/dash/live/cenc/1/2/</BaseURL>
  <AdaptationSet mimeType="video/mp4">
   <SegmentTemplate timescale="25" duration="50" startNumber="0"
    initialization="$RepresentationID$/init.m4f" media="$RepresentationID$/1x/segment$Number$.m4f"/>
   <Representation id="v720" height="720" bandwidth="2000000"/>
   <Representation id="v1080" height="1080" bandwidth="4000000"/>
  </AdaptationSet>
  <AdaptationSet mimeType="audio/mp4">
   <SegmentTemplate timescale="48000" duration="96000" startNumber="1"
    initialization="$RepresentationID$/init.m4f" media="$RepresentationID$/1x/segment$Number$.m4f"/>
   <Representation id="a128" bandwidth="128000"/>
  </AdaptationSet>
 </Period>
</MPD>
"""


class IsoSecsTests(unittest.TestCase):
    def test_reference_durations(self):
        self.assertAlmostEqual(rr._iso_secs("PT43M14.840S"), 2594.84, places=3)
        self.assertEqual(rr._iso_secs("PT2H"), 7200.0)
        self.assertEqual(rr._iso_secs("PT1M"), 60.0)
        self.assertEqual(rr._iso_secs("PT1H30M5.5S"), 5405.5)
        self.assertEqual(rr._iso_secs("PT90S"), 90.0)

    def test_nonsense_is_zero_not_crashes(self):
        for junk in ("", None, "P1D", "garbage", "PT"):
            self.assertEqual(rr._iso_secs(junk), 0.0, junk)


class MpdTracksTests(unittest.TestCase):
    def test_parses_both_tracks_and_counts(self):
        t = rr._mpd_tracks(MPD_URL, MPD)
        self.assertIsNotNone(t)
        vids = [x for x in t["tracks"] if x["kind"] == "video"]
        auds = [x for x in t["tracks"] if x["kind"] == "audio"]
        self.assertEqual(len(vids), 1)
        self.assertEqual(len(auds), 1)
        v, a = vids[0], auds[0]
        self.assertEqual(sorted(r[1] for r in v["reps"]), [720, 1080])
        self.assertEqual((v["segdur"], v["timescale"]), (50, 25))
        self.assertEqual((a["segdur"], a["timescale"]), (96000, 48000))
        self.assertEqual((v["start"], a["start"]), (0, 1))
        self.assertEqual(t["duration"], 60.0)
        # exactly 60 s of both: 1500/50 and 2880000/96000
        self.assertEqual(-(-int(round(60 * v["timescale"])) // v["segdur"]), 30)
        self.assertEqual(-(-int(round(60 * a["timescale"])) // a["segdur"]), 30)

    def test_url_fills_templates_tokens_and_number_width(self):
        t = rr._mpd_tracks(MPD_URL, MPD)
        v = [x for x in t["tracks"] if x["kind"] == "video"][0]
        init = rr._dash_url(v, "v720")
        self.assertEqual(init, "https://cdn.example.com/media/v1/dash/live/cenc/1/2/"
                               "v720/init.m4f?fastly_token=tok123")
        seg = rr._dash_url(v, "v720", 5)
        self.assertEqual(seg, "https://cdn.example.com/media/v1/dash/live/cenc/1/2/"
                              "v720/1x/segment5.m4f?fastly_token=tok123")
        self.assertNotIn("$", seg)

    def test_number_width_directive(self):
        t = {"base": "https://cdn.example.com/x/", "token": "",
             "init_t": "$RepresentationID$/init.m4f",
             "media_t": "$RepresentationID$/seg$Number%04d$.m4f",
             "timescale": 1, "segdur": 1, "start": 1, "reps": []}
        self.assertEqual(rr._dash_url(t, "v1", 5), "https://cdn.example.com/x/v1/seg0005.m4f")

    def test_timeline_and_missing_duration_fall_back_to_none(self):
        tl = MPD.replace('<Representation id="v720"', '<SegmentTimeline/><Representation id="v720"', 1)
        self.assertIsNone(rr._mpd_tracks(MPD_URL, tl))
        self.assertIsNone(rr._mpd_tracks(MPD_URL, re.sub(r' mediaPresentationDuration="[^"]*"', "", MPD)))
        self.assertIsNone(rr._mpd_tracks(MPD_URL, ""))
        self.assertIsNone(rr._mpd_tracks(MPD_URL, None))


class Fmp4TrackTests(unittest.TestCase):
    def setUp(self):
        self.init = _mk_init(track_id=1, iv_size=8)

    def test_init_track_reads_tenc(self):
        track, iv_size, kid = rr._init_track(self.init, b"encv")
        self.assertEqual(track, 1)
        self.assertEqual(iv_size, 8)
        self.assertEqual(kid, KID.hex())
        audio, _ivs, _kid = rr._init_track(self.init, b"enca")
        self.assertEqual(audio, 2)

    def test_clear_init_renames_and_strips_signalling(self):
        clear = rr._clear_init(self.init)
        self.assertNotIn(b"encv", clear)
        self.assertNotIn(b"enca", clear)
        self.assertNotIn(b"sinf", clear)
        self.assertNotIn(b"tenc", clear)
        self.assertIn(b"avc1", clear)
        self.assertIn(b"mp4a", clear)
        # box sizes still chain exactly to the end
        o = 0
        while o + 8 <= len(clear):
            size = struct.unpack(">I", clear[o:o + 4])[0]
            self.assertGreaterEqual(size, 8)
            self.assertLessEqual(o + size, len(clear))
            o += size
        self.assertEqual(o, len(clear))
        with self.assertRaises(ValueError):
            rr._init_track(clear, b"encv")
        with self.assertRaises(ValueError):
            rr._init_track(clear, b"enca")

    def test_clear_init_is_idempotent(self):
        once = rr._clear_init(self.init)
        self.assertEqual(rr._clear_init(once), once)

    def test_segment_samples_match_the_built_truth(self):
        samples = [(b"IVIVIVIV", [(4, 16)], bytes(range(4)) + bytes(16)),
                   (b"JUJUJUJU", None, bytes(12)),
                   (b"KAKAKAKA", [(0, 10)], bytes(10))]
        seg = _mk_seg(1, samples)
        got = rr._segment_samples(seg, 1, 0)  # iv_size 0: forces the auto-detect
        self.assertIsNotNone(got)
        self.assertEqual(len(got), len(samples))
        # the first sample sits at the mdat payload start; the rest follow contiguously
        moof_end = [b.end for b in rr._boxes(seg, 0, len(seg)) if b.type == b"moof"][0]
        mdat_body = [b.body for b in rr._boxes(seg, moof_end, len(seg)) if b.type == b"mdat"][0]
        off = mdat_body
        for (iv, subs, payload), (goff, gsize, giv, gsubs) in zip(samples, got):
            self.assertEqual(goff, off)
            self.assertEqual(gsize, len(payload))
            self.assertEqual(giv, iv)
            self.assertEqual([tuple(x) for x in (gsubs or [])], [tuple(x) for x in (subs or [])])
            self.assertEqual(seg[goff:goff + gsize], payload)
            off += gsize
        self.assertEqual(off, len(seg))  # the samples tile the whole mdat payload

    def test_segment_samples_skip_other_tracks_and_reject_bad_mdat(self):
        samples = [(b"IVIVIVIV", None, bytes(12))]
        seg = _mk_seg(1, samples)
        self.assertEqual(rr._segment_samples(seg, 555, 0), [])
        self.assertIsNone(rr._segment_samples(_mk_seg(1, samples, shorten_mdat=3), 1, 0))
        self.assertFalse(rr._segment_samples(b"", 1, 0))  # no moofs at all


class InstallSelfCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = self.tmp.name
        for attr in ("INSTALL_CHECK_FILE", "APP_UPDATE_DIR"):
            self.addCleanup(setattr, rr, attr, getattr(rr, attr))
        rr.INSTALL_CHECK_FILE = os.path.join(self.base, "bin", ".install-check.json")
        rr.APP_UPDATE_DIR = os.path.join(self.base, "bin", ".app-update")
        marker = "rem RoyalRipper-bat-version: %s\r\n" % rr.VERSION
        self.ship("RoyalRipper.bat", "@echo off\r\n" + marker)
        self.ship("Update RoyalRipper.bat", "@echo off\r\n" + marker)
        self.ship("RoyalRipper-AV-fix.bat", "@echo off\r\n")
        self.ship("bin/engines/yt-dlp-iView-beta.exe", "MZ-iView")
        self.ship("bin/engines/yt-dlp-modified.exe", "MZ-mod")
        self.ship("bin/yt-dlp-plugins/sbsfix2026/source.json", "{}")
        self.ship("bin/yt-dlp-plugins/sbsfix2026/yt_dlp_plugins/extractor/sbsfix.py", "x = 1")
        self.engines_file = os.path.join(self.base, "engines.json")
        with open(self.engines_file, "w", encoding="utf-8") as f:
            json.dump(rr.DEFAULT_ENGINES, f)

    def ship(self, rel, text):
        p = os.path.join(self.base, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def path(self, rel):
        return os.path.join(self.base, *rel.split("/"))

    def test_healthy_install_passes_offline_and_marks_itself_checked(self):
        self.assertTrue(rr._install_check_due())
        notes = []
        rr.install_selfcheck(notes.append, base=self.base)
        self.assertEqual(notes, ["The installation looks complete (v%s)." % rr.VERSION])
        self.assertFalse(rr._install_check_due())

    def test_corrupt_state_files_are_kept_as_broken_and_reset(self):
        self.ship("settings.json", "{ not json")
        self.ship("queue.json", "[")
        self.ship("engines.json", "}}}")
        notes = rr.install_selfcheck(lambda t: None, base=self.base)
        self.assertTrue(os.path.exists(self.path("settings.json.broken")))
        self.assertTrue(os.path.exists(self.path("queue.json.broken")))
        self.assertFalse(os.path.exists(self.path("settings.json")))
        with open(self.engines_file, encoding="utf-8") as f:
            self.assertEqual(json.load(f), rr.DEFAULT_ENGINES)
        self.assertEqual(sum("didn't parse" in n for n in notes), 3)

    def test_zero_byte_tool_stub_is_deleted(self):
        os.makedirs(self.path("bin"), exist_ok=True)
        stub = self.path("bin/yt-dlp" + rr.EXE)
        open(stub, "wb").close()
        notes = rr.install_selfcheck(lambda t: None, base=self.base)
        self.assertFalse(os.path.exists(stub))
        self.assertTrue(any("0-byte" in n and "yt-dlp" in n for n in notes))

    def test_old_launcher_is_replaced_from_the_release_tag(self):
        self.ship("RoyalRipper.bat", "@echo off\r\nrem RoyalRipper-bat-version: 1.1.0\r\n")
        fetched = []

        def fake_fetch(url, dest, log):
            fetched.append(url)
            with open(dest, "w", encoding="utf-8", newline="") as f:
                f.write("@echo off\r\nrem RoyalRipper-bat-version: %s\r\n" % rr.VERSION)

        self.addCleanup(setattr, rr, "fetch", rr.fetch)
        rr.fetch = fake_fetch
        notes = []
        rr.install_selfcheck(notes.append, base=self.base)
        self.assertEqual(len(fetched), 1)
        self.assertIn("/v%s/RoyalRipper.bat" % rr.VERSION, fetched[0])
        with open(self.path("RoyalRipper.bat"), encoding="utf-8") as f:
            self.assertIn("rem RoyalRipper-bat-version: %s" % rr.VERSION, f.read())
        self.assertTrue(os.path.exists(self.path("RoyalRipper.bat.bak")))
        self.assertTrue(any("was from an older version" in n for n in notes))

    def test_missing_engine_is_restored_from_the_release_zip(self):
        os.remove(self.path("bin/engines/yt-dlp-modified.exe"))

        def fake_gh_json(url):
            self.assertIn("/releases/tags/v%s" % rr.VERSION, url)
            return {"assets": [
                {"name": "RoyalRipper-v%s.zip" % rr.VERSION,
                 "browser_download_url": "https://example/RoyalRipper-v%s.zip" % rr.VERSION},
                {"name": "SHA256SUMS.txt", "browser_download_url": "https://example/SHA256SUMS.txt"}]}

        def fake_fetch(url, dest, log):
            with zipfile.ZipFile(dest, "w") as z:
                z.writestr("RoyalRipper/bin/engines/yt-dlp-modified.exe", "MZ-fixed")

        self.addCleanup(setattr, rr, "gh_json", rr.gh_json)
        self.addCleanup(setattr, rr, "fetch", rr.fetch)
        self.addCleanup(setattr, rr, "checksum_from_sumfile", rr.checksum_from_sumfile)
        rr.gh_json, rr.fetch = fake_gh_json, fake_fetch
        rr.checksum_from_sumfile = lambda *a, **k: None
        notes = []
        rr.install_selfcheck(notes.append, base=self.base)
        with open(self.path("bin/engines/yt-dlp-modified.exe"), "rb") as f:
            self.assertEqual(f.read(), b"MZ-fixed")
        self.assertTrue(any("restored bin/engines/yt-dlp-modified.exe" in n for n in notes))


class RetryAndVerifyTests(unittest.TestCase):
    def test_transient_error_classification(self):
        lock = ("yt-dlp: error: PermissionError: [WinError 32] The process cannot access the file "
                "because it is being used by another process: video.temp.mp4")
        self.assertTrue(rr.FILELOCK_TEXT.search(lock))
        for t in ("Connection reset by peer", "HTTP Error 503: Service Unavailable",
                  "<urlopen error timed out>", "getaddrinfo failed"):
            self.assertTrue(rr.NET_RETRY_TEXT.search(t), t)
        self.assertFalse(rr.NET_RETRY_TEXT.search(lock))
        self.assertFalse(rr.FILELOCK_TEXT.search("Connection reset by peer"))
        self.assertTrue(rr.SBS_REGISTERED_TEXT.search(
            "This video is only available for registered users"))
        self.assertFalse(rr.SBS_REGISTERED_TEXT.search(lock))

    def test_verify_media_without_ffprobe_is_silent(self):
        self.addCleanup(setattr, rr, "tool_path", rr.tool_path)
        rr.tool_path = lambda name: None
        self.assertEqual(rr.verify_media(["x.mp4", "y.mkv"]), [])

    def test_verify_media_flags_broken_and_missing_files(self):
        self.addCleanup(setattr, rr, "tool_path", rr.tool_path)
        rr.tool_path = lambda name: r"C:\definitely\not\here\ffprobe.exe"
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "broken.mkv")
            with open(p, "wb") as f:
                f.write(b"not a video at all")
            thumb = os.path.join(tmp, "art.jpg")
            open(thumb, "wb").close()
            bad = rr.verify_media([p, os.path.join(tmp, "gone.mp4"), thumb])
        self.assertEqual([os.path.basename(b) for b in bad], ["broken.mkv", "gone.mp4"])

    def test_verify_media_passes_a_real_file(self):
        ffmpeg = rr.tool_path("ffmpeg")
        if not ffmpeg:
            self.skipTest("no local ffmpeg")
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "ok.mp4")
            r = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                                "-f", "lavfi", "-i", "testsrc=duration=1:size=128x72:rate=10",
                                "-f", "lavfi", "-i", "sine=duration=1", "-c:v", "libx264",
                                "-c:a", "aac", "-shortest", out], capture_output=True)
            if r.returncode != 0:
                self.skipTest("ffmpeg couldn't make a test file")
            self.assertEqual(rr.verify_media([out]), [])


class LogNoiseTests(unittest.TestCase):
    def test_iview_hls_subtitle_warning_is_dropped(self):
        warning = ("WARNING: [abc.net.au:iview] Ignoring subtitle tracks found in the HLS manifest; "
                   "if any subtitle tracks are missing, please report this issue")
        self.assertTrue(rr.is_noisy_warning(warning))
        for kept in ("WARNING: Ignoring something else entirely", "ERROR: [iview] geo-blocked",
                     "Note: the site thinks this connection is outside Australia.",
                     "Ignoring subtitle tracks found in the DASH manifest"):
            self.assertFalse(rr.is_noisy_warning(kept))


if __name__ == "__main__":
    unittest.main(verbosity=2)
