"""Background state saves (1.4.2 pre-Phase-3, owner item 3): while downloads run,
the queue, history and log-file writes are debounced (at most about every 2 s,
plus a prompt save when the queue finishes and at close) and never run on the
Tk thread. Measured on a USB stick, one state save used to block the window for
up to 0.85 s - the writes move to a saver thread that only the app's own state
files touch. The pacing tests run the savers on a fake clock (FakeClock): the
test advances time by hand, so machine load can never decide an outcome (the
final-save test lost an 8 s real-time race once under a loaded full suite).
"""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import inspect
import threading

from tests._common import (  # noqa: F401
    SimpleNamespace,
    json,
    os,
    ripper,
    time,
)
import ripper.gui.queue  # noqa: F401  (the log-file saver lives there)
from tests.suite_state import TITLE, StateSandbox, _global_patch, _notes_cleared

MAIN = threading.main_thread().name


def _wait_for(test, cond, timeout=10.0, step=0.01):
    """Poll a condition the worker thread has to reach; keeps tests off sleeps."""
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(step)
    return False


def _advance_until(test, saver, clock, done, timeout=10.0):
    """Drive the fake clock until done(). The worker's window end is set when
    it ENTERS the window, and under load that entry can land after the test's
    own bookkeeping (a slow first write delays the drain's return) - so one
    advance planned in advance can leave work behind a window a frozen clock
    would never expire. Advancing repeatedly, one interval per step, expires
    whichever window exists right now; time only moves forward, so no write
    can be undone or reordered."""
    end = time.time() + timeout
    while time.time() < end:
        if done():
            return True
        clock.advance(saver.interval)
        time.sleep(0.01)
    return done()


def _recorder(test, holder, attr, record):
    """Wrap a write fn so every call appends the calling thread's name."""
    real = getattr(holder, attr)

    def wrapped(*a, **k):
        record.append(threading.current_thread().name)
        return real(*a, **k)

    test.addCleanup(setattr, holder, attr, real)
    setattr(holder, attr, wrapped)
    return wrapped


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class FakeClock:
    """A controllable monotonic clock for the savers' pacing windows: the test
    advances it by hand and every advance re-wakes the given savers so their
    windows re-evaluate against the new time - no real interval is ever waited
    out, so machine load can't stretch one into a failure."""

    def __init__(self, *savers):
        self.now = 0.0
        self._savers = savers

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds
        for s in self._savers:
            with s._cond:
                s._cond.notify_all()


class SaveSandbox(StateSandbox):
    """State paths in temp, and no saver worker left over from an earlier test."""

    def setUp(self):
        super().setUp()
        ripper.saver.close_all()           # stop and drain whatever a previous test left
        self.addCleanup(ripper.saver.close_all)
        with ripper.library._HIST_LOCK:
            del ripper.library._HIST_PENDING[:]
        with ripper.gui.queue._LOG_LOCK:
            del ripper.gui.queue._LOG_PENDING[:]
        _notes_cleared(self)


class QueueSaveAsyncTests(SaveSandbox):
    """The running app's queue save: off the Tk thread, debounced, flushable."""

    def _row(self, n=0, status="Queued"):
        return {"url": "https://www.10.com.au/x%d" % n, "opts": {"mode": "Video"},
                "title": TITLE, "status": status, "shown": "", "size": "", "size_bytes": None}

    def test_the_running_save_lands_off_the_tk_thread(self):
        threads = []
        real = ripper.paths.write_atomic

        def recorder(path, text):
            threads.append(threading.current_thread().name)
            return real(path, text)

        _global_patch(self, ripper.paths, "write_atomic", recorder)
        ripper.jobs.save_queue_async([self._row(1)])
        ripper.jobs.flush_queue()  # the worker writes and this returns only once
        # it has - reading the file below is not a race with the writer any more
        self.assertTrue(threads and all(t != MAIN for t in threads),
                        "the queue save must not run on the Tk thread")
        got = json.loads(_read(ripper.jobs.QUEUE_FILE))
        self.assertEqual([r["title"] for r in got], [TITLE])

    def test_rapid_saves_coalesce_instead_of_one_write_per_call(self):
        saver = ripper.jobs._queue_saver()
        clock = FakeClock(saver)
        saver.interval = 0.3  # test pacing; production is 2.0 s
        saver._clock = clock
        texts = []
        real = ripper.paths.write_atomic

        def recorder(path, text):
            texts.append(text)
            return real(path, text)

        _global_patch(self, ripper.paths, "write_atomic", recorder)
        ripper.jobs.save_queue_async([self._row(0)])
        self.assertTrue(_wait_for(self, lambda: texts),
                        "the first save must land at once, outside any window")
        for n in range(1, 6):
            ripper.jobs.save_queue_async([self._row(n)])   # all inside one window
        self.assertTrue(_advance_until(self, saver, clock, saver.pending_empty),
                        "the coalesced batch must land once the clock is pulled past it")
        self.assertEqual(saver.writes, 2,
                         "five rapid submits must coalesce into one write")
        clock.advance(0.6)        # two more windows with nothing new
        time.sleep(0.8)           # a soak, not a pace: the worker cycles, idle
        self.assertEqual(saver.writes, 2, "an idle saver kept writing")
        got = json.loads(_read(ripper.jobs.QUEUE_FILE))
        self.assertEqual([r["url"] for r in got], ["https://www.10.com.au/x5"],
                         "the latest snapshot must win")

    def test_a_final_save_skips_the_pacing_window(self):
        saver = ripper.jobs._queue_saver()
        self.addCleanup(setattr, saver, "interval", saver.interval)
        # A long window the final save must not wait behind - and on the fake
        # clock it is never advanced at all: if the final save had to wait for
        # the window, nothing would ever wake the worker and the poll would
        # fail. (The real-clock bound lost that race once under load.)
        saver.interval = 30.0
        saver._clock = FakeClock(saver)
        ripper.jobs.save_queue_async([self._row(1)])
        self.assertTrue(_wait_for(self, lambda: _os.path.exists(ripper.jobs.QUEUE_FILE)))
        ripper.jobs.save_queue_async([self._row(2)], final=True)
        # On the fake clock the window is never advanced: a regression (the
        # final save waiting behind it) could only land after 30 REAL seconds,
        # so the poll's bound sits under that - a regression still fails, while
        # a prompt write gets 25 s of scheduler slack. (The real-clock design
        # lost an 8 s race once under load, and the 3.12 loaded runs showed
        # even the prompt path needs more than 8 s under 32-way saturation.)
        self.assertTrue(_wait_for(
            self, lambda: _os.path.exists(ripper.jobs.QUEUE_FILE)
            and "x2" in _read(ripper.jobs.QUEUE_FILE), timeout=25.0),
            "the final save must be written promptly, not after the window")

    def test_the_sync_save_is_unchanged(self):
        # the close/startup/export path still writes synchronously, same content
        ripper.jobs.save_queue([self._row(9)])
        got = json.loads(_read(ripper.jobs.QUEUE_FILE))
        self.assertEqual([r["url"] for r in got], ["https://www.10.com.au/x9"])

    def test_flush_drains_even_without_a_worker(self):
        seen = []
        s = ripper.saver.Saver(seen.append, interval=0.01, name="test", start=False)
        s.submit("one")
        self.assertEqual(seen, [], "no worker, no write yet")
        s.flush()
        self.assertEqual(seen, ["one"])
        self.assertFalse(s.thread_alive())

    def test_flush_drains_everything_pending_after_a_slow_write(self):
        writes, gate = [], threading.Event()

        def slow(payload):
            gate.wait(5)
            writes.append(payload)

        s = ripper.saver.Saver(slow, interval=0.01, name="test2")
        s.submit("a")
        self.assertTrue(_wait_for(self, lambda: s.writing), "worker never started writing")
        s.submit("b")
        gate.set()               # let the first write finish while flush waits
        s.flush(timeout=5.0)     # must not return before both payloads are on disk
        self.assertEqual(writes, ["a", "b"])
        self.assertTrue(s.pending_empty())


class HistoryDebounceTests(SaveSandbox):
    """add_history pokes a saver; the file is appended off the Tk thread."""

    def test_history_writes_are_debounced_off_the_tk_thread(self):
        threads = []
        _recorder(self, ripper.library, "_write_history_pending", threads)
        saver = ripper.library._history_saver()
        clock = FakeClock(saver)
        saver.interval = 0.3  # test pacing; production is 2.0 s
        saver._clock = clock
        ripper.library.add_history({"url": "https://iview.abc.net.au/a", "title": TITLE})
        self.assertTrue(_wait_for(self, lambda: saver.writes >= 1),
                        "the first history write must land at once")
        for n in "bcde":
            ripper.library.add_history({"url": "https://iview.abc.net.au/%s" % n,
                                        "title": TITLE})   # all inside one window
        self.assertTrue(_advance_until(self, saver, clock, saver.pending_empty),
                        "the coalesced history batch must land")
        ripper.library.flush_history()
        self.assertTrue(_os.path.exists(ripper.library.HISTORY_FILE))
        lines = [json.loads(l) for l in _read(ripper.library.HISTORY_FILE).splitlines() if l]
        self.assertEqual([e["url"] for e in lines],
                         ["https://iview.abc.net.au/%s" % c for c in "abcde"],
                         "every entry lands, in order")
        self.assertEqual(lines[0]["title"], TITLE)
        self.assertEqual(saver.writes, 2,
                         "five instant entries must not be five disk writes")
        self.assertTrue(threads and all(t != MAIN for t in threads),
                        "the history write must not run on the Tk thread")

    def test_history_falls_back_to_the_caller_when_the_worker_is_dead(self):
        ripper.library.add_history({"url": "https://iview.abc.net.au/c", "title": TITLE})
        self.assertTrue(_wait_for(self, lambda: ripper.library._history_saver().pending_empty()),
                        "the live worker drains its own lines")
        # a fresh pending line and a worker that never started: flush writes inline
        with ripper.library._HIST_LOCK:
            ripper.library._HIST_PENDING.append('{"url": "https://iview.abc.net.au/d"}\n')
        s = ripper.saver.Saver(ripper.library._write_history_pending, interval=0.01,
                               name="hist-fallback", start=False)
        s.submit(True)  # what add_history would have poked
        s.flush()
        self.assertIn("iview.abc.net.au/d", _read(ripper.library.HISTORY_FILE),
                      "a dead worker must fall back to writing inline")


class LogFileDebounceTests(SaveSandbox):
    """The daily log file's appends move off the Tk thread too (206 ms on the stick)."""

    def setUp(self):
        super().setUp()
        logdir = _os.path.join(self.base, "logs")
        _os.makedirs(logdir, exist_ok=True)
        _global_patch(self, ripper.paths, "LOG_DIR", logdir)
        _global_patch(self, ripper.gui.queue, "LOG_DIR", logdir)

    def _fake_self(self):
        return SimpleNamespace(log_started=False)

    def test_log_appends_land_off_the_tk_thread(self):
        threads = []
        _recorder(self, ripper.gui.queue, "_append_log_lines", threads)
        saver = ripper.gui.queue._log_saver()
        saver._clock = FakeClock(saver)
        ripper.gui.queue.QueueMixin._write_log_file(self._fake_self(), ["hello 1", "hello 2"])
        today = "royalripper-%s.txt" % time.strftime("%Y-%m-%d")
        path = _os.path.join(ripper.paths.LOG_DIR, today)
        self.assertTrue(_wait_for(self, lambda: _os.path.exists(path)),
                        "the log batch never landed")
        text = _read(path)
        self.assertIn("===== ", text)          # the started-header is kept
        self.assertIn("hello 1\nhello 2\n", text)
        self.assertTrue(threads and all(t != MAIN for t in threads),
                        "the log append must not run on the Tk thread")

    def test_the_started_header_is_written_once(self):
        saver = ripper.gui.queue._log_saver()
        clock = FakeClock(saver)
        saver._clock = clock
        ripper.gui.queue.QueueMixin._write_log_file(self._fake_self(), ["a"])
        today = "royalripper-%s.txt" % time.strftime("%Y-%m-%d")
        path = _os.path.join(ripper.paths.LOG_DIR, today)
        self.assertTrue(_wait_for(self, lambda: _os.path.exists(path)),
                        "the first batch must land at once")
        ripper.gui.queue.QueueMixin._write_log_file(SimpleNamespace(log_started=True), ["b"])
        self.assertTrue(_advance_until(
            self, saver, clock,
            lambda: _os.path.exists(path) and _read(path).rstrip().endswith("b")),
            "both batches must land")
        text = _read(path)
        self.assertEqual(text.count("===== "), 1)
        self.assertIn("a\nb\n", text)


class CloseAndFinishTests(SaveSandbox):
    """The flush points the debounce leans on: queue finished, and app close."""

    def test_close_app_stops_and_flushes_every_saver(self):
        src = inspect.getsource(ripper.gui.close_app)
        self.assertIn("close_all", src, "close_app must drain and stop the savers")
        seen = []
        s = ripper.saver.Saver(seen.append, interval=60.0, name="closetest")
        s.submit("last words")
        ripper.saver.close_all()
        self.assertEqual(seen, ["last words"])
        self.assertFalse(s.thread_alive())

    def test_the_pump_flushes_queue_and_history_when_the_run_ends(self):
        src = inspect.getsource(ripper.gui.window)
        i = src.index('kind == "finished"')
        self.assertLess(i, src.index("save_queue_async", i),
                        "the finished branch must hand the queue a final save")
        self.assertLess(i, src.index("flush_history", i),
                        "the finished branch must flush the pending history lines")

    def test_close_app_saves_the_queue_after_the_savers_stop(self):
        src = inspect.getsource(ripper.gui.close_app)
        self.assertLess(src.index("close_all"), src.index("save_queue("),
                        "a stale background write must not land after the close save")


class SilentSaveFailureTests(SaveSandbox):
    """Phase 5d: a state save that fails (disk full, drive gone) says so once
    per session in one plain line; later failures stay quiet, and the next
    change still tries to save."""

    def setUp(self):
        super().setUp()
        self.lines = []
        old_noted = ripper.saver._SAVE_FAIL.get("noted")
        old_log = ripper.saver._SAVE_FAIL.get("log")
        self.addCleanup(ripper.saver._SAVE_FAIL.update, noted=old_noted, log=old_log)
        ripper.saver._SAVE_FAIL.update(noted=False, log=self.lines.append)

    def _flaky(self, state, written):
        def write(path, text):
            if state[0]:
                raise OSError("disk full")
            written.append((path, text))
        return write

    def test_settings_failure_is_reported_once_and_the_next_change_saves(self):
        import royalripper as rr
        import ripper.gui.window
        state, written = [True], []
        _global_patch(self, ripper.gui.window, "write_atomic",
                      self._flaky(state, written))
        app = SimpleNamespace(opts=lambda: {"quality": "Best"},
                              _remember_layout=lambda: None)
        rr.App.save_settings(app)
        self.assertEqual(len(self.lines), 1, "a failed settings save must say so")
        self.assertIn("settings", self.lines[0])
        self.assertIn("disk full", self.lines[0])
        rr.App.save_settings(app)  # second failure, same session
        self.assertEqual(len(self.lines), 1, "a second failure must stay quiet")
        self.assertEqual(written, [], "nothing could be written while the disk is full")
        state[0] = False
        rr.App.save_settings(app)  # the next change saves
        self.assertEqual(len(written), 1)
        self.assertEqual(json.loads(written[0][1]), {"quality": "Best"})
        self.assertEqual(len(self.lines), 1, "a success must not re-arm the note")

    def test_watch_save_failure_is_reported_once_and_the_next_save_lands(self):
        state, written = [True], []
        _global_patch(self, ripper.library, "write_atomic",
                      self._flaky(state, written))
        ripper.library.save_watch([{"url": "https://www.sbs.com.au/x", "title": TITLE}])
        self.assertEqual(len(self.lines), 1, "a failed watch-list save must say so")
        self.assertIn("watch list", self.lines[0])
        ripper.library.save_watch([{"url": "https://www.sbs.com.au/x", "title": TITLE}])
        self.assertEqual(len(self.lines), 1, "a second failure must stay quiet")
        state[0] = False
        ripper.library.save_watch([{"url": "https://www.sbs.com.au/y", "title": TITLE}])
        self.assertEqual(len(written), 1)
        got = json.loads(written[0][1])
        self.assertEqual([w["url"] for w in got], ["https://www.sbs.com.au/y"])

    def test_saver_write_failure_is_reported_once_and_a_success_does_not_rearm(self):
        fail, seen = [True], []

        def write(payload):
            if fail[0]:
                raise OSError("disk gone")
            seen.append(payload)
        s = ripper.saver.Saver(write, interval=0.01, name="test-save", start=False)
        s.submit("a")
        s.flush()
        self.assertEqual(len(self.lines), 1, "a failed saver write must say so")
        self.assertIn("disk gone", self.lines[0])
        self.assertIsInstance(s.last_error, OSError)
        s.submit("a2")
        s.flush()
        self.assertEqual(len(self.lines), 1, "a second failure must stay quiet")
        fail[0] = False
        s.submit("b")
        s.flush()
        self.assertEqual(seen, ["b"])
        self.assertIsNone(s.last_error)
        fail[0] = True
        s.submit("c")
        s.flush()
        self.assertEqual(len(self.lines), 1,
                         "a later success must not re-arm the once-per-session note")

    def test_queue_file_failure_is_reported_once_and_the_next_save_lands(self):
        state, written = [True], []
        _global_patch(self, ripper.paths, "write_atomic",
                      self._flaky(state, written))
        row = {"url": "https://www.10.com.au/x", "opts": {"mode": "Video"},
               "title": TITLE, "status": "Queued", "shown": "", "size": "",
               "size_bytes": None}
        ripper.jobs.save_queue([row])
        self.assertEqual(len(self.lines), 1, "a failed queue save must say so")
        self.assertIn("queue", self.lines[0])
        ripper.jobs.save_queue([row])
        self.assertEqual(len(self.lines), 1, "a second failure must stay quiet")
        state[0] = False
        ripper.jobs.save_queue([row])
        self.assertEqual(len(written), 1)
        self.assertEqual([r["url"] for r in json.loads(written[0][1])],
                         ["https://www.10.com.au/x"])

    def test_history_append_failure_is_reported_once(self):
        blocker = _os.path.join(self.base, "blocked")
        with open(blocker, "w", encoding="utf-8") as f:
            f.write("x")
        _global_patch(self, ripper.library, "HISTORY_FILE",
                      _os.path.join(blocker, "history.jsonl"))
        with ripper.library._HIST_LOCK:
            ripper.library._HIST_PENDING.append('{"url": "https://iview.abc.net.au/a"}\n')
        self.addCleanup(lambda: ripper.library._HIST_PENDING.clear())
        ripper.library._write_history_pending()
        self.assertEqual(len(self.lines), 1, "a failed history append must say so")
        self.assertIn("history", self.lines[0])
        with ripper.library._HIST_LOCK:
            del ripper.library._HIST_PENDING[:]
        ripper.library._write_history_pending()
        self.assertEqual(len(self.lines), 1, "a second failure must stay quiet")

    def test_log_append_failure_is_reported_once(self):
        blocker = _os.path.join(self.base, "blocked2")
        with open(blocker, "w", encoding="utf-8") as f:
            f.write("x")
        _global_patch(self, ripper.gui.queue, "LOG_DIR",
                      _os.path.join(blocker, "logs"))
        with ripper.gui.queue._LOG_LOCK:
            ripper.gui.queue._LOG_PENDING.append("a line\n")
        self.addCleanup(ripper.gui.queue._LOG_PENDING.clear)
        ripper.gui.queue._append_log_lines()
        self.assertEqual(len(self.lines), 1, "a failed log append must say so")
        self.assertIn("log", self.lines[0])
        with ripper.gui.queue._LOG_LOCK:
            del ripper.gui.queue._LOG_PENDING[:]
        ripper.gui.queue._append_log_lines()
        self.assertEqual(len(self.lines), 1, "a second failure must stay quiet")

    def test_app_and_headless_update_point_the_save_note_at_their_log(self):
        import royalripper as rr
        import ripper.gui.window
        import ripper.update
        self.assertIn("set_save_log", inspect.getsource(rr.App.__init__),
                      "the app must point save failures at its own log")
        self.assertIn("set_save_log", inspect.getsource(ripper.update.headless_update),
                      "headless Update.bat must point save failures at its log")


class OffThreadLayoutAndWatchSavesTests(SaveSandbox):
    """Phase 5e: the heading-sort settings save and the per-episode
    _watch_leaving save used to fsync on the Tk thread; both now go through a
    debounced Saver, so a slow disk never blocks the calling thread and the
    last snapshot wins."""

    def setUp(self):
        super().setUp()
        import ripper.gui.window
        _global_patch(self, ripper.gui.window, "SETTINGS_FILE",
                      _os.path.join(self.base, "settings.json"))

    def _slow_disk(self, module):
        started, gate, threads, written = threading.Event(), threading.Event(), [], []
        real = module.write_atomic

        def write(path, text):
            threads.append(threading.current_thread().name)
            started.set()
            gate.wait(10)
            written.append((path, text))
            return real(path, text)
        _global_patch(self, module, "write_atomic", write)
        return started, gate, threads, written

    def test_a_heading_sort_save_runs_off_the_calling_thread(self):
        import royalripper as rr
        import ripper.gui.window
        started, gate, threads, written = self._slow_disk(ripper.gui.window)
        app = SimpleNamespace(
            opts=lambda: {"layout": '{"sort": {"history": ["title", false]}}'},
            _remember_layout=lambda: None)
        t0 = time.monotonic()
        rr.App.save_settings_async(app)
        elapsed = time.monotonic() - t0
        self.assertTrue(started.wait(5), "the settings save never reached the disk")
        self.assertLess(elapsed, 2.0,
                        "the heading-sort save blocked the Tk thread on the disk")
        self.assertTrue(threads and all(t != MAIN for t in threads),
                        "the settings save ran on the calling thread")
        gate.set()
        ripper.gui.window._settings_saver().flush()
        self.assertEqual(len(written), 1)
        got = json.loads(written[0][1])
        self.assertEqual(got["layout"], '{"sort": {"history": ["title", false]}}')

    def test_layout_saves_keep_last_snapshot_wins(self):
        import royalripper as rr
        import ripper.gui.window
        started, gate, _threads, written = self._slow_disk(ripper.gui.window)
        state = {"sort": "title"}
        app = SimpleNamespace(opts=lambda: {"layout": state["sort"]},
                              _remember_layout=lambda: None)
        rr.App.save_settings_async(app)
        self.assertTrue(started.wait(5), "the first settings save never started")
        state["sort"] = "when"
        rr.App.save_settings_async(app)      # while the first write is still blocked
        gate.set()
        ripper.gui.window._settings_saver().flush()
        self.assertEqual(json.loads(written[-1][1]),
                         {"layout": "when"}, "the last snapshot must win")
        got = json.loads(_read(_os.path.join(self.base, "settings.json")))
        self.assertEqual(got, {"layout": "when"})

    def test_a_watch_leaving_save_runs_off_the_calling_thread(self):
        import royalripper as rr
        import ripper.gui.library
        started, gate, threads, written = self._slow_disk(ripper.library)
        now = time.time()
        w = {"url": "https://www.tvnz.co.nz/shows/x", "name": "X",
             "last": "never", "got": 0}
        app = SimpleNamespace(watch=[w], _fill_watch=lambda: None)
        app._watch_leaving = rr.App._watch_leaving.__get__(app)
        t0 = time.monotonic()
        app._watch_leaving("X", [{"aid": "a1", "url": "u1", "title": "Ep 1",
                                  "expires": now + 3600}])
        elapsed = time.monotonic() - t0
        self.assertTrue(started.wait(5), "the watch save never reached the disk")
        self.assertLess(elapsed, 2.0,
                        "the leaving-date save blocked the Tk thread on the disk")
        self.assertTrue(threads and all(t != MAIN for t in threads),
                        "the watch save ran on the calling thread")
        gate.set()
        ripper.library._watch_saver().flush()
        self.assertEqual(len(written), 1)
        got = json.loads(written[0][1])
        self.assertEqual([r["aid"] for r in got[0]["leaving"]], ["a1"])

    def test_watch_saves_keep_last_snapshot_wins(self):
        import ripper.library
        started, gate, _threads, written = self._slow_disk(ripper.library)
        ripper.library.save_watch_async([{"url": "https://www.sbs.com.au/x", "name": "One"}])
        self.assertTrue(started.wait(5), "the first watch save never started")
        ripper.library.save_watch_async([{"url": "https://www.sbs.com.au/y", "name": "Two"}])
        gate.set()
        ripper.library._watch_saver().flush()
        self.assertEqual(json.loads(written[-1][1])[0]["name"], "Two",
                         "the last snapshot must win")
        got = json.loads(_read(ripper.library.WATCH_FILE))
        self.assertEqual([w["name"] for w in got], ["Two"])
