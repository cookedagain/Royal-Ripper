"""Phase 5 (tools and processes, plan L70-75): each tool - missing, not executable,
crashing immediately, hanging forever, printing unexpected or non-UTF-8 output,
exiting 0 with no output file, producing a 0-byte file, antivirus deleting a tool
mid-run. The tool under test is always a local fake (a python script standing in
for the exe, launched through the app's own popen path); the only real tools
touched are the local ones under RR_TEST_BIN (ffprobe / ffmpeg), skipped when
absent. No real network, and nothing survives the run as a zombie.
"""

import subprocess
import sys
import threading
import time as time_mod
from types import SimpleNamespace

from tests._common import os, ripper, tempfile, unittest, rr

test_bin = os.environ.get("RR_TEST_BIN")


def _real_tool(name):
    """The local real tool: RR_TEST_BIN first, then the dev tree's bin. None if absent."""
    if test_bin:
        p = os.path.join(test_bin, name + ".exe")
        if os.path.isfile(p):
            return p
    return ripper.tools.tool_path(name)


FAKE_TOOL = r'''
import json, os, sys, time
mode = sys.argv[1]
args = sys.argv[2:]
if mode == "quiet":            # exits 0, prints nothing, saves nothing
    sys.exit(0)
if mode == "archive":          # exits 0: the episode is already in the download archive
    print("[download] Some Episode has already been recorded in the archive")
    sys.exit(0)
if mode == "crash":            # dies at once and says nothing
    sys.exit(1)
if mode == "hang":             # one progress line, then never finishes
    print("[download]   0.0% of ~ 1.00MiB at 100.00KiB/s ETA 00:10", flush=True)
    time.sleep(600)
if mode == "hangchild":        # hangs with a grandchild - the tree-kill proof
    import subprocess
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    with open(os.environ["RR_CHILD_PID_FILE"], "w") as f:
        f.write(str(child.pid))
    print("child %d started" % child.pid, flush=True)
    time.sleep(600)
if mode == "garbage":          # non-UTF-8 bytes on stdout
    sys.stdout.buffer.write(b"\xff\xfehello\n")
    sys.stdout.buffer.flush()
    sys.exit(0)
if mode == "zerofile":         # exits 0 but the only file it saved is 0 bytes
    for i, a in enumerate(args):
        if a == "--print-to-file":
            path = os.path.join(os.environ["RR_ZERO_DIR"], "zero.mp4")
            open(path, "wb").close()
            with open(args[i + 2], "w", encoding="utf-8") as f:
                f.write(json.dumps({"filepath": path}) + "\n")
            sys.exit(0)
    sys.exit(0)
sys.exit(1)
'''


class _App(SimpleNamespace):
    proc = rr.App.proc  # the tracked-process property, so _set_proc/_kill_all work


def _make_app(outdir, urls, calls):
    items = {}
    for n, url in enumerate(urls, 1):
        items["i%d" % n] = {"url": url, "status": "Queued", "title": "Ep %d" % n,
                            "opts": dict(ripper.paths.DEFAULTS, outdir=outdir,
                                         receipts=False, autoretry=False,
                                         weatherretry=False, notify=False)}
    app = _App(
        stop_flag=False, running=False, parallel_n=1, login=None, site_logins={},
        run_stats={"done": 0, "failed": 0, "other": 0, "new": []},
        items=items, q=SimpleNamespace(put=lambda *a: None), live_procs={},
        ui=lambda fn: fn(), started=[],
        start=lambda: None, _summary=lambda: None, _finished_file=lambda i, it: None,
        tree=SimpleNamespace(exists=lambda i: False, item=lambda *a, **k: None,
                             set=lambda *a, **k: "", selection=lambda: [],
                             delete=lambda i: None),
        proc=None, item_lines=None, item_log=None,
        _save_serial=None, _save_serial_path="")
    for name in ("_next", "_worker_loop", "_bump", "_apply_pause", "_arm_auto_retry",
                 "_auto_retry_due", "_requeue_row", "_save_folder_problem",
                 "_pause_for_save_folder", "_record_save_volume", "_weather_wait",
                 "_encode_item", "_write_sidecars", "_check_item_subs",
                 "_decode_verify", "_write_receipt", "_fingerprint_item",
                 "_run_item", "_run_item_with", "_run_ytdlp", "_run_ytdlp_once",
                 "_set_proc", "_kill_all", "_pause_selected", "_paused_result",
                 "_partial_stems", "_recipe_finish", "stop"):
        setattr(app, name, getattr(rr.App, name).__get__(app, rr.App))

    def log(text):  # mirrors the window's App.log funnel: full log + the kept lines
        calls.append(text)
        if app.item_log is not None and len(app.item_log) < 5000:
            app.item_log.append(text)
        if app.item_lines is not None and ripper.jobs.keeps_item_line(text):
            app.item_lines.append(text)
    app.log = log
    return app


def _intercept(mode, script):
    """popen() with the exe swapped for our fake tool script - same popen shape."""
    def fake(args, stderr=subprocess.STDOUT):
        return subprocess.Popen([sys.executable, script, mode] + list(args),
                                stdout=subprocess.PIPE, stderr=stderr,
                                stdin=subprocess.DEVNULL, encoding="utf-8",
                                errors="replace", bufsize=1,
                                creationflags=ripper.paths.NO_WINDOW)
    return fake


class _FakeToolCase(unittest.TestCase):
    """Shared: the fake tool script on disk + a harness app driving the real worker."""

    def setUp(self):
        d = self.enterContext(tempfile.TemporaryDirectory())
        self.script = os.path.join(d, "fake_tool.py")
        with open(self.script, "w", encoding="utf-8") as f:
            f.write(FAKE_TOOL)
        self.exe = os.path.join(d, "yt-dlp.exe")  # a plain path; the fake replaces it
        self.outdir = os.path.join(d, "saved")
        os.makedirs(self.outdir, exist_ok=True)
        self._old_popen = ripper.gui.queue.popen

    def tearDown(self):
        ripper.gui.queue.popen = self._old_popen

    def _app(self, urls=("https://example.com/e1",)):
        calls = []
        return calls, _make_app(self.outdir, urls, calls)

    def _run(self, mode, urls=("https://example.com/e1",)):
        """Run the real worker loop to the end with this fake behaviour."""
        calls, app = self._app(urls)
        ripper.gui.queue.popen = _intercept(mode, self.script)
        app._worker_loop(self.exe)
        return app, calls


class ExitZeroNoFiles(_FakeToolCase):
    """The plan's 'exiting 0 with no output file': the row must not say Done when
    nothing landed - unless yt-dlp itself said the episode was already archived."""

    def test_exit_zero_with_nothing_saved_is_not_done(self):
        app, calls = self._run("quiet")
        item = app.items["i1"]
        self.assertEqual(item["status"], "Failed")
        self.assertIn("saved no file", item["shown"])
        self.assertIn("finished without saving a file", "\n".join(calls))
        self.assertEqual(item.get("files"), [])

    def test_the_download_archive_skip_stays_done(self):
        """yt-dlp exits 0 with no file when the episode is already in the download
        archive - that really is Done (there is nothing to download again)."""
        app, calls = self._run("archive")
        item = app.items["i1"]
        self.assertEqual(item["status"], "Done")
        self.assertEqual(item.get("files"), [])
        self.assertIn("has already been recorded in the archive", "\n".join(calls))


class ToolWontStart(_FakeToolCase):
    """The plan's 'missing' and 'not executable' - and an antivirus deleting the
    tool between the Start check and the spawn arrives as the same OSError."""

    def _cant_start(self, err):
        calls, app = self._app()

        def gone(args, stderr=subprocess.STDOUT):
            raise err
        ripper.gui.queue.popen = gone
        app._worker_loop(self.exe)
        return calls, app.items["i1"]

    def test_a_missing_ytdlp_row_says_what_happened(self):
        win2 = FileNotFoundError(2, "The system cannot find the file specified", None, 2)
        calls, item = self._cant_start(win2)
        self.assertEqual(item["status"], "Failed")
        self.assertIn("Reinstall", item["shown"])
        self.assertIn("Couldn't run yt-dlp", "\n".join(calls))

    def test_a_corrupt_ytdlp_row_says_what_happened(self):
        win193 = OSError(193, "%1 is not a valid Win32 application", None, 193)
        calls, item = self._cant_start(win193)
        self.assertEqual(item["status"], "Failed")
        self.assertIn("Reinstall", item["shown"])


class HungTool(_FakeToolCase):
    """The plan's 'hanging forever' and the check's 'no zombie processes left after
    Stop, Pause ... - verify by process list': real processes, really killed."""

    def _hang_run(self, mode="hang"):
        calls, app = self._app()
        ripper.gui.queue.popen = _intercept(mode, self.script)
        t = threading.Thread(target=app._worker_loop, args=(self.exe,), daemon=True)
        t.start()
        procs = []
        for _ in range(100):
            procs = list(app.__dict__.get("_running_procs") or ())
            if procs:
                break
            time_mod.sleep(0.1)
        self.assertTrue(procs, "the hung tool never got tracked")
        self.addCleanup(self._reap, procs)
        return app, calls, t, procs

    @staticmethod
    def _reap(procs):
        for p in procs:
            if p.poll() is None:
                ripper.tools.kill_tree(p)

    def test_stop_kills_a_hung_tool_and_its_children(self):
        pidfile = os.path.join(self.outdir, "childpid")
        os.environ["RR_CHILD_PID_FILE"] = pidfile
        self.addCleanup(os.environ.pop, "RR_CHILD_PID_FILE", None)
        app, calls, t, procs = self._hang_run("hangchild")
        app.stop()
        t.join(20)
        self.assertFalse(t.is_alive(), "the worker came back once the tool was killed")
        for p in procs:
            self.assertIsNotNone(p.poll(), "the hung tool survived Stop - a zombie")
        child = open(pidfile).read().strip()
        gone = False
        for _ in range(25):  # tasklist is the plan's process-list proof, child too
            r = subprocess.run(["tasklist", "/FI", "PID eq %s" % child],
                               capture_output=True, text=True,
                               creationflags=ripper.paths.NO_WINDOW)
            if child not in (r.stdout or ""):
                gone = True
                break
            time_mod.sleep(0.2)
        self.assertTrue(gone, "the tool's grandchild survived Stop - a zombie")

    def test_pause_kills_a_hung_tool_and_the_row_pauses(self):
        app, calls, t, procs = self._hang_run("hang")
        app.tree = SimpleNamespace(exists=lambda i: False, item=lambda *a, **k: None,
                                   set=lambda *a, **k: "", selection=lambda: ["i1"],
                                   delete=lambda i: None)
        app._pause_selected()
        t.join(20)
        self.assertFalse(t.is_alive())
        for p in procs:
            self.assertIsNotNone(p.poll(), "the hung tool survived Pause - a zombie")
        self.assertEqual(app.items["i1"]["status"], "Paused")

    def test_a_tool_that_starts_while_stop_was_pressed_is_killed(self):
        """The race: Stop lands between the tool's spawn and its tracking - _set_proc
        catches it and kills it at once."""
        calls, app = self._app()
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                             stdout=subprocess.DEVNULL,
                             creationflags=ripper.paths.NO_WINDOW)
        self.addCleanup(self._reap, [p])
        app.stop_flag = True
        app._set_proc(p)
        for _ in range(50):
            if p.poll() is not None:
                break
            time_mod.sleep(0.1)
        self.assertIsNotNone(p.poll(), "the just-started tool survived Stop - a zombie")


class OddOutput(_FakeToolCase):
    """The plan's 'printing unexpected or non-UTF-8 output' and 'crashing
    immediately' - the run must survive both and say something honest."""

    def test_non_utf8_output_does_not_break_the_run(self):
        app, calls = self._run("garbage")
        item = app.items["i1"]
        text = "\n".join(calls)
        self.assertIn("\ufffd\ufffdhello", text,
                      "the bytes decoded with errors='replace', not crashed")
        self.assertEqual(item["status"], "Failed")  # it also saved no file: not Done

    def test_a_tool_that_crashes_with_no_word_fails_plainly(self):
        app, calls = self._run("crash")
        item = app.items["i1"]
        self.assertEqual(item["status"], "Failed")
        self.assertIn("see the log", item["shown"])


class ZeroByteAndMux(_FakeToolCase):
    """The plan's 'producing a 0-byte file' and the mux tools: a 0-byte file never
    says Done (real ffprobe), mkvmerge-missing falls back to ffmpeg, and ffmpeg-
    missing says where to get it. Skipped when the local real tools aren't there."""

    def test_a_zero_byte_file_is_not_done(self):
        if not _real_tool("ffprobe"):
            self.skipTest("no local ffprobe")
        saved_tp = ripper.jobs.tool_path

        def test_tool(name):
            if test_bin and os.path.isfile(os.path.join(test_bin, name + ".exe")):
                return os.path.join(test_bin, name + ".exe")
            return saved_tp(name)
        ripper.jobs.tool_path = test_tool
        self.addCleanup(setattr, ripper.jobs, "tool_path", saved_tp)
        os.environ["RR_ZERO_DIR"] = tempfile.gettempdir()
        self.addCleanup(os.environ.pop, "RR_ZERO_DIR", None)
        app, calls = self._run("zerofile")
        item = app.items["i1"]
        self.assertEqual(item["status"], "Failed")
        self.assertIn("doesn't check out", item["shown"])

    def _tiny_media(self, ffmpeg, d):
        out = os.path.join(d, "tiny.mkv")
        r = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                            "-f", "lavfi", "-i", "testsrc=duration=0.4:size=128x72:rate=10",
                            "-f", "lavfi", "-i", "sine=duration=0.4",
                            "-c:v", "libx264", "-c:a", "aac", "-shortest", out],
                           capture_output=True, creationflags=ripper.paths.NO_WINDOW)
        return out if r.returncode == 0 and os.path.isfile(out) else None

    def _recipe(self, d, tiny):
        """A minimal recipe state pointing at the tiny real media file."""
        return SimpleNamespace(
            r={"name": "Test"}, url="https://example.com/e1",
            o=dict(ripper.paths.DEFAULTS, outdir=d, use_mkvmerge=True, archive=False,
                   meta=True, thumb=False),
            final=os.path.join(d, "Tiny Show - S01E01.mkv"), media=[tiny], subs=[],
            work=os.path.join(d, "work"),
            info={"title": "Tiny", "series": "Tiny Show"},
            status=lambda *a, **k: None)  # the row's stage updates, ignored here

    def test_mux_falls_back_to_ffmpeg_when_mkvmerge_is_missing(self):
        ffmpeg = _real_tool("ffmpeg")
        if not ffmpeg:
            self.skipTest("no local ffmpeg")
        d = self.enterContext(tempfile.TemporaryDirectory())
        tiny = self._tiny_media(ffmpeg, d)
        if not tiny:
            self.skipTest("ffmpeg couldn't make a test file")
        saved_tp = ripper.gui.queue.tool_path
        ripper.gui.queue.tool_path = lambda name: None if name == "mkvmerge" \
            else (_real_tool(name) or saved_tp(name))
        self.addCleanup(setattr, ripper.gui.queue, "tool_path", saved_tp)
        st = self._recipe(d, tiny)
        result = self._recipe_finish(st)
        self.assertEqual(result, ("Done", 0))
        self.assertTrue(os.path.isfile(st.final), "the ffmpeg fallback produced the file")
        self.assertNotIn("Muxed with mkvmerge", self.calls)

    def test_mux_without_ffmpeg_says_where_to_get_it(self):
        d = self.enterContext(tempfile.TemporaryDirectory())
        saved_tp = ripper.gui.queue.tool_path
        ripper.gui.queue.tool_path = lambda name: None
        self.addCleanup(setattr, ripper.gui.queue, "tool_path", saved_tp)
        st = self._recipe(d, os.path.join(d, "tiny.mkv"))
        open(st.media[0], "wb").close()  # the guard fires before any muxing
        result = self._recipe_finish(st)
        self.assertEqual(result, ("Failed", 1))
        self.assertIn("ffmpeg is needed to finish Test downloads", self.calls_text)
        self.assertEqual(ripper.logs.friendly_error(
            ["ffmpeg is needed to finish Test downloads (Tools > Get ffmpeg)."]),
            "ffmpeg is missing - Settings > Tools & engines > Reinstall")

    def _recipe_finish(self, st):
        calls, app = self._app()
        result = app._recipe_finish("yt-dlp", "i1", {"site_compare": False}, st)
        self.calls, self.calls_text = calls, "\n".join(calls)
        return result
