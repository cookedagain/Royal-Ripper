#!/usr/bin/env python3
"""Unit tests for the pure helpers in royalripper.py - no network, no window, stdlib only.

Run from the repo root:   python tests\\test_royalripper.py
or:                       python -m unittest discover -s tests -p "test_*.py"
"""
import builtins
import contextlib
import hashlib
import http.client
import io
import json
import glob
import os
import platform
import re
import shutil
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
import zipfile
from types import SimpleNamespace

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _rr_src():
    """royalripper.py's source with the gui package's sources appended (in loader
    order): the App class lives in ripper/gui/*.py since the split, so wiring
    tests that scan the app's source must see the mixin modules too."""
    parts = []
    with open(os.path.join(BASE, "royalripper.py"), encoding="utf-8") as f:
        parts.append(f.read())
    for name in ("window", "queue", "dialogs", "search", "pick", "plugins",
                 "library", "updates", "__init__"):
        p = os.path.join(BASE, "ripper", "gui", name + ".py")
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                parts.append(f.read())
    return "\n".join(parts)
sys.path.insert(0, BASE)

import royalripper as rr  # noqa: E402
import ripper  # noqa: E402  (patch targets: ripper.<module>.NAME, see SplitGuards)
import ripper.paths  # noqa: E402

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

    def test_the_loose_finder_accepts_any_https_pair(self):
        """A DRM title on iView/SBS carries its own manifest + licence hosts - the bolt
        guard would turn the protected route away before it ever tried."""
        loose = playback_object("https://iview-vod.akamaized.net/x/stream.mpd",
                                "https://lic.iview.abc.net.au/widevine")
        self.assertIsNone(rr._find_protected_source(loose))  # strict (default) keeps bolt only
        self.assertEqual(rr._find_protected_source(loose, strict=False), loose)

    def test_the_loose_finder_still_demands_https_and_a_licence(self):
        for src, lic in (("http://iview-vod.akamaized.net/x.mpd", "https://l.example/wv"),
                         ("https://iview-vod.akamaized.net/x.mpd", "http://l.example/wv")):
            self.assertIsNone(rr._find_protected_source(
                playback_object(src, lic), strict=False))

    def test_the_page_scan_falls_back_to_the_loose_finder(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = {"player": {"sources": [playback_object(
                "https://sbs-vod.akamaized.net/x/manifest.mpd", "https://lic.sbs.com.au/wv")]}}
            with open(os.path.join(tmp, "playback.json"), "w", encoding="utf-8") as f:
                json.dump(data, f)
            found, tt = rr.protected_source_from_pages(tmp)
            self.assertEqual(found, data["player"]["sources"][0])
            self.assertEqual(tt, [])


class DrmSuspectTests(unittest.TestCase):
    def test_extractor_error_text_opens_the_route(self):
        self.assertTrue(rr.drm_suspect("ERROR: This video is DRM protected"))
        self.assertTrue(rr.drm_suspect("widevine licence refused"))
        self.assertTrue(rr.drm_suspect("ERROR: Requested format is not available"))

    def test_ordinary_failures_do_not(self):
        self.assertFalse(rr.drm_suspect(""))
        self.assertFalse(rr.drm_suspect(None))
        self.assertFalse(rr.drm_suspect("ERROR: unable to download webpage"))
        self.assertFalse(rr.drm_suspect("no video could be found"))


class PlainRouteDrmFallbackTests(unittest.TestCase):
    """A DRM-only title on a site with no recipe: the plain run fails with a DRM-shaped
    error, then the pack's protected (Widevine) route takes over with a bare recipe dict."""

    @staticmethod
    def make_app(code=1, lines=("ERROR: [x] 1: This video is DRM protected",)):
        calls = []

        def fake_run_recipe(exe, iid, item, rec, login):
            calls.append(rec)
            return "Done", 0

        app = SimpleNamespace(
            stop_flag=False, items={}, q=SimpleNamespace(put=lambda *a: None),
            log=lambda t: None, proc=None, item_lines=list(lines),
            _run_ytdlp=lambda args, iid, o, title=None: (code, 1),
            _run_recipe=fake_run_recipe)
        return app, calls

    def opts(self, **over):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        o = dict(rr.DEFAULTS, outdir=tmp)
        o.update(over)
        return o

    def run_item(self, app, url, o):
        return rr.App._run_item_with(app, "yt-dlp", "i1", {"url": url, "opts": o}, o, None)

    def test_a_drm_failure_hands_the_item_to_the_protected_route(self):
        app, calls = self.make_app()
        result = self.run_item(app, "https://www.nzonscreen.com/title/shes-a-mod-1964", self.opts())
        self.assertEqual(result, ("Done", 0))
        self.assertEqual(calls, [(None, {"name": "the DRM route"})])

    def test_non_drm_failures_download_the_plain_way_only(self):
        app, calls = self.make_app(lines=("ERROR: unable to download webpage",))
        result = self.run_item(app, "https://www.nzonscreen.com/title/shes-a-mod-1964", self.opts())
        self.assertEqual(result, ("Failed", 1))
        self.assertEqual(calls, [])

    def test_the_fallback_stays_off_when_recipes_are_switched_off(self):
        app, calls = self.make_app()
        result = self.run_item(app, "https://www.nzonscreen.com/title/shes-a-mod-1964",
                          self.opts(recipes=False))
        self.assertEqual(result, ("Failed", 1))
        self.assertEqual(calls, [])

    def test_recipe_sites_keep_their_own_route(self):
        app, calls = self.make_app()
        url = "https://7plus.com.au/shows/some-show/ep1"
        result = self.run_item(app, url, self.opts())
        self.assertEqual(result, ("Done", 0))
        self.assertEqual(calls, [ripper.sites.recipe_for(url)])

    def test_a_protected_route_dead_end_reports_the_plain_failure(self):
        app, calls = self.make_app()

        def dead_end(exe, iid, item, rec, login):
            calls.append(rec)
            raise ripper.sites.RecipeFallback("couldn't read the page")

        app._run_recipe = dead_end
        result = self.run_item(app, "https://www.nzonscreen.com/title/shes-a-mod-1964", self.opts())
        self.assertEqual(result, ("Failed", 1))
        self.assertEqual(len(calls), 1)


class SbsLdJsonTests(unittest.TestCase):
    SHOW_PAGE = ('<html><script type="application/ld+json">{"mainEntity":{"@type":"TVSeries",'
                 '"name":"Alone Australia","url":"https://www.sbs.com.au/ondemand/tv-series/alone-australia",'
                 '"containsSeason":['
                 '{"@type":"TVSeason","name":"Season 1","episode":['
                 '{"@type":"TVEpisode","name":"The Drop",'
                 '"url":"https://www.sbs.com.au/ondemand/tv-series/alone-australia/season-1/'
                 'alone-australia-s1-ep1/2172633667829"},'
                 '{"@type":"TVEpisode","name":"Fired Up",'
                 '"url":"https://www.sbs.com.au/ondemand/tv-series/alone-australia/season-1/'
                 'alone-australia-s1-ep2/2172633667830"}]},'
                 '{"@type":"TVSeason","name":"Season 2","episode":['
                 '{"@type":"TVEpisode","name":"Episode 1",'
                 '"url":"https://www.sbs.com.au/ondemand/tv-series/alone-australia/season-2/'
                 'alone-australia-s2-ep1/2314829379964"}]}]}}</script></html>')
    UNSEASONED = ('<html><script type="application/ld+json">{"mainEntity":{"@type":"TVSeries",'
                  '"name":"Insight","episode":['
                  '{"@type":"TVEpisode","name":"The Big Picture",'
                  '"url":"https://www.sbs.com.au/ondemand/tv-program/insight/2449014339963"},'
                  '{"@type":"TVEpisode","name":"Short one",'
                  '"url":"https://www.sbs.com.au/ondemand/tv-program/insight/2449"}]}}'
                  '</script></html>')

    def patch_open(self, fake):
        saved = ripper.net.open_site
        self.addCleanup(setattr, ripper.net, "open_site", saved)
        ripper.net.open_site = fake

    def patch_api(self, fake):
        saved = ripper.sites._api_json
        self.addCleanup(setattr, rr, "_api_json", saved)
        ripper.sites._api_json = fake

    def fake_page(self, body, calls):
        def fake(req, timeout=15):
            calls.append(req)
            return contextlib.nullcontext(type("R", (), {
                "read": lambda self: body.encode("utf-8"),
                "headers": {}})())
        return fake

    def test_episodes_come_off_the_show_pages_ldjson(self):
        """SBS retired the catalogue API (404) with their React site move - the show
        page's ld+json carries the same season tree with the same mpx ids."""
        calls, api_calls = [], []
        self.patch_api(lambda *a, **k: api_calls.append(a) or (_ for _ in ()).throw(
            AssertionError("the dead catalogue API was called")))
        self.patch_open(self.fake_page(self.SHOW_PAGE, calls))
        got = ripper.sites.sbs_episodes("tv-series", "alone-australia")
        self.assertEqual(got, [
            ("The Drop", "https://www.sbs.com.au/ondemand/video/2172633667829"),
            ("Fired Up", "https://www.sbs.com.au/ondemand/video/2172633667830"),
            ("Episode 1", "https://www.sbs.com.au/ondemand/video/2314829379964")])
        self.assertEqual(len(calls), 1)
        self.assertEqual(api_calls, [])  # never touches the retired API

    def test_the_show_page_wants_the_full_browser_header_set(self):
        calls = []
        self.patch_api(lambda *a, **k: None)
        self.patch_open(self.fake_page(self.SHOW_PAGE, calls))
        ripper.sites.sbs_episodes("tv-series", "alone-australia")
        lower = {k.lower(): v for k, v in calls[0].headers.items()}  # urllib title-cases
        self.assertIn("user-agent", lower)
        self.assertIn("accept", lower)
        self.assertIn("accept-language", lower)
        self.assertNotIn("accept-encoding", lower)  # urllib can't decompress brotli

    def test_unseasoned_shows_list_their_episodes_too(self):
        calls = []
        self.patch_api(lambda *a, **k: None)
        self.patch_open(self.fake_page(self.UNSEASONED, calls))
        got = ripper.sites.sbs_episodes("tv-program", "insight")
        # the short id fails the 10-14 digit guard; the real one stays
        self.assertEqual(got, [("The Big Picture", "https://www.sbs.com.au/ondemand/video/2449014339963")])

    def test_the_retired_catalogue_api_still_serves_as_the_fallback(self):
        calls = []
        self.patch_open(self.fake_page("<html><no ld+json here></html>", calls))

        def fake_api(url, headers=None, timeout=20):
            if "content-search" in url:
                return {"items": [{"entityType": "TV_SERIES", "slug": "alone-australia",
                                   "id": "f14d19b4-0000", "title": "Alone Australia"}]}
            return {"seasons": [{"episodes": [
                {"title": "The Drop", "mpxMediaID": 2172633667829},
                {"title": "Fired Up", "mpxMediaID": 2172633667830}]}]}

        self.patch_api(fake_api)
        got = ripper.sites.sbs_episodes("tv-series", "alone-australia")
        self.assertEqual(got, [
            ("The Drop", "https://www.sbs.com.au/ondemand/video/2172633667829"),
            ("Fired Up", "https://www.sbs.com.au/ondemand/video/2172633667830")])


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
        text = ripper.tools._version_resource()
        self.assertIn(rr.VERSION, text)
        m = re.search(r"filevers=\(([^)]*)\)", text)
        self.assertEqual(len(m.group(1).split(",")), 4)

    def test_ico_structure(self):
        data = ripper.tools._icon_ico(sizes=(16, 32))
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
        data = ripper.tools._icon_ico(sizes=(32,))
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
                                        "sbs.com.au socks5://127.0.0.1:1080\n"
                                        "abc.net.au = http://192.168.1.20:8080\n")
        self.assertEqual((kept, problems), (2, []))
        self.assertEqual(rr.proxy_for("https://www.sbs.com.au/show/x"), "socks5://127.0.0.1:1080")
        self.assertEqual(rr.proxy_for("https://iview.abc.net.au/live"), "http://192.168.1.20:8080")
        self.assertIsNone(rr.proxy_for("https://7plus.com.au/x"))

    def test_longest_suffix_wins(self):
        rr.set_proxies("com.au http://a:1\nwww.sbs.com.au socks5://b:2")
        self.assertEqual(rr.proxy_for("https://www.sbs.com.au/x"), "socks5://b:2")
        self.assertEqual(rr.proxy_for("https://other.com.au/x"), "http://a:1")

    def test_bad_lines_are_reported_not_crashes(self):
        kept, problems = rr.set_proxies("sbs.com.au\nlocalhost http://x:1\n"
                                        "sbs.com.au ftp://y:2\nok.tv http://z:1")
        self.assertEqual(kept, 1)
        self.assertEqual(len(problems), 3)
        self.assertEqual(rr.proxy_for("https://ok.tv/x"), "http://z:1")

    def test_build_args_injects_proxy(self):
        rr.set_proxies("sbs.com.au http://127.0.0.1:8080")
        args = ripper.jobs.build_args("yt-dlp", "https://www.sbs.com.au/episode", dict(rr.DEFAULTS))
        i = args.index("--proxy")
        self.assertEqual(args[i + 1], "http://127.0.0.1:8080")
        self.assertNotIn("--proxy", ripper.jobs.build_args("yt-dlp", "https://7plus.com.au/x",
                                                  dict(rr.DEFAULTS)))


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
            self.assertIn("--username=%s" % rr.shlex.quote(user), body)
            self.assertIn("--password=%s" % rr.shlex.quote(pw), body)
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
            ripper.tools.extract_zip_safe(z, dest)
            self.assertEqual(open(os.path.join(dest, "a", "b.txt"), encoding="utf-8").read(), "hello")
            self.assertEqual(open(os.path.join(dest, "c.txt"), encoding="utf-8").read(), "world")

    def test_extract_zip_safe_rejects_traversal_and_absolute_paths(self):
        with tempfile.TemporaryDirectory() as d:
            for bad in (("../evil.txt", "x"), ("a/../../evil.txt", "x"), ("C:/evil.txt", "x"),
                        ("/abs.txt", "x")):
                z = self.make_zip([bad], d)
                with self.assertRaises(RuntimeError, msg=bad):
                    ripper.tools.extract_zip_safe(z, os.path.join(d, "out"))
                self.assertFalse(os.path.exists(os.path.join(d, "evil.txt")))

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
        self.assertIsNone(ripper.tools.zip_member_parts("../evil.txt"))
        self.assertIsNone(ripper.tools.zip_member_parts("a/../../evil.txt"))
        self.assertIsNone(ripper.tools.zip_member_parts("a/../b.txt"))  # .. is rejected before normalizing
        self.assertIsNone(ripper.tools.zip_member_parts("C:/evil.txt"))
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
        self.assertEqual(rr.VERSION, "1.4.0")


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
        src = open(os.path.join(BASE, "tests", "test_royalripper.py"), encoding="utf-8").read()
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


class EngineDownloadTests(unittest.TestCase):
    """Engines are fetched into bin/engines on first run and SHA-256-checked strictly
    (the opaque exes are no longer committed to the repo)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = (rr.ENGINE_DIR, ripper.tools.ENGINE_DOWNLOADS, ripper.net.fetch, ripper.tools.sha256_of)
        rr.ENGINE_DIR = self.tmp
        self.fetched = []
        for name, val in zip(("ENGINE_DIR", "tools.ENGINE_DOWNLOADS", "net.fetch", "tools.sha256_of"), self.saved):
            mod, _, attr = name.rpartition(".")
            self.addCleanup(setattr, getattr(ripper, mod) if mod else rr, attr, val)

    def fake_fetch(self, data):
        def get(url, path, log):
            self.fetched.append(url)
            with open(path, "wb") as f:
                f.write(data)
        return get

    def test_missing_engine_is_downloaded_and_verified(self):
        data = b"MZ engine bytes"
        ripper.tools.ENGINE_DOWNLOADS = {"yt-dlp-modified.exe": ("https://x/e.exe", hashlib.sha256(data).hexdigest())}
        ripper.net.fetch, ripper.tools.sha256_of = self.fake_fetch(data), lambda p: hashlib.sha256(data).hexdigest()
        got = ripper.tools.ensure_engines(lambda t: None)
        self.assertEqual(got, ["yt-dlp-modified.exe"])
        self.assertEqual(self.fetched, ["https://x/e.exe"])
        with open(os.path.join(self.tmp, "yt-dlp-modified.exe"), "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "yt-dlp-modified.exe.download")))

    def test_checksum_mismatch_deletes_the_file_and_fails(self):
        ripper.tools.ENGINE_DOWNLOADS = {"yt-dlp-modified.exe": ("https://x/e.exe", "f" * 64)}
        ripper.net.fetch, ripper.tools.sha256_of = self.fake_fetch(b"something else"), lambda p: "a" * 64
        with self.assertRaises(RuntimeError) as cm:
            ripper.tools.ensure_engines(lambda t: None)
        self.assertIn("doesn't match the pinned checksum", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "yt-dlp-modified.exe")))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "yt-dlp-modified.exe.download")))

    def test_empty_url_means_supply_by_hand(self):
        ripper.tools.ENGINE_DOWNLOADS = {"yt-dlp-modified.exe": ("", "f" * 64)}
        notes = []
        got = ripper.tools.ensure_engines(notes.append)
        self.assertEqual(got, [])
        self.assertEqual(self.fetched, [])
        self.assertTrue(any("by hand" in n for n in notes))

    def test_an_engine_already_on_disk_is_not_downloaded_again(self):
        with open(os.path.join(self.tmp, "yt-dlp-modified.exe"), "wb") as f:
            f.write(b"already here")
        ripper.tools.ENGINE_DOWNLOADS = {"yt-dlp-modified.exe": ("https://x/e.exe", "f" * 64)}
        got = ripper.tools.ensure_engines(lambda t: None)
        self.assertEqual(got, [])
        self.assertEqual(self.fetched, [])

    def test_shipped_files_no_longer_include_the_engines(self):
        self.assertFalse([f for f in rr.SHIPPED_FILES if "/engines/" in f])
        self.assertIn("bin/engines/*.exe", open(os.path.join(BASE, ".gitignore"), encoding="utf-8").read())


class AvFixBatTests(unittest.TestCase):
    """The antivirus-fix launcher: file-only exceptions, quote-proof paths, a remove mode."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(BASE, "RoyalRipper-AV-fix.bat"), encoding="utf-8") as f:
            cls.text = f.read()

    def test_exceptions_name_the_exe_not_the_folder(self):
        self.assertIn("Add-MpPreference -ExclusionPath $env:RR_EXE", self.text)
        self.assertIn("Add-MpPreference -ExclusionProcess $env:RR_EXE", self.text)
        self.assertNotIn("ExclusionPath '%~dp0'", self.text)

    def test_paths_travel_as_environment_variables(self):
        self.assertIn('set "RR_EXE=%EXE%"', self.text)
        self.assertIn('set "RR_DIR=%~dp0"', self.text)

    def test_powershell_catch_uses_exit_1(self):
        self.assertIn("$_.Exception.Message); exit 1 }", self.text)
        self.assertNotIn("exit /b 1 }", self.text)

    def test_remove_mode_also_removes_the_old_folder_exclusion(self):
        self.assertIn('"%~1"=="remove"', self.text)
        self.assertIn("Remove-MpPreference -ExclusionPath $env:RR_EXE", self.text)
        self.assertIn("Remove-MpPreference -ExclusionProcess $env:RR_EXE", self.text)
        self.assertIn("Remove-MpPreference -ExclusionPath $env:RR_DIR", self.text)

    def test_tells_users_where_to_report_the_false_positive(self):
        self.assertIn("microsoft.com/wdsi/filesubmission", self.text)

    def test_every_bat_marker_matches_the_app_version(self):
        for name in os.listdir(BASE):
            if name.lower().endswith(".bat"):
                with open(os.path.join(BASE, name), encoding="utf-8", errors="replace") as f:
                    text = f.read()
                if "RoyalRipper-bat-version:" in text:
                    self.assertIn("rem RoyalRipper-bat-version: %s" % rr.VERSION, text, name)


class TenSeasonTests(unittest.TestCase):
    """Opt-in: a pasted 10 episode link queues its whole season (ten_season_of)."""

    def test_canonical_episode_link(self):
        self.assertEqual(
            ripper.sites.ten_season_of("https://10.com.au/wonderland/episodes/season-2/episode-6/tpv260715msfog"),
            "https://10.com.au/wonderland/episodes/season-2")

    def test_share_link_junk_is_dropped(self):
        for url in ("https://10.com.au/wonderland/episodes/season-2/episode-6/tpv260715msfog?cmp=share",
                    "https://10.com.au/wonderland/episodes/season-2/tpv260715msfog#top",
                    "https://10.com.au/wonderland/episodes/season-2/extra/still/junk"):
            self.assertEqual(ripper.sites.ten_season_of(url),
                             "https://10.com.au/wonderland/episodes/season-2", url)

    def test_uppercase_paths_are_normalised(self):
        self.assertEqual(
            ripper.sites.ten_season_of("https://10.com.au/Wonderland/Episodes/Season-2/Episode-6/Tpv260715MsFog"),
            "https://10.com.au/wonderland/episodes/season-2")

    def test_old_10play_host_maps_to_10(self):
        self.assertEqual(
            ripper.sites.ten_season_of("https://www.10play.com.au/wonderland/episodes/season-1/episode-1/tpv111111aaaaa"),
            "https://10.com.au/wonderland/episodes/season-1")

    def test_season_pages_and_shows_are_left_alone(self):
        for url in ("https://10.com.au/wonderland/episodes/season-2",
                    "https://10.com.au/wonderland/episodes/season-2/",
                    "https://10.com.au/wonderland",
                    "https://10.com.au/wonderland/episodes",
                    "https://10.com.au/live",
                    "https://10.com.au/wonderland/episodes/2024/episode-6/tpv260715msfog",
                    "https://7plus.com.au/home-and-away/episodes/season-2/episode-6"):
            self.assertIsNone(ripper.sites.ten_season_of(url), url)

    def test_schemeless_and_www_forms(self):
        self.assertEqual(
            ripper.sites.ten_season_of("www.10.com.au/wonderland/episodes/season-3/episode-1/tpv260715kbidu"),
            "https://10.com.au/wonderland/episodes/season-3")


class ShowListingTests(unittest.TestCase):
    """The show-page readers added so search results and channel tests can list episodes."""

    def setUp(self):
        self._saved = (ripper.sites._api_json, ripper.net.fetch_text)
        for name, fn in zip(("sites._api_json", "net.fetch_text"), self._saved):
            mod, _, attr = name.rpartition(".")
            obj = getattr(ripper, mod)
            self.addCleanup(setattr, obj, attr, fn)

    # -- routing ------------------------------------------------------------
    def test_show_urls_route_to_their_reader(self):
        for rx, url in ((ripper.sites.SEVENPLUS_SHOW, "https://7plus.com.au/home-and-away"),
                        (ripper.sites.SEVENPLUS_SHOW, "http://7plus.com.au/big-brother/"),
                        (ripper.sites.NINENOW_SHOW, "https://www.9now.com.au/a-current-affair"),
                        (ripper.sites.SBS_SHOW, "https://www.sbs.com.au/ondemand/tv-program/insight"),
                        (ripper.sites.SBS_SHOW, "https://www.sbs.com.au/ondemand/tv-series/alone-australia"),
                        (ripper.sites.IVIEW_SHOW, "https://iview.abc.net.au/show/gardening-australia")):
            self.assertRegex(url, rx, url)

    def test_episode_urls_do_not_route(self):
        for rx, url in ((ripper.sites.SEVENPLUS_SHOW, "https://7plus.com.au/home-and-away?episode-id=HAAW39-100"),
                        (ripper.sites.NINENOW_SHOW, "https://www.9now.com.au/a-current-affair/season-2026/episode-266"),
                        (ripper.sites.SBS_SHOW, "https://www.sbs.com.au/ondemand/video/2449014339963"),
                        (ripper.sites.SBS_SHOW, "https://www.sbs.com.au/ondemand/tv-program/insight/2449014339963"),
                        (ripper.sites.IVIEW_SHOW, "https://iview.abc.net.au/video/RA2505V016S00"),
                        (ripper.sites.SBS_SHOW, "https://www.sbs.com.au/ondemand")):
            self.assertIsNone(rx.search(url), url)

    def test_index_pages_yield_empty_lists_not_crashes(self):
        ripper.sites._api_json = lambda url, headers=None, timeout=15: (_ for _ in ()).throw(OSError("404"))
        self.assertEqual(ripper.sites.sevenplus_episodes("shows", lambda t: None), [])

    # -- 7plus --------------------------------------------------------------
    def test_sevenplus_episodes_from_cdn_content(self):
        ripper.sites._api_json = lambda url, headers=None, timeout=15: {
            "title": "Home and Away", "items": [
                {"title": "Ep 2 - 03 Dec", "contentLink": {"url": "/home-and-away?episode-id=HAAW39-104"}},
                {"title": "Ep 1 - 02 Dec", "contentLink": {"url": "/home-and-away?episode-id=HAAW39-103"}},
                {"title": "dup", "contentLink": "/home-and-away?episode-id=HAAW39-104"},
                {"title": "no id", "contentLink": "/home-and-away"},
            ]}
        eps = ripper.sites.sevenplus_episodes("home-and-away", lambda t: None)
        self.assertEqual([e[1] for e in eps],
                         ["https://7plus.com.au/home-and-away?episode-id=HAAW39-104",
                          "https://7plus.com.au/home-and-away?episode-id=HAAW39-103"])
        self.assertEqual(eps[0][0], "Ep 2 - 03 Dec")

    def test_sevenplus_survives_a_failed_fetch(self):
        def boom(url, headers=None, timeout=15):
            raise OSError("offline")
        ripper.sites._api_json = boom
        logs = []
        self.assertEqual(ripper.sites.sevenplus_episodes("x", logs.append), [])
        self.assertTrue(logs)

    # -- 9Now ---------------------------------------------------------------
    def test_ninenow_episodes_from_tv_series_api(self):
        ripper.sites._api_json = lambda url, headers=None, timeout=15: {
            "data": {"getTvSeriesPage": {"sections": {"content": {"tabs": [{"cards": [
                {"primaryTitle": {"metadata": [{"text": "Saturday 5 December"}]},
                 "primaryActions": [{"onClick": [{"data": {"a": "my-show/season-2026/episode-266"}}]}]},
                {"primaryTitle": {"metadata": [{"text": "Friday 4 December"}]},
                 "primaryActions": [{"onClick": [{"data": {"a": "my-show/season-2026/episode-265"}}]}]},
                {"primaryTitle": {"metadata": [{"text": "Stray slug"}]},
                 "primaryActions": [{"onClick": [{"data": {"a": "other-show/season-1/episode-1"}}]}]},
            ]}]}}}}}
        eps = ripper.sites.ninenow_episodes("my-show", lambda t: None)
        self.assertEqual(eps, [("Saturday 5 December", "https://www.9now.com.au/my-show/season-2026/episode-266"),
                               ("Friday 4 December", "https://www.9now.com.au/my-show/season-2026/episode-265")])

    def test_ninenow_finds_slugs_outside_cards(self):
        ripper.sites._api_json = lambda url, headers=None, timeout=15: {
            "misc": {"latest": "my-show/season-3/episode-9"}}
        eps = ripper.sites.ninenow_episodes("my-show", lambda t: None)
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

        ripper.sites._api_json = fake
        eps = ripper.sites.sbs_episodes("tv-series", "my-show", lambda t: None)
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

        ripper.sites._api_json = fake
        logs = []
        eps = ripper.sites.sbs_episodes("tv-program", "insight", logs.append)
        self.assertEqual(eps, [("Insight", "https://www.sbs.com.au/ondemand/video/2449014339963")])

    def test_sbs_returns_empty_for_an_unknown_slug(self):
        ripper.sites._api_json = lambda url, headers=None, timeout=15: {"items": []}
        self.assertEqual(ripper.sites.sbs_episodes("tv-series", "who-is-this", lambda t: None), [])

    # -- iView --------------------------------------------------------------
    def test_iview_show_episodes_scrape_video_ids_and_titles(self):
        ripper.net.fetch_text = lambda url, headers=None, timeout=30: (
            '<html><a href="/video/RA2505V016S00">1</a><a href="/video/RA2505V015S00">2</a>'
            '<a href="/video/RA2505V014S00">3</a>'
            '<script>{\\"items\\":[{\\"id\\":\\"RA2505V016S00\\",\\"key\\":\\"item-x\\",'
            '\\"title\\":\\"Gardening Australia\\",\\"subtitle\\":\\"Episode 16 Helping Hands\\"},'
            '{\\"id\\":\\"RA2505V015S00\\",\\"key\\":\\"item-y\\",'
            '\\"title\\":\\"Gardening Australia\\",\\"subtitle\\":\\"\\"},'
            '{\\"id\\":\\"RA2505V014S00\\",\\"key\\":\\"item-z\\",\\"title\\":\\"Episode 14\\"}]}</script></html>')
        eps = ripper.sites.iview_show_episodes("gardening-australia", lambda t: None)
        self.assertEqual(eps, [("Episode 16 Helping Hands", "https://iview.abc.net.au/video/RA2505V016S00"),
                               ("Gardening Australia", "https://iview.abc.net.au/video/RA2505V015S00"),
                               ("Episode 14", "https://iview.abc.net.au/video/RA2505V014S00")])

    def test_iview_show_deduplicates_video_ids(self):
        ripper.net.fetch_text = lambda url, headers=None, timeout=30: (
            '<a href="/video/RA1">a</a><a href="/video/RA1">b</a><a href="/video/RA2">c</a>')
        eps = ripper.sites.iview_show_episodes("x", lambda t: None)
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
        # a SegmentTimeline that isn't $Time$-addressed isn't downloadable on this
        # route: sets carrying one are skipped, and when none remain the route is out
        tl = MPD.replace('<Representation id="v720"', '<SegmentTimeline/><Representation id="v720"', 1)
        tl = tl.replace('<Representation id="a128"', '<SegmentTimeline/><Representation id="a128"', 1)
        self.assertIsNone(rr._mpd_tracks(MPD_URL, tl))
        self.assertIsNone(rr._mpd_tracks(MPD_URL, re.sub(r' mediaPresentationDuration="[^"]*"', "", MPD)))
        self.assertIsNone(rr._mpd_tracks(MPD_URL, ""))
        self.assertIsNone(rr._mpd_tracks(MPD_URL, None))

    # TVNZ+'s shape: $Time$ addressing off a SegmentTimeline, no duration attribute
    TIMELINE_MPD = (
        '<MPD mediaPresentationDuration="PT45M43.898333S" xmlns="urn:mpeg:dash:schema:mpd:2011">'
        '<Period>'
        '<AdaptationSet mimeType="video/mp4" contentType="video">'
        '<SegmentTemplate initialization="1777-output_cenc_dash_dref-$RepresentationID$.dash" '
        'media="1777-output_cenc_dash_dref-$RepresentationID$-$Time$.dash" timescale="600">'
        '<SegmentTimeline><S d="600" r="2" t="0"/><S d="1200"/><S d="600"/></SegmentTimeline>'
        '</SegmentTemplate>'
        '<Representation bandwidth="4000000" codecs="avc1.640028" height="1080" '
        'id="video=4000000" width="1920"/>'
        '<Representation bandwidth="800000" codecs="avc1.4D401F" height="360" '
        'id="video=800000" width="640"/>'
        '</AdaptationSet>'
        '<AdaptationSet mimeType="audio/mp4" contentType="audio">'
        '<SegmentTemplate initialization="a-$RepresentationID$.dash" '
        'media="a-$RepresentationID$-$Time$.dash" timescale="48000">'
        '<SegmentTimeline><S d="287744" r="2" t="768"/><S d="288768"/></SegmentTimeline>'
        '</SegmentTemplate>'
        '<Representation bandwidth="128000" codecs="mp4a.40.2" id="audio_eng=128000"/>'
        '</AdaptationSet>'
        '</Period></MPD>')

    def test_parses_segment_timeline_start_times(self):
        t = rr._mpd_tracks("https://cdn.example.tvnz.co.nz/v1/dash/h/index.mpd", self.TIMELINE_MPD)
        self.assertIsNotNone(t)
        v = [x for x in t["tracks"] if x["kind"] == "video"][0]
        a = [x for x in t["tracks"] if x["kind"] == "audio"][0]
        # r counts repeats after the first: d=600 r=2 is three segments, then d=1200, d=600
        self.assertEqual(v["times"], [0, 600, 1200, 1800, 3000])
        self.assertEqual(v["durs"], [600, 600, 600, 1200, 600])
        self.assertEqual(v["segdur"], 0)  # no duration attribute on this shape
        # the audio timeline re-anchors at t=768
        self.assertEqual(a["times"], [768, 288512, 576256, 864000])
        self.assertEqual(len(v["reps"]), 2)
        self.assertEqual(("base" in v, "media_t" in v), (True, True))

    def test_timeline_urls_substitute_time(self):
        t = rr._mpd_tracks("https://cdn.example.tvnz.co.nz/v1/dash/h/index.mpd", self.TIMELINE_MPD)
        v = [x for x in t["tracks"] if x["kind"] == "video"][0]
        init = rr._dash_url(v, "video=4000000")
        self.assertEqual(init, "https://cdn.example.tvnz.co.nz/v1/dash/h/"
                               "1777-output_cenc_dash_dref-video=4000000.dash")
        seg = rr._dash_url(v, "video=4000000", time_val=1800)
        self.assertEqual(seg, "https://cdn.example.tvnz.co.nz/v1/dash/h/"
                              "1777-output_cenc_dash_dref-video=4000000-1800.dash")
        self.assertNotIn("$", seg)

    def test_time_width_directive(self):
        t = {"base": "https://cdn.example.com/x/", "token": "",
             "init_t": "$RepresentationID$/init.m4f",
             "media_t": "$RepresentationID$/seg$Time%09d$.m4f",
             "timescale": 1, "segdur": 0, "start": 1, "reps": []}
        self.assertEqual(rr._dash_url(t, "v1", time_val=42),
                         "https://cdn.example.com/x/v1/seg000000042.m4f")

    def test_timeline_negative_repeat_runs_to_the_manifests_end(self):
        mpd = self.TIMELINE_MPD.replace(
            '<S d="600" r="2" t="0"/><S d="1200"/><S d="600"/>', '<S d="600" r="-1"/>')
        mpd = mpd.replace('mediaPresentationDuration="PT45M43.898333S"',
                          'mediaPresentationDuration="PT30S"')
        t = rr._mpd_tracks("https://cdn.example.tvnz.co.nz/v1/dash/h/index.mpd", mpd)
        v = [x for x in t["tracks"] if x["kind"] == "video"][0]
        # 30 s / 600 units at timescale 600 = 30 segments, the last starting at 17400
        self.assertEqual(len(v["times"]), 30)
        self.assertEqual(v["times"][-1], 17400)

    def test_timeline_mid_list_time_anchors(self):
        mpd = self.TIMELINE_MPD.replace(
            '<S d="600" r="2" t="0"/><S d="1200"/><S d="600"/>', '<S d="600"/><S d="600" t="9999"/>')
        t = rr._mpd_tracks("https://cdn.example.tvnz.co.nz/v1/dash/h/index.mpd", mpd)
        v = [x for x in t["tracks"] if x["kind"] == "video"][0]
        self.assertEqual(v["times"], [0, 9999])

    def test_audio_roles_are_recorded_for_main_vs_description(self):
        mpd = self.TIMELINE_MPD.replace(
            '<AdaptationSet mimeType="audio/mp4" contentType="audio">',
            '<AdaptationSet mimeType="audio/mp4" contentType="audio">'
            '<Role schemeIdUri="urn:mpeg:dash:role:2011" value="description"/>', 1)
        t = rr._mpd_tracks("https://cdn.example.tvnz.co.nz/v1/dash/h/index.mpd", mpd)
        auds = [x for x in t["tracks"] if x["kind"] == "audio"]
        self.assertEqual(auds[0]["role"], "description")
        v = [x for x in t["tracks"] if x["kind"] == "video"][0]
        self.assertEqual(v["role"], "")  # no Role element on the video set

    def test_empty_timeline_with_time_media_still_falls_back_to_none(self):
        mpd = self.TIMELINE_MPD.replace('<S d="600" r="2" t="0"/><S d="1200"/><S d="600"/>', "") \
                               .replace('<S d="287744" r="2" t="768"/><S d="288768"/>', "")
        self.assertIsNone(rr._mpd_tracks("https://cdn.example.tvnz.co.nz/v1/dash/h/index.mpd", mpd))


def _mk_sub_init(timescale=600):
    """A minimal wvtt init segment: moov > trak > mdia > mdhd carrying the timescale."""
    mdhd = _mkfull(b"mdhd", 0, 0, b"\x00" * 8 + struct.pack(">I", timescale)
                   + struct.pack(">I", 0) + b"\x00\x00" + b"\x00\x00")
    return _mkbox(b"moov", _mkbox(b"trak", _mkbox(b"mdia", mdhd)))


class MpdTextTracksTests(unittest.TestCase):
    """TVNZ+ carries its captions on their own wvtt adaptation set - the hosted
    route's subs step pulls that track when the playback data lists none."""

    TEXT_MPD = (
        '<MPD mediaPresentationDuration="PT13M59.213333S" xmlns="urn:mpeg:dash:schema:mpd:2011">'
        '<Period>'
        '<AdaptationSet mimeType="video/mp4" contentType="video">'
        '<SegmentTemplate initialization="v-$RepresentationID$.dash" '
        'media="v-$RepresentationID$-$Time$.dash" timescale="600">'
        '<SegmentTimeline><S d="600" r="1" t="0"/></SegmentTimeline></SegmentTemplate>'
        '<Representation bandwidth="4000000" codecs="avc1.640028" height="1080" '
        'id="video=4000000" width="1920"/>'
        '</AdaptationSet>'
        '<AdaptationSet codecs="wvtt" contentType="text" id="3" lang="en" '
        'mimeType="application/mp4">'
        '<SegmentTemplate initialization="s-$RepresentationID$.dash" '
        'media="s-$RepresentationID$-$Time$.dash" timescale="600">'
        '<SegmentTimeline><S d="600" r="2" t="0"/><S d="900"/></SegmentTimeline>'
        '</SegmentTemplate>'
        '<Representation bandwidth="1000" id="textstream_eng=1000"/>'
        '</AdaptationSet>'
        '</Period></MPD>')

    def test_text_track_is_parsed_with_its_language(self):
        t = rr._mpd_tracks("https://cdn.example.tvnz.co.nz/v1/dash/h/index.mpd", self.TEXT_MPD)
        subs = [x for x in t["tracks"] if x["kind"] == "text"]
        self.assertEqual(len(subs), 1)
        st = subs[0]
        self.assertEqual(st["lang"], "en")
        self.assertEqual([r[0] for r in st["reps"]], ["textstream_eng=1000"])
        # r counts repeats after the first: d=600 r=2 is three segments (0, 600,
        # 1200); the next entry has no t, so it continues from the cursor (1800)
        self.assertEqual(st["times"], [0, 600, 1200, 1800])

    def test_a_none_mpd_url_is_no_tracks(self):
        # fetch_dash_subs' caller hands over the protected route's own src; a
        # caller without an address gets None back, not a crash on the
        # fastly-token check (the failure rerun #6 died on).
        self.assertIsNone(rr._mpd_tracks(None, self.TEXT_MPD))

    def test_video_and_audio_parsing_is_untouched(self):
        t = rr._mpd_tracks("https://cdn.example.tvnz.co.nz/v1/dash/h/index.mpd", self.TEXT_MPD)
        vids = [x for x in t["tracks"] if x["kind"] == "video"]
        self.assertEqual(len(vids), 1)
        self.assertEqual(vids[0]["lang"], "")  # video sets carry no lang attribute

    def test_text_segment_urls_build_with_the_track_id(self):
        t = rr._mpd_tracks("https://cdn.example.tvnz.co.nz/v1/dash/h/index.mpd", self.TEXT_MPD)
        st = [x for x in t["tracks"] if x["kind"] == "text"][0]
        self.assertEqual(rr._dash_url(st, "textstream_eng=1000"),
                         "https://cdn.example.tvnz.co.nz/v1/dash/h/s-textstream_eng=1000.dash")
        seg = rr._dash_url(st, "textstream_eng=1000", time_val=600)
        self.assertEqual(seg, "https://cdn.example.tvnz.co.nz/v1/dash/h/"
                              "s-textstream_eng=1000-600.dash")
        self.assertNotIn("$", seg)


class WvttCuesTests(unittest.TestCase):
    """The wvtt sample decoder: vttc holds a cue, vtte ends one, a repeat of the
    same text keeps it on screen, tfhd's default_sample_size covers size-less
    truns, and tfdt's 64-bit base is absolute."""

    @staticmethod
    def seg(base, cues, default_size=None):
        """A wvtt media segment: moof(traf(tfhd+tfdt+trun)) + mdat.
        cues: [(kind, text, dur)] - kind b"vttc" (text bytes) or b"vtte".
        |default_size| switches to the size-less trun shape TVNZ+'s keep-alive
        segments use, with tfhd carrying default_sample_size."""
        chunks = [_mkbox(kind, _mkbox(b"payl", text) if kind == b"vttc" else b"")
                  for kind, text, _ in cues]
        payload = b"".join(chunks)
        if default_size is not None:
            tfhd = _mkfull(b"tfhd", 0x10, 0, struct.pack(">II", 1, default_size))
            trun_flags = 0x101  # durations only - sizes come from the tfhd default
            entries = b"".join(struct.pack(">I", d) for _k, _t, d in cues)
        else:
            tfhd = _mkfull(b"tfhd", 0x20, 0, struct.pack(">I", 1))
            trun_flags = 0x301  # durations + sizes (per-sample order: duration, size)
            entries = b"".join(struct.pack(">II", d, len(c))
                               for c, (_k, _t, d) in zip(chunks, cues))
        tfdt = _mkfull(b"tfdt", 0, 1, struct.pack(">Q", base))
        trun = _mkfull(b"trun", trun_flags, 0, struct.pack(">I", len(chunks))
                       + struct.pack(">i", 0) + entries)
        return _mkbox(b"moof", _mkbox(b"traf", tfhd + tfdt + trun)) \
            + _mkbox(b"mdat", payload)

    def test_cues_times_and_repeat_extension(self):
        data = _mk_sub_init(600) + self.seg(0, [
            (b"vttc", b"Hello", 1200), (b"vtte", b"", 600), (b"vttc", b"Bye", 600)])
        # the vtte at 1200 ticks closes "Hello"; "Bye" runs to the stream's end
        self.assertEqual(ripper.jobs._wvtt_cues(data), [(0, 2000, "Hello"), (3000, 4000, "Bye")])

    def test_a_repeated_cue_extends_instead_of_restarting(self):
        data = _mk_sub_init(600) + self.seg(0, [
            (b"vttc", b"- Argh!", 1104), (b"vttc", b"- Argh!", 96), (b"vtte", b"", 24)])
        self.assertEqual(ripper.jobs._wvtt_cues(data), [(0, 2000, "- Argh!")])

    def test_sizeless_truns_use_the_default_sample_size(self):
        data = _mk_sub_init(600) + self.seg(0, [(b"vttc", b"Hi", 1200)]) \
            + self.seg(1200, [(b"vtte", b"", 600), (b"vtte", b"", 600)], default_size=8)
        # the keep-alive segment's first vtte (64-bit tfdt base 1200) closes "Hi"
        self.assertEqual(ripper.jobs._wvtt_cues(data), [(0, 2000, "Hi")])

    def test_empty_cue_text_is_dropped(self):
        data = _mk_sub_init(600) + self.seg(0, [
            (b"vttc", b"A", 600), (b"vttc", b"", 600), (b"vttc", b"B", 600)])
        self.assertEqual(ripper.jobs._wvtt_cues(data), [(0, 1000, "A"), (2000, 3000, "B")])

    def test_multiline_cue_text_survives(self):
        data = _mk_sub_init(600) + self.seg(0, [(b"vttc", b"two lines\nhere", 600)])
        self.assertEqual(ripper.jobs._wvtt_cues(data), [(0, 1000, "two lines\nhere")])


class FetchDashSubsTests(unittest.TestCase):
    """fetch_dash_subs walks the manifest's text track and lands subs.<lang>.srt."""

    MPD = MpdTextTracksTests.TEXT_MPD.replace(
        '<S d="600" r="2" t="0"/><S d="900"/>', '<S d="600" r="1" t="0"/><S d="600"/>')
    BASE = "https://cdn.example.tvnz.co.nz/v1/dash/h/"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = tmp.name

    def patch_fetch(self, fake):
        saved = rr._fetch_bytes
        self.addCleanup(setattr, rr, "_fetch_bytes", saved)
        rr._fetch_bytes = fake

    def bodies(self):
        return {
            "s-textstream_eng=1000.dash": _mk_sub_init(600),
            "s-textstream_eng=1000-0.dash": WvttCuesTests.seg(0, [(b"vttc", b"Hi there", 600)]),
            "s-textstream_eng=1000-600.dash": WvttCuesTests.seg(600, [(b"vttc", b"Again", 600)]),
            "s-textstream_eng=1000-1200.dash": WvttCuesTests.seg(1200, [(b"vtte", b"", 600)]),
        }

    def test_pulls_the_text_track_and_writes_srt(self):
        table = self.bodies()

        def fake(url, referer, timeout=60, log=None):
            for tail, body in table.items():
                if url.endswith(tail):
                    return body
            raise urllib.error.HTTPError(url, 404, "nope", {}, None)

        self.patch_fetch(fake)
        saved = ripper.jobs.fetch_dash_subs(self.BASE + "index.mpd", self.MPD, self.work,
                                   lambda t: None, "https://p/")
        self.assertEqual([os.path.basename(f) for f in saved], ["subs.en.srt"])
        text = open(saved[0], encoding="utf-8-sig").read()
        self.assertIn("00:00:00,000 --> 00:00:01,000", text)
        self.assertIn("Hi there", text)
        self.assertIn("Again", text)
        self.assertEqual(len(ripper.jobs.srt_cues(saved[0])), 2)

    def test_stop_bails_out_before_more_segments(self):
        calls = []

        def fake(url, referer, timeout=60, log=None):
            calls.append(url)
            if url.endswith("s-textstream_eng=1000.dash"):
                return _mk_sub_init(600)
            return WvttCuesTests.seg(600, [(b"vtte", b"", 600)])

        self.patch_fetch(fake)
        saved = ripper.jobs.fetch_dash_subs(self.BASE + "index.mpd", self.MPD, self.work,
                                   lambda t: None, "https://p/", stop=lambda: True)
        self.assertEqual(saved, [])
        self.assertEqual(len(calls), 1)  # the init only - no segment was fetched
        self.assertFalse(os.path.exists(os.path.join(self.work, "subs.en.srt")))

    def test_a_broken_fetch_leaves_no_subs_file(self):
        def fake(url, referer, timeout=60, log=None):
            raise urllib.error.HTTPError(url, 403, "forbidden", {}, None)

        self.patch_fetch(fake)
        saved = ripper.jobs.fetch_dash_subs(self.BASE + "index.mpd", self.MPD, self.work,
                                   lambda t: None, "https://p/")
        self.assertEqual(saved, [])
        self.assertFalse(os.path.exists(os.path.join(self.work, "subs.en.srt")))

    def test_a_none_mpd_url_bails_out_gracefully(self):
        self.assertEqual(ripper.jobs.fetch_dash_subs(None, self.MPD, self.work,
                                            lambda t: None, "https://p/"), [])
        self.assertFalse(os.path.exists(os.path.join(self.work, "subs.en.srt")))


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
        saved = ripper.net.open_site
        self.addCleanup(setattr, ripper.net, "open_site", saved)
        ripper.net.open_site = fake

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


class NiceNameTests(unittest.TestCase):
    def test_an_ascii_colon_keeps_its_colon_shape_via_the_full_width_one(self):
        """Windows refuses ':' in a name, and nice_name used to space it away - so a
        7plus title "Episode 5: Name" saved as "Episode 5 Name". The full-width colon
        is legal in Windows names, so the readable shape survives (7plus writes its
        titles that way itself)."""
        self.assertEqual(ripper.jobs.nice_name("Season 2 Episode 5: Name"),
                         "Season 2 Episode 5： Name")
        self.assertEqual(ripper.jobs.nice_name("Fat Pizza： Back In Business"),
                         "Fat Pizza： Back In Business")  # already full-width: untouched
        self.assertEqual(ripper.jobs.nice_name("Show: \"Y\" | Z?"),
                         "Show： Y Z")  # the rest is still refused -> spaced
        self.assertEqual(ripper.jobs.nice_name("Show <X>: Y"),
                         "Show X ： Y")  # a refused char right before the colon leaves its space
        self.assertEqual(ripper.jobs.nice_name("It\u2019s a: Test"), "It's a： Test")

    def test_the_name_is_still_windows_safe(self):
        got = ripper.jobs.nice_name("A: B/C|D?E*F\"G<H>I\\J")
        for ch in '<>:"/\\|?*':
            self.assertNotIn(ch, got)
        self.assertIn("\uff1a", got)
        self.assertEqual(ripper.jobs.nice_name(""), "")
        self.assertEqual(ripper.jobs.nice_name("CON"), "_CON")


class SegmentDecryptTests(unittest.TestCase):
    """A rough CDN hands over complete-but-corrupt segment bodies that only fall
    over at decryption - _decrypt_segment refetches cleanly and tries again."""

    def setUp(self):
        saved = (rr._segment_samples, rr._cdm_decrypt)
        self.addCleanup(setattr, rr, "_segment_samples", saved[0])
        self.addCleanup(setattr, rr, "_cdm_decrypt", saved[1])

    def test_refetches_and_retries_when_the_cdm_refuses_a_sample(self):
        rr._segment_samples = lambda data, tid, ivs: [(5, 7, b"\x00" * 8, [(0, 7)])]
        seen = []

        def fake_cdm(cdm, host, kid, sample, iv, subs, seq=0):
            seen.append(bytes(sample))
            if sample == b"corrupt":
                raise RuntimeError("the CDM refused to decrypt a sample (status 2)")
            return b"decoded"

        rr._cdm_decrypt = fake_cdm
        refetches, lines = [], []
        out = rr._decrypt_segment(b"head-corrupt!", 1, 8, b"k" * 16, None, None,
                                  "video", 3,
                                  lambda: (refetches.append(1), b"head-clear!!!")[1],
                                  log=lines.append)
        self.assertEqual(out, b"head-decoded!")
        self.assertEqual(seen, [b"corrupt", b"clear!!"])
        self.assertEqual(len(refetches), 1)
        self.assertEqual(len(lines), 1)
        self.assertIn("segment 3 didn't decrypt", lines[0])

    def test_raises_after_the_last_refetch_still_fails(self):
        rr._segment_samples = lambda data, tid, ivs: [(0, 4, b"\x00" * 8, [(0, 4)])]

        def boom(*a, **k):
            raise RuntimeError("the CDM refused to decrypt a sample (status 2)")

        rr._cdm_decrypt = boom
        refetches = []
        self.assertRaises(RuntimeError, rr._decrypt_segment, b"abcd", 1, 8,
                          b"k" * 16, None, None, "video", 0,
                          lambda: (refetches.append(1), b"abcd")[1])
        self.assertEqual(len(refetches), 2)  # 3 tries -> 2 clean refetches

    def test_a_body_that_wont_parse_gets_the_same_clean_refetch(self):
        rr._segment_samples = lambda data, tid, ivs: \
            [] if data == b"junk" else [(0, 1, b"\x00" * 8, [(0, 1)])]
        rr._cdm_decrypt = lambda cdm, host, kid, sample, iv, subs, seq=0: b"x"
        out = rr._decrypt_segment(b"junk", 1, 8, b"k" * 16, None, None,
                                  "audio", 2, lambda: b"good!")
        self.assertEqual(out, b"xood!")


class HostedCdmSpliceTests(unittest.TestCase):
    """TVNZ+ killed every full title at a seemingly random segment: the hosted
    browser CDM refuses (kNoKey) any single-entry subsample whose clear lead
    starts with an Annex-B start code (00 00 01 xx / 00 00 00 01 - every video
    sample whose first NAL is 256-511 bytes) and refuses every multi-entry
    subsample list outright. The cure: the clear lead stays untouched, only the
    encrypted run goes to the CDM as a standalone (0, enc) call - a shape it
    never refuses - and the pieces are spliced back together."""

    def setUp(self):
        saved = rr._cdm_decrypt_raw
        self.addCleanup(setattr, rr, "_cdm_decrypt_raw", saved)

    def test_a_clear_lead_sample_decrypts_only_the_encrypted_run(self):
        calls = []

        def raw(cdm, host, kid, sample, iv, ranges, seq=0):
            calls.append((bytes(sample), bytes(iv), list(ranges), seq))
            return bytes(reversed(sample))

        rr._cdm_decrypt_raw = raw
        out = rr._cdm_decrypt(None, None, b"k" * 16, b"HEAD" + b"CIPHERTEXT",
                              b"\x11" * 8, [(4, 10)], 7)
        self.assertEqual(out, b"HEAD" + bytes(reversed(b"CIPHERTEXT")))
        # exactly one CDM call: the encrypted run alone, full-encrypted shape,
        # same iv and timestamp as the natural call would have had
        self.assertEqual(calls, [(b"CIPHERTEXT", b"\x11" * 8, [(0, 10)], 7)])

    def test_every_other_shape_keeps_the_natural_path(self):
        calls = []

        def raw(cdm, host, kid, sample, iv, ranges, seq=0):
            calls.append((bytes(sample), list(ranges)))
            return bytes(reversed(sample))

        rr._cdm_decrypt_raw = raw
        # no subsample table at all (audio's fully-encrypted samples)
        self.assertEqual(rr._cdm_decrypt(None, None, b"k" * 16, b"CIPHERTEXT",
                                         b"\x11" * 8, None),
                         bytes(reversed(b"CIPHERTEXT")))
        # a single entry without a clear lead
        self.assertEqual(rr._cdm_decrypt(None, None, b"k" * 16, b"CIPHERTEXT",
                                         b"\x11" * 8, [(0, 10)]),
                         bytes(reversed(b"CIPHERTEXT")))
        # multi-entry lists (TVNZ never emits them, other sites might)
        self.assertEqual(rr._cdm_decrypt(None, None, b"k" * 16, b"CIPHERTEXT",
                                         b"\x11" * 8, [(2, 4), (0, 4)]),
                         bytes(reversed(b"CIPHERTEXT")))
        # an entry with nothing encrypted has nothing to splice
        self.assertEqual(rr._cdm_decrypt(None, None, b"k" * 16, b"CIPHERTEXT",
                                         b"\x11" * 8, [(4, 0)]),
                         bytes(reversed(b"CIPHERTEXT")))
        self.assertEqual(calls, [(b"CIPHERTEXT", [(0, 10)]),
                                 (b"CIPHERTEXT", [(0, 10)]),
                                 (b"CIPHERTEXT", [(2, 4), (0, 4)]),
                                 (b"CIPHERTEXT", [(4, 0)])])


class HostedRouteTests(unittest.TestCase):
    def test_licence_headers_must_be_named_not_positional(self):
        # the GUI once passed the licence headers into |limit| by position, which
        # surfaced as min(count, dict) - '<' not supported between dict and int -
        # the moment a site actually had licence headers (TVNZ+). Keyword-only
        # arguments turn that mistake into a loud TypeError at the call.
        self.assertRaises(TypeError, rr.hosted_download, None, None, None, None,
                          None, None, 0, None, None, None, {"a": "b"})
        # and the working shape: 10 positionals, headers by name, returns fast on
        # a missing pssh
        self.assertIsNone(rr.hosted_download(None, "https://l", "https://m.mpd", "<MPD/>",
                                             "https://p", "C:\\w", 0, None, None, None,
                                             extra_headers={"a": "b"}))


class HostedRetryTests(unittest.TestCase):
    """One long CDN stall used to kill the whole browser-DRM download after the
    per-segment nets were spent - and for installs without a .wvd device that meant
    the episode was lost. The whole download now gets more spins."""

    def setUp(self):
        self.real = rr.hosted_download
        self.addCleanup(setattr, rr, "hosted_download", self.real)
        self.calls, self.cleared, self.logs = [], [], []

    def fake(self, results):
        seq = list(results)

        def h(*args, **kw):
            self.calls.append((args, kw))
            r = seq.pop(0) if len(seq) > 1 else seq[0]
            if isinstance(r, Exception):
                raise r
            return r
        rr.hosted_download = h

    def test_a_rough_patch_gets_more_whole_download_spins(self):
        self.fake([None, None, ["video.mp4"]])
        got = rr.hosted_download_retry((1, 2, 3), {"limit": 5}, attempts=3, wait=0,
                                       log=self.logs.append,
                                       clear=lambda: self.cleared.append(1))
        self.assertEqual(got, ["video.mp4"])
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[0][0], (1, 2, 3))
        self.assertEqual(self.calls[0][1], {"limit": 5})
        self.assertEqual(self.cleared, [1, 1])  # the work dir is cleaned before a retry
        self.assertEqual(len(self.logs), 2)
        self.assertIn("attempt 2 of 3", self.logs[0])
        self.assertIn("attempt 3 of 3", self.logs[1])

    def test_a_first_try_success_spins_nothing(self):
        self.fake([["video.mp4"]])
        got = rr.hosted_download_retry((1,), attempts=3, wait=0,
                                       log=self.logs.append,
                                       clear=lambda: self.cleared.append(1))
        self.assertEqual(got, ["video.mp4"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.cleared, [])
        self.assertEqual(self.logs, [])

    def test_a_dead_cdn_still_returns_none_quietly(self):
        self.fake([None])
        got = rr.hosted_download_retry((1,), attempts=3, wait=0, log=self.logs.append)
        self.assertIsNone(got)
        self.assertEqual(len(self.calls), 3)

    def test_stop_ends_the_spins(self):
        flag = [True]
        self.fake([None])
        got = rr.hosted_download_retry((1,), attempts=3, wait=0, stop=lambda: flag[0])
        self.assertIsNone(got)
        self.assertEqual(self.calls, [])  # never even started
        # and a stop that comes mid-retries ends them
        flag[0] = False

        def h(*args, **kw):
            self.calls.append((args, kw))
            flag[0] = True  # the user presses stop during the first attempt
            return None
        rr.hosted_download = h
        got = rr.hosted_download_retry((1,), attempts=3, wait=0, stop=lambda: flag[0])
        self.assertIsNone(got)
        self.assertEqual(len(self.calls), 1)


    def test_the_apps_call_shape_reaches_hosted_download_intact(self):
        """1.2.1's wrapper call passed extra_headers= flat to hosted_download_retry,
        which only takes kw= - so every browser-DRM download died with a TypeError
        (reported as "7plus and 9Now downloads are broken", caught by the worker as
        a plain "Couldn't download ..."). The app's real call shape must land intact
        on hosted_download."""
        self.fake([["video.mp4"]])
        headers = {"Origin": "https://7plus.com.au"}
        got = rr.hosted_download_retry(
            ("pssh", "licence", "src.mpd", "<MPD/>", "https://x", "work", 0,
             self.logs.append, lambda *a, **k: None, lambda: False),
            kw={"extra_headers": headers}, log=self.logs.append,
            stop=lambda: False, clear=lambda: self.cleared.append(1))
        self.assertEqual(got, ["video.mp4"])
        self.assertEqual(self.calls[0][1], {"extra_headers": headers})
        self.assertEqual(len(self.calls), 1)

    def test_every_module_call_uses_keywords_the_defs_accept(self):
        """Any bare call to a module-level function may only use keywords that
        function's def accepts (or the def takes **kwargs). This offline AST sweep
        is the net for the extra_headers-on-the-wrapper class of TypeError: pointed
        at the 1.2.1/1.2.2 file it fails with "line 10003: hosted_download_retry(
        extra_headers=...)". """
        import ast
        trees = []
        funcs = {}
        for path in [rr.__file__] + sorted(
                glob.glob(os.path.join(BASE, "ripper", "*.py"))
                + glob.glob(os.path.join(BASE, "ripper", "gui", "*.py"))):
            with open(path, encoding="utf-8-sig") as f:
                trees.append((path, ast.parse(f.read())))
        for _path, tree in trees:
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names = {a.arg for a in node.args.posonlyargs + node.args.args
                             + node.args.kwonlyargs}
                    if node.args.vararg:
                        names.add("*" + node.args.vararg.arg)
                    if node.args.kwarg:
                        names.add("**" + node.args.kwarg.arg)
                    funcs[node.name] = names
        # The split moved functions into ripper modules, so the old "main has
        # >200 functions" sanity check became a total: functions across
        # royalripper.py plus every ripper module must still reach the
        # pre-split count, recorded from fc58dfd by running _kwarg_sweep.py on
        # "git show fc58dfd:royalripper.py" (393).
        PRE_SPLIT_FUNC_COUNT = 393
        total = 0
        for path in [rr.__file__] + sorted(
                glob.glob(os.path.join(BASE, "ripper", "*.py"))
                + glob.glob(os.path.join(BASE, "ripper", "gui", "*.py"))):
            with open(path, encoding="utf-8-sig") as f:
                ptree = ast.parse(f.read())
            total += sum(1 for n in ptree.body
                         if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))
        self.assertGreaterEqual(total, PRE_SPLIT_FUNC_COUNT,
                                "module functions went missing in the split: "
                                "%d < %d" % (total, PRE_SPLIT_FUNC_COUNT))
        problems = []
        for _path, tree in trees:
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id in funcs):
                    for kw in node.keywords:
                        if kw.arg is not None and kw.arg not in funcs[node.func.id]:
                            problems.append("%s line %d: %s(%s=...)" % (
                                os.path.basename(_path), node.lineno,
                                node.func.id, kw.arg))
        self.assertEqual(problems, [])


class DiagnoseLoginTests(unittest.TestCase):
    def test_diagnose_resolves_a_saved_login_without_a_nameerror(self):
        """1.2.0 shipped `saved_login_usable(site, log)` in diagnose_clicked - a bare
        NameError the moment someone diagnosed a 10 URL with no sign-in active. Tk
        swallows callback errors, so the Diagnose button silently did nothing."""
        import types
        calls = []
        for attr in ("saved_login_usable", "tools.tool_path", "diagnose"):
            mod, _, nm = attr.rpartition(".")
            obj = getattr(ripper, mod) if mod else rr
            self.addCleanup(setattr, obj, nm, getattr(obj, nm))
        self.addCleanup(setattr, rr.simpledialog, "askstring", rr.simpledialog.askstring)
        ripper.tools.tool_path = lambda name: "C:\\tools\\yt-dlp.exe"
        ripper.sites.saved_login_usable = lambda site, log=None: calls.append((site, log)) or None
        rr.simpledialog.askstring = lambda *a, **kw: "https://10.com.au/tv-shows/x"
        rr.diagnose = lambda *a, **kw: "C:\\report.zip"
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


class SevenListingTests(unittest.TestCase):
    def test_show_listing_asks_for_the_full_catalogue(self):
        """The CDN's api-version=4.11 payload answered with only the first season
        (Fat Pizza: Back in Business: 4 of its 11 episodes; Home and Away 225 of 453).
        The plain market-id request the engine itself uses returns every season."""
        seen = []

        def fake_api(url, headers=None, timeout=15):
            seen.append(url)
            return {"items": [{"contentLink": {"url": "/x?episode-id=ABC01-001"}, "title": "Episode 1"},
                              {"contentLink": {"url": "/x?episode-id=ABC01-002"}, "title": "Episode 2"}]}

        self.addCleanup(setattr, rr, "_api_json", ripper.sites._api_json)
        ripper.sites._api_json = fake_api
        eps = ripper.sites.sevenplus_episodes("some-show")
        self.assertEqual(eps, [("Episode 1", "https://7plus.com.au/some-show?episode-id=ABC01-001"),
                               ("Episode 2", "https://7plus.com.au/some-show?episode-id=ABC01-002")])
        q = rr.urllib.parse.unquote(seen[0].split("?", 1)[1])
        self.assertIn("market-id=4", q)
        self.assertNotIn("api-version", q)


class SevenTitleNumberingTests(unittest.TestCase):
    """7plus titles many episodes "Season 2 Episode 5" - a shape yt-dlp reads no
    season/episode from, so the file name landed as S01E00 (a Fat Pizza: Back in
    Business report). The numbers now come straight out of the title."""

    RX = None

    @classmethod
    def setUpClass(cls):
        args = ripper.jobs.build_args(
            "yt-dlp", "https://7plus.com.au/fat-pizza-back-in-business?episode-id=FATP02-005",
            dict(rr.DEFAULTS))
        cls.rx = args[args.index("--parse-metadata") + 1].split(":", 1)[1]

    def test_the_plain_season_episode_title(self):
        m = re.search(self.rx, "Season 2 Episode 5")
        self.assertEqual((m["season_number"], m["episode_number"]), ("2", "5"))
        self.assertIsNone(m["episode"])  # no name after the numbers

    def test_a_title_with_a_name_and_a_comma(self):
        m = re.search(self.rx, "Season 3, Episode 12: The Big One")
        self.assertEqual((m["season_number"], m["episode_number"], m["episode"]),
                         ("3", "12", "The Big One"))

    def test_other_titles_and_sites_are_untouched(self):
        self.assertIsNone(re.search(self.rx, "The Magic Xylophone"))
        self.assertNotIn("--parse-metadata", ripper.jobs.build_args(
            "yt-dlp", "https://www.sbs.com.au/ondemand/tv-series/some-show", dict(rr.DEFAULTS)))

    def test_the_helper_gates_on_7plus_only(self):
        # the read phases (read_the_page / _protected_resolve) ride the helper too -
        # the final saved name comes from the read phase's --print filename
        self.assertEqual(len(ripper.jobs.seven_title_args("https://7plus.com.au/x?episode-id=FATP02-005")), 2)
        self.assertEqual(ripper.jobs.seven_title_args("https://www.9now.com.au/some-show"), [])


class SettingsDropTests(unittest.TestCase):
    def test_an_unknown_setting_is_skipped_quietly(self):
        """A settings.json written by another version can hold keys this one doesn't
        know (1.2.1-1.2.3 skipped 1.2.0's nz_proxy that way). load_settings must skip
        the unknown key quietly - and it disappears when the settings are next saved,
        since the save dumps only what was loaded."""
        old = rr.SETTINGS_FILE
        self.addCleanup(setattr, rr, "SETTINGS_FILE", old)
        tmp = tempfile.mkdtemp(prefix="setdrop-")

        def rm():
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        self.addCleanup(rm)
        rr.SETTINGS_FILE = os.path.join(tmp, "settings.json")
        with open(rr.SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({"retired_switch": True, "quality": "720p",
                       "cfg_ver": rr.DEFAULTS["cfg_ver"]}, f)
        s = rr.load_settings()
        self.assertNotIn("retired_switch", s)
        self.assertEqual(s["quality"], "720p")

    def test_the_nz_connection_setting_survives_a_load(self):
        """nz_proxy came back with the TVNZ+ re-add: a saved NZ connection loads."""
        old = rr.SETTINGS_FILE
        self.addCleanup(setattr, rr, "SETTINGS_FILE", old)
        tmp = tempfile.mkdtemp(prefix="nzset-")

        def rm():
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        self.addCleanup(rm)
        rr.SETTINGS_FILE = os.path.join(tmp, "settings.json")
        with open(rr.SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({"nz_proxy": "socks5://10.2.0.2:18163", "quality": "720p",
                       "cfg_ver": rr.DEFAULTS["cfg_ver"]}, f)
        s = rr.load_settings()
        self.assertEqual(s["nz_proxy"], "socks5://10.2.0.2:18163")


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
        for bat in rr.APP_BATS:
            with open(os.path.join(tmp, bat), "w", encoding="utf-8") as f:
                f.write("@echo off\r\nrem RoyalRipper-bat-version: %s\r\n" % rr.VERSION)
        for rel in rr.SHIPPED_FILES:
            p = os.path.join(tmp, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write("{}")
        notes = []
        rr.install_selfcheck(log=notes.append, base=tmp)
        self.assertFalse(os.path.exists(os.path.join(tmp, "settings.json.broken")))
        self.assertFalse([n for n in notes if "didn't parse" in n])
        self.assertEqual(rr._load_json(os.path.join(tmp, "settings.json"), {}),
                         {"quality": "1080p"})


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
            json.dump(ripper.tools.DEFAULT_ENGINES, f)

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
            self.assertEqual(json.load(f), ripper.tools.DEFAULT_ENGINES)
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

        self.addCleanup(setattr, rr, "fetch", ripper.net.fetch)
        ripper.net.fetch = fake_fetch
        notes = []
        rr.install_selfcheck(notes.append, base=self.base)
        self.assertEqual(len(fetched), 1)
        self.assertIn("/v%s/RoyalRipper.bat" % rr.VERSION, fetched[0])
        with open(self.path("RoyalRipper.bat"), encoding="utf-8") as f:
            self.assertIn("rem RoyalRipper-bat-version: %s" % rr.VERSION, f.read())
        self.assertTrue(os.path.exists(self.path("RoyalRipper.bat.bak")))
        self.assertTrue(any("was from an older version" in n for n in notes))

    def test_missing_engine_is_downloaded_by_the_install_check(self):
        os.remove(self.path("bin/engines/yt-dlp-modified.exe"))
        data = b"MZ-fixed"

        def fake_fetch(url, dest, log):
            with open(dest, "wb") as f:
                f.write(data)

        saved = (ripper.tools.ENGINE_DOWNLOADS, ripper.net.fetch)
        for name, val in zip(("tools.ENGINE_DOWNLOADS", "net.fetch"), saved):
            mod, _, attr = name.rpartition(".")
            self.addCleanup(setattr, getattr(ripper, mod) if mod else rr, attr, val)
        ripper.tools.ENGINE_DOWNLOADS = {"yt-dlp-modified.exe": ("https://example/modified.exe",
                                                       hashlib.sha256(data).hexdigest())}
        ripper.net.fetch = fake_fetch
        notes = []
        rr.install_selfcheck(notes.append, base=self.base)
        with open(self.path("bin/engines/yt-dlp-modified.exe"), "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertTrue(any("downloaded and SHA-256 verified" in n for n in notes))

    def test_missing_engine_without_a_url_only_gets_a_note(self):
        os.remove(self.path("bin/engines/yt-dlp-modified.exe"))
        saved = (ripper.tools.ENGINE_DOWNLOADS, ripper.net.fetch)
        for name, val in zip(("tools.ENGINE_DOWNLOADS", "net.fetch"), saved):
            mod, _, attr = name.rpartition(".")
            self.addCleanup(setattr, getattr(ripper, mod) if mod else rr, attr, val)
        ripper.tools.ENGINE_DOWNLOADS = {"yt-dlp-modified.exe": ("", "f" * 64)}
        fetched = []

        def fake_fetch(url, dest, log):
            fetched.append(url)

        ripper.net.fetch = fake_fetch
        notes = []
        rr.install_selfcheck(notes.append, base=self.base)  # this engine's URL is empty
        self.assertEqual(fetched, [])  # no URL -> no download attempt
        self.assertFalse(os.path.exists(self.path("bin/engines/yt-dlp-modified.exe")))
        self.assertTrue(any("by hand" in n for n in notes))


class PluginSafetyTests(unittest.TestCase):
    """Plugin installs pin a commit, ask first (default No), and extract with the updater's
    zip-safety checks."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = (rr.PLUGIN_DIR, rr.gh_json, ripper.net.fetch)
        rr.PLUGIN_DIR = self.tmp
        for name, val in zip(("PLUGIN_DIR", "gh_json", "net.fetch"), self.saved):
            mod, _, attr = name.rpartition(".")
            self.addCleanup(setattr, getattr(ripper, mod) if mod else rr, attr, val)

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

        rr.gh_json, ripper.net.fetch = gh_json, fetch
        notes = []
        rr.install_plugin("owner/repo", "main", notes.append)
        self.assertIn("%s/repos/owner/repo/commits/main" % rr.GITHUB_API, commits)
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
        rr.gh_json = gh_json

        def fetch(url, dest, log):
            urls.append(url)
            self._zip(dest, [("r/yt_dlp_plugins/a.py", "x = 1")])

        ripper.net.fetch = fetch
        notes = []
        rr.install_plugin("owner/repo", None, notes.append)
        self.assertEqual(urls, ["https://github.com/owner/repo/archive/refs/heads/main.zip"])
        self.assertTrue(any("branch head" in n for n in notes))

    def test_extract_plugin_refuses_traversal_drive_letters_and_bombs(self):
        zpath = os.path.join(self.tmp, "p.zip")
        out = os.path.join(self.tmp, "out")
        self._zip(zpath, [("r/yt_dlp_plugins/../evil.py", "x"), ("r/yt_dlp_plugins/ok.py", "x")])
        with self.assertRaises(RuntimeError):
            rr.extract_plugin(zpath, out)
        self.assertFalse(os.path.exists(os.path.join(out, "ok.py")))
        self._zip(zpath, [("r/yt_dlp_plugins/C:/evil.py", "x")])
        with self.assertRaises(RuntimeError):
            rr.extract_plugin(zpath, out)
        self._zip(zpath, [("r/yt_dlp_plugins/ok.py", "A" * 16)])
        with self.assertRaises(RuntimeError):
            rr.extract_plugin(zpath, out, max_total=8)

    def test_extract_plugin_installs_a_good_plugin(self):
        zpath = os.path.join(self.tmp, "p.zip")
        self._zip(zpath, [("repo-main/yt_dlp_plugins/extractor/x.py", "x = 1"),
                          ("repo-main/README.md", "readme")])
        out = os.path.join(self.tmp, "out")
        self.assertEqual(rr.extract_plugin(zpath, out), 1)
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

        saved = getattr(rr, "messagebox", None)
        rr.messagebox = FakeMB
        self.addCleanup(setattr, rr, "messagebox", saved)
        app = SimpleNamespace(running=False, p_status=None,
                              _bg=lambda fn, tag: started.append(1), log=lambda t: None)
        rr.App._plugin_install(app, "evil/repo", "main")
        self.assertEqual(len(asks), 1)
        msg, kwargs = asks[0][0], asks[0][1]
        self.assertIn("runs code written by evil", " ".join(str(x) for x in msg))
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
        rows = {name: (repo, date) for name, repo, date in rr.installed_plugins()}
        self.assertEqual(rows["tackons2026"], (rr.BUNDLED_PLUGIN_SOURCE, "2026-12-09"))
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

        saved = getattr(rr, "messagebox", None)
        rr.messagebox = FakeMB
        self.addCleanup(setattr, rr, "messagebox", saved)

        def gh_json(url):
            raise AssertionError("a bundled plugin must not be looked up on GitHub: " + url)

        rr.gh_json = gh_json
        app = SimpleNamespace(_selected_installed=lambda: ("tackons2026", rr.BUNDLED_PLUGIN_SOURCE, "2026-12-09"))
        rr.App.plugin_update(app)
        self.assertEqual(len(shown), 1)
        msg = " ".join(str(x) for x in shown[0])
        self.assertIn("built in", msg)
        self.assertIn("updated when Royal Ripper", msg)


class UpdateChecksumTests(unittest.TestCase):
    """App updates refuse to install without a checksum; third-party tools only WARN."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = (rr.APP_UPDATE_DIR, ripper.net.fetch, ripper.tools.checksum_from_sumfile)
        rr.APP_UPDATE_DIR = self.tmp
        for name, val in zip(("APP_UPDATE_DIR", "net.fetch", "tools.checksum_from_sumfile"), self.saved):
            mod, _, attr = name.rpartition(".")
            self.addCleanup(setattr, getattr(ripper, mod) if mod else rr, attr, val)

    @staticmethod
    def _zip(path, version="9.9.9"):
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("RoyalRipper/royalripper.py", 'VERSION = "%s"\n' % version)

    def test_update_without_a_checksum_refuses_to_install(self):
        def fetch(url, dest, log):
            self._zip(dest)

        ripper.net.fetch, ripper.tools.checksum_from_sumfile = fetch, (lambda *a, **k: None)
        with self.assertRaises(RuntimeError) as cm:
            rr.prepare_app_update({"zip": "https://example/RoyalRipper-9.9.9.zip", "version": "9.9.9"},
                                  lambda t: None)
        self.assertIn("has no checksum, so it wasn't installed", str(cm.exception))
        self.assertIn("Download it by hand", str(cm.exception))

    def test_a_beta_without_a_checksum_refuses_to_install_too(self):
        def fetch(url, dest, log):
            self._zip(dest)

        ripper.net.fetch, ripper.tools.checksum_from_sumfile = fetch, (lambda *a, **k: None)
        with self.assertRaises(RuntimeError) as cm:
            rr.prepare_app_update({"zip": "https://example/RoyalRipper-v9.9.9.zip", "version": "9.9.9",
                                   "prerelease": True}, lambda t: None)
        self.assertIn("has no checksum, so it wasn't installed", str(cm.exception))

    def test_update_with_a_good_checksum_installs(self):
        def fetch(url, dest, log):
            self._zip(dest)

        ripper.net.fetch = fetch
        ripper.tools.checksum_from_sumfile = lambda *a, **k: hashlib.sha256(
            open(os.path.join(self.tmp, "release.zip"), "rb").read()).hexdigest()
        notes = []
        script = rr.prepare_app_update({"zip": "https://example/RoyalRipper-9.9.9.zip", "version": "9.9.9"},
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
        self.saved = (rr.gh_json, ripper.paths.load_settings)
        self.addCleanup(setattr, rr, "gh_json", self.saved[0])
        self.addCleanup(setattr, ripper.paths, "load_settings", self.saved[1])
        self.urls = []
        self.settings = {}
        self.releases = []  # what /releases?per_page=20 returns (a list)
        self.latest = {}    # what /releases/latest returns (an object)
        rr.gh_json = self._gh
        ripper.paths.load_settings = lambda: dict(self.settings)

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
        self.assertIsNone(rr.check_app_update())
        self.assertEqual(self.urls, [rr.GITHUB_API + "/repos/" + rr.APP_REPO + "/releases/latest"])

    def test_on_offers_a_newer_prerelease(self):
        self.settings = {"beta_updates": True}
        self.releases = [self._rel("v1.3.2"), self._rel("v1.5.0", prerelease=True)]
        info = rr.check_app_update()
        self.assertEqual(info["version"], "1.5.0")
        self.assertTrue(info["prerelease"])
        self.assertEqual(info["zip"], "https://example/RoyalRipper-v1.5.0.zip")
        self.assertIn("/releases?per_page=20", self.urls[0])
        self.assertEqual(info["notes"], "notes for v1.5.0")

    def test_on_prefers_a_newer_stable_over_the_prerelease(self):
        self.settings = {"beta_updates": True}
        self.releases = [self._rel("v1.5.0", prerelease=True), self._rel("v1.5.1")]
        info = rr.check_app_update()
        self.assertEqual(info["version"], "1.5.1")
        self.assertFalse(info["prerelease"])

    def test_drafts_are_never_offered(self):
        self.settings = {"beta_updates": True}
        self.releases = [self._rel("v1.9.9", draft=True), self._rel("v1.5.0", prerelease=True)]
        self.assertEqual(rr.check_app_update()["version"], "1.5.0")
        self.settings = {"beta_updates": False}
        self.latest = self._rel("v1.9.9", draft=True)
        self.assertIsNone(rr.check_app_update())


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
                              log=lambda t: None, proc=None,
                              _set_proc=lambda p: setattr(app, "proc", p))
        app.ui = rr.App.ui.__get__(app)
        args = ripper.sites.login_args("user@example.com", "secret-pw") + ["--", "https://example"]
        saved_popen = ripper.tools.popen
        ripper.tools.popen = lambda a, **k: FakeProc()
        self.addCleanup(setattr, rr, "popen", saved_popen)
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
        out = rr.scrub(url)
        self.assertIn("fastly_token=[removed]", out)
        self.assertIn("hdnea=[removed]", out)
        self.assertIn("season=2", out)
        self.assertNotIn("SECRET123", out)
        self.assertNotIn("hmac", out)

    def test_a_long_hex_or_base64_value_after_equals_is_a_secret(self):
        url = "https://example.com/api?cid=0123456789abcdef0123456789abcdef&ok=1"
        out = rr.scrub(url)
        self.assertIn("cid=[removed]", out)
        self.assertIn("ok=1", out)

    def test_header_values_are_redacted(self):
        self.assertEqual(rr.scrub("Authorization: Bearer abc.def.ghi"), "Authorization: [removed]")
        self.assertEqual(rr.scrub("X-Common-Auth: ovat-token-123"), "X-Common-Auth: [removed]")
        self.assertEqual(rr.scrub("X-N10-SIG: aabbccdd99887766"), "X-N10-SIG: [removed]")
        out = rr.scrub("Cookie: a=b; c=d")
        self.assertIn("[removed]", out)
        self.assertNotIn("c=d", out)

    def test_kid_and_key_colon_secrets_are_redacted(self):
        self.assertEqual(rr.scrub("key: 0123456789abcdef0123456789abcdef"), "key: [removed]")
        self.assertEqual(rr.scrub('"kid":"0123456789abcdef0123456789abcdef"'),
                         '"kid":"[removed]"')

    def test_a_normal_url_without_secrets_is_unchanged(self):
        for url in ("https://www.7plus.com.au/shows/home-and-away?season=2",
                    "https://10.com.au/wonderland/episodes/season-2/episode-6/tpv260715msfog",
                    "https://iview.abc.net.au/video/RF2024-A01"):
            self.assertEqual(rr.scrub(url), url)

    def test_titles_keep_their_words_but_lose_their_secrets(self):
        title = "Don't ; $( ) ` Stop ‘Me’ ‚Now‛ \"Signed in as me@mail.com\""
        out = rr.scrub(title)
        self.assertIn("Don't ; $( ) ` Stop ‘Me’ ‚Now‛ \"Signed in as", out)
        self.assertNotIn("me@mail.com", out)


class WebSearchTitleTests(unittest.TestCase):
    """web_search's title cleanup splits on the real dash/pipe separators."""

    def setUp(self):
        self._saved = ripper.net.fetch_text
        ripper.net.fetch_text = lambda url, headers=None, timeout=15: (
            "<item><title>Bluey \u2014 Watch Full Episodes</title>"
            "<link>https://iview.abc.net.au/show/bluey</link></item>"
            "<item><title>Grill&#8217;d &#8211; the story</title>"
            "<link>https://iview.abc.net.au/show/Grilld</link></item>")
        self.addCleanup(setattr, rr, "fetch_text", self._saved)

    def test_titles_split_on_real_dashes(self):
        self.assertEqual(ripper.sites.web_search("bluey", "ABC iView"), [
            ("Bluey", "https://iview.abc.net.au/show/bluey"),
            ("Grill\u2019d", "https://iview.abc.net.au/show/grilld")])


class NotifyInjectionTests(unittest.TestCase):
    """notify() passes title/message via environment variables, never inside the script text."""

    def test_special_characters_reach_env_and_stay_out_of_the_script(self):
        calls = []

        def fake_popen(args, **kw):
            calls.append((args, kw))
            return None

        saved = (rr.IS_WIN, rr.subprocess)
        rr.IS_WIN = True
        rr.subprocess = SimpleNamespace(Popen=fake_popen, DEVNULL=-3)
        for name, val in zip(("IS_WIN", "subprocess"), saved):
            mod, _, attr = name.rpartition(".")
            self.addCleanup(setattr, getattr(ripper, mod) if mod else rr, attr, val)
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


class RetryAndVerifyTests(unittest.TestCase):
    def test_transient_error_classification(self):
        lock = ("yt-dlp: error: PermissionError: [WinError 32] The process cannot access the file "
                "because it is being used by another process: video.temp.mp4")
        self.assertTrue(ripper.jobs.FILELOCK_TEXT.search(lock))
        for t in ("Connection reset by peer", "HTTP Error 503: Service Unavailable",
                  "<urlopen error timed out>", "getaddrinfo failed"):
            self.assertTrue(ripper.jobs.NET_RETRY_TEXT.search(t), t)
        self.assertFalse(ripper.jobs.NET_RETRY_TEXT.search(lock))
        self.assertFalse(ripper.jobs.FILELOCK_TEXT.search("Connection reset by peer"))
        self.assertTrue(ripper.jobs.SBS_REGISTERED_TEXT.search(
            "This video is only available for registered users"))
        self.assertFalse(ripper.jobs.SBS_REGISTERED_TEXT.search(lock))

    def test_filelock_hit_matches_both_engine_wordings(self):
        # .NET wording, exactly as N_m3u8DL-RE writes it mid-progress-bar when it dies
        net = ("Unhandled exception: System.IO.IOException: The process cannot access the "
               "file because it is being used by another process.")
        glued = "Vid 1280x720 | 2992 Kbps | 50 | Main ------ 65/380 17.11% 00:01:21" + net
        self.assertTrue(ripper.jobs.filelock_hit([glued]))
        self.assertTrue(ripper.jobs.filelock_hit([net]))
        # the older yt-dlp wording still matches
        self.assertTrue(ripper.jobs.filelock_hit(["yt-dlp: error: PermissionError: [WinError 32] "
                                         "The process cannot access the file: x.mp4"]))
        for clean in ("Connection reset by peer", "ERROR: [generic] Unsupported URL: x",
                      "20:30:41.253 INFO : Selected streams:"):
            self.assertFalse(ripper.jobs.filelock_hit([clean]), clean)
        self.assertFalse(ripper.jobs.filelock_hit(None))
        self.assertFalse(ripper.jobs.filelock_hit([]))

    def test_keeps_item_line_passes_exception_text_through(self):
        self.assertTrue(rr.keeps_item_line("Unhandled exception: System.IO.IOException: bad"))
        for kept in ("ERROR: [generic] Unsupported URL: x", "WARNING: something",
                     "Couldn't download the page", "ffmpeg exited with 1",
                     "Download failed after 3 tries"):
            self.assertTrue(rr.keeps_item_line(kept), kept)
        for dropped in ("20:30:41.253 INFO : Selected streams:",
                        "Vid 1280x720 | Main --- 1/376 0.27%",
                        "Aud 125 Kbps | en | Main --- 0/100 0.00%"):
            self.assertFalse(rr.keeps_item_line(dropped), dropped)

    def test_verify_media_without_ffprobe_is_silent(self):
        self.addCleanup(setattr, ripper.tools, "tool_path", ripper.tools.tool_path)
        ripper.tools.tool_path = lambda name: None
        self.assertEqual(ripper.jobs.verify_media(["x.mp4", "y.mkv"]), [])

    def test_verify_media_flags_broken_and_missing_files(self):
        self.addCleanup(setattr, ripper.tools, "tool_path", ripper.tools.tool_path)
        ripper.tools.tool_path = lambda name: r"C:\definitely\not\here\ffprobe.exe"
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "broken.mkv")
            with open(p, "wb") as f:
                f.write(b"not a video at all")
            thumb = os.path.join(tmp, "art.jpg")
            open(thumb, "wb").close()
            bad = ripper.jobs.verify_media([p, os.path.join(tmp, "gone.mp4"), thumb])
        self.assertEqual([os.path.basename(b) for b in bad], ["broken.mkv", "gone.mp4"])

    def test_verify_media_passes_a_real_file(self):
        ffmpeg = ripper.tools.tool_path("ffmpeg")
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
            self.assertEqual(ripper.jobs.verify_media([out]), [])


class SidecarSrtTests(unittest.TestCase):
    # ffmpeg-dependent; the suite skips when there's no local ffmpeg. Point RR_TEST_BIN
    # at a folder holding ffmpeg.exe/ffprobe.exe to test against a particular copy.
    def setUp(self):
        self.addCleanup(setattr, rr, "BIN_DIR", rr.BIN_DIR)
        test_bin = os.environ.get("RR_TEST_BIN")
        if test_bin and os.path.isdir(test_bin):
            rr.BIN_DIR = test_bin

    def _mk_mp4(self, tmp, langs=("eng",)):
        """A tiny mp4 (testsrc + sine) with mov_text subtitle track(s), or skip."""
        ffmpeg = ripper.tools.tool_path("ffmpeg")
        if not ffmpeg:
            self.skipTest("no local ffmpeg")
        out = os.path.join(tmp, "Show S01E01 - Ep [abc123].mp4")
        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
               "-f", "lavfi", "-i", "testsrc=duration=1:size=128x72:rate=10",
               "-f", "lavfi", "-i", "sine=duration=1"]
        for n, lang in enumerate(langs):
            srt = os.path.join(tmp, "in%d.srt" % n)
            with open(srt, "w", encoding="utf-8") as f:
                f.write("1\n00:00:00,000 --> 00:00:01,000\nHello sidecar %d\n" % n)
            cmd += ["-i", srt]
        cmd += ["-map", "0", "-map", "1"]
        for n in range(len(langs)):
            cmd += ["-map", str(2 + n)]
        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-c:s", "mov_text"]
        for n, lang in enumerate(langs):
            cmd += ["-metadata:s:s:%d" % n, "language=" + lang]
        cmd += ["-shortest", out]
        r = subprocess.run(cmd, capture_output=True)
        if r.returncode != 0:
            self.skipTest("ffmpeg couldn't make a test file")
        return out

    def test_sidecar_naming(self):
        p = r"C:\v\Show S01E01 - Ep [abc123].mp4"
        self.assertEqual(rr.srt_sidecar_target(p, "eng"), p[:-4] + ".en.srt")
        self.assertEqual(rr.srt_sidecar_target(p, "en"), p[:-4] + ".en.srt")
        self.assertEqual(rr.srt_sidecar_target(p, "jpn"), p[:-4] + ".ja.srt")
        self.assertEqual(rr.srt_sidecar_target(p, "zxx"), p[:-4] + ".zxx.srt")
        for blank in ("", "und", None, "  "):
            self.assertEqual(rr.srt_sidecar_target(p, blank), p[:-4] + ".srt")

    def test_sidecar_written_for_embedded_track(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._mk_mp4(tmp)
            sub = next(s for s in rr.probe_media(p).get("streams", [])
                       if s.get("codec_type") == "subtitle")
            self.assertEqual(rr.write_srt_sidecars(p), 1)
            side = rr.srt_sidecar_target(p, (sub.get("tags") or {}).get("language"))
            self.assertTrue(os.path.isfile(side))
            with open(side, encoding="utf-8") as f:
                self.assertIn("Hello sidecar 0", f.read())

    def test_no_sidecar_without_embedded_subs(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._mk_mp4(tmp, langs=())
            self.assertEqual(rr.write_srt_sidecars(p), 0)
            self.assertEqual([f for f in os.listdir(tmp) if f.endswith(".srt")], [])

    def test_no_sidecar_without_ffprobe(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._mk_mp4(tmp)
            real = ripper.tools.tool_path
            self.addCleanup(setattr, rr, "tool_path", real)
            ripper.tools.tool_path = lambda name, _real=real: None if name == "ffprobe" else _real(name)
            self.assertEqual(rr.write_srt_sidecars(p), 0)

    def test_two_same_language_tracks_get_numbered_sidecars(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._mk_mp4(tmp, langs=("eng", "eng"))
            self.assertEqual(rr.write_srt_sidecars(p), 2)
            names = sorted(f for f in os.listdir(tmp)
                           if f.endswith(".srt") and not f.startswith("in"))
            self.assertEqual(names, sorted(os.path.basename(t) for t in
                                           (rr.srt_sidecar_target(p, "eng"),
                                            os.path.splitext(p)[0] + ".en.2.srt")))


SEASON_PAGE = (
    r'{\"heroCtas\":[{\"title\":\"Watch Latest\",\"link\":\"/big-brother/sh251001ntbfa/video/tpv261207hralg\",'
    r'\"type\":\"Internal\"}],\"tabs\":[{\"key\":\"episodes\",\"label\":\"Episodes\"}],'
    r'\"items\":[{\"urlCode\":\"tpv261207hralg\",\"title\":\"Ep.37\",\"subTitle\":\"Sun 07 Dec\"},'
    r'{\"urlCode\":\"tpv261202mopye\",\"title\":\"Ep.33\",\"subTitle\":\"Wed 02 Dec\"}]}'
)
SHOW_PAGE = (
    r'{\"tabSeasons\":{\"episodes\":{\"seasonOptions\":[{\"slug\":\"season-2026\",\"label\":\"Season 2026\",'
    r'\"episodeCount\":37,\"urlCode\":\"ss261006jfxzk\"},{\"slug\":\"season-2025\",\"label\":\"Season 2025\",'
    r'\"episodeCount\":26,\"urlCode\":\"ss250715xqqqa\"}]}}}'
)


class TenNewShapeTests(unittest.TestCase):
    """10 rebuilt its episode addresses (/show/sh.../video/tpv...) and stripped the old
    episode and season links off its show and season pages (spotted 2026-12-10 by the AU
    sweep: a December 7 link died with "expired" and the old repair couldn't re-match)."""

    def _pages(self, mapping):
        def fake(url, timeout=30):
            if url not in mapping:
                raise OSError("404: " + url)
            return mapping[url]
        patcher = mock.patch.object(rr, "_http_text", fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_repair_maps_an_old_link_through_the_new_page(self):
        self._pages({"https://10.com.au/big-brother/episodes/season-2026": SEASON_PAGE})
        self.assertEqual(ripper.sites.ten_repair_episode(
            "https://10play.com.au/big-brother/episodes/season-2026/episode-33/tpv261202kvqrs"),
            "https://10.com.au/big-brother/sh251001ntbfa/video/tpv261202mopye")

    def test_repair_still_uses_an_old_shape_link_when_the_page_has_one(self):
        self._pages({"https://10.com.au/big-brother/episodes/season-2026":
                     r'{\"link\":\"/big-brother/episodes/season-2026/episode-33/tpv261202kvqrs\"}'})
        self.assertEqual(ripper.sites.ten_repair_episode(
            "https://10play.com.au/big-brother/episodes/season-2026/episode-33/tpv261202kvqrs"),
            "https://10.com.au/big-brother/episodes/season-2026/episode-33/tpv261202kvqrs")

    def test_repair_gives_up_when_the_page_has_no_such_episode(self):
        self._pages({"https://10.com.au/big-brother/episodes/season-2026": SEASON_PAGE})
        self.assertIsNone(ripper.sites.ten_repair_episode(
            "https://10.com.au/big-brother/episodes/season-2026/episode-99/tpv999999zzzzz"))

    def test_show_seasons_come_from_the_season_picker_data(self):
        self._pages({"https://10.com.au/api/shows/big-brother": "",
                     "https://10.com.au/big-brother": SHOW_PAGE})
        self.assertEqual(ripper.sites.ten_show_seasons("big-brother"),
                         ["https://10.com.au/big-brother/episodes/season-2026",
                          "https://10.com.au/big-brother/episodes/season-2025"])

    def test_season_episodes_list_new_shape_addresses(self):
        self._pages({"https://10.com.au/big-brother/episodes/season-2026": SEASON_PAGE})
        self.assertEqual(ripper.sites.ten_season_episodes("https://10.com.au/big-brother/episodes/season-2026"),
                         [("Ep.37", "https://10.com.au/big-brother/sh251001ntbfa/video/tpv261207hralg"),
                          ("Ep.33", "https://10.com.au/big-brother/sh251001ntbfa/video/tpv261202mopye")])

    def test_season_episodes_skips_non_season_urls_without_reading(self):
        called = []

        def fake(url, timeout=30):
            called.append(url)
            return SEASON_PAGE
        with mock.patch.object(rr, "_http_text", fake):
            self.assertEqual(ripper.sites.ten_season_episodes(
                "https://10.com.au/big-brother/sh251001ntbfa/video/tpv261207hralg"), [])
            self.assertEqual(called, [])


class AlreadyDownloadedSidecarsTests(unittest.TestCase):
    """A queued item whose file is already on disk (or in the archive) used to return Done
    with no infos, so the finish-up stage had nothing to work from - re-queueing a download
    made before 1.3.2 never gained its sidecar .srt (spotted on the TVNZ rerun, 2026-12-10)."""

    DETAILS = {"id": "abc123", "title": "Show S01E01", "extractor_key": "TestSite",
               "webpage_url": "https://example.com/v/abc123"}

    def run_item(self, tmp, fname, exists, **over):
        o = dict(rr.DEFAULTS, outdir=tmp)
        o.update(over)
        out = fname + "\n" + json.dumps(self.DETAILS) + "\n"

        def fake_capture(args, cwd=None):
            return 0, out, ""
        app = SimpleNamespace(
            stop_flag=False, q=SimpleNamespace(put=lambda *a: None),
            log=lambda t: None, proc=None, item_lines=[], _capture=fake_capture)
        app._run_recipe = rr.App._run_recipe.__get__(app)
        for _name in ("_recipe_prepare", "_recipe_run", "_recipe_verify", "_recipe_finish"):
            setattr(app, _name, getattr(rr.App, _name).__get__(app, rr.App))
        app.ui = rr.App.ui.__get__(app)
        patcher = mock.patch.object(rr, "recipe_for",
                                    lambda url: ("example.com", {"name": "FakeRecipe"}))
        patcher.start()
        self.addCleanup(patcher.stop)
        item = {"url": "https://example.com/v/abc123", "opts": o}
        result = rr.App._run_item_with(app, "yt-dlp", "i1", item, o, None)
        return result, item

    def test_already_downloaded_still_writes_sidecars(self):
        with tempfile.TemporaryDirectory() as tmp:
            fname = os.path.join(tmp, "Show S01E01 [abc123].mp4")
            open(fname, "wb").close()
            result, item = self.run_item(tmp, fname, exists=True)
            self.assertEqual(result, ("Done", 0))
            self.assertEqual([i["filepath"] for i in item["infos"]], [fname])
            self.assertEqual(item["infos"][0].get("id"), "abc123")
            self.assertEqual(item["infos"][0].get("title"), "Show S01E01")

    def test_archive_skips_still_writes_sidecars(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = os.path.join(tmp, "archive.txt")
            with open(archive, "w", encoding="utf-8") as f:
                f.write("testsite abc123\n")
            self.addCleanup(setattr, rr, "ARCHIVE_FILE", rr.ARCHIVE_FILE)
            rr.ARCHIVE_FILE = archive
            fname = os.path.join(tmp, "Show S01E01 [abc123].mp4")
            result, item = self.run_item(tmp, fname, exists=False, archive=True)
            self.assertEqual(result, ("Done", 0, "Skipped (archive)"))
            self.assertEqual([i["filepath"] for i in item["infos"]], [fname])


class LogNoiseTests(unittest.TestCase):
    def test_iview_hls_subtitle_warning_is_dropped(self):
        warning = ("WARNING: [abc.net.au:iview] Ignoring subtitle tracks found in the HLS manifest; "
                   "if any subtitle tracks are missing, please report this issue")
        self.assertTrue(rr.is_noisy_warning(warning))
        for kept in ("WARNING: Ignoring something else entirely", "ERROR: [iview] geo-blocked",
                     "Note: the site thinks this connection is outside Australia.",
                     "Ignoring subtitle tracks found in the DASH manifest"):
            self.assertFalse(rr.is_noisy_warning(kept))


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
        self.addCleanup(setattr, ripper.net, "open_site", real_open_site)
        def flaky(req, timeout, *a, **kw):
            calls.append(1)
            if len(calls) < 3:
                raise http.client.IncompleteRead(b"ab", 10)
            return FakeReply(self.mpd)
        ripper.net.open_site = flaky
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
        self.addCleanup(setattr, ripper.net, "open_site", real_open_site)
        def gone(req, timeout, *a, **kw):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 404, "gone", {}, io.BytesIO(b""))
        ripper.net.open_site = gone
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


class NM3u8LogTests(unittest.TestCase):
    """N_m3u8DL-RE's redirected output glues log entries and progress-bar redraws together
    with almost no newlines - the captured reader must split the glue back apart (a real
    ThreeNow run logged 300 KB of progress bars and buried its own crash reason inside)."""

    BAR = "Vid 1280x720 | 2992 Kbps | 50 | Main ------------------------------ %s"
    AUD = "Aud 125 Kbps | en | Main             ------------------------------    %s"

    def test_glued_entries_split_into_single_lines(self):
        glued = ("20:30:41.253 INFO : Vid*CENC 1280x720 | 2992 Kbps | 096e | 375 Segments | ~12m30s"
                 "20:30:41.253 INFO : Vid*CENC 960x540 | 1196 Kbps | 1342 | 375 Segments | ~12m30s"
                 "20:30:41.254 INFO : Aud*CENC 759e | 125 Kbps | mp4a.40.2 | en | 379 Segments | ~12m31s")
        out = rr.split_nm3u8_log(glued)
        self.assertEqual(len(out), 3)
        self.assertTrue(out[0].startswith("20:30:41.253 INFO : Vid*CENC 1280x720"))
        self.assertTrue(out[2].startswith("20:30:41.254 INFO : Aud*CENC"))

    def test_entry_with_glued_bar_keeps_only_the_entry(self):
        line = ("20:30:41.661 WARN : Type: cenc" + self.BAR % "0/376 0.00% -0.00Bps --:--:--"
                + self.AUD % "0/100 0.00% -    -    --:--:--")
        self.assertEqual(rr.split_nm3u8_log(line), ["20:30:41.661 WARN : Type: cenc"])

    def test_pure_bar_run_is_dropped(self):
        bars = (self.BAR % "12/376 3.19% 7.92MB/270.76MB1.31MBps00:02:55"
                + self.AUD % "0/100 0.00%               -    -     --:--:--") * 40
        self.assertEqual(rr.split_nm3u8_log(bars), [])

    def test_crash_text_glued_into_a_bar_survives(self):
        crash = ("Unhandled exception: System.IO.IOException: The process cannot access the "
                 "file because it is being used by another process.")
        line = (self.BAR % "65/380 17.11% 2.05MB/12.16MB131.58KBps00:01:21" + crash
                + "20:31:05.000 INFO : [0x1]: Video, h264 (avc1), 1280x720")
        out = rr.split_nm3u8_log(line)
        self.assertEqual(len(out), 2)
        self.assertIn("Unhandled exception", out[0])
        self.assertIn("being used by another process", out[0])
        self.assertTrue(out[1].endswith("1280x720"))

    def test_bare_crash_line_is_kept(self):
        crash = ("Unhandled exception: System.IO.IOException: The process cannot access the "
                 "file because it is being used by another process.")
        self.assertEqual(rr.split_nm3u8_log(crash), [crash])


class NmTracksTests(unittest.TestCase):
    """The queue row's live progress for N_m3u8DL-RE runs. The tool prints one bar
    redraw per track glued straight onto the next with no newlines, and the audio/
    subtitle bars sit at 0.00% until their turn - the old "every N.N% in the chunk"
    scan let the idle 0.00 overwrite the video's real percentage, so TVNZ+ rows sat
    on 0 forever. Bars are keyed on their track label instead."""

    GLUED = ("Vid 1920x1080 | 4000 Kbps | Main ------------------------------ "
             "12/456 2.63% 7.92MB/270.76MB1.31MBps00:02:52"
             "Aud 128 Kbps | en | 2CH | Main   ------------------------------ "
             "0/100 0.00% -    -    --:--:--"
             "Sub en | wvtt | Subtitle         ------------------------------ "
             "0/100 0.00% -    -    --:--:--")

    def test_video_bar_drives_the_row(self):
        tracks = rr.nm_tracks(self.GLUED)
        self.assertEqual(dict((t[0], t[1:]) for t in tracks)["Vid"],
                         (12, 456, 2.63, "1.31MB/s", "00:02:52"))
        self.assertEqual(ripper.jobs.nm_row_text(tracks),
                         ("Downloading video 12/456", 2.63, "1.31MB/s", "00:02:52"))

    def test_idle_tracks_do_not_drag_the_row_to_zero(self):
        tracks = rr.nm_tracks(self.GLUED)
        self.assertEqual(dict((t[0], t[1:]) for t in tracks)["Aud"],
                         (0, 100, 0.0, "", ""))

    def test_audio_takes_over_when_video_is_done(self):
        bars = ("Vid 1920x1080 | 4000 Kbps | Main ------------------------------ "
                "456/456 100.00% -    -    --:--:--"
                "Aud 128 Kbps | en | 2CH | Main   ------------------------------ "
                "37/100 37.00% -0.66MBps00:00:04")
        row = ripper.jobs.nm_row_text(rr.nm_tracks(bars))
        self.assertEqual(row, ("Downloading audio 37/100", 37.0, "0.66MB/s", "00:00:04"))

    def test_all_bars_done_means_merging(self):
        bars = ("Vid 1920x1080 | 4000 Kbps | Main ------------------------------ "
                "456/456 100.00% -    -    --:--:--"
                "Aud 128 Kbps | en | 2CH | Main   ------------------------------ "
                "100/100 100.00% -    -    --:--:--")
        self.assertEqual(ripper.jobs.nm_row_text(rr.nm_tracks(bars)), ("Merging segments", 100.0, "", ""))

    def test_label_is_not_matched_mid_word(self):
        # "Subtitle" carries "Sub" inside it and a listing line carries "cencVid" -
        # neither may produce a phantom track
        bars = ("Sub en | wvtt | Subtitle         ------------------------------ "
                "0/100 0.00% -    -    --:--:--")
        self.assertEqual([t[0] for t in rr.nm_tracks(bars)], ["Sub"])
        self.assertEqual(rr.nm_tracks("Type: cencVid 1280x720 | 2992 Kbps"), [])

    def test_just_started_speed_loses_its_minus(self):
        bars = ("Vid 1920x1080 | 4000 Kbps | Main ------------------------------ "
                "1/456 0.22% -0.00Bps00:53:15")
        tracks = rr.nm_tracks(bars)
        self.assertEqual(tracks[0][4], "0.00B/s")
        self.assertEqual(tracks[0][5], "00:53:15")


class SmoothProgressTests(unittest.TestCase):
    """The row's speed and ETA ride a short rolling average instead of each
    tool's last-instant guess, so the numbers stop jumping."""

    def test_speed_and_eta_parsing(self):
        self.assertEqual(rr._speed_value("5.20MiB/s"), 5.20 * 1024 ** 2)
        self.assertEqual(rr._speed_value("1.31MB/s"), 1.31 * 1024 ** 2)
        self.assertEqual(rr._speed_value("2.00GiB/s"), 2.0 * 1024 ** 3)
        self.assertIsNone(rr._speed_value("Unknown B/s"))
        self.assertIsNone(rr._speed_value(""))
        self.assertEqual(rr._eta_value("00:03:12"), 192)
        self.assertEqual(rr._eta_value("1:00:00"), 3600)
        self.assertIsNone(rr._eta_value("-"))
        self.assertIsNone(rr._eta_value(""))

    def test_speed_and_eta_formatting(self):
        self.assertEqual(rr._speed_text(5.20 * 1024 ** 2), "5.20MiB/s")
        self.assertEqual(rr._speed_text(2.0 * 1024 ** 3), "2.00GiB/s")
        self.assertEqual(rr._speed_text(0.75 * 1024 ** 3), "768.00MiB/s")
        self.assertEqual(rr._speed_text(512), "512B/s")
        self.assertEqual(rr._eta_text(192), "00:03:12")
        self.assertEqual(rr._eta_text(-5), "00:00:00")

    def test_the_window_averages_its_samples(self):
        now = [0.0]
        smooth = ripper.jobs.SmoothProgress(clock=lambda: now[0])
        for speed in ("1.00MiB/s", "2.00MiB/s", "3.00MiB/s"):
            out = smooth.feed(speed, "00:01:00", "video")
            now[0] += 1
        self.assertEqual(out, ("2.00MiB/s", "00:01:00"))

    def test_samples_older_than_the_window_drop_off(self):
        now = [0.0]
        smooth = ripper.jobs.SmoothProgress(clock=lambda: now[0])
        smooth.feed("1.00MiB/s", "00:09:00", "video")
        now[0] += 20  # past the 15 s window: the early sample is gone
        out = smooth.feed("3.00MiB/s", "00:03:00", "video")
        self.assertEqual(out, ("3.00MiB/s", "00:03:00"))

    def test_a_new_stage_clears_the_window(self):
        now = [0.0]
        smooth = ripper.jobs.SmoothProgress(clock=lambda: now[0])
        smooth.feed("1.00MiB/s", "00:09:00", "video")
        out = smooth.feed("3.00MiB/s", "00:03:00", "audio")
        self.assertEqual(out, ("3.00MiB/s", "00:03:00"))  # not dragged by video's numbers

    def test_an_empty_sample_does_not_wipe_the_average(self):
        now = [0.0]
        smooth = ripper.jobs.SmoothProgress(clock=lambda: now[0])
        smooth.feed("2.00MiB/s", "00:02:00", "video")
        out = smooth.feed("", "", "video")  # N_m3u8DL-RE redraws with '-' early on
        self.assertEqual(out, ("2.00MiB/s", "00:02:00"))


class NmPhaseTests(unittest.TestCase):
    """The queue row should say what N_m3u8DL-RE is doing, not just a percentage."""

    def test_known_log_lines_map_to_phases(self):
        self.assertEqual(ripper.jobs.nm_phase("12:04:26.296 INFO : Loading URL: https://x"), "Choosing streams")
        self.assertEqual(ripper.jobs.nm_phase("12:04:29.011 INFO : Parsing streams..."), "Choosing streams")
        self.assertEqual(ripper.jobs.nm_phase("12:04:29.134 WARN : Writing meta json"), "Reading the stream list")
        self.assertEqual(ripper.jobs.nm_phase("12:04:40.001 INFO : Start downloading video segments"),
                         "Starting the download")
        self.assertEqual(ripper.jobs.nm_phase("12:05:10.001 INFO : Merging video segments into video.mp4"),
                         "Merging segments")
        self.assertEqual(ripper.jobs.nm_phase("12:05:20.001 INFO : Decrypting video.mp4"), "Decrypting")
        self.assertEqual(ripper.jobs.nm_phase("12:05:30.001 INFO : Multiplexing video+audio"), "Muxing")

    def test_unknown_lines_keep_the_old_label(self):
        self.assertEqual(ripper.jobs.nm_phase("12:04:26.296 INFO : N_m3u8DL-RE (Beta version) 20260628"), "")


class FinalNameTests(unittest.TestCase):
    """The worker must never see a bare file name as the save path - os.makedirs('')
    raises [WinError 3], which killed every protected-route download (ThreeNow/TVNZ+)."""

    def test_bare_name_gets_the_outdir(self):
        self.assertEqual(ripper.jobs.with_outdir("S01E01 - X [mac_1].mp4", r"C:\out"),
                         os.path.join(r"C:\out", "S01E01 - X [mac_1].mp4"))

    def test_full_path_is_left_alone(self):
        p = os.path.join(r"C:\out", "sub", "S01E01 - X [mac_1].mp4")
        self.assertEqual(ripper.jobs.with_outdir(p, r"C:\elsewhere"), p)

    def test_result_always_has_a_dirname(self):
        # the exact crash shape: os.path.dirname('') is '' -> os.makedirs('') raises
        for fname in ("a.mp4", "Show [x].mp4", os.path.join("out", "a.mp4")):
            final = ripper.jobs.with_outdir(os.path.splitext(fname)[0] + ".mp4", r"C:\out")
            self.assertTrue(os.path.dirname(final), "dirname must not be empty for %r" % fname)


class FakeJsonRead:
    """A tiny stand-in for open_site()'s reply: read() returns the bytes."""

    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class DohTests(unittest.TestCase):
    """When the system resolver refuses a name (filtered networks, some VPN tunnels),
    the app falls back to public DoH - over IP-literal endpoints, so it can't recurse."""

    def setUp(self):
        self._cache = dict(rr._doh_cache)
        self.addCleanup(rr._doh_cache.clear)
        self.addCleanup(rr._doh_cache.update, self._cache)
        self.addCleanup(setattr, rr, "_doh_query", rr._doh_query)

    def test_the_doh_endpoints_are_ip_literals(self):
        for template in rr._DOH_RESOLVERS:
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
        rr._doh_state["busy"] = True
        try:
            self.assertEqual(ripper.net.doh_resolve("x.example"), [])
        finally:
            rr._doh_state["busy"] = False

    def test_a_failed_lookup_falls_back_to_doh(self):
        import socket as socket_mod
        real_orig, real_resolve = rr._doh_state["orig"], ripper.net.doh_resolve
        self.addCleanup(rr._doh_state.__setitem__, "orig", real_orig)
        self.addCleanup(setattr, rr, "doh_resolve", real_resolve)
        def refused(host, port, *a, **kw):
            raise socket_mod.gaierror(11001, "lookup failed")
        rr._doh_state["orig"] = refused
        ripper.net.doh_resolve = lambda host: ["203.0.113.9"]
        answer = socket_mod.getaddrinfo("blocked.example", 443)
        self.assertEqual(answer[0][4][0], "203.0.113.9")
        self.assertEqual(answer[0][4][1], 443)

    def test_a_dohless_failure_still_raises(self):
        import socket as socket_mod
        real_orig, real_resolve = rr._doh_state["orig"], ripper.net.doh_resolve
        self.addCleanup(rr._doh_state.__setitem__, "orig", real_orig)
        self.addCleanup(setattr, rr, "doh_resolve", real_resolve)
        def refused(host, port, *a, **kw):
            raise socket_mod.gaierror(11001, "lookup failed")
        rr._doh_state["orig"] = refused
        ripper.net.doh_resolve = lambda host: []
        with self.assertRaises(socket_mod.gaierror):
            socket_mod.getaddrinfo("still-broken.example", 443)

    def test_a_working_resolver_is_untouched(self):
        import socket
        real_orig = rr._doh_state["orig"]
        asked = []
        self.addCleanup(rr._doh_state.__setitem__, "orig", real_orig)
        def fine(host, port, *a, **kw):
            asked.append(host)
            return real_orig(host, port, *a, **kw)
        rr._doh_state["orig"] = fine
        socket.getaddrinfo("localhost", 0)
        self.assertEqual(asked, ["localhost"])




class NZSiteTests(unittest.TestCase):
    """TVNZ+ and ThreeNow: URL routing, the NZ connection, and the play-data plumbing."""

    def setUp(self):
        ripper.nz.set_nz_proxy("")
        self.addCleanup(ripper.nz.set_nz_proxy, "")
        ripper.nz._NZ_STREAM_HOSTS.clear()
        self.addCleanup(ripper.nz._NZ_STREAM_HOSTS.clear)

    # -- the NZ connection ----------------------------------------------------
    def test_no_nz_proxy_means_direct(self):
        self.assertIsNone(ripper.nz.nz_proxy_for("https://www.tvnz.co.nz/player/tvepisode/x"))
        self.assertIsNone(rr.proxy_for("https://www.tvnz.co.nz/x"))

    def test_nz_proxy_covers_the_whole_tvnz_chain(self):
        ripper.nz.set_nz_proxy("socks5://nz:1080")
        for url in ("https://www.tvnz.co.nz/player/tvepisode/x",
                    "https://edge-api.tvnz.co.nz/media/content/authorize",
                    "https://rest-prod-tvnz.evergentpd.com/tvnz/getEntitlements",
                    "https://data-store-cdn.cms-api.tvnz.co.nz/content/x"):
            self.assertEqual(rr.proxy_for(url), "socks5://nz:1080", url)

    def test_nz_proxy_leaves_other_sites_alone(self):
        ripper.nz.set_nz_proxy("socks5://nz:1080")
        for url in ("https://www.threenow.co.nz/shows/x/mac_sh_1/mac_2",
                    "https://7plus.com.au/x", "https://evergent.example/x"):
            self.assertIsNone(rr.proxy_for(url), url)

    def test_nz_proxy_covers_stream_hosts_learned_from_authorize(self):
        ripper.nz.set_nz_proxy("socks5://nz:1080")
        ripper.nz._NZ_STREAM_HOSTS.append("vod.example-cdn.net")
        self.assertEqual(rr.proxy_for("https://vod.example-cdn.net/a/b.mpd"), "socks5://nz:1080")
        self.assertIsNone(rr.proxy_for("https://other.example-cdn.net/a.mpd"))

    def test_nz_proxy_beats_the_per_site_table(self):
        rr.set_proxies("tvnz.co.nz http://table:1")
        self.addCleanup(rr.set_proxies, "")
        ripper.nz.set_nz_proxy("http://nz:2")
        self.assertEqual(rr.proxy_for("https://www.tvnz.co.nz/x"), "http://nz:2")
        self.assertEqual(rr.proxy_for("https://threenow.co.nz/x"), None)
        ripper.nz.set_nz_proxy("")
        self.assertEqual(rr.proxy_for("https://www.tvnz.co.nz/x"), "http://table:1")

    def test_nz_proxy_validation(self):
        self.assertTrue(ripper.nz.set_nz_proxy("127.0.0.1:8080"))
        self.assertFalse(ripper.nz.set_nz_proxy("socks5://127.0.0.1:1080"))
        self.assertFalse(ripper.nz.set_nz_proxy(""))
        self.assertEqual(ripper.nz._NZ_PROXY[0], "")

    def test_nz_connection_test_words_an_unset_connection(self):
        self.assertIn("No NZ connection", ripper.nz.nz_connection_test(""))
        self.assertIn("No NZ connection", ripper.nz.nz_connection_test(None))

    # -- URL routing ----------------------------------------------------------
    def test_tvnz_urls_route(self):
        for url in ("https://www.tvnz.co.nz/player/tvepisode/colin-from-accounts-s1-e1-flash",
                    "https://www.tvnz.co.nz/player/tvepisode/shortland-street-s2026-e49-shortland-street"):
            self.assertRegex(url, ripper.nz.TVNZ_EPISODE, url)
        for url in ("https://www.tvnz.co.nz/tvseries/colin-from-accounts",
                    "https://www.tvnz.co.nz/tvseries/shortland-street/"):
            self.assertRegex(url, ripper.nz.TVNZ_SHOW, url)
        self.assertIsNone(ripper.nz.TVNZ_EPISODE.search("https://www.tvnz.co.nz/tvseries/colin-from-accounts"))

    def test_threenow_urls_route(self):
        ep = "https://www.threenow.co.nz/shows/the-blame/episode-1/mac_sh_179659/mac_11890314"
        m = ripper.nz.THREENOW_EPISODE.search(ep)
        self.assertEqual(m.groups(), ("the-blame", "179659", "mac_11890314"))
        m = ripper.nz.THREENOW_EPISODE.search("https://www.threenow.co.nz/shows/the-blame/mac_sh_179659/mac_9")
        self.assertEqual(m.groups(), ("the-blame", "179659", "mac_9"))
        # newer catalogue ids drop the mac_ prefix entirely (M<digits>-<digits>)
        m = ripper.nz.THREENOW_EPISODE.search(
            "https://www.threenow.co.nz/shows/7-days/episode-19/mac_sh_61183/M112814-671")
        self.assertEqual(m.groups(), ("7-days", "61183", "M112814-671"))
        show = ripper.nz.THREENOW_SHOW.search("https://www.threenow.co.nz/shows/the-blame/mac_sh_179659")
        self.assertEqual(show.groups(), ("the-blame", "179659"))
        self.assertIsNone(ripper.nz.THREENOW_EPISODE.search("https://www.threenow.co.nz/shows/the-blame/mac_sh_179659"))

    def test_threenow_movies_say_so(self):
        with self.assertRaises(ripper.nz.NZError) as ctx:
            rr.threenow_resolve("https://www.threenow.co.nz/movies/a-film/mac_123")
        self.assertIn("movies aren't in yet", str(ctx.exception))
        with self.assertRaises(ripper.nz.NZError) as ctx:
            rr.threenow_resolve("https://www.threenow.co.nz/")
        self.assertIn("not a ThreeNow episode address", str(ctx.exception))

    # -- the device token -----------------------------------------------------
    def test_device_token_signs_the_decoded_secret(self):
        import base64
        import hmac
        secret = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="  # a made-up register reply
        jwt = ripper.nz._tvnz_device_jwt("1a2b3c4d-5e6f-4a2b-8c9d-0e1f2a3b4c5d", secret)
        head, body, sig = jwt.split(".")
        decode = lambda s: json.loads(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)))
        self.assertEqual(decode(head), {"alg": "HS256", "typ": "JWT"})
        claims = decode(body)
        self.assertEqual(claims["deviceId"], "1a2b3c4d-5e6f-4a2b-8c9d-0e1f2a3b4c5d")
        self.assertEqual(claims["aud"], "playback-auth-service")
        self.assertEqual(round(claims["exp"] - claims["iat"]), 30)
        msg = ("%s.%s" % (head, body)).encode()
        raw = base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4))
        self.assertTrue(hmac.compare_digest(hmac.new(base64.b64decode(secret), msg,
                                                     rr.hashlib.sha256).digest(), raw))
        self.assertFalse(hmac.compare_digest(hmac.new(secret.encode(), msg,
                                                      rr.hashlib.sha256).digest(), raw))

    # -- caption shapes -------------------------------------------------------
    def test_text_tracks_from_every_shape(self):
        one = [{"src": "https://cdn/en.vtt", "srclang": "en", "label": "English", "kind": "captions"}]
        self.assertEqual(ripper.nz._nz_text_tracks("https://cdn/sub.vtt"),
                         [{"src": "https://cdn/sub.vtt", "srclang": "en", "label": "subtitles",
                           "kind": "captions"}])
        self.assertEqual(ripper.nz._nz_text_tracks(["https://cdn/mi.vtt"]),
                         [{"src": "https://cdn/mi.vtt", "srclang": "en", "label": "subtitles",
                           "kind": "captions"}])
        self.assertEqual(ripper.nz._nz_text_tracks({"mi": "https://cdn/mi.vtt"}),
                         [{"src": "https://cdn/mi.vtt", "srclang": "mi", "label": "mi",
                           "kind": "captions"}])
        self.assertEqual(ripper.nz._nz_text_tracks([{"url": "https://cdn/en.vtt", "language": "en-NZ",
                                              "name": "English"}]), one)
        self.assertEqual(ripper.nz._nz_text_tracks([{"src": "https://cdn/en.vtt", "srclang": "en-NZ",
                                              "label": "English"}]), one)
        self.assertEqual(ripper.nz._nz_text_tracks(None), [])
        self.assertEqual(ripper.nz._nz_text_tracks(["ftp://nope"]), [])

    # -- the sign-in state ----------------------------------------------------
    def test_signin_state_needs_an_unexpired_token(self):
        saved = rr._load_json
        self.addCleanup(setattr, rr, "_load_json", saved)
        rr._load_json = lambda path, default: {}
        self.assertEqual(ripper.nz.tvnz_signin_state(), "no")
        rr._load_json = lambda path, default: {"accessToken": "x", "expiresAt": time.time() - 10}
        self.assertEqual(ripper.nz.tvnz_signin_state(), "no")
        rr._load_json = lambda path, default: {"accessToken": "x", "expiresAt": time.time() + 3600}
        self.assertEqual(ripper.nz.tvnz_signin_state(), "ready")

    def test_harvest_reads_firefox_localstorage(self):
        import sqlite3
        saved_profiles, saved_load, saved_save = ripper.sites.firefox_profiles, rr._load_json, rr._save_json
        self.addCleanup(setattr, rr, "firefox_profiles", saved_profiles)
        self.addCleanup(setattr, rr, "_load_json", saved_load)
        self.addCleanup(setattr, rr, "_save_json", saved_save)
        at = ("eyJhbGciOiJSUzI1NiJ9.eyJleHAiOjE3OTcyMzI1NDh9.SIGNATURE")
        written = {}

        def fake_save(path, data):
            written[path] = data
        rr._save_json = fake_save
        rr._load_json = lambda path, default: {}
        with tempfile.TemporaryDirectory() as prof:
            db = os.path.join(prof, "webappsstore.sqlite")
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE webappsstore2 (originAttributes, originKey, scope, key, value)")
            con.execute("INSERT INTO webappsstore2 VALUES ('', '', ?, ?, ?)",
                        ("nz.co.tvnz.www.:https:443", "accessToken", at))
            con.execute("INSERT INTO webappsstore2 VALUES ('', '', ?, ?, ?)",
                        ("nz.co.tvnz.www.:https:443", "contactID", "contact-123"))
            con.commit()
            con.close()
            ripper.sites.firefox_profiles = lambda root=None: [prof]
            self.assertTrue(ripper.nz.tvnz_harvest_firefox())
        path = written.get(ripper.nz.TVNZ_TOKEN_FILE) or {}
        self.assertEqual(path.get("accessToken"), at)
        self.assertEqual(path.get("contactID"), "contact-123")
        self.assertEqual(path.get("expiresAt"), 1797232548.0)
        # no tvnz rows -> nothing saved
        with tempfile.TemporaryDirectory() as prof:
            db = os.path.join(prof, "webappsstore.sqlite")
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE webappsstore2 (originAttributes, originKey, scope, key, value)")
            con.commit()
            con.close()
            ripper.sites.firefox_profiles = lambda root=None: [prof]
            self.assertFalse(ripper.nz.tvnz_harvest_firefox())

    # -- the ThreeNow play data ----------------------------------------------
    def fullscreen_fixture(self):
        return {"name": "The Blame", "seasons": [{"seasonNumber": 1, "episodes": [
            {"videoId": "mac_11890314", "externalMediaId": "6407856818112", "name": "Episode 1",
             "episode": 1, "showTitle": "The Blame", "expiryDate": "2029-01-01T00:00:00Z"}]}]}

    def brightcove_fixture(self):
        return {"sources": [
            {"src": "https://manifest.prod.boltdns.net/x/playlist.m3u8", "type": "application/x-mpegURL"},
            {"src": "https://manifest.prod.boltdns.net/x/manifest.mpd", "type": "application/dash+xml",
             "key_systems": {"com.widevine.alpha": {"license_url": "https://manifest.prod.boltd.net/lic"}}}],
            "text_tracks": [{"src": "https://manifest.prod.boltdns.net/en.vtt", "srclang": "en",
                             "kind": "captions"}]}

    def test_threenow_resolve_builds_the_protected_route(self):
        saved_api, saved_open = ripper.sites._api_json, ripper.net.open_site
        self.addCleanup(setattr, rr, "_api_json", saved_api)
        self.addCleanup(setattr, ripper.net, "open_site", saved_open)
        calls = []

        def fake_api(url, headers=None, timeout=15):
            calls.append(url)
            if "fullscreen.nz" in url:
                return self.fullscreen_fixture()
            return self.brightcove_fixture()
        ripper.sites._api_json = fake_api

        class FakeRead:
            def __init__(self, body):
                self.body = body

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        mpd = ('<MPD><ContentComponent/><ContentProtection value="cenc"/>'
               '<cenc:pssh>AAAA</cenc:pssh>'
               ' bc:licenseAcquisitionUrl="http://manifest.prod.boltdns.net/fresh?token=2&amp;x=1"/>'
               '</MPD>')
        ripper.net.open_site = lambda req, timeout, *a, **kw: FakeRead(mpd.encode())
        out = rr.threenow_resolve(
            "https://www.threenow.co.nz/shows/the-blame/episode-1/mac_sh_179659/mac_11890314")
        self.assertEqual(len(calls), 2)
        self.assertIn("/shows/179659", calls[0])
        self.assertIn("/videos/6407856818112", calls[1])
        self.assertEqual(out["source"]["src"], "https://manifest.prod.boltdns.net/x/manifest.mpd")
        # the manifest's fresher licence address wins over the catalogue reply's
        self.assertEqual(out["source"]["key_systems"]["com.widevine.alpha"]["license_url"],
                         "http://manifest.prod.boltdns.net/fresh?token=2&x=1")
        self.assertEqual(out["info"]["series"], "The Blame")
        self.assertEqual(out["info"]["season_number"], 1)
        self.assertEqual(out["info"]["episode_number"], 1)
        self.assertIn("S01E01 - Episode 1", out["info"]["title"])
        self.assertEqual(out["text_tracks"][0]["src"], "https://manifest.prod.boltdns.net/en.vtt")

    def test_threenow_resolve_takes_m_style_video_ids(self):
        saved_api, saved_open = ripper.sites._api_json, ripper.net.open_site
        self.addCleanup(setattr, rr, "_api_json", saved_api)
        self.addCleanup(setattr, ripper.net, "open_site", saved_open)
        catalogue = {"name": "7 Days", "seasons": [{"seasonNumber": 19, "episodes": [
            {"videoId": "M112814-671", "externalMediaId": "6407856819999", "name": "Episode 19",
             "episode": 19, "showTitle": "7 Days", "expiryDate": "2029-01-01T00:00:00Z"}]}]}
        ripper.sites._api_json = lambda url, headers=None, timeout=15: catalogue if "/shows/" in url \
            else self.brightcove_fixture()

        class FakeRead:
            def __init__(self, body):
                self.body = body

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        ripper.net.open_site = lambda req, timeout, *a, **kw: FakeRead(b"<MPD/>")
        out = rr.threenow_resolve(
            "https://www.threenow.co.nz/shows/7-days/episode-19/mac_sh_61183/M112814-671")
        self.assertEqual(out["info"]["id"], "M112814-671")
        self.assertIn("[M112814-671]", out["fname"])
        self.assertEqual(out["info"]["series"], "7 Days")
        self.assertEqual(out["info"]["episode_number"], 19)
        self.assertEqual(out["source"]["src"], "https://manifest.prod.boltdns.net/x/manifest.mpd")

    def test_threenow_resolve_words_a_gone_episode(self):
        saved_api = ripper.sites._api_json
        self.addCleanup(setattr, rr, "_api_json", saved_api)
        ripper.sites._api_json = lambda url, headers=None, timeout=15: {"seasons": []}
        with self.assertRaises(ripper.nz.NZError) as ctx:
            rr.threenow_resolve(
                "https://www.threenow.co.nz/shows/the-blame/episode-1/mac_sh_179659/mac_11890314")
        self.assertIn("left the service", str(ctx.exception))

    # -- the TVNZ+ play chain -------------------------------------------------
    def fake_tvnz_chain(self, authorize_body=None):
        """A fake TVNZ+ edge/evergent: entitlements, register and authorize in memory."""
        saved_post, saved_open, saved_api = ripper.nz._tvnz_post, ripper.net.open_site, ripper.sites._api_json
        saved_hf, saved_hc = ripper.nz.tvnz_harvest_firefox, ripper.nz.tvnz_harvest_chromium
        self.addCleanup(setattr, rr, "_tvnz_post", saved_post)
        self.addCleanup(setattr, ripper.net, "open_site", saved_open)
        self.addCleanup(setattr, rr, "_api_json", saved_api)
        self.addCleanup(setattr, rr, "tvnz_harvest_firefox", saved_hf)
        self.addCleanup(setattr, rr, "tvnz_harvest_chromium", saved_hc)
        ripper.nz.tvnz_harvest_firefox = lambda log=None: False  # the browser harvests stay offline
        ripper.nz.tvnz_harvest_chromium = lambda log=None: False
        state = {"authorize": None, "register": None}

        def fake_post(url, body, headers=None):
            if url.endswith("/getEntitlements"):
                return {"GetEntitlementsResponseMessage": {"responseCode": "1",
                                                           "ovatToken": "JWE- ovat"}}
            if url.endswith("/oauth2/token"):
                raise AssertionError("oauth2 goes through open_site")
            if url.endswith("/device/app/register"):
                state["register"] = (body, headers)
                return {"header": {"code": 0}, "data": {"secret": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",
                                                        "expiry": 30, "deviceId": "reg-dev"}}
            if url.endswith("/media/content/authorize"):
                state["authorize"] = (body, headers)
                return authorize_body or {"header": {"code": 0}, "data": {
                    "contentUrl": "https://vod.tvnz-cdn.example/manifest.mpd",
                    "licenseUrl": "https://vod.tvnz-cdn.example/licence",
                    "licenseToken": "cat-token",
                    "subtitle": ["https://subs.tvnz-cdn.example/en.vtt"]}}
            raise AssertionError(url)
        ripper.nz._tvnz_post = fake_post
        ripper.net.open_site = lambda req, timeout, *a, **kw: FakeJsonRead(json.dumps(
            {"access_token": "edge-token"}).encode())
        ripper.sites._api_json = lambda url, headers=None, timeout=15: {"data": {}}
        return state

    def test_tvnz_authorize_runs_the_whole_chain(self):
        saved_load, saved_save = rr._load_json, rr._save_json
        self.addCleanup(setattr, rr, "_load_json", saved_load)
        self.addCleanup(setattr, rr, "_save_json", saved_save)
        rr._load_json = lambda path, default: {"accessToken": "at", "contactID": "c-1"}
        devices = {}
        rr._save_json = lambda path, data: devices.__setitem__(path, data)
        state = self.fake_tvnz_chain()
        play = rr.tvnz_authorize("colin-from-accounts-s1-e1-flash")
        self.assertEqual(play["contentUrl"], "https://vod.tvnz-cdn.example/manifest.mpd")
        body, headers = state["authorize"]
        self.assertEqual(body["contentId"], "colin-from-accounts-s1-e1-flash")
        self.assertEqual(body["drm"], "widevine")
        self.assertEqual(headers["x-authorization"], "JWE- ovat")
        self.assertEqual(headers["x-device-id"].count("."), 2)  # the device token is a JWT
        self.assertEqual(headers["x-device-id"], body["deviceToken"])
        # the device was persisted for next time, and the stream host joined the NZ set
        self.assertEqual(devices[ripper.nz.TVNZ_DEVICE_FILE]["deviceId"], "reg-dev")
        self.assertIn("vod.tvnz-cdn.example", ripper.nz._NZ_STREAM_HOSTS)

    def test_tvnz_registers_the_signin_device_not_a_made_up_one(self):
        # TVNZ's register refuses a fresh uuid ("Invalid or missing device identifier"):
        # the device id must be the one the sign-in minted (the browser's 'deviceref').
        saved_load, saved_save = rr._load_json, rr._save_json
        self.addCleanup(setattr, rr, "_load_json", saved_load)
        self.addCleanup(setattr, rr, "_save_json", saved_save)
        rr._load_json = lambda path, default: (
            {"accessToken": "at", "contactID": "c-1", "deviceId": "dev-from-signin"}
            if path == ripper.nz.TVNZ_TOKEN_FILE else default)
        rr._save_json = lambda path, data: None
        state = self.fake_tvnz_chain()
        rr.tvnz_authorize("x")
        self.assertEqual(state["register"][0]["uniqueId"], "dev-from-signin")

    def test_tvnz_geo_error_is_worded_for_people(self):
        saved_load, saved_save = rr._load_json, rr._save_json
        self.addCleanup(setattr, rr, "_load_json", saved_load)
        self.addCleanup(setattr, rr, "_save_json", saved_save)
        rr._load_json = lambda path, default: {"accessToken": "at", "contactID": "c-1"}
        rr._save_json = lambda path, data: None
        self.fake_tvnz_chain(authorize_body={
            "header": {"code": -1, "errors": [{"code": "40050151", "description": "Not entitled to play"}]}})
        with self.assertRaises(ripper.nz.TVNZGeoError) as ctx:
            rr.tvnz_authorize("x")
        self.assertIn("only plays in New Zealand", str(ctx.exception))
        self.assertIn("NZ connection", str(ctx.exception))

    def test_tvnz_authorize_picks_up_a_browser_signin_when_it_has_none(self):
        # a sign-in made in Firefox/Edge/Chrome since - no dialog visit needed
        saved_load, saved_save = rr._load_json, rr._save_json
        saved_hf, saved_hc = ripper.nz.tvnz_harvest_firefox, ripper.nz.tvnz_harvest_chromium
        self.addCleanup(setattr, rr, "_load_json", saved_load)
        self.addCleanup(setattr, rr, "_save_json", saved_save)
        self.addCleanup(setattr, rr, "tvnz_harvest_firefox", saved_hf)
        self.addCleanup(setattr, rr, "tvnz_harvest_chromium", saved_hc)
        rr._load_json = lambda path, default=None: {}
        rr._save_json = lambda path, data: None
        self.fake_tvnz_chain()

        def fake_firefox_harvest(log=None):
            rr._load_json = lambda path, default=None: {"accessToken": "fresh", "contactID": "c-1"}
            return True
        ripper.nz.tvnz_harvest_firefox = fake_firefox_harvest
        play = rr.tvnz_authorize("x")
        self.assertEqual(play["contentUrl"], "https://vod.tvnz-cdn.example/manifest.mpd")

    def test_tvnz_signin_error_when_the_token_has_run_out(self):
        saved_post, saved_load = ripper.nz._tvnz_post, rr._load_json
        saved_hf, saved_hc = ripper.nz.tvnz_harvest_firefox, ripper.nz.tvnz_harvest_chromium
        self.addCleanup(setattr, rr, "_tvnz_post", saved_post)
        self.addCleanup(setattr, rr, "_load_json", saved_load)
        self.addCleanup(setattr, rr, "tvnz_harvest_firefox", saved_hf)
        self.addCleanup(setattr, rr, "tvnz_harvest_chromium", saved_hc)
        rr._load_json = lambda path, default: {"accessToken": "at", "contactID": "c-1"}
        ripper.nz.tvnz_harvest_firefox = lambda log=None: False
        ripper.nz.tvnz_harvest_chromium = lambda log=None: False
        ripper.nz._tvnz_post = lambda url, body, headers=None: {
            "GetEntitlementsResponseMessage": {"responseCode": "0",
                                               "failureMessage": [{"errorCode": "111111111"}]}}
        with self.assertRaises(ripper.nz.TVNZSigninError) as ctx:
            rr.tvnz_authorize("x")
        self.assertIn("run out", str(ctx.exception))

    def test_tvnz_resolve_uses_the_catalogue_for_names(self):
        saved_api, saved_auth = ripper.sites._api_json, rr.tvnz_authorize
        self.addCleanup(setattr, rr, "_api_json", saved_api)
        self.addCleanup(setattr, rr, "tvnz_authorize", saved_auth)
        ripper.sites._api_json = lambda url, headers=None, timeout=15: {"data": {
            "lon": [{"n": "Flash"}], "lostl": [{"n": "Colin from Accounts"}],
            "snum": 1, "epnum": 1, "ed_dt": "2029-07-31T11:59:59Z"}}
        rr.tvnz_authorize = lambda cid, log=None: {
            "contentUrl": "https://vod.example/m.mpd", "licenseUrl": "https://vod.example/lic",
            "licenseToken": "cat", "subtitle": ["https://subs.example/en.vtt"]}
        out = rr.tvnz_resolve("https://www.tvnz.co.nz/player/tvepisode/colin-from-accounts-s1-e1-flash")
        self.assertEqual(out["info"]["title"], "Flash")
        self.assertEqual(out["info"]["series"], "Colin from Accounts")
        self.assertEqual(out["info"]["season_number"], 1)
        self.assertEqual(out["info"]["episode_number"], 1)
        self.assertIn("S01E01", out["fname"])
        self.assertEqual(out["licence_headers"], {"common-access-token": "cat"})
        self.assertEqual(out["text_tracks"][0]["src"], "https://subs.example/en.vtt")

    # -- the show listings ----------------------------------------------------
    def test_tvnz_show_listing_pages_through_and_skips_expired(self):
        saved_api = ripper.sites._api_json
        self.addCleanup(setattr, rr, "_api_json", saved_api)

        def fake_api(url, headers=None, timeout=15):
            if "/tvseries/" in url:
                return {"data": {"id": "SERIES", "lon": [{"n": "Colin from Accounts"}]}}
            if "/seasons?" in url:
                return {"data": [{"id": "SEASON", "snum": 1}]}
            if "pageNumber=1" in url:
                return {"data": [
                    {"nu": "ep-1", "lon": [{"n": "One"}], "snum": 1, "epnum": 1,
                     "ed_dt": "2029-01-01T00:00:00Z"},
                    {"nu": "ep-old", "lon": [{"n": "Old"}], "snum": 1, "epnum": 2,
                     "ed_dt": "2020-01-01T00:00:00Z"}]}
            return {"data": []}
        ripper.sites._api_json = fake_api
        entries = ripper.nz.tvnz_show_episodes("colin-from-accounts")
        self.assertEqual(entries, [
            ("S01E01 - One", "https://www.tvnz.co.nz/player/tvepisode/ep-1", "1", "1")])

    def test_threenow_show_listing(self):
        saved_api = ripper.sites._api_json
        self.addCleanup(setattr, rr, "_api_json", saved_api)
        ripper.sites._api_json = lambda url, headers=None, timeout=15: self.fullscreen_fixture()
        entries = ripper.nz.threenow_show_episodes("179659", "the-blame")
        self.assertEqual(entries, [(
            "S01E01 - Episode 1",
            "https://www.threenow.co.nz/shows/the-blame/episode-1/mac_sh_179659/mac_11890314",
            "1", "1")])

    def test_list_entries_routes_the_nz_shows(self):
        saved = (ripper.nz.tvnz_show_episodes, ripper.nz.threenow_show_episodes)
        self.addCleanup(setattr, rr, "tvnz_show_episodes", saved[0])
        self.addCleanup(setattr, rr, "threenow_show_episodes", saved[1])
        hits = []
        ripper.nz.tvnz_show_episodes = lambda slug, log=None: hits.append("tvnz") or [
            ("S01E01 - X", "https://www.tvnz.co.nz/player/tvepisode/x", "1", "1")]
        ripper.nz.threenow_show_episodes = lambda sid, slug="", log=None: hits.append("three") or [
            ("S01E01 - Y", "https://www.threenow.co.nz/shows/s/episode-1/mac_sh_1/mac_2", "1", "1")]
        self.assertEqual(rr.list_entries("yt-dlp", "https://www.tvnz.co.nz/tvseries/colin-from-accounts",
                                         {}, log=None)[0]["url"],
                         "https://www.tvnz.co.nz/player/tvepisode/x")
        self.assertEqual(rr.list_entries("yt-dlp", "https://www.threenow.co.nz/shows/the-blame/mac_sh_9",
                                         {}, log=None)[0]["url"],
                         "https://www.threenow.co.nz/shows/s/episode-1/mac_sh_1/mac_2")
        self.assertEqual(hits, ["tvnz", "three"])

    # -- the licence request's headers ----------------------------------------
    def test_tvnz_licence_headers_carry_the_edge_token(self):
        self.assertEqual(rr._tvnz_licence_headers({"edgeToken": "ET", "licenseToken": "CAT"}),
                         {"Authorization": "Bearer ET", "common-access-token": "CAT"})

    def test_tvnz_licence_headers_edge_token_only_or_none(self):
        self.assertEqual(rr._tvnz_licence_headers({"edgeToken": "ET"}),
                         {"Authorization": "Bearer ET"})
        self.assertEqual(rr._tvnz_licence_headers({"licenseToken": "CAT"}),
                         {"common-access-token": "CAT"})
        self.assertIsNone(rr._tvnz_licence_headers({}))

    def test_tvnz_authorize_hands_the_edge_token_to_the_recipe(self):
        saved = (ripper.nz._tvnz_post, ripper.net.open_site, rr._load_json, rr._save_json, ripper.nz._tvnz_device_jwt,
                 ripper.nz._tvnz_tokens, ripper.nz.tvnz_harvest_firefox, ripper.nz.tvnz_harvest_chromium)
        self.addCleanup(setattr, rr, "_tvnz_post", saved[0])
        self.addCleanup(setattr, ripper.net, "open_site", saved[1])
        self.addCleanup(setattr, rr, "_load_json", saved[2])
        self.addCleanup(setattr, rr, "_save_json", saved[3])
        self.addCleanup(setattr, rr, "_tvnz_device_jwt", saved[4])
        self.addCleanup(setattr, rr, "_tvnz_tokens", saved[5])
        self.addCleanup(setattr, rr, "tvnz_harvest_firefox", saved[6])
        self.addCleanup(setattr, rr, "tvnz_harvest_chromium", saved[7])
        ripper.nz._tvnz_tokens = lambda: {"accessToken": "AT", "contactID": "C1", "deviceId": "D1"}
        rr._load_json = lambda path, default=None: {"deviceId": "D1", "secret": "S"}
        rr._save_json = lambda path, data: None
        ripper.nz._tvnz_device_jwt = lambda device_id, secret: "JWT"
        ripper.nz.tvnz_harvest_firefox = lambda log=None: False
        ripper.nz.tvnz_harvest_chromium = lambda log=None: False
        def fake_post(url, body, headers=None):
            if "/getEntitlements" in url:
                return {"GetEntitlementsResponseMessage": {"ovatToken": "OV"}}
            if "/oauth2/token" not in url:
                if "/device/app/register" in url:
                    return {"data": {"deviceId": "D1", "secret": "S"}}
                if "/media/content/authorize" in url:
                    return {"header": {"code": 0}, "data": {
                        "contentUrl": "https://vod-origin-cdn.cms-api.tvnz.co.nz/v1/dash/a.mpd",
                        "licenseUrl": "https://go-widevine-proxy-cdn.edge-api.tvnz.co.nz/wvp/getlicense?ptoken=P"}}
            return {}
        ripper.nz._tvnz_post = fake_post
        class FakeTokenReply:
            def __init__(self, body): self.body = body
            def read(self): return self.body
            def __enter__(self): return self
            def __exit__(self, *a): return False
        ripper.net.open_site = lambda req, timeout, *a, **kw: FakeTokenReply(
            json.dumps({"access_token": "EDGE"}).encode())
        play = rr.tvnz_authorize("taskmaster-nz-1")
        self.assertEqual(play["edgeToken"], "EDGE")
        self.assertEqual(rr._tvnz_licence_headers(play), {"Authorization": "Bearer EDGE"})

    def test_tvnz_resolve_wires_the_licence_headers(self):
        play = {"contentUrl": "https://vod-origin-cdn.cms-api.tvnz.co.nz/v1/dash/x/index.mpd",
                "licenseUrl": "https://go-widevine-proxy-cdn.edge-api.tvnz.co.nz/wvp/getlicense"
                              "?service=tvnz&version=1.0&ptoken=abc",
                "edgeToken": "ET"}
        saved = (rr.tvnz_authorize, ripper.sites._api_json)
        self.addCleanup(setattr, rr, "tvnz_authorize", saved[0])
        self.addCleanup(setattr, rr, "_api_json", saved[1])
        rr.tvnz_authorize = lambda content_id, log=None: play
        ripper.sites._api_json = lambda url, headers=None, timeout=15: {"data": {}}
        rec = rr.tvnz_resolve("https://www.tvnz.co.nz/player/tvepisode/taskmaster-nz-1")
        self.assertEqual(rec["licence_headers"], {"Authorization": "Bearer ET"})
        # the manifest and the licence host it learned both ride the NZ connection
        ripper.nz.set_nz_proxy("http://nz:1")
        self.assertEqual(rr.proxy_for(rec["source"]["src"]), "http://nz:1")
        self.assertEqual(rr.proxy_for(rec["source"]["key_systems"]["com.widevine.alpha"]["license_url"]),
                         "http://nz:1")

    def test_tvnz_manifest_url_drops_the_ad_stitching(self):
        # the play service's address asks for the ad-stitched manifest: dropping its
        # ads.* query params yields the clean episode as a single period
        url = ("https://vod-origin-cdn.cms-api.tvnz.co.nz/v1/dash/h/index.mpd"
               "?filter=video&ads.ad_rule=1&ads.output=xml_vmap1"
               "&python_pipeline_config=ttml_removal")
        clean = ripper.nz._tvnz_clean_manifest_url(url)
        self.assertNotIn("ads.", clean)
        self.assertIn("filter=video", clean)
        self.assertIn("python_pipeline_config=ttml_removal", clean)

    def test_tvnz_manifest_url_without_ads_params_is_untouched(self):
        plain = "https://vod-origin-cdn.cms-api.tvnz.co.nz/v1/dash/h/index.mpd?filter=video"
        self.assertEqual(ripper.nz._tvnz_clean_manifest_url(plain), plain)
        self.assertEqual(ripper.nz._tvnz_clean_manifest_url(""), "")
        self.assertIsNone(ripper.nz._tvnz_clean_manifest_url(None))



class TvnzMpdFetchRetryTests(unittest.TestCase):
    """TVNZ+'s manifest CDN sometimes hangs up mid-download (observed live: short reads
    on ~1 in 3 fetches of the same manifest) - the fetch retries instead of giving up,
    but a 4xx answer is definitive and is not retried."""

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
        self.addCleanup(setattr, ripper.net, "open_site", real_open_site)
        def flaky(req, timeout, *a, **kw):
            calls.append(1)
            if len(calls) < 3:
                raise http.client.IncompleteRead(b"ab", 10)
            return FakeReply(self.mpd)
        ripper.net.open_site = flaky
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
        self.addCleanup(setattr, ripper.net, "open_site", real_open_site)
        def gone(req, timeout, *a, **kw):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 404, "gone", {}, io.BytesIO(b""))
        ripper.net.open_site = gone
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


class TvnzKidPsshTests(unittest.TestCase):
    """TVNZ+'s manifests since late 2026 carry no DRM init data at all - just
    cenc:default_KID key ids (observed live: 27 KB MPD, four ContentProtection
    elements, zero pssh). The Widevine pssh box is then built from those key ids."""

    def test_the_box_is_built_from_the_key_ids(self):
        import base64
        import struct

        kids = [bytes.fromhex("b5f357ba36cd5d5dbbc1883140fd46a1"),
                bytes.fromhex("cc5d6406094d53fbbdf69b65bb76b5d7")]
        data = b"".join(b"\x12\x10" + k for k in kids)
        body = b"\x00\x00\x00\x00" + bytes.fromhex("edef8ba979d64acea3c827dcd51d21ed") \
            + struct.pack(">I", len(data)) + data
        want = base64.b64encode(struct.pack(">I", 8 + len(body)) + b"pssh" + body).decode()
        mpd = ('<MPD><Period>'
               '<AdaptationSet mimeType="video/mp4">'
               '<ContentProtection cenc:default_KID="B5F357BA-36CD-5D5D-BBC1-883140FD46A1"'
               ' schemeIdUri="urn:mpeg:dash:mp4protection:2011" value="cenc"/>'
               '<Representation id="1" height="1080" bandwidth="1"></Representation>'
               '</AdaptationSet>'
               '<AdaptationSet mimeType="audio/mp4">'
               '<ContentProtection cenc:default_KID="CC5D6406-094D-53FB-BDF6-9B65BB76B5D7"'
               ' schemeIdUri="urn:mpeg:dash:mp4protection:2011" value="cenc"/>'
               '<Representation id="2" bandwidth="96000"></Representation>'
               '</AdaptationSet></Period></MPD>')
        pssh, heights, text = rr.mpd_pssh_and_heights("https://x.mpd", None, mpd)
        self.assertEqual(pssh, want)
        self.assertEqual(heights, [1080])
        self.assertTrue(text.startswith("<MPD>"))

    def test_a_repeated_key_id_is_only_asked_for_once(self):
        import base64
        import struct

        kid = bytes.fromhex("b5f357ba36cd5d5dbbc1883140fd46a1")
        data = b"\x12\x10" + kid
        body = b"\x00\x00\x00\x00" + bytes.fromhex("edef8ba979d64acea3c827dcd51d21ed") \
            + struct.pack(">I", len(data)) + data
        want = base64.b64encode(struct.pack(">I", 8 + len(body)) + b"pssh" + body).decode()
        mpd = ('<MPD><Period>'
               '<ContentProtection cenc:default_KID="b5f357ba-36cd-5d5d-bbc1-883140fd46a1"'
               ' schemeIdUri="urn:mpeg:dash:mp4protection:2011" value="cenc"/>'
               '<ContentProtection cenc:default_KID="B5F357BA-36CD-5D5D-BBC1-883140FD46A1"'
               ' schemeIdUri="urn:mpeg:dash:mp4protection:2011" value="cenc"/>'
               '<Representation id="1" height="720" bandwidth="1"></Representation>'
               '</Period></MPD>')
        pssh, _heights, _text = rr.mpd_pssh_and_heights("https://x.mpd", None, mpd)
        self.assertEqual(pssh, want)

    def test_no_init_data_and_no_key_ids_still_returns_none(self):
        pssh, heights, text = rr.mpd_pssh_and_heights(
            "https://x.mpd", None,
            '<MPD><Period><Representation id="1" height="720"/></Period></MPD>')
        self.assertIsNone(pssh)
        self.assertEqual(heights, [720])


class TvnzPostRetryTests(unittest.TestCase):
    """The NZ tunnel hangs up mid-call now and then (observed live: SSL EOF on
    roughly a third of the calls through the connection); TVNZ+'s own POST
    transport retries those, but an HTTP status answers once and for all."""

    def setUp(self):
        real_sleep = rr.time.sleep
        self.addCleanup(setattr, rr.time, "sleep", real_sleep)
        rr.time.sleep = lambda s: None

    def test_a_dropped_connection_is_retried(self):
        import urllib.error
        calls = []
        real_open_site = ripper.net.open_site
        self.addCleanup(setattr, ripper.net, "open_site", real_open_site)

        class FakeReply:
            def read(self):
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def flaky(req, timeout, *a, **kw):
            calls.append(1)
            if len(calls) < 3:
                raise urllib.error.URLError("ssl: unexpected eof")
            return FakeReply()

        ripper.net.open_site = flaky
        self.assertEqual(ripper.nz._tvnz_post("https://x", {"a": 1}), {"ok": True})
        self.assertEqual(len(calls), 3)

    def test_an_http_error_answers_once(self):
        import io
        import urllib.error
        calls = []
        real_open_site = ripper.net.open_site
        self.addCleanup(setattr, ripper.net, "open_site", real_open_site)

        def denied(req, timeout, *a, **kw):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 401, "no", {}, io.BytesIO(b""))

        ripper.net.open_site = denied
        with self.assertRaises(ripper.nz.NZError):
            ripper.nz._tvnz_post("https://x", {"a": 1})
        self.assertEqual(len(calls), 1)


class TrackKeyIdTests(unittest.TestCase):
    """TVNZ+'s 2026 manifests give each stream its own key id, and the tenc kid
    rides a two-byte header; the licence grants every key the challenge asked
    for, so each track must be decrypted with the granted key its box names."""

    def test_tvnz_video_gets_its_own_key_not_the_first(self):
        granted = ["b5f357ba36cd5d5dbbc1883140fd46a1",
                   "cc5d6406094d53fbbdf69b65bb76b5d7",
                   "e29d67dcd115546da59ec32f0523e008"]
        got = rr._track_key_id("0108cc5d6406094d53fbbdf69b65bb76", granted,
                               bytes.fromhex(granted[0]))
        self.assertEqual(got, bytes.fromhex("cc5d6406094d53fbbdf69b65bb76b5d7"))

    def test_the_audio_still_gets_the_first_granted_key(self):
        granted = ["b5f357ba36cd5d5dbbc1883140fd46a1",
                   "cc5d6406094d53fbbdf69b65bb76b5d7"]
        got = rr._track_key_id("0108b5f357ba36cd5d5dbbc1883140fd", granted, None)
        self.assertEqual(got, bytes.fromhex("b5f357ba36cd5d5dbbc1883140fd46a1"))

    def test_the_7plus_shifted_kid_still_matches(self):
        got = rr._track_key_id("0108ed59b55e63254b7e946d55854712",
                               ["ed59b55e63254b7e946d558547121c66"], None)
        self.assertEqual(got, bytes.fromhex("ed59b55e63254b7e946d558547121c66"))

    def test_no_match_and_no_id_fall_back(self):
        granted = ["f" * 32]
        self.assertIsNone(rr._track_key_id("0108cc5d6406094d53fbbdf69b65bb76", granted, None))
        self.assertIsNone(rr._track_key_id(None, granted, None))


class PsshKidsTests(unittest.TestCase):
    """The pssh box the route feeds the CDM carries every key id it asks for;
    reading them back out covers for the CDM's keys-change list only reading
    its first entry cleanly."""

    def test_the_synthesized_box_lists_its_kids_in_order(self):
        import struct
        kids = ["b5f357ba36cd5d5dbbc1883140fd46a1",
                "cc5d6406094d53fbbdf69b65bb76b5d7",
                "e29d67dcd115546da59ec32f0523e008"]
        data = b"".join(b"\x12\x10" + bytes.fromhex(k) for k in kids)
        body = b"\x00\x00\x00\x00" + bytes.fromhex("edef8ba979d64acea3c827dcd51d21ed") \
            + struct.pack(">I", len(data)) + data
        box = struct.pack(">I", 8 + len(body)) + b"pssh" + body
        self.assertEqual(rr._pssh_kids(box), kids)

    def test_garbage_returns_no_kids(self):
        self.assertEqual(rr._pssh_kids(b""), [])
        self.assertEqual(rr._pssh_kids(b"junkjunk"), [])
        self.assertEqual(rr._pssh_kids(b"\x00\x00\x00\x20pssh\x00\x00\x00"), [])


class MainVideoTrackTests(unittest.TestCase):
    """TVNZ+ splits its ladder across two 'main' video sets - the SD rungs and
    the HD ones - and the HD set is the one that downloads."""

    def test_the_hd_set_wins_over_the_sd_set(self):
        sd = {"reps": [("video=350000", 234, 350000), ("video=1800000", 576, 1800000)]}
        hd = {"reps": [("video=2400000", 720, 2400000), ("video=4000000", 1080, 4000000)]}
        self.assertIs(rr._main_video_track([sd, hd]), hd)

    def test_a_single_set_is_unchanged(self):
        only = {"reps": [("v", 720, 1)]}
        self.assertIs(rr._main_video_track([only]), only)

    def test_an_equal_top_keeps_the_first_set(self):
        a = {"reps": [("v", 1080, 1)]}
        b = {"reps": [("v", 1080, 2)]}
        self.assertIs(rr._main_video_track([a, b]), a)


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
        self.addCleanup(setattr, ripper.net, "open_site", real_open_site)
        ripper.net.open_site = opener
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


class NzProtPsshTests(unittest.TestCase):
    """A tunnel burst that outlasts the manifest fetch also outlives the play
    data (TVNZ+'s contentUrl ages), so the route waits, re-reads the episode
    for a fresh address and reads its manifest again - instead of failing the
    whole item on one unlucky window (pass-5, twice live)."""

    def setUp(self):
        self.real_read = rr.mpd_pssh_and_heights
        self.addCleanup(setattr, rr, "mpd_pssh_and_heights", self.real_read)

    def prot(self, tag):
        return {"source": {"src": "https://vod-origin-cdn.cms-api.tvnz.co.nz/%s.mpd" % tag,
                           "key_systems": {"com.widevine.alpha": {"license_url": "https://l"}}}}

    def test_a_burst_that_outlasts_the_fetch_rereads_the_episode(self):
        reads, resolves, sleeps = [], [], []
        fresh = self.prot("fresh")
        def fake_read(src, page_url, mpd_text):
            reads.append(src)
            if len(reads) < 2:
                return None, [], ""
            return "PSSHBOX", [1080], "<MPD/>"
        rr.mpd_pssh_and_heights = fake_read
        got = rr.nz_prot_pssh(self.prot("old"), "https://www.tvnz.co.nz/player/tvepisode/x",
                              lambda: (resolves.append(1), fresh)[1],
                              sleep=sleeps.append)
        self.assertEqual(got, ("PSSHBOX", [1080], "<MPD/>", fresh))
        self.assertEqual([s.rsplit("/", 1)[1] for s in reads], ["old.mpd", "fresh.mpd"])
        self.assertEqual(len(resolves), 1)
        self.assertEqual(sleeps, [30])

    def test_genuine_no_init_data_is_not_retried(self):
        reads, resolves = [], []
        def fake_read(src, page_url, mpd_text):
            reads.append(src)
            return None, [1080], "<MPD/>"
        rr.mpd_pssh_and_heights = fake_read
        got = rr.nz_prot_pssh(self.prot("old"), "https://www.tvnz.co.nz/player/tvepisode/x",
                              lambda: resolves.append(1), sleep=lambda s: None)
        self.assertEqual(got[:3], (None, [1080], "<MPD/>"))
        self.assertEqual(len(reads), 1)
        self.assertEqual(resolves, [])

    def test_a_dying_connection_keeps_the_episode_it_had(self):
        reads, resolves = [], []
        first = self.prot("old")
        def fake_read(src, page_url, mpd_text):
            reads.append(src)
            return None, [], ""
        rr.mpd_pssh_and_heights = fake_read
        def dead():
            resolves.append(1)
            raise RuntimeError("no connection")
        got = rr.nz_prot_pssh(first, "https://www.tvnz.co.nz/player/tvepisode/x",
                              dead, sleep=lambda s: None)
        self.assertIs(got[3], first)
        self.assertEqual(len(reads), 1)
        self.assertEqual(len(resolves), 1)

    def test_a_stop_flag_cuts_the_wait_short(self):
        reads, resolves, sleeps = [], [], []
        def fake_read(src, page_url, mpd_text):
            reads.append(src)
            return None, [], ""
        rr.mpd_pssh_and_heights = fake_read
        got = rr.nz_prot_pssh(self.prot("old"), "https://www.tvnz.co.nz/player/tvepisode/x",
                              lambda: resolves.append(1), stop=lambda: True, sleep=sleeps.append)
        self.assertIsNone(got[0])
        self.assertEqual(sleeps, [])
        self.assertEqual(resolves, [])

    def test_without_a_resolve_the_read_stays_single(self):
        reads = []
        def fake_read(src, page_url, mpd_text):
            reads.append(src)
            return None, [], ""
        rr.mpd_pssh_and_heights = fake_read
        got = rr.nz_prot_pssh(self.prot("old"), "https://7plus.com.au/show/x",
                              None, sleep=lambda s: None)
        self.assertEqual(got[:3], (None, [], ""))
        self.assertEqual(len(reads), 1)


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


class HostedRetrySpacingTests(unittest.TestCase):
    """The whole-download spins sit 30s apart: squeezing them together just
    spends licences inside the same weather (pass-7 burned attempts 2 and 3,
    plus all three device files, inside one 403 storm)."""

    def test_attempts_wait_thirty_seconds_between_rounds(self):
        sleeps = []
        real_sleep = rr.time.sleep
        self.addCleanup(setattr, rr.time, "sleep", real_sleep)
        rr.time.sleep = sleeps.append
        real_hd = rr.hosted_download
        self.addCleanup(setattr, rr, "hosted_download", real_hd)
        rr.hosted_download = lambda *a, **k: None  # every attempt fails
        got = rr.hosted_download_retry((1, 2), attempts=3)
        self.assertIsNone(got)
        self.assertEqual(sleeps, [30, 30])


class NmProtectedArgsTests(unittest.TestCase):
    """--auto-select takes the best of every type and ignores
    --select-video/--select-audio (proved live against N_m3u8DL-RE 20260628:
    every -sv/-sa form picked 1080p + the Description audio with it set), so
    the device route is steered with drops instead: a quality cap drops the
    taller renditions and the role=description audio - TVNZ+ lists its
    audio-description service before the show's own sound - is dropped by
    role. Drop selectors combine with --auto-select and match nothing on
    manifests without roles, so other sites behave exactly as before."""

    def test_cap_drops_taller_heights_and_the_description_audio(self):
        o = dict(rr.DEFAULTS, frags="32")
        got = rr.nm_protected_args("nm.exe", "https://x/v.mpd", r"\\w", o,
                                   keys_file="k.txt", proxy="http://127.0.0.1:1",
                                   heights=[1080, 720, 576, 432, 360, 234], cap=720,
                                   ff="ffmpeg.exe")
        self.assertEqual(got[got.index("--thread-count") + 1], "32")
        self.assertEqual(got[got.index("--download-retry-count") + 1], "10")
        self.assertEqual(got[got.index("--drop-video") + 1], "res=x(1080):for=all")
        self.assertEqual(got[got.index("--drop-audio") + 1], "role=description:for=all")
        self.assertEqual(got[got.index("--decryption-engine") + 1], "FFMPEG")
        self.assertEqual(got[got.index("--key-text-file") + 1], "k.txt")
        self.assertEqual(got[got.index("--custom-proxy") + 1], "http://127.0.0.1:1")

    def test_best_quality_drops_only_the_description_audio(self):
        got = rr.nm_protected_args("nm.exe", "https://x/v.mpd", "w", dict(rr.DEFAULTS),
                                   heights=[1080, 720])
        self.assertNotIn("--drop-video", got)
        self.assertEqual(got[got.index("--drop-audio") + 1], "role=description:for=all")
        self.assertNotIn("--custom-proxy", got)
        self.assertNotIn("--key-text-file", got)
        self.assertNotIn("--ffmpeg-binary-path", got)
        self.assertEqual(got[got.index("--thread-count") + 1], "4")

    def test_no_heights_still_steers_the_audio(self):
        got = rr.nm_protected_args("nm.exe", "https://x/v.mpd", "w", dict(rr.DEFAULTS))
        self.assertNotIn("--drop-video", got)
        self.assertIn("--drop-audio", got)


class FragThreadsTests(unittest.TestCase):
    """The Fragments option now also sizes the hosted route's fetch pool."""

    def test_frags_option_sizes_the_pool(self):
        self.assertEqual(rr.frag_threads({"frags": "32"}), 32)
        self.assertEqual(rr.frag_threads({"frags": "1"}), 1)

    def test_missing_or_rubbish_values_keep_four(self):
        self.assertEqual(rr.frag_threads({}), 4)
        self.assertEqual(rr.frag_threads({"frags": ""}), 4)
        self.assertEqual(rr.frag_threads({"frags": "many"}), 4)

    def test_pool_does_not_rebind_the_threads_int(self):
        """The fetch pool is built as `pool = [... for _ in range(max(1, threads))]`.
        Building it as `threads = ...` rebinds the int to a list mid-loop, so the
        second track's max(1, threads) compares a list with an int and every
        browser-CDM download died the moment its video track finished
        ("'>' not supported between instances of 'list' and 'int'")."""
        src = open(os.path.join(BASE, "royalripper.py"), encoding="utf-8").read()
        self.assertIn("pool = [threading.Thread(target=fetcher, daemon=True)", src)
        self.assertNotIn("threads = [threading.Thread(target=fetcher", src)


class WidevineKeysPatientTests(unittest.TestCase):
    """widevine_keys_patient rides out the licence edge's 502 bursts: the banked
    cache is re-checked every round, the devices are re-swept, and a stop is
    honoured between rounds and inside the waits."""

    def test_returns_on_the_first_grant(self):
        saved = rr.widevine_keys, rr.widevine_keys_cached
        self.addCleanup(setattr, rr, "widevine_keys", saved[0])
        self.addCleanup(setattr, rr, "widevine_keys_cached", saved[1])
        calls = []
        rr.widevine_keys_cached = lambda p, stale_ok=False: None
        rr.widevine_keys = (lambda *a, **k: calls.append(1)
                            or (None if len(calls) < 3 else "kid:key"))
        self.assertEqual(rr.widevine_keys_patient("pssh", "lic", lambda t: None,
                                                  rounds=4, wait=0), "kid:key")
        self.assertEqual(len(calls), 3)

    def test_cache_hit_skips_the_device_sweep(self):
        saved = rr.widevine_keys, rr.widevine_keys_cached
        self.addCleanup(setattr, rr, "widevine_keys", saved[0])
        self.addCleanup(setattr, rr, "widevine_keys_cached", saved[1])
        rr.widevine_keys_cached = lambda p, stale_ok=False: "kid:key"
        def boom(*a, **k):
            raise AssertionError("the device sweep must not run when the cache answers")
        rr.widevine_keys = boom
        self.assertEqual(rr.widevine_keys_patient("pssh", "lic", lambda t: None), "kid:key")

    def test_stop_is_honoured_immediately(self):
        saved = rr.widevine_keys, rr.widevine_keys_cached
        self.addCleanup(setattr, rr, "widevine_keys", saved[0])
        self.addCleanup(setattr, rr, "widevine_keys_cached", saved[1])
        rr.widevine_keys_cached = lambda p, stale_ok=False: None
        rr.widevine_keys = lambda *a, **k: self.fail("no sweep after a stop")
        self.assertIsNone(rr.widevine_keys_patient("pssh", "lic", lambda t: None,
                                                   stop=lambda: True))

    def test_gives_up_after_all_rounds(self):
        saved = rr.widevine_keys, rr.widevine_keys_cached
        self.addCleanup(setattr, rr, "widevine_keys", saved[0])
        self.addCleanup(setattr, rr, "widevine_keys_cached", saved[1])
        calls = []
        rr.widevine_keys_cached = lambda p, stale_ok=False: None
        rr.widevine_keys = lambda *a, **k: calls.append(1) or None
        self.assertIsNone(rr.widevine_keys_patient("pssh", "lic", lambda t: None,
                                                   rounds=3, wait=0))
        self.assertEqual(len(calls), 3)

    def test_last_resort_checks_the_aged_bank_after_the_rounds(self):
        saved = rr.widevine_keys, rr.widevine_keys_cached
        self.addCleanup(setattr, rr, "widevine_keys", saved[0])
        self.addCleanup(setattr, rr, "widevine_keys_cached", saved[1])
        stale_calls = []
        rr.widevine_keys_cached = (lambda p, stale_ok=False:
                                   stale_calls.append(stale_ok) or None)
        rr.widevine_keys = lambda *a, **k: None
        self.assertIsNone(rr.widevine_keys_patient("pssh", "lic", lambda t: None,
                                                   rounds=2, wait=0))
        # every round checks fresh first; only after the last round does the
        # aged bank get consulted
        self.assertEqual(stale_calls, [False, False, True])

    def test_stale_bank_rescues_the_run(self):
        saved = rr.widevine_keys, rr.widevine_keys_cached
        self.addCleanup(setattr, rr, "widevine_keys", saved[0])
        self.addCleanup(setattr, rr, "widevine_keys_cached", saved[1])
        sweeps = []
        rr.widevine_keys_cached = (lambda p, stale_ok=False:
                                   None if not stale_ok else "kid:key")
        rr.widevine_keys = lambda *a, **k: sweeps.append(1) or None
        self.assertEqual(rr.widevine_keys_patient("pssh", "lic", lambda t: None,
                                                  rounds=2, wait=0), "kid:key")
        # the rounds swept the devices (and came up empty); the win came from
        # the aged bank after them
        self.assertEqual(len(sweeps), 2)


class RefreshBankedKeysTests(unittest.TestCase):
    """The daily startup refresh re-asks the licence server for every banked
    stream's remembered request, so a storm later in the day finds a warm cache
    instead of an aged one."""

    @staticmethod
    def _bank(pssh, lic, kid, key, **extra):
        ctx = {"pssh": pssh, "lic": lic}
        ctx.update(extra)
        rr._bank_widevine_keys({kid: key}, ctx)

    def test_regrants_each_remembered_request(self):
        saved = rr.widevine_keys
        self.addCleanup(setattr, rr, "widevine_keys", saved)
        calls = []
        def fake(pssh, lic, log, page_url=None, extra_headers=None):
            calls.append((pssh, lic, page_url, extra_headers))
            return "kid:key"
        rr.widevine_keys = fake
        d = tempfile.mkdtemp()
        try:
            with mock.patch.object(rr, "BASE_DIR", d):
                self._bank("P1", "L1", "aa" * 16, "11" * 16,
                           page="https://x/page", hdrs={"a": "b"})
                self._bank("P2", "L2", "bb" * 16, "22" * 16, page="", hdrs={})
                self.assertEqual(rr.refresh_banked_keys(), 2)
            self.assertEqual(calls, [("P1", "L1", "https://x/page", {"a": "b"}),
                                     ("P2", "L2", None, {})])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_contextless_entries_and_an_empty_bank_cost_nothing(self):
        saved = rr.widevine_keys
        self.addCleanup(setattr, rr, "widevine_keys", saved)
        def boom(*a, **k):
            raise AssertionError("no licence round-trip without a remembered request")
        rr.widevine_keys = boom
        d = tempfile.mkdtemp()
        try:
            with mock.patch.object(rr, "BASE_DIR", d):
                self.assertEqual(rr.refresh_banked_keys(), 0)  # no bank at all
                rr._bank_widevine_keys({"cc" * 16: "33" * 16})  # old format: no context
                self.assertEqual(rr.refresh_banked_keys(), 0)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_a_failing_stream_doesnt_stop_the_rest(self):
        saved = rr.widevine_keys
        self.addCleanup(setattr, rr, "widevine_keys", saved)
        def fake(pssh, lic, log, page_url=None, extra_headers=None):
            return "kid:key" if pssh == "P2" else None
        rr.widevine_keys = fake
        d = tempfile.mkdtemp()
        try:
            with mock.patch.object(rr, "BASE_DIR", d):
                self._bank("P1", "L1", "aa" * 16, "11" * 16)
                self._bank("P2", "L2", "bb" * 16, "22" * 16)
                self.assertEqual(rr.refresh_banked_keys(), 1)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_the_cap_limits_the_licence_cost(self):
        saved = rr.widevine_keys
        self.addCleanup(setattr, rr, "widevine_keys", saved)
        calls = []
        rr.widevine_keys = (lambda pssh, lic, log, page_url=None, extra_headers=None:
                            calls.append(pssh) or "kid:key")
        d = tempfile.mkdtemp()
        try:
            with mock.patch.object(rr, "BASE_DIR", d):
                for i in range(3):
                    self._bank("P%d" % i, "L%d" % i, ("%02x" % i) * 16, "44" * 16)
                self.assertEqual(rr.refresh_banked_keys(max_contexts=2), 2)
            self.assertEqual(calls, ["P0", "P1"])
        finally:
            shutil.rmtree(d, ignore_errors=True)


class ProtectedCdnSpinTests(unittest.TestCase):
    """The protected route's N_m3u8DL-RE leg rides out the CDN's 403 bursts:
    it's the leg holding the keys, and its own 10 retries are spent inside one
    burst (the manifest itself answered 403 ten times, then 200 on the same
    exit minutes later), so the leg re-spins 30s apart instead of costing the
    episode - tmp segments persist, so a mid-download death resumes too."""

    @classmethod
    def setUpClass(cls):
        cls.src = _rr_src()
        start = cls.src.index("captured, not the console window")
        end = cls.src.index("code = run_nm3u8(args", start)
        cls.leg = cls.src[start:end]

    def test_the_leg_spins_on_failure(self):
        self.assertIn("for spin in range(3):", self.leg)
        self.assertIn("code = run_nm3u8_captured(args, nm_log, on_pct, self._set_proc,",
                      self.leg)

    def test_the_cool_down_is_stop_aware(self):
        self.assertIn("for _ in range(30):", self.leg)
        self.assertIn("if self.stop_flag:", self.leg)

    def test_the_wait_is_announced_in_plain_words(self):
        self.assertIn("didn't come back with a finished ", self.leg)
        self.assertIn("file - waiting 30s for the CDN to cool ", self.leg)
        self.assertIn('"(attempt %d of 3)." % (spin + 1)', self.leg)
        self.assertIn("Waiting for the CDN", self.leg)

    def test_a_silent_death_reports_its_exit_code(self):
        self.assertIn("The downloader stopped (exit code %s)", self.leg)

    def test_a_spin_only_ends_on_a_real_file(self):
        self.assertIn('done = any(f.startswith("video")', self.leg)
        self.assertIn("if code == 0 and done:", self.leg)

    def test_a_success_claim_without_a_file_is_named(self):
        self.assertIn("left no finished ", self.src)
        self.assertIn("file in the work dir - treating the attempt as a failure.", self.src)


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


class CleanCdmTempTests(unittest.TestCase):
    """Startup clears rr-cdm-* temp dirs abandoned by mid-CDM hard exits, but
    leaves anything recent (a parallel instance's live CDM storage) alone."""

    def test_old_cdm_temp_dirs_go_fresh_ones_stay(self):
        d = tempfile.mkdtemp()
        try:
            old = os.path.join(d, "rr-cdm-old")
            new = os.path.join(d, "rr-cdm-new")
            other = os.path.join(d, "unrelated")
            for p in (old, new, other):
                os.mkdir(p)
            old_t = time.time() - 7200
            os.utime(old, (old_t, old_t))
            with mock.patch.object(rr, "IS_WIN", True), \
                    mock.patch.object(rr.tempfile, "gettempdir", lambda: d):
                rr.clean_cdm_temp()
            self.assertFalse(os.path.exists(old))
            self.assertTrue(os.path.exists(new))
            self.assertTrue(os.path.exists(other))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_off_windows_is_a_no_op(self):
        with mock.patch.object(rr, "IS_WIN", False):
            rr.clean_cdm_temp()  # must not raise, must not touch anything


class WidevineKeysCacheTests(unittest.TestCase):
    """Granted keys are banked per content key id, so a licence-storm stretch
    can't starve the resumable downloader: any grant covers later downloads."""

    @staticmethod
    def _pssh_b64(kids):
        import base64 as b64
        init = b"".join(
            struct.pack(">I", 32 + 18) + b"pssh" + b"\x00" * 4 + b"\x00" * 16
            + struct.pack(">I", 18) + b"\x12\x10" + bytes.fromhex(kid)
            for kid in kids)
        return b64.b64encode(init).decode()

    def test_banked_keys_come_back_without_a_licence(self):
        d = tempfile.mkdtemp()
        try:
            kid, key = "ab" * 16, "cd" * 16
            with mock.patch.object(rr, "BASE_DIR", d):
                rr._bank_widevine_keys({kid: key})
                block = rr.widevine_keys_cached(self._pssh_b64([kid]))
            self.assertEqual(block, "%s:%s" % (kid, key))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_widevine_keys_uses_the_cache_before_any_device(self):
        d = tempfile.mkdtemp()
        try:
            kid, key = "11" * 16, "22" * 16
            with mock.patch.object(rr, "BASE_DIR", d), \
                    mock.patch.object(rr, "widevine_devices", lambda: []):
                rr._bank_widevine_keys({kid: key})
                # with no device at all the old code returned None; the cache
                # path must answer before the device loop is even reached
                block = rr.widevine_keys(self._pssh_b64([kid]), "https://x/lic", lambda t: None)
            self.assertEqual(block, "%s:%s" % (kid, key))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_expired_entries_dont_count(self):
        d = tempfile.mkdtemp()
        try:
            cache = os.path.join(d, "widevine-keys-cache.json")
            kid, key = "33" * 16, "44" * 16
            with mock.patch.object(rr, "BASE_DIR", d):
                rr._bank_widevine_keys({kid: key})
                rr._save_json(cache, {kid: {"key": key, "t": time.time() - rr.WIDEVINE_KEYS_CACHE_TTL - 10}})
                self.assertIsNone(rr.widevine_keys_cached(self._pssh_b64([kid])))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_stale_ok_lets_aged_entries_answer(self):
        d = tempfile.mkdtemp()
        try:
            cache = os.path.join(d, "widevine-keys-cache.json")
            kid, key = "88" * 16, "99" * 16
            with mock.patch.object(rr, "BASE_DIR", d):
                rr._save_json(cache, {kid: {"key": key, "t": time.time() - rr.WIDEVINE_KEYS_CACHE_TTL - 10}})
                self.assertIsNone(rr.widevine_keys_cached(self._pssh_b64([kid])))
                self.assertEqual(rr.widevine_keys_cached(self._pssh_b64([kid]), stale_ok=True),
                                 "%s:%s" % (kid, key))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_stale_ok_still_refuses_a_missing_kid(self):
        d = tempfile.mkdtemp()
        try:
            with mock.patch.object(rr, "BASE_DIR", d):
                rr._bank_widevine_keys({"55" * 16: "66" * 16})
                # aged-out would pass, but a kid with no entry at all still refuses
                rr._save_json(os.path.join(d, "widevine-keys-cache.json"),
                              {"55" * 16: {"key": "66" * 16, "t": 0}})
                self.assertIsNone(rr.widevine_keys_cached(
                    self._pssh_b64(["55" * 16, "77" * 16]), stale_ok=True))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_a_partly_banked_stream_still_asks_for_a_licence(self):
        d = tempfile.mkdtemp()
        try:
            with mock.patch.object(rr, "BASE_DIR", d):
                rr._bank_widevine_keys({"55" * 16: "66" * 16})
                # the stream asks for two kids, only one is banked
                self.assertIsNone(rr.widevine_keys_cached(self._pssh_b64(["55" * 16, "77" * 16])))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_banking_merges_and_never_loses_old_entries(self):
        d = tempfile.mkdtemp()
        try:
            cache = os.path.join(d, "widevine-keys-cache.json")
            with mock.patch.object(rr, "BASE_DIR", d):
                rr._bank_widevine_keys({"88" * 16: "99" * 16})
                rr._bank_widevine_keys({"aa" * 16: "bb" * 16})
                saved = rr._load_json(cache, {})
            self.assertEqual(sorted(saved), sorted(["88" * 16, "aa" * 16]))
            self.assertEqual(saved["88" * 16]["key"], "99" * 16)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TvnzEdgeTokenRetryTests(unittest.TestCase):
    """The play-ticket fetch used to be a single shot - one tunnel cut skipped
    the whole TVNZ+ recipe (pass-15). It now gets the same 3-try patience as
    every other call in the chain."""

    @staticmethod
    def _ctx(n_failures, calls):
        class R:
            def read(self):
                return b'{"access_token": "tok"}'

        class C:
            def __enter__(self):
                return R()

            def __exit__(self, *a):
                return False

        def open_site(req, timeout=None):
            calls.append(req)
            if len(calls) <= n_failures:
                raise OSError("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred "
                              "in violation of protocol (_ssl.c:1082)")
            return C()

        return open_site

    @staticmethod
    def _patched(calls):
        posts = []

        def tvnz_post(url, body, headers=None):
            posts.append(url)
            if "getEntitlements" in url:
                return {"GetEntitlementsResponseMessage": {"ovatToken": "ovat"}}
            if "register" in url:
                return {"data": {"deviceId": "dev", "secret": "sec"}}
            return {"data": {"contentUrl": "https://x/manifest.mpd",
                             "licenseUrl": "https://x/lic"}}

        return {
            "_tvnz_tokens": lambda: {"accessToken": "at", "contactID": "c"},
            "_tvnz_post": tvnz_post,
            "_tvnz_device_jwt": lambda device_id, secret: "jwt",
            "tvnz_harvest_firefox": lambda log=None: False,
            "tvnz_harvest_chromium": lambda log=None: False,
        }

    def test_one_tunnel_cut_no_longer_skips_the_recipe(self):
        d = tempfile.mkdtemp()
        try:
            calls, posts = [], []
            with mock.patch.object(ripper.net, "open_site", self._ctx(1, calls)), \
                    mock.patch.object(rr, "_tvnz_tokens", self._patched(posts)["_tvnz_tokens"]), \
                    mock.patch.object(rr, "_tvnz_post", self._patched(posts)["_tvnz_post"]), \
                    mock.patch.object(rr, "_tvnz_device_jwt", self._patched(posts)["_tvnz_device_jwt"]), \
                    mock.patch.object(rr, "tvnz_harvest_firefox", self._patched(posts)["tvnz_harvest_firefox"]), \
                    mock.patch.object(rr, "tvnz_harvest_chromium", self._patched(posts)["tvnz_harvest_chromium"]), \
                    mock.patch.object(rr, "TVNZ_DEVICE_FILE", os.path.join(d, "dev.json")):
                play = rr.tvnz_authorize("some-episode")
            self.assertEqual(play.get("edgeToken"), "tok")
            self.assertEqual(len(calls), 2)  # cut once, then through
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_three_cuts_still_raise_the_play_ticket_error(self):
        d = tempfile.mkdtemp()
        try:
            calls, posts = [], []
            with mock.patch.object(ripper.net, "open_site", self._ctx(3, calls)), \
                    mock.patch.object(rr, "_tvnz_tokens", self._patched(posts)["_tvnz_tokens"]), \
                    mock.patch.object(rr, "_tvnz_post", self._patched(posts)["_tvnz_post"]), \
                    mock.patch.object(rr, "_tvnz_device_jwt", self._patched(posts)["_tvnz_device_jwt"]), \
                    mock.patch.object(rr, "tvnz_harvest_firefox", self._patched(posts)["tvnz_harvest_firefox"]), \
                    mock.patch.object(rr, "tvnz_harvest_chromium", self._patched(posts)["tvnz_harvest_chromium"]), \
                    mock.patch.object(rr, "TVNZ_DEVICE_FILE", os.path.join(d, "dev.json")):
                with self.assertRaises(ripper.nz.NZError) as ctx:
                    rr.tvnz_authorize("some-episode")
            self.assertIn("play ticket", str(ctx.exception))
            self.assertEqual(len(calls), 3)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_ssl_eof_counts_as_a_network_hiccup(self):
        text = ("TVNZ+'s play service didn't hand out a play ticket "
                "(<urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred "
                "in violation of protocol (_ssl.c:1082)>)")
        self.assertTrue(ripper.jobs.NET_RETRY_TEXT.search(text))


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
        self.addCleanup(setattr, rr, "_chromium_roots", saved[0])
        self.addCleanup(setattr, rr, "TVNZ_TOKEN_FILE", saved[1])
        self.addCleanup(setattr, rr, "_save_json", saved[2])
        leveldb = os.path.join(root, "Default", "Local Storage", "leveldb")
        os.makedirs(leveldb)
        with open(os.path.join(leveldb, "000003.log"), "wb") as f:
            f.write(self._log_bytes(entries))
        ripper.sites._chromium_roots = lambda: [("edge", root)]
        ripper.nz.TVNZ_TOKEN_FILE = os.path.join(root, "tvnz-signin.json")
        wrote = {}
        rr._save_json = lambda path, data: wrote.setdefault(path, data)
        self.assertTrue(ripper.nz.tvnz_harvest_chromium())
        tokens = wrote[ripper.nz.TVNZ_TOKEN_FILE]
        self.assertEqual(tokens["accessToken"], "AT.SI.GN")
        self.assertEqual(tokens["contactID"], "c-9")
        self.assertEqual(tokens["deviceId"], "dev-9")
        self.assertIn("expiresAt", tokens)

    def test_tvnz_harvest_chromium_says_no_without_a_signin(self):
        saved = (ripper.sites._chromium_roots, ripper.nz.TVNZ_TOKEN_FILE, rr._save_json)
        self.addCleanup(setattr, rr, "_chromium_roots", saved[0])
        self.addCleanup(setattr, rr, "TVNZ_TOKEN_FILE", saved[1])
        self.addCleanup(setattr, rr, "_save_json", saved[2])
        ripper.sites._chromium_roots = lambda: []
        ripper.nz.TVNZ_TOKEN_FILE = "x.json"
        wrote = []
        rr._save_json = lambda path, data: wrote.append(path)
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
        self.addCleanup(setattr, rr, "chromium_profiles", saved[0])
        self.addCleanup(setattr, rr, "chromium_cookie_names", saved[1])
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
        self.addCleanup(setattr, rr, "firefox_state", saved[0])
        self.addCleanup(setattr, rr, "chromium_signin", saved[1])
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
        self.assertIn(rr.DEFAULTS["signin_browser"], ripper.sites.SIGNIN_BROWSER_CHOICES)

    def test_a_preferred_browser_is_asked_first_and_alone_when_it_wins(self):
        saved = (ripper.sites.firefox_state, ripper.sites.chromium_signin)
        self.addCleanup(setattr, rr, "firefox_state", saved[0])
        self.addCleanup(setattr, rr, "chromium_signin", saved[1])
        seen = []
        ripper.sites.firefox_state = lambda domain: seen.append("firefox") or "no"
        ripper.sites.chromium_signin = lambda browser, domain: seen.append(browser) or (
            "ready" if browser == "edge" else "no")
        self.assertEqual(ripper.sites.signin_browser("sbs.com.au", "Edge"), ("edge", "ready"))
        self.assertEqual(seen, ["edge"])

    def test_an_unsigned_preferred_browser_falls_back_to_the_others(self):
        saved = (ripper.sites.firefox_state, ripper.sites.chromium_signin)
        self.addCleanup(setattr, rr, "firefox_state", saved[0])
        self.addCleanup(setattr, rr, "chromium_signin", saved[1])
        seen = []
        ripper.sites.firefox_state = lambda domain: seen.append("firefox") or "ready"
        ripper.sites.chromium_signin = lambda browser, domain: seen.append(browser) or "no"
        self.assertEqual(ripper.sites.signin_browser("sbs.com.au", "Chrome"), ("firefox", "ready"))
        self.assertEqual(seen, ["chrome", "firefox"])

    def test_the_first_browser_state_is_what_none_reports(self):
        saved = (ripper.sites.firefox_state, ripper.sites.chromium_signin)
        self.addCleanup(setattr, rr, "firefox_state", saved[0])
        self.addCleanup(setattr, rr, "chromium_signin", saved[1])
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
        self.assertEqual(rr.friendly_error(self.STORM),
                         "The site's licence server is having a rough patch - wait a few "
                         "minutes, then Retry")

    def test_the_storm_wins_over_the_protected_message(self):
        # order in the table: the storm entry sits above the widevine entry on purpose
        self.assertNotEqual(rr.friendly_error(self.STORM),
                            "This one is protected, so it can't be downloaded")

    def test_protected_without_a_502_still_says_protected(self):
        self.assertEqual(rr.friendly_error(["The stream is protected with Widevine"]),
                         "This one is protected, so it can't be downloaded")
        self.assertEqual(rr.friendly_error(self.STORM[:1]),  # a bare 502 line, no widevine
                         "The site is having a rough patch on its end (bad gateway) - wait "
                         "a few minutes, then Retry")

    def test_other_http_errors_are_unaffected(self):
        self.assertEqual(rr.friendly_error(["ERROR: HTTP Error 404: Not Found"]),
                         "Not found - the episode may have expired or been removed")
        self.assertEqual(rr.friendly_error(["ERROR: HTTP Error 429: Too Many Requests"]),
                         "The site is limiting you - wait a while, then Retry")
        self.assertIsNone(rr.friendly_error(["nothing recognisable here"]))


class AutoRetryTests(unittest.TestCase):
    """A failed download gets one automatic second try about ten minutes later when
    Settings > General says so - site rough patches (a licence server's 502 storm)
    usually pass by then, and nobody has to babysit the Retry button."""

    @staticmethod
    def _app():
        app = SimpleNamespace(
            log=lambda t: None, items={}, running=False,
            q=SimpleNamespace(put=lambda *a: None),
            tree=SimpleNamespace(exists=lambda i: False,
                                 item=lambda *a, **k: None,
                                 set=lambda *a, **k: ""),
            start=lambda: None, _summary=lambda: None)
        app._requeue_row = rr.App._requeue_row.__get__(app)  # the real helper, on the fake
        app.ui = rr.App.ui.__get__(app)
        return app

    def setUp(self):
        self.timers = timers = []
        saved = rr.threading.Timer

        class FakeTimer:
            def __init__(self, wait, fn):
                self.wait, self.fn, self.daemon = wait, fn, False

            def start(self):
                timers.append(self)

        rr.threading.Timer = FakeTimer
        self.addCleanup(setattr, rr.threading, "Timer", saved)

    def test_a_failed_item_is_armed_once(self):
        app, item = self._app(), {"opts": {"autoretry": True}}
        why = rr.App._arm_auto_retry(app, "i1", item, "Network problem")
        self.assertEqual(why, "Network problem - will retry once in about 10 minutes")
        self.assertTrue(item["retried"])
        self.assertEqual([(t.wait, t.daemon) for t in self.timers], [(rr.AUTO_RETRY_WAIT, True)])
        self.assertEqual(rr.App._arm_auto_retry(app, "i1", item, "Still bad"), "Still bad")
        self.assertEqual(len(self.timers), 1)  # armed once, never a chain of retries

    def test_off_by_default_and_never_for_live_recordings(self):
        self.assertIs(rr.DEFAULTS["autoretry"], False)
        app = self._app()
        self.assertEqual(rr.App._arm_auto_retry(app, "i1", {"opts": {}}, "boom"), "boom")
        self.assertEqual(rr.App._arm_auto_retry(app, "i2", {"opts": {"autoretry": True}, "live": True},
                                                "boom"), "boom")
        self.assertEqual(self.timers, [])

    def test_the_timer_posts_its_requeue_for_the_window_thread(self):
        app, posted = self._app(), []
        app.q = SimpleNamespace(put=posted.append)
        rr.App._arm_auto_retry(app, "i1", {"opts": {"autoretry": True}}, "boom")
        self.timers[0].fn()
        self.assertEqual([(m[0], callable(m[1])) for m in posted], [("call", True)])

    def test_the_requeue_only_takes_a_still_failed_item(self):
        app = self._app()
        started, rows = [], []
        app.start = lambda: started.append(1)
        app.tree = SimpleNamespace(exists=lambda i: True,
                                   item=lambda iid, values: rows.append((iid, values)),
                                   set=lambda *a, **k: "yt-dlp")
        item = app.items.setdefault("i1", {"url": "https://example/ep", "title": "Ep 1",
                                           "status": "Failed"})
        rr.App._auto_retry_due(app, "i1")
        self.assertEqual(item["status"], "Queued")
        self.assertEqual(rows, [("i1", ("https://example/ep", "yt-dlp", "Queued (auto-retry)",
                                        "", "", ""))])  # note lives in Status, speed stays blank
        self.assertEqual(started, [1])  # the queue had drained, so a worker starts
        app.running = True
        rr.App._auto_retry_due(app, "i1")  # not Failed any more - untouched
        self.assertEqual(item["status"], "Queued")
        rr.App._auto_retry_due(app, "i9")  # removed from the queue meanwhile
        self.assertEqual(started, [1])

    def test_the_requeue_tags_a_weather_check_and_the_failure_reason(self):
        """The weather-aware gate rides on the auto-retry: the requeue tags the item
        and the arm keeps what the failure said, so the worker can ask the site to
        settle before spending the retry."""
        app = self._app()
        app.tree = SimpleNamespace(exists=lambda i: True, item=lambda *a, **k: None,
                                   set=lambda *a, **k: "")
        item = app.items.setdefault("i1", {"url": "https://www.tvnz.co.nz/tvepisode/x",
                                           "status": "Failed",
                                           "opts": {"autoretry": True}})
        rr.App._arm_auto_retry(app, "i1", item, "The site's licence server is having a rough patch")
        self.assertEqual(item.get("fail_why"), "The site's licence server is having a rough patch")
        self.assertNotIn("weather_check", item)  # the tag waits for the timer, not the arm
        rr.App._auto_retry_due(app, "i1")
        self.assertTrue(item.get("weather_check"))

    def test_the_weather_tag_respects_the_setting(self):
        app = self._app()
        app.tree = SimpleNamespace(exists=lambda i: False, item=lambda *a: None,
                                   set=lambda *a, **k: "")
        item = app.items.setdefault("i1", {"url": "https://example/ep", "status": "Failed",
                                           "opts": {"weatherretry": False}})
        rr.App._auto_retry_due(app, "i1")
        self.assertNotIn("weather_check", item)
        self.assertIs(rr.DEFAULTS["weatherretry"], True)  # on by default: off-users opt out

    def test_a_manual_retry_never_carries_the_weather_tag(self):
        app = self._app()
        item = app.items.setdefault("i1", {"url": "https://example/ep", "status": "Failed",
                                           "opts": {}})
        app._retry_one = rr.App._retry_one.__get__(app)
        app._retry_one("i1")
        self.assertEqual(item["status"], "Queued")  # requeued, and no weather tag was set


class WeatherRetryTests(unittest.TestCase):
    """Weather-aware retries: before a retry is spent, one cheap probe of the
    component that failed answers 'is it calm yet?', and calm means two clean
    probes in a row - one healthy poll can lie (the 12-09 watcher lesson)."""

    def setUp(self):
        self.sleeps = []
        self.addCleanup(setattr, rr.time, "sleep", rr.time.sleep)
        rr.time.sleep = self.sleeps.append
        self.addCleanup(setattr, rr, "WEATHER_STEADY", rr.WEATHER_STEADY)
        rr.WEATHER_STEADY = 0.01  # the nap steps must cost nothing in tests

    def _open(self, code):
        """open_site stand-in that answers with |code| (an HTTPError for 4xx/5xx)."""
        requests = self.requests = []

        class Reply:
            status = code

            def read(self, n=-1):
                return b""

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake(req, timeout, *a, **kw):
            requests.append(req)
            if code >= 400:
                raise urllib.error.HTTPError(req.full_url, code, "err", None, io.BytesIO(b""))
            return Reply()

        return fake

    def _nzd(self, value):
        """Set the NZ connection for a test, restored afterwards."""
        saved = ripper.nz._NZ_PROXY[0]
        self.addCleanup(ripper.nz._NZ_PROXY.__setitem__, 0, saved)
        ripper.nz._NZ_PROXY[0] = value

    def test_the_failure_text_picks_the_probe_target(self):
        self._nzd("socks5://10.2.0.2:1")
        target, kind = ripper.jobs.weather_target("The site's licence server is having a rough patch",
                                         "https://www.tvnz.co.nz/tvepisode/x")
        self.assertEqual((target, kind), (ripper.nz.TVNZ_EV, "licence"))
        target, kind = ripper.jobs.weather_target("The CDN refused the fetch (403)",
                                         "https://www.tvnz.co.nz/tvepisode/x")
        self.assertEqual((target, kind), (ripper.nz.TVNZ_CDN, "cdn"))
        target, kind = ripper.jobs.weather_target("Network problem", "https://www.threenow.co.nz/shows/x")
        self.assertEqual((target, kind), (ripper.nz.THREENOW_API, "site"))
        page = "https://iview.abc.net.au/video/xyz"
        self.assertEqual(ripper.jobs.weather_target("Network problem", page), (page, "site"))

    def test_an_nz_target_without_a_connection_is_unknown(self):
        self._nzd("")
        self.assertEqual(ripper.jobs.weather_target("anything", "https://www.tvnz.co.nz/tvepisode/x"),
                         (None, "unknown"))

    def test_what_counts_as_calm(self):
        saved = ripper.net.open_site
        self.addCleanup(setattr, ripper.net, "open_site", saved)
        for code, kind, calm in ((200, "cdn", True), (404, "cdn", True), (502, "licence", False),
                                 (403, "cdn", False), (403, "licence", True), (500, "site", False)):
            ripper.net.open_site = self._open(code)
            self.assertEqual(ripper.jobs.weather_probe("https://host/x", kind), (calm, "HTTP %d" % code),
                             "code %s as %s" % (code, kind))
            self.assertEqual([r.get_header("Range") for r in self.requests],
                             ["bytes=0-65535"] * (len(self.requests)))  # cheap, ranged probes

    def test_connection_trouble_is_never_calm(self):
        saved = ripper.net.open_site
        self.addCleanup(setattr, ripper.net, "open_site", saved)

        def dead(req, timeout, *a, **kw):
            raise urllib.error.URLError("connection refused")
        ripper.net.open_site = dead
        self.assertFalse(ripper.jobs.weather_probe("https://host/x", "cdn")[0])

    def test_site_calm_reports_the_verdict(self):
        self._nzd("socks5://10.2.0.2:1")
        saved = ripper.net.open_site
        self.addCleanup(setattr, ripper.net, "open_site", saved)
        ripper.net.open_site = self._open(200)
        self.assertEqual(ripper.jobs.site_calm("licence rough patch", "https://www.tvnz.co.nz/e"),
                         ("calm", "HTTP 200"))
        ripper.net.open_site = self._open(503)
        self.assertEqual(ripper.jobs.site_calm("licence rough patch", "https://www.tvnz.co.nz/e"),
                         ("stormy", "HTTP 503"))
        ripper.nz._NZ_PROXY[0] = ""
        self.assertEqual(ripper.jobs.site_calm("anything", "https://www.tvnz.co.nz/e")[0], "unknown")

    def test_calm_needs_two_clean_probes_in_a_row(self):
        answers = [False, True, True]
        seen = []

        def probe(url, kind="site", timeout=20):
            seen.append(url)
            return answers.pop(0), "HTTP 200"
        self.addCleanup(setattr, rr, "weather_probe", ripper.jobs.weather_probe)
        ripper.jobs.weather_probe = probe
        got = ripper.jobs.wait_site_calm("", "https://host/manifest.mpd", probe_url="https://host/manifest.mpd",
                                cap=60)
        self.assertTrue(got)
        self.assertEqual(len(seen), 3)  # stormy, then the two clean probes the streak needs

    def test_one_healthy_poll_between_storms_is_not_calm(self):
        answers = [True, False, True, True]

        def probe(url, kind="site", timeout=20):
            return answers.pop(0), "HTTP 200"
        self.addCleanup(setattr, rr, "weather_probe", ripper.jobs.weather_probe)
        ripper.jobs.weather_probe = probe
        self.assertTrue(ripper.jobs.wait_site_calm("", "u", probe_url="m", cap=120))
        self.assertEqual(answers, [])  # all four probes were spent: the lie reset the streak

    def test_the_wait_is_capped_and_then_goes_anyway(self):
        lines = []
        self.addCleanup(setattr, rr, "weather_probe", ripper.jobs.weather_probe)
        ripper.jobs.weather_probe = lambda *a, **k: (False, "HTTP 503")
        got = ripper.jobs.wait_site_calm("", "u", probe_url="m", cap=0.05, log=lines.append)
        self.assertTrue(got)  # a stuck wait must never replace a download
        self.assertTrue(any("trying anyway" in t for t in lines))

    def test_stop_breaks_the_wait_without_spending_the_retry(self):
        def boom(*a, **k):
            raise AssertionError("no probe should be spent once stopped")
        self.addCleanup(setattr, rr, "weather_probe", ripper.jobs.weather_probe)
        ripper.jobs.weather_probe = boom
        self.assertFalse(ripper.jobs.wait_site_calm("", "u", probe_url="m", stop=lambda: True))

    def test_unknown_does_not_wait(self):
        self._nzd("")  # a TVNZ item with no NZ connection: there is nothing fair to ask
        lines = []
        got = ripper.jobs.wait_site_calm("rough patch", "https://www.tvnz.co.nz/e", log=lines.append,
                                cap=60)
        self.assertTrue(got)
        self.assertEqual(self.sleeps, [])
        self.assertTrue(any("Can't tell" in t for t in lines))

    def test_the_row_says_what_the_wait_is(self):
        statuses = []
        self.addCleanup(setattr, rr, "weather_probe", ripper.jobs.weather_probe)
        ripper.jobs.weather_probe = lambda *a, **k: (False, "HTTP 403")
        ripper.jobs.wait_site_calm("", "u", probe_url="m", status=statuses.append, cap=0.05)
        self.assertTrue(any("Waiting for the site to settle" in s for s in statuses))

    def test_the_hosted_spins_ask_the_manifest_to_settle(self):
        gates, sleeps = [], []
        real_hd, real_gate, real_sleep = rr.hosted_download, ripper.jobs.wait_site_calm, rr.time.sleep
        self.addCleanup(setattr, rr, "hosted_download", real_hd)
        self.addCleanup(setattr, rr, "wait_site_calm", real_gate)
        self.addCleanup(setattr, rr.time, "sleep", real_sleep)
        rr.time.sleep = sleeps.append
        rr.hosted_download = lambda *a, **k: None  # every attempt fails
        ripper.jobs.wait_site_calm = lambda *a, **k: gates.append(a[1])
        args = ("pssh", "lic", "https://manifest/x.mpd", "<MPD/>", "page", "work", 1080)
        rr.hosted_download_retry(args, attempts=3, weather=True)
        self.assertEqual(gates, ["https://manifest/x.mpd", "https://manifest/x.mpd"])
        self.assertEqual(sleeps, [])  # the calm-wait replaces the blind 30s, not adds to it

    def test_without_a_manifest_the_spins_stay_blind(self):
        gates, sleeps = [], []
        real_hd, real_gate, real_sleep = rr.hosted_download, ripper.jobs.wait_site_calm, rr.time.sleep
        self.addCleanup(setattr, rr, "hosted_download", real_hd)
        self.addCleanup(setattr, rr, "wait_site_calm", real_gate)
        self.addCleanup(setattr, rr.time, "sleep", real_sleep)
        rr.time.sleep = sleeps.append
        rr.hosted_download = lambda *a, **k: None
        ripper.jobs.wait_site_calm = lambda *a, **k: gates.append(1)
        rr.hosted_download_retry(("pssh", "lic"), attempts=3, weather=True)  # no manifest in args
        self.assertEqual((gates, sleeps), ([], [30, 30]))

    def test_the_worker_gate_posts_its_row_status(self):
        posted = []

        def fake_gate(why, url, status=None, stop=None, log=None, cap=0, probe_url=None):
            status("Waiting for the site to settle (try 1)")
            return True
        self.addCleanup(setattr, rr, "wait_site_calm", ripper.jobs.wait_site_calm)
        ripper.jobs.wait_site_calm = fake_gate
        app = SimpleNamespace(log=lambda t: None, stop_flag=False,
                              q=SimpleNamespace(put=lambda m: posted.append(m)))
        rr.App._weather_wait(app, "i1", {"url": "https://example/ep", "fail_why": "boom"})
        self.assertEqual(posted[0], ("item", "i1",
                                     {"status": "Waiting for the site to settle (try 1)",
                                      "speed": "", "eta": ""}))

    def test_the_worker_gate_only_runs_for_tagged_items(self):
        """The tag pops off: a plain download never waits, and a restart-saved tag
        still gates just the once."""
        self.assertIn('item.pop("weather_check", None)', _rr_src())


class ReceiptTests(unittest.TestCase):
    """Download receipts: when Settings says so, a finished download leaves a small
    .json in the receipts folder recording what it was and what it survived."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="receipts-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.saved_base, self.saved_tool = rr.BASE_DIR, ripper.tools.tool_version
        self.addCleanup(setattr, rr, "BASE_DIR", self.saved_base)
        self.addCleanup(setattr, ripper.tools, "tool_version", self.saved_tool)
        rr.BASE_DIR = self.tmp
        ripper.tools.tool_version = lambda name: "%s 6.6.6" % name
        self.logs = []
        self.app = SimpleNamespace(log=self.logs.append)

    def _item(self, files=()):
        return {"url": "https://www.tvnz.co.nz/tvepisode/x", "opts": {"quality": "1080p"},
                "files": list(files),
                "journal": {"url": "https://www.tvnz.co.nz/tvepisode/x", "site": "www.tvnz.co.nz",
                            "app": rr.VERSION, "start": 1000.0, "phases": [[1000.5, "Starting"]],
                            "attempts": 2, "retries": 1, "route": "device keys",
                            "licence": "banked keys cache", "quality": "1080p"}}

    def test_the_journal_accumulates_across_attempts(self):
        app = SimpleNamespace()
        item = {"url": "https://example/ep", "opts": {"quality": "720p"}}
        j = rr.App._journal_start(app, item)
        j["phases"].append([1.0, "Downloading"])
        j2 = rr.App._journal_start(app, item)
        self.assertIs(j, j2)  # the same journal, never reset
        self.assertEqual(j2["attempts"], 2)
        self.assertEqual(j2["phases"], [[1.0, "Downloading"]])
        self.assertEqual(j2["quality"], "720p")

    def test_notes_land_and_a_missing_journal_is_quiet(self):
        app = SimpleNamespace()
        item = {"url": "https://example/ep", "opts": {}}
        rr.App._journal_note(app, item, route="browser CDM", licence="")  # no journal: no crash
        self.assertNotIn("journal", item)
        rr.App._journal_start(app, item)
        rr.App._journal_note(app, item, route="browser CDM", licence="", picked="")
        self.assertEqual(item["journal"]["route"], "browser CDM")
        self.assertNotIn("licence", item["journal"])  # a falsy note changes nothing
        self.assertNotIn("picked", item["journal"])

    def test_the_pump_captures_each_phase_once(self):
        app = SimpleNamespace(items={"i1": {"journal": {"phases": []}}})
        phase = rr.App._journal_phase.__get__(app)
        phase("i1", {"status": "Starting", "pct": ""})
        phase("i1", {"status": "Starting", "pct": "1%"})  # the same status again: not twice
        phase("i1", {"status": "Downloading", "pct": "2%"})
        self.assertEqual([p[1] for p in app.items["i1"]["journal"]["phases"]],
                         ["Starting", "Downloading"])
        self.assertIsInstance(app.items["i1"]["journal"]["phases"][0][0], float)
        phase("i9", {"status": "Downloading"})  # removed from the queue meanwhile: quiet
        app.items["i1"]["journal"]["phases"] = [[n, "S%d" % n] for n in range(200)]
        phase("i1", {"status": "Muxing"})
        self.assertLessEqual(len(app.items["i1"]["journal"]["phases"]), 121)

    def test_the_receipt_is_written_with_the_promised_keys(self):
        video = os.path.join(self.tmp, "Episode 1.mp4")
        with open(video, "wb") as f:
            f.write(b"pretend mp4 bytes")
        item = self._item([video])
        rr.App._write_receipt(self.app, item)
        path = os.path.join(self.tmp, "receipts", "Episode 1.receipt.json")
        self.assertTrue(os.path.isfile(path))
        r = json.load(open(path, encoding="utf-8"))
        self.assertEqual(r["url"], item["url"])
        self.assertEqual(r["site"], "www.tvnz.co.nz")
        self.assertEqual(r["app"], rr.VERSION)
        self.assertEqual((r["attempts"], r["retries"]), (2, 1))
        self.assertEqual(r["route"], "device keys")
        self.assertEqual(r["licence"], "banked keys cache")
        self.assertEqual(r["quality"], "1080p")
        self.assertEqual([p[1] for p in r["phases"]], ["Starting"])
        self.assertEqual(r["files"][0]["name"], "Episode 1.mp4")
        self.assertEqual(r["files"][0]["size"], 17)
        self.assertEqual(r["files"][0]["sha256"], hashlib.sha256(b"pretend mp4 bytes").hexdigest())
        self.assertEqual(r["tools"]["yt-dlp"], "yt-dlp 6.6.6")
        self.assertIn("duration_s", r)
        self.assertTrue(any("Wrote the receipt" in t for t in self.logs))

    def test_no_receipt_without_a_journal_or_delivered_files(self):
        rr.App._write_receipt(self.app, {"opts": {}, "files": []})  # receipts off: quiet
        item = self._item([os.path.join(self.tmp, "missing.mp4")])
        rr.App._write_receipt(self.app, item)  # nothing delivered: no receipt either
        self.assertFalse(os.path.isdir(os.path.join(self.tmp, "receipts")))

    def test_a_re_download_overwrites_its_receipt(self):
        video = os.path.join(self.tmp, "Episode 1.mp4")
        with open(video, "wb") as f:
            f.write(b"first")
        rr.App._write_receipt(self.app, self._item([video]))
        with open(video, "wb") as f:
            f.write(b"second download entirely")
        item = self._item([video])
        item["journal"]["attempts"] = 1
        rr.App._write_receipt(self.app, item)
        r = json.load(open(os.path.join(self.tmp, "receipts", "Episode 1.receipt.json"),
                           encoding="utf-8"))
        self.assertEqual((r["attempts"], r["files"][0]["size"]), (1, 24))

    def test_a_receipt_never_raises(self):
        video = os.path.join(self.tmp, "Episode 1.mp4")
        with open(video, "wb") as f:
            f.write(b"x")
        saved = rr._save_json
        self.addCleanup(setattr, rr, "_save_json", saved)

        def broken(*a, **k):
            raise OSError("disk went away")
        rr._save_json = broken
        rr.App._write_receipt(self.app, self._item([video]))  # must not raise
        self.assertTrue(any("couldn't be written" in t for t in self.logs))

    def test_the_checksum_helper_matches_hashlib(self):
        p = os.path.join(self.tmp, "blob.bin")
        data = b"\x00\x01\x02" * 1000
        with open(p, "wb") as f:
            f.write(data)
        self.assertEqual(ripper.jobs._sha256_file(p), hashlib.sha256(data).hexdigest())

    def test_the_worker_starts_and_receipts_only_when_set(self):
        src = _rr_src()
        self.assertIn('if item["opts"].get("receipts"):', src)
        self.assertIn("self._write_receipt(item)", src)
        self.assertIn("self._journal_phase(msg[1], msg[2])", src)


class DecodeVerifyTests(unittest.TestCase):
    """Decode-verify: when Settings says so, a finished download gets a full ffmpeg
    decode before the app says Done - the release ritual, automated. The exit code
    alone lies (a corrupt frame decodes with error concealment and still exits 0),
    so stderr is the verdict; the same pass packet-hashes every stream for the
    site-changed compare."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="decodeverify-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _popen(self, rc=0, err=b"", hashes=("0,v,MD5=" + "a" * 32, "1,a,MD5=" + "b" * 32),
               plan=(0,)):
        """A Popen stand-in: 'ffmpeg' writes the streamhash file and the stderr file,
        then reports its exit code per the plan (None = still running)."""
        calls = []

        class P:
            def __init__(self, a, **kw):
                self.args = a  # subprocess.run reads process.args for its result
                calls.append(a)
                self.plan = list(plan)
                self.returncode = rc
                self.errf = kw.get("stderr")
                self.err = err
                with open(a[-1], "w", encoding="utf-8") as f:
                    if hashes:
                        f.write("\n".join(hashes) + "\n")
                if err and hasattr(self.errf, "write"):  # a real stderr FILE (the decode
                    self.errf.write(err)  # pass); subprocess.run passes PIPE (an int)

            def poll(self):
                if len(self.plan) > 1:
                    return self.plan.pop(0)
                return self.plan[0]

            def communicate(self, input=None, timeout=None):
                # subprocess.run(capture_output=True) over this stub (the ffprobe
                # duration probe when the real bin/ has an ffprobe): no decode pipe,
                # stderr travels as the string the run() result carries
                return "", (self.err.decode("utf-8", "replace") if isinstance(self.err, bytes)
                            else (self.err or ""))

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None
        return P, calls

    def _patch(self, popen=None, run=None, times=None, sleeps=None):
        if popen is not None:
            self.addCleanup(setattr, rr.subprocess, "Popen", rr.subprocess.Popen)
            rr.subprocess.Popen = popen
        if run is not None:
            self.addCleanup(setattr, rr.subprocess, "run", rr.subprocess.run)
            rr.subprocess.run = run
        if times is not None:
            self.addCleanup(setattr, rr.time, "time", rr.time.time)
            rr.time.time = iter(times).__next__
        if sleeps is not None:
            self.addCleanup(setattr, rr.time, "sleep", rr.time.sleep)
            rr.time.sleep = lambda s: None

    def _kill(self):
        killed = []
        self.addCleanup(setattr, rr, "kill_tree", ripper.tools.kill_tree)
        ripper.tools.kill_tree = lambda p: killed.append(p)
        return killed

    def test_a_clean_run_verifies_and_the_command_shape_is_right(self):
        P, calls = self._popen()
        self._patch(popen=P)
        ok, detail, hashes = ripper.jobs.decode_verified(os.path.join(self.tmp, "e.mp4"), ff="ff")
        self.assertTrue(ok)
        self.assertEqual((detail, len(hashes)), ("", 2))
        a = calls[-1]  # the ffmpeg decode call - calls[0] is the ffprobe duration
        self.assertEqual(a[1:6], ["-v", "error", "-nostdin", "-y", "-i"])  # quiet, never eats stdin, overwrites its own temp
        self.assertEqual(a.count("-map"), 2)  # one invocation, two answers
        self.assertIn("-sn", a)  # subs aren't decoded...
        self.assertIn("-dn", a)  # ...and neither is the data stream
        self.assertEqual(a[a.index("-f") + 1], "null")
        self.assertEqual(a[a.index("streamhash") - 1], "-f")  # the packet-hash output
        self.assertTrue(a[-1].endswith(".streamhash"))

    def test_stderr_lines_are_the_verdict_even_when_rc_is_zero(self):
        P, _ = self._popen(rc=0, err=b"[h264] error while decoding MB 1 14, bytestream 59\n")
        self._patch(popen=P)
        ok, detail, _ = ripper.jobs.decode_verified("e.mp4", ff="ff")
        self.assertFalse(ok)  # a corrupt frame conceals itself and still exits 0
        self.assertIn("error while decoding MB", detail)

    def test_a_nonzero_exit_is_not_verified(self):
        P, _ = self._popen(rc=1, err=b"broke")
        self._patch(popen=P)
        ok, detail, _ = ripper.jobs.decode_verified("e.mp4", ff="ff")
        self.assertFalse(ok)
        self.assertEqual(detail, "broke")

    def test_the_timeout_scales_with_the_duration(self):
        """A 45-min file gets ~15 min (60s + duration/3) before the check gives up."""
        good = SimpleNamespace(returncode=0,
                               stdout=json.dumps({"format": {"duration": "2700"}}))
        P, _ = self._popen(plan=(None,))
        killed = self._kill()
        self._patch(popen=P, run=lambda *a, **k: good, times=[0, 959, 960], sleeps=1)
        ok, detail, _ = ripper.jobs.decode_verified("e.mp4", ff="ff", ffprobe="ffprobe")
        self.assertFalse(ok)
        self.assertIn("ran out of time", detail)
        self.assertEqual(len(killed), 1)

    def test_the_floor_is_two_minutes_when_the_duration_is_unknown(self):
        good = SimpleNamespace(returncode=0, stdout="not json")
        P, _ = self._popen(plan=(None,))
        self._kill()
        self._patch(popen=P, run=lambda *a, **k: good, times=[0, 119, 120], sleeps=1)
        ok, detail, _ = ripper.jobs.decode_verified("e.mp4", ff="ff", ffprobe="ffprobe")
        self.assertIn("ran out of time", detail)  # 119s under a 120s floor: still waiting

    def test_stop_breaks_the_check_and_kills_ffmpeg(self):
        P, _ = self._popen(plan=(None,))
        killed = self._kill()
        self._patch(popen=P, sleeps=1)
        ok, detail, _ = ripper.jobs.decode_verified("e.mp4", ff="ff", stop=lambda: True)
        self.assertEqual((ok, detail), (False, "stopped"))
        self.assertEqual(len(killed), 1)

    def test_no_ffmpeg_is_honest(self):
        self.addCleanup(setattr, ripper.tools, "tool_path", ripper.tools.tool_path)
        ripper.tools.tool_path = lambda name: None
        ok, detail, _ = ripper.jobs.decode_verified("e.mp4")
        self.assertFalse(ok)
        self.assertIn("ffmpeg is missing", detail)

    def _app(self):
        posted = []
        app = SimpleNamespace(q=SimpleNamespace(put=lambda m: posted.append(m)),
                              log=lambda t: None, stop_flag=False, _decode_posts=posted)
        app._journal_note = rr.App._journal_note.__get__(app)
        return app

    def test_the_setting_is_off_by_default_and_skips_when_off(self):
        self.assertIs(rr.DEFAULTS["decodeverify"], False)
        app = self._app()
        item = {"opts": {"decodeverify": False}, "files": [os.path.join(self.tmp, "e.mp4")]}
        result, label = rr.App._decode_verify(app, "i1", item, "Done \u2713")
        self.assertEqual((result, label), ("Done", "Done \u2713"))
        self.assertEqual(app._decode_posts, [])  # the row never said Verifying
        self.assertNotIn("decoded", item)

    def test_the_pass_stamps_the_row_the_journal_and_the_item(self):
        self.addCleanup(setattr, rr, "decode_verified", ripper.jobs.decode_verified)
        ripper.jobs.decode_verified = lambda *a, **k: (True, "", ["0,v,MD5=" + "a" * 32, "1,a,MD5=" + "b" * 32])
        app = self._app()
        item = {"opts": {"decodeverify": True}, "files": [os.path.join(self.tmp, "e.mp4")],
                "journal": {"phases": []}}
        result, label = rr.App._decode_verify(app, "i1", item, "Done \u2713")
        self.assertEqual((result, label), ("Done", "Done \u2713 (decode-verified)"))
        self.assertTrue(item["decoded"])
        self.assertTrue(item["journal"].get("verified"))  # the receipt records the verdict
        self.assertEqual(len(item["streamhash"]), 2)  # the site-changed compare's fingerprints
        self.assertEqual([p[2].get("status") for p in app._decode_posts], ["Verifying"])

    def test_a_file_that_wont_decode_fails_late(self):
        self.addCleanup(setattr, rr, "decode_verified", ripper.jobs.decode_verified)
        ripper.jobs.decode_verified = lambda *a, **k: (False, "[h264] error while decoding MB 1 14", [])
        app = self._app()
        logs = []
        app.log = logs.append
        item = {"opts": {"decodeverify": True}, "files": ["D:\\v\\Ep 1.mp4"]}
        result, label = rr.App._decode_verify(app, "i1", item, "Done \u2713")
        self.assertEqual((result, label), ("Failed", "The file doesn't decode cleanly - the download failed late."))
        self.assertTrue(any("error while decoding MB" in t for t in logs))
        self.assertNotIn("decoded", item)

    def test_stop_during_the_check_reports_stopped(self):
        self.addCleanup(setattr, rr, "decode_verified", ripper.jobs.decode_verified)
        ripper.jobs.decode_verified = lambda *a, **k: (False, "stopped", [])
        app = self._app()
        item = {"opts": {"decodeverify": True}, "files": ["e.mp4"]}
        result, label = rr.App._decode_verify(app, "i1", item, "Done \u2713")
        self.assertEqual(result, "Stopped")

    def test_the_history_entry_remembers_the_all_clear(self):
        got = []
        self.addCleanup(setattr, rr, "add_history", rr.add_history)
        rr.add_history = got.append
        video = os.path.join(self.tmp, "Ep 1.mp4")
        open(video, "wb").close()
        app = SimpleNamespace(history=[], _fill_history=lambda: None)

        def run(item):
            rr.App._finished_file(app, "i1", item)
            return got[-1]
        e = run({"url": "https://www.tvnz.co.nz/e", "title": "Ep 1", "files": [video],
                 "decoded": True})
        self.assertIs(e["verified"], True)
        e = run({"url": "https://www.tvnz.co.nz/e", "title": "Ep 1", "files": [video]})
        self.assertNotIn("verified", e)  # plain downloads don't claim it

    def test_the_check_runs_before_the_receipt_and_after_the_subs(self):
        src = _rr_src()
        self.assertLess(src.index("self._decode_verify(iid, item, label)"),
                        src.index("self._write_receipt(item)"))  # the receipt can record the verdict
        self.assertIn('text="Verify a finished download decodes (slower, thorough)"', src)

    def test_a_real_clean_file_verifies_and_a_corrupt_one_does_not(self):
        ffmpeg = ripper.tools.tool_path("ffmpeg")
        if not ffmpeg:
            self.skipTest("no local ffmpeg")
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "ok.mp4")
            r = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                                "-f", "lavfi", "-i", "testsrc=duration=1:size=128x72:rate=10",
                                "-f", "lavfi", "-i", "sine=duration=1", "-c:v", "libx264",
                                "-preset", "ultrafast", "-c:a", "aac", "-shortest", out],
                               capture_output=True)
            if r.returncode != 0:
                self.skipTest("ffmpeg couldn't make a test file")
            ok, detail, hashes = ripper.jobs.decode_verified(out)
            self.assertTrue(ok)
            self.assertEqual(detail, "")
            # the video and the audio, packet-hashed (the file also carries
            # ffmpeg's header lines, so go through the parser, not len())
            oh = ripper.jobs.ohash_from_streamhash(hashes)
            self.assertTrue(oh and "0v=" in oh and "1a=" in oh)
            for pair in oh.split():
                self.assertRegex(pair.split("=", 1)[1], r"^[0-9a-f]{32}$")
            data = bytearray(open(out, "rb").read())
            start = len(data) * 2 // 3
            for off in range(start, len(data) - 4, 512):  # dense rot: one flipped byte can
                data[off] ^= 0xFF  # land in padding a decoder silently conceals
            bad = os.path.join(tmp, "bad.mp4")
            open(bad, "wb").write(bytes(data))
            ok, detail, _ = ripper.jobs.decode_verified(bad)
            self.assertFalse(ok)
            self.assertTrue(detail)


class SiteChangedTests(unittest.TestCase):
    """The site-changed detector: re-queueing an episode the archive already has is a
    deliberate act, so the app downloads it again and compares content - identical
    means yours is kept, changed means it says exactly what changed and asks."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sitechanged-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.outdir = os.path.join(self.tmp, "out")
        self.work = os.path.join(self.outdir, ".work")
        os.makedirs(self.work)
        self.final = os.path.join(self.outdir, "Ep 1.mp4")
        self.new_final = os.path.join(self.work, "Ep 1.mp4")
        with open(self.final, "wb") as f:
            f.write(b"the copy you already had")
        with open(self.new_final, "wb") as f:
            f.write(b"the site's new copy")
        self.info = {"webpage_url": "https://www.threenow.co.nz/e", "id": "123",
                     "extractor_key": "ThreeNow"}

    def _app(self, choice=None, stop=False):
        logs = []
        app = SimpleNamespace(log=logs.append, stop_flag=stop, history=[], _logs=logs)
        app.ui = lambda fn: fn()

        def ask(title, why, old, new, ans, done):
            if choice:
                ans.update(choice=choice)
                done.set()
        app._ask_site_changed = ask
        return app

    def _old_fp(self, **over):
        fp = {"duration": 2702.0, "size": 24, "video": {"codec": "h264", "w": 1920, "h": 1080},
              "audio": {"codec": "aac", "rate": "48000"}}
        fp.update(over)
        return fp

    def _run(self, app, item):
        return rr.App._site_changed_resolve(app, "i1", item, self.info, self.final,
                                            self.new_final, self.work, "TVNZ+")

    def test_the_fingerprint_reads_what_probe_media_gave(self):
        video = os.path.join(self.tmp, "e.mp4")
        with open(video, "wb") as f:
            f.write(b"x" * 1234)
        self.addCleanup(setattr, rr, "probe_media", rr.probe_media)
        rr.probe_media = lambda p: {"format": {"duration": "2691.5"}, "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080},
            {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000"}]}
        fp = ripper.jobs.media_fingerprint(video, ohash="0v=MD5a 1a=MD5b")
        self.assertEqual(fp, {"duration": 2691.5, "size": 1234,
                              "video": {"codec": "h264", "w": 1920, "h": 1080},
                              "audio": {"codec": "aac", "rate": "48000"},
                              "ohash": "0v=MD5a 1a=MD5b"})
        rr.probe_media = lambda p: {}
        self.assertIsNone(ripper.jobs.media_fingerprint(video))  # unreadable: no fingerprint claimed

    def test_the_packet_hash_skips_subtitle_streams(self):
        self.assertEqual(ripper.jobs.ohash_from_streamhash(["0,v,MD5=aaa", "1,a,MD5=bbb", "2,s,MD5=ccc"]),
                         "0v=MD5=aaa 1a=MD5=bbb")  # subs follow the settings, not the site
        self.assertIsNone(ripper.jobs.ohash_from_streamhash(None))
        self.assertIsNone(ripper.jobs.ohash_from_streamhash(["2,s,MD5=ccc"]))

    def test_the_real_ffmpeg_streamhash_parses(self):
        # the file as ffmpeg 63.x actually writes it (2026-12-12 live proof): the
        # hash is bare hex with a size column, and each stream's type rides the
        # #media_type headers - the old "kind column" reading matched nothing
        lines = ["#format: stream checksums", "#version: 2", "#hash: MD5",
                 "#extradata 0,                              44, a086dbcf9e3175406454f77a08925a7a",
                 "#extradata 1,                               5, ff45c3a76898cdd565877d2f8752846e",
                 "#software: Lavf63.21.102", "#tb 0: 1/10240", "#media_type 0: video",
                 "#codec_id 0: h264", "#dimensions 0: 128x72", "#sar 0: 1/1",
                 "#tb 1: 1/44100", "#media_type 1: audio", "#codec_id 1: aac",
                 "#sample_rate 1: 44100", "#channel_layout_name 1: mono",
                 "#stream#, size, hash",
                 "0,        8038, 9cfd37be6b5a5b19b3b8ef85d37fd30e",
                 "1,        8688, 9759819cb445cf3bc4dac99bd13996cd"]
        self.assertEqual(ripper.jobs.ohash_from_streamhash(lines),
                         "0v=9cfd37be6b5a5b19b3b8ef85d37fd30e 1a=9759819cb445cf3bc4dac99bd13996cd")
        # a subtitle stream rides the same file - and stays out of the hash
        lines_sub = lines[:15] + ["#media_type 2: subtitle"] + lines[15:] + ["2,         555, " + "a" * 32]
        self.assertEqual(ripper.jobs.ohash_from_streamhash(lines_sub),
                         "0v=9cfd37be6b5a5b19b3b8ef85d37fd30e 1a=9759819cb445cf3bc4dac99bd13996cd")
        self.assertIsNone(ripper.jobs.ohash_from_streamhash(["#format: stream checksums"]))

    def test_what_counts_as_the_same_download(self):
        old = self._old_fp()
        self.assertTrue(ripper.jobs.fingerprints_match(dict(old), old))
        self.assertFalse(ripper.jobs.fingerprints_match(self._old_fp(size=99), old))
        self.assertFalse(ripper.jobs.fingerprints_match(self._old_fp(duration=1.0), old))
        self.assertFalse(ripper.jobs.fingerprints_match(self._old_fp(video={"codec": "h265"}), old))
        self.assertFalse(ripper.jobs.fingerprints_match(self._old_fp(ohash="x"), dict(old, ohash="y")))
        self.assertTrue(ripper.jobs.fingerprints_match(self._old_fp(ohash="x"), old))  # one side lacks it
        self.assertFalse(ripper.jobs.fingerprints_match(None, old))

    def test_the_diff_speaks_plain_words(self):
        old = self._old_fp()
        self.assertIn("it runs 1:41 now (was 45:02)",
                      ripper.jobs.fingerprint_why(self._old_fp(duration=101.0), old))
        self.assertIn("the picture is 720p h265 now (was 1080p h264)",
                      ripper.jobs.fingerprint_why(self._old_fp(video={"codec": "h265", "w": 1280, "h": 720}), old))
        self.assertIn("the sound changed",
                      ripper.jobs.fingerprint_why(self._old_fp(audio={"codec": "aac", "rate": "44100"}), old))
        self.assertIn("the file size changed (1.0 MB vs 0.0 MB)",
                      ripper.jobs.fingerprint_why(self._old_fp(size=1000000), old))
        self.assertEqual(ripper.jobs.fingerprint_why(self._old_fp(ohash="same-shape-different-bytes-hash"),
                                            dict(old, ohash="old")), "same shape, different bytes")
        self.assertEqual(ripper.jobs.fingerprint_why(None, old), "the streams changed")

    def test_the_stored_fingerprint_comes_from_history(self):
        app = self._app()
        app.history = [{"aid": "other 1", "fingerprint": {"size": 1}},
                       {"aid": "threenow 123", "fingerprint": {"size": 1}},
                       {"aid": "threenow 123", "fingerprint": {"size": 2}}]  # newest wins
        self.assertEqual(ripper.jobs.stored_fingerprint(app.history, {"url": "u"}, "threenow 123"),
                         {"size": 2})
        self.assertIsNone(ripper.jobs.stored_fingerprint(app.history, {"url": "u"}, "10 abc"))

    def test_old_entries_are_read_off_the_file_they_name(self):
        """Entries from before fingerprints existed still compare: the file the history
        entry names is fingerprinted fresh (stream memory for an old library too)."""
        app = self._app()
        app.history = [{"url": "https://www.threenow.co.nz/e", "files": [self.final]}]
        self.addCleanup(setattr, rr, "media_fingerprint", ripper.jobs.media_fingerprint)
        ripper.jobs.media_fingerprint = lambda p, ohash=None: {"size": 24}
        fp = ripper.jobs.stored_fingerprint(app.history, {"url": "https://www.threenow.co.nz/e"}, "aid-x",
                                   log=app._logs.append)
        self.assertEqual(fp, {"size": 24})
        self.assertTrue(any("reading it off the file" in t for t in app._logs))

    def test_the_worker_stamps_the_fingerprint(self):
        video = os.path.join(self.tmp, "e.mp4")
        with open(video, "wb") as f:
            f.write(b"zz")
        self.addCleanup(setattr, rr, "probe_media", rr.probe_media)
        rr.probe_media = lambda p: {"format": {"duration": "60"}, "streams": []}
        app = SimpleNamespace()
        item = {"files": [video]}
        rr.App._fingerprint_item(app, item)
        self.assertEqual(item["fingerprint"]["duration"], 60.0)
        rr.App._fingerprint_item(app, {"files": [os.path.join(self.tmp, "gone.mp4")]})
        rr.App._fingerprint_item(app, {"files": [self.info.get("webpage_url")]})  # not media, not a file
        self.assertEqual(item["fingerprint"]["duration"], 60.0)  # the misses changed nothing

    def test_the_history_entry_carries_the_fingerprint(self):
        got = []
        self.addCleanup(setattr, rr, "add_history", rr.add_history)
        rr.add_history = got.append
        video = os.path.join(self.tmp, "Ep 1.mp4")
        open(video, "wb").close()
        app = SimpleNamespace(history=[], _fill_history=lambda: None)
        item = {"url": "https://www.threenow.co.nz/e", "title": "Ep 1", "files": [video],
                "fingerprint": {"size": 5}, "infos": [self.info]}
        rr.App._finished_file(app, "i1", item)
        self.assertEqual((got[-1]["fingerprint"], got[-1]["aid"]), ({"size": 5}, "threenow 123"))
        rr.App._finished_file(app, "i1", {"url": "u", "title": "t", "files": [video]})
        self.assertNotIn("fingerprint", got[-1])
        self.assertNotIn("aid", got[-1])

    def test_identical_means_yours_is_kept_and_nothing_is_recorded_twice(self):
        app = self._app()
        self.addCleanup(setattr, rr, "media_fingerprint", ripper.jobs.media_fingerprint)
        ripper.jobs.media_fingerprint = lambda p, ohash=None: self._old_fp()
        item = {"site_compare": self._old_fp(), "url": "u", "opts": {}}
        result = self._run(app, item)
        self.assertEqual(result, ("Done", 0, "Done \u2713 - the site's copy is identical; kept the copy you had"))
        self.assertFalse(os.path.exists(self.new_final))  # the site's copy: dropped
        self.assertTrue(os.path.exists(self.final))  # yours: untouched
        self.assertFalse(os.path.isdir(self.work))  # the work dir: tidied
        self.assertEqual(item["infos"][0]["filepath"], self.final)
        self.assertNotIn("files", item)  # no history entry will be added for this

    def test_changed_lets_the_user_choose(self):
        self.addCleanup(setattr, rr, "media_fingerprint", ripper.jobs.media_fingerprint)
        ripper.jobs.media_fingerprint = lambda p, ohash=None: self._old_fp(size=18, duration=101.0)

        app = self._app(choice="both")
        item = {"site_compare": self._old_fp(), "url": "u", "opts": {}}
        tagged = self._run(app, item)
        self.assertEqual(os.path.basename(tagged), "Ep 1 (TVNZ+).mp4")
        self.assertTrue(os.path.isfile(tagged))  # the site's copy, filed beside yours
        self.assertTrue(os.path.isfile(self.final))  # yours, untouched
        self.assertIn("Kept both", app._logs[-1])

        app = self._app(choice="replace")
        item = {"site_compare": self._old_fp(), "url": "u", "opts": {}}
        with open(self.new_final, "wb") as f:
            f.write(b"the site's new copy")  # fresh again: the last choice moved it
        self.assertEqual(self._run(app, item), self.final)
        self.assertTrue(os.path.isfile(os.path.join(self.outdir, ".old", "Ep 1.mp4")))
        with open(self.final, "rb") as f:
            self.assertEqual(f.read(), b"the site's new copy")  # the new copy took its place

        app = self._app(choice="mine")
        item = {"site_compare": self._old_fp(), "url": "u", "opts": {}}
        with open(self.new_final, "wb") as f:
            f.write(b"the site's new copy")  # fresh again: replace moved it
        self.assertEqual(self._run(app, item),
                         ("Done", 0, "Done \u2713 - the site's copy changed; kept yours"))
        self.assertTrue(os.path.isfile(self.final))
        self.assertFalse(os.path.exists(self.new_final))

    def test_the_site_tag_never_overwrites_a_taken_name(self):
        with open(os.path.join(self.outdir, "Ep 1 (TVNZ+).mp4"), "wb") as f:
            f.write(b"taken")
        self.assertEqual(os.path.basename(ripper.jobs.site_tagged_path(self.final, "TVNZ+")),
                         "Ep 1 (TVNZ+ 2).mp4")

    def test_a_stop_while_asking_loses_nothing(self):
        app = self._app(stop=True)  # nobody answers the dialog
        self.addCleanup(setattr, rr, "media_fingerprint", ripper.jobs.media_fingerprint)
        ripper.jobs.media_fingerprint = lambda p, ohash=None: self._old_fp(size=1)
        item = {"site_compare": self._old_fp(), "url": "u", "opts": {}}
        tagged = self._run(app, item)  # the new copy is kept rather than dropped
        self.assertTrue(os.path.isfile(tagged))
        self.assertTrue(os.path.isfile(self.final))

    def test_no_dialog_when_nothing_is_stored_and_the_loop_resets(self):
        self.assertIsNone(ripper.jobs.stored_fingerprint([], {"url": "u"}, "aid-x"))  # first download
        src = _rr_src()
        self.assertIn('item["site_compare"] = None', src)  # a season page loops through here
        self.assertIn("None if st.o.get(\"watch\")", src)  # watch runs keep today's skip
        self.assertIn("new_final = os.path.join(st.work, os.path.basename(st.final))", src)
        self.assertIn('and not item.get("site_compare")', src)  # no duplicate archive line


class AudioDescriptionTests(unittest.TestCase):
    """Audio description as a choice: FIX 7 hard-dropped the description track because
    it once got muxed in by mistake; the preference flips that - when it's on, the
    described track is the one you get."""

    def _args(self, o, cap=1080):
        return rr.nm_protected_args("nm", "https://host/manifest.mpd", os.getcwd(), o,
                                    heights=(720, 1080), cap=cap)

    def test_the_device_route_drops_the_description_track_by_default(self):
        args = self._args({})
        self.assertIn("--drop-audio", args)
        self.assertEqual(args[args.index("--drop-audio") + 1], "role=description:for=all")

    def test_the_drop_shape_survives_the_quality_cap(self):
        args = self._args({"quality": "720p"}, cap=720)
        self.assertEqual(args[args.index("--drop-video") + 1], "res=x(1080):for=all")
        self.assertEqual(args[args.index("--drop-audio") + 1], "role=description:for=all")

    def test_the_preference_leaves_the_description_track_in(self):
        self.assertNotIn("--drop-audio", self._args({"audiodesc": True}))
        self.assertIs(rr.DEFAULTS["audiodesc"], False)  # sighted users keep today's behaviour

    def _tracks(self, desc_first=True):
        main = {"role": "", "reps": [("a1", 0, 128000)]}
        desc = {"role": "description", "reps": [("a2", 0, 64000)]}
        return [desc, main] if desc_first else [main, desc]

    def test_the_hosted_picker_keeps_the_main_sound_by_default(self):
        logs = []
        t = rr.pick_audio_track(self._tracks(), log=logs.append)
        self.assertEqual(t["role"], "")  # the show's own sound, wherever it is listed
        self.assertEqual(logs, [])

    def test_the_preference_picks_the_description_track(self):
        logs = []
        t = rr.pick_audio_track(self._tracks(), prefer_ad=True, log=logs.append)
        self.assertEqual(t["role"], "description")
        self.assertIn("you asked for described audio", logs[0])

    def test_the_preference_falls_back_when_there_is_none(self):
        logs = []
        t = rr.pick_audio_track([{"role": "", "reps": [("a1", 0, 128000)]}],
                                prefer_ad=True, log=logs.append)
        self.assertEqual(t["role"], "")  # the main sound, as promised
        self.assertIn("No audio-description track", logs[0])

    def test_a_description_only_manifest_still_gets_sound(self):
        desc_only = [{"role": "description", "reps": [("a", 0, 1)]}]
        self.assertEqual(rr.pick_audio_track(desc_only)["role"], "description")

    def test_the_preference_is_wired_through(self):
        src = _rr_src()
        self.assertIn('"prefer_ad": bool(st.o.get("audiodesc"))', src)
        self.assertIn('text="Prefer the audio-description track when a show has one"', src)


class AllAudioTests(unittest.TestCase):
    """Keep every audio track the site offers: the preference that rides beside
    the audio-description choice - the show's own sound stays the default track
    and the description services come along behind it, all embedded."""

    def _args(self, o, cap=1080):
        return rr.nm_protected_args("nm", "https://host/manifest.mpd", os.getcwd(), o,
                                    heights=(720, 1080), cap=cap)

    def test_the_device_route_selects_every_audio_track(self):
        args = self._args({"allaudio": True})
        self.assertNotIn("--auto-select", args)  # auto-select ignores the selectors
        self.assertEqual(args[args.index("-sv") + 1], "best")
        self.assertEqual(args[args.index("-sa") + 1], "all")
        self.assertNotIn("--drop-audio", args)  # nothing audio-wise is dropped

    def test_the_device_route_keeps_todays_shape_by_default(self):
        args = self._args({})
        self.assertIn("--auto-select", args)
        self.assertNotIn("-sa", args)
        self.assertIs(rr.DEFAULTS["allaudio"], False)

    def _tracks(self):
        main = {"role": "", "reps": [("a1", 0, 128000)]}
        desc = {"role": "description", "reps": [("a2", 0, 64000)]}
        return [desc, main]  # TVNZ+ lists its description service first

    def test_the_hosted_order_is_main_first_then_described(self):
        got = rr.order_audio_tracks(self._tracks(), all_audio=True)
        self.assertEqual([t["role"] for t in got], ["", "description"])

    def test_one_track_when_the_preference_is_off(self):
        got = rr.order_audio_tracks(self._tracks())
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["role"], "")  # the show's own sound, as always

    def test_the_described_preference_still_wins_when_all_audio_is_off(self):
        got = rr.order_audio_tracks(self._tracks(), prefer_ad=True)
        self.assertEqual(got[0]["role"], "description")

    def test_a_manifest_without_roles_still_gets_every_track(self):
        bare = [{"reps": [("a", 0, 1)]}, {"reps": [("b", 0, 2)]}]
        got = rr.order_audio_tracks(bare, all_audio=True)
        self.assertEqual(len(got), 2)

    def test_all_audio_is_wired_through(self):
        src = _rr_src()
        self.assertIn('"all_audio": bool(st.o.get("allaudio"))', src)
        self.assertIn('text="Keep every audio track the site offers (described + main)"', src)


class TrackLanguagesTests(unittest.TestCase):
    """Every track keeps its own real language: the mux tags each audio stream
    from what the source says (English only when nothing says otherwise), the
    hosted merge tags from the manifest's own lang=, and the generic yt-dlp
    route takes every subtitle language - not just English."""

    class _Res:
        def __init__(self, stdout="", returncode=0, stderr=""):
            self.stdout, self.returncode, self.stderr = stdout, returncode, stderr

    def _probe(self, streams):
        return json.dumps({"streams": streams})

    def test_audio_langs_reads_each_streams_language(self):
        fd, path = tempfile.mkstemp(suffix=".mp4")
        os.close(fd)
        real_run, real_tool = rr.subprocess.run, ripper.tools.tool_path
        rr.subprocess.run = lambda *a, **k: self._Res(stdout=self._probe([
            {"codec_type": "video", "tags": {"language": "und"}},
            {"codec_type": "audio", "tags": {"language": "mi"}},
            {"codec_type": "audio", "tags": {}}]))
        ripper.tools.tool_path = lambda name: "ffprobe" if name == "ffprobe" else None
        try:
            self.assertEqual(rr._audio_langs(path), ["mi", ""])
        finally:
            rr.subprocess.run, ripper.tools.tool_path = real_run, real_tool
            os.remove(path)

    def test_audio_langs_stays_silent_without_ffprobe(self):
        real_tool = ripper.tools.tool_path
        ripper.tools.tool_path = lambda name: None
        try:
            self.assertEqual(rr._audio_langs("whatever.mp4"), [])
        finally:
            ripper.tools.tool_path = real_tool

    def test_the_mux_tags_each_audio_stream_with_its_own_language(self):
        d = tempfile.mkdtemp()
        video = os.path.join(d, "video.mp4"); open(video, "wb").close()
        extra = os.path.join(d, "video2.m4a"); open(extra, "wb").close()
        out = os.path.join(d, "final.mp4")
        probes = {video: self._probe([{"codec_type": "audio", "tags": {"language": "mi"}},
                                      {"codec_type": "audio", "tags": {"language": "und"}}]),
                  extra: self._probe([{"codec_type": "audio", "tags": {"language": "en"}}])}
        calls = []
        real_run, real_tool = rr.subprocess.run, ripper.tools.tool_path

        def fake_run(a, **k):
            calls.append(list(a))
            if a[0] == "ffprobe":
                return self._Res(stdout=probes.get(a[-1], "{}"))
            open(a[-1], "wb").close()  # the mux "succeeds"
            return self._Res()

        rr.subprocess.run, ripper.tools.tool_path = fake_run, (
            lambda name: "ffprobe" if name == "ffprobe" else None)
        try:
            ripper.jobs.mux_pack("ffmpeg", [video, extra], [], out, {})
        finally:
            rr.subprocess.run, ripper.tools.tool_path = real_run, real_tool
        mux = calls[-1]
        self.assertEqual(mux[mux.index("-metadata:s:a:0") + 1], "language=mi")
        self.assertEqual(mux[mux.index("-metadata:s:a:1") + 1], "language=eng")  # und falls back
        self.assertEqual(mux[mux.index("-metadata:s:a:2") + 1], "language=en")
        self.assertNotIn("-metadata:s:a", mux)  # the blanket English stamp is gone

    def test_the_mux_stamps_english_when_nothing_can_be_probed(self):
        d = tempfile.mkdtemp()
        video = os.path.join(d, "video.mp4"); open(video, "wb").close()
        out = os.path.join(d, "final.mp4")
        calls = []
        real_run, real_tool = rr.subprocess.run, ripper.tools.tool_path

        def fake_run(a, **k):
            calls.append(list(a))
            open(a[-1], "wb").close()
            return self._Res()

        rr.subprocess.run, ripper.tools.tool_path = fake_run, (lambda name: None)
        try:
            ripper.jobs.mux_pack("ffmpeg", [video], [], out, {})
        finally:
            rr.subprocess.run, ripper.tools.tool_path = real_run, real_tool
        mux = calls[-1]
        i = mux.index("-metadata:s:a")
        self.assertEqual(mux[i + 1], "language=eng")  # the old blanket stamp, kept as fallback

    def test_the_mkvmerge_mux_also_keeps_each_tracks_language(self):
        d = tempfile.mkdtemp()
        media = os.path.join(d, "video.mp4"); open(media, "wb").close()
        out = os.path.join(d, "final.mkv")
        real_run, real_tracks, real_tool = rr.subprocess.run, ripper.jobs._mkv_tracks, ripper.tools.tool_path
        ripper.jobs._mkv_tracks = lambda m, f: [{"id": 0, "type": "video"},
                                       {"id": 1, "type": "audio"},
                                       {"id": 2, "type": "audio"}]
        ripper.tools.tool_path = lambda name: "ffprobe" if name == "ffprobe" else None
        calls = []

        def fake_run(a, **k):
            calls.append(list(a))
            if a[0] == "ffprobe":
                return self._Res(stdout=self._probe([
                    {"codec_type": "audio", "tags": {"language": "mi"}},
                    {"codec_type": "audio"}]))
            open(a[a.index("-o") + 1], "wb").close()  # mkvmerge "succeeds"
            return self._Res()

        rr.subprocess.run = fake_run
        try:
            ripper.jobs.mux_mkvmerge("mkvmerge", [media], [], out, {})
        finally:
            rr.subprocess.run, ripper.jobs._mkv_tracks, ripper.tools.tool_path = real_run, real_tracks, real_tool
        langs = [calls[-1][i + 1] for i, x in enumerate(calls[-1]) if x == "--language"]
        self.assertEqual(langs, ["0:und", "1:mi", "2:en"])

    def test_the_hosted_merge_tags_from_the_manifests_own_language(self):
        self.assertEqual(
            rr._audio_lang_args([{"lang": "mi"}, {"lang": "en-AU"}, {"lang": ""},
                                 {"lang": "und"}, {"role": "description"}]),
            ["-metadata:s:a:0", "language=mi", "-metadata:s:a:1", "language=en"])

    def test_the_generic_route_takes_every_subtitle_language(self):
        args = ripper.jobs.build_args("yt-dlp", "https://www.youtube.com/watch?v=abc",
                             dict(rr.DEFAULTS, subs=True))
        self.assertEqual(args[args.index("--sub-langs") + 1], "all,-live_chat")
        self.assertIn("--embed-subs", args)


class OnlyNewTests(unittest.TestCase):
    """The queue-only-new preference: a show page queues only the episodes the
    history doesn't have, matched loosely enough to survive the ways the same
    episode's address gets written differently."""

    def test_an_address_is_recognised_loosely(self):
        keys = rr._url_keys("HTTPS://WWW.ThreeNow.co.nz/shows/7-days/episode-5/mac_sh_1/mac_x/")
        self.assertEqual(keys, {"threenow.co.nz/shows/7-days/episode-5/mac_sh_1/mac_x",
                                "threenow.co.nz/shows/7-days/mac_sh_1/mac_x"})

    def test_a_youtube_address_keeps_its_video_id(self):
        # the video's id lives in the query, so the bare page address is not a key
        self.assertEqual(rr._url_keys("https://www.youtube.com/watch?v=abc"),
                         {"youtube.com/watch?v=abc"})

    def test_unseen_episodes_skips_what_the_history_has(self):
        had = {"url": "https://www.threenow.co.nz/shows/7-days/episode-5/mac_sh_1/mac_x"}
        fresh = ["https://www.threenow.co.nz/shows/7-days/episode-5/mac_sh_1/mac_x",
                 "https://www.threenow.co.nz/shows/7-days/episode-5/mac_sh_1/mac_x?token=1",
                 "https://www.threenow.co.nz/shows/7-days/episode-6/mac_sh_1/mac_y"]
        kept, skipped = rr.unseen_episodes(fresh, history=[had])
        self.assertEqual(kept, [fresh[2]])
        self.assertEqual(skipped, 2)

    def test_unseen_episodes_reads_the_saved_history(self):
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        os.close(fd)
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"url": "https://www.tvnz.co.nz/shows/x/episodes/s1e1"}) + "\n")
        real = rr.HISTORY_FILE
        rr.HISTORY_FILE = path
        try:
            kept, skipped = rr.unseen_episodes([
                "https://www.tvnz.co.nz/shows/x/episodes/s1e1",
                "https://www.tvnz.co.nz/shows/x/episodes/s1e2"])
        finally:
            rr.HISTORY_FILE = real
            os.remove(path)
        self.assertEqual(kept, ["https://www.tvnz.co.nz/shows/x/episodes/s1e2"])
        self.assertEqual(skipped, 1)

    def test_the_switch_off_leaves_everything(self):
        app = object.__new__(rr.App)
        app.log = lambda t: None
        urls = ["https://a/1", "https://a/2"]
        kept, skipped = app._only_new(urls, {"onlynew": False})
        self.assertEqual((kept, skipped), (urls, 0))


class ThreenowHopTests(unittest.TestCase):
    """ThreeNow's catalogue keeps listing episodes the player has let expire; a
    row whose player copy is gone hops to the nearest episode the player still
    serves - catch-up style, and never one the history already has."""

    @staticmethod
    def _catalog():
        def ep(vid, en, mid, name="Episode %d", avail=None):
            d = {"videoId": vid, "episode": en, "name": name % en}
            if mid is not None:
                d["externalMediaId"] = mid
            if avail:
                d["availableDate"] = avail
            return d
        return {"seasons": [{"seasonNumber": 1, "episodes": [
            ep("v16", 16, "mid16"), ep("v15", 15, "mid15"), ep("v6", 6, "mid6"),
            ep("v5", 5, "mid5"), ep("v4", 4, "mid4"),
            ep("vtr", 99, "midtr", name="Trailer %d"),
            ep("vfut", 17, "midfut", avail="2099-01-01T00:00:00Z")]}]}

    def setUp(self):
        fd, self.hist = tempfile.mkstemp(suffix=".jsonl")
        os.close(fd)
        self._old = (rr.HISTORY_FILE, ripper.nz._threenow_playback)
        rr.HISTORY_FILE = self.hist

    def tearDown(self):
        rr.HISTORY_FILE, ripper.nz._threenow_playback = self._old
        os.remove(self.hist)

    def _alive(self, table):
        """The playback fetcher doubles as the liveness probe: a tabled id plays, the
        rest get the player's 403 (its 'expired' answer)."""
        probed = []

        def fake_pb(mid, _t=table, _p=probed):
            _p.append(mid)
            if _t.get(mid, False):
                return {}
            raise urllib.error.HTTPError("https://edge.api.brightcove.com/x", 403,
                                         "Forbidden", None, None)
        ripper.nz._threenow_playback = fake_pb
        return probed

    def test_the_hop_walks_down_to_the_newest_alive_episode(self):
        probed = self._alive({"mid5": True})
        picked = ripper.nz._threenow_hop(self._catalog(), "v16", "7-days", "1")
        self.assertEqual((picked[2], picked[3], picked[4]), (5, "v5", "mid5"))
        self.assertIn("mid6", probed)      # the ones between were checked...
        self.assertIn("mid15", probed)
        self.assertNotIn("midfut", probed) # ...the dated-ahead one was never tried
        self.assertNotIn("midtr", probed)  # trailers never count

    def test_the_hop_never_picks_what_the_history_already_has(self):
        # the history entry is written exactly as the app queues it - the same
        # canonical address the hop builds for each candidate
        with open(self.hist, "w", encoding="utf-8") as f:
            f.write(json.dumps({"url": "https://www.threenow.co.nz/shows/7-days/"
                                       "episode-5/mac_sh_1/v5"}) + "\n")
        self._alive({"mid5": True})
        with self.assertRaises(ripper.nz.NZError) as ctx:
            ripper.nz._threenow_hop(self._catalog(), "v16", "7-days", "1")
        self.assertIn("already in your history", str(ctx.exception))
        self.assertIn("Episode 5", str(ctx.exception))

    def test_all_dead_says_so_in_plain_words(self):
        self._alive({})
        with self.assertRaises(ripper.nz.NZError) as ctx:
            ripper.nz._threenow_hop(self._catalog(), "v16", "7-days", "1")
        self.assertIn("no longer serves", str(ctx.exception))

    def test_a_resolve_with_a_dead_episode_grabs_the_next_alive_one(self):
        catalog, played = self._catalog(), {}

        def fake_api(url, headers=None, timeout=15):
            if url.endswith("/shows/61183"):
                return catalog
            mid = url.rsplit("/", 1)[-1]
            if mid in ("mid16", "mid15", "mid6"):  # the player let these go
                raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)
            played[mid] = True
            return {"sources": [{"src": MANIFEST, "type": "application/dash+xml",
                                 "key_systems": {"com.widevine.alpha":
                                                 {"license_url": LICENCE}}}],
                    "text_tracks": []}

        real_api, real_site = ripper.sites._api_json, ripper.net.open_site
        ripper.sites._api_json, ripper.net.open_site = fake_api, (lambda *a, **k: (_ for _ in ()).throw(OSError("no")))
        try:
            out = rr.threenow_resolve("https://www.threenow.co.nz/shows/7-days/episode-16/"
                                      "mac_sh_61183/v16", log=lambda t: None)
        finally:
            ripper.sites._api_json, ripper.net.open_site = real_api, real_site
        self.assertIn("[v5]", out["fname"])
        self.assertEqual(out["info"]["episode_number"], 5)
        self.assertTrue(played.get("mid5"))


class ThreeNowHopGateTests(unittest.TestCase):
    """The hop trigger's gate and the hop's own manners: a 403/404 means 'expired -
    hop', anything else (a timeout, the proxy down) means 'the read failed' - the hop
    must not run; and a winner's play data is fetched once, never twice."""

    def _catalog(self):
        return {"name": "7 Days", "seasons": [{"seasonNumber": 19, "episodes": [
            {"videoId": "v%d" % n, "externalMediaId": "mid%d" % n, "name": "Episode %d" % n,
             "episode": n, "showTitle": "7 Days"} for n in range(1, 20)]}]}

    def _route(self, fake_api):
        real = ripper.sites._api_json
        self.addCleanup(setattr, rr, "_api_json", real)
        ripper.sites._api_json = fake_api

    def test_a_non_4xx_read_failure_does_not_hop(self):
        catalog = self._catalog()
        probed = []

        def fake_api(url, headers=None, timeout=15):
            if url.endswith("/shows/61183"):
                return catalog
            probed.append(url.rsplit("/", 1)[-1])
            raise urllib.error.URLError("the connection dropped")
        self._route(fake_api)
        with self.assertRaises(ripper.nz.NZError) as ctx:
            rr.threenow_resolve("https://www.threenow.co.nz/shows/7-days/episode-16/"
                                "mac_sh_61183/v16", log=lambda t: None)
        self.assertIn("Couldn't read ThreeNow's play data", str(ctx.exception))
        self.assertEqual(probed, ["mid16"])  # not one neighbour was probed

    def test_a_hop_with_a_dead_connection_says_so_in_plain_words(self):
        catalog = self._catalog()
        calls = {"n": 0}

        def fake_api(url, headers=None, timeout=15):
            if url.endswith("/shows/61183"):
                return catalog
            calls["n"] += 1
            if calls["n"] == 1:  # the asked episode: a real 403 - the hop fires
                raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)
            raise urllib.error.URLError("the tunnel is down")
        self._route(fake_api)
        with self.assertRaises(ripper.nz.NZError) as ctx:
            rr.threenow_resolve("https://www.threenow.co.nz/shows/7-days/episode-16/"
                                "mac_sh_61183/v16", log=lambda t: None)
        self.assertIn("Couldn't reach ThreeNow", str(ctx.exception))

    def test_the_hop_bounds_every_probe(self):
        catalog = self._catalog()
        probed = []

        def fake_api(url, headers=None, timeout=15):
            if url.endswith("/shows/61183"):
                return catalog
            if not url.rsplit("/", 1)[-1] == "mid16":  # count hop probes only -
                probed.append(1)  # the first fetch is the asked episode itself
            raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)
        self._route(fake_api)
        real_hist = rr.load_history
        self.addCleanup(setattr, rr, "load_history", real_hist)
        rr.load_history = lambda: []  # nothing is "already had"
        with self.assertRaises(ripper.nz.NZError):
            rr.threenow_resolve("https://www.threenow.co.nz/shows/7-days/episode-16/"
                                "mac_sh_61183/v16", log=lambda t: None)
        self.assertEqual(len(probed), 6)  # the limit counts every probe

    def test_the_winner_play_data_is_fetched_once(self):
        # the hop returns the JSON its probe already fetched - the old code threw it
        # away and re-fetched the same document, and a flaky second read wasted the hop
        catalog = self._catalog()
        fetches = {}

        def fake_api(url, headers=None, timeout=15):
            if url.endswith("/shows/61183"):
                return catalog
            mid = url.rsplit("/", 1)[-1]
            fetches[mid] = fetches.get(mid, 0) + 1
            if mid == "mid16":  # the asked episode's copy has expired
                raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)
            return {"sources": [{"src": MANIFEST, "type": "application/dash+xml",
                                 "key_systems": {"com.widevine.alpha":
                                                 {"license_url": LICENCE}}}],
                    "text_tracks": []}
        self._route(fake_api)
        real_open = ripper.net.open_site
        self.addCleanup(setattr, ripper.net, "open_site", real_open)
        ripper.net.open_site = lambda *a, **k: (_ for _ in ()).throw(OSError("no"))
        out = rr.threenow_resolve("https://www.threenow.co.nz/shows/7-days/episode-16/"
                                  "mac_sh_61183/v16", log=lambda t: None)
        self.assertIn("[v15]", out["fname"])
        self.assertEqual(fetches.get("mid15"), 1)  # probed once, reused, never re-fetched


class OnlyNewWiringTests(unittest.TestCase):
    """The queue-only-new preference's wiring: the terminal-episode address fix, and
    the filter present in every show-page/playlist branch that expands episodes."""

    def test_terminal_episode_urls_are_not_collapsed(self):
        # .../episode-N as the LAST segment is a real address: two such episodes must
        # not share a history key (the old regex stripped it, both collapsed to the
        # show URL, and real episodes were skipped as 'already in your history')
        hist = [{"url": "https://example.com/show/episode-1"}]
        kept, skipped = rr.unseen_episodes(["https://example.com/show/episode-2"], hist)
        self.assertEqual(kept, ["https://example.com/show/episode-2"])
        self.assertEqual(skipped, 0)
        # the ThreeNow two-spelling match still works: same episode without its
        # episode-N step is still recognised as had
        hist2 = [{"url": "https://www.threenow.co.nz/shows/s/episode-5/mac_sh_9/mac_55"}]
        kept2, _ = rr.unseen_episodes(
            ["https://www.threenow.co.nz/shows/s/mac_sh_9/mac_55"], hist2)
        self.assertEqual(kept2, [])

    def test_every_show_page_branch_filters_new_only(self):
        src = _rr_src()
        self.assertEqual(src.count("self._only_new("), 4)  # tvnz, threenow, 10 season, playlist


class WeatherWordTests(unittest.TestCase):
    def test_the_three_plain_words(self):
        self.assertEqual(ripper.jobs.weather_word(True, ""), "fine")
        self.assertEqual(ripper.jobs.weather_word(False, "HTTP Error 403: Forbidden"), "rough right now")
        self.assertEqual(ripper.jobs.weather_word(False, "timed out"), "no answer")
        self.assertEqual(ripper.jobs.weather_word(False, ""), "no answer")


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


class SliceResp:
    """A fake ranged response: status, headers, and a body served in reads."""

    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    def read(self, n):
        out, self.body = self.body[:n], self.body[n:]
        return out

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class SliceCrawlTests(unittest.TestCase):
    """The slice crawler: when both downloader routes lost to the site's weather,
    the 256 KiB slice crawl that landed Taskmaster NZ S07E10 runs as a route of
    its own - the keys those routes banked do the decrypt, and the row says
    exactly what is crawling."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="slicecrawl-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.work)

    def _patch(self, name, value):
        mod, _, attr = name.rpartition(".")  # "paths.load_settings" -> patch the owner
        obj = getattr(ripper, mod) if mod else rr
        self.addCleanup(setattr, obj, attr, getattr(obj, attr))
        setattr(obj, attr, value)

    def _keys_file(self, kids):
        p = os.path.join(self.tmp, "keys.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({k: {"key": "ab" * 16} for k in kids}, f)
        self._patch("_keys_cache_file", lambda: p)

    def _ffmpeg(self):
        """A fake decrypt: writes the merged file, remembers the argument list."""
        self._patch("tools.tool_path", lambda name: "ffmpeg.exe" if name == "ffmpeg" else None)
        runs = []

        def run(args, **kw):
            runs.append(args)
            with open(args[-1], "wb") as f:
                f.write(b"merged-video-bytes" * 256)  # over the 4 KB floor
            return SimpleNamespace(returncode=0, stderr="")
        self._patch("subprocess", SimpleNamespace(run=run))
        return runs

    def _server(self, seg=b"x" * 300, init=None, cut=0, ignore_range=False):
        """A fake CDN: init URLs serve the encrypted init, every other URL serves
        |seg| in 206 slices. |cut|: the first slice of each segment stops early,
        the way the tunnel's cuts did, so the open-ended confirm has to finish it.
        |ignore_range|: the server answers 200 with the whole body, the way a
        cache-fronted CDN does when it pretends there was no Range header."""
        inits = _mk_init() if init is None else init
        served = []

        def site(req, timeout=None, *a, **kw):
            url = req.full_url
            rng = req.headers.get("Range") or ""
            body = inits if "init.m4f" in url else seg
            served.append((url, rng))
            if ignore_range or not rng.startswith("bytes="):
                return SliceResp(200, {}, body)
            a = int(rng[6:].split("-")[0])
            if a >= len(body):
                raise urllib.error.HTTPError(url, 416, "past the end", {},
                                             io.BytesIO(b""))
            piece = body[a:a + ripper.jobs.CRAWL_CHUNK]
            if cut and a == 0 and len(piece) > cut:
                piece = piece[:cut]  # the cut lands mid-slice
            return SliceResp(206, {"Content-Range": "bytes %d-%d/%d"
                                   % (a, a + len(piece) - 1, len(body))}, piece)
        site.served = served
        self._patch("net.open_site", site)
        self._patch("_segment_retry_wait", lambda e: 0)
        return site

    def test_a_small_segment_lands_in_one_slice(self):
        site = self._server(seg=b"0123456789")
        dst = os.path.join(self.tmp, "seg.m4s")
        self.assertTrue(ripper.jobs._fetch_slice("https://cdn/v/seg1.m4f", "https://cdn/", dst))
        with open(dst, "rb") as f:
            self.assertEqual(f.read(), b"0123456789")
        self.assertFalse(os.path.exists(dst + ".part"))  # the scratch is spent
        self.assertEqual([r for _u, r in site.served], ["bytes=0-%d" % (ripper.jobs.CRAWL_CHUNK - 1)])

    def test_a_cut_mid_slice_is_banked_and_confirmed(self):
        """The proof the whole feature rides on: a long transfer cut banks what it
        delivered, an open-ended confirm finishes the rest, and a 416 says the
        part already holds the whole segment."""
        seg = b"y" * 300
        site = self._server(seg=seg, cut=100)
        dst = os.path.join(self.tmp, "seg.m4s")
        self.assertTrue(ripper.jobs._fetch_slice("https://cdn/v/seg2.m4f", "https://cdn/", dst))
        with open(dst, "rb") as f:
            self.assertEqual(f.read(), seg)
        self.assertEqual([r for _u, r in site.served],
                         ["bytes=0-%d" % (ripper.jobs.CRAWL_CHUNK - 1),  # the cut
                          "bytes=100-",  # the open-ended confirm
                          "bytes=300-%d" % (ripper.jobs.CRAWL_CHUNK + 299)])  # 416: all here

    def test_a_part_file_resumes_its_segment(self):
        part = os.path.join(self.tmp, "seg.m4s.part")
        with open(part, "wb") as f:
            f.write(b"head-")
        site = self._server(seg=b"head-and-tail")
        dst = os.path.join(self.tmp, "seg.m4s")
        self.assertTrue(ripper.jobs._fetch_slice("https://cdn/v/seg3.m4f", "https://cdn/", dst))
        with open(dst, "rb") as f:
            self.assertEqual(f.read(), b"head-and-tail")
        self.assertEqual(site.served[0][1], "bytes=5-%d" % (ripper.jobs.CRAWL_CHUNK + 4))

    def test_a_server_that_ignores_the_range_restarts_the_part(self):
        part = os.path.join(self.tmp, "seg.m4s.part")
        with open(part, "wb") as f:
            f.write(b"stale-bytes")
        self._server(seg=b"fresh", ignore_range=True)
        dst = os.path.join(self.tmp, "seg.m4s")
        self.assertTrue(ripper.jobs._fetch_slice("https://cdn/v/seg4.m4f", "https://cdn/", dst))
        with open(dst, "rb") as f:
            self.assertEqual(f.read(), b"fresh")

    def test_a_416_on_a_fresh_part_still_finishes(self):
        """A 416 with nothing banked: the resource is empty - an empty segment file
        keeps the concat honest rather than failing the crawl."""
        self._server(seg=b"")
        dst = os.path.join(self.tmp, "seg.m4s")
        self.assertTrue(ripper.jobs._fetch_slice("https://cdn/v/seg5.m4f", "https://cdn/", dst))
        self.assertTrue(os.path.isfile(dst))

    def test_a_stop_between_slices_stops(self):
        self._server(seg=b"z" * 300, cut=100)
        dst = os.path.join(self.tmp, "seg.m4s")
        self.assertFalse(ripper.jobs._fetch_slice("https://cdn/v/seg6.m4f", "https://cdn/", dst,
                                         should_stop=lambda: True))
        self.assertFalse(os.path.exists(dst))  # the part waits for the next run

    def test_the_crawl_lands_the_episode(self):
        site = self._server()
        self._keys_file([KID.hex()])
        runs = self._ffmpeg()
        rows, logs = [], []
        got = ripper.jobs._slice_crawl(MPD_URL, MPD, "https://www.tvnz.co.nz/show", self.work,
                              log=logs.append, status=lambda t, **kw: rows.append((t, kw.get("pct"))))
        merged = os.path.join(self.work, "video.mp4")
        self.assertEqual(got, [merged])
        self.assertTrue(os.path.isfile(merged))
        args = runs[0]
        self.assertEqual(args.count("-decryption_key"), 2)  # one per encrypted input
        self.assertEqual(args[args.index("-decryption_key") + 1], "ab" * 16)
        self.assertIn("Both downloaders lost to the site's weather - trying the "
                      "slow steady way.", logs)
        self.assertIn("The slice crawler landed it: 30 video and 30 audio segments, "
                      "decrypted with the banked keys.", logs)
        self.assertEqual(rows[0], ("Crawling segments video 0/30", "0.0%"))
        self.assertIn(("Crawling segments video 30/30", "50.0%"), rows)
        self.assertEqual([r for r, _p in rows if r.startswith("Crawling segments audio")][0],
                         "Crawling segments audio 0/30")
        self.assertEqual(rows[-1], ("Crawling segments audio 30/30", "100.0%"))
        self.assertFalse(os.path.isdir(os.path.join(self.work, "crawl")))  # scratch spent
        self.assertGreater(len(site.served), 60)  # every segment was really fetched

    def test_no_banked_keys_skips_honestly(self):
        self._server()
        self._keys_file([])  # nothing banked: the crawler can't decrypt
        self._ffmpeg()  # tool_path must answer, or the ffmpeg skip fires first
        logs = []
        got = ripper.jobs._slice_crawl(MPD_URL, MPD, "https://www.tvnz.co.nz/show", self.work,
                              log=logs.append)
        self.assertIsNone(got)
        self.assertIn("No keys banked for the slice crawler", "".join(logs))
        self.assertFalse(any("Both downloaders lost" in t for t in logs))

    def test_a_clear_stream_crawls_without_keys(self):
        """A stream with no tenc box (a clear manifest) needs no keys - the crawl
        still runs, the merge just carries no -decryption_key."""
        self._server(init=b"not-an-mp4-init")  # _init_track raises: treated as clear
        self._keys_file([])
        runs = self._ffmpeg()
        got = ripper.jobs._slice_crawl(MPD_URL, MPD, "https://www.tvnz.co.nz/show", self.work,
                              log=lambda t: None)
        self.assertEqual(got, [os.path.join(self.work, "video.mp4")])
        self.assertNotIn("-decryption_key", runs[0])

    def test_a_lost_segment_fails_the_crawl_honestly(self):
        def dying(req, timeout=None, *a, **kw):
            raise urllib.error.URLError("connection reset")
        self._server()
        self._keys_file([KID.hex()])
        self._ffmpeg()
        self._patch("net.open_site", dying)
        logs = []
        got = ripper.jobs._slice_crawl(MPD_URL, MPD, "https://www.tvnz.co.nz/show", self.work,
                              log=logs.append)
        self.assertIsNone(got)
        self.assertIn("couldn't read the video stream's init segment", "".join(logs))

    def test_the_route_is_third_after_both_downloader_routes(self):
        src = _rr_src()
        self.assertIn("got = _slice_crawl(st.protected_src or st.manifest, st.mpd_text, st.url, st.work, best=best", src)
        self.assertIn('self._journal_note(item, route="slice crawler")', src)
        keep = src.index("keeping N_m3u8DL-RE's download")
        crawl = src.index("got = _slice_crawl(")
        refused = src.index('if not st.media:\n            return "Failed", 1')
        self.assertTrue(keep < crawl < refused)  # after the fallback, before the refusal

    def test_the_crawler_needs_the_manifest_address_it_was_handed(self):
        # the live lesson (2026-12-12): a DRM episode's yt-dlp formats carry no
        # manifest_url, and _mpd_tracks refuses to guess where segments hang -
        # the worker must hand it the address the protected flow read
        self.assertIsNone(rr._mpd_tracks(None, MPD))
        self.assertIsNotNone(rr._mpd_tracks(MPD_URL, MPD))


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
        self._patch("paths.stamp_age", lambda path: 100.0)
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


class WatchAirTests(unittest.TestCase):
    """The air-time aware watch list: a ThreeNow show page queued from the watch
    list holds the episodes the catalogue dates after today ('will queue it
    then'), the first check after that date queues them, and everything without
    a date - other sites, manual queues, failed reads - behaves exactly as before."""

    FUTURE, PAST = "2027-01-02", "2026-01-01"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="watchair-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _patch(self, name, value):
        mod, _, attr = name.rpartition(".")  # "paths.load_settings" -> patch the owner
        obj = getattr(ripper, mod) if mod else rr
        self.addCleanup(setattr, obj, attr, getattr(obj, attr))
        setattr(obj, attr, value)

    def _app(self, watch):
        logs = []
        app = SimpleNamespace(watch=watch, ui=lambda f: f(), log=logs.append,
                              _fill_watch=lambda: None)
        app._watch_expect_air = rr.App._watch_expect_air.__get__(app)
        app._watch_hold_unaired = rr.App._watch_hold_unaired.__get__(app)
        return app, logs

    @staticmethod
    def _eps():
        return [("S01E01 - Old", "https://www.threenow.co.nz/shows/the-blame/mac_sh_179659/mac_222", "1", "1"),
                ("S01E02 - New", "https://www.threenow.co.nz/shows/the-blame/mac_sh_179659/mac_111", "1", "2")]

    def test_air_dates_read_the_catalogue(self):
        def fake_api(url, headers=None, timeout=15):
            return {"seasons": [{"episodes": [
                {"videoId": "v1", "availableDate": "2026-12-20T20:59:00+13:00",
                 "airedDate": "2026-12-19T00:00:00Z"},  # availableDate is the say-so
                {"videoId": "v2", "airedDate": "2026-12-05T20:00:00+13:00"},
                {"videoId": "v3", "availableDate": "not-a-date"},
                {"videoId": "v4"}, {}]}]}
        self._patch("sites._api_json", fake_api)
        self.assertEqual(ripper.nz.threenow_air_dates("179659"),
                         {"v1": "2026-12-20", "v2": "2026-12-05"})

        def dead(url, headers=None, timeout=15):
            raise urllib.error.URLError("no connection")
        self._patch("sites._api_json", dead)
        self.assertEqual(ripper.nz.threenow_air_dates("179659"), {})  # failed read: yesterday's behavior

    def test_dates_and_notes_read_plainly(self):
        self.assertEqual(ripper.nz._air_day("2026-12-20T20:59:00+13:00"), "2026-12-20")
        self.assertEqual(ripper.nz._air_day("2026-13-99T00:00:00Z"), "")  # a date that isn't one
        self.assertEqual(ripper.nz._air_day(None), "")
        self.assertEqual(ripper.nz._pretty_day("2027-01-02"),
                         time.strftime("%a %d %b", time.strptime("2027-01-02", "%Y-%m-%d")))
        self.assertEqual(ripper.nz._pretty_day("soon"), "soon")
        one = ripper.nz.expect_air_note([{"label": "S02E03 - X", "date": self.FUTURE}])
        self.assertEqual(one, "S02E03 - X airs %s - will queue it then." % ripper.nz._pretty_day(self.FUTURE))
        many = ripper.nz.expect_air_note([{"label": "A", "date": self.FUTURE},
                                   {"label": "B", "date": "2027-02-02"}])
        self.assertEqual(many, "2 new episodes air from %s - will queue them then."
                         % ripper.nz._pretty_day(self.FUTURE))

    def test_hold_future_episodes_keeps_the_order_and_the_undated(self):
        eps = self._eps()
        keep, held = ripper.nz.hold_future_episodes(eps, {"mac_111": self.FUTURE}, "2026-12-12")
        self.assertEqual(keep, [eps[0]])
        self.assertEqual(held, [{"label": "S01E02 - New",
                                 "ep": "https://www.threenow.co.nz/shows/the-blame/mac_sh_179659/mac_111",
                                 "date": self.FUTURE}])
        keep, held = ripper.nz.hold_future_episodes(eps, {"mac_111": self.PAST}, "2026-12-12")
        self.assertEqual(keep, eps)  # past-dated and undated queue on as always
        self.assertEqual(held, [])
        keep, held = ripper.nz.hold_future_episodes(eps, {}, "2026-12-12")
        self.assertEqual(keep, eps)
        self.assertEqual(held, [])

    def _recording_save(self):
        saved = []
        self._patch("save_watch", lambda items: saved.append(json.loads(json.dumps(items))))
        return saved

    def test_a_watch_check_holds_a_future_episode_and_notes_it(self):
        entry = {"url": "https://www.threenow.co.nz/shows/the-blame/mac_sh_179659",
                 "name": "The Blame", "match": "", "last": "never", "got": 0}
        app, logs = self._app([entry])
        self._patch("nz.threenow_air_dates", lambda sid, log=None: {"mac_111": self.FUTURE})
        saved = self._recording_save()
        keep, note = app._watch_hold_unaired({"watch": "The Blame"}, "179659", self._eps())
        self.assertEqual(keep, [self._eps()[0]])  # the aired one queues now
        self.assertEqual(note, "S01E02 - New airs %s - will queue it then." % ripper.nz._pretty_day(self.FUTURE))
        self.assertIn("Watch list: %s" % note, logs)
        self.assertEqual(entry["expect_air"],
                         {"ep": "https://www.threenow.co.nz/shows/the-blame/mac_sh_179659/mac_111",
                          "date": self.FUTURE, "label": "S01E02 - New"})
        self.assertEqual(saved[-1][0]["expect_air"]["date"], self.FUTURE)  # it survives the save

    def test_the_first_check_after_the_date_queues_it(self):
        entry = {"url": "https://www.threenow.co.nz/shows/the-blame/mac_sh_179659",
                 "name": "The Blame", "match": "", "last": "never", "got": 0,
                 "expect_air": {"ep": "https://www.threenow.co.nz/shows/the-blame/mac_sh_179659/mac_111",
                                "date": self.PAST, "label": "S01E02 - New"}}
        app, logs = self._app([entry])
        self._patch("nz.threenow_air_dates", lambda sid, log=None: {"mac_111": self.PAST})
        self._recording_save()
        keep, note = app._watch_hold_unaired({"watch": "The Blame"}, "179659", self._eps())
        self.assertEqual(keep, self._eps())  # aired: queued like any other episode
        self.assertEqual(note, "")
        self.assertNotIn("expect_air", entry)  # the wait is over, the note is gone

    def test_a_manual_queue_takes_them_all(self):
        entry = {"url": "https://www.threenow.co.nz/shows/the-blame/mac_sh_179659", "name": "The Blame"}
        app, _logs = self._app([entry])
        hits = []
        self._patch("nz.threenow_air_dates", lambda sid, log=None: hits.append(sid) or {"mac_111": self.FUTURE})
        keep, note = app._watch_hold_unaired({}, "179659", self._eps())
        self.assertEqual(keep, self._eps())  # a manual queue downloads the lot, dated or not
        self.assertEqual(note, "")
        self.assertEqual(hits, [])  # it doesn't even ask for the air dates

    def test_no_readable_dates_changes_nothing(self):
        entry = {"url": "https://www.threenow.co.nz/shows/the-blame/mac_sh_179659", "name": "The Blame"}
        app, _logs = self._app([entry])
        self._patch("nz.threenow_air_dates", lambda sid, log=None: {})
        self._recording_save()
        keep, note = app._watch_hold_unaired({"watch": "The Blame"}, "179659", self._eps())
        self.assertEqual(keep, self._eps())
        self.assertEqual(note, "")
        self.assertNotIn("expect_air", entry)

    def test_old_entries_load_untouched_and_the_new_key_round_trips(self):
        old = [{"url": "https://www.threenow.co.nz/shows/x/mac_sh_1", "name": "X", "last": "2026-01-01 10:00",
                "got": 3}]
        p = os.path.join(self.tmp, "watch.json")
        self._patch("WATCH_FILE", p)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(old, f)
        loaded = rr.load_watch()
        self.assertEqual(loaded, old)  # an entry from before air dates, exactly as it was
        loaded[0]["expect_air"] = {"ep": "mac_1", "date": self.FUTURE, "label": "S02E01 - Y"}
        rr.save_watch(loaded)
        self.assertEqual(rr.load_watch()[0]["expect_air"]["date"], self.FUTURE)

    def test_the_catch_up_check_fires_when_an_air_day_has_arrived(self):
        self.assertTrue(ripper.nz.air_due([{"expect_air": {"date": self.PAST}}], today="2026-12-12"))
        self.assertFalse(ripper.nz.air_due([{"expect_air": {"date": self.FUTURE}}], today="2026-12-12"))
        self.assertFalse(ripper.nz.air_due([{"name": "X"}], today="2026-12-12"))
        self.assertFalse(ripper.nz.air_due([], today="2026-12-12"))
        self.assertFalse(ripper.nz.air_due(None, today="2026-12-12"))
        src = _rr_src()
        self.assertIn("air_due(self.watch) or (self.v[\"watch_daily\"].get()", src)
        self.assertIn("self.watch_check(auto=True)", src)  # the daily engine stays the engine

    def test_the_row_and_the_watch_tab_say_what_they_wait_for(self):
        self.assertTrue(rr.phase_explain("Waiting for the next episode"))
        src = _rr_src()
        self.assertIn("keep, note = self._watch_hold_unaired(o, m.group(2), eps)", src)
        hold_at = src.index("keep, note = self._watch_hold_unaired(")
        only_at = src.index('urls, _skipped = self._only_new([u for _, u, _, _ in keep], o)', hold_at)
        queue_at = src.index("self._queue_after(iid, urls)", only_at)
        three_at = src.index("eps = threenow_show_episodes(m.group(2), m.group(1), self.log)")
        self.assertTrue(three_at < hold_at < only_at < queue_at)  # hold first, then the
        # queue-only-new filter, then queue what's left
        self.assertIn('" - next airs %s" % _pretty_day(ea["date"])', src)  # the watch tab shows the day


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


if __name__ == "__main__":
    unittest.main(verbosity=2)


class RunRecipeCharacterisationTests(unittest.TestCase):
    """Characterisation for App._run_recipe before it is carved into phases
    (step 12 of docs/PROPOSAL-module-split.md): the same fake app must give the
    same results before and after the split. Nothing here is a spec - it pins
    today's behaviour, warts included."""

    DETAILS = {"id": "abc123", "title": "Show S01E01", "extractor_key": "TestSite",
               "webpage_url": "https://example.com/v/abc123"}

    def app(self, tmp, calls, capture, **over):
        o = dict(rr.DEFAULTS, outdir=tmp, subs=False)
        o.update(over)
        details = dict(self.DETAILS)

        def fake_ytdlp(args, iid, oo, title=None):
            calls.append(("ytdlp", args))
            work = os.path.join(oo["outdir"], ripper.jobs.WORK_DIR,
                                ripper.jobs.safe_name(details["id"]))
            os.makedirs(work, exist_ok=True)
            with open(os.path.join(work, "video.mp4"), "wb") as f:
                f.write(b"v" * 64)
            return 0, ""
        app = SimpleNamespace(
            stop_flag=False, history=[], item_lines=[], low_choice=None,
            q=SimpleNamespace(put=lambda *a: calls.append(("q",) + a)),
            log=lambda t: calls.append(("log", t)),
            _capture=capture, _run_ytdlp=fake_ytdlp)
        for name in ("_run_recipe", "_recipe_prepare", "_recipe_run",
                     "_recipe_verify", "_recipe_finish",
                     "_journal_note", "_journal_phase",
                     "_clear_work_video", "_only_new", "_below_minimum",
                     "_site_changed_resolve"):
            setattr(app, name, getattr(rr.App, name).__get__(app, rr.App))
        for target, value in (
                ("recipe_for", lambda url: ("example.com", {"name": "FakeRecipe"})),
                ("tool_path", lambda name: "ffmpeg.exe" if name == "ffmpeg" else None),
                ("video_height", lambda path: 1080),
                ("mux_pack", lambda ff, tracks, subs, out, meta: (
                    calls.append(("mux", [os.path.basename(t) for t in tracks],
                                  list(subs), out, dict(meta))),
                    open(out, "wb").close())[1]),
                ("ARCHIVE_FILE", os.path.join(tmp, "archive.txt"))):
            saved = getattr(rr, target, None)
            setattr(rr, target, value)
            self.addCleanup(setattr, rr, target, saved)
        return app, o

    def run_recipe(self, tmp, o, app):
        item = {"url": "https://example.com/v/abc123", "opts": o}
        got = app._run_recipe("yt-dlp", "i1", item,
                              ("example.com", {"name": "FakeRecipe"}), None)
        return got, item

    def test_a_plain_page_download_finishes_and_publishes(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            out = "Show S01E01 [abc123].mp4\n" + json.dumps(self.DETAILS) + "\n"
            app, o = self.app(tmp, calls, lambda args, cwd=None: (0, out, ""))
            got, item = self.run_recipe(tmp, o, app)
            self.assertEqual(got, ("Done", 0))
            final = os.path.join(tmp, "Show S01E01 [abc123].mp4")
            self.assertTrue(os.path.isfile(final))
            with open(final, "rb") as f:
                self.assertEqual(f.read(), b"")
            self.assertEqual(item["files"], [final])
            self.assertEqual(item["title"], "Show S01E01")
            self.assertEqual([i["filepath"] for i in item["infos"]], [final])
            mux = [c for c in calls if c[0] == "mux"][0]
            self.assertEqual(mux[3], final)  # the mux wrote straight to the final name
            # the work dir is cleaned up afterwards
            self.assertNotIn(ripper.jobs.WORK_DIR, os.listdir(tmp))

    def test_the_recipe_archives_a_finished_download(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            out = "Show S01E01 [abc123].mp4\n" + json.dumps(self.DETAILS) + "\n"
            app, o = self.app(tmp, calls, lambda args, cwd=None: (0, out, ""), archive=True)
            got, item = self.run_recipe(tmp, o, app)
            self.assertEqual(got, ("Done", 0))
            with open(os.path.join(tmp, "archive.txt"), encoding="utf-8") as f:
                self.assertEqual(f.read().splitlines(), ["testsite abc123"])

    def test_an_unreadable_page_raises_the_fallback(self):
        import ripper.sites
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            app, o = self.app(tmp, calls, lambda args, cwd=None: (1, "", "no such page"))
            with self.assertRaises(ripper.sites.RecipeFallback):
                self.run_recipe(tmp, o, app)

    def test_an_archived_episode_skips_before_any_download(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "archive.txt"), "w", encoding="utf-8") as f:
                f.write("testsite abc123\n")
            out = "Show S01E01 [abc123].mp4\n" + json.dumps(self.DETAILS) + "\n"
            app, o = self.app(tmp, calls, lambda args, cwd=None: (0, out, ""), archive=True)
            got, item = self.run_recipe(tmp, o, app)
            self.assertEqual(got, ("Done", 0, "Skipped (archive)"))
            self.assertEqual([i["filepath"] for i in item["infos"]],
                             [os.path.join(tmp, "Show S01E01 [abc123].mp4")])
            self.assertEqual([c[0] for c in calls].count("ytdlp"), 0)

    def test_a_title_that_misses_the_filter_is_skipped(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            out = "Show S01E01 [abc123].mp4\n" + json.dumps(self.DETAILS) + "\n"
            app, o = self.app(tmp, calls, lambda args, cwd=None: (0, out, ""), match="Another Show")
            got, item = self.run_recipe(tmp, o, app)
            self.assertEqual(got, ("Done", 0, "Skipped (filter)"))
            self.assertEqual([c[0] for c in calls].count("ytdlp"), 0)
            self.assertFalse(os.path.isfile(os.path.join(tmp, "Show S01E01 [abc123].mp4")))
