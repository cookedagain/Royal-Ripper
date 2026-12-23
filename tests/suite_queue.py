"""queue tests (split out of tests/test_royalripper.py, step 13)."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from tests._common import (  # noqa: F401
    KID,
    MPD,
    MPD_URL,
    SimpleNamespace,
    _holders,
    _patch_owners,
    _mk_init,
    _rr_src,
    builtins,
    hashlib,
    io,
    json,
    mock,
    os,
    ripper,
    rr,
    shutil,
    subprocess,
    tempfile,
    time,
    unittest,
    urllib,
)

# The ffmpeg-dependent tests run against the folder named by RR_TEST_BIN (read-only
# to the suite); with no RR_TEST_BIN they skip. Post-split tool_path reads
# ripper.tools' own BIN_DIR, so every holder gets pointed at the folder.
def _point_bin_at_real_tools(test):
    test_bin = os.environ.get("RR_TEST_BIN")
    if not test_bin or not os.path.isfile(os.path.join(test_bin, "ffmpeg.exe")):
        return False
    saved = [(o, getattr(o, "BIN_DIR")) for o in _holders("BIN_DIR")]
    test.addCleanup(lambda: [setattr(o, "BIN_DIR", v) for o, v in saved])
    for o, _v in saved:
        o.BIN_DIR = test_bin
    # the tools folder is read-only: opening anything in it for writing (or
    # removing/renaming/mkdir inside it) fails the test
    test_bin_abs = os.path.abspath(test_bin) + os.sep
    real_open, real_remove = builtins.open, os.remove
    real_replace = os.replace
    real_rename = os.rename
    real_mkdir, real_makedirs = os.mkdir, os.makedirs

    def _inside(p):
        try:
            return os.path.abspath(p).startswith(test_bin_abs)
        except (TypeError, ValueError):
            return False

    def guarded_open(file, mode="r", *a, **k):
        if _inside(file) and any(m in mode for m in ("w", "a", "+")):
            raise AssertionError("test opened %r for writing - RR_TEST_BIN is read-only" % (file,))
        return real_open(file, mode, *a, **k)

    def guarded_remove(p, *a, **k):
        if _inside(p):
            raise AssertionError("test removed %r - RR_TEST_BIN is read-only" % (p,))
        return real_remove(p, *a, **k)

    def guarded_replace(src, dst, *a, **k):
        if _inside(src) or _inside(dst):
            raise AssertionError("test replaced %r -> %r - RR_TEST_BIN is read-only" % (src, dst))
        return real_replace(src, dst, *a, **k)

    def guarded_rename(src, dst, *a, **k):
        if _inside(src) or _inside(dst):
            raise AssertionError("test renamed %r -> %r - RR_TEST_BIN is read-only" % (src, dst))
        return real_rename(src, dst, *a, **k)

    def guarded_mkdir(p, *a, **k):
        if _inside(p):
            raise AssertionError("test mkdir'd %r - RR_TEST_BIN is read-only" % (p,))
        return real_mkdir(p, *a, **k)

    def guarded_makedirs(p, *a, **k):
        if _inside(p):
            raise AssertionError("test makedirs'd %r - RR_TEST_BIN is read-only" % (p,))
        return real_makedirs(p, *a, **k)

    saved_globals = (builtins.open, os.remove, os.replace, os.rename, os.mkdir, os.makedirs)
    test.addCleanup(lambda: (setattr(builtins, "open", saved_globals[0]),
                             setattr(os, "remove", saved_globals[1]),
                             setattr(os, "replace", saved_globals[2]),
                             setattr(os, "rename", saved_globals[3]),
                             setattr(os, "mkdir", saved_globals[4]),
                             setattr(os, "makedirs", saved_globals[5])))
    builtins.open = guarded_open
    os.remove, os.replace, os.rename = guarded_remove, guarded_replace, guarded_rename
    os.mkdir, os.makedirs = guarded_mkdir, guarded_makedirs
    return True


class RetryAndVerifyTests(unittest.TestCase):
    def setUp(self):
        if not _point_bin_at_real_tools(self):
            self.skipTest("set RR_TEST_BIN to a folder with ffmpeg/ffprobe to run this")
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
        self.assertTrue(ripper.jobs.keeps_item_line("Unhandled exception: System.IO.IOException: bad"))
        for kept in ("ERROR: [generic] Unsupported URL: x", "WARNING: something",
                     "Couldn't download the page", "ffmpeg exited with 1",
                     "Download failed after 3 tries"):
            self.assertTrue(ripper.jobs.keeps_item_line(kept), kept)
        for dropped in ("20:30:41.253 INFO : Selected streams:",
                        "Vid 1280x720 | Main --- 1/376 0.27%",
                        "Aud 125 Kbps | en | Main --- 0/100 0.00%"):
            self.assertFalse(ripper.jobs.keeps_item_line(dropped), dropped)

    def test_verify_media_without_ffprobe_is_silent(self):
        self.addCleanup(setattr, ripper.jobs, "tool_path", ripper.jobs.tool_path)
        ripper.jobs.tool_path = lambda name: None
        self.assertEqual(ripper.jobs.verify_media(["x.mp4", "y.mkv"]), [])

    def test_verify_media_flags_broken_and_missing_files(self):
        self.addCleanup(setattr, ripper.jobs, "tool_path", ripper.jobs.tool_path)
        ripper.jobs.tool_path = lambda name: r"C:\definitely\not\here\ffprobe.exe"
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
                                "-c:a", "aac", "-shortest", out], capture_output=True,
                               creationflags=ripper.paths.NO_WINDOW)
            if r.returncode != 0:
                self.skipTest("ffmpeg couldn't make a test file")
            self.assertEqual(ripper.jobs.verify_media([out]), [])

class SidecarSrtTests(unittest.TestCase):
    # ffmpeg-dependent; the suite skips when there's no local ffmpeg. Point RR_TEST_BIN
    # at a folder holding ffmpeg.exe/ffprobe.exe to test against a particular copy.
    def setUp(self):
        if not _point_bin_at_real_tools(self):
            self.skipTest("set RR_TEST_BIN to a folder with ffmpeg/ffprobe to run this")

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
        r = subprocess.run(cmd, capture_output=True, creationflags=ripper.paths.NO_WINDOW)
        if r.returncode != 0:
            self.skipTest("ffmpeg couldn't make a test file")
        return out

    def test_sidecar_naming(self):
        p = r"C:\v\Show S01E01 - Ep [abc123].mp4"
        self.assertEqual(ripper.jobs.srt_sidecar_target(p, "eng"), p[:-4] + ".en.srt")
        self.assertEqual(ripper.jobs.srt_sidecar_target(p, "en"), p[:-4] + ".en.srt")
        self.assertEqual(ripper.jobs.srt_sidecar_target(p, "jpn"), p[:-4] + ".ja.srt")
        self.assertEqual(ripper.jobs.srt_sidecar_target(p, "zxx"), p[:-4] + ".zxx.srt")
        for blank in ("", "und", None, "  "):
            self.assertEqual(ripper.jobs.srt_sidecar_target(p, blank), p[:-4] + ".srt")

    def test_sidecar_written_for_embedded_track(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._mk_mp4(tmp)
            sub = next(s for s in ripper.library.probe_media(p).get("streams", [])
                       if s.get("codec_type") == "subtitle")
            self.assertEqual(ripper.jobs.write_srt_sidecars(p), 1)
            side = ripper.jobs.srt_sidecar_target(p, (sub.get("tags") or {}).get("language"))
            self.assertTrue(os.path.isfile(side))
            with open(side, encoding="utf-8") as f:
                self.assertIn("Hello sidecar 0", f.read())

    def test_no_sidecar_without_embedded_subs(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._mk_mp4(tmp, langs=())
            self.assertEqual(ripper.jobs.write_srt_sidecars(p), 0)
            self.assertEqual([f for f in os.listdir(tmp) if f.endswith(".srt")], [])

    def test_no_sidecar_without_ffprobe(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._mk_mp4(tmp)
            saved = [(o, getattr(o, "tool_path")) for o in _holders("tool_path")]
            self.addCleanup(lambda: [setattr(o, "tool_path", v) for o, v in saved])
            for o, real in saved:  # every holder: jobs, tools, whoever reads it
                o.tool_path = lambda name, _real=real: None if name == "ffprobe" else _real(name)
            self.assertEqual(ripper.jobs.write_srt_sidecars(p), 0)

    def test_two_same_language_tracks_get_numbered_sidecars(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._mk_mp4(tmp, langs=("eng", "eng"))
            self.assertEqual(ripper.jobs.write_srt_sidecars(p), 2)
            names = sorted(f for f in os.listdir(tmp)
                           if f.endswith(".srt") and not f.startswith("in"))
            self.assertEqual(names, sorted(os.path.basename(t) for t in
                                           (ripper.jobs.srt_sidecar_target(p, "eng"),
                                            os.path.splitext(p)[0] + ".en.2.srt")))

class SidecarZeroByteTests(unittest.TestCase):
    """A 0-byte .srt left by ffmpeg must not stay on disk (BanjoJ, 1.4.2: six empty
    sidecars). write_srt_sidecars logged 'ffmpeg wrote nothing' but kept the empty file."""

    STREAMS = [{"codec_type": "subtitle", "tags": {"language": "eng"}}]

    def _run(self, tmp, rc, stderr, bytes_out, create=True):
        p = os.path.join(tmp, "Show S01E01.mp4")
        with open(p, "wb") as f:
            f.write(b"fake video")
        log = []

        def fake_run(cmd, **kw):
            target = cmd[-1]
            if bytes_out:
                with open(target, "wb") as f:
                    f.write(b"1\n00:00:00,000 --> 00:00:01,000\nHi\n")
            elif create:
                open(target, "wb").close()  # ffmpeg left a 0-byte file
            return SimpleNamespace(returncode=rc, stderr=stderr, stdout="")

        with mock.patch.object(ripper.jobs, "tool_path",
                               lambda name: "ffmpeg.exe" if name == "ffmpeg" else None), \
             mock.patch.object(ripper.jobs, "probe_media", lambda _p: {"streams": self.STREAMS}), \
             mock.patch.object(ripper.jobs.subprocess, "run", fake_run):
            n = ripper.jobs.write_srt_sidecars(p, log.append)
        return p, n, log

    def test_zero_byte_sidecar_is_removed_and_logged(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, n, log = self._run(tmp, 0, "", bytes_out=False)
            target = ripper.jobs.srt_sidecar_target(p, "eng")
            self.assertEqual(n, 0)
            self.assertFalse(os.path.exists(target), "the 0-byte sidecar was left on disk")
            self.assertEqual(len(log), 1)
            self.assertIn("Couldn't write Show S01E01.en.srt", log[0])
            self.assertIn("removed the empty file", log[0])

    def test_zero_byte_with_ffmpeg_error_keeps_the_detail_and_removes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, n, log = self._run(tmp, 1, "Subtitle codec not supported\n", bytes_out=False)
            target = ripper.jobs.srt_sidecar_target(p, "eng")
            self.assertEqual(n, 0)
            self.assertFalse(os.path.exists(target))
            self.assertIn("Subtitle codec not supported", log[0])
            self.assertIn("removed the empty file", log[0])

    def test_no_file_at_all_is_not_reported_as_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, n, log = self._run(tmp, 1, "Invalid data found\n", bytes_out=False, create=False)
            target = ripper.jobs.srt_sidecar_target(p, "eng")
            self.assertEqual(n, 0)
            self.assertFalse(os.path.exists(target))
            self.assertEqual(log, ["Couldn't write Show S01E01.en.srt: Invalid data found"])

    def test_non_empty_file_is_kept_even_when_ffmpeg_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, n, log = self._run(tmp, 1, "some warning\n", bytes_out=True)
            target = ripper.jobs.srt_sidecar_target(p, "eng")
            self.assertEqual(n, 1)
            self.assertTrue(os.path.isfile(target))
            self.assertGreater(os.path.getsize(target), 0)
            self.assertEqual(log, ["Wrote Show S01E01.en.srt"])

class QualityCapNoteTests(unittest.TestCase):
    """When the site's best is under what the user asked for, say so in plain words
    (Discord, Dec 19-20: "why only 720p on SBS?")."""

    def test_best_under_requested_gets_one_plain_sentence(self):
        self.assertEqual(
            ripper.jobs.quality_cap_note([720, 576, 432], 1080),
            "The site's best today is 720p - you asked for 1080p and the site doesn't offer it; "
            "kept the best available.")

    def test_offers_what_was_asked_for_is_silent(self):
        self.assertEqual(ripper.jobs.quality_cap_note([1080, 720], 1080), "")
        self.assertEqual(ripper.jobs.quality_cap_note([2160, 1080, 720], 1080), "")

    def test_best_setting_or_unknown_heights_is_silent(self):
        self.assertEqual(ripper.jobs.quality_cap_note([720], None), "")
        self.assertEqual(ripper.jobs.quality_cap_note([], 1080), "")
        self.assertEqual(ripper.jobs.quality_cap_note(None, 1080), "")

class AuthFailureTests(unittest.TestCase):
    """Stale-session detection and the fixed site -> cache-folder table (Phase 3)."""

    SBS_401 = ("ERROR: [SBS+sbsfix2026] 2491977795889: Unable to download JSON metadata: "
               "HTTP Error 401: Unauthorized")

    def test_a_401_counts_as_a_stale_session(self):
        self.assertTrue(ripper.jobs.auth_failure([self.SBS_401]))
        self.assertTrue(ripper.jobs.auth_failure(["ERROR: HTTP Error 401: Unauthorized"]))
        self.assertTrue(ripper.jobs.auth_failure(["ERROR: login required to access this video"]))

    def test_a_403_alone_is_not_a_stale_session(self):
        self.assertFalse(ripper.jobs.auth_failure(
            ["ERROR: Unable to download JSON metadata: HTTP Error 403: Forbidden"]))
        self.assertFalse(ripper.jobs.auth_failure(["ERROR: HTTP Error 403: Forbidden"]))

    def test_a_wrong_password_is_the_users_to_fix_not_a_stale_session(self):
        self.assertFalse(ripper.jobs.auth_failure(["ERROR: 10: Invalid username/password"]))
        self.assertFalse(ripper.jobs.auth_failure([self.SBS_401, "ERROR: Invalid username/password"]))

    def test_other_failures_and_empty_text_are_not_auth_shaped(self):
        for text in ([], None, [""], ["ERROR: HTTP Error 404: Not Found"],
                     ["ERROR: timed out"], ["ERROR: Video unavailable"]):
            self.assertFalse(ripper.jobs.auth_failure(text), text)

    def test_site_to_cache_folder_is_a_fixed_table(self):
        self.assertEqual(ripper.jobs.cached_session_folder("sbs.com.au"), "sbs")
        self.assertIsNone(ripper.jobs.cached_session_folder("tvnz"))
        self.assertIsNone(ripper.jobs.cached_session_folder("evil.example"))
        self.assertIsNone(ripper.jobs.cached_session_folder(""))
        self.assertIsNone(ripper.jobs.cached_session_folder(None))

    def test_cache_dir_follows_xdg_cache_home_then_dot_cache(self):
        with tempfile.TemporaryDirectory() as xdg:
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": xdg}):
                self.assertEqual(ripper.jobs.ytdlp_cache_dir(), os.path.join(xdg, "yt-dlp"))
        env = {k: v for k, v in os.environ.items() if k != "XDG_CACHE_HOME"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(ripper.jobs.ytdlp_cache_dir(),
                             os.path.join(os.path.expanduser("~"), ".cache", "yt-dlp"))

    def test_clear_removes_only_that_sites_folder(self):
        with tempfile.TemporaryDirectory() as cache:
            os.makedirs(os.path.join(cache, "sbs"))
            with open(os.path.join(cache, "sbs", "sbs_data.json"), "w", encoding="utf-8") as f:
                f.write("[]")
            os.makedirs(os.path.join(cache, "tvnz"))
            with open(os.path.join(cache, "tvnz", "keep.json"), "w", encoding="utf-8") as f:
                f.write("x")
            self.assertTrue(ripper.jobs.clear_stale_session("sbs.com.au", cache_dir=cache))
            self.assertFalse(os.path.exists(os.path.join(cache, "sbs")))
            self.assertTrue(os.path.isfile(os.path.join(cache, "tvnz", "keep.json")))
            self.assertFalse(ripper.jobs.clear_stale_session("tvnz", cache_dir=cache))
            self.assertTrue(os.path.isdir(os.path.join(cache, "tvnz")))
            self.assertFalse(ripper.jobs.clear_stale_session("sbs.com.au", cache_dir=cache))

class AlreadyDownloadedSidecarsTests(unittest.TestCase):
    """A queued item whose file is already on disk (or in the archive) used to return Done
    with no infos, so the finish-up stage had nothing to work from - re-queueing a download
    made before 1.3.2 never gained its sidecar .srt (spotted on the TVNZ rerun, 2026-12-10)."""

    DETAILS = {"id": "abc123", "title": "Show S01E01", "extractor_key": "TestSite",
               "webpage_url": "https://example.com/v/abc123"}

    def run_item(self, tmp, fname, exists, **over):
        o = dict(ripper.paths.DEFAULTS, outdir=tmp)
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
        patcher = mock.patch.object(ripper.gui.queue, "recipe_for",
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
            self.addCleanup(setattr, ripper.jobs, "ARCHIVE_FILE", ripper.jobs.ARCHIVE_FILE)
            self.addCleanup(setattr, ripper.library, "ARCHIVE_FILE", ripper.library.ARCHIVE_FILE)
            ripper.jobs.ARCHIVE_FILE = archive
            ripper.library.ARCHIVE_FILE = archive
            fname = os.path.join(tmp, "Show S01E01 [abc123].mp4")
            result, item = self.run_item(tmp, fname, exists=False, archive=True)
            self.assertEqual(result, ("Done", 0, "Skipped (archive)"))
            self.assertEqual([i["filepath"] for i in item["infos"]], [fname])

class SmoothProgressTests(unittest.TestCase):
    """The row's speed and ETA ride a short rolling average instead of each
    tool's last-instant guess, so the numbers stop jumping."""

    def test_speed_and_eta_parsing(self):
        self.assertEqual(ripper.jobs._speed_value("5.20MiB/s"), 5.20 * 1024 ** 2)
        self.assertEqual(ripper.jobs._speed_value("1.31MB/s"), 1.31 * 1024 ** 2)
        self.assertEqual(ripper.jobs._speed_value("2.00GiB/s"), 2.0 * 1024 ** 3)
        self.assertIsNone(ripper.jobs._speed_value("Unknown B/s"))
        self.assertIsNone(ripper.jobs._speed_value(""))
        self.assertEqual(ripper.jobs._eta_value("00:03:12"), 192)
        self.assertEqual(ripper.jobs._eta_value("1:00:00"), 3600)
        self.assertIsNone(ripper.jobs._eta_value("-"))
        self.assertIsNone(ripper.jobs._eta_value(""))

    def test_speed_and_eta_formatting(self):
        self.assertEqual(ripper.jobs._speed_text(5.20 * 1024 ** 2), "5.20MiB/s")
        self.assertEqual(ripper.jobs._speed_text(2.0 * 1024 ** 3), "2.00GiB/s")
        self.assertEqual(ripper.jobs._speed_text(0.75 * 1024 ** 3), "768.00MiB/s")
        self.assertEqual(ripper.jobs._speed_text(512), "512B/s")
        self.assertEqual(ripper.jobs._eta_text(192), "00:03:12")
        self.assertEqual(ripper.jobs._eta_text(-5), "00:00:00")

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
        self.assertEqual([(t.wait, t.daemon) for t in self.timers], [(ripper.paths.AUTO_RETRY_WAIT, True)])
        self.assertEqual(rr.App._arm_auto_retry(app, "i1", item, "Still bad"), "Still bad")
        self.assertEqual(len(self.timers), 1)  # armed once, never a chain of retries

    def test_off_by_default_and_never_for_live_recordings(self):
        self.assertIs(ripper.paths.DEFAULTS["autoretry"], False)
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
                                        "", "", "", ""))])  # note lives in Status, speed stays blank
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
        self.assertIs(ripper.paths.DEFAULTS["weatherretry"], True)  # on by default: off-users opt out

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
        self.addCleanup(setattr, ripper.jobs, "WEATHER_STEADY", ripper.jobs.WEATHER_STEADY)
        ripper.paths.WEATHER_STEADY = 0.01  # the nap steps must cost nothing in tests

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
        saved = ripper.jobs.open_site
        self.addCleanup(setattr, ripper.jobs, "open_site", saved)
        for code, kind, calm in ((200, "cdn", True), (404, "cdn", True), (502, "licence", False),
                                 (403, "cdn", False), (403, "licence", True), (500, "site", False)):
            ripper.jobs.open_site = self._open(code)
            self.assertEqual(ripper.jobs.weather_probe("https://host/x", kind), (calm, "HTTP %d" % code),
                             "code %s as %s" % (code, kind))
            self.assertEqual([r.get_header("Range") for r in self.requests],
                             ["bytes=0-65535"] * (len(self.requests)))  # cheap, ranged probes

    def test_connection_trouble_is_never_calm(self):
        saved = ripper.jobs.open_site
        self.addCleanup(setattr, ripper.jobs, "open_site", saved)

        def dead(req, timeout, *a, **kw):
            raise urllib.error.URLError("connection refused")
        ripper.jobs.open_site = dead
        self.assertFalse(ripper.jobs.weather_probe("https://host/x", "cdn")[0])

    def test_site_calm_reports_the_verdict(self):
        self._nzd("socks5://10.2.0.2:1")
        saved = ripper.jobs.open_site
        self.addCleanup(setattr, ripper.jobs, "open_site", saved)
        ripper.jobs.open_site = self._open(200)
        self.assertEqual(ripper.jobs.site_calm("licence rough patch", "https://www.tvnz.co.nz/e"),
                         ("calm", "HTTP 200"))
        ripper.jobs.open_site = self._open(503)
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
        self.addCleanup(setattr, ripper.jobs, "weather_probe", ripper.jobs.weather_probe)
        ripper.jobs.weather_probe = probe
        got = ripper.jobs.wait_site_calm("", "https://host/manifest.mpd", probe_url="https://host/manifest.mpd",
                                cap=60)
        self.assertTrue(got)
        self.assertEqual(len(seen), 3)  # stormy, then the two clean probes the streak needs

    def test_one_healthy_poll_between_storms_is_not_calm(self):
        answers = [True, False, True, True]

        def probe(url, kind="site", timeout=20):
            return answers.pop(0), "HTTP 200"
        self.addCleanup(setattr, ripper.jobs, "weather_probe", ripper.jobs.weather_probe)
        ripper.jobs.weather_probe = probe
        self.assertTrue(ripper.jobs.wait_site_calm("", "u", probe_url="m", cap=120))
        self.assertEqual(answers, [])  # all four probes were spent: the lie reset the streak

    def test_the_wait_is_capped_and_then_goes_anyway(self):
        lines = []
        self.addCleanup(setattr, ripper.jobs, "weather_probe", ripper.jobs.weather_probe)
        ripper.jobs.weather_probe = lambda *a, **k: (False, "HTTP 503")
        got = ripper.jobs.wait_site_calm("", "u", probe_url="m", cap=0.05, log=lines.append)
        self.assertTrue(got)  # a stuck wait must never replace a download
        self.assertTrue(any("trying anyway" in t for t in lines))

    def test_stop_breaks_the_wait_without_spending_the_retry(self):
        def boom(*a, **k):
            raise AssertionError("no probe should be spent once stopped")
        self.addCleanup(setattr, ripper.jobs, "weather_probe", ripper.jobs.weather_probe)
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
        self.addCleanup(setattr, ripper.jobs, "weather_probe", ripper.jobs.weather_probe)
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
        rr.wait_site_calm = lambda *a, **k: gates.append(a[1])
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
        rr.wait_site_calm = lambda *a, **k: gates.append(1)
        rr.hosted_download_retry(("pssh", "lic"), attempts=3, weather=True)  # no manifest in args
        self.assertEqual((gates, sleeps), ([], [30, 30]))

    def test_the_worker_gate_posts_its_row_status(self):
        posted = []

        def fake_gate(why, url, status=None, stop=None, log=None, cap=0, probe_url=None):
            status("Waiting for the site to settle (try 1)")
            return True
        self.addCleanup(setattr, ripper.gui.queue, "wait_site_calm", ripper.gui.queue.wait_site_calm)
        ripper.gui.queue.wait_site_calm = fake_gate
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
        self.saved_base, self.saved_tool = ripper.jobs.BASE_DIR, ripper.gui.queue.tool_version
        self.addCleanup(setattr, ripper.jobs, "BASE_DIR", self.saved_base)
        self.addCleanup(setattr, ripper.gui.queue, "tool_version", self.saved_tool)
        ripper.jobs.BASE_DIR = self.tmp
        ripper.gui.queue.tool_version = lambda name: "yt-dlp 6.6.6"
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
        saved = ripper.gui.queue._save_json
        self.addCleanup(setattr, ripper.gui.queue, "_save_json", saved)

        def broken(*a, **k):
            raise OSError("disk went away")
        ripper.gui.queue._save_json = broken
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
        if not _point_bin_at_real_tools(self):
            self.skipTest("set RR_TEST_BIN to a folder with ffmpeg/ffprobe to run this")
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
                if "-hash" in a:  # only the decode invocation writes the streamhash file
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
        self.addCleanup(setattr, ripper.jobs, "kill_tree", ripper.jobs.kill_tree)
        ripper.jobs.kill_tree = lambda p: killed.append(p)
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
        self.addCleanup(setattr, ripper.jobs, "tool_path", ripper.jobs.tool_path)
        ripper.jobs.tool_path = lambda name: None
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
        self.assertIs(ripper.paths.DEFAULTS["decodeverify"], False)
        app = self._app()
        item = {"opts": {"decodeverify": False}, "files": [os.path.join(self.tmp, "e.mp4")]}
        result, label = rr.App._decode_verify(app, "i1", item, "Done \u2713")
        self.assertEqual((result, label), ("Done", "Done \u2713"))
        self.assertEqual(app._decode_posts, [])  # the row never said Verifying
        self.assertNotIn("decoded", item)

    def test_the_pass_stamps_the_row_the_journal_and_the_item(self):
        self.addCleanup(setattr, ripper.gui.queue, "decode_verified", ripper.gui.queue.decode_verified)
        ripper.gui.queue.decode_verified = lambda *a, **k: (True, "", ["0,v,MD5=" + "a" * 32, "1,a,MD5=" + "b" * 32])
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
        self.addCleanup(setattr, ripper.gui.queue, "decode_verified", ripper.gui.queue.decode_verified)
        ripper.gui.queue.decode_verified = lambda *a, **k: (False, "[h264] error while decoding MB 1 14", [])
        app = self._app()
        logs = []
        app.log = logs.append
        item = {"opts": {"decodeverify": True}, "files": ["D:\\v\\Ep 1.mp4"]}
        result, label = rr.App._decode_verify(app, "i1", item, "Done \u2713")
        self.assertEqual((result, label), ("Failed", "The file doesn't decode cleanly - the download failed late."))
        self.assertTrue(any("error while decoding MB" in t for t in logs))
        self.assertNotIn("decoded", item)

    def test_stop_during_the_check_reports_stopped(self):
        self.addCleanup(setattr, ripper.gui.queue, "decode_verified", ripper.gui.queue.decode_verified)
        ripper.gui.queue.decode_verified = lambda *a, **k: (False, "stopped", [])
        app = self._app()
        item = {"opts": {"decodeverify": True}, "files": ["e.mp4"]}
        result, label = rr.App._decode_verify(app, "i1", item, "Done \u2713")
        self.assertEqual(result, "Stopped")

    def test_the_history_entry_remembers_the_all_clear(self):
        got = []
        self.addCleanup(setattr, ripper.gui.queue, "add_history", ripper.gui.queue.add_history)
        ripper.gui.queue.add_history = got.append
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
                               capture_output=True, creationflags=ripper.paths.NO_WINDOW)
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
        self.addCleanup(setattr, ripper.jobs, "probe_media", ripper.jobs.probe_media)
        ripper.jobs.probe_media = lambda p: {"format": {"duration": "2691.5"}, "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080},
            {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000"}]}
        fp = ripper.jobs.media_fingerprint(video, ohash="0v=MD5a 1a=MD5b")
        self.assertEqual(fp, {"duration": 2691.5, "size": 1234,
                              "video": {"codec": "h264", "w": 1920, "h": 1080},
                              "audio": {"codec": "aac", "rate": "48000"},
                              "ohash": "0v=MD5a 1a=MD5b"})
        ripper.jobs.probe_media = lambda p: {}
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
        self.addCleanup(setattr, ripper.jobs, "media_fingerprint", ripper.jobs.media_fingerprint)
        ripper.jobs.media_fingerprint = lambda p, ohash=None: {"size": 24}
        fp = ripper.jobs.stored_fingerprint(app.history, {"url": "https://www.threenow.co.nz/e"}, "aid-x",
                                   log=app._logs.append)
        self.assertEqual(fp, {"size": 24})
        self.assertTrue(any("reading it off the file" in t for t in app._logs))

    def test_the_worker_stamps_the_fingerprint(self):
        video = os.path.join(self.tmp, "e.mp4")
        with open(video, "wb") as f:
            f.write(b"zz")
        self.addCleanup(setattr, ripper.jobs, "probe_media", ripper.jobs.probe_media)
        ripper.jobs.probe_media = lambda p: {"format": {"duration": "60"}, "streams": []}
        app = SimpleNamespace()
        item = {"files": [video]}
        rr.App._fingerprint_item(app, item)
        self.assertEqual(item["fingerprint"]["duration"], 60.0)
        rr.App._fingerprint_item(app, {"files": [os.path.join(self.tmp, "gone.mp4")]})
        rr.App._fingerprint_item(app, {"files": [self.info.get("webpage_url")]})  # not media, not a file
        self.assertEqual(item["fingerprint"]["duration"], 60.0)  # the misses changed nothing

    def test_the_history_entry_carries_the_fingerprint(self):
        got = []
        self.addCleanup(setattr, ripper.gui.queue, "add_history", ripper.gui.queue.add_history)
        ripper.gui.queue.add_history = got.append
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
        self.addCleanup(setattr, ripper.gui.queue, "media_fingerprint", ripper.gui.queue.media_fingerprint)
        ripper.gui.queue.media_fingerprint = lambda p, ohash=None: self._old_fp()
        item = {"site_compare": self._old_fp(), "url": "u", "opts": {}}
        result = self._run(app, item)
        self.assertEqual(result, ("Done", 0, "Done \u2713 - the site's copy is identical; kept the copy you had"))
        self.assertFalse(os.path.exists(self.new_final))  # the site's copy: dropped
        self.assertTrue(os.path.exists(self.final))  # yours: untouched
        self.assertFalse(os.path.isdir(self.work))  # the work dir: tidied
        self.assertEqual(item["infos"][0]["filepath"], self.final)
        self.assertNotIn("files", item)  # no history entry will be added for this

    def test_changed_lets_the_user_choose(self):
        self.addCleanup(setattr, ripper.gui.queue, "media_fingerprint", ripper.gui.queue.media_fingerprint)
        ripper.gui.queue.media_fingerprint = lambda p, ohash=None: self._old_fp(size=18, duration=101.0)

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
        self.addCleanup(setattr, ripper.gui.queue, "media_fingerprint", ripper.gui.queue.media_fingerprint)
        ripper.gui.queue.media_fingerprint = lambda p, ohash=None: self._old_fp(size=1)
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
        self.assertIs(ripper.paths.DEFAULTS["audiodesc"], False)  # sighted users keep today's behaviour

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
        self.assertIs(ripper.paths.DEFAULTS["allaudio"], False)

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
        real_run, real_tool = rr.subprocess.run, ripper.jobs.tool_path
        rr.subprocess.run = lambda *a, **k: self._Res(stdout=self._probe([
            {"codec_type": "video", "tags": {"language": "und"}},
            {"codec_type": "audio", "tags": {"language": "mi"}},
            {"codec_type": "audio", "tags": {}}]))
        ripper.jobs.tool_path = lambda name: "ffprobe" if name == "ffprobe" else None
        try:
            self.assertEqual(ripper.jobs._audio_langs(path), ["mi", ""])
        finally:
            rr.subprocess.run, ripper.jobs.tool_path = real_run, real_tool
            os.remove(path)

    def test_audio_langs_stays_silent_without_ffprobe(self):
        real_tool = ripper.tools.tool_path
        ripper.jobs.tool_path = lambda name: None
        try:
            self.assertEqual(ripper.jobs._audio_langs("whatever.mp4"), [])
        finally:
            ripper.jobs.tool_path = real_tool

    def test_the_mux_tags_each_audio_stream_with_its_own_language(self):
        d = tempfile.mkdtemp()
        video = os.path.join(d, "video.mp4"); open(video, "wb").close()
        extra = os.path.join(d, "video2.m4a"); open(extra, "wb").close()
        out = os.path.join(d, "final.mp4")
        probes = {video: self._probe([{"codec_type": "audio", "tags": {"language": "mi"}},
                                      {"codec_type": "audio", "tags": {"language": "und"}}]),
                  extra: self._probe([{"codec_type": "audio", "tags": {"language": "en"}}])}
        calls = []
        real_run, real_tool, real_popen = rr.subprocess.run, ripper.jobs.tool_path, ripper.jobs.popen

        def fake_run(a, **k):
            if a[0] == "ffprobe":
                return self._Res(stdout=probes.get(a[-1], "{}"))
            raise AssertionError("only ffprobe may run here")

        def fake_popen(a, **k):
            calls.append(list(a))
            open(a[-1], "wb").close()  # the mux "succeeds"
            return SimpleNamespace(args=list(a), returncode=0,
                                   communicate=lambda: ("", ""), poll=lambda: 0)

        rr.subprocess.run, ripper.jobs.tool_path, ripper.jobs.popen = fake_run, (
            lambda name: "ffprobe" if name == "ffprobe" else None), fake_popen
        try:
            ripper.jobs.mux_pack("ffmpeg", [video, extra], [], out, {})
        finally:
            rr.subprocess.run, ripper.jobs.tool_path, ripper.jobs.popen = real_run, real_tool, real_popen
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
        real_tool, real_popen = ripper.jobs.tool_path, ripper.jobs.popen

        def fake_popen(a, **k):
            calls.append(list(a))
            open(a[-1], "wb").close()
            return SimpleNamespace(args=list(a), returncode=0,
                                   communicate=lambda: ("", ""), poll=lambda: 0)

        ripper.jobs.tool_path, ripper.jobs.popen = (lambda name: None), fake_popen
        try:
            ripper.jobs.mux_pack("ffmpeg", [video], [], out, {})
        finally:
            ripper.jobs.tool_path, ripper.jobs.popen = real_tool, real_popen
        mux = calls[-1]
        i = mux.index("-metadata:s:a")
        self.assertEqual(mux[i + 1], "language=eng")  # the old blanket stamp, kept as fallback

    def test_the_mkvmerge_mux_also_keeps_each_tracks_language(self):
        d = tempfile.mkdtemp()
        media = os.path.join(d, "video.mp4"); open(media, "wb").close()
        out = os.path.join(d, "final.mkv")
        real_run, real_tracks, real_tool, real_popen = (
            rr.subprocess.run, ripper.jobs._mkv_tracks, ripper.jobs.tool_path, ripper.jobs.popen)
        ripper.jobs._mkv_tracks = lambda m, f: [{"id": 0, "type": "video"},
                                       {"id": 1, "type": "audio"},
                                       {"id": 2, "type": "audio"}]
        ripper.jobs.tool_path = lambda name: "ffprobe" if name == "ffprobe" else None
        calls = []

        def fake_run(a, **k):
            calls.append(list(a))
            return self._Res(stdout=self._probe([
                {"codec_type": "audio", "tags": {"language": "mi"}},
                {"codec_type": "audio"}]))

        def fake_popen(a, **k):
            calls.append(list(a))
            open(a[a.index("-o") + 1], "wb").close()  # mkvmerge "succeeds"
            return SimpleNamespace(args=list(a), returncode=0,
                                   communicate=lambda: ("", ""), poll=lambda: 0)

        rr.subprocess.run, ripper.jobs.popen = fake_run, fake_popen
        try:
            ripper.jobs.mux_mkvmerge("mkvmerge", [media], [], out, {})
        finally:
            rr.subprocess.run, ripper.jobs._mkv_tracks, ripper.jobs.tool_path, ripper.jobs.popen = (
                real_run, real_tracks, real_tool, real_popen)
        langs = [calls[-1][i + 1] for i, x in enumerate(calls[-1]) if x == "--language"]
        self.assertEqual(langs, ["0:und", "1:mi", "2:en"])

    def test_the_hosted_merge_tags_from_the_manifests_own_language(self):
        self.assertEqual(
            rr._audio_lang_args([{"lang": "mi"}, {"lang": "en-AU"}, {"lang": ""},
                                 {"lang": "und"}, {"role": "description"}]),
            ["-metadata:s:a:0", "language=mi", "-metadata:s:a:1", "language=en"])

    def test_the_generic_route_takes_every_subtitle_language(self):
        args = ripper.jobs.build_args("yt-dlp", "https://www.youtube.com/watch?v=abc",
                             dict(ripper.paths.DEFAULTS, subs=True))
        self.assertEqual(args[args.index("--sub-langs") + 1], "all,-live_chat")
        self.assertIn("--embed-subs", args)

class FinalRenameTests(unittest.TestCase):
    """1.4.5: the final .mrtmp -> finished rename can't be blocked into a hard fail.
    Martin's report (2026-12-21, RR on a USB drive): a fully successful SBS download and
    mux died at the rename with [WinError 5] Access is denied, was shown as "Can't save
    there - pick another folder in Settings" (wrong - the folder was fine) and a retry
    re-downloaded everything. The waits now escalate, a read-only destination is cleared,
    a rename that won't go is answered by a copy into place, and only a copy that fails
    too raises - RenameStuck, a RuntimeError, so the graceful Failed path sees it."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = d.name
        self.src = os.path.join(self.d, "ep.mrtmp.mkv")
        self.dest = os.path.join(self.d, "ep.mkv")
        open(self.src, "wb").write(b"muxed")

    class _OsWrap:
        """The real os module with a replace that blocks the first `blocks` calls."""

        def __init__(self, real, blocks):
            self._real, self.blocks, self.calls = real, blocks, 0

        def __getattr__(self, name):
            return getattr(self._real, name)

        def replace(self, src, dest):
            self.calls += 1
            if self.blocks > 0:
                self.blocks -= 1
                raise OSError(13, "Access is denied")
            return self._real.replace(src, dest)

    def _with_os(self, blocks):
        wrap = self._OsWrap(ripper.jobs.os, blocks)
        real = ripper.jobs.os
        ripper.jobs.os = wrap
        self.addCleanup(setattr, ripper.jobs, "os", real)
        return wrap

    def test_a_briefly_held_rename_waits_it_out(self):
        wrap = self._with_os(blocks=3)
        ripper.jobs._replace_when_free(self.src, self.dest, waits=[0, 0, 0, 0])
        self.assertTrue(os.path.isfile(self.dest))
        self.assertFalse(os.path.exists(self.src))
        self.assertEqual(wrap.calls, 4)  # three blocks, then the fourth try went through

    def test_a_read_only_destination_is_cleared_and_replaced(self):
        self._with_os(blocks=99)
        open(self.dest, "wb").write(b"old")
        os.chmod(self.dest, 0o444)  # read-only - the rename alone can't shift it
        self.addCleanup(os.chmod, self.dest, 0o666)  # let the temp dir clean up
        ripper.jobs._replace_when_free(self.src, self.dest, waits=[0])
        with open(self.dest, "rb") as f:
            self.assertEqual(f.read(), b"muxed")
        self.assertFalse(os.path.exists(self.src))

    def test_a_rename_that_never_frees_copies_into_place(self):
        self._with_os(blocks=99)
        ripper.jobs._replace_when_free(self.src, self.dest, waits=[0, 0])
        self.assertTrue(os.path.isfile(self.dest))
        with open(self.dest, "rb") as f:
            self.assertEqual(f.read(), b"muxed")
        self.assertFalse(os.path.exists(self.src), "the .mrtmp temp is gone once published")

    def test_a_copy_that_fails_too_raises_renamestuck_and_keeps_the_temp(self):
        self._with_os(blocks=99)
        real_copy = ripper.jobs.shutil.copyfile
        self.addCleanup(setattr, ripper.jobs.shutil, "copyfile", real_copy)

        def held(src, dest):
            raise OSError(13, "Access is denied")

        ripper.jobs.shutil.copyfile = held
        with self.assertRaises(ripper.jobs.RenameStuck) as ctx:
            ripper.jobs._replace_when_free(self.src, self.dest, waits=[0, 0])
        self.assertIn("Couldn't move the finished file into place", str(ctx.exception))
        self.assertTrue(os.path.isfile(self.src), "the finished file is kept for a retry")
        self.assertFalse(os.path.exists(self.dest))

    def test_the_stuck_rename_counts_as_a_filelock_for_the_auto_retry(self):
        self.assertTrue(ripper.jobs.filelock_hit(
            ["Couldn't move the finished file into place - another program kept holding "
             "it (often the antivirus scanning a fresh download): [WinError 5] "
             "Access is denied: some path"]))


class CbcResumeTests(unittest.TestCase):
    """1.4.5 Phase 2: a CDN connection that dies mid-segment leaves a short encrypted
    fragment in the work dir, and every plain retry then dies again with "Data must be
    padded to 16 byte boundary in CBC mode" - yt-dlp trusts the short file it finds
    (the 1.4.5 R&D probes against a local AES-128 HLS fixture). The recipe route now
    drops the short piece and retries the option once; the retry re-downloads just that
    fragment and resumes where it left off. The appended prefix (.part) and the .ytdl
    index must survive: deleting the .ytdl makes yt-dlp re-download the whole prefix."""

    def test_the_cbc_error_line_is_recognised(self):
        self.assertTrue(ripper.jobs.cbc_hit(
            ["ERROR: Data must be padded to 16 byte boundary in CBC mode"]))
        self.assertFalse(ripper.jobs.cbc_hit(["ERROR: HTTP Error 404: Not Found"]))

    def test_only_truncated_fragment_files_are_dropped(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        part = os.path.join(d, "video.mp4.part")
        with open(part, "wb") as f:
            f.write(b"x" * 106408)     # the appended plaintext prefix
        short = os.path.join(d, "video.mp4.part-Frag5")
        with open(short, "wb") as f:
            f.write(b"x" * 8778)       # truncated: not a 16-byte-block multiple
        whole = os.path.join(d, "video.mp4.part-Frag6")
        with open(whole, "wb") as f:
            f.write(b"x" * 27264)      # a complete encrypted fragment
        ytdl = os.path.join(d, "video.mp4.ytdl")
        with open(ytdl, "w") as f:
            f.write('{"downloader": {"current_fragment": {"index": 4}}}')
        other = os.path.join(d, "notes.txt")
        with open(other, "wb") as f:
            f.write(b"x" * 33)         # not a fragment file - untouched
        logs = []
        gone = ripper.jobs.tidy_short_fragments(d, logs.append)
        self.assertEqual(gone, 1)
        self.assertFalse(os.path.exists(short))
        for keep in (part, whole, ytdl, other):
            self.assertTrue(os.path.exists(keep), keep)
        self.assertEqual(len(logs), 1)
        self.assertIn("resumes where it left off", logs[0])

    def test_the_tidy_stays_silent_without_a_work_dir(self):
        self.assertEqual(ripper.jobs.tidy_short_fragments(
            os.path.join(tempfile.gettempdir(), "no-such-dir-rr-1445-cbc")), 0)


class OnlyNewTests(unittest.TestCase):
    """The queue-only-new preference: a show page queues only the episodes the
    history doesn't have, matched loosely enough to survive the ways the same
    episode's address gets written differently."""

    def test_an_address_is_recognised_loosely(self):
        keys = ripper.library._url_keys("HTTPS://WWW.ThreeNow.co.nz/shows/7-days/episode-5/mac_sh_1/mac_x/")
        self.assertEqual(keys, {"threenow.co.nz/shows/7-days/episode-5/mac_sh_1/mac_x",
                                "threenow.co.nz/shows/7-days/mac_sh_1/mac_x"})

    def test_a_youtube_address_keeps_its_video_id(self):
        # the video's id lives in the query, so the bare page address is not a key
        self.assertEqual(ripper.library._url_keys("https://www.youtube.com/watch?v=abc"),
                         {"youtube.com/watch?v=abc"})

    def test_unseen_episodes_skips_what_the_history_has(self):
        had = {"url": "https://www.threenow.co.nz/shows/7-days/episode-5/mac_sh_1/mac_x"}
        fresh = ["https://www.threenow.co.nz/shows/7-days/episode-5/mac_sh_1/mac_x",
                 "https://www.threenow.co.nz/shows/7-days/episode-5/mac_sh_1/mac_x?token=1",
                 "https://www.threenow.co.nz/shows/7-days/episode-6/mac_sh_1/mac_y"]
        kept, skipped = ripper.library.unseen_episodes(fresh, history=[had])
        self.assertEqual(kept, [fresh[2]])
        self.assertEqual(skipped, 2)

    def test_unseen_episodes_reads_the_saved_history(self):
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        os.close(fd)
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"url": "https://www.tvnz.co.nz/shows/x/episodes/s1e1"}) + "\n")
        real = ripper.library.load_history
        ripper.library.load_history = lambda: [json.loads(line) for line in open(path, encoding="utf-8")]
        try:
            kept, skipped = ripper.library.unseen_episodes([
                "https://www.tvnz.co.nz/shows/x/episodes/s1e1",
                "https://www.tvnz.co.nz/shows/x/episodes/s1e2"])
        finally:
            ripper.library.load_history = real
            os.remove(path)
        self.assertEqual(kept, ["https://www.tvnz.co.nz/shows/x/episodes/s1e2"])
        self.assertEqual(skipped, 1)

    def test_the_switch_off_leaves_everything(self):
        app = object.__new__(rr.App)
        app.log = lambda t: None
        urls = ["https://a/1", "https://a/2"]
        kept, skipped = app._only_new(urls, {"onlynew": False})
        self.assertEqual((kept, skipped), (urls, 0))

class OnlyNewWiringTests(unittest.TestCase):
    """The queue-only-new preference's wiring: the terminal-episode address fix, and
    the filter present in every show-page/playlist branch that expands episodes."""

    def test_terminal_episode_urls_are_not_collapsed(self):
        # .../episode-N as the LAST segment is a real address: two such episodes must
        # not share a history key (the old regex stripped it, both collapsed to the
        # show URL, and real episodes were skipped as 'already in your history')
        hist = [{"url": "https://example.com/show/episode-1"}]
        kept, skipped = ripper.library.unseen_episodes(["https://example.com/show/episode-2"], hist)
        self.assertEqual(kept, ["https://example.com/show/episode-2"])
        self.assertEqual(skipped, 0)
        # the ThreeNow two-spelling match still works: same episode without its
        # episode-N step is still recognised as had
        hist2 = [{"url": "https://www.threenow.co.nz/shows/s/episode-5/mac_sh_9/mac_55"}]
        kept2, _ = ripper.library.unseen_episodes(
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
        targets = _patch_owners(name)
        saved = [(o, a, getattr(o, a)) for o, a in targets]
        self.addCleanup(lambda: [setattr(o, a, v) for o, a, v in saved])
        for o, a in targets:
            setattr(o, a, value)
        return targets

    def _keys_file(self, kids):
        p = os.path.join(self.tmp, "keys.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({k: {"key": "ab" * 16} for k in kids}, f)
        self._patch("_keys_cache_file", lambda: p)

    def _ffmpeg(self):
        """A fake decrypt: writes the merged file, remembers the argument list."""
        self._patch("tool_path", lambda name: "ffmpeg.exe" if name == "ffmpeg" else None)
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
            piece = body[a:a + rr.CRAWL_CHUNK]
            if cut and a == 0 and len(piece) > cut:
                piece = piece[:cut]  # the cut lands mid-slice
            return SliceResp(206, {"Content-Range": "bytes %d-%d/%d"
                                   % (a, a + len(piece) - 1, len(body))}, piece)
        site.served = served
        self._patch("open_site", site)
        self._patch("_segment_retry_wait", lambda e: 0)
        return site

    def test_a_small_segment_lands_in_one_slice(self):
        site = self._server(seg=b"0123456789")
        dst = os.path.join(self.tmp, "seg.m4s")
        self.assertTrue(rr._fetch_slice("https://cdn/v/seg1.m4f", "https://cdn/", dst))
        with open(dst, "rb") as f:
            self.assertEqual(f.read(), b"0123456789")
        self.assertFalse(os.path.exists(dst + ".part"))  # the scratch is spent
        self.assertEqual([r for _u, r in site.served], ["bytes=0-%d" % (rr.CRAWL_CHUNK - 1)])

    def test_a_cut_mid_slice_is_banked_and_confirmed(self):
        """The proof the whole feature rides on: a long transfer cut banks what it
        delivered, an open-ended confirm finishes the rest, and a 416 says the
        part already holds the whole segment."""
        seg = b"y" * 300
        site = self._server(seg=seg, cut=100)
        dst = os.path.join(self.tmp, "seg.m4s")
        self.assertTrue(rr._fetch_slice("https://cdn/v/seg2.m4f", "https://cdn/", dst))
        with open(dst, "rb") as f:
            self.assertEqual(f.read(), seg)
        self.assertEqual([r for _u, r in site.served],
                         ["bytes=0-%d" % (rr.CRAWL_CHUNK - 1),  # the cut
                          "bytes=100-",  # the open-ended confirm
                          "bytes=300-%d" % (rr.CRAWL_CHUNK + 299)])  # 416: all here

    def test_a_part_file_resumes_its_segment(self):
        part = os.path.join(self.tmp, "seg.m4s.part")
        with open(part, "wb") as f:
            f.write(b"head-")
        site = self._server(seg=b"head-and-tail")
        dst = os.path.join(self.tmp, "seg.m4s")
        self.assertTrue(rr._fetch_slice("https://cdn/v/seg3.m4f", "https://cdn/", dst))
        with open(dst, "rb") as f:
            self.assertEqual(f.read(), b"head-and-tail")
        self.assertEqual(site.served[0][1], "bytes=5-%d" % (rr.CRAWL_CHUNK + 4))

    def test_a_server_that_ignores_the_range_restarts_the_part(self):
        part = os.path.join(self.tmp, "seg.m4s.part")
        with open(part, "wb") as f:
            f.write(b"stale-bytes")
        self._server(seg=b"fresh", ignore_range=True)
        dst = os.path.join(self.tmp, "seg.m4s")
        self.assertTrue(rr._fetch_slice("https://cdn/v/seg4.m4f", "https://cdn/", dst))
        with open(dst, "rb") as f:
            self.assertEqual(f.read(), b"fresh")

    def test_a_416_on_a_fresh_part_still_finishes(self):
        """A 416 with nothing banked: the resource is empty - an empty segment file
        keeps the concat honest rather than failing the crawl."""
        self._server(seg=b"")
        dst = os.path.join(self.tmp, "seg.m4s")
        self.assertTrue(rr._fetch_slice("https://cdn/v/seg5.m4f", "https://cdn/", dst))
        self.assertTrue(os.path.isfile(dst))

    def test_a_stop_between_slices_stops(self):
        self._server(seg=b"z" * 300, cut=100)
        dst = os.path.join(self.tmp, "seg.m4s")
        self.assertFalse(rr._fetch_slice("https://cdn/v/seg6.m4f", "https://cdn/", dst,
                                         should_stop=lambda: True))
        self.assertFalse(os.path.exists(dst))  # the part waits for the next run

    def test_the_crawl_lands_the_episode(self):
        site = self._server()
        self._keys_file([KID.hex()])
        runs = self._ffmpeg()
        rows, logs = [], []
        got = rr._slice_crawl(MPD_URL, MPD, "https://www.tvnz.co.nz/show", self.work,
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
        got = rr._slice_crawl(MPD_URL, MPD, "https://www.tvnz.co.nz/show", self.work,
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
        got = rr._slice_crawl(MPD_URL, MPD, "https://www.tvnz.co.nz/show", self.work,
                              log=lambda t: None)
        self.assertEqual(got, [os.path.join(self.work, "video.mp4")])
        self.assertNotIn("-decryption_key", runs[0])

    def test_a_lost_segment_fails_the_crawl_honestly(self):
        def dying(req, timeout=None, *a, **kw):
            raise urllib.error.URLError("connection reset")
        self._server()
        self._keys_file([KID.hex()])
        self._ffmpeg()
        self._patch("open_site", dying)
        logs = []
        got = rr._slice_crawl(MPD_URL, MPD, "https://www.tvnz.co.nz/show", self.work,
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
        targets = _patch_owners(name)
        saved = [(o, a, getattr(o, a)) for o, a in targets]
        self.addCleanup(lambda: [setattr(o, a, v) for o, a, v in saved])
        for o, a in targets:
            setattr(o, a, value)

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
        self._patch("_api_json", fake_api)
        self.assertEqual(ripper.nz.threenow_air_dates("179659"),
                         {"v1": "2026-12-20", "v2": "2026-12-05"})

        def dead(url, headers=None, timeout=15):
            raise urllib.error.URLError("no connection")
        self._patch("_api_json", dead)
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
        self._patch("threenow_air_dates", lambda sid, log=None: {"mac_111": self.FUTURE})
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
        self._patch("threenow_air_dates", lambda sid, log=None: {"mac_111": self.PAST})
        self._recording_save()
        keep, note = app._watch_hold_unaired({"watch": "The Blame"}, "179659", self._eps())
        self.assertEqual(keep, self._eps())  # aired: queued like any other episode
        self.assertEqual(note, "")
        self.assertNotIn("expect_air", entry)  # the wait is over, the note is gone

    def test_a_manual_queue_takes_them_all(self):
        entry = {"url": "https://www.threenow.co.nz/shows/the-blame/mac_sh_179659", "name": "The Blame"}
        app, _logs = self._app([entry])
        hits = []
        self._patch("threenow_air_dates", lambda sid, log=None: hits.append(sid) or {"mac_111": self.FUTURE})
        keep, note = app._watch_hold_unaired({}, "179659", self._eps())
        self.assertEqual(keep, self._eps())  # a manual queue downloads the lot, dated or not
        self.assertEqual(note, "")
        self.assertEqual(hits, [])  # it doesn't even ask for the air dates

    def test_no_readable_dates_changes_nothing(self):
        entry = {"url": "https://www.threenow.co.nz/shows/the-blame/mac_sh_179659", "name": "The Blame"}
        app, _logs = self._app([entry])
        self._patch("threenow_air_dates", lambda sid, log=None: {})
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
        loaded = ripper.library.load_watch()
        self.assertEqual(loaded, old)  # an entry from before air dates, exactly as it was
        loaded[0]["expect_air"] = {"ep": "mac_1", "date": self.FUTURE, "label": "S02E01 - Y"}
        ripper.library.save_watch(loaded)
        self.assertEqual(ripper.library.load_watch()[0]["expect_air"]["date"], self.FUTURE)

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
        self.assertTrue(ripper.jobs.phase_explain("Waiting for the next episode"))
        src = _rr_src()
        self.assertIn("keep, note = self._watch_hold_unaired(o, m.group(2), eps)", src)
        hold_at = src.index("keep, note = self._watch_hold_unaired(")
        only_at = src.index('urls, _skipped = self._only_new([u for _, u, _, _ in keep], o)', hold_at)
        queue_at = src.index("self._queue_after(iid, urls)", only_at)
        three_at = src.index("eps = threenow_show_episodes(m.group(2), m.group(1), self.log)")
        self.assertTrue(three_at < hold_at < only_at < queue_at)  # hold first, then the
        # queue-only-new filter, then queue what's left
        self.assertIn("watch_next_text(w, daily, age)", src)  # Next check column: the air day...
        self.assertIn('"Next check"', src)
        self.assertEqual(
            ripper.library.watch_next_text({"expect_air": {"date": self.FUTURE}}, True, 0),
            "When it airs, %s" % ripper.nz._pretty_day(self.FUTURE))  # ...says when it airs


class _FakeTree:
    """Just enough of a ttk.Treeview for the history and watch fills."""

    def __init__(self):
        self.rows = []

    def delete(self, *a):
        self.rows = []

    def insert(self, parent, index, iid=None, values=()):
        self.rows.append((iid, tuple(values)))

    def get_children(self):
        return [iid for iid, _ in self.rows]

    def selection(self):
        return []


class _Recorder:
    """A tk.StringVar-shaped stand-in that remembers what was set."""

    def __init__(self):
        self.value = ""

    def set(self, v):
        self.value = v

    def get(self):
        return self.value


class LeavingSoonTests(unittest.TestCase):
    """The leaving-soon view (1.4.1 task 2), built on the services' own episode
    listings: the watch checks record what each show's service says about its
    episodes' leaving dates - TVNZ+ and ThreeNow from the episode details the app
    resolves anyway, SBS from one catalogue read per check - and the Watch tab lists
    the ones that leave within the setting's days and aren't downloaded yet (soonest
    first), with a Get them now button that queues them the way the watch check
    would. A show the site gives no dates for simply never appears. Downloads still
    record their leaving date for the History tab's Leaves column."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="leavingsoon-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _patch(self, name, value):
        targets = _patch_owners(name)
        saved = [(o, a, getattr(o, a)) for o, a in targets]
        self.addCleanup(lambda: [setattr(o, a, v) for o, a, v in saved])
        for o, a in targets:
            setattr(o, a, value)

    def _archive(self, lines=()):
        """A live archive.txt for the downloaded-already checks."""
        p = os.path.join(self.tmp, "archive.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write("".join(l + "\n" for l in lines))
        self._patch("ARCHIVE_FILE", p)

    def _app(self, watch=(), history=()):
        """A windowless App carrying the leaving-soon machinery, with fake trees."""
        logs = []
        app = SimpleNamespace(history=list(history), watch=list(watch), logs=logs, log=logs.append,
                              ui=lambda f: f(), queued=[], items={},
                              v={"expiring_days": SimpleNamespace(get=lambda: "7")})
        app.saved_watch = []
        self._archive()
        self._patch("save_watch_async", lambda items: app.saved_watch.append(json.loads(json.dumps(items))))
        app.h_tree, app.w_tree, app.l_tree = _FakeTree(), _FakeTree(), _FakeTree()
        app.h_term = SimpleNamespace(get=lambda: "")
        app.h_count, app.l_count = _Recorder(), _Recorder()
        app.l_states = []
        app.l_get = SimpleNamespace(state=lambda states: app.l_states.extend(states))
        app._enqueue = lambda url, o, label=None, extra=None: app.queued.append((url, o))
        app.opts = lambda: {"outdir": self.tmp}
        app._summary = lambda: None
        app._sort_state = {}  # nothing sorted yet: the fills' re-sort is a no-op
        for m in ("_fill_history", "_fill_watch", "_fill_leaving", "_get_leaving",
                  "_watch_leaving", "_finished_file", "_resort", "_watch_opts"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        return app

    @staticmethod
    def _st():
        st = SimpleNamespace()
        st.status = lambda *a, **k: None
        return st

    def _recipe_app(self, out, watch=(), archive_lines=()):
        """An app that can run _recipe_prepare against a canned yt-dlp answer."""
        self._archive(archive_lines)
        logs = []
        app = SimpleNamespace(q=SimpleNamespace(put=lambda *a: None), ui=lambda f: f(),
                              watch=list(watch), _leaving_map={}, stop_flag=False)
        app.logs = logs
        app.log = logs.append
        app._capture = lambda args, cwd=None: (0, out, "")
        app._only_new = lambda urls, o: (urls, 0)
        app._queue_after = lambda iid, urls: app.logs.append("expanded %d" % len(urls))
        app._fill_watch = lambda: None  # the real one needs the watch tab's trees
        for m in ("_recipe_prepare", "_sbs_leaving_map", "_watch_leaving"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        return app

    def test_the_days_setting_falls_back_to_7_when_it_is_junk(self):
        ds = ripper.library.days_setting
        self.assertEqual(ds("7"), 7)
        self.assertEqual(ds("14"), 14)
        self.assertEqual(ds("0"), 0)      # 0 = never: the view stays empty
        self.assertEqual(ds(" 7 "), 7)    # a hand-edited file's padding
        self.assertEqual(ds(""), 7)       # blank
        self.assertEqual(ds("soon"), 7)   # junk
        self.assertEqual(ds("-3"), 7)     # negative is junk too
        self.assertEqual(ds(None), 7)

    def test_expiring_soon_lists_the_window_soonest_first(self):
        now = 1800000000
        h = [{"url": "u0", "expires": now},              # leaves right now: in
             {"url": "u1", "expires": now + 3600},
             {"url": "u3", "expires": now + 2 * 86400},
             {"url": "u6", "expires": now + 7 * 86400},  # the window's last day: in
             {"url": "u8", "expires": now + 8 * 86400},  # past the window: out
             {"url": "up", "expires": now - 3600},       # already gone: out
             {"url": "un"},                              # a pre-1.4.1 entry, no date: out
             {"url": "us", "expires": "tomorrow"},       # a date that isn't one: out
             {"url": "ub", "expires": True},             # still not a date: out
             "not a dict"]
        ls = lambda days: [e["url"] for e in ripper.library.expiring_soon(h, days, now=now)]
        self.assertEqual(ls("7"), ["u0", "u1", "u3", "u6"])  # soonest first
        self.assertEqual(ls("2"), ["u0", "u1", "u3"])        # a tighter window
        self.assertEqual(ls("0"), [])                        # 0 = never
        self.assertEqual(ls("junk"), ["u0", "u1", "u3", "u6"])  # junk days means 7
        self.assertEqual(ls("30"), ["u0", "u1", "u3", "u6", "u8"])

    def test_a_finished_download_records_its_leaving_date_and_watch_show(self):
        f = os.path.join(self.tmp, "ep.mp4")
        open(f, "wb").close()
        saved = []
        self._patch("add_history", lambda entry: saved.append(dict(entry)))
        app = self._app()
        app._finished_file("i1", {"url": "https://iview.xxx/ep1", "title": "Show S01E01",
                                  "files": [f], "opts": {"watch": "Show"}, "expires": 1893456000})
        self.assertEqual(saved[0]["expires"], 1893456000)
        self.assertEqual(saved[0]["watch"], "Show")
        app._finished_file("i2", {"url": "https://iview.xxx/ep2", "title": "Other", "files": [f], "opts": {}})
        self.assertNotIn("expires", saved[1])  # no date from the site: none is recorded
        self.assertNotIn("watch", saved[1])    # a plain queue download: no watch show either

    def test_the_history_tab_still_shows_when_an_episode_leaves(self):
        now = time.time()
        h = [{"url": "u1", "title": "A", "site": "SBS On Demand", "expires": now + 3600},
             {"url": "u2", "title": "B", "site": "10"}]
        app = self._app(history=h)
        app._fill_history()
        self.assertEqual(app.h_count.value, "2 download(s)")  # newest first, everything
        self.assertEqual(app.h_tree.rows[0][1][4], "")  # no date from the site: blank, still listed
        self.assertEqual(app.h_tree.rows[1][1][4], ripper.library.leaving_day(now + 3600))

    def test_a_watch_check_merges_what_it_learned_about_leaving_episodes(self):
        w = {"url": "https://www.tvnz.co.nz/shows/x", "name": "X", "last": "never", "got": 0}
        app = self._app(watch=[w])
        now = time.time()
        app._watch_leaving("X", [{"aid": "tvnz v1", "url": "u1", "title": "Ep 1", "expires": now + 3600},
                                 {"aid": "tvnz v2", "url": "u2", "title": "Ep 2", "expires": now + 2 * 86400},
                                 {"aid": "tvnz v3", "url": "u3", "title": "Ep 3", "expires": now - 3600}])
        self.assertEqual([r["aid"] for r in w["leaving"]], ["tvnz v1", "tvnz v2"])  # soonest first, gone dropped
        app._watch_leaving("X", [{"aid": "tvnz v1", "url": "u1", "title": "Ep 1", "expires": now + 5 * 86400},
                                 {"aid": "tvnz v4", "url": "u4", "title": "Ep 4", "expires": now + 3600}])
        self.assertEqual([r["aid"] for r in w["leaving"]], ["tvnz v4", "tvnz v2", "tvnz v1"])
        self.assertEqual(w["leaving"][2]["expires"], now + 5 * 86400)  # the re-check refreshed the date
        app._watch_leaving("Other", [{"aid": "t v9", "url": "u9", "title": "E", "expires": now + 3600}])
        self.assertEqual(len(app.saved_watch), 3)  # every merge is saved
        self.assertEqual([r["aid"] for r in w["leaving"]], ["tvnz v4", "tvnz v2", "tvnz v1"])
        junk = self._app(watch=[{"url": "https://www.tvnz.co.nz/shows/x", "name": "X",
                                 "last": "never", "got": 0}])
        junk._watch_leaving("X", [{"aid": "", "expires": now + 3600}, "nope", {"aid": "v", "expires": "soon"}])
        self.assertEqual(junk.watch[0].get("leaving"), [])  # a record without a real date never lands

    def test_the_leaving_soon_view_lists_what_hasnt_been_downloaded_soonest_first(self):
        now = time.time()
        w = [{"url": "https://www.sbs.com.au/ondemand/tv-series/the-dry", "name": "The Dry",
              "last": "never", "got": 0,
              "leaving": [{"aid": "sbs 111", "url": "https://www.sbs.com.au/ondemand/video/111",
                           "title": "S1 E1 - Soon", "expires": now + 3600},
                          {"aid": "sbs 444", "url": "https://www.sbs.com.au/ondemand/video/444",
                           "title": "S1 E2 - Got it", "expires": now + 2 * 86400},
                          {"aid": "sbs 222", "url": "https://www.sbs.com.au/ondemand/video/222",
                           "title": "S1 E3 - Later", "expires": now + 7 * 86400},
                          {"aid": "sbs 333", "url": "https://www.sbs.com.au/ondemand/video/333",
                           "title": "S1 E4 - Far off", "expires": now + 20 * 86400},
                          {"aid": "sbs 555", "url": "https://www.sbs.com.au/ondemand/video/555",
                           "title": "S1 E5 - Already gone", "expires": now - 3600},
                          {"aid": "sbs 666", "url": "https://www.sbs.com.au/ondemand/video/666",
                           "title": "S1 E6 - No date from the site"}]}]
        app = self._app(watch=w)
        self._archive(["sbs 444"])  # one of the episodes is already on the drive
        app._fill_leaving()
        # in the window, not downloaded: listed; the rest (archive, far off, gone,
        # no date) never make the list
        self.assertEqual([r[1][1] for r in app.l_tree.rows], ["S1 E1 - Soon", "S1 E3 - Later"])
        self.assertEqual(app.l_count.value, "2 leaving soon")
        self.assertEqual(app.l_states, ["!disabled"])
        first = app.l_tree.rows[0][1]
        self.assertEqual(first[0], "The Dry")
        self.assertEqual(first[2], "SBS On Demand")
        self.assertEqual(first[3], ripper.library.leave_text(now + 3600))
        self.assertEqual(app.l_rows[0][1], "The Dry")

    def test_get_them_now_queues_only_the_missing_ones_the_show_way(self):
        now = time.time()
        leaving = [{"aid": "sbs 111", "url": "https://www.sbs.com.au/ondemand/video/111",
                    "title": "S1 E1", "expires": now + 3600},
                   {"aid": "sbs 222", "url": "https://www.sbs.com.au/ondemand/video/222",
                    "title": "S1 E2", "expires": now + 2 * 86400},
                   {"aid": "sbs 333", "url": "https://www.sbs.com.au/ondemand/video/333",
                    "title": "S1 E3", "expires": now + 3 * 86400}]
        w = [{"url": "https://www.sbs.com.au/ondemand/tv-series/the-dry", "name": "The Dry",
              "match": "S1 ", "last": "never", "got": 0, "leaving": leaving}]
        app = self._app(watch=w)
        self._archive(["sbs 222"])
        app.items = {"i9": {"url": "https://www.sbs.com.au/ondemand/video/333", "status": "Queued"}}
        app._fill_leaving()
        app._get_leaving()
        self.assertEqual([u for u, _o in app.queued],
                         ["https://www.sbs.com.au/ondemand/video/111"])  # 222 is in the archive, 333 already queued
        url, o = app.queued[0]
        self.assertEqual(o["watch"], "The Dry")
        self.assertEqual(o["match"], "S1 ")  # the show's own watch options
        self.assertTrue(o["archive"] and o["playlist"])
        self.assertEqual(app.logs, ["Get them now: queued 1 episode(s) the site drops soon."])
        picked = self._app(watch=w)  # a selection queues just those rows (after the archive check)
        picked.items = {}
        picked._fill_leaving()
        picked.l_tree = SimpleNamespace(selection=lambda: ["0", "2"])
        picked._get_leaving()
        self.assertEqual([u for u, _o in picked.queued],
                         ["https://www.sbs.com.au/ondemand/video/111",
                          "https://www.sbs.com.au/ondemand/video/333"])
        allgot = self._app(watch=w)  # everything already had: it says so instead of queueing nothing
        allgot._fill_leaving()
        self._archive(["sbs 111", "sbs 222", "sbs 333"])
        allgot._get_leaving()
        self.assertEqual(allgot.queued, [])
        self.assertEqual(allgot.logs[-1],
                         "Get them now: nothing to queue - they're downloaded or already in the queue.")

    def test_get_them_now_reads_the_archive_once(self):
        now = time.time()
        leaving = [{"aid": "sbs 111", "url": "https://www.sbs.com.au/ondemand/video/111",
                    "title": "S1 E1", "expires": now + 3600},
                   {"aid": "sbs 222", "url": "https://www.sbs.com.au/ondemand/video/222",
                    "title": "S1 E2", "expires": now + 2 * 86400},
                   {"aid": "sbs 333", "url": "https://www.sbs.com.au/ondemand/video/333",
                    "title": "S1 E3", "expires": now + 3 * 86400}]
        w = [{"url": "https://www.sbs.com.au/ondemand/tv-series/the-dry", "name": "The Dry",
              "match": "", "last": "never", "got": 0, "leaving": leaving}]
        app = self._app(watch=w)
        self._archive(["sbs 222"])
        app.items = {}
        app._fill_leaving()
        calls = []
        real = ripper.library.archive_set

        def counted():
            calls.append(1)
            return real()

        self._patch("archive_set", counted)
        app._get_leaving()
        self.assertEqual(len(calls), 1, "Get them now read the archive more than once")
        self.assertEqual([u for u, _o in app.queued],
                         ["https://www.sbs.com.au/ondemand/video/111",
                          "https://www.sbs.com.au/ondemand/video/333"])

    def test_a_watch_row_notes_its_own_leaving_episodes(self):
        now = time.time()
        w = [{"url": "https://www.sbs.com.au/ondemand/tv-series/the-dry", "name": "The Dry",
              "last": "2026-12-10 09:00", "got": 0,
              "leaving": [{"aid": "sbs 111", "url": "u1", "title": "E1", "expires": now + 3600},
                          {"aid": "sbs 222", "url": "u2", "title": "E2", "expires": now + 3600},
                          {"aid": "sbs 333", "url": "u3", "title": "E3", "expires": now - 3600}]},
             {"url": "https://www.tvnz.co.nz/shows/q", "name": "Quiet", "last": "never", "got": 0}]
        app = self._app(watch=w)
        self._archive(["sbs 222"])
        app._fill_watch()
        last0 = app.w_tree.rows[0][1][3]
        self.assertTrue(last0.startswith("2026-12-10 09:00"))
        self.assertTrue(last0.endswith(" - 1 leaves soon"))  # only the one still to grab counts
        self.assertNotIn("soon", app.w_tree.rows[1][1][3])   # nothing of Quiet's is leaving
        both = self._app(watch=[{"url": "https://s/z", "name": "Both", "last": "never", "got": 0,
                                 "expect_air": {"date": "2027-01-02"},
                                 "leaving": [{"aid": "x 1", "url": "u", "title": "E", "expires": now + 3600}]}])
        both._fill_watch()
        self.assertEqual(both.w_tree.rows[0][1][3], "never - 1 leaves soon")   # badge stays on Last checked
        self.assertEqual(both.w_tree.rows[0][1][5], "When it airs, Sat 02 Jan")  # ...the air day is Next check

    def test_the_badge_wording_pluralises(self):
        lb = ripper.library.leave_badge
        self.assertEqual(lb(0), "")
        self.assertEqual(lb(1), " - 1 leaves soon")
        self.assertEqual(lb(2), " - 2 leave soon")

    def test_the_leaving_column_reads_plainly(self):
        lt = ripper.library.leave_text
        day = time.mktime(time.strptime("2026-12-16 10:00", "%Y-%m-%d %H:%M"))
        lbl = lambda t: time.strftime("%a %d %b", time.localtime(t))
        self.assertEqual(lt(day + 3 * 86400, now=day), "%s - in 3 days" % lbl(day + 3 * 86400))
        self.assertEqual(lt(day + 2 * 3600, now=day), "%s - today" % lbl(day + 2 * 3600))
        self.assertEqual(lt(day + 26 * 3600, now=day),
                         "%s - tomorrow" % lbl(day + 26 * 3600))  # the day after, whatever the clock
        self.assertEqual(lt(day - 3600, now=day), "%s - today" % lbl(day - 3600))  # earlier today: still here
        self.assertEqual(lt(day - 26 * 3600, now=day), "%s - gone" % lbl(day - 26 * 3600))

    def test_the_service_column_names_the_service(self):
        sl = ripper.library.service_label
        self.assertEqual(sl("https://www.sbs.com.au/ondemand/video/123"), "SBS On Demand")
        self.assertEqual(sl("https://iview.abc.net.au/video/CH123"), "ABC iView")
        self.assertEqual(sl("https://10.com.au/neighbours/season-42"), "10")
        self.assertEqual(sl("https://7plus.com.au/HAAW?episode-id=HAAW39-702"), "7plus")
        self.assertEqual(sl("https://www.9now.com.au/the-block/season-22/episode-50"), "9Now")
        self.assertEqual(sl("https://www.tvnz.co.nz/shows/x"), "TVNZ+")
        self.assertEqual(sl("https://www.threenow.co.nz/shows/the-blame"), "ThreeNow")

    def test_the_setting_survives_a_140_settings_file_and_the_setup_zip(self):
        self.assertEqual(ripper.paths.DEFAULTS["expiring_days"], "7")
        p = os.path.join(self.tmp, "settings.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"mode": "Video", "quality": "1080p", "template": "Title", "cfg_ver": "2"}, f)
        self._patch("SETTINGS_FILE", p)
        self.assertEqual(ripper.paths.load_settings()["expiring_days"], "7")  # a 1.4.0 file without the key
        self._patch("BASE_DIR", self.tmp)
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"expiring_days": "9"}, f)
        z = os.path.join(self.tmp, "setup.zip")
        self.assertGreaterEqual(ripper.update.export_setup(z), 1)
        os.remove(p)
        ripper.update.import_setup(z)
        self.assertEqual(ripper.paths.load_settings()["expiring_days"], "9")  # it travels in the setup zip

    def test_the_failed_row_warns_inside_the_setting_window(self):
        ln = ripper.library.leaving_note
        now = 1800000000
        self.assertEqual(ln(now + 3600, "7", now=now),
                         " (leaves %s)" % ripper.library.leaving_day(now + 3600))
        self.assertEqual(ln(now + 7 * 86400, "7", now=now), "")   # the window's edge is outside the warning
        self.assertEqual(ln(now + 8 * 86400, "7", now=now), "")
        self.assertEqual(ln(now + 3600, "0", now=now), "")        # 0 = never warns
        self.assertEqual(ln(now + 3600, "junk", now=now), ln(now + 3600, "7", now=now))
        self.assertEqual(ln("tomorrow", "7", now=now), "")        # not a date: no warning
        self.assertEqual(ln(None, "7", now=now), "")
        self.assertEqual(ln(True, "7", now=now), "")

    def test_the_sbs_check_learns_the_leaving_dates_from_the_catalogue(self):
        now = time.time()
        calls = []

        def fake_leaving(kind, slug, log=None):
            calls.append((kind, slug))
            return {"1112223334444": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 3 * 86400)),
                    "2222223334444": "2030-01-01T00:00:00Z"}  # beyond the window: not collected

        self._patch("sbs_leaving", fake_leaving)
        logs = []
        app = SimpleNamespace(logs=logs, _leaving_map={})
        app.log = logs.append
        app._sbs_leaving_map = rr.App._sbs_leaving_map.__get__(app)
        app._sbs_leaving_map("The Dry", "https://www.sbs.com.au/ondemand/tv-series/the-dry",
                             ["https://www.sbs.com.au/ondemand/video/1112223334444",
                              "https://www.sbs.com.au/ondemand/video/8882223334444"],
                             {"expiring_days": "7"})
        self.assertEqual(calls, [("tv-series", "the-dry")])  # one search and one catalogue read
        self.assertEqual(list(app._leaving_map["The Dry"]),
                         ["https://www.sbs.com.au/ondemand/video/1112223334444"])
        quiet = SimpleNamespace(logs=[])
        quiet.log = quiet.logs.append
        quiet._sbs_leaving_map = rr.App._sbs_leaving_map.__get__(quiet)
        quiet._sbs_leaving_map("X", "https://www.sbs.com.au/ondemand/video/1112223334444", [], {"expiring_days": "7"})
        self.assertEqual(quiet.logs, [])  # not a show page (or no video addresses): no read at all
        broken = SimpleNamespace(logs=[], _leaving_map={})
        broken.log = broken.logs.append
        broken._sbs_leaving_map = rr.App._sbs_leaving_map.__get__(broken)
        self._patch("sbs_leaving", lambda kind, slug, log=None: (_ for _ in ()).throw(OSError("down")))
        broken._sbs_leaving_map("X", "https://www.sbs.com.au/ondemand/tv-series/the-dry",
                                ["https://www.sbs.com.au/ondemand/video/1112223334444"], {"expiring_days": "7"})
        self.assertTrue(any("leaving dates" in l for l in broken.logs))
        self.assertNotIn("X", broken._leaving_map)  # a failed read leaves the show simply unlisted

    def test_a_watch_child_records_its_leaving_date_when_it_is_processed(self):
        now = time.time()
        details = {"id": "ep-1", "title": "The Blame S01E01", "extractor_key": "TVNZ",
                   "webpage_url": "https://www.tvnz.co.nz/player/tvepisode/ep-1",
                   "expiry_date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 2 * 86400))}
        w = [{"url": "https://www.tvnz.co.nz/shows/the-blame", "name": "The Blame", "last": "never", "got": 0}]
        self._patch("nz_resolve", lambda site, url, log=None: {"fname": "The Blame S01E01.mp4",
                                                               "info": details})
        app = self._recipe_app("", watch=w)
        o = dict(ripper.paths.DEFAULTS, outdir=self.tmp, archive=True, watch="The Blame", onlynew=False)
        item = {"url": details["webpage_url"], "opts": o}
        res = app._recipe_prepare("yt-dlp", "i1", item, ("tvnz.co.nz", {"name": "TVNZ+"}), None, self._st())
        self.assertIsNone(res)  # it went on to download
        self.assertEqual(item["expires"], ripper.library.expiry_of({"expiry_date": details["expiry_date"]}))
        self.assertEqual([r["aid"] for r in w[0]["leaving"]], ["tvnz ep-1"])
        rec = w[0]["leaving"][0]
        self.assertEqual(rec["url"], details["webpage_url"])
        self.assertEqual(rec["title"], "The Blame S01E01")
        self.assertEqual(rec["expires"], item["expires"])
        archived = self._recipe_app("", watch=w, archive_lines=["tvnz ep-1"])
        item2 = {"url": details["webpage_url"], "opts": dict(o)}
        res = archived._recipe_prepare("yt-dlp", "i1", item2, ("tvnz.co.nz", {"name": "TVNZ+"}),
                                       None, self._st())
        self.assertEqual(res, ("Done", 0, "Skipped (archive)"))
        self.assertEqual([r["aid"] for r in w[0]["leaving"]], ["tvnz ep-1"])  # recorded all the same

    def test_an_sbs_child_takes_its_leaving_date_from_the_catalogue_read(self):
        now = time.time()
        details = {"id": "777", "title": "The Dry S01E01", "extractor_key": "SBS",
                   "webpage_url": "https://www.sbs.com.au/ondemand/video/777"}
        out = "The Dry S01E01.mp4\n" + json.dumps(details) + "\n"
        w = [{"url": "https://www.sbs.com.au/ondemand/tv-series/the-dry", "name": "The Dry",
              "last": "never", "got": 0}]
        app = self._recipe_app(out, watch=w)
        exp = now + 2 * 86400
        app._leaving_map = {"The Dry": {details["webpage_url"]: exp}}
        o = dict(ripper.paths.DEFAULTS, outdir=self.tmp, archive=True, watch="The Dry", onlynew=False)
        item = {"url": details["webpage_url"], "opts": o}
        app._recipe_prepare("yt-dlp", "i1", item, ("sbs.com.au", {"name": "SBS On Demand"}), None, self._st())
        self.assertEqual(item["expires"], exp)  # the failed-row warning sees it too
        self.assertEqual(w[0]["leaving"][0]["expires"], exp)
        self.assertEqual(w[0]["leaving"][0]["aid"], "sbs 777")
        w2 = [{"url": "https://www.sbs.com.au/ondemand/tv-series/the-dry", "name": "The Dry",
               "last": "never", "got": 0}]
        no_date = self._recipe_app(out, watch=w2)  # nothing from the site or the map: nothing recorded
        nd = dict(ripper.paths.DEFAULTS, outdir=self.tmp, archive=False, watch="The Dry")
        no_date._recipe_prepare("yt-dlp", "i1", {"url": details["webpage_url"], "opts": nd},
                                ("sbs.com.au", {"name": "SBS On Demand"}), None, self._st())
        self.assertEqual(w2[0].get("leaving"), None)

    def test_the_sbs_show_expansion_fetches_the_leaving_dates_once(self):
        now = time.time()
        eps = [{"webpage_url": "https://www.sbs.com.au/ondemand/video/1112223334444", "title": "S1 E1"},
               {"webpage_url": "https://www.sbs.com.au/ondemand/video/8882223334444", "title": "S1 E2"}]
        out = "".join("The Dry %s.mp4\n%s\n" % (e["title"], json.dumps(e)) for e in eps)
        w = [{"url": "https://www.sbs.com.au/ondemand/tv-series/the-dry", "name": "The Dry",
              "last": "never", "got": 0}]
        app = self._recipe_app(out, watch=w)
        calls = []

        def fake_leaving(kind, slug, log=None):
            calls.append((kind, slug))
            return {"1112223334444": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 3 * 86400))}

        self._patch("sbs_leaving", fake_leaving)
        o = dict(ripper.paths.DEFAULTS, outdir=self.tmp, archive=True, watch="The Dry",
                 onlynew=False, playlist=True)
        res = app._recipe_prepare("yt-dlp", "i1",
                                  {"url": "https://www.sbs.com.au/ondemand/tv-series/the-dry", "opts": o},
                                  ("sbs.com.au", {"name": "SBS On Demand"}), None, self._st())
        self.assertEqual(res, ("Done", 0, "Queued 2 episodes"))
        self.assertEqual(calls, [("tv-series", "the-dry")])  # one read per check, not per episode
        self.assertEqual(list(app._leaving_map["The Dry"]),
                         ["https://www.sbs.com.au/ondemand/video/1112223334444"])
        plain = self._recipe_app(out)  # a plain queue of the same page reads nothing extra
        po = dict(ripper.paths.DEFAULTS, outdir=self.tmp, playlist=True)
        plain._recipe_prepare("yt-dlp", "i1",
                              {"url": "https://www.sbs.com.au/ondemand/tv-series/the-dry", "opts": po},
                              ("sbs.com.au", {"name": "SBS On Demand"}), None, self._st())
        self.assertEqual(calls, [("tv-series", "the-dry")])


class WatchDetailsTests(unittest.TestCase):
    """Watch list details (1.4.1 task 11): the tab's Last new episode and Next check
    columns (last checked keeps its leaving-soon badge), and per-show overrides for
    quality, save folder and file naming - blank or unrecognised = use the main
    settings. Fakes only; the dialog itself is built by the GUI smoke."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="watchdetails-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _patch(self, name, value):
        targets = _patch_owners(name)
        saved = [(o, a, getattr(o, a)) for o, a in targets]
        self.addCleanup(lambda: [setattr(o, a, v) for o, a, v in saved])
        for o, a in targets:
            setattr(o, a, value)

    def _opts(self, **over):
        o = {"outdir": "Z:\\main", "mode": "Video", "quality": "720p", "container": "mp4",
             "audio_fmt": "mp3", "template": "Title", "compat": True, "subs": True,
             "playlist": True, "meta": True, "thumb": False, "archive": False,
             "cookies": "None", "extra": "", "items": "", "match": "", "rate": ""}
        o.update(over)
        return o

    def _stamp(self, age):
        self._patch("stamp_age", lambda path: age)

    def _tab_app(self, watch=(), daily=True, age=float("inf")):
        """Just enough of the App for the watch tab's fill, _watch_got and the
        show-options save: a fake tree, a settings map, the injected watch store."""
        logs = []
        app = SimpleNamespace(watch=list(watch), logs=logs, log=logs.append, items={},
                              v={"expiring_days": SimpleNamespace(get=lambda: "7"),
                                 "watch_daily": SimpleNamespace(get=lambda: daily)},
                              _sort_state={})
        app.w_tree = _FakeTree()
        app.saved_watch = []
        self._stamp(age)
        self._patch("save_watch", lambda items: app.saved_watch.append(json.loads(json.dumps(items))))
        self._patch("archive_set", lambda: set())
        for m in ("_fill_watch", "_fill_leaving", "_resort", "_watch_got",
                  "_watch_save_options"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        return app

    def _queue_app(self, watch):
        """Just enough for watch_check: the check queues through _enqueue."""
        logs = []
        app = SimpleNamespace(watch=list(watch), logs=logs, log=logs.append, items={}, queued=[],
                              running=True, opts=lambda: self._opts())
        app._enqueue = lambda url, o, label=None, extra=None, probe=True: app.queued.append(
            (url, dict(o, _probe=probe)))
        self._patch("save_watch", lambda items: None)
        self._patch("write_stamp", lambda path: None)
        app._fill_watch = lambda: None
        app._summary = lambda: None
        app._on_tab_seen_queue = lambda: None
        app.start = lambda: None
        for m in ("watch_check", "_watch_opts"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        return app

    def _leaving_app(self, watch):
        """Just enough for Get them now: the list fills and the check queues."""
        logs = []
        app = SimpleNamespace(watch=list(watch), logs=logs, log=logs.append, items={}, queued=[],
                              v={"expiring_days": SimpleNamespace(get=lambda: "7")},
                              opts=lambda: self._opts(), l_count=_Recorder(), _sort_state={})
        app.l_tree = _FakeTree()
        app.l_get = SimpleNamespace(state=lambda states: None)
        app._enqueue = lambda url, o, label=None, extra=None: app.queued.append((url, dict(o)))
        app._summary = lambda: None
        self._patch("save_watch", lambda items: None)
        self._patch("archive_set", lambda: set())
        for m in ("_fill_leaving", "_get_leaving", "_watch_opts", "_resort"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        return app

    def test_watch_next_text_reads_plainly(self):
        f = ripper.library.watch_next_text
        gap = ripper.library.WATCH_DAILY_GAP
        self.assertEqual(gap, 20 * 3600)
        plain = {"url": "u", "name": "N", "last": "never", "got": 0}
        self.assertEqual(f(plain, False, 0), "Only when I check")
        self.assertEqual(f(plain, True, float("inf")), "On the next start")
        self.assertEqual(f(plain, True, None), "On the next start")
        self.assertEqual(f(plain, True, 5 * 3600), "In about 15 h")
        self.assertEqual(f(plain, True, 19.5 * 3600), "In about 1 h")   # never "0 h"
        self.assertEqual(f(plain, True, gap), "Due now")
        self.assertEqual(f(plain, True, gap + 3600), "Due now")
        airing = dict(plain, expect_air={"date": "2027-01-02", "ep": "x"})
        self.assertEqual(f(airing, False, 0), "When it airs, Sat 02 Jan")  # the air day wins
        self.assertEqual(f(airing, True, 5 * 3600), "When it airs, Sat 02 Jan")
        self.assertEqual(f(airing, True, gap), "When it airs, Sat 02 Jan")
        self.assertEqual(f(dict(plain, expect_air={"ep": "x"}), True, 5 * 3600), "In about 15 h")
        self.assertEqual(f({"url": "u", "expect_air": {"date": "not a day"}}, True, 0),
                         "When it airs, not a day")  # a raw date is shown as it is

    def test_the_watch_tab_lists_last_found_and_next_check(self):
        now = time.time()
        w = [{"url": "https://s/a", "name": "A", "match": "S1", "last": "2026-12-10 09:00", "got": 3,
              "found": "2026-12-16 21:15"},
             {"url": "https://s/b", "name": "B", "last": "never", "got": 0},
             {"url": "https://s/c", "name": "C", "last": "never", "got": 0,
              "expect_air": {"date": "2027-01-02"},
              "leaving": [{"aid": "x 1", "url": "u", "title": "E", "expires": now + 3600}]}]
        app = self._tab_app(watch=w, daily=True, age=5 * 3600)
        app._fill_watch()
        a, b, c = [r[1] for r in app.w_tree.rows]
        self.assertEqual([len(r) for r in (a, b, c)], [7, 7, 7])  # the two new columns ride along
        self.assertEqual(a[:6], ("A", "https://s/a", "S1", "2026-12-10 09:00", "2026-12-16 21:15",
                                 "In about 15 h"))
        self.assertEqual(a[6], 3)
        self.assertEqual(b[3], "never")
        self.assertEqual(b[4], "never")                  # never found a new episode yet
        self.assertEqual(b[5], "In about 15 h")
        self.assertEqual(c[3], "never - 1 leaves soon")  # the leaving badge stays on Last checked
        self.assertEqual(c[4], "never")
        self.assertEqual(c[5], "When it airs, Sat 02 Jan")
        off = self._tab_app(watch=w, daily=False, age=5 * 3600)
        off._fill_watch()
        self.assertEqual(off.w_tree.rows[1][1][5], "Only when I check")
        self.assertEqual(off.w_tree.rows[2][1][5], "When it airs, Sat 02 Jan")  # an air day still checked
        fresh = self._tab_app(watch=w, daily=True, age=float("inf"))
        fresh._fill_watch()
        self.assertEqual(fresh.w_tree.rows[1][1][5], "On the next start")
        due = self._tab_app(watch=w, daily=True, age=ripper.library.WATCH_DAILY_GAP + 60)
        due._fill_watch()
        self.assertEqual(due.w_tree.rows[1][1][5], "Due now")
        bare = self._tab_app(watch=w)                    # a fake without watch_daily: same as on
        del bare.v["watch_daily"]
        bare._fill_watch()
        self.assertEqual(bare.w_tree.rows[1][1][5], "On the next start")

    def test_a_new_episode_records_when_it_was_found(self):
        w = [{"url": "https://s/a", "name": "A", "last": "never", "got": 0}]
        app = self._tab_app(watch=w)
        app._watch_got("A", 2)
        found = app.watch[0]["found"]
        self.assertRegex(found, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
        self.assertEqual(app.watch[0]["got"], 2)
        self.assertEqual(app.saved_watch[-1][0]["found"], found)
        self.assertEqual(app.w_tree.rows[0][1][4], found)   # the column shows it
        app._watch_got("Other", 1)                          # an unknown show changes nothing here
        self.assertEqual(app.watch[0]["got"], 2)
        self.assertEqual(app.watch[0]["found"], found)

    def test_a_shows_own_options_fill_in_where_set(self):
        app = SimpleNamespace(opts=lambda: self._opts())
        app._watch_opts = getattr(rr.App, "_watch_opts").__get__(app)
        base = {"url": "https://s/a", "name": "A", "match": "S1"}
        o = app._watch_opts(base)
        self.assertEqual((o["quality"], o["outdir"], o["template"]), ("720p", "Z:\\main", "Title"))
        self.assertEqual((o["watch"], o["match"], o["archive"], o["playlist"]), ("A", "S1", True, True))
        self.assertEqual(o["mode"], "Video")             # the rest is the main settings
        own = dict(base, quality="1080p", outdir=" Z:\\own ", template=ripper.paths.SHOW_SEASON)
        o = app._watch_opts(own)
        self.assertEqual((o["quality"], o["outdir"], o["template"]),
                         ("1080p", "Z:\\own", ripper.paths.SHOW_SEASON))
        self.assertEqual(o["container"], "mp4")
        junk = dict(base, quality="Ultra 8K", outdir="   ", template="Nonsense")
        o = app._watch_opts(junk)                        # junk or blank = the main settings
        self.assertEqual((o["quality"], o["outdir"], o["template"]), ("720p", "Z:\\main", "Title"))

    def test_a_watch_check_queues_with_the_shows_own_options(self):
        w = [{"url": "https://www.tvnz.co.nz/shows/x", "name": "X", "match": "S1",
              "last": "never", "got": 0, "quality": "1080p", "outdir": "Z:\\own",
              "template": ripper.paths.SHOW_SEASON}]
        app = self._queue_app(w)
        app.watch_check()
        self.assertEqual(len(app.queued), 1)
        url, o = app.queued[0]
        self.assertEqual(url, "https://www.tvnz.co.nz/shows/x")
        self.assertEqual((o["quality"], o["outdir"], o["template"]),
                         ("1080p", "Z:\\own", ripper.paths.SHOW_SEASON))
        self.assertEqual((o["watch"], o["match"], o["archive"], o["playlist"]), ("X", "S1", True, True))
        self.assertNotEqual(app.watch[0]["last"], "never")   # stamped with the check time
        main = self._queue_app([{"url": "https://www.tvnz.co.nz/shows/y", "name": "Y",
                                 "last": "never", "got": 0}])
        main.watch_check()
        mo = main.queued[0][1]
        self.assertEqual((mo["quality"], mo["outdir"], mo["template"]), ("720p", "Z:\\main", "Title"))

    def test_get_them_now_uses_the_shows_own_options(self):
        w = [{"url": "https://www.sbs.com.au/ondemand/tv-series/x", "name": "X", "match": "S1 ",
              "last": "never", "got": 0, "quality": "480p", "outdir": "Z:\\own",
              "template": ripper.paths.SHOW_SEASON,
              "leaving": [{"aid": "sbs 111", "url": "https://www.sbs.com.au/ondemand/video/111",
                           "title": "S1 E1", "expires": time.time() + 3600}]}]
        app = self._leaving_app(w)
        app._fill_leaving()
        app._get_leaving()
        self.assertEqual(len(app.queued), 1)
        _url, o = app.queued[0]
        self.assertEqual((o["quality"], o["outdir"], o["template"]),
                         ("480p", "Z:\\own", ripper.paths.SHOW_SEASON))
        self.assertEqual((o["watch"], o["match"]), ("X", "S1 "))
        self.assertTrue(o["archive"] and o["playlist"])

    def test_saving_show_options_stores_overrides_and_blanks_fall_back(self):
        w = [{"url": "https://s/a", "name": "A", "last": "never", "got": 0}]
        app = self._tab_app(watch=w)
        app._watch_save_options(0, "1080p", "  Z:\\own  ", ripper.paths.SHOW_SEASON)
        e = app.watch[0]
        self.assertEqual((e["quality"], e["outdir"], e["template"]),
                         ("1080p", "Z:\\own", ripper.paths.SHOW_SEASON))
        self.assertEqual(app.saved_watch[-1][0]["quality"], "1080p")
        self.assertEqual(app.logs[-1], "Watch list: saved options for A.")
        self.assertEqual(app.w_tree.rows[0][1][0], "A")     # the tab redrew
        app._watch_save_options(0, "", "   ", "")           # all back on the main settings
        self.assertEqual([k for k in ("quality", "outdir", "template") if k in e], [])
        self.assertEqual(len(app.saved_watch), 2)
        app._watch_save_options(0, "Nonsense", "", "nope")  # junk counts as blank
        self.assertEqual([k for k in ("quality", "outdir", "template") if k in e], [])
        app._watch_save_options(9, "1080p", "Z:\\x", "Title")  # no such row: nothing happens
        self.assertEqual(len(app.saved_watch), 3)

    def test_show_options_needs_a_selected_row(self):
        seen = []
        mod = ripper.gui.library
        self.addCleanup(setattr, mod.messagebox, "showinfo", mod.messagebox.showinfo)
        mod.messagebox.showinfo = lambda *a, **k: seen.append(a)
        app = SimpleNamespace(w_tree=_FakeTree(), watch=[{"url": "https://s/a", "name": "A"}])
        app.watch_options_dialog = getattr(rr.App, "watch_options_dialog").__get__(app)
        app.watch_options_dialog()                    # nothing selected: says so, no window
        self.assertEqual(seen[-1][1], "Select a show in the watch list first.")
        app.watch_options_dialog("99")                # a row that isn't there: quietly nothing
        self.assertEqual(len(seen), 1)

    def test_the_overrides_survive_the_watch_file(self):
        p = os.path.join(self.tmp, "watch.json")
        self._patch("WATCH_FILE", p)
        old = [{"url": "https://s/a", "name": "A", "last": "never", "got": 0},
               {"url": "https://s/b", "name": "B", "last": "never", "got": 0,
                "quality": "1080p", "outdir": "Z:\\own", "template": ripper.paths.SHOW_SEASON}]
        with open(p, "w", encoding="utf-8") as f:
            json.dump(old, f)
        got = ripper.library.load_watch()
        self.assertEqual(got, old)                    # a pre-1.4.1 entry loads as it was
        got[0]["found"] = "2026-12-17 08:00"
        ripper.library.save_watch(got)
        again = ripper.library.load_watch()
        self.assertEqual(again[0]["found"], "2026-12-17 08:00")
        self.assertEqual((again[1]["quality"], again[1]["outdir"], again[1]["template"]),
                         ("1080p", "Z:\\own", ripper.paths.SHOW_SEASON))

    def test_the_wiring_carries_the_details(self):
        import inspect
        tab = inspect.getsource(rr.App._build_watch_tab)
        self.assertIn('("found", "Last new episode", 120)', tab)
        self.assertIn('("next", "Next check", 155)', tab)
        self.assertIn('"Show options ..."', tab)
        self.assertIn("command=self.watch_options_dialog", tab)
        self.assertIn('self.w_tree.bind("<Double-1>", self._watch_dblclick)', tab)
        self.assertIn('"Show options - %s"', inspect.getsource(rr.App.watch_options_dialog))
        self.assertIn("self._watch_opts(w)", inspect.getsource(rr.App.watch_check))
        self.assertIn("self._watch_opts(w)", inspect.getsource(rr.App._get_leaving))
        self.assertIn('w["found"] = time.strftime', inspect.getsource(rr.App._watch_got))
        self.assertIn("WATCH_DAILY_GAP", inspect.getsource(rr.App._auto_watch))
        self.assertIn("watch_next_text(w, daily, age)", inspect.getsource(rr.App._fill_watch))


class RunRecipeCharacterisationTests(unittest.TestCase):
    """Characterisation for App._run_recipe before it is carved into phases
    (the module split's step 12): the same fake app must give the
    same results before and after the split. Nothing here is a spec - it pins
    today's behaviour, warts included."""

    DETAILS = {"id": "abc123", "title": "Show S01E01", "extractor_key": "TestSite",
               "webpage_url": "https://example.com/v/abc123"}

    def app(self, tmp, calls, capture, **over):
        o = dict(ripper.paths.DEFAULTS, outdir=tmp, subs=False)
        o.update(over)
        details = dict(self.DETAILS)

        def fake_ytdlp(args, iid, oo, title=None):
            calls.append(("ytdlp", args))
            work = os.path.join(oo["outdir"], ripper.sites.WORK_DIR,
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
                     "_recipe_verify", "_recipe_finish", "_watch_stage", "_set_proc",
                     "_journal_note", "_journal_phase",
                     "_clear_work_video", "_only_new", "_below_minimum",
                     "_site_changed_resolve", "_save_folder_problem",
                     "_pause_for_save_folder"):
            setattr(app, name, getattr(rr.App, name).__get__(app, rr.App))
        for owner, target, value in (
                (ripper.gui.queue, "recipe_for", lambda url: ("example.com", {"name": "FakeRecipe"})),
                (ripper.gui.queue, "tool_path", lambda name: "ffmpeg.exe" if name == "ffmpeg" else None),
                (ripper.gui.queue, "video_height", lambda path: 1080),
                (ripper.gui.queue, "mux_pack", lambda ff, tracks, subs, out, meta, on_start=None: (
                    calls.append(("mux", [os.path.basename(t) for t in tracks],
                                  list(subs), out, dict(meta))),
                    open(out, "wb").close())[1]),
                (ripper.gui.queue, "ARCHIVE_FILE", os.path.join(tmp, "archive.txt")),
                (ripper.library, "ARCHIVE_FILE", os.path.join(tmp, "archive.txt"))):
            saved = getattr(owner, target)
            setattr(owner, target, value)
            self.addCleanup(setattr, owner, target, saved)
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
            self.assertNotIn(ripper.sites.WORK_DIR, os.listdir(tmp))

    def test_the_recipe_archives_a_finished_download(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            out = "Show S01E01 [abc123].mp4\n" + json.dumps(self.DETAILS) + "\n"
            app, o = self.app(tmp, calls, lambda args, cwd=None: (0, out, ""), archive=True)
            got, item = self.run_recipe(tmp, o, app)
            self.assertEqual(got, ("Done", 0))
            with open(os.path.join(tmp, "archive.txt"), encoding="utf-8") as f:
                self.assertEqual(f.read().splitlines(), ["testsite abc123"])

    def test_a_cbc_failure_drops_the_short_fragment_and_retries_once(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            out = "Show S01E01 [abc123].mp4\n" + json.dumps(self.DETAILS) + "\n"
            app, o = self.app(tmp, calls, lambda args, cwd=None: (0, out, ""))
            state = {"n": 0}

            def fake_ytdlp(args, iid, oo, title=None):
                state["n"] += 1
                work = os.path.join(oo["outdir"], ripper.sites.WORK_DIR, "abc123")
                os.makedirs(work, exist_ok=True)
                if state["n"] == 1:
                    with open(os.path.join(work, "video.mp4.part"), "wb") as f:
                        f.write(b"x" * 106408)
                    with open(os.path.join(work, "video.mp4.part-Frag5"), "wb") as f:
                        f.write(b"x" * 8778)
                    with open(os.path.join(work, "video.mp4.part-Frag6"), "wb") as f:
                        f.write(b"x" * 27264)
                    with open(os.path.join(work, "video.mp4.ytdl"), "w") as f:
                        f.write('{"downloader": {"current_fragment": {"index": 4}}}')
                    cbc = "ERROR: Data must be padded to 16 byte boundary in CBC mode"
                    app.item_lines.append(cbc)  # as the real capture feeds the row's lines
                    return 1, cbc
                self.assertFalse(os.path.exists(os.path.join(work, "video.mp4.part-Frag5")),
                                 "the short fragment was dropped before the retry")
                self.assertTrue(os.path.isfile(os.path.join(work, "video.mp4.part")),
                                "the appended prefix stays - the retry resumes on top of it")
                self.assertTrue(os.path.isfile(os.path.join(work, "video.mp4.ytdl")),
                                "the progress index stays")
                with open(os.path.join(work, "video.mp4"), "wb") as f:
                    f.write(b"v" * 64)
                return 0, ""

            app._run_ytdlp = fake_ytdlp
            got, item = self.run_recipe(tmp, o, app)
            self.assertEqual(got, ("Done", 0))
            self.assertEqual(state["n"], 2)
            self.assertTrue(any("resumes where it left off" in c[1]
                                for c in calls if c[0] == "log"))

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


class StaleSessionHealTests(unittest.TestCase):
    """Phase 3: a row that fails because the site's saved session went stale clears that
    site's yt-dlp cache folder and tries once more - and only once."""

    AUTH_LINE = ("ERROR: [SBS+sbsfix2026] 2491977795889: Unable to download JSON metadata: "
                 "HTTP Error 401: Unauthorized")
    DETAILS = RunRecipeCharacterisationTests.DETAILS
    SITE = ("sbs.com.au", {"name": "SBS On Demand"})

    def _app(self, tmp, calls, outcomes, site=None):
        """outcomes: list of (code, line-or-None) for each fake yt-dlp call, in order."""
        site = site or self.SITE
        o = dict(ripper.paths.DEFAULTS, outdir=tmp, subs=False)
        details = dict(self.DETAILS)
        state = {"n": 0}

        def fake_ytdlp(args, iid, oo, title=None):
            k = min(state["n"], len(outcomes) - 1)
            state["n"] += 1
            calls.append(("ytdlp", args))
            code, line = outcomes[k]
            if line:
                app.item_lines.append(line)
                calls.append(("log", line))
            if code == 0:
                work = os.path.join(oo["outdir"], ripper.sites.WORK_DIR,
                                    ripper.jobs.safe_name(details["id"]))
                os.makedirs(work, exist_ok=True)
                with open(os.path.join(work, "video.mp4"), "wb") as f:
                    f.write(b"v" * 64)
            return code, (1 if code else 0)

        app = SimpleNamespace(
            stop_flag=False, history=[], item_lines=[], low_choice=None,
            q=SimpleNamespace(put=lambda *a: calls.append(("q",) + a)),
            log=lambda t: calls.append(("log", t)),
            _capture=lambda args, cwd=None: (0, "Show S01E01 [abc123].mp4\n"
                                                + json.dumps(details) + "\n", ""),
            _run_ytdlp=fake_ytdlp)
        for name in ("_run_recipe", "_recipe_prepare", "_recipe_run",
                     "_recipe_verify", "_recipe_finish", "_watch_stage", "_set_proc",
                     "_journal_note", "_journal_phase", "_clear_work_video", "_only_new",
                     "_below_minimum", "_site_changed_resolve", "_save_folder_problem",
                     "_pause_for_save_folder"):
            setattr(app, name, getattr(rr.App, name).__get__(app, rr.App))
        for owner, target, value in (
                (ripper.gui.queue, "recipe_for", lambda url: site),
                (ripper.gui.queue, "tool_path", lambda name: "ffmpeg.exe" if name == "ffmpeg" else None),
                (ripper.gui.queue, "video_height", lambda path: 1080),
                (ripper.gui.queue, "mux_pack", lambda ff, tracks, subs, out, meta, on_start=None: (
                    calls.append(("mux", [os.path.basename(t) for t in tracks],
                                  list(subs), out, dict(meta))),
                    open(out, "wb").close())[1]),
                (ripper.gui.queue, "ARCHIVE_FILE", os.path.join(tmp, "archive.txt")),
                (ripper.library, "ARCHIVE_FILE", os.path.join(tmp, "archive.txt"))):
            saved = getattr(owner, target)
            setattr(owner, target, value)
            self.addCleanup(setattr, owner, target, saved)
        return app, o, state

    def _run(self, tmp, app, o, site=None, url="https://www.sbs.com.au/ondemand/video/abc123"):
        site = site or self.SITE
        item = {"url": url, "opts": o}
        return app._run_recipe("yt-dlp", "i1", item, site, None)

    def _cache(self, tmp):
        cache = os.path.join(tmp, "xdg")
        sbs = os.path.join(cache, "yt-dlp", "sbs")
        other = os.path.join(cache, "yt-dlp", "tvnz")
        os.makedirs(sbs)
        os.makedirs(other)
        with open(os.path.join(sbs, "sbs_data.json"), "w", encoding="utf-8") as f:
            f.write("[]")
        with open(os.path.join(other, "keep.json"), "w", encoding="utf-8") as f:
            f.write("x")
        return cache, sbs, other

    def test_stale_session_clears_only_that_site_and_retries_once(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            cache, sbs, other = self._cache(tmp)
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache}):
                app, o, state = self._app(tmp, calls, [(1, self.AUTH_LINE), (0, None)])
                got = self._run(tmp, app, o)
            self.assertEqual(got[0], "Done")
            self.assertEqual(state["n"], 2)
            self.assertFalse(os.path.exists(sbs))
            self.assertTrue(os.path.isfile(os.path.join(other, "keep.json")))
            self.assertIn("The site's saved sign-in had gone stale - cleared it and trying again.",
                          [c[1] for c in calls if c[0] == "log"])

    def test_a_second_stale_session_failure_is_not_healed_again(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            cache, sbs, other = self._cache(tmp)
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache}):
                app, o, state = self._app(tmp, calls, [(1, self.AUTH_LINE), (1, self.AUTH_LINE),
                                                       (0, None)])
                got = self._run(tmp, app, o)
            self.assertNotEqual(got[0], "Done")
            self.assertEqual(state["n"], 2)  # the original try plus one retry, never a third
            stale = [c for c in calls if c[0] == "log" and "gone stale" in c[1]]
            self.assertEqual(len(stale), 1)

    def test_a_plain_403_does_not_clear_anything_or_retry(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            cache, sbs, other = self._cache(tmp)
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache}):
                app, o, state = self._app(tmp, calls, [(1, "ERROR: HTTP Error 403: Forbidden"),
                                                       (0, None)])
                got = self._run(tmp, app, o)
            self.assertNotEqual(got[0], "Done")
            self.assertEqual(state["n"], 1)
            self.assertTrue(os.path.isfile(os.path.join(sbs, "sbs_data.json")))
            self.assertFalse([c for c in calls if c[0] == "log" and "gone stale" in c[1]])

    def test_a_site_without_a_cached_session_folder_is_left_alone(self):
        # 10's "login required" is auth-shaped, but 10 isn't in the cached-session table:
        # nothing to clear, so no retry - the row fails with the normal plain words.
        calls = []
        site = ("10play.com.au", {"name": "10 play"})
        with tempfile.TemporaryDirectory() as tmp:
            cache, sbs, other = self._cache(tmp)  # present, to prove nothing is touched
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache}):
                app, o, state = self._app(
                    tmp, calls, [(1, "ERROR: [10play] login required to access this video"),
                                 (0, None)], site=site)
                got = self._run(tmp, app, o, site=site,
                                url="https://10play.com.au/show/episode")
            self.assertNotEqual(got[0], "Done")
            self.assertEqual(state["n"], 1)  # no retry
            self.assertTrue(os.path.isfile(os.path.join(sbs, "sbs_data.json")))
            self.assertFalse([c for c in calls if c[0] == "log" and "gone stale" in c[1]])
            self.assertEqual(ripper.logs.friendly_error(app.item_lines),
                             "10 needs your 10 email and password - press 'Sign in to a site' and choose 10")

    def test_a_9now_401_does_not_clear_anything_or_retry(self):
        calls = []
        site = ("9now.com.au", {"name": "9Now"})
        with tempfile.TemporaryDirectory() as tmp:
            cache, sbs, other = self._cache(tmp)
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache}):
                app, o, state = self._app(
                    tmp, calls, [(1, "ERROR: [9Now] HTTP Error 401: Unauthorized"), (0, None)],
                    site=site)
                got = self._run(tmp, app, o, site=site,
                                url="https://www.9now.com.au/show/episode")
            self.assertNotEqual(got[0], "Done")
            self.assertEqual(state["n"], 1)  # no retry
            self.assertTrue(os.path.isfile(os.path.join(sbs, "sbs_data.json")))
            self.assertFalse([c for c in calls if c[0] == "log" and "gone stale" in c[1]])
            # Phase 5d: a 401 now has its own friendly line (was the generic fallback)
            self.assertEqual(ripper.logs.friendly_error(app.item_lines) or "Failed - see the log",
                             "The site wants you signed in, or your sign-in ran out - sign in again, then Retry")


class _QTree:
    """Just enough of the queue tree: rows with ids, a remembered selection, and
    real move / delete / item behaviour so the queue-control actions can be checked."""

    def __init__(self):
        self.rows, self.sel = [], []

    def insert(self, parent, index, iid=None, values=()):
        if iid is None:
            iid = "r%d" % (len(self.rows) + 1)  # the real tree mints ids like I001
        self.rows.append((iid, tuple(values)))
        return iid

    def get_children(self):
        return [i for i, _ in self.rows]

    def selection(self):
        return list(self.sel)

    def selection_set(self, ids):
        self.sel = list(ids) if isinstance(ids, (list, tuple)) else [ids]

    def move(self, iid, parent, pos):
        n = next(k for k, (i, _) in enumerate(self.rows) if i == iid)
        self.rows.insert(pos, self.rows.pop(n))

    def item(self, iid, values=None, **k):
        if values is not None:
            self.rows = [(i, values if i == iid else v) for i, v in self.rows]

    def set(self, iid, col, v=None):
        return ""

    def exists(self, iid):
        return iid in [i for i, _ in self.rows]

    def delete(self, iid):
        self.rows = [(i, v) for i, v in self.rows if i != iid]
        self.sel = [s for s in self.sel if s != iid]


class QueueControlTests(unittest.TestCase):
    """Queue control (1.4.1 task 4): the rows can be reordered (Move up / Move down
    and Download next, from the right-click menu and Ctrl+Up/Down), a row can be
    paused and resumed - a running one stops cleanly with its partial files kept and
    the resume log says whether the download picks up from them or starts from the
    top - and the row menu's Retry / Remove / Pause / Move work on a multi-selection.
    The order and the paused rows are saved with the queue and come back next start.
    Rows that are running never move."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="queuectl-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _app(self):
        logs = []
        app = SimpleNamespace(items={}, running=False, logs=logs, saved=[],
                              log=logs.append, _summary=lambda: None,
                              _save_queue_soon=lambda: app.saved.append("save"))
        app.tree = _QTree()
        for m in ("_requeue_row", "_sync_order", "_movable", "_menu_selection",
                  "_move_selected", "_download_next", "_pause_selected", "_resume_selected",
                  "_apply_pause", "_paused_result", "_partial_stems", "_retry_selected",
                  "_retry_one", "remove_selected", "_pause_state", "_stop_live_clicked",
                  "_encode_item", "_watch_stage", "stop_live", "_set_proc"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        return app

    def _row(self, app, iid, status, **extra):
        app.tree.insert("", "end", iid=iid, values=(iid, "label", status, "", "", ""))
        app.items[iid] = dict({"url": "https://svc.test/" + iid,
                               "opts": {"outdir": self.tmp}, "status": status}, **extra)

    def test_move_up_and_down_reorder_the_rows_and_the_claim_order(self):
        app = self._app()
        for iid in ("a", "b", "c"):
            self._row(app, iid, "Queued")
        app.tree.selection_set("c")
        self.assertEqual(app._move_selected(-1), "break")
        self.assertEqual(app.tree.get_children(), ["a", "c", "b"])
        self.assertEqual(list(app.items), ["a", "c", "b"])  # the worker claims in this order
        self.assertEqual(app.saved, ["save"])              # and the new order is saved
        app.tree.selection_set("c")
        app._move_selected(-1)
        self.assertEqual(app.tree.get_children(), ["c", "a", "b"])
        app.tree.selection_set("b")
        app._move_selected(1)
        self.assertEqual(app.tree.get_children(), ["c", "a", "b"])  # already last: no change

    def test_a_block_of_selected_rows_moves_as_one(self):
        app = self._app()
        for iid in ("a", "b", "c", "d"):
            self._row(app, iid, "Queued")
        app.tree.selection_set(["b", "c"])
        app._move_selected(-1)
        self.assertEqual(app.tree.get_children(), ["b", "c", "a", "d"])
        self.assertEqual(list(app.items), ["b", "c", "a", "d"])

    def test_a_running_row_stays_put(self):
        app = self._app()
        self._row(app, "a", "Queued")
        self._row(app, "b", "Working")
        app.tree.selection_set("b")
        app._move_selected(-1)
        self.assertEqual(app.tree.get_children(), ["a", "b"])
        self.assertEqual(list(app.items), ["a", "b"])
        self.assertFalse(app._movable("b"))
        self.assertTrue(app._movable("a"))

    def test_download_next_fronts_the_selection(self):
        app = self._app()
        for iid in ("a", "b", "c", "d"):
            self._row(app, iid, "Queued")
        app.tree.selection_set(["c", "d"])
        app._download_next()
        self.assertEqual(app.tree.get_children(), ["c", "d", "a", "b"])
        self.assertEqual(list(app.items), ["c", "d", "a", "b"])
        self.assertTrue(any("front of the queue" in l for l in app.logs))
        # a running row in the selection stays where it is; the queued one still fronts
        app.tree.selection_set(["a", "b"])
        app.items["a"]["status"] = "Working"
        app.logs.clear()
        app._download_next()
        self.assertEqual(app.tree.get_children(), ["b", "c", "d", "a"])
        self.assertEqual(len(app.saved), 2)

    def test_pausing_a_queued_row_marks_it_paused(self):
        app = self._app()
        self._row(app, "a", "Queued", title="Show S01E01")
        self._row(app, "b", "Queued", title="Show S01E02")
        app.tree.selection_set(["a", "b"])
        app._pause_selected()
        self.assertEqual([app.items[i]["status"] for i in ("a", "b")], ["Paused", "Paused"])
        self.assertEqual(app.tree.rows[0][1][2], "Paused")  # the row carries a Paused text
        self.assertTrue(any("hadn't started yet" in l for l in app.logs))
        # pause skips rows that are already paused
        app.logs.clear()
        app._pause_selected()
        self.assertEqual(app.logs, [])

    def test_pausing_a_running_row_stops_it_and_keeps_the_partials(self):
        app = self._app()
        self._row(app, "a", "Working", title="Show S01E01")
        proc = object()
        app._row_procs = {"a": {proc}}
        killed = []
        saved = ripper.gui.queue.kill_tree
        self.addCleanup(setattr, ripper.gui.queue, "kill_tree", saved)
        ripper.gui.queue.kill_tree = lambda p: killed.append(p)
        app.tree.selection_set("a")
        app._pause_selected()
        self.assertEqual(killed, [proc])
        self.assertTrue(app.items["a"]["pause_req"])
        # the attempt unwinds as Failed, but the pause turns it into a Paused row
        part = os.path.join(self.tmp, "ep.mp4.part")
        open(part, "wb").close()
        app.items["a"]["started"] = time.time()
        result = app._apply_pause(app.items["a"], "Failed")
        app.items["a"]["status"] = result  # the worker assigns what comes back
        self.assertEqual(result, "Paused")
        self.assertEqual(app.items["a"]["paused_partials"], 1)
        self.assertTrue(any("1 download(s) were part-way" in l for l in app.logs))
        # the pause flag is spent once it's acted on: the next unwind isn't a pause
        self.assertEqual(app._apply_pause(app.items["a"], "Failed"), "Failed")

    def test_a_pause_asked_at_the_end_of_an_attempt_is_forgotten_when_it_finished(self):
        app = self._app()
        self._row(app, "a", "Working")
        app.items["a"]["pause_req"] = True
        self.assertEqual(app._apply_pause(app.items["a"], "Done"), "Done")
        self.assertEqual(app.items["a"]["status"], "Working")
        self.assertNotIn("pause_req", app.items["a"])

    def test_resuming_says_whether_the_partials_are_used(self):
        app = self._app()
        self._row(app, "a", "Paused", paused_partials=2, title="Show S01E01")
        app.tree.selection_set("a")
        app._resume_selected()
        self.assertEqual(app.items["a"]["status"], "Queued")
        self.assertTrue(any("picks up from them" in l for l in app.logs))
        self.assertEqual(app.tree.rows[0][1][2], "Queued (resumed)")
        self.assertNotIn("paused_partials", app.items["a"])
        # with nothing part-way the log says it starts from the top
        self._row(app, "b", "Paused", title="Show S01E02")
        app.tree.selection_set("b")
        app._resume_selected()
        self.assertTrue(any("starts from the top" in l for l in app.logs))

    def test_the_row_menu_keeps_a_multi_selection(self):
        app = self._app()
        for iid in ("a", "b", "c"):
            self._row(app, iid, "Queued")
        app.tree.selection_set(["a", "b"])
        self.assertEqual(app._menu_selection("a"), ["a", "b"])  # a click inside: kept
        self.assertEqual(app._menu_selection("c"), ["c"])       # a click outside: replaced

    def test_retry_and_remove_work_on_a_multi_selection(self):
        app = self._app()
        self._row(app, "a", "Failed")
        self._row(app, "b", "Working")
        self._row(app, "c", "Done")
        app.tree.selection_set(["a", "b", "c"])
        app._retry_selected()
        self.assertEqual([app.items[i]["status"] for i in ("a", "b", "c")],
                         ["Queued", "Working", "Queued"])  # the running row is left alone
        app.tree.selection_set(["b", "c"])
        app.remove_selected()
        self.assertEqual(app.tree.get_children(), ["a", "b"])  # a running row can't be removed

    def test_the_order_and_the_paused_rows_are_saved_with_the_queue(self):
        app = self._app()
        self._row(app, "a", "Paused", title="Show S01E01")
        self._row(app, "b", "Working")
        self._row(app, "c", "Done")
        self._row(app, "d", "Queued")
        app.items["b"]["live"] = True  # a live recording is never saved
        qf = os.path.join(self.tmp, "queue.json")
        saved = ripper.jobs.QUEUE_FILE
        self.addCleanup(setattr, ripper.jobs, "QUEUE_FILE", saved)
        ripper.jobs.QUEUE_FILE = qf
        ripper.jobs.save_queue(list(app.items.values()))
        with open(qf) as fh:
            data = json.load(fh)
        # the order is kept, Working saves as Queued, and the Done and live rows drop out
        self.assertEqual([(x["url"].rsplit("/", 1)[-1], x["status"]) for x in data],
                         [("a", "Paused"), ("d", "Queued")])
        app2 = self._app()
        app2.opts = lambda: {"quality": "Best", "container": "mp4"}
        vok = _Recorder()  # task 10 follow-up: the estimate setting, on
        vok.set(True)
        app2.v = {"size_estimates": vok}
        app2._restore_queue = getattr(rr.App, "_restore_queue").__get__(app2)
        app2._size_soon = getattr(rr.App, "_size_soon").__get__(app2)  # task 10: rows without a size get probed
        app2._size_key = getattr(rr.App, "_size_key").__get__(app2)
        app2._size_worker = getattr(rr.App, "_size_worker").__get__(app2)
        app2._apply_size = getattr(rr.App, "_apply_size").__get__(app2)
        app2.bg = lambda fn: None
        app2._restore_queue()
        self.assertEqual([it["status"] for it in app2.items.values()],
                         ["Paused", "Queued"])  # Paused comes back as Paused
        self.assertEqual([r[1][2] for r in app2.tree.rows],
                         ["Paused", "Queued"])  # the row text comes back too

    def test_pause_is_refused_for_a_download_that_runs_in_process(self):
        app = self._app()
        self._row(app, "a", "Working", in_process=True, title="Show S01E01")
        self._row(app, "b", "Queued")
        ok, label = app._pause_state(["a"])
        self.assertFalse(ok)
        self.assertIn("can't be paused", label)
        self.assertIn("let it finish", label)
        self.assertEqual(app._pause_state(["b"]), (True, "Pause"))
        self.assertEqual(app._pause_state(["a", "b"])[0], False)  # one in-process row wins
        # the guard keeps a stray pause from half-stopping the row
        app.tree.selection_set("a")
        app._pause_selected()
        self.assertEqual(app.items["a"]["status"], "Working")
        self.assertNotIn("pause_req", app.items["a"])
        self.assertTrue(any("can't be paused" in l for l in app.logs))
        # the marker is set around the slice crawler, the download that runs in-process
        src = open(ripper.gui.queue.__file__, encoding="utf-8").read()
        i = src.index("_slice_crawl(")
        self.assertIn('item["in_process"] = True', src[max(0, i - 400):i])
        self.assertIn('item.pop("in_process", None)', src[i:i + 400])

    def test_live_rows_stop_instead_of_pause_and_the_stop_confirms(self):
        app = self._app()
        self._row(app, "r", "Recording", live={"name": "News"}, title="News")
        self.assertEqual(app._pause_state(["r"]),
                         (False, "Pause (a recording can't be paused - stop it instead)"))
        saved_mb = ripper.gui.queue.messagebox
        saved_kt = ripper.gui.queue.kill_tree
        self.addCleanup(setattr, ripper.gui.queue, "messagebox", saved_mb)
        self.addCleanup(setattr, ripper.gui.queue, "kill_tree", saved_kt)
        asks = []
        ripper.gui.queue.messagebox = SimpleNamespace(
            askyesno=lambda *a, **k: asks.append(a) or True)
        ripper.gui.queue.kill_tree = lambda p: None
        ripper.gui.dialogs.kill_tree = lambda p: None
        app.live_stop, app.live_procs = set(), {"r": object()}
        app.tree.selection_set("r")
        app._stop_live_clicked("r")
        self.assertEqual(len(asks), 1)
        self.assertIn("kept", asks[0][1])  # "what's been recorded so far is kept"
        self.assertIn("r", app.live_stop)  # yes: the recording stops
        app.live_stop.clear()
        ripper.gui.queue.messagebox = SimpleNamespace(askyesno=lambda *a, **k: False)
        app._stop_live_clicked("r")
        self.assertEqual(app.live_stop, set())  # no: it keeps recording

    def test_pausing_mid_step_deletes_the_half_written_output_on_resume(self):
        app = self._app()
        src = os.path.join(self.tmp, "ep.mp4")
        open(src, "wb").write(b"x" * 10)
        tmp = os.path.join(self.tmp, "ep.mp4.mrenc.mp4")
        open(tmp, "wb").write(b"half")
        self._row(app, "a", "Working", title="Show S01E01", step_tmps=[tmp], step_redo=[src])
        killed = []
        saved_kt = ripper.gui.queue.kill_tree
        self.addCleanup(setattr, ripper.gui.queue, "kill_tree", saved_kt)
        ripper.gui.queue.kill_tree = lambda p: killed.append(p)
        app._row_procs = {"a": {object()}}  # the re-encode's (fake) process
        app.tree.selection_set("a")
        app._pause_selected()
        self.assertEqual(len(killed), 1)
        self.assertTrue(os.path.isfile(tmp))  # not deleted yet - that's resume's job
        result = app._apply_pause(app.items["a"], "Failed")
        app.items["a"]["status"] = result
        self.assertEqual(result, "Paused")
        self.assertEqual(app.items["a"]["paused_step_tmps"], [tmp])
        self.assertEqual(app.items["a"]["redo_encode"], [src])
        app.tree.selection_set("a")
        app._resume_selected()
        self.assertFalse(os.path.exists(tmp))  # the half-written output is gone
        self.assertTrue(os.path.isfile(src))   # the download itself is kept
        self.assertEqual(app.items["a"]["status"], "Queued")
        self.assertTrue(any("half-written" in l for l in app.logs))
        self.assertEqual(app.items["a"]["redo_encode"], [src])  # the step is marked for redo
        # the resumed attempt re-encodes the kept source (a fake process does the encode)
        calls = []
        saved_ef = ripper.gui.queue.encode_file
        self.addCleanup(setattr, ripper.gui.queue, "encode_file", saved_ef)
        ripper.gui.queue.encode_file = lambda f, o, on_pct, sp, log, stopped=None: calls.append(f) or "fakeenc"
        app.items["a"]["opts"].update(encode=True, mode="Video")
        app.stop_flag = False
        result, _label = app._encode_item("a", app.items["a"], "")
        self.assertEqual(result, "Done")
        self.assertEqual(calls, [src])
        self.assertIn(os.path.normcase(os.path.abspath(src)),
                      [os.path.normcase(p) for p in app.items["a"]["reencoded"]])

    def test_a_half_written_mux_output_is_cleared_on_resume_with_no_redo_mark(self):
        app = self._app()
        mtmp = os.path.join(self.tmp, "ep.mrtmp.mkv")
        open(mtmp, "wb").write(b"half")
        self._row(app, "a", "Working", step_tmps=[mtmp])
        app.tree.selection_set("a")
        app._pause_selected()
        app.items["a"]["status"] = app._apply_pause(app.items["a"], "Failed")
        self.assertEqual(app.items["a"]["status"], "Paused")
        self.assertEqual(app.items["a"]["paused_step_tmps"], [mtmp])
        self.assertNotIn("redo_encode", app.items["a"])  # the recipe re-runs wholly instead
        app.tree.selection_set("a")
        app._resume_selected()
        self.assertFalse(os.path.exists(mtmp))
        self.assertEqual(app.items["a"]["status"], "Queued")


class CookieFallbackTests(unittest.TestCase):
    """1.4.1: a download that can't read the browser's cookies gets plain advice for Chrome
    and Edge, and for Firefox one retry from a private copy of its cookie database - the
    copy is deleted in a finally (crash included) and its temp path never reaches the log,
    the row's lines or anything a problem report would carry."""

    ARGS = ["yt-dlp", "--cookies-from-browser", "firefox", "--", "https://iview.abc.net.au/ep1"]

    def _app(self):
        logs, lines = [], []
        app = SimpleNamespace(items={}, stop_flag=False, logs=logs,
                              q=SimpleNamespace(put=lambda *a: None))
        app.log = lambda t: (logs.append(t), lines.append(t))
        app.item_lines = lines
        for m in ("_run_ytdlp", "_run_ytdlp_once", "_set_proc", "_watch_stage"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        return app

    def _fake_run(self, app, runs):
        """runs: (returncode, lines) per _run_ytdlp_once call; -> the args of every popen."""
        procs = [SimpleNamespace(stdout=iter(lines), wait=lambda rc=rc: rc,
                                 poll=lambda: 1, pid=0)  # poll says exited, so kill_tree is a no-op
                 for rc, lines in runs]
        made = []
        saved = ripper.gui.queue.popen
        self.addCleanup(setattr, ripper.gui.queue, "popen", saved)
        ripper.gui.queue.popen = lambda args, **k: made.append(list(args)) or procs.pop(0)
        return made

    def _fake_copy(self, result, asked):
        saved = ripper.gui.queue.firefox_cookie_copy
        self.addCleanup(setattr, ripper.gui.queue, "firefox_cookie_copy", saved)
        ripper.gui.queue.firefox_cookie_copy = lambda url: asked.append(url) or result

    def test_a_firefox_cookie_failure_retries_from_a_private_copy(self):
        app = self._app()
        copy = tempfile.mkdtemp(prefix="fbcopy-")
        self.addCleanup(shutil.rmtree, copy, ignore_errors=True)
        made = self._fake_run(app, [(1, ["ERROR: Unable to open the cookies database"]),
                                    (0, ["Downloaded from %s fine" % copy])])
        asked = []
        self._fake_copy(copy, asked)
        code, errors = app._run_ytdlp(list(self.ARGS), "a", {"cookies": "firefox", "mode": "Video"})
        self.assertEqual(code, 0)
        self.assertEqual(asked, ["https://iview.abc.net.au/ep1"])  # the URL chose the profile
        self.assertEqual(len(made), 2)
        self.assertEqual(made[1][made[1].index("--cookies-from-browser") + 1], "firefox:" + copy)
        self.assertEqual(made[0], self.ARGS)                       # the first run went out unchanged
        self.assertFalse(os.path.exists(copy))                     # deleted right after the run
        self.assertIn("Downloaded from the private copy fine", app.logs)  # temp path scrubbed
        self.assertTrue(any("private copy of them" in l for l in app.logs))
        self.assertTrue(all(copy not in l for l in app.logs))      # never in the log ...
        self.assertTrue(all(copy not in l for l in app.item_lines))  # ... or the row's lines

    def test_the_copy_is_deleted_even_when_the_run_raises(self):
        app = self._app()
        copy = tempfile.mkdtemp(prefix="fbcopy-")
        self.addCleanup(shutil.rmtree, copy, ignore_errors=True)
        asked = []
        self._fake_copy(copy, asked)
        app.item_lines.append("ERROR: Unable to open the cookies database")
        calls = []

        def once(args, iid, o, title=None):
            calls.append(list(args))
            if len(calls) == 1:
                return 1, 1  # the first run fails on the cookies; item_lines is pre-filled
            raise RuntimeError("boom")

        app._run_ytdlp_once = once
        self.assertRaises(RuntimeError, app._run_ytdlp, list(self.ARGS), "a",
                          {"cookies": "firefox", "mode": "Video"})
        self.assertEqual(len(calls), 2)
        self.assertIn("firefox:" + copy, calls[1])
        self.assertFalse(os.path.exists(copy))   # the finally ran even on the way out

    def test_a_chromium_cookie_failure_gets_advice_and_no_retry(self):
        app = self._app()
        made = self._fake_run(app, [(1, ["ERROR: failed to decrypt with dpapi"])])
        asked = []
        self._fake_copy("never", asked)
        code, _errors = app._run_ytdlp(list(self.ARGS), "a", {"cookies": "chrome", "mode": "Video"})
        self.assertEqual(code, 1)
        self.assertEqual(len(made), 1)           # no second run for other browsers
        self.assertEqual(asked, [])              # and no private copy either
        self.assertIn("It couldn't read Chrome's cookies. " + ripper.paths.SIGNIN_HINT, app.logs)
        self.assertEqual(ripper.logs.friendly_error(app.item_lines), ripper.paths.SIGNIN_HINT)

    def test_no_retry_without_a_cookie_error_without_cookies_or_when_stopped(self):
        app = self._app()
        made = self._fake_run(app, [(1, ["ERROR: HTTP Error 404: Not Found"]),
                                    (1, ["ERROR: HTTP Error 404: Not Found"]),
                                    (1, ["ERROR: HTTP Error 404: Not Found"])])
        asked = []
        self._fake_copy("never", asked)
        code, _ = app._run_ytdlp(list(self.ARGS), "a", {"cookies": "firefox", "mode": "Video"})
        self.assertEqual(code, 1)
        self.assertEqual(len(made), 1)           # a 404 is not a cookie problem: one run, no retry
        self.assertEqual(asked, [])
        code, _ = app._run_ytdlp(list(self.ARGS), "a", {"cookies": "None", "mode": "Video"})
        self.assertEqual(len(made), 2)           # cookies off: one run, nothing to retry with
        self.assertEqual(asked, [])
        app.stop_flag = True
        code, _ = app._run_ytdlp(list(self.ARGS), "a", {"cookies": "firefox", "mode": "Video"})
        self.assertEqual(len(made), 3)           # stopped: one run, no retry on top of the stop
        self.assertEqual(asked, [])

    def test_when_no_private_copy_can_be_made(self):
        app = self._app()
        made = self._fake_run(app, [(1, ["ERROR: Unable to open the cookies database"])])
        asked = []
        self._fake_copy(None, asked)
        code, _ = app._run_ytdlp(list(self.ARGS), "a", {"cookies": "firefox", "mode": "Video"})
        self.assertEqual(code, 1)
        self.assertEqual(len(made), 1)
        self.assertEqual(asked, ["https://iview.abc.net.au/ep1"])
        self.assertIn("It couldn't read Firefox's cookies, and no private copy could be made. "
                      + ripper.paths.SIGNIN_HINT, app.logs)


class _FakeRoot:
    """after/after_cancel that record instead of timing anything."""
    def __init__(self):
        self.afters = []   # (id, ms, fn) in scheduling order
        self.cancelled = []
        self._n = 0

    def after(self, ms, fn):
        self._n += 1
        self.afters.append((self._n, ms, fn))
        return self._n

    def after_cancel(self, aid):
        self.cancelled.append(aid)
        self.afters = [a for a in self.afters if a[0] != aid]  # a real cancel unschedules


class StartLaterTests(unittest.TestCase):
    """1.4.1 task 5: 'Start later' arms a single root.after for a today/tomorrow
    time, the button doubles as its Cancel, a time that has already gone today is
    refused, and when it fires the queue starts - unless nothing is queued anymore."""

    def _app(self):
        logs = []
        app = SimpleNamespace(items={}, running=False, busy_tools=False, logs=logs,
                              root=_FakeRoot(), log=logs.append, _summary=lambda: None)
        for m in ("_later_button", "_start_later_dialog", "_timed_start_set",
                  "_timed_start_cancel", "_timed_start_go"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        return app

    def _soon(self):
        """(h, m, day) for a time that is guaranteed to still be ahead."""
        lt = time.localtime()
        if (lt.tm_hour, lt.tm_min) < (23, 58):
            return "23", "59", "today"
        return "00", "00", "tomorrow"

    def test_arming_schedules_one_timer_and_rearming_replaces_it(self):
        app = self._app()
        h, m, day = self._soon()
        self.assertEqual(app._timed_start_set(h, m, day), True)
        self.assertEqual([a for a, _, _ in app.root.afters], [1])   # exactly one timer
        aid, ms, fn = app.root.afters[0]
        self.assertTrue(0 < ms <= 24 * 3600 * 1000)                 # still ahead, within a day
        self.assertIs(fn.__func__, rr.App._timed_start_go)
        self.assertEqual(app.logs, ["The queue will start by itself at %s:%s %s." % (h, m, day)])
        self.assertEqual(app._timed_start_set("00", "00", "tomorrow"), True)
        self.assertEqual([a for a, _, _ in app.root.afters], [2])  # one live timer, the new one
        self.assertEqual(app.root.cancelled, [aid])
        self.assertEqual(app.logs[-1], "The queue will start by itself at 00:00 tomorrow.")

    def test_a_time_that_has_already_gone_today_is_refused(self):
        app = self._app()
        shown = []
        saved_mb = ripper.gui.queue.messagebox
        self.addCleanup(setattr, ripper.gui.queue, "messagebox", saved_mb)
        ripper.gui.queue.messagebox = SimpleNamespace(showinfo=lambda *a, **k: shown.append(a))
        lt = time.localtime()
        if lt.tm_hour >= 1:
            past = "%02d" % (lt.tm_hour - 1)   # an hour ago
        else:
            past = "00"                        # midnight today has gone all hour 0
        self.assertEqual(app._timed_start_set(past, "00", "today"), False)
        self.assertEqual(len(shown), 1)                     # the plain-English refusal
        self.assertEqual(app.root.afters, [])               # nothing was armed
        self.assertEqual(app._timed_start_set(past, "00", "tomorrow"), True)
        self.assertGreater(app.root.afters[0][1], 20 * 3600 * 1000)  # tomorrow is always ahead

    def test_the_button_cancels_when_armed_and_opens_the_picker_otherwise(self):
        app = self._app()
        opened = []
        app._start_later_dialog = lambda: opened.append(1)
        app._later_button()
        self.assertEqual(opened, [1])                       # nothing armed: the picker opens
        app._timed_start_set("00", "00", "tomorrow")
        app._later_button()                                 # armed: the button cancels
        self.assertEqual(app.root.cancelled, [1])
        self.assertNotIn("_timed_start_after", app.__dict__)
        self.assertEqual(app.logs[-1], "Cancelled the timed start.")

    def test_when_it_fires_the_queue_starts_unless_nothing_is_queued(self):
        app = self._app()
        started = []
        app.start = lambda: started.append(1)
        app.items["a"] = {"status": "Queued"}
        h, m, day = self._soon()
        app._timed_start_set(h, m, day)
        app._timed_start_go()
        self.assertEqual(started, [1])
        self.assertNotIn("_timed_start_after", app.__dict__)  # firing cleared the state
        self.assertEqual(app.logs[-1], "It's %s:%s %s - starting the queue as planned." % (h, m, day))
        empty = self._app()
        started2 = []
        empty.start = lambda: started2.append(1)
        empty._timed_start_set("00", "00", "tomorrow")
        empty._timed_start_go()
        self.assertEqual(started2, [])                      # nothing queued: no start
        self.assertTrue(any("nothing is queued" in l for l in empty.logs))

    def test_the_status_line_carries_the_pending_start_and_start_cancels_it(self):
        app = self._app()
        got = []
        app.status = SimpleNamespace(set=lambda v: got.append(v))
        app.total = SimpleNamespace(configure=lambda **k: None)
        app._save_queue_soon = lambda: None
        app._summary = rr.App._summary.__get__(app)
        app._queued_bytes = lambda: 0  # task 10's Size column: nothing knows a size here
        app._timed_start_set("07", "20", "tomorrow")
        self.assertTrue(any("starts 07:20 tomorrow" in v for v in got))
        app._timed_start_cancel(silent=True)
        app._summary()
        self.assertNotIn("starts 07:20", got[-1])
        import inspect
        self.assertLess(inspect.getsource(rr.App.start).index("_timed_start_cancel"),
                        inspect.getsource(rr.App.start).index("add_urls"))


class WhenDoneTests(unittest.TestCase):
    """1.4.1 task 5: when the queue is done the PC can sleep or shut down - but only
    once the 60-second countdown has finished (its Cancel stops everything), and
    never when a recording is running or something failed. The Windows commands are
    mocked here: nothing real ever sleeps from a test run."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="whendone-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _app(self, **rows):
        logs = []
        app = SimpleNamespace(items={}, stop_flag=False, running=False, logs=logs,
                              root=_FakeRoot(), log=logs.append)
        for m in ("_when_done_begin", "_when_done_doing", "_when_done_window", "_when_done_tick",
                  "_when_done_cancel", "_when_done_cleanup", "_power_now"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        for iid, status in rows.items():
            app.items[iid] = {"status": status}
        # task 12: the wording depends on whether this PC hibernates - pin it to the
        # Sleep wording here so the tests don't change with the machine
        self.addCleanup(setattr, ripper.gui.queue, "sleep_label", ripper.gui.queue.sleep_label)
        ripper.gui.queue.sleep_label = lambda: "Sleep"
        return app

    def _tick(self, app):
        _aid, ms, fn = app.root.afters.pop()
        fn()
        return ms

    def test_the_countdown_runs_its_full_length_before_the_command_fires(self):
        app = self._app()
        made = []
        app._power_now = lambda mode: made.append(mode)
        app._when_done_begin("Sleep")
        self.assertEqual(len(app.root.afters), 1)
        self.assertTrue(any("press Cancel to stay up" in l for l in app.logs))
        for _ in range(ripper.gui.queue.WHEN_DONE_SECONDS - 1):
            self.assertEqual(self._tick(app), 1000)
            self.assertEqual(made, [])            # never before the countdown finished
        self._tick(app)
        self.assertEqual(made, ["Sleep"])         # exactly when the countdown finished
        self.assertEqual(app.root.afters, [])     # and nothing is left ticking
        self.assertTrue(any("sleeping now" in l for l in app.logs))

    def test_cancelling_mid_countdown_stops_everything(self):
        app = self._app()
        made = []
        app._power_now = lambda mode: made.append(mode)
        app._when_done_begin("Shut down")
        self._tick(app)
        aid = app.root.afters[0][0]
        app._when_done_cancel()
        self.assertEqual(app.root.cancelled, [aid])
        self.assertEqual(made, [])                # cancelled: the command never runs
        self.assertEqual(app.root.afters, [])
        self.assertTrue(any("Cancelled - the PC stays on" in l for l in app.logs))
        app._when_done_begin("Sleep")             # and a fresh countdown arms cleanly
        self.assertEqual(len(app.root.afters), 1)

    def test_skipped_when_a_recording_is_running_or_something_failed(self):
        made = []
        failed = self._app(a="Failed")
        failed._power_now = lambda mode: made.append(mode)
        failed._when_done_begin("Sleep")
        self.assertEqual((failed.root.afters, made), ([], []))
        self.assertTrue(any("something failed" in l for l in failed.logs))
        live = self._app()
        live.items["b"] = {"status": "Working", "live": True}
        live._power_now = lambda mode: made.append(mode)
        live._when_done_begin("Sleep")
        self.assertEqual(live.root.afters, [])
        crawl = self._app()
        crawl.items["c"] = {"status": "Working", "in_process": True}
        crawl._power_now = lambda mode: made.append(mode)
        crawl._when_done_begin("Sleep")
        self.assertEqual(crawl.root.afters, [])
        self.assertEqual(made, [])                # nothing slept or shut down at all

    def test_the_nothing_setting_does_nothing(self):
        app = self._app()
        made = []
        app._power_now = lambda mode: made.append(mode)
        app._when_done_begin("Nothing")
        self.assertEqual((app.root.afters, made, app.logs), ([], [], []))

    def test_the_pump_hook_fires_after_the_queue_finishes_not_on_a_stop(self):
        import inspect
        src = inspect.getsource(rr.App._pump)
        self.assertIn('self._when_done_begin(self.v["when_done"].get())', src)
        head = src.partition("_when_done_begin")[0]
        self.assertIn("not self.stop_flag", head)   # a stopped queue never powers down

    def test_the_windows_commands_are_the_real_ones(self):
        made = []

        def fake_popen(args, creationflags=0):
            made.append((list(args), creationflags))

        with mock.patch.object(ripper.gui.queue.subprocess, "Popen", fake_popen):
            app = self._app()
            app._power_now("Shut down")
            app._power_now("Sleep")
        self.assertEqual(made[0][0], ["shutdown", "/s", "/t", "0"])
        self.assertEqual(made[1][0], ["rundll32.exe", "powrprof.dll,SetSuspendState 0,1,0"])
        self.assertEqual(made[0][1], ripper.gui.queue.NO_WINDOW)

    def test_the_setting_survives_a_140_settings_file_and_a_stray_value(self):
        self.assertEqual(ripper.paths.DEFAULTS["when_done"], "Nothing")
        p = os.path.join(self.tmp, "settings.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"mode": "Video", "cfg_ver": "2"}, f)
        saved = ripper.paths.SETTINGS_FILE
        self.addCleanup(setattr, ripper.paths, "SETTINGS_FILE", saved)
        ripper.paths.SETTINGS_FILE = p
        self.assertEqual(ripper.paths.load_settings()["when_done"], "Nothing")  # a 1.4.0 file without the key
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"when_done": "Reboot"}, f)
        self.assertEqual(ripper.paths.load_settings()["when_done"], "Nothing")  # a stray choice resets
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"when_done": "Sleep"}, f)
        self.assertEqual(ripper.paths.load_settings()["when_done"], "Sleep")    # a real choice travels

    def test_hibernation_is_detected_from_powercfg_and_labelled(self):
        tools = ripper.tools
        self.addCleanup(setattr, tools, "IS_WIN", tools.IS_WIN)
        tools.IS_WIN = True

        class R:
            def __init__(self, out, code=0):
                self.stdout, self.returncode = out, code
        self.addCleanup(setattr, tools.subprocess, "run", tools.subprocess.run)
        calls = []

        def fake_run(args, **kw):
            calls.append((args, kw))
            return R("The following sleep states are available on this system:\r\n"
                     "    Standby (S3)\r\n    Hibernate\r\n    Fast Startup\r\n\r\n"
                     "The following sleep states are not available on this system:\r\n"
                     "    Hybrid Sleep\r\n")
        tools.subprocess.run = fake_run
        self.assertTrue(tools.hibernation_available())
        self.assertEqual(calls[0][0], ["powercfg", "/a"])
        self.assertEqual(calls[0][1].get("creationflags"), ripper.paths.NO_WINDOW)
        self.assertEqual(tools.sleep_label(), "Hibernate")
        # Hibernate only in the "not available" list: SetSuspendState sleeps, so say Sleep
        tools.subprocess.run = lambda args, **kw: R(
            "The following sleep states are available on this system:\r\n"
            "    Standby (S3)\r\n\r\n"
            "The following sleep states are not available on this system:\r\n"
            "    Hibernate\r\n")
        self.assertFalse(tools.hibernation_available())
        self.assertEqual(tools.sleep_label(), "Sleep")
        tools.subprocess.run = lambda args, **kw: R("", code=1)
        self.assertIsNone(tools.hibernation_available())
        self.assertEqual(tools.sleep_label(), "Sleep (or hibernate, if this PC uses it)")

        def boom(*a, **kw):
            raise OSError("no powercfg")
        tools.subprocess.run = boom
        self.assertIsNone(tools.hibernation_available())         # a failed read: don't guess
        self.assertEqual(tools.sleep_label(), ripper.tools.UNCERTAIN_SLEEP_LABEL)
        # a non-English powercfg /a: not the headings we can read, so no guessing
        tools.subprocess.run = lambda args, **kw: R(
            "Der folgende Standbymodus ist verf\u00fcgbar:\r\n    Standby (S3)\r\n\r\n"
            "Der folgende Standbymodus ist nicht verf\u00fcgbar:\r\n    Ruhezustand\r\n")
        self.assertIsNone(tools.hibernation_available())
        self.assertEqual(tools.sleep_label(), "Sleep (or hibernate, if this PC uses it)")
        # English-looking output missing the two headings is unexpected too
        tools.subprocess.run = lambda args, **kw: R("    Standby (S3)\r\n    Hibernate\r\n")
        self.assertIsNone(tools.hibernation_available())
        # English headings, but Hibernate in neither list: unexpected, so no guess either
        tools.subprocess.run = lambda args, **kw: R(
            "The following sleep states are available on this system:\r\n"
            "    Standby (S3)\r\n\r\n"
            "The following sleep states are not available on this system:\r\n"
            "    Hybrid Sleep\r\n")
        self.assertIsNone(tools.hibernation_available())
        tools.IS_WIN = False
        self.assertIsNone(tools.hibernation_available())
        self.assertEqual(tools.sleep_label(), ripper.tools.UNCERTAIN_SLEEP_LABEL)

    def test_the_countdown_says_hibernate_when_set_suspend_will_hibernate(self):
        app = self._app()
        ripper.gui.queue.sleep_label = lambda: "Hibernate"   # after _app's Sleep pin
        made = []
        app._power_now = lambda mode: made.append(mode)
        app._when_done_begin("Sleep")
        self.assertTrue(any("hibernating in" in l and "press Cancel" in l for l in app.logs))
        self.assertEqual(app._when_done_doing(), "hibernating")
        self.assertEqual(app._when_done_doing(capital=True), "Hibernating")
        for _ in range(ripper.gui.queue.WHEN_DONE_SECONDS):
            self._tick(app)
        self.assertEqual(made, ["Sleep"])                 # the setting word is still "Sleep"
        self.assertTrue(any("hibernating now" in l for l in app.logs))
        self.assertEqual(app.__dict__.get("_when_done_word"), None)  # cleaned up with the rest
        log = []
        app.log = log.append
        app._power_now = getattr(rr.App, "_power_now").__get__(app)   # the real one again
        with mock.patch.object(ripper.gui.queue.subprocess, "Popen",
                               lambda args, creationflags=0: None):
            app._power_now("Sleep")
        self.assertEqual(log, ["Hibernating the PC now."])

    def test_the_settings_chooser_shows_what_sleep_will_really_do(self):
        import inspect
        src = inspect.getsource(ripper.gui.dialogs.DialogsMixin.settings_dialog)
        self.assertIn("sleep_word = sleep_label()", src)
        self.assertIn('values=["Nothing", sleep_word, "Shut down"]', src)
        self.assertIn('"Sleep" if wd.get() == sleep_word else wd.get()', src)
        self.assertIn('"sleep (or hibernate, if this PC uses it)"', src)   # uncertain wording
        self.assertIn("width=max(11, len(sleep_word) + 1)", src)            # fits the long label


class _SizeTree:
    """Just enough of the queue tree for the size tests: rows, the values each insert
    and item() wrote, and the cells .set writes."""

    def __init__(self):
        self.rows, self.values, self.cells, self.n = [], {}, {}, 0

    def insert(self, parent, index, iid=None, values=()):
        if iid is None:
            self.n += 1
            iid = "I%04d" % self.n
        self.rows.append(iid)
        self.values[iid] = tuple(values)
        return iid

    def exists(self, iid):
        return iid in self.values

    def set(self, iid, col, v=None):
        if v is not None:
            self.cells.setdefault(iid, {})[col] = v
        return self.cells.get(iid, {}).get(col, "")

    def item(self, iid, values=None, **k):
        if values is not None:
            self.values[iid] = tuple(values)

    def delete(self, iid):
        self.values.pop(iid, None)
        self.cells.pop(iid, None)
        self.rows = [r for r in self.rows if r != iid]


class SizeColumnTests(unittest.TestCase):
    """Size before downloading (1.4.1 task 10): after a row is queued, one background
    worker asks yt-dlp what the row's chosen format would weigh (--print only, nothing
    is downloaded) and the answer lands in the Size column, cached per URL + options -
    '?' when the site won't say. The Start-up log puts the queue's estimated total next
    to the save drive's free space, and the status line warns when it won't fit. Adding
    rows never waits on the network."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sizecol-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _patch(self, mod, name, value):
        saved = getattr(mod, name)
        self.addCleanup(setattr, mod, name, saved)
        setattr(mod, name, value)

    def _app(self, estimates=True):
        logs = []
        est = _Recorder()
        est.set(True if estimates else False)
        app = SimpleNamespace(
            logs=logs, log=logs.append, items={}, running=False,
            v={"outdir": _Recorder(), "size_estimates": est}, status=_Recorder(),
            total=SimpleNamespace(configure=lambda **k: None))
        app.tree = _SizeTree()
        for m in ("_enqueue", "_size_soon", "_size_key", "_size_site", "_site_downloading",
                  "_size_worker", "_size_pace", "_size_one", "_apply_size", "_queued_bytes",
                  "_start_disk_log", "_summary", "_requeue_row", "_on_tab_seen_queue",
                  "_watch_opts", "ui", "bg"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        app.ui = lambda fn: fn()          # the pump, run inline: deterministic
        app._workers = []
        app.bg = lambda fn: app._workers.append(fn)
        app._maybe_ask_ten_login = lambda url: None
        app._save_queue_soon = lambda: None
        return app

    def _opts(self, **over):
        o = {"outdir": "Z:\\q", "mode": "Video", "quality": "1080p", "container": "mp4",
             "audio_fmt": "mp3", "template": "Title", "compat": True, "subs": True,
             "playlist": True, "meta": True, "thumb": False, "archive": False,
             "cookies": "None", "extra": "", "items": "", "match": "", "rate": ""}
        o.update(over)
        return o

    def test_the_queue_gains_a_size_column_and_every_add_gets_a_probe(self):
        self.assertEqual(ripper.gui.queue.COLS[-1], ("size", "Size", 90))
        import inspect
        self.assertIn("self._size_soon(iid)", inspect.getsource(rr.App._enqueue))
        self.assertIn('it.get("size", "")', inspect.getsource(rr.App._restore_queue))
        self.assertIn("self._size_soon(iid)", inspect.getsource(rr.App._expand))
        self.assertIn('"size": it.get("size", "")', inspect.getsource(ripper.jobs.queue_text))
        self.assertIn("columns=[c[0] for c in self.COLS]", inspect.getsource(rr.App._build))
        app = self._app()
        iid = app._enqueue("https://svc.test/a", self._opts())
        self.assertEqual(len(app.tree.values[iid]), 7)   # the Size column rides along
        self.assertEqual(app.tree.values[iid][2], "Queued")
        self.assertEqual(app.tree.values[iid][-1], "")   # nothing known yet
        self.assertEqual(len(app._workers), 1)           # one daemon worker, on demand

    def test_sizes_from_output_sums_what_yt_dlp_printed(self):
        f = ripper.jobs.sizes_from_output
        self.assertEqual(f('[{"filesize": 100}, {"filesize_approx": 50}]'), 150)  # merged video+audio
        self.assertEqual(f('[{"filesize_approx": 700000000}, {"filesize": null}]'), 700000000)
        self.assertEqual(f("123"), 123)                            # a single format's own size
        self.assertEqual(f("  88  \n"), 88)
        self.assertEqual(f('NA\n123\n[{"filesize": 5}]'), 128)     # one entry per line
        self.assertIsNone(f("NA"))                                 # the site wouldn't say
        self.assertIsNone(f('[{}, {"filesize": 0}]'))              # nothing knew anything
        self.assertIsNone(f(""))
        self.assertIsNone(f(None))
        self.assertIsNone(f("[oops"))                              # a broken line is skipped

    def test_size_text_is_plain_english(self):
        s = ripper.jobs.size_text
        self.assertEqual(s(1536000000), "1.4 GB")
        self.assertEqual(s(450 * 1024 ** 2), "450 MB")
        self.assertEqual(s(400 * 1024), "< 1 MB")
        self.assertEqual(s(0), "?")
        self.assertEqual(s(None), "?")
        self.assertEqual(s("junk"), "?")
        self.assertEqual(s(-5), "?")

    def test_probe_size_only_prints_and_never_downloads(self):
        seen = {}

        def fake_run(args, log, set_proc):
            seen["args"] = args
            return 0, 'NA\n[{"filesize": 200}, {"filesize_approx": 150}]\n600'
        self._patch(ripper.jobs, "run_capture", fake_run)
        n = ripper.jobs.probe_size("yt-dlp.exe", "https://svc.test/x", self._opts())
        self.assertEqual(n, 950)
        args = seen["args"]
        self.assertEqual(args[0], "yt-dlp.exe")
        self.assertIn("https://svc.test/x", args)
        self.assertIn("--simulate", args)
        self.assertIn(ripper.jobs.SIZE_PRINT, args)
        self.assertIn("bv*+ba/b", args)          # the row's own format selection
        self.assertIn("Z:\\q", args)             # and its own save folder
        self._patch(ripper.jobs, "run_capture", lambda *a, **k: (1, ""))
        self.assertIsNone(ripper.jobs.probe_size("yt-dlp.exe", "https://svc.test/x", self._opts()))

    def test_enqueue_schedules_the_probe_and_the_result_fills_the_cell(self):
        calls = []
        self._patch(ripper.gui.queue, "tool_path", lambda name: "yt-dlp.exe")
        self._patch(ripper.gui.queue, "probe_size",
                    lambda exe, url, o: calls.append(url) or 1610612736)
        app = self._app()
        iid = app._enqueue("https://svc.test/a", self._opts())
        app._size_one(iid)
        self.assertEqual(app.tree.set(iid, "size"), "1.5 GB")
        self.assertEqual(app.items[iid]["size"], "1.5 GB")
        self.assertEqual(app.items[iid]["size_bytes"], 1610612736)
        self.assertEqual(calls, ["https://svc.test/a"])
        # the same link + options again: straight from the cache, no second lookup
        iid2 = app._enqueue("https://svc.test/a", self._opts())
        self.assertEqual(app.tree.set(iid2, "size"), "1.5 GB")
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(app._workers), 1)   # the cache hit never woke a worker
        # different options: a real second lookup
        iid3 = app._enqueue("https://svc.test/a", self._opts(quality="720p"))
        app._size_one(iid3)
        self.assertEqual(len(calls), 2)
        self.assertEqual(app.tree.set(iid3, "size"), "1.5 GB")
        # a row that already started is skipped - the download tells its own story
        calls.clear()
        app.items[iid3]["status"] = "Working"
        app._size_one(iid3)
        self.assertEqual((calls, app.tree.set(iid3, "size")), ([], "1.5 GB"))

    def test_a_failed_lookup_shows_a_question_mark(self):
        def boom(*a, **k):
            raise RuntimeError("no network")
        self._patch(ripper.gui.queue, "tool_path", lambda name: "yt-dlp.exe")
        self._patch(ripper.gui.queue, "probe_size", boom)
        app = self._app()
        iid = app._enqueue("https://svc.test/a", self._opts())
        app._size_one(iid)
        self.assertEqual(app.tree.set(iid, "size"), "?")
        self.assertEqual(app.items[iid]["size"], "?")
        self.assertIsNone(app.items[iid]["size_bytes"])
        iid2 = app._enqueue("https://svc.test/a", self._opts())
        self.assertEqual(app.tree.set(iid2, "size"), "?")   # from the cache, no second try
        app._size_one(iid2)
        self.assertEqual(app.tree.set(iid2, "size"), "?")

    def test_the_status_line_warns_when_the_queue_wont_fit(self):
        self._patch(ripper.gui.queue, "disk_free_gb", lambda p: 1.0)
        app = self._app()
        app.items["a"] = {"url": "u", "status": "Queued", "opts": {"outdir": "Z:\\q"},
                          "size": "2.0 GB", "size_bytes": 2 ** 31}
        app._summary()
        self.assertIn("the queue needs about 2.0 GB but the save drive has only 1.0 GB free",
                      app.status.get())
        self._patch(ripper.gui.queue, "disk_free_gb", lambda p: 9.0)
        app._summary()
        self.assertNotIn("needs about", app.status.get())       # it fits: no nag
        self._patch(ripper.gui.queue, "disk_free_gb", lambda p: None)
        app._summary()
        self.assertNotIn("needs about", app.status.get())       # no measure: no nag
        app2 = self._app()
        app2.items["a"] = {"url": "u", "status": "Queued", "opts": {"outdir": "Z:\\q"}}
        app2._summary()
        self.assertNotIn("needs about", app2.status.get())      # nothing knows a size yet
        self.assertEqual(app2.status.get(), "1 queued, 0 done, 0 failed")

    def test_the_start_note_carries_the_total_next_to_the_free_space(self):
        app = self._app()
        self.assertEqual(app._start_disk_log(12.0), "Save drive: 12.0 GB free.")
        app.items["a"] = {"url": "u", "status": "Queued", "opts": {"outdir": "Z:\\q"},
                          "size_bytes": 2 ** 31}
        self.assertEqual(app._start_disk_log(12.0),
                         "Save drive: 12.0 GB free - the queued downloads need about 2.0 GB.")
        self.assertEqual(app._start_disk_log(1.0),
                         "Save drive: 1.0 GB free - the queued downloads need about 2.0 GB,"
                         " more than the drive has.")

    def test_the_total_only_counts_rows_still_to_download(self):
        app = self._app()
        app.items = {"a": {"status": "Queued", "size_bytes": 100},
                     "b": {"status": "Done", "size_bytes": 900},
                     "c": {"status": "Failed", "size_bytes": 900},
                     "d": {"status": "Stopped", "size_bytes": 900},
                     "e": {"status": "Working", "size_bytes": 50},
                     "f": {"status": "Paused", "size_bytes": 25}}
        self.assertEqual(app._queued_bytes(), 175)

    def test_a_row_keeps_its_size_when_requeued(self):
        app = self._app()
        iid = app._enqueue("https://svc.test/a", self._opts())
        app.items[iid]["size"] = "1.5 GB"
        app.tree.set(iid, "size", "1.5 GB")
        app._requeue_row(iid, row_text="Queued (auto-retry)")
        self.assertEqual(app.tree.values[iid][2], "Queued (auto-retry)")
        self.assertEqual(app.tree.values[iid][-1], "1.5 GB")

    def test_the_size_survives_a_restart_and_old_rows_get_one(self):
        qf = os.path.join(self.tmp, "queue.json")
        saved = ripper.jobs.QUEUE_FILE
        self.addCleanup(setattr, ripper.jobs, "QUEUE_FILE", saved)
        ripper.jobs.QUEUE_FILE = qf
        app = self._app()
        iid = app._enqueue("https://svc.test/keep", self._opts())
        app._apply_size(iid, "1.5 GB", 1610612736)
        ripper.jobs.save_queue(list(app.items.values()))
        with open(qf) as fh:
            data = json.load(fh)
        self.assertEqual(data[0]["size"], "1.5 GB")             # saved with the queue
        self.assertEqual(data[0]["size_bytes"], 1610612736)
        # ... and it comes back with the row, no probe needed
        app2 = self._app()
        app2.opts = lambda: self._opts()
        app2._restore_queue = getattr(rr.App, "_restore_queue").__get__(app2)
        app2._restore_queue()
        iid2 = next(iter(app2.items))
        self.assertEqual(app2.tree.values[iid2][-1], "1.5 GB")
        self.assertEqual(app2._workers, [])
        self.assertEqual(app2.items[iid2]["size_bytes"], 1610612736)
        # a row saved before the Size column: probed quietly after the restore
        with open(qf, "w", encoding="utf-8") as f:
            json.dump([{"url": "https://svc.test/old", "opts": {}, "status": "Queued"}], f)
        app3 = self._app()
        app3.opts = lambda: self._opts()
        app3._restore_queue = getattr(rr.App, "_restore_queue").__get__(app3)
        app3._restore_queue()
        self.assertEqual(len(app3._workers), 1)
        self.assertEqual(app3.tree.values[next(iter(app3.items))][-1], "")

    def test_a_restored_row_shows_its_title_in_the_title_column_not_speed(self):
        # 1.4.1 task 12: the stored title used to land in the Speed cell (it vanishes
        # when the download starts); it now sits in Title / URL, and Speed/ETA are blank
        qf = os.path.join(self.tmp, "queue.json")
        saved = ripper.jobs.QUEUE_FILE
        self.addCleanup(setattr, ripper.jobs, "QUEUE_FILE", saved)
        ripper.jobs.QUEUE_FILE = qf
        with open(qf, "w", encoding="utf-8") as f:
            json.dump([{"url": "https://svc.test/ep", "opts": {}, "title": "Show S01E03",
                        "status": "Paused", "size": "1.0 GB", "size_bytes": 1073741824}], f)
        app = self._app()
        app.opts = lambda: self._opts()
        app._restore_queue = getattr(rr.App, "_restore_queue").__get__(app)
        app._restore_queue()
        iid = next(iter(app.items))
        vals = app.tree.values[iid]
        self.assertEqual(vals[0], "Show S01E03")     # title in Title / URL
        self.assertEqual(vals[1], "1080p mp4")       # the mode label
        self.assertEqual(vals[2], "Paused")
        self.assertEqual(vals[3], "")
        self.assertEqual(vals[4], "")                # Speed is NOT the title any more
        self.assertEqual(vals[5], "")                # nor ETA
        self.assertEqual(vals[6], "1.0 GB")
        # a restored row with no stored title shows its URL there, as before
        with open(qf, "w", encoding="utf-8") as f:
            json.dump([{"url": "https://svc.test/notitle", "opts": {}, "status": "Queued"}], f)
        app2 = self._app()
        app2.opts = lambda: self._opts()
        app2._restore_queue = getattr(rr.App, "_restore_queue").__get__(app2)
        app2._restore_queue()
        vals2 = app2.tree.values[next(iter(app2.items))]
        self.assertEqual(vals2[0], "https://svc.test/notitle")
        self.assertEqual(tuple(vals2[3:6]), ("", "", ""))

    def test_the_setting_is_on_by_default_and_survives_a_140_file(self):
        self.assertIs(ripper.paths.DEFAULTS["size_estimates"], True)
        p = os.path.join(self.tmp, "settings.json")
        saved = ripper.paths.SETTINGS_FILE
        self.addCleanup(setattr, ripper.paths, "SETTINGS_FILE", saved)
        ripper.paths.SETTINGS_FILE = p
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"mode": "Video", "cfg_ver": "2"}, f)      # a 1.4.0 file: no key
        self.assertIs(ripper.paths.load_settings()["size_estimates"], True)
        for stray in ("no", 0, "", None, []):
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"size_estimates": stray}, f)
            self.assertIs(ripper.paths.load_settings()["size_estimates"], True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"size_estimates": False}, f)              # a real no travels
        self.assertIs(ripper.paths.load_settings()["size_estimates"], False)

    def test_the_setting_off_means_no_lookups_at_all(self):
        calls = []
        self._patch(ripper.gui.queue, "probe_size", lambda *a, **k: calls.append(1) or 100)
        app = self._app(estimates=False)
        iid = app._enqueue("https://svc.test/a", self._opts())
        self.assertEqual((app._workers, app.tree.set(iid, "size")), ([], ""))
        self.assertEqual(calls, [])
        est = app.v["size_estimates"]
        est.set(True)
        app._size_soon(iid)      # turned back on: the row can still get its size
        self.assertEqual(len(app._workers), 1)

    def test_a_password_site_is_never_looked_up(self):
        def explode(*a, **k):
            raise AssertionError("a password site must never be probed")
        self._patch(ripper.gui.queue, "probe_size", explode)
        app = self._app()
        iid = app._enqueue("https://10.com.au/show/x", self._opts())
        app._size_one(iid)
        self.assertEqual(app.tree.set(iid, "size"), "?")
        self.assertEqual(app.items[iid]["size"], "?")
        self.assertIsNone(app.items[iid]["size_bytes"])
        iid2 = app._enqueue("https://10.com.au/show/x", self._opts())
        self.assertEqual(app.tree.set(iid2, "size"), "?")    # cached, still never probed

    def test_probe_size_never_creates_a_login_config(self):
        def no_login(*a, **k):
            raise AssertionError("login_args must never run for a size lookup")
        self._patch(ripper.jobs, "login_args", no_login)
        seen = {}

        def fake_run(args, log, set_proc):
            seen["args"] = args
            return 0, "123"
        self._patch(ripper.jobs, "run_capture", fake_run)
        self.assertEqual(ripper.jobs.probe_size("yt-dlp.exe", "https://10.com.au/x", self._opts()), 123)
        self.assertNotIn("--config-location", seen["args"])

    def test_a_lookup_pauses_while_its_site_downloads(self):
        app = self._app()
        app.items["busy"] = {"url": "https://www.sbs.com.au/ondemand/x", "status": "Working",
                             "opts": {"outdir": "Z:\\q"}}
        iid = app._enqueue("https://www.sbs.com.au/show/y", self._opts())
        q = app.__dict__["_size_q"]
        with mock.patch.object(time, "sleep", return_value=None) as slept:
            q.get()                                          # the worker has taken the row
            self.assertIs(app._size_pace(iid), False)        # its site is downloading
            self.assertEqual(slept.call_count, 1)
            self.assertEqual(q.qsize(), 1)                   # it waits back in the line
            app.items["busy"]["status"] = "Done"             # the download is over
            self.assertIs(app._size_pace(iid), True)
        # a different site's download never holds this lookup up
        app.items["busy"] = {"url": "https://iview.abc.net.au/x", "status": "Working",
                             "opts": {"outdir": "Z:\\q"}}
        self.assertIs(app._size_pace(iid), True)
        # and a live recording of the row's own site counts as busy too
        app.items["busy"] = {"url": "https://www.sbs.com.au/live", "status": "Recording",
                             "opts": {"outdir": "Z:\\q"}}
        self.assertIs(app._size_pace(iid), False)

    def test_size_lookups_on_one_site_wait_at_least_three_seconds(self):
        # 1.4.1 task 12: a 40-episode season mustn't fire 40 lookups back to back -
        # a fake clock proves the spacing: after a lookup of a site finishes, the next
        # lookup of THAT site starts at least SIZE_GAP_SECONDS later (and a different
        # site never waits). No lookup without an exe, no wait for cached answers.
        self.assertEqual(ripper.gui.queue.SIZE_GAP_SECONDS, 3.0)
        clock = [1000.0]
        sleeps, calls = [], []

        def fake_sleep(sec):
            sleeps.append(sec)
            clock[0] += sec

        def fake_probe(exe, url, o):
            calls.append((url, clock[0]))
            clock[0] += 2.0                  # a lookup takes two seconds of wall time
            return 100
        self._patch(ripper.gui.queue, "probe_size", fake_probe)
        self._patch(ripper.gui.queue, "tool_path", lambda name: "yt-dlp.exe")
        with mock.patch.object(ripper.gui.queue.time, "sleep", fake_sleep), \
                mock.patch.object(ripper.gui.queue.time, "time", lambda: clock[0]):
            app = self._app()
            ids = [app._enqueue("https://www.sbs.com.au/ondemand/video/%d" % i, self._opts())
                   for i in range(3)]
            q = app.__dict__["_size_q"]
            for _ in ids:
                iid = q.get()
                if app._size_pace(iid):
                    app._size_one(iid)
            self.assertEqual([u.rsplit("/", 1)[-1] for u, _t in calls], ["0", "1", "2"])
            # each lookup starts two seconds after its own run began + the 3 s wait
            self.assertEqual([round(t, 3) for _u, t in calls], [1000.0, 1005.0, 1010.0])
            self.assertEqual(sleeps, [3.0, 3.0])          # never two lookups in one burst
            self.assertEqual(app.tree.set(ids[0], "size"), "< 1 MB")
            # a row of another site right after starts straight away - no wait
            sleeps[:] = []
            calls[:] = []
            clock[0] = 1020.0
            other = app._enqueue("https://iview.abc.net.au/video/abc", self._opts())
            nxt = app._enqueue("https://www.sbs.com.au/ondemand/video/9", self._opts())
            for _ in (other, nxt):
                iid = q.get()
                if app._size_pace(iid):
                    app._size_one(iid)
            self.assertEqual([round(t, 3) for _u, t in calls], [1020.0, 1022.0])
            self.assertEqual(sleeps, [])                  # iview had no lookup yet; sbs's was 20 s ago

        held = []
        app = self._app()

        def fake_probe(exe, url, o):
            locks = app.__dict__.get("_size_site_locks", {})
            held.append(locks[app._size_site(url)].locked())
            return 123
        self._patch(ripper.gui.queue, "probe_size", fake_probe)
        self._patch(ripper.gui.queue, "tool_path", lambda name: "yt-dlp.exe")
        iid = app._enqueue("https://www.sbs.com.au/show/x", self._opts())
        app._size_one(iid)
        self.assertEqual(held, [True])   # the site's own lock is held around the lookup
        self.assertEqual(app.tree.set(iid, "size"), "< 1 MB")

    def test_the_watch_check_does_not_look_sizes_up(self):
        def explode(*a, **k):
            raise AssertionError("a watch check must never probe a size")
        self._patch(ripper.gui.queue, "probe_size", explode)
        self._patch(ripper.gui.library, "save_watch", lambda w: None)
        self._patch(ripper.gui.library, "write_stamp", lambda p: None)
        app = self._app()
        app.watch = [{"url": "https://www.tvnz.co.nz/shows/x", "name": "X", "match": ""}]
        app._fill_watch = lambda: None
        app.opts = lambda: self._opts()      # watch_check builds the row's options from these
        started = []
        app.start = lambda: started.append(1)
        app.watch_check = getattr(rr.App, "watch_check").__get__(app)
        app.watch_check()
        iid = next(iter(app.items))
        self.assertEqual(app.tree.values[iid][1], "Watch: X")
        self.assertEqual((app._workers, app.tree.set(iid, "size")), ([], ""))
        self.assertEqual(started, [1])   # the check still starts the queue as it always did
        # ... and the sizes arrive when the user looks at the queue tab
        app.tabs = SimpleNamespace(select=lambda: "queuepage", index=lambda w: 0)
        app._on_tab_seen_queue()
        self.assertEqual(len(app._workers), 1)
        self.assertEqual(app.__dict__["_size_q"].qsize(), 1)

    def test_looking_at_the_queue_tab_fills_the_missing_sizes(self):
        app = self._app()
        app.tabs = SimpleNamespace(select=lambda: "queuepage", index=lambda w: 0)
        app.items = {"a": {"url": "https://svc.test/a", "status": "Queued", "opts": {}},
                     "b": {"url": "https://svc.test/b", "status": "Queued", "opts": {},
                           "size": "1.0 GB"},
                     "c": {"url": "https://svc.test/c", "status": "Working", "opts": {}}}
        app._on_tab_seen_queue()
        self.assertEqual(len(app._workers), 1)
        self.assertEqual(app.__dict__["_size_q"].qsize(), 1)     # only the row that lacks one
        app._on_tab_seen_queue()                                 # again: no duplicate
        self.assertEqual(app.__dict__["_size_q"].qsize(), 1)
        app.tabs = SimpleNamespace(select=lambda: "otherpage", index=lambda w: 1)
        app._on_tab_seen_queue()
        self.assertEqual(app.__dict__["_size_q"].qsize(), 1)     # not looking at the queue

    def test_the_wiring_carries_the_new_pieces(self):
        import inspect
        self.assertIn("<<NotebookTabChanged>>", inspect.getsource(rr.App._build))
        self.assertIn("_on_tab_seen_queue", inspect.getsource(rr.App._build))
        self.assertIn("probe=False", inspect.getsource(rr.App.watch_check))
        self.assertIn("login_site", inspect.getsource(rr.App._size_one))
        self.assertIn("_size_site_locks", inspect.getsource(rr.App._size_one))
        dlg = inspect.getsource(ripper.gui.dialogs.DialogsMixin.settings_dialog)
        self.assertIn("Estimate download sizes", dlg)
        self.assertIn('self.v["size_estimates"]', dlg)


class PumpRowStateTests(unittest.TestCase):
    """Phase 5f: the pump threads in _capture and run_capture used to run the
    row's log() without the calling row's thread-local state (row, item_lines,
    item_log, cert_failed), so a failed recipe page read lost the error from
    the row's log/lines (no friendly status) and never refreshed the hang
    watchdog. The pump now carries the calling row's state across."""

    ERR = "ERROR: HTTP Error 503: Service Unavailable"
    FRIENDLY = ("The site is having a rough patch on its end (bad gateway) "
                "- wait a few minutes, then Retry")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pumptls-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        tls = ripper.gui.queue.QueueMixin._tls
        missing = object()
        saved = {k: getattr(tls, k, missing)
                 for k in ("row", "item_lines", "item_log", "cert_failed")}

        def restore():
            for k, v in saved.items():
                if v is missing:
                    try:
                        delattr(tls, k)
                    except AttributeError:
                        pass
                else:
                    setattr(tls, k, v)
        self.addCleanup(restore)
        self.tls = tls

    def _app(self):
        app = object.__new__(rr.App)
        app.q = SimpleNamespace(put=lambda *a: None)
        app.stop_flag = False
        app._set_proc = lambda p: None
        clock = {"t": 100.0}

        def the_clock():
            clock["t"] += 1.0
            return clock["t"]
        app.watchdog_down = 60
        app.watchdog_mux = 120
        app.watchdog_sleep = 0
        app.watchdog_tick = 0.05
        app.watch_clock = the_clock
        return app

    def _row(self, app, iid="i1"):
        # the calling row's own thread state, as _worker_loop sets it
        self.tls.row = iid
        self.tls.item_lines = []
        self.tls.item_log = ["10:00:00  https://www.sbs.com.au/ondemand/video/1"]
        self.tls.cert_failed = False
        item = {"opts": {"outdir": self.tmp}, "started": time.time()}
        ev = app._watch_start(iid, item)

        def stop():
            app._watch_stop(iid, ev)
            ev.wait(10)
        self.addCleanup(stop)
        return app.item_log, app.item_lines, item

    @staticmethod
    def _py_err(text):
        return [_sys.executable, "-c",
                "import sys; sys.stderr.write(%r + chr(10)); sys.stderr.flush()" % text]

    def test_capture_pump_thread_fills_the_row_log_and_wakes_the_watchdog(self):
        app = self._app()
        lines, item_lines, _item = self._row(app)
        before = app._watch_acts["i1"]["out"]
        code, _out, err = app._capture(self._py_err(self.ERR))
        self.assertIn(self.ERR, err)
        self.assertIn(self.ERR, lines,
                      "the row's own log missed the capture pump thread's line")
        self.assertTrue(any(self.ERR in l for l in item_lines),
                        "the row's error lines missed the capture output")
        self.assertEqual(ripper.logs.friendly_error(item_lines), self.FRIENDLY)
        self.assertGreater(app._watch_acts["i1"]["out"], before,
                           "the watchdog saw no activity from the capture pump thread")

    def test_capture_pump_thread_carries_a_certificate_failure_back(self):
        app = self._app()
        self.tls.row = "i1"
        self.tls.item_lines = []
        self.tls.item_log = []
        self.tls.cert_failed = False
        app._capture(self._py_err("ERROR: CERTIFICATE_VERIFY_FAILED: self-signed"))
        self.assertTrue(app.cert_failed,
                        "a certificate failure on the pump thread never reached the row thread")

    def test_run_capture_pump_thread_fills_the_row_log_and_wakes_the_watchdog(self):
        app = self._app()
        lines, item_lines, _item = self._row(app)
        before = app._watch_acts["i1"]["out"]
        code, _out = ripper.jobs.run_capture(self._py_err(self.ERR), app.log,
                                             lambda p: None)
        self.assertEqual(code, 0)
        self.assertIn(self.ERR, lines,
                      "the row's own log missed the run_capture pump thread's line")
        self.assertTrue(any(self.ERR in l for l in item_lines))
        self.assertEqual(ripper.logs.friendly_error(item_lines), self.FRIENDLY)
        self.assertGreater(app._watch_acts["i1"]["out"], before,
                           "the watchdog saw no activity from the run_capture pump thread")

    def test_a_failed_recipe_page_read_keeps_its_friendly_status_and_watchdog_activity(self):
        app = self._app()
        lines, item_lines, _item = self._row(app)
        exe = os.path.join(self.tmp, "fake-yt-dlp.cmd")
        with open(exe, "w", encoding="utf-8") as f:
            f.write('@echo off\r\n"%s" -c "import sys; sys.stderr.write(\'ERROR: HTTP Error '
                    '503: Service Unavailable\' + chr(10)); sys.exit(1)"\r\n' % _sys.executable)
        before = app._watch_acts["i1"]["out"]
        st = SimpleNamespace(status=lambda *a, **k: None)
        o = dict(ripper.paths.DEFAULTS, outdir=self.tmp, archive=False, onlynew=False,
                 playlist=False)
        item = {"url": "https://www.sbs.com.au/ondemand/video/123", "opts": o}
        with self.assertRaises(ripper.sites.RecipeFallback):
            app._recipe_prepare(exe, "i1", item, ("sbs.com.au", {"name": "SBS On Demand"}),
                                None, st)
        self.assertTrue(any(self.ERR in l for l in lines),
                        "the failed recipe page read never reached the row's log")
        self.assertEqual(ripper.logs.friendly_error(item_lines), self.FRIENDLY)
        self.assertGreater(app._watch_acts["i1"]["out"], before,
                           "the recipe page-read pump thread never refreshed the watchdog")


class ScheduledRateTests(unittest.TestCase):
    """scheduled_rate: the daytime speed limit inside its hours, else the normal one."""

    def test_an_epoch_zero_clock_is_a_time_not_missing(self):
        o = {"sched_on": True, "sched_from": "00:00", "sched_to": "00:01",
             "sched_rate": "2M", "rate": "8M"}
        # localtime(0) = 00:00:30 (inside the window); "no argument" = midday (outside)
        zero = time.struct_time((1970, 1, 1, 0, 0, 30, 3, 1, -1))
        noon = time.struct_time((2026, 1, 1, 12, 0, 0, 3, 1, -1))

        def fake_localtime(secs=None):
            return zero if secs is not None else noon

        with mock.patch.object(ripper.jobs.time, "localtime", side_effect=fake_localtime):
            self.assertEqual(ripper.jobs.scheduled_rate(o, now=0), "2M",
                             "now=0 fell through to the current wall clock")
            self.assertEqual(ripper.jobs.scheduled_rate(o, now=None), "8M")

