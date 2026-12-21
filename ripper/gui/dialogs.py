"""The dialogs: settings, proxies, sign-ins, engines, status, checkup, live."""
import os
import re
import subprocess
import time
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog




import shutil
import ripper
from ripper.checkup import app_checkup, checkup_report_text, make_problem_report
from ripper.jobs import STATUS_TARGETS, VIDEO_EXTS, detect_hardware, media_duration, notify, recommend_encoder, record_live, site_status, sub_info, subtitle_problems
from ripper.net import set_proxies, url_host
from ripper.nz import nz_connection_test, set_nz_proxy, tvnz_signin_expires_text
from ripper.paths import APP_NAME, BASE_DIR, ENC_AUDIO, ENC_CODECS, ENC_QUALITY, ENC_RESIZE, ENC_SPEED, ENGINE_DIR, GPU_VENDORS, IS_WIN, NO_WINDOW, SHOW_SEASON, SIGNIN_HINT, VERSION, nice_name
from ripper.sites import BROWSER_LABEL, RECIPES, SIGNIN_BROWSER_CHOICES, SIGNIN_SITES, check_ten_login, chromium_exe, firefox_exe, forget_login, login_site, save_login, saved_login_usable, signin_order, signin_state
from ripper.tools import EXTRA_TOOLS, auto_assign_engines, kill_tree, load_engines, make_executable, open_path, open_url, save_engines, sleep_label, suggest_site, tool_path, tool_version
class DialogsMixin:
    def selftest_dialog(self):
        win = tk.Toplevel(self.root)
        win.title("Test all channels")
        self._fit_geometry(win, 980, 300)
        ttk.Label(win, text="Signs in, finds a current episode on each channel and checks what quality it would "
                            "download at (nothing is downloaded).").pack(anchor="w", padx=10, pady=(10, 4))
        tv = ttk.Treeview(win, columns=("chan", "signin", "episode", "quality", "result"), show="headings", height=6)
        for cid, text, w in (("chan", "Channel", 100), ("signin", "Signed in", 150), ("episode", "Test episode", 300),
                             ("quality", "Best quality", 160), ("result", "Result", 260)):
            tv.heading(cid, text=text)
            tv.column(cid, width=w, anchor="w", stretch=cid in ("episode", "result"))
        tv.pack(fill="both", expand=True, padx=10, pady=4)
        results = {}

        def run():
            for chan, _, _ in self.SELFTEST:
                try:
                    tv.delete(chan)
                except tk.TclError:
                    pass
                tv.insert("", "end", iid=chan, values=(chan, "", "", "", "testing ..."))
            for chan, domain, query in self.SELFTEST:
                def work(chan=chan, domain=domain, query=query):
                    res = self.channel_test(chan, domain, query)
                    results[chan] = res
                    self.log("Channel test - %s: %s | %s | %s | %s" % (chan, res["signin"], res["episode"],
                                                                       res["quality"], res["result"]))

                    def show():
                        try:
                            tv.item(chan, values=(chan, res["signin"], res["episode"], res["quality"], res["result"]))
                        except tk.TclError:
                            pass
                    self.ui(show)
                self.bg(work)

        def copy():
            text = "\n".join("%s: %s | %s | %s | %s" % (c, r["signin"], r["episode"], r["quality"], r["result"])
                             for c, r in results.items())
            self.root.clipboard_clear()
            self.root.clipboard_append("Royal Ripper v%s channel test\n%s" % (VERSION, text))
        b = ttk.Frame(win)
        b.pack(fill="x", padx=10, pady=(4, 10))
        ttk.Button(b, text="Run again", command=run).pack(side="left")
        ttk.Button(b, text="Copy results", command=copy).pack(side="left", padx=6)
        ttk.Button(b, text="Close", command=win.destroy).pack(side="right")
        run()

    # ---- first-run wizard (1.4.1 task 13)
    def first_run_wizard(self):
        """The 3-step first-time setup: 1) where downloads go and how files are named,
        2) a word about signing in with Firefox plus a sign-in check, 3) testing the
        channels now (or Skip setup). main() opens it only on a first start with no
        settings.json; Tools > Run setup again reopens it any time. Closing it any way
        saves settings.json, so it is shown once."""
        if getattr(self, "wizard_win", None) is not None:
            try:
                self.wizard_win.deiconify()
                self.wizard_win.lift()
                return
            except tk.TclError:
                self.wizard_win = None
        win = tk.Toplevel(self.root)
        self.wizard_win = win
        win.title("Set up %s" % APP_NAME)
        win.transient(self.root)
        self._fit_geometry(win, 640, 430)
        win.protocol("WM_DELETE_WINDOW", lambda: self._wizard_close("closed"))
        self._wizard_body = ttk.Frame(win)
        self._wizard_body.pack(fill="both", expand=True, padx=16, pady=(14, 6))
        bar = ttk.Frame(win)
        bar.pack(fill="x", padx=16, pady=(4, 12))
        ttk.Button(bar, text="Skip setup", command=lambda: self._wizard_close("skipped")).pack(side="left")
        self._wizard_nav = ttk.Frame(bar)
        self._wizard_nav.pack(side="right")
        self._wizard_show(0)

    def _wizard_show(self, step):
        """Put screen |step| (0, 1 or 2) in the wizard and wire its buttons."""
        body, nav = getattr(self, "_wizard_body", None), getattr(self, "_wizard_nav", None)
        if body is None or nav is None:
            return
        for child in body.winfo_children():
            child.destroy()
        for child in nav.winfo_children():
            child.destroy()
        self._wizard_step = step
        if step == 0:
            self._wizard_screen_save(body)
            ttk.Button(nav, text="Next >", command=self._wizard_next).pack(side="right")
        elif step == 1:
            self._wizard_screen_signin(body)
            ttk.Button(nav, text="Next >", command=self._wizard_next).pack(side="right")
            ttk.Button(nav, text="< Back", command=lambda: self._wizard_show(0)).pack(side="right", padx=6)
        else:
            self._wizard_screen_test(body)
            ttk.Button(nav, text="Test channels now",
                       command=lambda: self._wizard_close("test")).pack(side="right")
            ttk.Button(nav, text="Done", command=lambda: self._wizard_close("done")).pack(side="right", padx=6)
            ttk.Button(nav, text="< Back", command=lambda: self._wizard_show(1)).pack(side="right")

    def _wizard_next(self):
        step = getattr(self, "_wizard_step", 0)
        if step == 0:
            self.save_settings()  # keep the folder / file naming choices now that they're made
            self._wizard_show(1)
        else:
            self._wizard_show(min(step + 1, 2))

    def _wizard_close(self, how="done"):
        """Close the wizard (Skip setup, Done, the window's X, or Test channels now):
        always saves settings.json - that's what makes it a once-only first start - and
        'test' then opens the channel test window."""
        try:
            self.save_settings()
        except Exception:
            pass
        win = getattr(self, "wizard_win", None)
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        self.wizard_win = None
        for k in ("_wizard_body", "_wizard_nav", "_wizard_step"):
            self.__dict__.pop(k, None)
        if how == "test":
            self.log("Setup: settings saved - testing the channels now.")
            self.selftest_dialog()
        elif how == "skipped":
            self.log("Setup skipped - the settings are saved; Tools > Run setup again reopens it.")
        elif how == "closed":
            self.log("Setup closed - Tools > Run setup again reopens it.")
        else:
            self.log("Setup finished - settings saved.")

    def _wizard_screen_save(self, body):
        """Screen 1: where downloads are saved and how files are named."""
        ttk.Label(body, text="Step 1 of 3 - where your downloads go", font=("", 12, "bold")).pack(anchor="w")
        ttk.Label(body, wraplength=580, justify="left", text=(
            "Videos and audio are saved in this folder. You can change it any time on the "
            "Downloads tab.")).pack(anchor="w", pady=(8, 4))
        r = ttk.Frame(body)
        r.pack(fill="x", pady=4)
        ttk.Entry(r, textvariable=self.v["outdir"], width=54).pack(side="left", fill="x", expand=True)

        def browse():
            d = filedialog.askdirectory(parent=self.wizard_win,
                                        initialdir=self.v["outdir"].get() or BASE_DIR)
            if d:
                self.v["outdir"].set(os.path.normpath(d))
        ttk.Button(r, text="Browse ...", command=browse).pack(side="left", padx=(6, 0))
        ttk.Label(body, text="File naming", font=("", 10, "bold")).pack(anchor="w", pady=(14, 2))
        ttk.Radiobutton(body, text="Simple names", value="Title",
                        variable=self.v["template"]).pack(anchor="w")
        ttk.Label(body, foreground="#888", wraplength=580, justify="left", text=(
            "files go straight into the save folder, named by the episode: "
            "Show S01E01 - Title [id].mp4")).pack(anchor="w", padx=(24, 0))
        ttk.Radiobutton(body, text="Show / Season folders", value=SHOW_SEASON,
                        variable=self.v["template"]).pack(anchor="w", pady=(8, 0))
        ttk.Label(body, foreground="#888", wraplength=580, justify="left", text=(
            "each show gets its own folder with a Season 01 folder inside: "
            "Show\\Season 01\\Show - S01E01 - Title.mp4")).pack(anchor="w", padx=(24, 0))

    def _wizard_screen_signin(self, body):
        """Screen 2: what signing in needs (Firefox) and the sign-in check button."""
        ttk.Label(body, text="Step 2 of 3 - signing in to the sites", font=("", 12, "bold")).pack(anchor="w")
        ttk.Label(body, wraplength=580, justify="left", text=SIGNIN_HINT).pack(anchor="w", pady=(8, 4))
        ttk.Label(body, wraplength=580, justify="left", text=(
            "Royal Ripper never sees your password. TVNZ+ signs you in with a code it emails you, "
            "and 10 needs your email and password instead.")).pack(anchor="w", pady=(0, 4))
        ttk.Label(body, wraplength=580, justify="left", foreground="#888", text=(
            "Signing in is optional: the services that work without an account carry on as they are. "
            "You can sign in now, or any time later from Tools > Sign in to a site ...")).pack(
                anchor="w", pady=(4, 10))
        ttk.Button(body, text="Check my sign-ins", command=self.signin_status_dialog).pack(anchor="w")

    def _wizard_screen_test(self, body):
        """Screen 3: test the channels now (opens the channel test), or Done / Skip."""
        ttk.Label(body, text="Step 3 of 3 - test the channels", font=("", 12, "bold")).pack(anchor="w")
        ttk.Label(body, wraplength=580, justify="left", text=(
            "Testing the channels signs in, finds a current episode on each service and checks what "
            "quality it would download at - nothing is downloaded. It needs the internet and can take "
            "a minute or two.")).pack(anchor="w", pady=(8, 4))
        ttk.Label(body, wraplength=580, justify="left", foreground="#888", text=(
            "You can also do this any time from Tools > Test all channels ...")).pack(anchor="w", pady=(4, 0))

    # ---- site status: the servers' side of the story
    def status_dialog(self):
        """Whether each service's servers are answering right now - one small request
        each, the same kinds the weather-aware retries use, so a bad night is visible
        before any download is spent on it."""
        win = tk.Toplevel(self.root)
        win.title("Site status")
        self._fit_geometry(win, 780, 300)
        ttk.Label(win, text="Whether each service's servers are answering right now (one small request "
                            "each - nothing is downloaded). TVNZ+ also asks your NZ connection where one "
                            "is set.").pack(anchor="w", padx=10, pady=(10, 4))
        tv = ttk.Treeview(win, columns=("site", "verdict", "detail", "checked"), show="headings", height=7)
        for cid, text, w in (("site", "Service", 120), ("verdict", "Verdict", 125),
                             ("detail", "Detail", 340), ("checked", "Checked", 100)):
            tv.heading(cid, text=text)
            tv.column(cid, width=w, anchor="w", stretch=cid == "detail")
        tv.pack(fill="both", expand=True, padx=10, pady=4)

        def fill(name, verdict, detail):
            try:
                tv.item(name, values=(name, verdict, detail, time.strftime("%H:%M:%S")))
            except tk.TclError:  # the window was closed while the probe ran
                pass

        def run(only=None):
            for site in STATUS_TARGETS:
                name = site[0]
                if only and name != only:
                    continue
                try:
                    tv.delete(name)
                except tk.TclError:
                    pass
                tv.insert("", "end", iid=name, values=(name, "", "", "checking ..."))

                def work(site=site):
                    verdict, detail = site_status(site)
                    self.log("Site status - %s: %s (%s)" % (site[0], verdict, detail))
                    self.ui(lambda n=site[0], v=verdict, d=detail: fill(n, v, d))
                self.bg(work)

        def check_selected():
            for i in tv.selection():
                run(only=tv.item(i, "values")[0])
        b = ttk.Frame(win)
        b.pack(fill="x", padx=10, pady=(4, 10))
        ttk.Button(b, text="Check all", command=run).pack(side="left")
        ttk.Button(b, text="Check selected", command=check_selected).pack(side="left", padx=6)
        ttk.Button(b, text="Close", command=win.destroy).pack(side="right")
        run()

    # ---- 1.0.8: subtitle check for ordinary downloads
    def _check_item_subs(self, item):
        if item.get("sub_warn") is not None or not item["opts"].get("subs"):
            return
        for f in item.get("files") or []:
            if not f.lower().endswith(VIDEO_EXTS) or not os.path.isfile(f):
                continue
            stem = os.path.splitext(f)[0]
            folder = os.path.dirname(f) or "."
            dur = None
            for side in os.listdir(folder):
                full = os.path.join(folder, side)
                if not (full.startswith(stem + ".") and side.lower().endswith(".srt")) or sub_info(full)[1]:
                    continue
                dur = dur or media_duration(f)
                for problem in subtitle_problems(full, dur):
                    item.setdefault("sub_warn", []).append(problem)
                    self.log("Subtitle check (%s): %s - the site's file may be incomplete." % (side, problem))

    # ---- 1.0.8: report for one failed item
    def report_item(self, iid):
        item = self.items.get(iid)
        if not item:
            return
        self.log("Making a report for %s ..." % item["url"])
        lines = ["%s  %s" % (self.items[i]["status"], self.items[i]["url"]) for i in self.items]

        def work():
            try:
                path = make_problem_report(lines, item=item)
            except Exception as e:
                self.ui(lambda e=e: messagebox.showerror(APP_NAME, "Couldn't make the report: %s" % e))
                return

            def done():
                self.log("Report saved: %s" % path)
                self._offer_issue(path, "Saved a report for this download in the Royal Ripper folder:\n\n%s\n\n"
                                        "It has everything Royal Ripper logged for it (passwords and your user "
                                        "name are removed)." % os.path.basename(path), item=item)
            self.ui(done)
        self.bg(work)

    # ---- 1.0.8: antivirus helper
    def antivirus_dialog(self, names=None, reason=""):
        if getattr(self, "_av_open", False):
            return
        self._av_open = True
        win = tk.Toplevel(self.root)
        win.title("Antivirus helper")
        win.transient(self.root)
        win.resizable(False, False)
        what = ", ".join(names) if names else "one of Royal Ripper's tools"
        ttk.Label(win, wraplength=500, justify="left", text=(
            "It looks like your antivirus has blocked or removed %s.\n\n"
            "Antivirus programs often flag tools like yt-dlp, ffmpeg and the custom yt-dlp builds because "
            "they're unsigned downloaders - it's a false alarm. Royal Ripper will keep working with what's left "
            "(it falls back to the normal yt-dlp), but for everything to work, tell your antivirus to trust "
            "the Royal Ripper folder:\n\n%s" % (what, BASE_DIR))).pack(anchor="w", padx=14, pady=(14, 6))
        if reason:
            ttk.Label(win, foreground="#888", wraplength=500, text="(Windows said: %s)" % reason[:160]).pack(anchor="w", padx=14)
        msg = tk.StringVar()
        b = ttk.Frame(win)
        b.pack(fill="x", padx=14, pady=8)

        def reinstall():
            jobs = [(label, getattr(ripper.tools, fn)) for label, name, fn in self.SETUP_TOOLS + EXTRA_TOOLS if not tool_path(name)]
            if not jobs:
                msg.set("Nothing is missing right now.")
                return

            def job(log):
                for label, fn in jobs:
                    try:
                        fn(log)
                    except Exception as e:
                        log("Couldn't get %s: %s" % (label, e))
            self.tool_job(job, setup_done=True)
            msg.set("Reinstalling: %s ..." % ", ".join(l for l, _ in jobs))
        ttk.Button(b, text="Reinstall missing tools", command=reinstall).pack(side="left")
        ttk.Label(win, wraplength=500, justify="left", foreground="#888", text=(
            "Windows Defender or other antivirus (Avast, AVG, Norton, McAfee, Kaspersky, ESET, Bitdefender): "
            "open it, find 'Exceptions' or 'Exclusions', add the folder above if you want, then restore "
            "anything it quarantined from the Royal Ripper folder. Royal Ripper never changes your "
            "antivirus settings by itself.")).pack(anchor="w", padx=14, pady=4)
        ttk.Label(win, textvariable=msg, foreground="#0a5", wraplength=500).pack(anchor="w", padx=14, pady=4)

        def close():
            self._av_open = False
            win.destroy()
        ttk.Button(win, text="Close", command=close).pack(anchor="e", padx=14, pady=(0, 14))
        win.protocol("WM_DELETE_WINDOW", close)

    # ---- 1.0.8: sign-in status
    def signin_status_dialog(self):
        win = tk.Toplevel(self.root)
        win.title("Sign-in status")
        win.transient(self.root)
        tv = ttk.Treeview(win, columns=("site", "state"), show="headings", height=6, selectmode="browse")
        tv.heading("site", text="Site")
        tv.heading("state", text="Signed in?")
        tv.column("site", width=140, anchor="w")
        tv.column("state", width=520, anchor="w")
        tv.pack(fill="both", expand=True, padx=10, pady=(10, 4))
        note = tk.StringVar()

        def fill():
            tv.delete(*tv.get_children())
            for name, _, domain in SIGNIN_SITES:
                tv.insert("", "end", iid=name, values=(name, "checking ..."))
            note.set("Browser cookies is set to: %s" % self.v["cookies"].get())
            pref = self.v["signin_browser"].get()  # read on the window thread, before the worker starts

            def work():
                for name, _, domain in SIGNIN_SITES:
                    if domain == "10.com.au":
                        how = ("saved on this PC" if saved_login_usable(domain) else "for this session"
                               if (self.login or self.site_logins.get(domain)) else None)
                        text = "\u2713 email + password %s" % how if how else \
                            "\u2717 not signed in - 10 needs your email + password (double-click)"
                    else:
                        browser, state = signin_state(domain, pref, self.log)
                        if state == "ready":
                            text = ("\u2713 TVNZ+ sign-in saved (tokens on this PC)" if browser == "tvnz"
                                    else "\u2713 signed in (%s)" % BROWSER_LABEL[browser])
                            if browser == "tvnz":
                                left = tvnz_signin_expires_text()
                                if left:
                                    text += " - runs out in %s" % left
                        elif name == "9Now" and state in ("visited", "no", "noprofile"):
                            text = "\u2713 downloads work without signing in"
                        elif state == "close_firefox":
                            text = "! signed in, but close Firefox so it can be read"
                        elif state == "visited":
                            text = ("\u2717 missing 7plus's login cookie - sign out and in again "
                                    "(max 504p until then)" if domain == "7plus.com.au"
                                    else "\u2717 not signed in (a browser has visited)")
                        elif state == "noprofile":
                            text = "\u2717 no Firefox, Edge or Chrome found"
                        else:
                            text = "\u2717 not signed in"
                        self.ui(lambda n=name, t=text: tv.item(n, values=(n, t)) if tv.exists(n) else None)
            self.bg(work)
        tv.bind("<Double-1>", lambda e: self.signin_dialog(preset=tv.identify_row(e.y) or None))
        ttk.Label(win, textvariable=note, foreground="#888").pack(anchor="w", padx=10)
        b = ttk.Frame(win)
        b.pack(fill="x", padx=10, pady=(4, 10))
        ttk.Button(b, text="Sign in to a site ...", command=self.signin_dialog).pack(side="left")
        ttk.Button(b, text="Check again", command=fill).pack(side="left", padx=6)
        ttk.Label(b, foreground="#888", text="Double-click a site to sign in").pack(side="left", padx=6)
        ttk.Button(b, text="Close", command=win.destroy).pack(side="right")
        fill()

    def checkup_dialog(self):
        """Tools > App checkup ...: the mechanic's report on the machine - the tools,
        the sign-ins, the sites, the NZ connection, the drive, the settings file,
        the update state. It only looks; 'Check the installation' is the one that mends."""
        win = tk.Toplevel(self.root)
        win.title("App checkup")
        win.transient(self.root)
        tv = ttk.Treeview(win, columns=("verdict", "words"), show="headings", height=12, selectmode="browse")
        tv.heading("verdict", text="Verdict")
        tv.heading("words", text="What it found")
        tv.column("verdict", width=70, anchor="center")
        tv.column("words", width=650, anchor="w", stretch=True)
        tv.pack(fill="both", expand=True, padx=10, pady=(10, 4))
        status = tk.StringVar(value="Looking the machine over - nothing is changed ...")
        ttk.Label(win, textvariable=status, foreground="#888").pack(anchor="w", padx=10)
        lines = []

        def done(rows):
            try:
                tv.delete(*tv.get_children())
                lines[:] = rows
                for verdict, title, words in rows:
                    tv.insert("", "end", values=(verdict, "%s: %s" % (title, words)))
                n = lambda v: sum(1 for r in rows if r[0] == v)
                status.set("%d checks - nothing was changed." % len(rows))
                self.log("App checkup: %d OK, %d NOTE, %d FIX." % (n("OK"), n("NOTE"), n("FIX")))
            except tk.TclError:  # the window was closed while it looked
                pass

        def work():
            rows = app_checkup()
            self.ui(lambda: done(rows))
        self.bg(work)

        def copy():
            self.root.clipboard_clear()
            self.root.clipboard_append(checkup_report_text(lines))
            self.log("The checkup report is on the clipboard (scrubbed: no emails, tokens or your user name).")

        b = ttk.Frame(win)
        b.pack(fill="x", padx=10, pady=(4, 10))
        ttk.Button(b, text="Copy report", command=copy).pack(side="left")
        ttk.Label(b, foreground="#888", text="It only looks - 'Check the installation' is the one that mends."
                  ).pack(side="left", padx=8)
        ttk.Button(b, text="Close", command=win.destroy).pack(side="right")

    # ---- 1.0.8: export / import
    def live_dialog(self):
        win = tk.Toplevel(self.root)
        win.title("Record live TV")
        win.transient(self.root)
        win.resizable(False, False)
        pad = {"padx": 12, "pady": 4}
        ttk.Label(win, wraplength=480, justify="left", text=(
            "Paste a channel's live page or a stream address (.m3u8). Royal Ripper finds the stream with yt-dlp, "
            "and falls back to Streamlink if yt-dlp can't. Protected channels can't be recorded."
            ).replace("Royal Ripper", APP_NAME)).pack(anchor="w", padx=12, pady=(12, 6))
        url = tk.StringVar()
        r = ttk.Frame(win); r.pack(fill="x", **pad)
        ttk.Label(r, text="Live page / stream").pack(side="left")
        ttk.Entry(r, textvariable=url, width=50).pack(side="left", padx=6, fill="x", expand=True)
        mins = tk.StringVar(value="60")
        name = tk.StringVar(value="Live %s" % time.strftime("%Y-%m-%d %H%M"))
        r = ttk.Frame(win); r.pack(fill="x", **pad)
        ttk.Label(r, text="Record for").pack(side="left")
        ttk.Entry(r, textvariable=mins, width=6).pack(side="left", padx=4)
        ttk.Label(r, text="minutes").pack(side="left")
        when = tk.StringVar(value="now")
        at = tk.StringVar(value=time.strftime("%H:%M", time.localtime(time.time() + 3600)))
        r = ttk.Frame(win); r.pack(fill="x", **pad)
        ttk.Radiobutton(r, text="Start now", value="now", variable=when).pack(side="left")
        ttk.Radiobutton(r, text="Start at", value="at", variable=when).pack(side="left", padx=(12, 4))
        ttk.Entry(r, textvariable=at, width=6).pack(side="left")
        ttk.Label(r, text="(24-hour time, today or tomorrow)").pack(side="left", padx=4)
        r = ttk.Frame(win); r.pack(fill="x", **pad)
        ttk.Label(r, text="Save as").pack(side="left")
        ttk.Entry(r, textvariable=name, width=40).pack(side="left", padx=6)
        ttk.Label(win, foreground="#888", text="Saved in the Live folder inside your save folder. "
                                               "Keep this app open until it's done.").pack(anchor="w", **pad)

        def go():
            u = url.get().strip()
            if not u:
                return messagebox.showwarning(APP_NAME, "Paste the live page or stream address first.", parent=win)
            if not u.lower().startswith(("http://", "https://")):
                u = "https://" + u
            try:
                seconds = int(float(mins.get()) * 60)
                assert 60 <= seconds <= 24 * 3600
            except (ValueError, AssertionError):
                return messagebox.showwarning(APP_NAME, "Minutes should be between 1 and 1440.", parent=win)
            start = time.time()
            if when.get() == "at":
                m = re.match(r"^\s*(\d{1,2})[:.](\d{2})\s*$", at.get())
                if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
                    return messagebox.showwarning(APP_NAME, "Start time should look like 20:30.", parent=win)
                lt = time.localtime()
                start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, int(m.group(1)), int(m.group(2)), 0, 0, 0, -1))
                if start < time.time() - 60:
                    start += 24 * 3600
            self.schedule_live(u, seconds, start, name.get().strip() or "Live recording")
            win.destroy()
        b = ttk.Frame(win); b.pack(fill="x", padx=12, pady=(6, 12))
        ttk.Button(b, text="Record", command=go).pack(side="right")
        ttk.Button(b, text="Cancel", command=win.destroy).pack(side="right", padx=6)

    def schedule_live(self, url, seconds, start, name):
        o = self.opts()
        status = "Starting" if start <= time.time() + 1 else "Scheduled " + time.strftime("%a %H:%M", time.localtime(start))
        iid = self.tree.insert("", "end", values=(url, "Live %d min" % (seconds // 60), status, "", "", ""))
        self.items[iid] = {"url": url, "opts": o, "status": "Scheduled",
                           "live": {"seconds": seconds, "start": start, "name": name}}
        self.log("Live recording %s: %s for %d min - %s" % ("starting" if status == "Starting" else "scheduled",
                                                            url, seconds // 60, status))
        self.root.after(int(max(0, start - time.time()) * 1000), lambda: self._start_live(iid))
        self._summary()

    def _start_live(self, iid):
        item = self.items.get(iid)
        if not item or item["status"] in ("Recording", "Stopped") or iid in self.live_stop:
            return
        item["status"] = "Recording"
        live, o = item["live"], item["opts"]
        out = os.path.join(o["outdir"], "Live", (nice_name(live["name"]) or "Live recording") + ".mkv")
        n = 2
        while os.path.exists(out):
            out = os.path.join(o["outdir"], "Live", "%s (%d).mkv" % (nice_name(live["name"]) or "Live recording", n))
            n += 1

        def progress(pct):
            done = int(pct * live["seconds"] / 100 / 60)
            self.q.put(("item", iid, {"status": "Recording %d/%d min" % (done, live["seconds"] // 60),
                                      "pct": "%.0f%%" % pct}))

        def set_proc(p):
            self.live_procs[iid] = p
            if iid in self.live_stop:
                kill_tree(p)

        def work():
            self.q.put(("item", iid, {"status": "Finding the stream"}))
            try:
                final = record_live(item["url"], live["seconds"], out, o, progress, set_proc, self.log,
                                    stopped=lambda: iid in self.live_stop)
                stopped = iid in self.live_stop
                item["status"], item["files"] = ("Stopped" if stopped else "Done"), [final]
                shown = "Stopped (kept what was recorded)" if stopped else "Done \u2713"
                self.log("Recording saved: %s" % final)
                item["infos"] = [{"filepath": final, "title": live["name"], "webpage_url": item["url"],
                                  "upload_date": time.strftime("%Y%m%d")}]
                self._write_sidecars(item)
                self.ui(lambda: self._finished_file(iid, item, live["name"]))
                if not stopped and o.get("notify", True):
                    notify(APP_NAME, "Recording finished: %s" % live["name"], o.get("sound", True))
            except Exception as e:
                item["status"] = "Stopped" if iid in self.live_stop else "Failed"
                shown = "Stopped" if item["status"] == "Stopped" else "Recording failed - " + str(e)[:80]
                self.log("Live recording failed: %s" % e)
            self.live_procs.pop(iid, None)
            self.q.put(("item", iid, {"status": shown, **({"pct": "100%"} if item["status"] == "Done" else {})}))
        self.bg(work)

    def stop_live(self, iid):
        self.live_stop.add(iid)
        p = self.live_procs.get(iid)
        if p:
            kill_tree(p)
        item = self.items.get(iid)
        if item and item["status"] == "Scheduled":
            item["status"] = "Stopped"
            self.tree.set(iid, "status", "Cancelled")

    # ---- after a file is saved
    def settings_dialog(self):
        """Tools > Settings: the things that aren't on the main screen."""
        if self.settings_win is not None:
            try:
                self.settings_win.deiconify()
                self.settings_win.lift()
                return
            except tk.TclError:
                self.settings_win = None
        win = tk.Toplevel(self.root)
        self.settings_win = win
        win.title("Settings")
        win.transient(self.root)
        nb = ttk.Notebook(win)
        nb.pack(fill="both", expand=True, padx=10, pady=(10, 4))
        pad = {"padx": 10, "pady": 4}

        def row(parent):
            f = ttk.Frame(parent)
            f.pack(fill="x", **pad)
            return f

        # General
        g = ttk.Frame(nb)
        nb.add(g, text="  General  ")
        ttk.Checkbutton(g, text="Dark mode", variable=self.v["dark"], command=self.apply_theme).pack(anchor="w", **pad)
        ttk.Checkbutton(g, text="Pop up a notification when the queue finishes or a recording ends",
                        variable=self.v["notify"]).pack(anchor="w", padx=10, pady=1)
        ttk.Checkbutton(g, text="Play a sound with it", variable=self.v["sound"]).pack(anchor="w", padx=30, pady=1)
        r = row(g)
        ttk.Label(r, text="Pause the queue when the save drive has less than").pack(side="left")
        ttk.Entry(r, textvariable=self.v["min_free_gb"], width=5).pack(side="left", padx=4)
        ttk.Label(r, text="GB free  (0 = never)").pack(side="left")
        r = row(g)
        ttk.Label(r, text="Count an episode as leaving soon when the site drops it within").pack(side="left")
        ttk.Entry(r, textvariable=self.v["expiring_days"], width=4).pack(side="left", padx=4)
        ttk.Label(r, text="days (0 = never)").pack(side="left")
        ttk.Checkbutton(g, text="Check the watch list for new episodes once a day",
                        variable=self.v["watch_daily"]).pack(anchor="w", **pad)
        ttk.Checkbutton(g, text="Check GitHub for a new %s version once a day" % APP_NAME,
                        variable=self.v["app_updates"]).pack(anchor="w", **pad)
        ttk.Checkbutton(g, text="Get beta updates", variable=self.v["beta_updates"]).pack(anchor="w", **pad)
        ttk.Label(g, foreground="#888", wraplength=560, justify="left", text=(
            "Try new features early. Betas may have bugs - you can switch this off any time "
            "and you'll go back to the normal releases at the next stable release.")).pack(anchor="w", **pad)
        ttk.Checkbutton(g, text="Use Windows certificate checks (for antivirus HTTPS scanning / filtered networks)",
                        variable=self.v["syscerts"], command=self._syscerts_changed).pack(anchor="w", **pad)
        ttk.Checkbutton(g, text="Work around blocked DNS (ask a public DNS service when the normal lookup fails)",
                        variable=self.v["doh_fallback"], command=self._doh_changed).pack(anchor="w", **pad)
        ttk.Checkbutton(g, text="On 10, a pasted episode link queues its whole season (not just that episode)",
                        variable=self.v["ten_season"]).pack(anchor="w", **pad)
        ttk.Checkbutton(g, text="Offer links I've copied",
                        variable=self.v["clipboard_offer"]).pack(anchor="w", **pad)
        ttk.Checkbutton(g, text="Estimate download sizes",
                        variable=self.v["size_estimates"]).pack(anchor="w", **pad)
        ttk.Label(g, foreground="#888", wraplength=560, justify="left", text=(
            "After a link is queued, quietly ask the site what the chosen format would "
            "weigh - a small lookup, nothing is downloaded - and show it in the queue's "
            "Size column. Turn off for a slow connection or a touchy account: the column "
            "just stays blank.")).pack(anchor="w", **pad)
        ttk.Label(g, foreground="#888", wraplength=560, justify="left", text=(
            "When this window comes to the front and the clipboard holds a link from one of the "
            "supported services that isn't queued or downloaded yet, a slim bar offers to add it. "
            "Nothing is added unless you click Add, and the clipboard is only read - never logged "
            "or saved.")).pack(anchor="w", **pad)
        r = row(g)
        ttk.Label(r, text="Sign-in browser").pack(side="left")
        ttk.Combobox(r, textvariable=self.v["signin_browser"], state="readonly", width=21,
                     values=list(SIGNIN_BROWSER_CHOICES)).pack(side="left", padx=4)
        ttk.Label(r, foreground="#888", wraplength=430, justify="left",
                  text=("which browser 'Sign in to a site' opens and checks first, and which "
                        "sign-in downloads pick up (Firefox, Edge or Chrome)")).pack(side="left")
        ttk.Checkbutton(g, text="Retry a failed download once, about 10 minutes later",
                        variable=self.v["autoretry"]).pack(anchor="w", **pad)
        ttk.Checkbutton(g, text="Before a retry, wait until the site looks calm (weather-aware retries)",
                        variable=self.v["weatherretry"]).pack(anchor="w", **pad)
        ttk.Label(g, foreground="#888", wraplength=560, justify="left", text=(
            "the row says 'Waiting for the site to settle' while it checks - a licence "
            "server's rough patch or a CDN refusing in bursts usually passes by itself, "
            "and a retry fired into it just fails again")).pack(anchor="w", **pad)
        r = row(g)
        ttk.Label(r, text="When the queue is done:").pack(side="left")
        # 1.4.1 task 12: SetSuspendState hibernates when hibernation is on - the chooser
        # says Hibernate then, while the setting itself stays the stored word "Sleep"
        sleep_word = sleep_label()
        doing = {"Hibernate": "hibernate", "Sleep": "sleep"}.get(
            sleep_word, "sleep (or hibernate, if this PC uses it)")
        wd = tk.StringVar(value=sleep_word if self.v["when_done"].get() == "Sleep"
                          else self.v["when_done"].get())
        cb = ttk.Combobox(r, textvariable=wd, state="readonly", width=max(11, len(sleep_word) + 1),
                          values=["Nothing", sleep_word, "Shut down"])
        cb.pack(side="left", padx=4)
        cb.bind("<<ComboboxSelected>>", lambda ev: self.v["when_done"].set(
            "Sleep" if wd.get() == sleep_word else wd.get()))
        ttk.Label(r, foreground="#888", wraplength=430, justify="left",
                  text=("%s or shut the PC down once everything finished. A 60-second "
                        "countdown with a Cancel button comes first, and it's skipped "
                        "when a recording is running or something failed")
                 % doing).pack(side="left")
        ttk.Checkbutton(g, text="Write a receipt for each download",
                        variable=self.v["receipts"]).pack(anchor="w", **pad)
        ttk.Label(g, foreground="#888", wraplength=560, justify="left", text=(
            "a small .json in the receipts folder next to the app, recording what the "
            "download was and what it survived - phases, retries, where the keys came "
            "from, the engines' versions, and the SHA-256 of every file")).pack(anchor="w", **pad)
        ttk.Checkbutton(g, text="Verify a finished download decodes (slower, thorough)",
                        variable=self.v["decodeverify"]).pack(anchor="w", **pad)
        ttk.Label(g, foreground="#888", wraplength=560, justify="left", text=(
            "before the app says Done, the finished file is played through by ffmpeg in "
            "fast-forward - catching a file that looks finished but won't play all the "
            "way through. Adds a minute or two per download")).pack(anchor="w", **pad)
        ttk.Checkbutton(g, text="Prefer the audio-description track when a show has one",
                        variable=self.v["audiodesc"]).pack(anchor="w", **pad)
        ttk.Checkbutton(g, text="Keep every audio track the site offers (described + main)",
                        variable=self.v["allaudio"]).pack(anchor="w", **pad)
        ttk.Label(g, foreground="#888", wraplength=560, justify="left", text=(
            "some shows carry a second soundtrack that describes what's on screen for "
            "viewers who can't see it - tick this and that's the one you get (TVNZ+ has "
            "it on some shows). Otherwise the show's own sound is downloaded")).pack(anchor="w", **pad)
        ttk.Checkbutton(g, text="When a show page is queued, skip the episodes you already have",
                        variable=self.v["onlynew"]).pack(anchor="w", **pad)
        ttk.Label(g, foreground="#888", wraplength=560, justify="left", text=(
            "queueing a whole show only queues the episodes your history doesn't have yet - "
            "handy for keeping a show that's still airing up to date. Untick it to queue "
            "everything on the page, as before")).pack(anchor="w", **pad)
        r = row(g)
        ttk.Checkbutton(r, text="Limit the speed to", variable=self.v["sched_on"]).pack(side="left")
        ttk.Entry(r, textvariable=self.v["sched_rate"], width=6).pack(side="left", padx=4)
        ttk.Label(r, text="between").pack(side="left")
        ttk.Entry(r, textvariable=self.v["sched_from"], width=6).pack(side="left", padx=4)
        ttk.Label(r, text="and").pack(side="left")
        ttk.Entry(r, textvariable=self.v["sched_to"], width=6).pack(side="left", padx=4)
        ttk.Label(r, text="(e.g. 2M, 07:00-23:00; full speed outside those hours)").pack(side="left", padx=4)

        # Encoding
        e = ttk.Frame(nb)
        nb.add(e, text="  Encoding  ")
        ttk.Checkbutton(e, text="Re-encode videos after downloading", variable=self.v["encode"]).pack(anchor="w", **pad)
        ttk.Label(e, foreground="#888", wraplength=640, justify="left", text=(
            "Off: the original stream is kept as-is - fastest, and no quality is lost. Turn it on to "
            "shrink files or change the format. The CPU works on every PC; the graphics card is "
            "optional and much faster where it's supported. Re-encoded files don't get a scene .nfo "
            "(that labels untouched WEB-DLs only). 'Upscale to 1080p' turns 720p into 1080p "
            "(Lanczos + light sharpening): it looks cleaner on a big TV but can't add real detail, and the "
            "files get bigger.")).pack(anchor="w", padx=10)
        r = row(e)
        self._combo(r, "Format", "enc_codec", ENC_CODECS, 13, first=True)
        self._combo(r, "Quality", "enc_quality", ENC_QUALITY, 9)
        self._combo(r, "Speed", "enc_speed", ENC_SPEED, 13)
        r = row(e)
        self._combo(r, "Resize to", "enc_resize", ENC_RESIZE, 16, first=True)
        self._combo(r, "Audio", "enc_audio", ENC_AUDIO, 10)
        r = row(e)
        ttk.Checkbutton(r, text="Use the graphics card", variable=self.v["enc_gpu"]).pack(side="left")
        self._combo(r, "Card", "enc_vendor", GPU_VENDORS, 8)
        hw_text = tk.StringVar(value="Not checked yet - press the button to test this PC's CPU and graphics card.")
        r = row(e)
        ttk.Button(r, text="Check my hardware and recommend",
                   command=lambda: self._detect_hw(hw_text)).pack(side="left")
        ttk.Label(e, textvariable=hw_text, wraplength=640, justify="left").pack(anchor="w", **pad)

        # Tools & engines
        t = ttk.Frame(nb)
        nb.add(t, text="  Tools & engines  ")
        r = row(t)
        ttk.Label(r, text="yt-dlp updates").pack(side="left")
        ttk.Radiobutton(r, text="Stable", value=False, variable=self.v["nightly"],
                        command=self._nightly_changed).pack(side="left", padx=8)
        ttk.Radiobutton(r, text="Nightly (newest site fixes)", value=True, variable=self.v["nightly"],
                        command=self._nightly_changed).pack(side="left")
        ttk.Checkbutton(t, text="Check for a newer yt-dlp once a day", variable=self.v["autoupdate"]).pack(anchor="w", **pad)
        ttk.Checkbutton(t, text="Keep the other tools up to date too (checked weekly, ffmpeg monthly; old version "
                               "kept until the new one works)", variable=self.v["tools_autoupdate"]).pack(anchor="w", padx=10, pady=1)
        ttk.Checkbutton(t, text="Build MKV files with mkvmerge, like TasRip (ffmpeg if it isn't installed)",
                        variable=self.v["use_mkvmerge"]).pack(anchor="w", padx=10, pady=1)
        tv = ttk.Treeview(t, columns=("tool", "state"), show="headings", height=10, selectmode="browse")
        tv.heading("tool", text="Helper tool")
        tv.heading("state", text="Installed version")
        tv.column("tool", width=130, anchor="w")
        tv.column("state", width=520, anchor="w")
        tv.pack(fill="x", **pad)
        r = row(t)

        def reinstall():
            sel = tv.selection()
            fn = next((f for label, _, f in self.SETUP_TOOLS + EXTRA_TOOLS if sel and label == sel[0]), None)
            if fn:
                self.tool_job(getattr(ripper.tools, fn))
        ttk.Button(r, text="Update yt-dlp now", command=self.update_ytdlp).pack(side="left")
        ttk.Button(r, text="Reinstall selected tool", command=reinstall).pack(side="left", padx=6)
        ttk.Button(r, text="Refresh", command=lambda: self._fill_tool_versions(tv)).pack(side="left")
        ttk.Button(r, text="Site engines ...", command=self.engines_dialog).pack(side="right")
        ttk.Label(t, text="Site recipes (untick one to download that site the plain way):").pack(anchor="w", **pad)
        r = row(t)
        off = set(filter(None, self.v["recipes_off"].get().split(",")))
        flags = {}

        def recipes_changed():
            self.v["recipes_off"].set(",".join(site for site, var in flags.items() if not var.get()))
        for site, rec in RECIPES.items():
            if "." not in site or site[0].isdigit() and site.count(".") == 3:
                continue
            flags[site] = tk.BooleanVar(value=site not in off)
            ttk.Checkbutton(r, text=rec["name"], variable=flags[site], command=recipes_changed).pack(side="left", padx=(0, 12))
        self._fill_tool_versions(tv)

        bottom = ttk.Frame(win)
        bottom.pack(fill="x", padx=10, pady=(4, 10))

        def close():
            self.save_settings()
            self.settings_win = None
            win.destroy()
        ttk.Button(bottom, text="Close", command=close).pack(side="right")
        win.protocol("WM_DELETE_WINDOW", close)

    def _fill_tool_versions(self, tv):
        """Show each helper tool's version in the Settings list (looked up off the window's thread)."""
        def work():
            rows = [(label, tool_version(name)) for label, name, _ in self.SETUP_TOOLS + EXTRA_TOOLS]

            def show():
                try:
                    tv.delete(*tv.get_children())
                    for label, state in rows:
                        tv.insert("", "end", iid=label, values=(label, state))
                except tk.TclError:  # Settings was closed meanwhile
                    pass
            self.ui(show)
        self.bg(work)

    def _detect_hw(self, text_var):
        text_var.set("Checking this PC's CPU and graphics card (test-encoding a few frames on each) ...")

        def work():
            try:
                hw = detect_hardware()
                vendor, codec, why = recommend_encoder(hw)
            except Exception as e:
                self.ui(lambda e=e: text_var.set("Couldn't check the hardware: %s" % e))
                return
            working = [enc for enc, ok in hw["works"].items() if ok]

            def show():
                self.v["enc_codec"].set(codec)
                if vendor != "CPU":
                    self.v["enc_vendor"].set(vendor)
                text_var.set("CPU: %s (%d threads)\nGraphics: %s\nEncoders that work here: %s\n\n%s" % (
                    hw["cpu"], hw["threads"], ", ".join(hw["gpus"]) or "none found",
                    ", ".join(working) or "none", why))
                self.log("Hardware check: %s | %s | %s" % (hw["cpu"], ", ".join(hw["gpus"]) or "no graphics card",
                                                          ", ".join(working)))
            self.ui(show)
        self.bg(work)

    # ---- sign-in helper
    def proxies_dialog(self):
        """Edit the per-site proxy table used for geo-locked sites, and the NZ connection."""
        win = tk.Toplevel(self.root)
        win.title("Per-site proxies")
        win.transient(self.root)
        ttk.Label(win, wraplength=470, justify="left", text=(
            "One site per line: the site's host, a space, then the proxy for it. Downloads, sign-in "
            "checks, page reads and DRM licence requests for that site all go through the proxy - "
            "that's how geo-locked services work from another country. Longest host match wins; "
            "'#' starts a comment line.\n\n"
            "sbs.com.au socks5://127.0.0.1:1080\n"
            "abc.net.au = http://192.168.1.20:8080")).pack(anchor="w", padx=14, pady=(14, 8))
        box = tk.Text(win, width=66, height=10)
        box.pack(fill="both", expand=True, padx=14, pady=4)
        box.insert("1.0", self.v["proxies"].get())
        result = tk.StringVar(value="")
        ttk.Label(win, wraplength=470, justify="left", textvariable=result,
                  foreground="#a33").pack(anchor="w", padx=14, pady=2)

        # the NZ connection: one proxy for TVNZ+'s whole chain (its one geo-checked call plus
        # the stream it hands out). Royal Ripper never sets a VPN up - you bring your own
        # (any VPN or proxy that answers from New Zealand). ThreeNow needs no proxy at all.
        ttk.Label(win, wraplength=470, justify="left", text=(
            "TVNZ+ only plays in New Zealand. Bring your own NZ connection - any VPN or proxy "
            "that answers from NZ, as a http:// or socks5:// address - and put it here; "
            "ThreeNow works without one.")).pack(anchor="w", padx=14, pady=(8, 0))
        nzrow = ttk.Frame(win)
        nzrow.pack(fill="x", padx=14, pady=(2, 0))
        ttk.Label(nzrow, text="NZ connection (for TVNZ+):").pack(side="left")
        nz_entry = ttk.Entry(nzrow, width=28)
        nz_entry.pack(side="left", padx=6)
        nz_entry.insert("0", self.v["nz_proxy"].get())
        nz_result = tk.StringVar(value="")
        ttk.Label(win, wraplength=470, justify="left", textvariable=nz_result,
                  foreground="#a33").pack(anchor="w", padx=14, pady=2)

        def test_nz():
            nz_result.set("Testing the NZ connection ...")

            def work():
                verdict = nz_connection_test(nz_entry.get().strip())

                def show():
                    try:
                        nz_result.set(verdict)
                    except tk.TclError:
                        pass
                win.after(0, show)
            self.bg(work)

        ttk.Button(nzrow, text="Test", command=test_nz).pack(side="left")

        def save():
            text = box.get("1.0", "end").strip()
            kept, problems = set_proxies(text)
            if problems:
                result.set("Not saved: " + problems[0] +
                           (" (+%d more)" % (len(problems) - 1) if len(problems) > 1 else ""))
                return
            problem = set_nz_proxy(nz_entry.get())
            if problem:
                result.set("NZ connection not saved: " + problem)
                return
            self.v["proxies"].set(text)
            self.v["nz_proxy"].set(nz_entry.get().strip())
            self.save_settings()
            result.set("Saved - %s." % (
                "%d site%s will use its proxy from the next download" % (kept, "" if kept == 1 else "s")
                if kept else "every site uses a direct connection"))
            self.log("Per-site proxies updated (%d entr%s)." % (kept, "y" if kept == 1 else "ies"))

        r = ttk.Frame(win)
        r.pack(fill="x", padx=14, pady=(2, 12))
        ttk.Button(r, text="Save", command=save).pack(side="left")
        ttk.Button(r, text="Close", command=win.destroy).pack(side="left", padx=6)

    def signin_dialog(self, preset=None):
        """Walk through signing in to a site in Firefox, then check it worked and switch to it."""
        win = tk.Toplevel(self.root)
        win.title("Sign in to a site")
        win.transient(self.root)
        win.resizable(False, False)
        ttk.Label(win, wraplength=460, justify="left", text=SIGNIN_HINT).pack(anchor="w", padx=14, pady=(14, 4))
        ttk.Label(win, wraplength=460, justify="left", text=(
            "Some sites only let signed-in accounts download. Royal Ripper never sees your password. "
            "TVNZ+ signs you in with a code it emails you; 10 needs your email and password instead.")
            ).pack(anchor="w", padx=14, pady=(0, 8))
        names = [n for n, _, _ in SIGNIN_SITES]
        site = tk.StringVar(value=preset if preset in names else names[0])
        r = ttk.Frame(win)
        r.pack(fill="x", padx=14, pady=4)
        ttk.Label(r, text="Site").pack(side="left")
        site_box = ttk.Combobox(r, textvariable=site, values=names, state="readonly", width=18)
        site_box.pack(side="left", padx=6)
        result = tk.StringVar(value="")

        def chosen():
            return next(x for x in SIGNIN_SITES if x[0] == site.get())

        def open_site():
            for browser in signin_order(self.v["signin_browser"].get()):
                exe = {"firefox": firefox_exe, "edge": chromium_exe, "chrome": chromium_exe}[browser](browser)
                if not exe:
                    continue
                try:
                    subprocess.Popen([exe, chosen()[1]], creationflags=NO_WINDOW)
                    result.set("%s is opening %s. Sign in there (usually 'Sign in' at the top right), "
                               "then close %s completely and press step 3."
                               % (BROWSER_LABEL[browser], chosen()[0], BROWSER_LABEL[browser]))
                except OSError as e:
                    result.set("Couldn't open %s: %s" % (BROWSER_LABEL[browser], e))
                return
            result.set("Firefox, Edge or Chrome isn't installed. Firefox works best with Royal Ripper - "
                       "press 'Get Firefox', install it, then come back here.")

        def check():
            name, _, domain = chosen()
            pref = self.v["signin_browser"].get()
            result.set("Checking Firefox, Edge and Chrome for a %s sign-in ..." % name)

            def work():
                browser, state = signin_state(domain, pref, self.log)

                def show():
                    if domain == "tvnz.co.nz":
                        msg = ("TVNZ+ sign-in saved - all set. It lasts about a week; when a download "
                               "says it has run out, sign in again and press Check." if state == "ready"
                               else "No TVNZ+ sign-in found in Firefox, Edge or Chrome yet. Open TVNZ+ in "
                                    "your browser (step 1), sign in with the email code, close it, then "
                                    "press Check again.")
                    elif domain == "9now.com.au" and state in ("visited", "no", "noprofile"):
                        # 9Now's sign-in lives inside the browser session and never reaches the
                        # cookie file Royal Ripper reads - and 9Now downloads don't need it anyway.
                        result.set("9Now downloads work without signing in - you're all set. "
                                   "(9Now keeps its sign-in inside the browser session, so Royal Ripper "
                                   "can't see it in the browser's cookie file.)")
                        self.log("Sign-in check for %s: %s (sign-in not needed)" % (name, state))
                        return
                    else:
                        msg = {
                            "ready": "Signed in to %s - all set. Royal Ripper will use it from now on." % name,
                            "close_firefox": "Nearly there - your %s sign-in is in Firefox, but Firefox needs to be "
                                             "closed before it can be used. Close every Firefox window, then press "
                                             "Check again." % name,
                            "visited": ("Your browser has been to 7plus, but it doesn't have 7plus's login cookie "
                                        "that downloads need (so you'd only get 504p). Sign out of 7plus in your "
                                        "browser, sign in again, close it, then press Check again."
                                        if domain == "7plus.com.au" else
                                        "Your browser has been to %s but isn't signed in. Sign in on the site, "
                                        "close it, then press Check again." % name),
                            "no": "No %s sign-in found in Firefox, Edge or Chrome yet. Do steps 1 and 2 first." % name,
                            "noprofile": "Couldn't find Firefox, Edge or Chrome on this PC - open one once, then try again.",
                        }[state]
                        if state == "ready":
                            self.v["cookies"].set(browser)
                            self.save_settings()
                            msg += " (Browser cookies is now set to %s.)" % BROWSER_LABEL[browser]
                    try:
                        result.set(msg)
                    except tk.TclError:
                        pass
                    self.log("Sign-in check for %s: %s" % (name, state))
                self.ui(show)
            self.bg(work)

        def check_all():
            """One click that checks every site and says which browser (if any) carries
            each sign-in - a read-only report; it never changes the cookies setting."""
            pref = self.v["signin_browser"].get()
            result.set("Checking every site - this reads each browser's cookies, so it can "
                       "take a few seconds ...")

            def work():
                lines = []
                for name, _, domain in SIGNIN_SITES:
                    if domain == "10.com.au":
                        lines.append("%s - uses your 10 email and password (below)" % name)
                        continue
                    browser, state = signin_state(domain, pref, self.log)
                    if state == "ready":
                        lines.append("%s - %ssigned in \u2713" % (
                            name, BROWSER_LABEL[browser] + ": " if browser in BROWSER_LABEL else ""))
                    elif name == "9Now" and state in ("visited", "no", "noprofile"):
                        lines.append("%s - downloads work without signing in \u2713" % name)
                    elif state == "close_firefox":
                        lines.append("%s - signed in, but close Firefox first" % name)
                    elif state == "noprofile":
                        lines.append("%s - no Firefox, Edge or Chrome found" % name)
                    elif state == "visited":
                        lines.append("%s - visited the site but not signed in" % name)
                    else:
                        lines.append("%s - not signed in yet" % name)

                def show():
                    result.set("\n".join(lines))
                    self.log("Sign-in check, all sites: " + "  |  ".join(lines))
                self.ui(show)
            self.bg(work)

        holder = ttk.Frame(win)
        holder.pack(fill="x", padx=14, pady=6)
        steps = ttk.Frame(holder)
        ttk.Button(steps, text="1.  Open the site in your browser", command=open_site).pack(fill="x", pady=2)
        ttk.Label(steps, text="2.  Sign in on the site, then close the browser").pack(anchor="w", pady=4)
        ttk.Button(steps, text="3.  Check my sign-in", command=check).pack(fill="x", pady=2)

        # 10: email + password (yt-dlp can't use a browser sign-in for 10)
        pwf = ttk.Frame(holder)
        ttk.Label(pwf, wraplength=440, justify="left", text=(
            "10 doesn't work with a browser sign-in - Royal Ripper needs your 10 email and password. "
            "They're sent only to 10.")).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        known = saved_login_usable("10.com.au") or self.site_logins.get("10.com.au") or ("", "")
        user, pw = tk.StringVar(value=known[0]), tk.StringVar(value=known[1])
        remember = tk.BooleanVar(value=bool(saved_login_usable("10.com.au")) or IS_WIN)
        ttk.Label(pwf, text="Email").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Entry(pwf, textvariable=user, width=36).grid(row=1, column=1, sticky="w", padx=6, pady=2)
        ttk.Label(pwf, text="Password").grid(row=2, column=0, sticky="w", pady=2)
        ttk.Entry(pwf, textvariable=pw, width=36, show="*").grid(row=2, column=1, sticky="w", padx=6, pady=2)
        ttk.Checkbutton(pwf, text="Remember on this PC (encrypted so only your Windows account can read it)",
                        variable=remember, state="normal" if IS_WIN else "disabled").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=4)

        def sign_in_10():
            u, p = user.get().strip(), pw.get()
            if not u or not p:
                return result.set("Type your 10 email and password first.")
            result.set("Checking with 10 ...")

            def work():
                state = check_ten_login(u, p)

                def show():
                    if state == "bad":
                        msg = "10 didn't accept that email and password. Check them (try signing in on 10.com.au)."
                    else:
                        self.site_logins["10.com.au"] = (u, p)
                        saved = False
                        if remember.get():
                            try:
                                save_login("10.com.au", u, p)
                                saved = True
                            except Exception as e:
                                self.log("Couldn't remember the 10 login: %s" % e)
                        else:
                            forget_login("10.com.au")
                        msg = ("Signed in to 10 - all set." if state == "ok" else
                               "Couldn't reach 10 to check (%s), but Royal Ripper will use these details." % state)
                        msg += " Remembered on this PC." if saved else " Used until Royal Ripper is closed."
                        msg += " Retry any 10 downloads that failed."
                    try:
                        result.set(msg)
                    except tk.TclError:
                        pass
                    self.log("10 sign-in: %s" % (state if state in ("ok", "bad") else "not checked (%s)" % state))
                self.ui(show)
            self.bg(work)

        def forget_10():
            forget_login("10.com.au")
            self.site_logins.pop("10.com.au", None)
            user.set("")
            pw.set("")
            result.set("Forgot the 10 email and password.")
        b10 = ttk.Frame(pwf)
        b10.grid(row=4, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Button(b10, text="Sign in to 10", command=sign_in_10).pack(side="left")
        ttk.Button(b10, text="Forget", command=forget_10).pack(side="left", padx=6)

        def site_changed(event=None):
            ten = site.get() == "10"
            (steps.pack_forget if ten else pwf.pack_forget)()
            (pwf if ten else steps).pack(fill="x")
            result.set("")
        site_box.bind("<<ComboboxSelected>>", site_changed)
        site_changed()
        ttk.Label(win, textvariable=result, wraplength=460, justify="left", foreground="#0a5").pack(anchor="w", padx=14, pady=8)
        b = ttk.Frame(win)
        b.pack(fill="x", padx=14, pady=(0, 14))
        ttk.Button(b, text="Get Firefox", command=lambda: open_url("https://www.mozilla.org/firefox/")).pack(side="left")
        ttk.Button(b, text="Check all sites", command=check_all).pack(side="left", padx=6)
        ttk.Button(b, text="Close", command=win.destroy).pack(side="right")

    # ---- problem report
    def login_dialog(self):
        """Ask for an account to pass to yt-dlp. Held in memory until the app closes."""
        win = tk.Toplevel(self.root)
        win.title("Site login")
        win.transient(self.root)
        win.resizable(False, False)
        ttk.Label(win, wraplength=360, justify="left", text=(
            "For sites that need an account and can't use browser cookies. The details are sent "
            "to yt-dlp for downloads in this session only and are not written to disk.")
        ).grid(row=0, column=0, columnspan=2, padx=12, pady=(12, 8), sticky="w")
        user = tk.StringVar(value=self.login[0] if self.login else "")
        pw = tk.StringVar(value=self.login[1] if self.login else "")
        ttk.Label(win, text="Email / username").grid(row=1, column=0, padx=12, pady=4, sticky="w")
        e1 = ttk.Entry(win, textvariable=user, width=34)
        e1.grid(row=1, column=1, padx=(0, 12), pady=4)
        ttk.Label(win, text="Password").grid(row=2, column=0, padx=12, pady=4, sticky="w")
        e2 = ttk.Entry(win, textvariable=pw, width=34, show="*")
        e2.grid(row=2, column=1, padx=(0, 12), pady=4)

        def use():
            self.login = (user.get().strip(), pw.get()) if user.get().strip() else None
            self.log("Site login set for this session." if self.login else "Site login cleared.")
            win.destroy()

        def clear():
            user.set("")
            pw.set("")
            use()

        b = ttk.Frame(win)
        b.grid(row=3, column=0, columnspan=2, pady=12)
        ttk.Button(b, text="Use", command=use).pack(side="left", padx=4)
        ttk.Button(b, text="Clear", command=clear).pack(side="left", padx=4)
        ttk.Button(b, text="Cancel", command=win.destroy).pack(side="left", padx=4)
        win.bind("<Return>", lambda ev: use())
        e1.focus_set()
        win.grab_set()

    def engines_dialog(self):
        """Assign your own yt-dlp builds (in bin/engines) to particular sites."""
        win = tk.Toplevel(self.root)
        win.title("Site engines")
        win.transient(self.root)
        ttk.Label(win, wraplength=560, justify="left", text=(
            "Use a different yt-dlp build for particular sites - for example a modified build that "
            "handles one service better. URLs from an assigned site use that build; everything else "
            "uses the standard yt-dlp. Builds are copied into bin\\engines. They are third-party "
            "programs that run with your permissions, so only add ones you trust. Plugins in "
            "bin\\yt-dlp-plugins (like the SBS fix) are not loaded by these builds.")
        ).pack(fill="x", padx=12, pady=(12, 6))
        tree = ttk.Treeview(win, columns=("site", "exe", "ok"), show="headings", height=7)
        for cid, text, width in (("site", "Site", 200), ("exe", "Build (in bin\\engines)", 260), ("ok", "", 90)):
            tree.heading(cid, text=text)
            tree.column(cid, width=width, anchor="w")
        tree.pack(fill="both", expand=True, padx=12, pady=4)

        def refresh():
            auto_assign_engines(self.log)
            tree.delete(*tree.get_children())
            for site, exe in sorted(load_engines().items()):
                found = os.path.isfile(os.path.join(ENGINE_DIR, os.path.basename(exe)))
                tree.insert("", "end", iid=site, values=(site, exe, "" if found else "missing"))

        def add():
            path = filedialog.askopenfilename(parent=win, title="Choose a yt-dlp build",
                                              filetypes=([("Programs", "*.exe")] if IS_WIN else []) +
                                                        [("All files", "*")])
            if not path:
                return
            name = os.path.basename(path)
            site = simpledialog.askstring(
                APP_NAME, "Which site should use %s?\n\nEnter the site's address, e.g. 9now.com.au "
                          "(covers its sub-sites too)." % name, initialvalue=suggest_site(name), parent=win)
            site = url_host("https://" + (site or "").strip().split("://")[-1])
            if not site:
                return
            try:
                os.makedirs(ENGINE_DIR, exist_ok=True)
                dest = os.path.join(ENGINE_DIR, name)
                if os.path.abspath(path) != os.path.abspath(dest):
                    shutil.copy2(path, dest)
                make_executable(dest)
                engines = load_engines()
                engines[site] = name
                save_engines(engines)
            except OSError as e:
                return messagebox.showerror(APP_NAME, "Couldn't add it:\n%s" % e, parent=win)
            self.log("Engine set: %s -> %s" % (site, name))
            refresh()

        def remove():
            sel = tree.selection()
            if not sel:
                return
            engines = load_engines()
            engines.pop(sel[0], None)
            try:
                save_engines(engines)
            except OSError as e:
                return messagebox.showerror(APP_NAME, "Couldn't save:\n%s" % e, parent=win)
            self.log("Engine removed for %s (the exe stays in bin\\engines)" % sel[0])
            refresh()

        def open_dir():
            os.makedirs(ENGINE_DIR, exist_ok=True)
            open_path(ENGINE_DIR)

        b = ttk.Frame(win)
        b.pack(fill="x", padx=12, pady=(4, 12))
        ttk.Button(b, text="Add build ...", command=add).pack(side="left")
        ttk.Button(b, text="Remove", command=remove).pack(side="left", padx=4)
        ttk.Button(b, text="Open engines folder", command=open_dir).pack(side="left")
        ttk.Button(b, text="Close", command=win.destroy).pack(side="right")
        refresh()

    def _maybe_ask_ten_login(self, url):
        site = login_site(url)
        if not site or getattr(self, "ten_asked", False) or self.login or self.site_logins.get(site) \
                or saved_login_usable(site):
            return
        self.ten_asked = True

        def ask():
            if messagebox.askyesno(APP_NAME, "10 needs your 10 email and password to download (it can't use a "
                                             "browser sign-in).\n\nSign in to 10 now?"):
                self.signin_dialog(preset="10")
        self.root.after(200, ask)

    def shortcuts_dialog(self):
        """Help > Keyboard shortcuts: what every key does (1.4.1 task 7). The list is
        the KEYBINDS table plus the queue tree's own Ctrl+Up / Ctrl+Down row moves."""
        from ripper.gui.window import KEYHELP
        win = tk.Toplevel(self.root)
        win.title("Keyboard shortcuts")
        self._fit_geometry(win, 560, 320)
        ttk.Label(win, foreground="#666", wraplength=620, justify="left", text=(
            "These work wherever the focus is in the main window. Ctrl+V and Delete step "
            "aside while you're typing in a text box, so typing and editing keep working "
            "the usual way.")).pack(anchor="w", padx=10, pady=(10, 4))
        tv = ttk.Treeview(win, columns=("key", "does"), show="headings", height=8)
        tv.heading("key", text="Key")
        tv.heading("does", text="What it does")
        tv.column("key", width=170, anchor="w", stretch=False)
        tv.column("does", width=360, anchor="w", stretch=True)
        for key, does in KEYHELP:
            tv.insert("", "end", values=(key, does))
        tv.pack(fill="both", expand=True, padx=10, pady=4)
        b = ttk.Frame(win)
        b.pack(fill="x", padx=10, pady=(4, 10))
        ttk.Button(b, text="Close", command=win.destroy).pack(side="right")

