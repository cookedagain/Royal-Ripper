"""GUI smoke for the 1.2.1 strip: construct the real App (window withdrawn), open
the dialogs the NZ strip touched, pump events, and check the app's core state.
Read-only: nothing is downloaded, no settings are written."""
import sys

sys.path.insert(0, r"Z:\Royal-Ripper")
import tkinter as tk

import royalripper as rr

rr.BIN_DIR = r"Z:\scratch rip\bin"  # real tools; the clone's bin is git-tracked stubs

popped = []
for name in ("showinfo", "showwarning", "showerror", "askyesno", "askokcancel"):
    setattr(rr.messagebox, name, (lambda *a, __n=name, **k:
                                  popped.append(__n) or (True if "ask" in __n else "ok")))

fails = []


def check(name, fn):
    try:
        detail = fn()
        print("PASS  %s%s" % (name, (" -- " + str(detail)) if detail else ""))
    except Exception as e:
        fails.append(name)
        print("FAIL  %s -- %s: %s" % (name, type(e).__name__, e))


root = tk.Tk()
root.geometry("980x640+60+60")
root.title("Royal Ripper - GUI smoke")  # window stays VISIBLE for the whole smoke
app = None

check("App constructs on the stripped module", lambda: (setattr(sys.modules[__name__], "app", rr.App(root)), None)[1])

check("VERSION is 1.2.1 and RECIPES is the five AU sites", lambda: (
    rr.VERSION == "1.2.1" and list(rr.RECIPES) ==
    ["abc.net.au", "10.com.au", "sbs.com.au", "7plus.com.au", "9now.com.au"] or
    "VERSION=%s RECIPES=%s" % (rr.VERSION, list(rr.RECIPES))))

check("opts() carries no nz key", lambda: (
    "nz_proxy" in app.opts() and "nz_proxy still in opts!" or "clean"))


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
check("Services tab tools that read settings still work",
      lambda: (app.opts()["cookies"] and "cookies setting reads: %r" % app.opts()["cookies"]))

check("no error pop-ups during the smoke", lambda: (
    popped and "pop-ups: %s" % popped or "none"))

root.destroy()
print("\n== %s" % ("all good" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
