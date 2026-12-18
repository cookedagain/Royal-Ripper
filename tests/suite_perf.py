"""The perf gate: the wall-clock budget tests, run ALONE, not inside the main
suite. These assert real elapsed time - a 100,000-entry history loading at
startup in under a second, and the real App window answering every scale
scenario (a 1,000-row queue built, sorted and flushed, a 100,000-entry
history searched and scrolled, 200 watched shows listed over a year-sized
archive, a 5,000-line log landed, 300 links added at once, a 400-plugin
catalogue filtered) within the 200 ms UI-watchdog limit - so a loaded machine
starves them by design: they measure the app, not the machine. The owner's
2026-12-18 call moved them out of the main suite (which must stay green even
under a spinner per core) with their own gate:

    python -m unittest tests.suite_perf

Run it on an idle machine; a failure here is a real slowdown until proven
otherwise. The main suite keeps the logic halves (the log-pruning rules, the
UI-watchdog behaviour checks); the hang watchdog tests run on the fake clock
in suite_phase5/suite_phase6 instead of on real time.
"""

import builtins
import json
import shutil
import time as time_mod
import tkinter as tk

from tests._common import (UiWatch, _holders, _patch_owners, mock, os,
                           ripper, rr, tempfile, unittest)


def _fake_dialogs():
    """The smoke's recorded dialogs: every messagebox call is noted, none is
    ever shown, and the asks answer yes."""
    popped = []
    mb = type("FakeMB", (), {n: staticmethod((lambda __n=n: lambda *a, **k:
                                              popped.append(__n) or True)(n))
                             for n in ("showinfo", "showwarning", "showerror",
                                       "askyesno", "askokcancel")})
    sd = type("FakeSD", (), {"askstring": staticmethod(lambda *a, **k: None)})
    return mb, sd, popped


class StartupBudgetTests(unittest.TestCase):
    """Real-time budgets on the startup path itself."""

    def test_a_100000_entry_history_loads_at_startup_in_under_a_second(self):
        """History isn't compacted (the owner's call - old history stays): the
        price is the startup read, and that is the budget - 100,000 entries
        must load in under a second, and the History tab must stay under the
        200 ms watchdog (the ScaleTests scenario runs the tab at this size)."""
        tmp = tempfile.mkdtemp(prefix="rr-p7-hist100k-")
        self.addCleanup(shutil.rmtree, tmp, True)
        hist = os.path.join(tmp, "history.jsonl")
        with open(hist, "wb") as f:
            for n in range(100000):
                f.write((json.dumps(
                    {"time": "2026-01-01 00:00", "title": "Show episode %05d" % n,
                     "url": "https://www.abc.net.au/iview/ep%05d" % n,
                     "site": "abc.net.au",
                     "files": [os.path.join(tmp, "ep%05d.mp4" % n)]},
                    ensure_ascii=False) + "\n").encode("utf-8"))
        for o, attr in _patch_owners("HISTORY_FILE"):
            p = mock.patch.object(o, attr, hist)
            p.start()
            self.addCleanup(p.stop)
        del ripper.library._HIST_PENDING[:]        # nothing a previous test left behind
        ripper.library._HIST_CACHE["key"] = None   # a cold read, the way a start-up is
        t0 = time_mod.monotonic()
        entries = ripper.library.load_history()
        took = time_mod.monotonic() - t0
        self.assertEqual(len(entries), 100000)
        self.assertLess(took, 1.0,
                        "loading 100,000 history entries took %.2f s at startup" % took)


class ScaleTests(unittest.TestCase):
    """The plan's six scenarios against the real App window, watched: no
    operation may keep the Tk main thread from answering past 200 ms."""

    @classmethod
    def setUpClass(cls):
        cls._bin_was = [(m, m.BIN_DIR) for m in _holders("BIN_DIR")]
        for m, _v in cls._bin_was:
            m.BIN_DIR = r"Z:\scratch rip\bin"     # the real tools, the smoke's way
        mb, sd, cls.popped = _fake_dialogs()
        cls._contexts = [mock.patch.object(m, "messagebox", mb) for m in _holders("messagebox")]
        cls._contexts += [mock.patch.object(m, "simpledialog", sd) for m in _holders("simpledialog")]
        cls._contexts += [
            mock.patch.object(rr.App, "_size_soon", lambda self, iid: None),
            mock.patch.object(rr.App, "_check_tools", lambda self: None),
            mock.patch.object(rr.App, "_auto_app_check", lambda self: None),
            mock.patch.object(rr.App, "_auto_keys_refresh", lambda self: None),
        ]
        for c in cls._contexts:
            c.start()
        cls.root = tk.Tk()
        cls.root.withdraw()                       # never a window on screen
        cls.app = rr.App(cls.root)
        for _ in range(4):
            cls.root.update()

    @classmethod
    def tearDownClass(cls):
        try:
            ripper.saver.close_all()              # drain and stop the background savers
        except Exception:
            pass
        cls.app.stop_flag = True
        cls.root.update()
        for aid in cls.root.tk.call("after", "info"):
            cls.root.after_cancel(aid)     # park the app's own timer chains (pump, clock)
        cls.root.destroy()
        for c in reversed(cls._contexts):
            c.stop()
        for m, v in cls._bin_was:
            m.BIN_DIR = v

    def setUp(self):
        self.ui = UiWatch(self.root)

    def test_a_queue_of_1000_rows_stays_responsive(self):
        app = self.app
        app.tree.delete(*app.tree.get_children())
        app.items = {}
        o = app.opts()

        def build():
            for n in range(1000):
                app._enqueue("https://www.abc.net.au/iview/s7ep%04d" % n, o)

        with self.ui:
            self.ui.run(build, "build a 1,000-row queue")
            self.ui.run(lambda: app._sort_tree(app.tree, "queue", "title", False),
                        "sort 1,000 rows")
            self.ui.run(app._summary, "summary over 1,000 rows")
            rows = {iid: {"status": "Working"} for iid in list(app.items)[:400]}
            self.ui.run(lambda: app._flush({}, rows), "flush 400 row updates")
        self.assertEqual(len(app.items), 1000)

    def test_a_history_of_100000_entries_stays_responsive(self):
        app = self.app
        app.history = [{"time": "2026-01-01 00:00", "title": "Show episode %05d" % n,
                        "site": "abc.net.au",
                        "url": "https://www.abc.net.au/iview/ep%05d" % n,
                        "files": [os.path.join(tempfile.gettempdir(), "rr-p7", "ep%05d.mp4" % n)]}
                       for n in range(100000)]
        with self.ui:
            self.ui.run(app._fill_history, "fill the history tab from 100,000 entries")
            for term in ("episode 000", "abc.net.au", "zzz nothing matches"):
                self.ui.run(lambda t=term: app.h_term.set(t), "search history for %r" % term)
            self.ui.run(lambda: app.h_term.set(""), "clear the history search")
            self.ui.run(lambda: app._sort_tree(app.h_tree, "history", "title", False),
                        "sort the shown history rows")
            self.ui.run(lambda: app.h_tree.yview_moveto(0.5), "scroll the history")
        self.assertEqual(len(app.h_tree.get_children()), 2000,
                         "the history display cap didn't hold")
        self.assertEqual(app.h_count.get(), "100000 download(s)")

    def test_200_watched_shows_stay_responsive(self):
        app = self.app
        now = time_mod.time()
        app.watch = [{"url": "https://www.abc.net.au/iview/show%03d" % n,
                      "name": "Show %03d" % n, "match": "", "last": "2026-12-17",
                      "found": "2026-12-10", "got": n % 40,
                      "leaving": [{"expires": now + (k + 1) * 86400.0,
                                   "title": "Ep %d" % (k + 1),
                                   "url": "https://www.abc.net.au/iview/show%03d/ep%d" % (n, k),
                                   "aid": "rrp7-%03d-%d" % (n, k)} for k in range(6)]}
                     for n in range(200)]
        with open(ripper.paths.ARCHIVE_FILE, "w", encoding="utf-8") as f:
            for n in range(20000):    # a year of use: ~20,000 ids in the archive
                f.write("aid-from-a-year-of-use-%05d\n" % n)
        real_open, count = builtins.open, {"archive": 0}
        want = os.path.normcase(os.path.abspath(ripper.paths.ARCHIVE_FILE))

        def counting(file, *a, **k):
            try:
                if os.path.normcase(os.path.abspath(file)) == want:
                    count["archive"] += 1
            except (TypeError, ValueError):
                pass
            return real_open(file, *a, **k)

        with mock.patch.object(builtins, "open", counting), self.ui:
            self.ui.run(app._fill_watch, "list 200 watched shows")
        self.assertLessEqual(count["archive"], 2,
                             "one fill read the archive %d times - a read per leaving "
                             "row is a blocking call the scale sweep caught" % count["archive"])
        self.assertEqual(len(app.w_tree.get_children()), 200)
        self.assertGreater(len(getattr(app, "l_rows", [])), 0,
                           "no leaving-soon rows came out of 200 watched shows")
        app.watch = []
        self.ui.run(app._fill_watch, "empty the watch list again")

    def test_a_5000_line_log_lands_without_stalling(self):
        app = self.app
        lines = ["[download] item %d:  12.3%% of 45.6MiB at 2.50MiB/s ETA 00:12" % i
                 for i in range(5000)]
        with self.ui:
            self.ui.run(lambda: app._flush(lines, {}), "flush a 5,000-line log")
            self.ui.run(lambda: app._flush(["one more line"], {}), "flush one more line")
        self.assertGreater(int(app.log_box.index("end-1c").split(".")[0]), 1)

    def test_adding_300_links_at_once_stays_responsive(self):
        app = self.app
        app.tree.delete(*app.tree.get_children())
        app.items = {}
        app.urls.delete("1.0", "end")
        app.urls.insert("1.0", "\n".join(
            "https://www.abc.net.au/iview/batch%03d" % n for n in range(300)))
        with self.ui:
            self.ui.run(app.add_urls, "add 300 links at once")
        self.assertEqual(len(app.items), 300)
        self.assertEqual(app.urls.get("1.0", "end").strip(), "")

    def test_the_plugin_catalogue_stays_responsive(self):
        app = self.app
        app.catalog = [{"full_name": "yt-dlp-plugins/plugin%03d" % n,
                        "desc": "a yt-dlp plugin for site %d of many" % n,
                        "stars": n % 500, "updated": "2026-12-%02d" % (1 + n % 28)}
                       for n in range(400)]
        with self.ui:
            self.ui.run(app._show_catalog, "show a 400-plugin catalogue")
            for term in ("site 12", "zzz none"):
                self.ui.run(lambda t=term: app.p_term.set(t), "filter the catalogue for %r" % term)
                shown = len(app.p_tree.get_children())
                self.assertLess(shown, 400, "%r filtered nothing out" % term)
        app.p_term.set("")
        self.ui.run(app._show_catalog, "show the full catalogue again")
        self.assertEqual(len(app.p_tree.get_children()), 400)


class UiHeadroomTests(unittest.TestCase):
    """The UI-watchdog's 200 ms limit must keep headroom over a quickish real
    operation - a real-time budget, so it lives here with the others."""

    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()

    def tearDown(self):
        self.root.destroy()

    def test_the_limit_has_headroom(self):
        ui = UiWatch(self.root)
        with ui:
            ui.run(lambda: time_mod.sleep(0.08), "a quickish op")
        self.assertEqual(ui.stalls, [])
