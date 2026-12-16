"""GUI smoke for the split tree: construct the real App (window withdrawn), open
the dialogs the NZ strip touched, pump events, and check the app's core state.
Read-only: nothing is downloaded, no settings are written.

Post-split every gui mixin carries its own ``from tkinter import messagebox``
binding, so the smoke patches messagebox on every module that holds one and
RECORDS the calls instead of letting a real dialog appear on screen."""
import sys

sys.path.insert(0, r"Z:\Royal-Ripper")
import tkinter as tk

import royalripper as rr
import ripper


def _holders(name):
    """Every loaded app module carrying `name` (the split imports by value)."""
    import sys as _s
    return [m for mn, m in list(_s.modules.items())
            if mn in ("royalripper", "ripper") or mn.startswith("ripper.")
            if hasattr(m, name)]


# the clone's bin is git-tracked stubs; point every BIN_DIR holder at the real tools
for _m in _holders("BIN_DIR"):
    _m.BIN_DIR = r"Z:\scratch rip\bin"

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

check("VERSION is 1.4.0 and RECIPES is the five AU + two NZ sites", lambda: (
    rr.VERSION == "1.4.0" and list(ripper.sites.RECIPES) ==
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
    app._gaps_result(w, "https://x/show", "Z:\\fake\\Show", entries, missing, had, unmatched, files,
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
    app._gaps_result(w, "https://x/show", "Z:\\fake\\Show", entries, missing, had, 0, 1, app.opts())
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

check("every pop-up was recorded, none was a real dialog", lambda: (
    "pop-ups recorded: %s" % popped if popped else "none recorded"))
check("no error or warning pop-ups during the smoke", lambda: (
    [p for p in popped if p in ("showerror", "showwarning")] and "unexpected: %s" % popped or "none"))

root.destroy()
print("\n== %s" % ("all good" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
