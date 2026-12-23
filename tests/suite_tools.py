"""tools tests (split out of tests/test_royalripper.py, step 13)."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from tests._common import (  # noqa: F401
    BASE,
    KID,
    MPD,
    MPD_URL,
    _mk_init,
    _mk_seg,
    _mk_sub_init,
    _mkbox,
    _mkfull,
    glob,
    hashlib,
    mock,
    os,
    re,
    ripper,
    rr,
    struct,
    tempfile,
    unittest,
    urllib,
)


class EngineDownloadTests(unittest.TestCase):
    """Engines are fetched into bin/engines on first run and SHA-256-checked strictly
    (the opaque exes are no longer committed to the repo)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = (ripper.tools.ENGINE_DIR, ripper.tools.ENGINE_DOWNLOADS, ripper.tools.fetch, ripper.tools.sha256_of)
        ripper.tools.ENGINE_DIR = self.tmp
        self.fetched = []
        for name, val in zip(("tools.ENGINE_DIR", "tools.ENGINE_DOWNLOADS", "tools.fetch", "tools.sha256_of"), self.saved):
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
        ripper.tools.fetch, ripper.tools.sha256_of = self.fake_fetch(data), lambda p: hashlib.sha256(data).hexdigest()
        got = ripper.tools.ensure_engines(lambda t: None)
        self.assertEqual(got, ["yt-dlp-modified.exe"])
        self.assertEqual(self.fetched, ["https://x/e.exe"])
        with open(os.path.join(self.tmp, "yt-dlp-modified.exe"), "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "yt-dlp-modified.exe.download")))

    def test_checksum_mismatch_deletes_the_file_and_fails(self):
        ripper.tools.ENGINE_DOWNLOADS = {"yt-dlp-modified.exe": ("https://x/e.exe", "f" * 64)}
        ripper.tools.fetch, ripper.tools.sha256_of = self.fake_fetch(b"something else"), lambda p: "a" * 64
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
        self.assertFalse([f for f in ripper.update.SHIPPED_FILES if "/engines/" in f])
        self.assertIn("bin/engines/*.exe", open(os.path.join(BASE, ".gitignore"), encoding="utf-8").read())

    def test_gitignore_covers_local_state_and_scratch_files(self):
        lines = open(os.path.join(BASE, ".gitignore"), encoding="utf-8").read().splitlines()
        for line in ("logins.dat*", "plugins_cache.json*", ".running", "*.new", "*.broken"):
            self.assertIn(line, lines)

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
        self.assertEqual(rr._wvtt_cues(data), [(0, 2000, "Hello"), (3000, 4000, "Bye")])

    def test_a_repeated_cue_extends_instead_of_restarting(self):
        data = _mk_sub_init(600) + self.seg(0, [
            (b"vttc", b"- Argh!", 1104), (b"vttc", b"- Argh!", 96), (b"vtte", b"", 24)])
        self.assertEqual(rr._wvtt_cues(data), [(0, 2000, "- Argh!")])

    def test_sizeless_truns_use_the_default_sample_size(self):
        data = _mk_sub_init(600) + self.seg(0, [(b"vttc", b"Hi", 1200)]) \
            + self.seg(1200, [(b"vtte", b"", 600), (b"vtte", b"", 600)], default_size=8)
        # the keep-alive segment's first vtte (64-bit tfdt base 1200) closes "Hi"
        self.assertEqual(rr._wvtt_cues(data), [(0, 2000, "Hi")])

    def test_empty_cue_text_is_dropped(self):
        data = _mk_sub_init(600) + self.seg(0, [
            (b"vttc", b"A", 600), (b"vttc", b"", 600), (b"vttc", b"B", 600)])
        self.assertEqual(rr._wvtt_cues(data), [(0, 1000, "A"), (2000, 3000, "B")])

    def test_multiline_cue_text_survives(self):
        data = _mk_sub_init(600) + self.seg(0, [(b"vttc", b"two lines\nhere", 600)])
        self.assertEqual(rr._wvtt_cues(data), [(0, 1000, "two lines\nhere")])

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
        saved = rr.fetch_dash_subs(self.BASE + "index.mpd", self.MPD, self.work,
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
        saved = rr.fetch_dash_subs(self.BASE + "index.mpd", self.MPD, self.work,
                                   lambda t: None, "https://p/", stop=lambda: True)
        self.assertEqual(saved, [])
        self.assertEqual(len(calls), 1)  # the init only - no segment was fetched
        self.assertFalse(os.path.exists(os.path.join(self.work, "subs.en.srt")))

    def test_a_broken_fetch_leaves_no_subs_file(self):
        def fake(url, referer, timeout=60, log=None):
            raise urllib.error.HTTPError(url, 403, "forbidden", {}, None)

        self.patch_fetch(fake)
        saved = rr.fetch_dash_subs(self.BASE + "index.mpd", self.MPD, self.work,
                                   lambda t: None, "https://p/")
        self.assertEqual(saved, [])
        self.assertFalse(os.path.exists(os.path.join(self.work, "subs.en.srt")))

    def test_a_none_mpd_url_bails_out_gracefully(self):
        self.assertEqual(rr.fetch_dash_subs(None, self.MPD, self.work,
                                            lambda t: None, "https://p/"), [])
        self.assertFalse(os.path.exists(os.path.join(self.work, "subs.en.srt")))

class NiceNameTests(unittest.TestCase):
    def test_an_ascii_colon_keeps_its_colon_shape_via_the_full_width_one(self):
        """Windows refuses ':' in a name, and nice_name used to space it away - so a
        7plus title "Episode 5: Name" saved as "Episode 5 Name". The full-width colon
        is legal in Windows names, so the readable shape survives (7plus writes its
        titles that way itself)."""
        self.assertEqual(ripper.paths.nice_name("Season 2 Episode 5: Name"),
                         "Season 2 Episode 5： Name")
        self.assertEqual(ripper.paths.nice_name("Fat Pizza： Back In Business"),
                         "Fat Pizza： Back In Business")  # already full-width: untouched
        self.assertEqual(ripper.paths.nice_name("Show: \"Y\" | Z?"),
                         "Show： Y Z")  # the rest is still refused -> spaced
        self.assertEqual(ripper.paths.nice_name("Show <X>: Y"),
                         "Show X ： Y")  # a refused char right before the colon leaves its space
        self.assertEqual(ripper.paths.nice_name("It\u2019s a: Test"), "It's a： Test")

    def test_the_name_is_still_windows_safe(self):
        got = ripper.paths.nice_name("A: B/C|D?E*F\"G<H>I\\J")
        for ch in '<>:"/\\|?*':
            self.assertNotIn(ch, got)
        self.assertIn("\uff1a", got)
        self.assertEqual(ripper.paths.nice_name(""), "")
        self.assertEqual(ripper.paths.nice_name("CON"), "_CON")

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
        out = ripper.jobs.split_nm3u8_log(glued)
        self.assertEqual(len(out), 3)
        self.assertTrue(out[0].startswith("20:30:41.253 INFO : Vid*CENC 1280x720"))
        self.assertTrue(out[2].startswith("20:30:41.254 INFO : Aud*CENC"))

    def test_entry_with_glued_bar_keeps_only_the_entry(self):
        line = ("20:30:41.661 WARN : Type: cenc" + self.BAR % "0/376 0.00% -0.00Bps --:--:--"
                + self.AUD % "0/100 0.00% -    -    --:--:--")
        self.assertEqual(ripper.jobs.split_nm3u8_log(line), ["20:30:41.661 WARN : Type: cenc"])

    def test_pure_bar_run_is_dropped(self):
        bars = (self.BAR % "12/376 3.19% 7.92MB/270.76MB1.31MBps00:02:55"
                + self.AUD % "0/100 0.00%               -    -     --:--:--") * 40
        self.assertEqual(ripper.jobs.split_nm3u8_log(bars), [])

    def test_crash_text_glued_into_a_bar_survives(self):
        crash = ("Unhandled exception: System.IO.IOException: The process cannot access the "
                 "file because it is being used by another process.")
        line = (self.BAR % "65/380 17.11% 2.05MB/12.16MB131.58KBps00:01:21" + crash
                + "20:31:05.000 INFO : [0x1]: Video, h264 (avc1), 1280x720")
        out = ripper.jobs.split_nm3u8_log(line)
        self.assertEqual(len(out), 2)
        self.assertIn("Unhandled exception", out[0])
        self.assertIn("being used by another process", out[0])
        self.assertTrue(out[1].endswith("1280x720"))

    def test_bare_crash_line_is_kept(self):
        crash = ("Unhandled exception: System.IO.IOException: The process cannot access the "
                 "file because it is being used by another process.")
        self.assertEqual(ripper.jobs.split_nm3u8_log(crash), [crash])

    def test_run_nm3u8_captured_emits_a_final_line_without_a_newline(self):
        class FakeStdout:
            def __init__(self, chunks):
                self.chunks = list(chunks)

            def read1(self, n):
                return self.chunks.pop(0) if self.chunks else b""

            def close(self):
                pass

        class FakeProc:
            stdout = FakeStdout([b"20:30:41.661 INFO : last line, no newline"])
            returncode = 0

            def wait(self):
                return 0

        got = []
        with mock.patch.object(ripper.jobs.subprocess, "Popen", return_value=FakeProc()):
            code = ripper.jobs.run_nm3u8_captured(["N_m3u8DL-RE"], got.append, lambda v: None,
                                                   lambda p: None)
        self.assertEqual(code, 0)
        self.assertEqual(got, ["20:30:41.661 INFO : last line, no newline"],
                         "a final glued line without a trailing newline was dropped")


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
        tracks = ripper.jobs.nm_tracks(self.GLUED)
        self.assertEqual(dict((t[0], t[1:]) for t in tracks)["Vid"],
                         (12, 456, 2.63, "1.31MB/s", "00:02:52"))
        self.assertEqual(ripper.jobs.nm_row_text(tracks),
                         ("Downloading video 12/456", 2.63, "1.31MB/s", "00:02:52"))

    def test_idle_tracks_do_not_drag_the_row_to_zero(self):
        tracks = ripper.jobs.nm_tracks(self.GLUED)
        self.assertEqual(dict((t[0], t[1:]) for t in tracks)["Aud"],
                         (0, 100, 0.0, "", ""))

    def test_audio_takes_over_when_video_is_done(self):
        bars = ("Vid 1920x1080 | 4000 Kbps | Main ------------------------------ "
                "456/456 100.00% -    -    --:--:--"
                "Aud 128 Kbps | en | 2CH | Main   ------------------------------ "
                "37/100 37.00% -0.66MBps00:00:04")
        row = ripper.jobs.nm_row_text(ripper.jobs.nm_tracks(bars))
        self.assertEqual(row, ("Downloading audio 37/100", 37.0, "0.66MB/s", "00:00:04"))

    def test_all_bars_done_means_merging(self):
        bars = ("Vid 1920x1080 | 4000 Kbps | Main ------------------------------ "
                "456/456 100.00% -    -    --:--:--"
                "Aud 128 Kbps | en | 2CH | Main   ------------------------------ "
                "100/100 100.00% -    -    --:--:--")
        self.assertEqual(ripper.jobs.nm_row_text(ripper.jobs.nm_tracks(bars)), ("Merging segments", 100.0, "", ""))

    def test_label_is_not_matched_mid_word(self):
        # "Subtitle" carries "Sub" inside it and a listing line carries "cencVid" -
        # neither may produce a phantom track
        bars = ("Sub en | wvtt | Subtitle         ------------------------------ "
                "0/100 0.00% -    -    --:--:--")
        self.assertEqual([t[0] for t in ripper.jobs.nm_tracks(bars)], ["Sub"])
        self.assertEqual(ripper.jobs.nm_tracks("Type: cencVid 1280x720 | 2992 Kbps"), [])

    def test_just_started_speed_loses_its_minus(self):
        bars = ("Vid 1920x1080 | 4000 Kbps | Main ------------------------------ "
                "1/456 0.22% -0.00Bps00:53:15")
        tracks = ripper.jobs.nm_tracks(bars)
        self.assertEqual(tracks[0][4], "0.00B/s")
        self.assertEqual(tracks[0][5], "00:53:15")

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


class SpawnNoConsoleTests(unittest.TestCase):
    """1.4.1 task 12: every subprocess.run/Popen call in the app's own modules passes
    creationflags - NO_WINDOW (so no console window flashes up on Windows), except the
    two that deliberately open a console: N_m3u8DL-RE's minimised terminal (it crashes
    on a pipe) and the update script's progress window (it pauses on failure) - both
    CREATE_NEW_CONSOLE. Tests' own spawns pass NO_WINDOW too."""

    def test_every_spawn_passes_creationflags(self):
        import ast
        gui = os.path.join(BASE, "ripper", "gui")
        files = [os.path.join(BASE, "royalripper.py")] + [os.path.join(BASE, "ripper", f)
                 for f in os.listdir(os.path.join(BASE, "ripper")) if f.endswith(".py")] \
            + [os.path.join(gui, f) for f in os.listdir(gui) if f.endswith(".py")]
        missing, odd = [], []
        for fn in files:
            with open(fn, encoding="utf-8") as fh:
                src = fh.read()
            name = os.path.basename(fn)
            for node in ast.walk(ast.parse(src)):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess" \
                        and node.func.attr in ("run", "Popen", "call", "check_output", "check_call"):
                    kw = next((k.value for k in node.keywords if k.arg == "creationflags"), None)
                    if kw is None:
                        missing.append("%s:%d" % (name, node.lineno))
                    elif isinstance(kw, ast.Constant) and kw.value == 0x10:
                        if name not in ("jobs.py", "updates.py"):
                            odd.append("%s:%d" % (name, node.lineno))
                    else:
                        text = ast.get_source_segment(src, kw) or ""
                        if "NO_WINDOW" not in text:
                            odd.append("%s:%d (%s)" % (name, node.lineno, text))
        self.assertEqual(missing, [], "spawns without creationflags: %s" % missing)
        self.assertEqual(odd, [], "spawns not using NO_WINDOW: %s" % odd)
