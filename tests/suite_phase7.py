"""Phase 7 (scale and responsiveness, plan L83-87): the wall-clock budget
scenarios - a 1,000-row queue, a 100,000-entry history, 200 watched shows, a
5,000-line log, 300 links at once, the plugin catalogue and the 100k startup
load - live in tests/suite_perf.py now (the owner's 2026-12-18 call: real-time
budgets get their own gate, run alone, so a loaded machine can't starve the
main suite and the main suite can't hide a real slowdown). What stays here is
the logic: the daily logs pruned to the last 90 days (never a log a problem
report would include), and the UI-watchdog behaviour - a healthy window
passes, a slow operation is caught by name, a stall inside the pump is caught.
"""

import shutil
import time as time_mod
import tkinter as tk

from tests._common import (UiWatch, _patch_owners, mock, os, ripper,
                           tempfile, unittest)


class GrowthTests(unittest.TestCase):
    """The owner's growth calls: the daily logs are pruned to the last 90 days
    (and never a log a problem report would include). History is NOT compacted
    - old history stays; its 100,000-entry startup budget runs in
    tests/suite_perf.py."""

    def test_a_year_of_daily_logs_is_pruned_to_the_last_90_days(self):
        """The owner's Phase 0 decision: the daily logs are kept for 90 days."""
        tmp = tempfile.mkdtemp(prefix="rr-p7-logs-")
        self.addCleanup(shutil.rmtree, tmp, True)
        for o, attr in _patch_owners("LOG_DIR"):
            p = mock.patch.object(o, attr, tmp)
            p.start()
            self.addCleanup(p.stop)
        now = time_mod.time()
        for d in range(365):
            day = time_mod.strftime("%Y-%m-%d", time_mod.localtime(now - d * 86400))
            path = os.path.join(tmp, "royalripper-%s.txt" % day)
            with open(path, "w", encoding="utf-8") as f:
                f.write("day %d\n" % d)
            os.utime(path, (now - d * 86400, now - d * 86400))  # true ages, so
            # the report floor's "3 newest by mtime" is deterministic: the
            # three newest are today's neighbours, inside the keep window.
        ripper.gui.queue._prune_old_logs(now=now)
        left = os.listdir(tmp)
        self.assertLessEqual(len(left), ripper.gui.queue.LOG_KEEP_DAYS + 1,
                             "the old daily logs weren't pruned to the last 90 days: %s" % left[:5])
        self.assertIn("royalripper-%s.txt" % time_mod.strftime("%Y-%m-%d", time_mod.localtime(now)),
                      left, "today's log went with the old ones")
        self.assertIn("royalripper-%s.txt" % time_mod.strftime(
            "%Y-%m-%d", time_mod.localtime(now - 60 * 86400)),
            left, "a 60-day-old log was pruned - the keep is 90 days, not 30")

    def test_a_problem_reports_logs_are_never_pruned(self):
        """The problem report zips the 3 newest daily logs by mtime
        (checkup.make_problem_report): the prune must keep those even if the
        keep window were set tighter than that."""
        tmp = tempfile.mkdtemp(prefix="rr-p7-report-")
        self.addCleanup(shutil.rmtree, tmp, True)
        for o, attr in _patch_owners("LOG_DIR"):
            p = mock.patch.object(o, attr, tmp)
            p.start()
            self.addCleanup(p.stop)
        now = time_mod.time()
        for d in range(10):
            day = time_mod.strftime("%Y-%m-%d", time_mod.localtime(now - d * 86400))
            path = os.path.join(tmp, "royalripper-%s.txt" % day)
            with open(path, "w", encoding="utf-8") as f:
                f.write("day %d\n" % d)
            os.utime(path, (now - d * 86400, now - d * 86400))  # mtimes like the real days
        ripper.gui.queue._prune_old_logs(keep_days=0, now=now)
        left = sorted(os.listdir(tmp))
        self.assertEqual(left, sorted(
            "royalripper-%s.txt" % time_mod.strftime("%Y-%m-%d", time_mod.localtime(now - d * 86400))
            for d in range(3)),
            "the problem report's 3 newest logs must survive any keep window: %s" % left)

    def test_the_log_write_prunes_once_a_session(self):
        tmp = tempfile.mkdtemp(prefix="rr-p7-logwrite-")
        self.addCleanup(shutil.rmtree, tmp, True)
        for o, attr in _patch_owners("LOG_DIR"):
            p = mock.patch.object(o, attr, tmp)
            p.start()
            self.addCleanup(p.stop)
        now = time_mod.time()
        for d in range(1, 7):    # six stale logs; d = 1 is the newest of them
            path = os.path.join(tmp, "royalripper-2020-01-%02d.txt" % (10 + d))
            with open(path, "w", encoding="utf-8") as f:
                f.write("old %d\n" % d)
            m = now - (500 + d) * 86400.0
            os.utime(path, (m, m))
        p = mock.patch.object(ripper.gui.queue, "_LOGS_PRUNED", False)
        p.start()
        self.addCleanup(p.stop)
        with ripper.gui.queue._LOG_LOCK:
            del ripper.gui.queue._LOG_PENDING[:]
            ripper.gui.queue._LOG_PENDING.append("a test block\n")
        ripper.gui.queue._append_log_lines()
        self.assertTrue(ripper.gui.queue._LOGS_PRUNED,
                        "the first log write of a session didn't prune")
        left = sorted(n for n in os.listdir(tmp) if n.startswith("royalripper-2020"))
        self.assertEqual(left, ["royalripper-2020-01-11.txt", "royalripper-2020-01-12.txt"],
                         "the prune must keep the 2 newest stale logs (the report's "
                         "3rd slot is today's own log) and drop the rest: %s" % left)
        with open(os.path.join(tmp, "royalripper-%s.txt" % time_mod.strftime("%Y-%m-%d")),
                  encoding="utf-8") as f:
            self.assertIn("a test block", f.read())


class UiWatchTests(unittest.TestCase):
    """The watchdog itself: a healthy window passes, a blocked one is caught
    with the operation's name, and a stall inside the pump is caught too."""

    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()

    def tearDown(self):
        self.root.destroy()

    def test_a_healthy_window_passes(self):
        ui = UiWatch(self.root)
        with ui:
            ui.run(lambda: None, "quick op")
            ui.pump(0.05)
        self.assertEqual(ui.stalls, [])

    def test_a_slow_operation_is_caught_by_name(self):
        ui = UiWatch(self.root, limit=0.05)
        with self.assertRaises(AssertionError) as caught:
            with ui:
                ui.run(lambda: time_mod.sleep(0.3), "slow op")
        self.assertIn("slow op", str(caught.exception))
        self.assertGreaterEqual(ui.stalls[0][1], 0.25)

    def test_a_stall_inside_the_pump_is_caught(self):
        def slow():
            time_mod.sleep(0.3)
        self.root.after(10, slow)     # the window blocks while answering this event
        ui = UiWatch(self.root, limit=0.05)
        with self.assertRaises(AssertionError):
            with ui:
                ui.pump(0.3, "pumping a stalled window")


class ProblemReportScrubTests(unittest.TestCase):
    """Phase 5g: a problem report never carries the free-form 'extra' yt-dlp
    arguments (which can hold passwords) from settings, and every text it
    includes scrubs -p / -u / --*password values."""

    def test_report_scrubs_credentials_and_drops_the_extra_setting(self):
        import zipfile
        tmp = tempfile.mkdtemp(prefix="rr-p5g-")
        self.addCleanup(shutil.rmtree, tmp, True)
        logs = os.path.join(tmp, "logs")
        os.makedirs(logs)
        with open(os.path.join(logs, "royalripper-2026-01-01.txt"), "w", encoding="utf-8") as f:
            f.write("yt-dlp -p secret-log --video-password=logpw https://x\n")
        settings = {
            "extra": "-u logme -p settingsecret --video-password=settingpw",
            "cookies": "None",
            "outdir": tmp,
        }
        patches = [
            mock.patch.object(ripper.checkup, "BASE_DIR", tmp),
            mock.patch.object(ripper.checkup, "LOG_DIR", logs),
            mock.patch.object(ripper.checkup, "load_settings", lambda: dict(settings)),
            mock.patch.object(ripper.checkup, "load_engines", lambda: {}),
            mock.patch.object(ripper.checkup, "installed_plugins", lambda: []),
            mock.patch.object(ripper.checkup, "tool_version", lambda name: "1.0"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        item = {"url": "https://x/show", "shown": "Failed", "title": "Show S01E01",
                "opts": {"extra": "--password=itemsecret", "outdir": tmp},
                "log": ["ERROR: HTTP Error 503",
                        "yt-dlp -p itemsecret --http-password itempw https://x"]}
        path = ripper.checkup.make_problem_report(
            queue_lines=["yt-dlp -u user:pass --archive-password qsecret https://x"], item=item)
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            system = z.read("system.txt").decode("utf-8")
            failed = z.read("failed-item.txt").decode("utf-8")
            log = z.read("royalripper-2026-01-01.txt").decode("utf-8")
        self.assertIn("failed-item.txt", names)
        self.assertIn("  cookies = None", system)
        self.assertFalse([l for l in system.splitlines() if l.startswith("  extra")],
                         "system.txt must not carry the free-form extra setting")
        text = system + failed + log
        for secret in ("settingsecret", "settingpw", "logme", "secret-log", "logpw",
                       "itemsecret", "itempw", "user:pass", "qsecret"):
            self.assertNotIn(secret, text, "a report leaked %r" % secret)
        self.assertIn("[removed]", system)
        self.assertIn("[removed]", failed)
        self.assertIn("[removed]", log)
