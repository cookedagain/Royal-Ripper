"""Phase 3 (disk and file simulations): the row status stays plain English when
the disk fills up, the save folder vanishes or the antivirus holds a file; a
reserved-name work folder (CON, NUL, COM1) gets the same underscore prefix
nice_name gives show folders; and the good behaviours the probes found - a
vanished save folder is recreated, a full disk never damages state files -
stay that way. Written failing-first where something was missing.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import builtins
import http.server
import shutil
import threading

from types import SimpleNamespace

from tests._common import (  # noqa: F401
    mock,
    os,
    ripper,
    rr,
    tempfile,
    unittest,
)
from tests.suite_state import StateSandbox, _global_patch


def _missing_root():
    """A drive letter that really doesn't exist on this PC (fast local probe)."""
    for letter in "QRUVWYZ":
        root = "%s:\\" % letter
        if not os.path.exists(root):
            return root
    return None


class FriendlyDiskFileErrors(unittest.TestCase):
    """The Status column's words for the disk-and-file failures Phase 3 simulates."""

    def test_disk_full_and_read_only_keep_their_plain_words(self):
        self.assertEqual(ripper.logs.friendly_error(
            ["OSError: [Errno 28] No space left on device"]), "The save drive is full")
        self.assertEqual(ripper.logs.friendly_error(
            ["[WinError 5] Access is denied."]),
            "Can't save there - pick another folder in Settings")

    def test_a_vanished_save_folder_says_so(self):
        self.assertEqual(ripper.logs.friendly_error(
            ["[WinError 3] The system cannot find the path specified: 'X'"]),
            "The save folder is gone - plug the drive back in or pick another folder in Settings")
        self.assertEqual(ripper.logs.friendly_error(
            ["FileNotFoundError: [Errno 2] No such file or directory: 'X'"]),
            "The save folder is gone - plug the drive back in or pick another folder in Settings")

    def test_an_antivirus_held_file_says_what_to_do(self):
        self.assertEqual(ripper.logs.friendly_error(
            ["[WinError 32] The process cannot access the file because it is being "
             "used by another process: 'X'"]),
            "Windows held a file (antivirus?) - it usually clears; Retry in a minute")

    def test_a_too_long_save_path_says_so(self):
        self.assertEqual(ripper.logs.friendly_error(
            ["[Error 206] The filename or extension is too long: 'X'"]),
            "The save path is too long for Windows - pick a shorter folder in Settings")

    def test_a_401_says_to_sign_in_again(self):
        self.assertEqual(ripper.logs.friendly_error(
            ["ERROR: [youtube] x: Unable to download webpage: HTTP Error 401: Unauthorized"]),
            "The site wants you signed in, or your sign-in ran out - sign in again, then Retry")
        self.assertEqual(ripper.logs.friendly_error(["HTTP Error 401"]),
                         "The site wants you signed in, or your sign-in ran out - sign in again, then Retry")

    def test_a_partial_content_http_line_is_not_a_path_error(self):
        self.assertIsNone(ripper.logs.friendly_error(["HTTP Error 206: Partial content"]))


class SafeNameReserved(unittest.TestCase):
    """The work folder's name (safe_name) must not be a bare Windows device name -
    makedirs('...\\CON') fails on older Windows 10, failing the whole row."""

    def test_reserved_names_get_the_underscore_prefix(self):
        for name in ("CON", "con", "NUL", "COM1", "LPT9", "PRN", "AUX"):
            self.assertEqual(ripper.jobs.safe_name(name), "_" + name, name)

    def test_ordinary_names_are_untouched(self):
        self.assertEqual(ripper.jobs.safe_name("BV1fz441N7qz"), "BV1fz441N7qz")
        self.assertEqual(ripper.jobs.safe_name("Example Show S01E01"), "Example_Show_S01E01")
        self.assertEqual(ripper.jobs.safe_name("a_b.c-d"), "a_b.c-d")


class MoveFinishedVanishedFolder(StateSandbox):
    """The good probe findings, pinned so they stay: a vanished save folder is
    recreated (the completed file isn't lost), and a full disk never damages
    the state files."""

    def test_a_vanished_save_folder_is_recreated_and_the_file_lands(self):
        work = _os.path.join(self.base, "work", "sub")
        outdir = _os.path.join(self.base, "downloads")
        _os.makedirs(work, exist_ok=True)
        _os.makedirs(outdir, exist_ok=True)
        with open(_os.path.join(work, "done.mp4"), "wb") as f:
            f.write(b"x" * 100)
        shutil.rmtree(outdir)  # the USB stick left mid-download
        lines = []
        self.assertEqual(ripper.jobs.move_finished(work, outdir, lines.append), 1)
        self.assertTrue(_os.path.exists(_os.path.join(outdir, "done.mp4")),
                        "the completed file lands in the recreated save folder")

    def test_a_full_disk_never_damages_the_queue_file(self):
        qfile = _os.path.join(self.base, "queue.json")
        with open(qfile, "w", encoding="utf-8") as f:
            f.write("[]")
        _global_patch(self, ripper.jobs, "QUEUE_FILE", qfile)
        with mock.patch.object(ripper.paths, "write_atomic",
                               side_effect=OSError(28, "No space left on device")):
            ripper.jobs.save_queue([{"url": "https://iview.abc.net.au/x", "opts": {},
                                     "status": "Queued", "title": "T"}])  # quiet, no raise
        with open(qfile, encoding="utf-8") as f:
            self.assertEqual(f.read(), "[]", "the old queue file survives a full disk")

    def test_a_full_disk_write_leaves_a_temp_the_startup_sweep_takes(self):
        target = _os.path.join(self.base, "settings.json")
        with open(target, "w", encoding="utf-8") as f:
            f.write('{"keep": "old"}')
        real_open = builtins.open

        class Full:
            def __init__(self, f):
                self._f = f
            def write(self, text):
                raise OSError(28, "No space left on device")
            def __enter__(self):
                return self
            def __exit__(self, *a):
                self._f.close()

        def full_open(file, mode="r", *a, **k):
            f = real_open(file, mode, *a, **k)
            if str(file).endswith(".new") and "w" in mode:
                return Full(f)
            return f

        with mock.patch.object(builtins, "open", full_open):
            with self.assertRaises(OSError):
                ripper.paths.write_atomic(target, '{"new": 1}')
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), '{"keep": "old"}')
        self.assertTrue(_os.path.exists(target + ".new"), "the half-written temp is left")
        _global_patch(self, ripper.paths, "BASE_DIR", self.base)
        _global_patch(self, ripper.paths, "LOG_DIR", _os.path.join(self.base, "logs"))
        self.assertEqual(ripper.paths.sweep_new_temps(), 1,
                         "the next startup sweeps the temp the full disk left")


class UpdateDownloadFullDisk(unittest.TestCase):
    """The updater's download (net.fetch) under a full disk: plain raise, temp
    cleaned, the old file untouched."""

    def test_a_full_disk_keeps_the_old_download_and_cleans_the_temp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        dest = _os.path.join(d.name, "dl.zip")
        tmp = dest + ".part"
        with open(dest, "wb") as f:
            f.write(b"old")

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "100000")
                self.end_headers()
                self.wfile.write(b"x" * 100000)
            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        real_open = builtins.open

        class Full:
            def __init__(self, f):
                self._f = f
            def write(self, b):
                raise OSError(28, "No space left on device")
            def __enter__(self):
                return self
            def __exit__(self, *a):
                self._f.close()

        def full_open(file, mode="r", *a, **k):
            f = real_open(file, mode, *a, **k)
            if str(file) == tmp:
                return Full(f)
            return f

        with mock.patch.object(builtins, "open", full_open):
            with self.assertRaises(OSError):
                ripper.net.fetch("http://127.0.0.1:%d/f.zip" % srv.server_address[1],
                                 dest, lambda t: None)
        self.assertFalse(_os.path.exists(tmp), "the half-downloaded temp is cleaned")
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"old", "the old download is untouched")


class SaveVolumeGuard(unittest.TestCase):
    """Owner check 2: a vanished save folder is recreated only when its drive root
    still exists AND it is the same volume the folder was last used on - otherwise
    move_finished refuses (SaveFolderGone) and the queue pauses, instead of writing
    onto whatever drive now has that letter."""

    GONE_TEXT = ("Your save folder on %s isn't there - plug the drive back in "
                 "or pick another folder")

    def _work_with_file(self, d):
        work = os.path.join(d, "work")
        os.makedirs(work)
        with open(os.path.join(work, "done.mp4"), "wb") as f:
            f.write(b"x" * 100)
        return work

    def test_a_gone_drive_is_refused_not_recreated(self):
        root = _missing_root()
        if not root:
            self.skipTest("every probe drive letter exists on this PC")
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        work = self._work_with_file(d.name)
        with self.assertRaises(ripper.jobs.SaveFolderGone) as caught:
            ripper.jobs.move_finished(work, os.path.join(root, "TV"), lambda t: None)
        self.assertEqual(str(caught.exception), self.GONE_TEXT % root)
        self.assertFalse(os.path.exists(os.path.join(root, "TV")),
                         "nothing was recreated on the gone drive")
        self.assertTrue(os.path.exists(os.path.join(work, "done.mp4")),
                        "the completed file stays in the work folder")

    def test_a_swapped_volume_is_refused(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        work = self._work_with_file(d.name)
        outdir = os.path.join(d.name, "downloads")  # missing: the recreate is what's guarded
        with mock.patch.object(ripper.jobs, "volume_serial", lambda p: 999):
            with self.assertRaises(ripper.jobs.SaveFolderGone):
                ripper.jobs.move_finished(work, outdir, lambda t: None, serial=1234)
        self.assertFalse(os.path.exists(outdir), "nothing was written to the other stick")

    def test_the_same_volume_still_recreates(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        work = self._work_with_file(d.name)
        outdir = os.path.join(d.name, "downloads")
        with mock.patch.object(ripper.jobs, "volume_serial", lambda p: 1234):
            self.assertEqual(ripper.jobs.move_finished(work, outdir, lambda t: None,
                                                       serial=1234), 1)
        self.assertTrue(os.path.exists(os.path.join(outdir, "done.mp4")),
                        "the same stick's folder is still recreated and filled")

    def test_an_unmeasurable_volume_falls_back_to_the_root_check(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        work = self._work_with_file(d.name)
        outdir = os.path.join(d.name, "downloads")
        with mock.patch.object(ripper.jobs, "volume_serial", lambda p: None):
            self.assertEqual(ripper.jobs.move_finished(work, outdir, lambda t: None,
                                                       serial=1234), 1)
        self.assertTrue(os.path.exists(os.path.join(outdir, "done.mp4")))

    def test_save_folder_problem_reports_each_case(self):
        root = _missing_root()
        if root:
            self.assertEqual(ripper.jobs.save_folder_problem(os.path.join(root, "TV")),
                             self.GONE_TEXT % root, "a gone drive root says so")
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.assertIsNone(ripper.jobs.save_folder_problem(d.name),
                          "a healthy folder is no problem")
        self.assertIsNone(ripper.jobs.save_folder_problem(os.path.join(d.name, "new")),
                          "a missing folder on a healthy drive is recreatable")
        with mock.patch.object(ripper.jobs, "volume_serial", lambda p: 999):
            self.assertEqual(ripper.jobs.save_folder_problem(os.path.join(d.name, "new"),
                                                             serial=1234),
                             self.GONE_TEXT % ripper.jobs.drive_root(d.name),
                             "a different volume on the letter says so")
            self.assertIsNone(ripper.jobs.save_folder_problem(d.name, serial=999))


class SaveFolderPause(unittest.TestCase):
    """The queue pauses with the owner's plain message instead of writing anywhere:
    the pickup gate stops the queue before a row starts, a row that hits the gone
    drive mid-download fails and stops the rest, and the serial the check compares
    against is recorded while the folder was last fine."""

    def _pause_app(self, outdir, serial=None):
        posted, logged, dialogs, notes = [], [], [], []
        app = SimpleNamespace(
            stop_flag=False, parallel_n=1,
            run_stats={"done": 0, "failed": 0, "new": []},
            items={"i1": {"url": "https://example.com/e1", "status": "Queued",
                          "opts": dict(ripper.paths.DEFAULTS, outdir=outdir,
                                       receipts=False, autoretry=False)}},
            q=SimpleNamespace(put=posted.append),
            log=logged.append,
            ui=lambda fn: fn(),
            proc=None, item_lines=[], item_log=[],
            _save_serial=serial, _save_serial_path="")
        for name in ("_next", "_save_folder_problem", "_pause_for_save_folder",
                     "_record_save_volume", "_apply_pause", "_arm_auto_retry",
                     "_worker_loop", "_bump",
                     "_watch_start", "_watch_stage", "_watch_stop", "_watch_progress"):
            setattr(app, name, getattr(rr.App, name).__get__(app, rr.App))
        return app, posted, logged, dialogs, notes

    MSG = ("Your save folder on E:\\ isn't there - plug the drive back in "
           "or pick another folder")

    def _pause_patches(self, dialogs, notes):
        return [mock.patch.object(ripper.gui.queue.messagebox, "showwarning",
                                  lambda *a, **k: dialogs.append(a)),
                mock.patch.object(ripper.gui.queue, "notify",
                                  lambda *a, **k: notes.append(a))]

    def test_the_queue_pauses_when_the_save_drive_is_gone(self):
        app, posted, logged, dialogs, notes = self._pause_app("E:\\TV")
        patches = [mock.patch.object(ripper.gui.queue, "save_folder_problem",
                                     lambda outdir, serial=None: self.MSG)]
        patches += self._pause_patches(dialogs, notes)
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        app._worker_loop("yt-dlp")
        self.assertTrue(app.stop_flag, "the whole queue stops")
        self.assertEqual(app.items["i1"]["status"], "Queued",
                         "the row goes back to the queue for the next Start")
        self.assertIn(("item", "i1", {"status": "Waiting - save folder missing"}), posted)
        self.assertEqual(len(dialogs), 1, "one plain warning dialog")
        self.assertEqual(len(notes), 1, "one notification")
        self.assertIn(self.MSG, "\n".join(logged))

    def test_a_swapped_volume_pauses_through_the_real_check(self):
        app, posted, logged, dialogs, notes = self._pause_app("E:\\TV", serial=1234)
        patches = [mock.patch.object(ripper.gui.queue, "save_folder_problem",
                                     ripper.jobs.save_folder_problem),
                   mock.patch.object(ripper.jobs, "volume_serial", lambda p: 999)]
        patches += self._pause_patches(dialogs, notes)
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        app._worker_loop("yt-dlp")
        self.assertTrue(app.stop_flag)
        self.assertIn(("item", "i1", {"status": "Waiting - save folder missing"}), posted)

    def test_a_row_hitting_the_gone_drive_mid_download_fails_and_pauses_the_queue(self):
        app, posted, logged, dialogs, notes = self._pause_app("E:\\TV")

        def gone(exe, iid, item):
            raise OSError("[WinError 3] The system cannot find the path specified: 'E:\\TV'")
        app._run_item = gone
        answers = [None]  # the pickup check passes (the drive was there a moment ago)...

        def problem(outdir, serial=None):
            return answers.pop(0) if answers else self.MSG  # ...then the drive is gone
        patches = [mock.patch.object(ripper.gui.queue, "save_folder_problem", problem)]
        patches += self._pause_patches(dialogs, notes)
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        app._worker_loop("yt-dlp")
        self.assertEqual(app.items["i1"]["status"], "Failed", "the row itself fails")
        self.assertTrue(app.stop_flag, "and the rest of the queue waits for Start")
        self.assertTrue(any("Couldn't download" in line for line in logged))
        self.assertEqual(len(dialogs), 1)

    def test_the_pause_is_announced_once_but_logged_each_time(self):
        app, posted, logged, dialogs, notes = self._pause_app("E:\\TV")
        patches = [mock.patch.object(ripper.gui.queue, "save_folder_problem",
                                     lambda outdir, serial=None: self.MSG)]
        patches += self._pause_patches(dialogs, notes)
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        app._pause_for_save_folder("i1", app.items["i1"], "first words")
        app._pause_for_save_folder("i1", app.items["i1"], "second words")
        self.assertEqual(len(dialogs), 1, "a second row's pause adds no dialog")
        self.assertEqual(len(notes), 1)
        self.assertEqual(["first words", "second words"], logged)

    def test_the_serial_is_recorded_while_the_folder_is_fine(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        app, _posted, _logged, _dialogs, _notes = self._pause_app(d.name)
        with mock.patch.object(ripper.gui.queue, "volume_serial", lambda p: 424242):
            app._record_save_volume(d.name)
        self.assertEqual(app._save_serial, 424242)
        self.assertEqual(app._save_serial_path, d.name)
        with mock.patch.object(ripper.gui.queue, "volume_serial", lambda p: None):
            app._record_save_volume(d.name)
        self.assertIsNone(app._save_serial, "an unmeasurable drive records nothing to compare")
        self.assertIsNone(app._save_folder_problem(d.name))


class GoneFolderRowFlow(unittest.TestCase):
    """The two row-level trip points: an audio row whose completed files can't move
    (the folder vanished under it) stops instead of failing, and the recipe route
    pauses before it writes anything into the save folder."""

    def _run_audio_item(self, outdir, extra_patches=()):
        o = dict(ripper.paths.DEFAULTS, outdir=outdir, mode="Audio")

        class FakeProc:
            stdout = ()
            pid = 0
            def wait(self):
                return 0
            def poll(self):
                return 0
            def kill(self):
                pass

        app = SimpleNamespace(stop_flag=False, q=SimpleNamespace(put=lambda *a: None),
                              log=lambda t: None, proc=None, item_lines=[], items={},
                              _capture=lambda *a, **k: (0, "", ""))
        app._run_item_with = rr.App._run_item_with.__get__(app, rr.App)
        app._run_ytdlp = rr.App._run_ytdlp.__get__(app, rr.App)
        app._run_ytdlp_once = rr.App._run_ytdlp_once.__get__(app, rr.App)
        app._set_proc = rr.App._set_proc.__get__(app, rr.App)
        app._watch_stage = rr.App._watch_stage.__get__(app, rr.App)
        app._save_folder_problem = rr.App._save_folder_problem.__get__(app, rr.App)
        app._pause_for_save_folder = rr.App._pause_for_save_folder.__get__(app, rr.App)
        app.ui = rr.App.ui.__get__(app)
        item = {"url": "https://example.com/e1.mp3", "opts": o}
        patches = [mock.patch.object(ripper.jobs, "save_folder_problem",
                                     lambda outdir_, serial=None: "gone!"),
                   mock.patch.object(ripper.gui.queue, "popen", lambda args, **k: FakeProc()),
                   mock.patch.object(ripper.gui.queue.messagebox, "showwarning",
                                     lambda *a, **k: None),
                   mock.patch.object(ripper.gui.queue, "notify", lambda *a, **k: None)]
        patches += list(extra_patches)
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return rr.App._run_item_with(app, "yt-dlp", "i1", item, o, None), app

    def test_an_audio_row_stops_instead_of_failing_when_the_save_folder_vanished(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        outdir = os.path.join(d.name, "downloads")
        real_isdir = ripper.jobs.os.path.isdir

        def vanished(p):
            return False if os.path.abspath(p) == os.path.abspath(outdir) else real_isdir(p)

        result, app = self._run_audio_item(
            outdir, [mock.patch.object(ripper.jobs.os.path, "isdir", vanished)])
        self.assertEqual(result, ("Stopped", 0, "Waiting - save folder missing"))
        self.assertTrue(app.stop_flag)
        self.assertTrue(os.path.isdir(os.path.join(outdir, ripper.jobs.AUDIO_WORK)),
                        "the work folder (and its completed files) stay put")

    def _recipe_app(self):
        logged = []
        app = SimpleNamespace(stop_flag=False, q=SimpleNamespace(put=lambda *a: None),
                              log=logged.append, item_lines=[])
        app._recipe_finish = rr.App._recipe_finish.__get__(app, rr.App)
        app._set_proc = rr.App._set_proc.__get__(app, rr.App)
        app._watch_stage = rr.App._watch_stage.__get__(app, rr.App)
        app._save_folder_problem = rr.App._save_folder_problem.__get__(app, rr.App)
        app._pause_for_save_folder = rr.App._pause_for_save_folder.__get__(app, rr.App)
        app.ui = lambda fn: fn()
        return app, logged

    def _st(self, tmp, final="out.mkv"):
        o = dict(ripper.paths.DEFAULTS, outdir=tmp)
        return SimpleNamespace(o=o, info={}, final=os.path.join(tmp, final),
                               work=os.path.join(tmp, "work"),
                               media=[os.path.join(tmp, "v.mp4")], subs=[],
                               r={"name": "Fake"}, status=lambda *a, **k: None)

    def _recipe_patches(self, extra):
        patches = [mock.patch.object(ripper.gui.queue, "tool_path",
                                     lambda name: "C:\\fake\\%s.exe" % name),
                   mock.patch.object(ripper.gui.queue.messagebox, "showwarning",
                                     lambda *a, **k: None),
                   mock.patch.object(ripper.gui.queue, "notify", lambda *a, **k: None)]
        return patches + extra

    def test_the_recipe_route_pauses_before_writing_when_the_save_folder_is_gone(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        outdir = os.path.join(d.name, "sub")
        app, _logged = self._recipe_app()
        st = self._st(outdir)
        item = {"opts": st.o}
        patches = self._recipe_patches([
            mock.patch.object(ripper.gui.queue, "save_folder_problem",
                              lambda outdir_, serial=None: "gone!"),
            mock.patch.object(ripper.gui.queue, "mux_mkvmerge",
                              mock.MagicMock(side_effect=AssertionError("mux ran"))),
            mock.patch.object(ripper.gui.queue, "mux_pack",
                              mock.MagicMock(side_effect=AssertionError("mux ran")))])
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.assertEqual(app._recipe_finish("yt-dlp", "i1", item, st),
                         ("Stopped", 0, "Waiting - save folder missing"))
        self.assertTrue(app.stop_flag)
        self.assertFalse(os.path.exists(outdir),
                         "the save folder was not recreated on the wrong volume")

    def test_a_disk_full_mux_reports_the_drive_being_full(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        app, logged = self._recipe_app()
        st = self._st(d.name)
        item = {"opts": st.o}

        def log_like_the_app(text):
            logged.append(text)
            if ripper.jobs.keeps_item_line(text):
                app.item_lines.append(text)

        app.log = log_like_the_app
        patches = self._recipe_patches([
            mock.patch.object(ripper.gui.queue, "mux_mkvmerge",
                              mock.MagicMock(side_effect=RuntimeError(
                                  "mkvmerge couldn't mux the file: Error: "
                                  "No space left on device"))),
            mock.patch.object(ripper.gui.queue, "mux_pack",
                              mock.MagicMock(side_effect=RuntimeError(
                                  "ffmpeg couldn't mux the file: No space left on device")))])
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.assertEqual(app._recipe_finish("yt-dlp", "i1", item, st), ("Failed", 1))
        self.assertEqual(ripper.logs.friendly_error(app.item_lines),
                         "The save drive is full",
                         "the words the failed row shows come from the ffmpeg fallback")


    def test_a_stuck_final_rename_fails_gracefully_without_a_remux(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        app, logged = self._recipe_app()
        st = self._st(d.name)
        item = {"opts": st.o}

        def log_like_the_app(text):
            logged.append(text)
            if ripper.jobs.keeps_item_line(text):
                app.item_lines.append(text)

        app.log = log_like_the_app
        stuck = ripper.jobs.RenameStuck(
            "Couldn't move the finished file into place - another program kept holding "
            "it (often the antivirus scanning a fresh download): [WinError 5] "
            "Access is denied: some path")
        patches = self._recipe_patches([
            mock.patch.object(ripper.gui.queue, "mux_mkvmerge", mock.MagicMock(side_effect=stuck)),
            mock.patch.object(ripper.gui.queue, "mux_pack",
                              mock.MagicMock(side_effect=AssertionError("the mux re-ran")))])
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.assertEqual(app._recipe_finish("yt-dlp", "i1", item, st), ("Failed", 1))
        ripper.gui.queue.mux_pack.assert_not_called()
        self.assertEqual(ripper.logs.friendly_error(app.item_lines),
                         "The finished file was held by another program (often the "
                         "antivirus scanning a fresh download) - Retry; the download "
                         "resumes where it left off",
                         "not the save-folder advice - the folder is fine")


class ObservedGoodPins(unittest.TestCase):
    """The probe behaviours that were already right, pinned so they stay (check 1)."""

    def test_an_antivirus_held_replace_leaves_the_old_file_and_no_temp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        target = os.path.join(d.name, "f.json")
        with open(target, "w", encoding="utf-8") as f:
            f.write('{"a": 1}')

        def denied(src, dst):
            raise OSError(5, "Access is denied")

        with mock.patch.object(ripper.paths.os, "replace", denied):
            with self.assertRaises(OSError):
                ripper.paths.write_atomic(target, '{"b": 2}')
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), '{"a": 1}', "the old file is intact")
        self.assertFalse(os.path.exists(target + ".new"), "the temp is cleaned up")

    def test_a_held_destination_leaves_the_file_in_work_and_says_so(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        work = os.path.join(d.name, "work")
        outdir = os.path.join(d.name, "downloads")
        os.makedirs(work)
        os.makedirs(outdir)
        with open(os.path.join(work, "done.mp4"), "wb") as f:
            f.write(b"x" * 100)

        def denied(src, dst):
            raise OSError(5, "Access is denied")

        lines = []
        with mock.patch.object(ripper.jobs.os, "replace", denied):
            self.assertEqual(ripper.jobs.move_finished(work, outdir, lines.append), 0)
        self.assertTrue(any("Couldn't move done.mp4 into the save folder" in l
                            for l in lines), "the plain words name the held file")
        self.assertTrue(os.path.exists(os.path.join(work, "done.mp4")),
                        "the file stays in the work folder (the antivirus retry covers it)")

    def test_a_path_over_260_characters_still_saves(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        deep = d.name
        while len(deep) < 262:
            deep = os.path.join(deep, "dddddddddddddddddddddddddddddddd")
        target = os.path.join(deep, "f.json")
        ripper.paths.write_atomic(target, '{"deep": 1}')
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), '{"deep": 1}')
        work = os.path.join(d.name, "work")
        os.makedirs(work)
        with open(os.path.join(work, "done.mp4"), "wb") as f:
            f.write(b"x")
        self.assertGreater(len(os.path.join(deep, "done.mp4")), 260)
        self.assertEqual(ripper.jobs.move_finished(work, deep, lambda t: None), 1,
                         "the completed file moves into the deep save folder")

    def test_the_free_space_check_walks_up_to_the_live_drive(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        free = ripper.jobs.disk_free_gb(os.path.join(d.name, "no", "such", "dir"))
        self.assertIsInstance(free, float)
        self.assertGreater(free, 0.0, "the walk-up finds the drive that is really there")


class FilenameZoo(unittest.TestCase):
    """The titles the plan lists - emoji, accents, Chinese, Arabic, trailing dots and
    spaces, every illegal character - become Windows-safe folder names that survive a
    real create-and-list round trip (probe P7/P7c)."""

    TITLES = ("Movie 🎬 Première", "中文标题剧集", "برنامج عربي", "Trailing dots...  ",
              "Bad <>:\"/\\|?* Chars", "a" * 200, "Māori Weather 🎬 Pokémon S01E01")

    def test_every_title_makes_a_real_windows_safe_folder(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for title in self.TITLES:
            name = ripper.paths.nice_name(title)
            for ch in '<>:"/\\|?*':
                self.assertNotIn(ch, name, title)
            self.assertEqual(name, name.rstrip(" ."), title)
            self.assertLessEqual(len(name), 120, title)
            folder = os.path.join(d.name, name)
            os.makedirs(folder)  # a bare makedirs is what the save folder code does
            self.assertIn(name, os.listdir(d.name), title)
