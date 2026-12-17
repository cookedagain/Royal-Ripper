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

from tests._common import (  # noqa: F401
    mock,
    os,
    ripper,
    tempfile,
    unittest,
)
from tests.suite_state import StateSandbox, _global_patch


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
