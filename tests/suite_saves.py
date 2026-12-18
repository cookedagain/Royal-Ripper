"""Background state saves (1.4.2 pre-Phase-3, owner item 3): while downloads run,
the queue, history and log-file writes are debounced (at most about every 2 s,
plus a prompt save when the queue finishes and at close) and never run on the
Tk thread. Measured on a USB stick, one state save used to block the window for
up to 0.85 s - the writes move to a saver thread that only the app's own state
files touch.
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
        self.assertTrue(_wait_for(self, lambda: _os.path.exists(ripper.jobs.QUEUE_FILE)),
                        "the background save never landed")
        self.assertTrue(threads and all(t != MAIN for t in threads),
                        "the queue save must not run on the Tk thread")
        got = json.loads(_read(ripper.jobs.QUEUE_FILE))
        self.assertEqual([r["title"] for r in got], [TITLE])

    def test_rapid_saves_coalesce_instead_of_one_write_per_call(self):
        saver = ripper.jobs._queue_saver()
        saver.interval = 0.3  # test pacing; production is 2.0 s
        texts = []
        real = ripper.paths.write_atomic

        def recorder(path, text):
            texts.append(text)
            return real(path, text)

        _global_patch(self, ripper.paths, "write_atomic", recorder)
        for n in range(6):
            ripper.jobs.save_queue_async([self._row(n)])
            time.sleep(0.04)
        self.assertTrue(_wait_for(self, lambda: saver.pending_empty() and texts))
        time.sleep(0.8)  # two pacing windows with nothing new: no more writes may appear
        self.assertLessEqual(saver.writes, 3,
                             "the saver must debounce, not write once per submit")
        got = json.loads(_read(ripper.jobs.QUEUE_FILE))
        self.assertEqual([r["url"] for r in got], ["https://www.10.com.au/x5"],
                         "the latest snapshot must win")

    def test_a_final_save_skips_the_pacing_window(self):
        saver = ripper.jobs._queue_saver()
        self.addCleanup(setattr, saver, "interval", saver.interval)
        # A long window the final save must not wait behind. The wait's bound and the
        # window are sized together: a regression (waiting behind the window) only
        # shows up after a full interval, while a prompt write needs slack for
        # machine load - the 3.0 s bound lost that race under load (2026-12-17's
        # one-off full-suite failure). Prompt < 8 s vs windowed > 30 s keeps the
        # teeth and swallows the load.
        saver.interval = 30.0
        ripper.jobs.save_queue_async([self._row(1)])
        self.assertTrue(_wait_for(self, lambda: _os.path.exists(ripper.jobs.QUEUE_FILE)))
        ripper.jobs.save_queue_async([self._row(2)], final=True)
        self.assertTrue(_wait_for(
            self, lambda: _os.path.exists(ripper.jobs.QUEUE_FILE)
            and "x2" in _read(ripper.jobs.QUEUE_FILE), timeout=8.0),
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
        saver.interval = 0.3  # test pacing; production is 2.0 s
        for n in "abcde":
            ripper.library.add_history({"url": "https://iview.abc.net.au/%s" % n,
                                        "title": TITLE})
        self.assertTrue(_wait_for(self, lambda: saver.pending_empty()))
        time.sleep(0.1)  # a late straggler write would still be off-thread; let it land
        ripper.library.flush_history()
        self.assertTrue(_os.path.exists(ripper.library.HISTORY_FILE))
        lines = [json.loads(l) for l in _read(ripper.library.HISTORY_FILE).splitlines() if l]
        self.assertEqual([e["url"] for e in lines],
                         ["https://iview.abc.net.au/%s" % c for c in "abcde"],
                         "every entry lands, in order")
        self.assertEqual(lines[0]["title"], TITLE)
        self.assertLessEqual(saver.writes, 3,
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
        ripper.gui.queue.QueueMixin._write_log_file(self._fake_self(), ["a"])
        ripper.gui.queue.QueueMixin._write_log_file(SimpleNamespace(log_started=True), ["b"])
        today = "royalripper-%s.txt" % time.strftime("%Y-%m-%d")
        path = _os.path.join(ripper.paths.LOG_DIR, today)
        self.assertTrue(_wait_for(self, lambda: _os.path.exists(path)
                                  and _read(path).rstrip().endswith("b")),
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
