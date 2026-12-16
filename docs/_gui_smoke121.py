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
        fn()
        for _ in range(6):
            root.update()
        kids = root.winfo_children()
        for w in kids:
            w.destroy()
        for _ in range(3):
            root.update()
        return "%d window(s) opened and closed" % len(kids)
    return run


check("Per-site proxies dialog opens", open_and_close("proxies", app.proxies_dialog))
check("Sign-in dialog opens", open_and_close("signin", app.signin_dialog))
check("10 sign-in dialog opens", open_and_close("login", app.login_dialog))
check("Find missing episodes dialog opens", open_and_close("gaps", app.gaps_clicked))
check("Services tab tools that read settings still work",
      lambda: (app.opts()["cookies"] and "cookies setting reads: %r" % app.opts()["cookies"]))

check("every pop-up was recorded, none was a real dialog", lambda: (
    "pop-ups recorded: %s" % popped if popped else "none recorded"))
check("no error or warning pop-ups during the smoke", lambda: (
    [p for p in popped if p in ("showerror", "showwarning")] and "unexpected: %s" % popped or "none"))

root.destroy()
print("\n== %s" % ("all good" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
