"""Debounced background state saves (1.4.2 pre-Phase-3).

While downloads run, the queue, the history and the log file were written on
the Tk thread - measured on a USB stick, a single save (fsync + replace)
blocked the window for up to 0.85 s. Every periodic state write now goes
through a Saver: the caller hands over a ready snapshot (the Tk thread only
serialises, it never waits on the disk), a worker thread writes it, and
submits that land during a pacing window coalesce into one write - at most
about one save every `interval` seconds, plus a prompt write for final saves,
flush() and close (queue finished, app close). A crash can lose at most the
last interval of queue/history/log lines; the files themselves stay atomic
(ripper.paths.write_atomic), so a kill mid-write never damages them.
"""
import threading
import time

_SAVERS = []
_SAVERS_LOCK = threading.Lock()

_NONE = object()  # "nothing pending" - distinct from a None payload

SAVE_INTERVAL = 2.0  # the pacing ceiling the queue/history/log savers keep

_SAVE_FAIL = {"noted": False, "log": None}  # one plain line per session, at most


def set_save_log(log):
    """Where the once-per-session 'couldn't save' line goes (the app log)."""
    _SAVE_FAIL["log"] = log


def note_save_failure(what, exc):
    """A state save failed (disk full, drive gone): tell the user once per
    session in one plain line. Later failures stay quiet, and the next change
    tries to save again as usual - a success does not re-arm the note."""
    if _SAVE_FAIL["noted"]:
        return False
    _SAVE_FAIL["noted"] = True
    log = _SAVE_FAIL.get("log")
    if log:
        try:
            log("Couldn't save %s: %s - it will try again on the next change." % (what, exc))
        except Exception:
            pass
    return True


class Saver:
    """One background writer: latest-wins payloads, paced writes, flushable.
    The pacing clock is injectable (clock=): tests advance it by hand so no
    test outcome depends on how fast the machine really waits."""

    def __init__(self, write, interval=2.0, name="saves", start=True, clock=None, label=None):
        self.write = write
        self.interval = interval
        self.name = name
        self.label = label or name  # plain words for the "couldn't save" line
        self.writes = 0          # payloads written (tests and diagnostics)
        self.last_error = None   # the write fn's last exception, if any
        self._clock = clock or time.monotonic  # tests pace with a fake clock
        self._cond = threading.Condition()
        self._pending = _NONE
        self._final = False      # the pending payload skips the pacing window
        self._wake = False
        self._flushing = False   # a flush() request cuts the window short
        self._writing = False    # the worker is mid-write (flush waits for this)
        self._closed = False
        self._thread = threading.Thread(target=self._loop, name="royalripper-" + name,
                                        daemon=True)
        if start:
            self._thread.start()
        with _SAVERS_LOCK:
            _SAVERS.append(self)

    # ---- caller side (any thread, including the Tk thread: no I/O here)
    def submit(self, payload, final=False):
        """Hand over the latest snapshot. True when the saver took it; a closed
        saver drops it (close_app has already written the final state)."""
        with self._cond:
            if self._closed:
                return False
            self._pending = payload
            self._final = self._final or final
            self._wake = True
            self._cond.notify_all()
        return True

    def flush(self, timeout=15.0):
        """Drain whatever is pending now. Waits (bounded) for the worker; when
        the worker is dead or too slow, the caller's thread writes inline - at
        close that is exactly the guarantee we want."""
        with self._cond:
            if self._closed and self._pending is _NONE:
                return
            self._flushing = True
            self._wake = True
            self._cond.notify_all()
        if not self._wait_drained(timeout):
            self._drain_once()  # dead or wedged worker: write it on this thread

    def close(self, timeout=15.0):
        """Flush, then stop the worker. Submitting afterwards is a no-op."""
        with self._cond:
            self._closed = True
            self._wake = True
            self._cond.notify_all()
        if self._thread.is_alive():
            self._thread.join(timeout)

    # ---- introspection (tests, diagnostics)
    def thread_alive(self):
        return self._thread.is_alive()

    def is_closed(self):
        with self._cond:
            return self._closed

    def pending_empty(self):
        with self._cond:
            return self._pending is _NONE and not self._writing

    @property
    def writing(self):
        with self._cond:
            return self._writing

    # ---- worker side
    def _loop(self):
        while True:
            with self._cond:
                while not self._wake and not self._closed:
                    self._cond.wait()
                self._wake = False
            if self._closed and self._pending is _NONE:
                return
            self._drain_once()
            if self._wait_window():
                continue
            if self._closed:
                self._drain_once()
                return

    def _wait_window(self):
        """True when the pacing window was cut short (a flush, a final submit or
        close arrived), False when it simply ran out - either way the loop goes
        looking for work again, so a busy saver writes about once per interval."""
        end = self._clock() + self.interval
        while True:
            with self._cond:
                if self._closed or self._flushing or self._final:
                    self._flushing = False
                    return True
                left = end - self._clock()
                if left <= 0:
                    return False
                self._cond.wait(left)

    def _wait_drained(self, timeout):
        end = time.monotonic() + timeout
        while True:
            with self._cond:
                if self._pending is _NONE and not self._writing:
                    return True
                left = end - time.monotonic()
                if left <= 0:
                    return False
                if not self._thread.is_alive():
                    return False
                self._cond.wait(left)

    def _drain_once(self):
        with self._cond:
            payload = self._pending
            self._pending = _NONE
            self._final = False
            if payload is _NONE:
                return False
            self._writing = True
        try:
            try:
                self.write(payload)
                self.last_error = None
            except Exception as e:  # one bad write must not kill the worker
                self.last_error = e
                note_save_failure(self.label, e)
        finally:
            with self._cond:
                self._writing = False
                self.writes += 1
                self._cond.notify_all()
        return True


def close_all(timeout=15.0):
    """Flush and stop every live saver (close_app calls this once)."""
    with _SAVERS_LOCK:
        savers = list(_SAVERS)
    for s in savers:
        s.close(timeout)
