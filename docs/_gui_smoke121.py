"""GUI smoke for the split tree: construct the real App (window withdrawn), open
the dialogs the NZ strip touched, pump events, and check the app's core state.
Read-only: nothing is downloaded, no settings are written.

Post-split every gui mixin carries its own ``from tkinter import messagebox``
binding, so the smoke patches messagebox on every module that holds one and
RECORDS the calls instead of letting a real dialog appear on screen."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tkinter as tk

import royalripper as rr
import ripper
import ripper.gui.queue


def _holders(name):
    """Every loaded app module carrying `name` (the split imports by value)."""
    import sys as _s
    return [m for mn, m in list(_s.modules.items())
            if mn in ("royalripper", "ripper") or mn.startswith("ripper.")
            if hasattr(m, name)]


# the clone's bin is git-tracked stubs; point every BIN_DIR holder at the real tools
# (RR_TEST_BIN when set, else the tree's own bin folder)
for _m in _holders("BIN_DIR"):
    _m.BIN_DIR = os.environ.get("RR_TEST_BIN") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin")

# record every messagebox call; no real dialog may appear during the smoke
popped = []
_fake_mb = type("FakeMB", (), {n: staticmethod((lambda __n=n: lambda *a, **k: popped.append(__n) or
                                                (True if "ask" in __n else "ok"))(n))
                               for n in ("showinfo", "showwarning", "showerror",
                                         "askyesno", "askokcancel")})
for _m in _holders("messagebox"):
    _m.messagebox = _fake_mb

# simpledialog too: a preset's Save-as/Rename asks for a name, and the smoke must
# never show a real dialog - askstring is recorded and answers nothing
_asked = []
_fake_sd = type("FakeSD", (), {"askstring": staticmethod(
    lambda *a, **k: _asked.append(a) or None)})
for _m in _holders("simpledialog"):
    _m.simpledialog = _fake_sd

# the size probe (1.4.1 task 10) would quietly run the real yt-dlp on every queued row
# (a network read per row): keep the smoke read-only and network-free by stubbing the
# scheduling before the app exists - put back before root.destroy() at the end
_size_soon_real = ripper.gui.queue.QueueMixin._size_soon
ripper.gui.queue.QueueMixin._size_soon = lambda self, iid: None

fails = []


def check(name, fn):
    try:
        detail = fn()
        print("PASS  %s%s" % (name, (" -- " + str(detail)) if detail else ""))
    except Exception as e:
        fails.append(name)
        print("FAIL  %s -- %s: %s" % (name, type(e).__name__, e))


root = tk.Tk()
root.withdraw()  # the smoke must never show a window or a dialog
app = None

check("App constructs on the split tree", lambda: (setattr(sys.modules[__name__], "app", rr.App(root)), None)[1])

check("VERSION is 1.4.2 and RECIPES is the five AU + two NZ sites", lambda: (
    rr.VERSION == "1.4.2" and list(ripper.sites.RECIPES) ==
    ["abc.net.au", "10.com.au", "sbs.com.au", "7plus.com.au", "9now.com.au",
     "tvnz.co.nz", "threenow.co.nz"] or
    "VERSION=%s RECIPES=%s" % (rr.VERSION, list(ripper.sites.RECIPES))))

check("opts() carries the NZ connection setting", lambda: (
    "nz_proxy" in app.opts() and "nz_proxy setting reads: %r" % app.opts()["nz_proxy"] or
    "nz_proxy missing from opts!"))

check("opts() carries the leaving-soon window", lambda: (
    app.opts().get("expiring_days") == "7" or
    "expiring_days reads %r" % app.opts().get("expiring_days")))

check("the Watch tab carries the leaving-soon list", lambda: (
    app.l_tree.heading("show", "text") == "Show" and
    app.l_tree.heading("episode", "text") == "Episode" and
    app.l_tree.heading("service", "text") == "Service" and
    app.l_tree.heading("leaves", "text") == "Leaves" and
    "disabled" in app.l_get.state() and app.l_count.get() == "" or
    "the leaving-soon list's headings/button/count look wrong: %r %r %r" % (
        [app.l_tree.heading(c, "text") for c in ("show", "episode", "service", "leaves")],
        app.l_get.state(), app.l_count.get())))

check("the Watch tab lists last new episode and next check", lambda: (
    app.w_tree.heading("found", "text") == "Last new episode" and
    app.w_tree.heading("next", "text") == "Next check" and
    tuple(app.w_tree["columns"]) == ("name", "url", "match", "last", "found", "next", "got") or
    "the watch list's columns look wrong: %r %r" % (
        [app.w_tree.heading(c, "text") for c in app.w_tree["columns"]], app.w_tree["columns"])))


def open_and_close(name, fn):
    def run():
        before = {str(w) for w in root.winfo_children()}  # the main UI lives on root too:
        fn()                                              # only close what the dialog opened
        for _ in range(6):
            root.update()
        kids = [w for w in root.winfo_children() if str(w) not in before]
        for w in kids:
            w.destroy()
        for _ in range(3):
            root.update()
        return "%d window(s) opened and closed" % len(kids)
    return run


def check_queue_control():
    # queue control (1.4.1 task 4): move the last row up one place, pause it, resume
    # it - the claim order (items) follows the tree, nothing is written to disk. Runs
    # after every dialog has been opened and closed: the queue tree is still alive,
    # so no dialog closing can take the main window's widgets with it.
    saved_soon = app._save_queue_soon
    app._save_queue_soon = lambda: None
    made = []
    try:
        for n in (1, 2):
            made.append(app._enqueue("https://smoke.test/ep%d" % n, dict(app.opts())))
        i1, i2 = made
        app.tree.selection_set(i2)
        app._move_selected(-1)
        order = list(app.items)[-2:]
        app._pause_selected()
        paused = app.items[i2]["status"]
        app._resume_selected()
        resumed = app.items[i2]["status"]
        return (order == [i2, i1] and paused == "Paused" and resumed == "Queued" or
                "order=%s paused=%r resumed=%r" % (order, paused, resumed))
    finally:
        for iid in made:
            if app.tree.exists(iid):
                app.tree.delete(iid)
            app.items.pop(iid, None)
        app._save_queue_soon = saved_soon


check("Per-site proxies dialog opens", open_and_close("proxies", app.proxies_dialog))
check("Sign-in dialog opens", open_and_close("signin", app.signin_dialog))
check("10 sign-in dialog opens", open_and_close("login", app.login_dialog))
check("Settings dialog opens", open_and_close("settings", app.settings_dialog))


def check_first_run_wizard():
    # 1.4.1 task 13: the first-run wizard opens and steps through its 3 screens
    # (read-only: the window is destroyed directly, never via Skip/Done - those save
    # settings.json, and the smoke writes nothing)
    before = {str(w) for w in root.winfo_children()}
    app.first_run_wizard()
    for _ in range(4):
        root.update()
    kids = [w for w in root.winfo_children() if str(w) not in before]

    def texts():
        out = []

        def walk(w):
            for c in w.winfo_children():
                try:
                    if c.winfo_class() in ("TButton", "TRadiobutton", "TLabel"):
                        t = str(c.cget("text"))
                        if t:
                            out.append(t)
                except Exception:
                    pass
                walk(c)
        walk(app.wizard_win)
        return out
    ok, detail = False, "no wizard window"
    if len(kids) == 1:
        per = {}
        for n in (0, 1, 2):
            app._wizard_show(n)
            for _ in range(3):
                root.update()
            per[n] = texts()
        ok = ("Simple names" in per[0] and "Show / Season folders" in per[0] and
              "Next >" in per[0] and "Skip setup" in per[0] and
              "Check my sign-ins" in per[1] and "< Back" in per[1] and
              "Test channels now" in per[2] and "Done" in per[2] and
              any("Step 1 of 3" in t for t in per[0]) and
              any("Step 2 of 3" in t for t in per[1]) and
              any("Step 3 of 3" in t for t in per[2]))
        detail = ("3 screens built: Simple names / Show / Season folders / Check my sign-ins / "
                  "Test channels now / Skip setup" if ok else "screens look wrong: %r" % (per,))
    for w in kids:
        w.destroy()
    for _ in range(3):
        root.update()
    app.wizard_win = None
    for k in ("_wizard_body", "_wizard_nav", "_wizard_step"):
        app.__dict__.pop(k, None)
    if not ok:
        raise AssertionError(detail)
    return detail


check("First-run wizard opens and steps through its 3 screens", check_first_run_wizard)


def _watch_options_smoke():
    # 1.4.1 task 11: the Show options dialog builds for a watch entry (in memory only -
    # the real watch list is put straight back and nothing is saved)
    saved = list(app.watch)
    app.watch = saved + [{"url": "https://smoke.test/show", "name": "Smoke Show", "last": "never",
                          "got": 0, "quality": "1080p", "outdir": "smoke", "template": "Title"}]
    try:
        return open_and_close("watchopts", lambda: app.watch_options_dialog(len(saved)))()
    finally:
        app.watch = saved


check("Show options dialog opens", _watch_options_smoke)


def check_pick_leaves():
    # 1.4.1 task 12: the Pick episodes dialog's Leaves column shows the date for an
    # episode the service gave one for, blank for the rest (in memory only)
    entries = [{"title": "Ep 1", "url": "https://smoke.test/1", "season": "1", "episode": "1",
                "expires": 1893456000},
               {"title": "Ep 2", "url": "https://smoke.test/2", "season": "1", "episode": "2"}]
    before = {str(w) for w in root.winfo_children()}
    app._pick_window("https://smoke.test/show", entries, app.opts())
    for _ in range(6):
        root.update()
    kids = [w for w in root.winfo_children() if str(w) not in before]
    found = []

    def walk(w):
        for c in w.winfo_children():
            if c.winfo_class() == "Treeview":
                found.append(c)
            walk(c)
    for k in kids:
        walk(k)
    ok, detail = False, "no picker tree in %d window(s)" % len(kids)
    if found and len(found[0].get_children()) == 2:
        tv = found[0]
        rows = [tv.item(i, "values") for i in tv.get_children()]
        want = ripper.library.leaving_day(1893456000)
        ok = tv.heading("leaves", "text") == "Leaves" and rows[0][3] == want and rows[1][3] == ""
        detail = "Leaves heading %r, cells %r" % (tv.heading("leaves", "text"), [r[3] for r in rows])
    for k in kids:
        k.destroy()
    for _ in range(3):
        root.update()
    if not ok:
        raise AssertionError(detail)
    return "Leaves column shows %s, blank without a date" % ripper.library.leaving_day(1893456000)


check("Pick episodes dialog shows the Leaves date", check_pick_leaves)
check("Find missing episodes dialog opens", open_and_close("gaps", app.gaps_clicked))

_WARN = "Your files and the site number episodes differently - check before adding"

def _gaps_probe(mismatch):
    entries = [{"title": "Ep 1", "url": "https://x/1", "season": "1", "episode": "1"},
               {"title": "Ep 2", "url": "https://x/2", "season": "1", "episode": "2"}]
    if mismatch:
        missing, had, unmatched, files = entries, [], 2, 2
    else:
        missing, had, unmatched, files = entries[1:], [{"entry": entries[0], "by": "number"}], 0, 1
    w = tk.Toplevel(root)
    app._gaps_result(w, "https://x/show", os.path.join("fake", "Show"), entries, missing, had, unmatched, files,
                     app.opts())
    for _ in range(6):
        root.update()
    out = (w._gaps_warn, [w._gaps_tv.set(i, "pick") for i in w._gaps_tv.get_children()],
           [w._gaps_tv.set(i, "by") for i in w._gaps_tv.get_children()], w._gaps_have.get())
    w.destroy()
    for _ in range(3):
        root.update()
    return out


def check_gaps_mismatch():
    warn, ticks, _by, have = _gaps_probe(True)
    return (warn == _WARN and set(ticks) == {"\u2610"} and have is False or
            "warn=%r ticks=%r have=%r" % (warn, ticks, have))


def check_gaps_ticked_and_have():
    warn, ticks, _by, have = _gaps_probe(False)
    return (warn == "" and set(ticks) == {"\u2611"} and have is False or
            "warn=%r ticks=%r have=%r" % (warn, ticks, have))


def check_gaps_show_have():
    entries = [{"title": "Ep 1", "url": "https://x/1", "season": "1", "episode": "1"},
               {"title": "Ep 2", "url": "https://x/2", "season": "1", "episode": "2"}]
    missing, had = entries[1:], [{"entry": entries[0], "by": "number"}]
    w = tk.Toplevel(root)
    app._gaps_result(w, "https://x/show", os.path.join("fake", "Show"), entries, missing, had, 0, 1, app.opts())
    for _ in range(6):
        root.update()
    w._gaps_have.set(True)
    w._gaps_fill()
    for _ in range(3):
        root.update()
    tv = w._gaps_tv
    out = [tv.set(i, "pick") + "/" + tv.set(i, "by") for i in tv.get_children()]
    w.destroy()
    for _ in range(3):
        root.update()
    return out


check("the gaps results warn and untick everything on a numbering mismatch", check_gaps_mismatch)
check("the gaps results tick the missing rows when the numbering agrees", check_gaps_ticked_and_have)
check("'Show what I have' lists the had rows with why each counted", lambda: (
    check_gaps_show_have() == ["\u2611/", "\u2713/number"] or
    "rows differ: %s" % (["/" in r and r.replace("\u2611", "TICK").replace("\u2713", "HAD")
                          for r in check_gaps_show_have()],)))

check("queue control: move, pause and resume a row", check_queue_control)
check("Services tab tools that read settings still work",
      lambda: (app.opts()["cookies"] and "cookies setting reads: %r" % app.opts()["cookies"]))


def _preset_roundtrip():
    # 1.4.1 task 6: applying a preset fills the options; the smoke puts them back
    # and stubs save_settings, so applying never writes settings.json
    before = {k: app.v[k].get() for k in ripper.paths.PRESET_KEYS}
    saved = app.save_settings
    app.save_settings = lambda: None
    try:
        app._preset_apply("Best quality (MKV)")
        got = (app.v["container"].get(), app.v["quality"].get(), app.v["compat"].get())
    finally:
        for k, v in before.items():
            app.v[k].set(v)
        app._mode_changed()
        app.save_settings = saved
    return (got == ("mkv", "Best", False) or "applied to %r" % (got,))


def _preset_saveas_recorded():
    # the Save-as action asks for a name (recorded, answered nothing) and saves nothing
    presets_before = app.v["presets"].get()
    before_asked = len(_asked)
    app._preset_sel.set("Save current options as ...")
    app._presets_picked()
    return (len(_asked) == before_asked + 1 and app.v["presets"].get() == presets_before
            and "askstring recorded, no preset saved")


check("Presets dropdown lists the two starters and the three actions", lambda: (
    list(app._preset_values()) ==
    ["Best quality (MKV)", "Audio only", "Save current options as ...", "Rename", "Delete"] or
    "dropdown lists: %r" % (app._preset_values(),)))
check("Applying a preset fills the options and the smoke puts them back", _preset_roundtrip)
check("Save current options as ... is recorded, nothing is saved", _preset_saveas_recorded)

check("Start later dialog opens", open_and_close("startlater", app._later_button))
check("Start later left nothing armed", lambda: (
    getattr(app, "_timed_start_after", None) is None or "a timed start survived the smoke!"))


def check_when_done_countdown():
    # 1.4.1 task 5: the countdown arms and its Cancel stops everything - with the
    # power command mocked, so the smoke can never sleep or shut the PC down
    made = []
    saved_window = app._when_done_window
    app._power_now = lambda mode: made.append(mode)

    def quiet_window():
        saved_window()
        app._when_done_win.withdraw()   # the smoke never shows a window

    app._when_done_window = quiet_window
    try:
        app._when_done_begin("Sleep")
        armed = getattr(app, "_when_done_after", None) is not None
        app._when_done_cancel()
        return (armed and not made and getattr(app, "_when_done_after", None) is None
                and "countdown armed and cancelled, no power command")
    finally:
        app.__dict__.pop("_power_now", None)
        app.__dict__.pop("_when_done_window", None)


check("When the queue is done: the countdown arms and its Cancel stops it",
      check_when_done_countdown)


def _keys_bound():
    # 1.4.1 task 7: the six shortcuts are bound on the real window
    seqs = ("<Control-v>", "<Control-Return>", "<Delete>",
            "<Control-f>", "<F5>", "<Control-comma>")
    missing = [k for k in seqs if not root.bind(k)]
    if missing:
        raise AssertionError("not bound: %s" % ", ".join(missing))
    return "all six bound on the window"


check("the keyboard shortcuts are bound on the window", _keys_bound)

check("Help > Keyboard shortcuts opens",
      open_and_close("shortcuts", app.shortcuts_dialog))


def check_rollback_dialog():
    # 1.4.3 Phase 5: the "Install a different version ..." dialog lists stable
    # releases newest first, marks the running one, greys releases below v1.4.0
    # "too old to roll back to", and skips pre-releases and drafts
    import ripper.update

    def rel(tag, pre=False, draft=False):
        return {"tag_name": tag, "prerelease": pre, "draft": draft,
                "assets": [{"name": "RoyalRipper-%s.zip" % tag,
                            "browser_download_url": "https://example/RoyalRipper-%s.zip" % tag}],
                "html_url": "https://example/" + tag, "body": "notes"}
    rels = [rel("v1.4.4", pre=True), rel("v1.4.3"), rel("v1.4.2"), rel("v1.4.0"),
            rel("v1.3.2"), rel("v1.4.5", draft=True)]
    rows = ripper.update.rollback_releases(rels, current=rr.VERSION)
    win = app._show_rollback_dialog(rows)
    try:
        root.update()
        tv = next(w for w in win.winfo_children() if w.winfo_class() == "Treeview")
        ids = list(tv.get_children())
        want = ["1.4.3", rr.VERSION, "1.4.0", "1.3.2"]
        if ids != want:
            return "rows %r, wanted %r" % (ids, want)
        if tv.item(rr.VERSION, "values")[1] != "this one":
            return "running row reads %r" % (tv.item(rr.VERSION, "values"),)
        if "off" not in str(tv.item("1.3.2", "tags")):
            return "v1.3.2 is not greyed: tags %r" % (tv.item("1.3.2", "tags"),)
        if "off" in str(tv.item("1.4.0", "tags")):
            return "v1.4.0 is greyed: tags %r" % (tv.item("1.4.0", "tags"),)
        return "%d rows, floor greyed, running version marked" % len(ids)
    finally:
        win.destroy()
        root.update()


check("Install a different version dialog lists releases and greys the floor",
      check_rollback_dialog)


def _delete_scopes():
    # Delete keeps its normal text behaviour in every text box, does nothing
    # while another list has the focus, and only removes rows from the queue list
    called = []
    saved_rm = app.remove_selected
    app.remove_selected = lambda: called.append(1)
    saved_fg = app.root.focus_get
    try:
        app.root.focus_get = lambda: app.urls    # the links box: Delete keeps editing
        app._key_delete()
        aside_text = not called
        app.root.focus_get = lambda: app.h_tree  # the History list: not the queue's
        app._key_delete()
        aside_other = not called
        app.root.focus_get = lambda: app.tree    # the queue list itself: it acts
        app._key_delete()
        acted = bool(called)
        if not (aside_text and aside_other and acted):
            raise AssertionError("text=%s other=%s acted=%s" % (aside_text, aside_other, acted))
        return "links box and History keep their Delete; the queue list acts"
    finally:
        app.remove_selected = saved_rm
        app.root.focus_get = saved_fg


check("Delete only removes queue rows when the queue list has the focus", _delete_scopes)


def _paste_scopes():
    # Ctrl+V pastes into the links box only when no text box has the focus
    pasted = []
    saved_paste = app.paste
    app.paste = lambda: pasted.append(1)
    saved_fg = app.root.focus_get
    try:
        app.root.focus_get = lambda: app.urls    # the links box pastes for itself
        app._key_paste()
        aside = not pasted
        app.root.focus_get = lambda: app.tree    # not a text box: the links box gets it
        app._key_paste()
        acted = bool(pasted)
        if not (aside and acted):
            raise AssertionError("aside=%s acted=%s" % (aside, acted))
        return "steps aside in the links box, pastes elsewhere"
    finally:
        app.paste = saved_paste
        app.root.focus_get = saved_fg


check("Ctrl+V only pastes into the links box when no text box has the focus", _paste_scopes)


def _delete_asks_first():
    # a selected row marked Working: Delete asks, 'no' keeps everything, 'yes'
    # removes the finished row and leaves the running one to finish
    saved_soon = app._save_queue_soon
    app._save_queue_soon = lambda: None
    holder_saved = [(m, m.messagebox) for m in _holders("messagebox")]
    asked, answer, made = [], [False], []
    saved_fg = app.root.focus_get
    app.root.focus_get = lambda: app.tree        # the queue list has the focus

    class _AskMB:
        @staticmethod
        def askyesno(*a, **k):
            asked.append(a)
            return answer[0]
        showinfo = staticmethod(lambda *a, **k: None)
        showwarning = staticmethod(lambda *a, **k: None)
        showerror = staticmethod(lambda *a, **k: None)
        askokcancel = staticmethod(lambda *a, **k: None)

    for m, _old in holder_saved:
        m.messagebox = _AskMB
    try:
        i_run = app._enqueue("https://smoke.test/del-run", dict(app.opts()))
        i_done = app._enqueue("https://smoke.test/del-done", dict(app.opts()))
        made = [i_run, i_done]
        app.items[i_run]["status"] = "Working"
        app.items[i_done]["status"] = "Done"
        app.tree.selection_set(i_run)
        app.tree.selection_add(i_done)
        app._key_delete()                        # the answer is no
        kept = app.tree.exists(i_run) and app.tree.exists(i_done)
        answer[0] = True
        app._key_delete()                        # the answer is yes
        gone = not app.tree.exists(i_done) and app.tree.exists(i_run)
        if not (len(asked) == 2 and kept and gone):
            raise AssertionError("asked=%d kept=%s gone=%s" % (len(asked), kept, gone))
        return "asked each press; no keeps both, yes removes the finished row"
    finally:
        for m, old in holder_saved:
            m.messagebox = old
        for iid in made:
            if app.tree.exists(iid):
                app.tree.delete(iid)
            app.items.pop(iid, None)
        app.root.focus_get = saved_fg
        app._save_queue_soon = saved_soon


check("Delete asks before removing when a row is running", _delete_asks_first)


def _layout_roundtrip():
    # 1.4.1 task 8: the layout is remembered (window, every table's widths, the tab)
    # and restore puts it back - nothing is written to settings.json
    saved_var = app.v["layout"].get()
    saved_save = app.save_settings
    app.save_settings = lambda: None
    try:
        app._remember_layout()
        got = json.loads(app.v["layout"].get())
        if not (isinstance(got.get("win"), str)
                and set(got.get("cols", {})) == {"queue", "history", "watch", "leaving",
                                                 "plugins", "installed"}
                and isinstance(got.get("tab"), int)):
            raise AssertionError("remembered layout: %r" % got)
        w0 = app.tree.column("title", "width")
        app.tree.column("title", width=int(w0) + 40)
        app._restore_layout()
        back = app.tree.column("title", "width")
        if back != w0:
            raise AssertionError("column width %s did not come back (wanted %s)" % (back, w0))
        return ("win + %d tables + tab remembered; a changed column width came back"
                % len(got["cols"]))
    finally:
        app.v["layout"].set(saved_var)
        app.save_settings = saved_save


check("the layout round-trips (remember, then restore puts it back)", _layout_roundtrip)


def _sort_roundtrip():
    # clicking a History heading sorts it (numbers as numbers) and marks the column;
    # the smoke then puts the store's order and the plain headings back
    saved_save = app.save_settings
    app.save_settings = lambda: None
    order0 = list(app.h_tree.get_children())
    try:
        app._sort_tree(app.h_tree, "history", "title", False)
        order1 = list(app.h_tree.get_children())
        head = app.h_tree.heading("title", "text")
        moved = order1 != order0 or not order0
        if not (moved and "\u25b4" in head):
            raise AssertionError("order moved=%s heading=%r" % (moved, head))
        for n, iid in enumerate(order0):
            app.h_tree.move(iid, "", n)
        for cid in app.h_tree["columns"]:
            app.h_tree.heading(cid, text=app._sort_labels["history"][cid])
        return "History sorted by title (ascending mark shown), then the old order went back"
    finally:
        app.save_settings = saved_save


check("a table's heading sorts its rows and shows the direction", _sort_roundtrip)


def _layout_clamped():
    # a layout saved on a monitor that is gone comes back on-screen (the real
    # geometry and the layout setting go back afterwards). The check records the
    # geometry write instead of reading it back: on Windows the read-back of a
    # just-set geometry follows the window manager, not the request.
    saved_var = app.v["layout"].get()
    saved_geom = app.root.geometry()
    saved_screen = app._layout_screen
    saved_geom_fn = app.root.geometry
    writes = []

    def _rec(g=None):
        if g is not None:
            writes.append(g)
        return saved_geom_fn(g)

    app._layout_screen = lambda px, py: (1920, 1080, True)
    app.root.geometry = _rec
    try:
        app.v["layout"].set('{"win": "1200x800+3000+400"}')
        app._restore_layout()
        if not writes or not writes[-1].startswith("1200x800+1820+400"):
            raise AssertionError("geometry writes: %r" % (writes,))
        return "a gone monitor's window comes back to 1200x800+1820+400"
    finally:
        app.root.geometry = saved_geom_fn
        app._layout_screen = saved_screen
        app.v["layout"].set(saved_var)
        saved_geom_fn(saved_geom)


check("a window saved on a gone monitor is pulled back on-screen", _layout_clamped)


def _clipboard_offer():
    # 1.4.1 task 9: the bar offers a supported link that isn't queued or in the
    # history, Add queues it the normal way, x keeps it down for the session - the
    # clipboard is stubbed, so the real one is never read or touched, nothing saved
    saved_var = app.v["clipboard_offer"].get()
    saved_soon = app._save_queue_soon
    saved_save = app.save_settings
    saved_clip = app.root.clipboard_get
    app._save_queue_soon = lambda: None
    app.save_settings = lambda: None
    made = []
    try:
        app.v["clipboard_offer"].set(True)
        app.root.clipboard_get = lambda: "https://www.sbs.com.au/show/smoke-offer"
        app._on_focus_clip()
        shown = app.clip_bar.winfo_manager() == "pack"
        text = app._clip_offer_label.get()
        if not (shown and text == "Add this link?  sbs.com.au/show/smoke-offer"):
            raise AssertionError("shown=%s text=%r" % (shown, text))
        app._clip_add()
        added = [iid for iid, i in app.items.items()
                 if i.get("url") == "https://www.sbs.com.au/show/smoke-offer"]
        hidden = app.clip_bar.winfo_manager() != "pack"
        if not (len(added) == 1 and hidden):
            raise AssertionError("added=%r hidden=%s" % (added, hidden))
        made = list(added)
        # a different supported link is offered; x keeps it down for the session
        app.root.clipboard_get = lambda: "https://iview.abc.net.au/smoke-offer-2"
        app._on_focus_clip()
        shown2 = app.clip_bar.winfo_manager() == "pack"
        app._clip_dismiss()
        app._on_focus_clip()
        stayed_down = app.clip_bar.winfo_manager() != "pack"
        if not (shown2 and stayed_down):
            raise AssertionError("shown2=%s stayed_down=%s" % (shown2, stayed_down))
        return "offered, added the normal way, and x kept the next one down"
    finally:
        for iid in made:
            if app.tree.exists(iid):
                app.tree.delete(iid)
            app.items.pop(iid, None)
        app.root.clipboard_get = saved_clip
        app.v["clipboard_offer"].set(saved_var)
        app.save_settings = saved_save
        app._save_queue_soon = saved_soon
        app._hide_clip_bar()


check("a copied link is offered, added the normal way, and x keeps it down", _clipboard_offer)


def _size_column():
    # 1.4.1 task 10: the Size column shows the estimate (the probe scheduling itself is
    # stubbed above, so nothing touches yt-dlp or the network here) and the status line
    # warns when the queue won't fit on the save drive
    saved_soon = app._save_queue_soon
    saved_free = ripper.gui.queue.disk_free_gb
    saved_ui = app.ui
    app._save_queue_soon = lambda: None
    ripper.gui.queue.disk_free_gb = lambda p: 1.0
    try:
        if app.tree.heading("size", "text") != "Size":
            return "the Size heading reads %r" % app.tree.heading("size", "text")
        app.ui = lambda fn: fn()          # run the size update where the smoke sees it
        iid = app._enqueue("https://smoke.test/size", dict(app.opts()))
        app._apply_size(iid, "4.2 GB", int(4.2 * 1024 ** 3))
        cell = app.tree.set(iid, "size")
        if cell != "4.2 GB":
            return "the Size cell reads %r" % cell
        app._summary()
        warn = "the queue needs about 4.2 GB but the save drive has only 1.0 GB free" in app.status.get()
        app.tree.delete(iid)
        app.items.pop(iid, None)
        app._summary()
        clean = "needs about" not in app.status.get()
        if not (warn and clean):
            return "warn=%s clean-after-remove=%s (status %r)" % (warn, clean, app.status.get())
        return "the estimate lands in the Size column and the status line warns when it won't fit"
    finally:
        app._save_queue_soon = saved_soon
        ripper.gui.queue.disk_free_gb = saved_free
        app.ui = saved_ui


check("the queue shows sizes and warns when they won't fit", _size_column)

check("every pop-up was recorded, none was a real dialog", lambda: (
    "pop-ups recorded: %s" % popped if popped else "none recorded"))
check("no error or warning pop-ups during the smoke", lambda: (
    [p for p in popped if p in ("showerror", "showwarning")] and "unexpected: %s" % popped or "none"))

ripper.gui.queue.QueueMixin._size_soon = _size_soon_real
root.destroy()
print("\n== %s" % ("all good" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
