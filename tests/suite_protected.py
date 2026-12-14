"""protected tests (split out of tests/test_royalripper.py, step 13)."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from tests._common import (  # noqa: F401
    BASE,
    LICENCE,
    MANIFEST,
    SimpleNamespace,
    _rr_src,
    io,
    json,
    mock,
    os,
    playback_object,
    re,
    ripper,
    rr,
    shutil,
    struct,
    tempfile,
    time,
    unittest,
)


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
