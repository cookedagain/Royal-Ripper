"""Phase 6 (time and scheduling, plan L77-81): every clock in the app under fake
time - a DST change in Australia/Sydney during a scheduled "Start at", midnight
rollover, the PC clock jumping, sleep/resume in the middle of a download and of
the 60-second countdown, the watch-list daily check after a week offline,
leaving-soon dates across time zones, expired items. Nothing fires twice, nothing
fires never, countdowns can't be skipped. No real network; the only real
processes are short python children the hang watchdog kills or outlives."""

import calendar
import datetime
import shutil
import subprocess
import sys
import time as time_mod
from types import SimpleNamespace

from tests._common import os, ripper, tempfile, unittest, rr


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


class _FakeZone:
    """Australia/Sydney's clock rules in miniature, for any year: AEST (UTC+10),
    with an AEDT (UTC+11) daylight stretch from the first Sunday of October
    03:00 to the first Sunday of April 03:00. mktime/localtime/time all come
    from here, so a test runs the app's arming arithmetic against this zone no
    matter what zone the machine itself sits in. The offset is decided by the
    UTC instant, so the fall-back hour is lived twice; a civil time in the
    spring gap (it doesn't exist) resolves to standard time, like the Windows
    CRT does."""

    def __init__(self, now_epoch):
        self.now = now_epoch

    @staticmethod
    def _sunday3(y, m):
        d = datetime.date(y, m, 1)
        return d + datetime.timedelta(days=(6 - d.weekday()) % 7)

    @classmethod
    def _offset_at(cls, e):
        """The zone's UTC offset (in hours) at the instant e."""
        y = datetime.datetime.fromtimestamp(e, datetime.timezone.utc).year

        def spring(yy):   # local Oct Sunday 02:00 AEST becomes 03:00 AEDT
            d = cls._sunday3(yy, 10)
            return calendar.timegm((d.year, d.month, d.day, 2, 0, 0)) - 10 * 3600

        def fall(yy):     # local Apr Sunday 03:00 AEDT becomes 02:00 AEST
            d = cls._sunday3(yy, 4)
            return calendar.timegm((d.year, d.month, d.day, 3, 0, 0)) - 11 * 3600

        if e < fall(y):   # inside the stretch that began the October before
            return 11 if e >= spring(y - 1) else 10
        return 11 if e >= spring(y) else 10

    def mktime(self, t):
        """Civil time in this zone -> epoch. t is a 9-tuple like time.mktime
        takes; mday/hour/etc. may overflow and are normalised first."""
        y, mo, d, h, mi, s = t[:6]
        civil = (datetime.datetime(y, mo, 1)
                 + datetime.timedelta(days=d - 1, hours=h, minutes=mi, seconds=s))
        stamp = calendar.timegm(civil.timetuple())
        for off in (10, 11):                     # standard time wins ties (CRT-like)
            e = stamp - off * 3600
            if self._offset_at(e) == off:
                return e
        return stamp - 10 * 3600                 # the spring gap: call it standard

    def localtime(self, secs=None):
        e = self.now if secs is None else secs
        off = self._offset_at(e)
        civil = datetime.datetime.fromtimestamp(e + off * 3600, datetime.timezone.utc)
        tt = (civil.year, civil.month, civil.day, civil.hour, civil.minute,
              civil.second, civil.weekday(), civil.timetuple().tm_yday,
              1 if off == 11 else 0)
        return time_mod.struct_time(tt)

    def time(self):
        return self.now


def _epoch(zone, y, mo, d, h, mi):
    return zone.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


class TimedStartClockTests(unittest.TestCase):
    """The "Start the queue at" timer against Sydney's clock rules: the armed
    delay is wall time (DST shifts and midnight rolls included), a clock jump
    after arming can't make the start fire twice or never, and the timer leaves
    nothing behind once it has fired."""

    def _later_app(self, zone):
        logs = []
        app = SimpleNamespace(items={"i1": {"status": "Queued"}},
                              running=False, busy_tools=False, logs=logs,
                              root=_FakeRoot(), log=logs.append,
                              _summary=lambda: None, started=[])
        app.start = lambda: app.started.append(True)
        for m in ("_timed_start_set", "_timed_start_cancel", "_timed_start_go"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        saved = ripper.gui.queue.time
        self.addCleanup(setattr, ripper.gui.queue, "time", saved)
        ripper.gui.queue.time = zone
        return app, logs

    def test_a_scheduled_start_across_the_spring_change_is_wall_time(self):
        zone = _FakeZone(0)
        zone.now = _epoch(zone, 2026, 10, 3, 23, 30)   # 23:30 AEST on the Saturday
        app, logs = self._later_app(zone)
        self.assertTrue(app._timed_start_set("03", "30", "tomorrow"))
        _aid, ms, fn = app.root.afters[0]
        # 23:30 -> 03:30 is four clock hours, but the clock jumps 02:00 -> 03:00
        # in between: the real gap is three hours. A delay computed as a fixed
        # number of seconds per clock hour would land an hour late.
        self.assertEqual(ms, 3 * 3600 * 1000)
        self.assertTrue(any("03:30 tomorrow" in l for l in logs))

    def test_a_scheduled_start_across_the_fall_change_is_wall_time(self):
        zone = _FakeZone(0)
        zone.now = _epoch(zone, 2026, 4, 4, 23, 30)    # 23:30 AEDT on the Saturday
        app, logs = self._later_app(zone)
        self.assertTrue(app._timed_start_set("02", "30", "tomorrow"))
        _aid, ms, fn = app.root.afters[0]
        # 23:30 -> 02:30 is three clock hours, but the clock falls back
        # 03:00 -> 02:00 in between, so that hour is lived twice: four real hours.
        self.assertEqual(ms, 4 * 3600 * 1000)
        self.assertTrue(any("02:30 tomorrow" in l for l in logs))

    def test_arming_rolls_past_midnight_to_tomorrow(self):
        zone = _FakeZone(0)
        zone.now = _epoch(zone, 2026, 10, 3, 23, 58)
        app, logs = self._later_app(zone)
        self.assertTrue(app._timed_start_set("00", "05", "tomorrow"))
        _aid, ms, fn = app.root.afters[0]
        self.assertEqual(ms, 7 * 60 * 1000)   # the day+1 must land on tomorrow 00:05
        self.assertTrue(any("00:05 tomorrow" in l for l in logs))

    def test_a_clock_jump_after_arming_fires_once_and_leaves_nothing(self):
        zone = _FakeZone(0)
        zone.now = _epoch(zone, 2026, 10, 3, 20, 0)
        app, logs = self._later_app(zone)
        self.assertTrue(app._timed_start_set("21", "0", "today"))
        _aid, ms, fn = app.root.afters[0]
        self.assertEqual(ms, 3600 * 1000)
        zone.now -= 600   # the PC clock steps back ten minutes after arming
        app.root.afters.clear()   # a real Tk consumes the timer as it fires it
        fn()              # the timer fires: the armed promise, not the wall clock
        self.assertEqual(len(app.started), 1)
        self.assertEqual(app.root.afters, [])
        self.assertNotIn("_timed_start_after", app.__dict__)
        self.assertNotIn("_timed_start_when", app.__dict__)
        self.assertTrue(any("starting the queue as planned" in l for l in logs))


class WhenDoneResumeTests(unittest.TestCase):
    """Sleep/resume in the middle of the 60-second countdown: the countdown is a
    number counted down by ticks, not a wall-clock deadline, so a gap in the
    ticks (the PC asleep) just extends the wait - the Cancel window survives,
    the power command fires exactly once, and nothing can be skipped past."""

    def _app(self):
        logs = []
        app = SimpleNamespace(items={}, stop_flag=False, running=False, logs=logs,
                              root=_FakeRoot(), log=logs.append)
        for m in ("_when_done_begin", "_when_done_doing", "_when_done_window",
                  "_when_done_tick", "_when_done_cancel", "_when_done_cleanup"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        saved = ripper.gui.queue.sleep_label
        self.addCleanup(setattr, ripper.gui.queue, "sleep_label", saved)
        ripper.gui.queue.sleep_label = lambda: "Sleep"  # pin the wording to Sleep
        return app

    def _tick(self, app):
        _aid, ms, fn = app.root.afters.pop()
        fn()
        return ms

    def test_a_gap_in_the_ticks_extends_the_wait_and_fires_exactly_once(self):
        app = self._app()
        made = []
        app._power_now = lambda mode: made.append(mode)
        app._when_done_begin("Sleep")
        for _ in range(20):
            self._tick(app)                      # twenty seconds of counting
        # the PC sleeps for half an hour here: no ticks arrive at all - and when
        # it wakes the countdown still owes its remaining forty ticks, so the
        # Cancel window is never skipped past by a wall-clock deadline
        for _ in range(ripper.gui.queue.WHEN_DONE_SECONDS - 21):
            self._tick(app)
            self.assertEqual(made, [])
        self._tick(app)                          # the fortieth owed tick is the last
        self.assertEqual(made, ["Sleep"])        # fired exactly once, at the end
        self.assertEqual(app.root.afters, [])    # and nothing is left ticking

    def test_cancel_still_works_after_a_gap_in_the_ticks(self):
        app = self._app()
        made = []
        app._power_now = lambda mode: made.append(mode)
        app._when_done_begin("Sleep")
        for _ in range(30):
            self._tick(app)
        # the PC sleeps through the next stretch - Cancel is pressed on resume
        aid = app.root.afters[0][0]
        app._when_done_cancel()
        self.assertEqual(app.root.cancelled, [aid])
        self.assertEqual(made, [])               # cancelled: the command never runs
        self.assertEqual(app.root.afters, [])
        app._when_done_begin("Sleep")            # and a fresh countdown still runs
        for _ in range(ripper.gui.queue.WHEN_DONE_SECONDS - 1):
            self._tick(app)
            self.assertEqual(made, [])
        self._tick(app)
        self.assertEqual(made, ["Sleep"])        # exactly once, right at the end


class WatchdogResumeTests(unittest.TestCase):
    """Sleep/resume in the middle of a download, at the watchdog's level: the
    stall clock is a fake here, so "the PC slept" is just the fake clock jumping
    forward while the tool sits quiet. A short sleep (under the limit) must not
    kill a healthy row; a long one (past the limit, no output, no file growth)
    kills the tool's tree and the row says why in plain words."""

    GATE_CODE = (
        "import os, time\n"
        "print('[download]   1.0% of ~ 1.00MiB', flush=True)\n"
        "for _ in range(400):\n"
        "    if os.path.exists(os.environ['RR_GATE']):\n"
        "        break\n"
        "    time.sleep(0.02)\n")

    GROW_CODE = (
        "import os, time\n"
        "print('[download]   1.0% of ~ 1.00MiB', flush=True)\n"
        "path = os.environ['RR_GROW_FILE']\n"
        "for _ in range(400):\n"
        "    if os.path.exists(os.environ['RR_GATE']):\n"
        "        break\n"
        "    with open(path, 'ab') as f:\n"
        "        f.write(b'x' * 1024)\n"
        "    time.sleep(0.02)\n")

    def _watch_app(self, down=30):
        logs = []
        clock = {"t": 0.0, "calls": 0, "flow": None}

        def the_clock():
            clock["calls"] += 1
            flow = clock["flow"]
            # standing still until a test sets flow; then it runs at 40 fake
            # seconds per real second, the way a real monotonic clock flows
            return clock["t"] if flow is None \
                else clock["t"] + (time_mod.monotonic() - flow) * 40.0

        app = SimpleNamespace(stop_flag=False, log=logs.append, logs=logs,
                              watchdog_down=down, watchdog_mux=down * 2,
                              watchdog_sleep=50, watchdog_tick=0.05,
                              watch_clock=the_clock)
        outdir = tempfile.mkdtemp(prefix="wd6-")
        self.addCleanup(shutil.rmtree, outdir, True)
        item = {"opts": {"outdir": outdir}}
        for m in ("_watch_start", "_watch_stop", "_watch_progress", "_watch_slept"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        return app, item, logs, clock

    def _gated_tool(self, gate, code=None):
        env = dict(os.environ, RR_GATE=gate)
        p = subprocess.Popen([sys.executable, "-c", code or self.GATE_CODE],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, env=env)
        p.args = [sys.executable, "-c", code or self.GATE_CODE]  # what the words name
        return p

    def _wait_ticks(self, clock, n, limit=60.0):
        """Wait for the watchdog thread to have ticked n times. The bound is a
        wait, not a budget: under a machine full of spinners each 0.05 s tick
        sleep can stretch to seconds, and the verdicts here are about what the
        watchdog does, never about how fast."""
        end = time_mod.monotonic() + limit
        while clock["calls"] < n and time_mod.monotonic() < end:
            time_mod.sleep(0.01)
        return clock["calls"] >= n

    def _advance_on_growth(self, app, clock, path, total=70.0, step=35.0, bound=120.0):
        """Move the fake clock forward only across growth the sampler hasn't
        seen yet (a file grown past its own last snapshot) and only a watchdog
        tick apart - so no look can ever find a full quiet limit with nothing
        new, whatever the machine is doing (the trap that killed this test
        under load). -> the amount advanced."""
        end = time_mod.monotonic() + bound
        gated = clock["calls"]
        advanced = 0.0
        while advanced < total and time_mod.monotonic() < end:
            act = app._watch_acts.get("i1")
            snap = act["files"] if act else None
            try:
                st = os.stat(path)
                key = (st.st_size, st.st_mtime)
            except OSError:
                key = None
            unseen = act is not None and key is not None \
                and (snap is None or snap.get(path) != key)
            if unseen and clock["calls"] > gated:
                gated = clock["calls"]
                clock["t"] += step
                advanced += step
            else:
                time_mod.sleep(0.005)
        return advanced

    def test_a_short_sleep_does_not_kill_a_healthy_row(self):
        app, item, logs, clock = self._watch_app(down=30)
        gate = os.path.join(item["opts"]["outdir"], "gate")
        p = self._gated_tool(gate)
        self.addCleanup(self._ensure_dead, p)
        saved_row = getattr(ripper.gui.queue.QueueMixin._tls, "row", None)
        self.addCleanup(setattr, ripper.gui.queue.QueueMixin._tls, "row", saved_row)
        ripper.gui.queue.QueueMixin._tls.row = "i1"
        app._row_procs = {"i1": [p]}
        ev = app._watch_start("i1", item)
        try:
            self.assertTrue(self._wait_ticks(clock, 3), "the watchdog never ticked")
            clock["t"] += 10   # the PC slept ten minutes: under the 30-minute... (30 s here)
            self.assertTrue(self._wait_ticks(clock, 6),
                            "no tick ran while the slept-through clock was owed")
            self.assertFalse(any("stopped responding" in l for l in logs))
            self.assertFalse(any("The PC was asleep" in l for l in logs),
                             "a short gap was mistaken for a sleep")
            self.assertIsNone(p.poll(), "a short sleep killed a healthy tool")
            open(gate, "wb").close()   # the PC woke and the tool carried on
            p.wait(10)
            self.assertEqual(p.poll(), 0)
        finally:
            app._watch_stop("i1", ev)
        self.assertTrue(ev.wait(30), "the watchdog thread never came back")

    def test_a_sleep_is_never_a_hang_until_the_row_wastes_its_window(self):
        """The PC sleeping is not the tool hanging: waking from a sleep far past
        the limit resets the row's stall clock and logs one plain line, and the
        row is only killed if it then shows no progress for the full limit
        after waking."""
        app, logs, clock, gate, p, ev = self._watch_row(down=30)
        try:
            self.assertTrue(self._wait_ticks(clock, 3), "the watchdog never ticked")
            clock["t"] += 100   # the PC slept: far past the 30 s limit
            self.assertTrue(self._wait_ticks(clock, 6), "no tick ran after the sleep")
            self.assertFalse(any("stopped responding" in l for l in logs),
                             "the sleep itself was judged a hang")
            self.assertEqual(
                [l for l in logs if "The PC was asleep - downloads carry on." in l],
                ["The PC was asleep - downloads carry on."],  # exactly one line
                "the wake was not announced, or was announced more than once")
            self.assertIsNone(p.poll(), "the sleeping tool was killed anyway")
            # awake: from here the clock flows the way a real monotonic does,
            # and the row only dies if it now sits silent for a full window
            clock["flow"] = time_mod.monotonic()
            end = time_mod.monotonic() + 60
            while not any("stopped responding" in l for l in logs) \
                    and time_mod.monotonic() < end:
                time_mod.sleep(0.02)
            self.assertTrue(any("stopped responding" in l for l in logs),
                            "no progress for a full window after waking went unpunished")
            self.assertTrue(any("with no progress; Retry to try again." in l
                                for l in logs))
            self.assertNotEqual(p.wait(10), 0, "the hung tool's tree was not killed")
            self.assertEqual(
                [l for l in logs if "The PC was asleep" in l],
                ["The PC was asleep - downloads carry on."])  # still exactly one
        finally:
            app._watch_stop("i1", ev)
        self.assertTrue(ev.wait(30), "the watchdog thread never came back")

    def test_two_rows_wake_together_and_the_line_is_logged_once(self):
        """The wake is app-wide: every running row's no-progress clock restarts,
        and the plain line is logged once no matter how many rows were running."""
        app, item, logs, clock = self._watch_app(down=30)
        saved_row = getattr(ripper.gui.queue.QueueMixin._tls, "row", None)
        self.addCleanup(setattr, ripper.gui.queue.QueueMixin._tls, "row", saved_row)
        ripper.gui.queue.QueueMixin._tls.row = "i1"
        row_procs, evs = {}, {}
        for iid in ("i1", "i2"):
            row_procs[iid] = [self._gated_tool(
                os.path.join(item["opts"]["outdir"], "gate" + iid))]
        app._row_procs = row_procs
        for iid in ("i1", "i2"):
            evs[iid] = app._watch_start(iid, dict(item))
        try:
            self.assertTrue(self._wait_ticks(clock, 4), "the watchdogs never ticked")
            clock["t"] += 100   # the PC slept past the limit with both rows running
            self.assertTrue(self._wait_ticks(clock, 7), "no tick ran after the sleep")
            asleep = [l for l in logs if "The PC was asleep" in l]
            self.assertEqual(len(asleep), 1, asleep)
            for iid in ("i1", "i2"):   # every running row got its fresh window
                self.assertEqual(app._watch_acts[iid]["out"], clock["t"],
                                 "row %s was still judged on the sleep" % iid)
            self.assertTrue(all(p.poll() is None for p in row_procs.values()
                                for p in p), "a sleeping row was killed anyway")
            self.assertFalse(any("stopped responding" in l for l in logs))
        finally:
            for iid, ev in evs.items():
                app._watch_stop(iid, ev)
            for ps in row_procs.values():
                for p in ps:
                    self._ensure_dead(p)

    @staticmethod
    def _ensure_dead(p):
        if p.poll() is None:
            p.kill()
        p.wait(10)

    def _watch_row(self, down=30, item_over=None, code=None):
        app, item, logs, clock = self._watch_app(down)
        item.update(item_over or {})
        gate = os.path.join(item["opts"]["outdir"], "gate")
        if code is not None:
            grow = os.path.join(item["opts"]["outdir"], "growing.part")
            os.environ["RR_GROW_FILE"] = grow
            self.addCleanup(os.environ.pop, "RR_GROW_FILE", None)
        p = self._gated_tool(gate, code)
        self.addCleanup(self._ensure_dead, p)
        saved_row = getattr(ripper.gui.queue.QueueMixin._tls, "row", None)
        self.addCleanup(setattr, ripper.gui.queue.QueueMixin._tls, "row", saved_row)
        ripper.gui.queue.QueueMixin._tls.row = "i1"
        app._row_procs = {"i1": [p]}
        ev = app._watch_start("i1", item)
        return app, logs, clock, gate, p, ev

    def test_a_clock_step_backwards_cannot_blind_the_growth_check(self):
        """The wall clock steps back an hour mid-row (NTP or a manual change):
        files written after that carry mtimes behind the row's start - they must
        still count, or a silently working mux would be read as hung and killed
        the first time the sampler looked at the folder. The clock moves only
        when this test moves it, and only across growth the sampler hasn't
        seen yet, so a loaded machine can't starve the tool into a false hang."""
        code = self.GROW_CODE
        app, logs, clock, gate, p, ev = self._watch_row(
            item_over={"started": time_mod.time() + 3600}, code=code)
        try:
            self.assertTrue(self._wait_ticks(clock, 3), "the watchdog never ticked")
            moved = self._advance_on_growth(app, clock, os.environ["RR_GROW_FILE"],
                                            total=70.0)   # two past-the-limit steps
            self.assertEqual(moved, 70.0, "the sampler stopped looking")
            self.assertFalse(any("stopped responding" in l for l in logs),
                             "a clock step backwards blinded the growth check")
            self.assertFalse(any("The PC was asleep" in l for l in logs),
                             "a wall-clock step alone was taken for a sleep")
            open(gate, "wb").close()
            p.wait(30)
            self.assertEqual(p.poll(), 0)
        finally:
            app._watch_stop("i1", ev)
        self.assertTrue(ev.wait(30), "the watchdog thread never came back")


class WatchListCatchUpTests(unittest.TestCase):
    """The hourly watch-list loop when time itself went wrong: a stamp a week
    old (the PC was off, or the app was closed) checks exactly once, never
    twice the same day; an episode whose air day arrived while offline is
    picked up even with a fresh stamp; and when nothing is due the loop stays
    alive but stays quiet."""

    def _app(self, watch=(), daily=True, busy=False):
        logs = []
        app = SimpleNamespace(watch=list(watch), busy_tools=busy, items={},
                              running=False, logs=logs, log=logs.append,
                              root=_FakeRoot(), checks=[],
                              v={"watch_daily": SimpleNamespace(get=lambda: daily)})
        app.watch_check = lambda rows=None, auto=False: app.checks.append(auto)
        app._auto_watch = rr.App._auto_watch.__get__(app)
        return app, logs

    def _patch(self, name, value):
        saved = getattr(ripper.gui.library, name)
        self.addCleanup(setattr, ripper.gui.library, name, saved)
        setattr(ripper.gui.library, name, value)

    def test_a_week_offline_checks_exactly_once_not_twice(self):
        app, logs = self._app(watch=({"url": "https://example.com/show",
                                      "name": "Show"},))
        age = {"v": 7 * 86400.0}   # the stamp says the last check was a week ago
        self._patch("stamp_age", lambda path: age["v"])
        self._patch("tool_path", lambda name: "yt-dlp" if name == "yt-dlp" else None)
        app._auto_watch()
        self.assertEqual(app.checks, [True])     # one catch-up check
        self.assertEqual([ms for _, ms, _ in app.root.afters], [3600 * 1000])
        age["v"] = 60.0   # ...which rewrote the stamp: the same day is done
        app._auto_watch()
        self.assertEqual(app.checks, [True])     # no second check the same day
        self.assertEqual(len(app.root.afters), 2)  # but the hourly loop went on

    def test_an_air_day_that_arrived_offline_is_checked_even_with_a_fresh_stamp(self):
        self._patch("stamp_age", lambda path: 60.0)
        self._patch("tool_path", lambda name: "yt-dlp" if name == "yt-dlp" else None)
        due, app = {"url": "https://example.com/s", "name": "S",
                    "expect_air": {"date": "2020-01-01"}}, None
        app, logs = self._app(watch=(due,), daily=False)  # the daily engine is off
        app._auto_watch()
        self.assertEqual(app.checks, [True])     # the air day is what made it check
        future = dict(due, expect_air={"date": "2999-12-31"})
        app2, _ = self._app(watch=(future,), daily=False)
        app2._auto_watch()
        self.assertEqual(app2.checks, [])        # a future air day waits

    def test_the_loop_stays_alive_but_quiet_when_nothing_is_due(self):
        self._patch("stamp_age", lambda path: 60.0)
        self._patch("tool_path", lambda name: "yt-dlp" if name == "yt-dlp" else None)
        app, logs = self._app()                  # no watch entries at all
        app._auto_watch()
        self.assertEqual(app.checks, [])
        self.assertEqual([ms for _, ms, _ in app.root.afters], [3600 * 1000])
        busy, _ = self._app(watch=({"url": "https://example.com/s"},), busy=True)
        busy._auto_watch()
        self.assertEqual(busy.checks, [])        # a busy moment waits, it doesn't skip
        self.assertEqual([ms for _, ms, _ in busy.root.afters], [3600 * 1000])
        nolib, _ = self._app(watch=({"url": "https://example.com/s"},))
        self._patch("tool_path", lambda name: None)
        nolib._auto_watch()
        self.assertEqual(nolib.checks, [])       # no yt-dlp: nothing to check with
        self.assertEqual([ms for _, ms, _ in nolib.root.afters], [3600 * 1000])


class LeavingSoonClockTests(unittest.TestCase):
    """Leaving-soon dates count calendar days in the viewer's own zone, never
    blocks of 24 hours: seven real days across a DST change still read
    "in 7 days" in Australia/Sydney's spring and fall changes, and an entry
    whose leaving date has passed is out of the panel whatever the window."""

    def test_seven_real_days_across_a_dst_change_still_say_in_7_days(self):
        lt, day_of = ripper.library.leave_text, ripper.library.leaving_day
        spring = time_mod.mktime((2026, 10, 3, 12, 0, 0, 0, 0, -1))  # Sat noon
        fall = time_mod.mktime((2026, 4, 4, 12, 0, 0, 0, 0, -1))     # Sat noon
        for now in (spring, fall):
            exp = now + 7 * 86400
            label = lt(exp, now=now)
            # 7 real days across the spring change is 7 clock days minus the
            # skipped hour - still the same calendar-day count, never 6 or 8
            self.assertEqual(label, "%s - in 7 days" % day_of(exp), label)

    def test_expired_entries_leave_the_panel_and_say_gone(self):
        es, lt = ripper.library.expiring_soon, ripper.library.leave_text
        now = time_mod.time()
        lt_now = time_mod.localtime(now)
        past = time_mod.mktime((lt_now.tm_year, lt_now.tm_mon, lt_now.tm_mday - 2,
                                12, 0, 0, 0, 0, -1))       # two days ago, noon
        self.assertEqual(es([{"expires": past}], 30), [])   # gone: not listed
        self.assertEqual([e["expires"] for e in es(
            [{"expires": now + 5}, {"expires": now + 30 * 86400 + 5},
             {"expires": now + 30 * 86400}], 30)],
            [now + 5, now + 30 * 86400])   # the window's far edge is inclusive
        self.assertTrue(lt(past, now=now).endswith(" - gone"))
