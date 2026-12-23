"""Tool and app updates, exports, diagnostics launcher buttons."""
import os
import subprocess
import time
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog




import ripper
from ripper.checkup import diagnose, issue_url, make_problem_report, show_in_folder
from ripper.jobs import flush_queue, save_queue
from ripper.library import stamp_age, write_stamp
from ripper.net import tls_args
from ripper.paths import (APP_NAME, AUTO_UPDATE_EVERY, BIN_DIR, EXE, IS_WIN,
                          LAST_UPDATE_FILE, VERSION)
from ripper.sites import login_site, saved_login_usable
from ripper.tools import APP_FILE, EXTRA_RETRY_FILE, EXTRA_TOOLS, build_exe, install_extras, install_ytdlp, open_url, popen, tool_path, update_all_tools, vanished_tools
from ripper.update import (APP_UPDATE_DIR, LAST_APP_CHECK_FILE, ROLLBACK_FLOOR, _install_check_due,
                           check_app_update, export_setup, import_setup, install_selfcheck,
                           prepare_app_update, rollback_releases)
class UpdatesMixin:
    def _auto_tool_update(self, force=False):
        if not IS_WIN or (not force and not self.v["tools_autoupdate"].get()):
            return
        if self.running or self.busy_tools:
            self.root.after(15 * 60 * 1000, self._auto_tool_update)
            return
        if force:
            self.log("Checking every helper tool for a newer version ...")

        def work():
            res = update_all_tools(lambda t: self.q.put(("log", t)), busy=lambda: self.running, force=force)
            done = [n for n, r in res.items() if r == "updated"]
            bad = ["%s: %s" % (n, r) for n, r in res.items() if r.startswith(("kept", "couldn't"))]
            if done:
                self.q.put(("log", "Tools updated: %s" % ", ".join(done)))
            for b in bad:
                self.q.put(("log", "Tool update - %s" % b))
            if force and not done:
                self.q.put(("log", "All helper tools are up to date." if not bad else "Tool check finished."))
        self.bg(work)

    # ---- 1.0.8: first-start progress window
    def report_problem(self):
        self.log("Making a problem report ...")
        lines = ["%s  %s" % (self.items[i]["status"], self.items[i]["url"]) for i in self.items]

        def work():
            try:
                path = make_problem_report(lines)
            except Exception as e:
                self.ui(lambda e=e: messagebox.showerror(APP_NAME, "Couldn't make the report: %s" % e))
                return

            def done():
                self.log("Problem report saved: %s" % path)
                self._offer_issue(path, "Saved a problem report in the Royal Ripper folder:\n\n%s\n\n"
                                        "Your passwords, email and Windows user name are not in it."
                                        % os.path.basename(path))
            self.ui(done)
        self.bg(work)

    # ---- 1.0.8: report on GitHub
    def _offer_issue(self, path, saved_text, item=None):
        """After a report is made: open a GitHub issue for it (with the zip's folder beside it), or just the folder."""
        if messagebox.askyesno(APP_NAME, saved_text + "\n\nReport it on GitHub now? Your browser opens a new issue "
                               "with the details filled in, and the folder with the zip opens beside it - drag the "
                               "zip into the issue, say what happened, then press Create. You need a free GitHub "
                               "account, and issues are public (the zip has your passwords, email and user name "
                               "removed).\n\nNo = just show the file, to send it some other way."):
            open_url(issue_url(path, item))
            self.log("Opened a new GitHub issue - attach %s to it." % os.path.basename(path))
        show_in_folder(path)

    # ---- 1.0.8: Royal Ripper updates from GitHub
    def _auto_app_check(self, force=False):
        if not force and (not self.v["app_updates"].get() or stamp_age(LAST_APP_CHECK_FILE) < 20 * 3600):
            self.root.after(3600 * 1000, self._auto_app_check)
            return
        if force:
            self.log("Checking GitHub for a new %s version ..." % APP_NAME)

        def work():
            try:
                info = check_app_update()
            except Exception as e:
                if force:
                    self.ui(lambda e=e: messagebox.showwarning(
                        APP_NAME, "Couldn't check GitHub for an update:\n\n%s" % e))
                else:
                    self.q.put(("log", "Couldn't check GitHub for a %s update (%s) - will try again later." % (APP_NAME, e)))
                return
            write_stamp(LAST_APP_CHECK_FILE)
            self.ui(lambda: self._app_update_found(info, force))
        self.bg(work)
        if not force:
            self.root.after(3600 * 1000, self._auto_app_check)

    def _app_update_found(self, info, force=False):
        if not info:
            if force:
                messagebox.showinfo(APP_NAME, "You have the newest version (v%s)." % VERSION)
            return
        if not force and info["version"] == self.v["skip_version"].get():
            return
        self.log("%s v%s is out (you have v%s): %s" % (APP_NAME, info["version"], VERSION, info["page"]))
        if self.running and not force:
            self.status.set("%s v%s is out - Tools > Check for a %s update to install it"
                            % (APP_NAME, info["version"], APP_NAME))
            return
        beta = bool(info.get("prerelease"))
        win = tk.Toplevel(self.root)
        win.title("Beta" if beta else "%s v%s" % (APP_NAME, info["version"]))
        win.transient(self.root)
        ttk.Label(win, text="%s v%s is out%s - you have v%s."
                  % (APP_NAME, info["version"], " (a beta)" if beta else "", VERSION),
                  font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=14, pady=(14, 6))
        notes = tk.Text(win, width=80, height=14, wrap="word", relief="flat")
        notes.insert("1.0", info["notes"].replace("\r\n", "\n").strip() or "(no notes)")
        notes.config(state="disabled")
        notes.pack(fill="both", expand=True, padx=14, pady=4)
        can_install = IS_WIN and bool(info.get("zip"))
        ttk.Label(win, wraplength=560, justify="left", text=(
            "Update now downloads it, closes %s, puts the new files in this folder and starts it again. "
            "Your settings, archive, watch list, history and downloads are kept." % APP_NAME) if can_install else
            "Download it from the release page and unzip it over this folder.").pack(anchor="w", padx=14, pady=6)
        b = ttk.Frame(win)
        b.pack(fill="x", padx=14, pady=(4, 14))

        def skip():
            self.v["skip_version"].set(info["version"])
            self.save_settings()
            win.destroy()
        if can_install:
            ttk.Button(b, text="Update now", command=lambda: (win.destroy(), self._install_app_update(info))).pack(side="left")
        ttk.Button(b, text="Open the release page", command=lambda: open_url(info["page"])).pack(side="left", padx=6)
        ttk.Button(b, text="Later", command=win.destroy).pack(side="right")
        ttk.Button(b, text="Skip this version", command=skip).pack(side="right", padx=6)

    # ---- install a different version (roll-back)
    def rollback_dialog(self, releases=None):
        """Tools > 'Install a different version ...': pick a stable release to install.
        Releases below v1.4.0 are greyed 'too old to roll back to', the running version is
        marked 'this one'; installing goes through the same verified update path."""
        if self.running or self.live_procs or self.busy_tools:
            return messagebox.showinfo(APP_NAME, "Wait for downloads, recordings and tool updates to finish first.")
        if releases is not None:
            return self._show_rollback_dialog(releases)

        def work():
            try:
                got = rollback_releases()
            except Exception as e:
                self.ui(lambda e=e: messagebox.showerror(
                    APP_NAME, "Couldn't ask GitHub for the list of versions:\n\n%s" % e))
                return
            self.ui(lambda got=got: self._show_rollback_dialog(got))
        self.log("Checking GitHub for the versions you can install ...")
        self.bg(work)

    def _show_rollback_dialog(self, releases):
        win = tk.Toplevel(self.root)
        win.title("Install a different version")
        win.transient(self.root)
        ttk.Label(win, text="Choose a version to install",
                  font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=14, pady=(14, 4))
        ttk.Label(win, wraplength=580, justify="left", text=(
            "Your settings, queue, history and downloads are kept. A copy of your settings is "
            "saved as settings.json.pre-rollback first. The older version will offer the newer one again on its next update check - skip it there to stay on the older one. "
            "Versions before v%s can't be installed this way." % ".".join(str(x) for x in ROLLBACK_FLOOR)
            )).pack(anchor="w", padx=14, pady=4)
        by = {r["version"]: r for r in releases}
        tv = ttk.Treeview(win, columns=("version", "what"), show="headings", selectmode="browse",
                          height=min(12, max(3, len(releases))))
        tv.heading("version", text="Version")
        tv.heading("what", text="")
        tv.column("version", width=130, anchor="w")
        tv.column("what", width=400, anchor="w")
        tv.tag_configure("off", foreground="#888")
        for r in releases:
            why = r.get("why") or ("this one" if r.get("current") else "")
            tv.insert("", "end", iid=r["version"], values=("v" + r["version"], why),
                      tags=() if r.get("selectable") else ("off",))
        tv.pack(fill="both", expand=True, padx=14, pady=4)
        note = tk.StringVar(value="")
        ttk.Label(win, textvariable=note, foreground="#888").pack(anchor="w", padx=14)
        b = ttk.Frame(win)
        b.pack(fill="x", padx=14, pady=(4, 14))
        install = ttk.Button(b, text="Install this version", state="disabled")

        def picked(*_a):
            sel = tv.selection()
            row = by.get(sel[0]) if sel else None
            ok = bool(row and row.get("selectable"))
            install.configure(state="normal" if ok else "disabled")
            if not row:
                note.set("")
            elif ok:
                note.set("Install v%s - settings, queue, history and downloads are kept." % row["version"])
            elif row.get("current"):
                note.set("v%s is the version you're running already." % row["version"])
            else:
                note.set("v%s: %s" % (row["version"], row.get("why") or "can't be installed"))

        def go():
            sel = tv.selection()
            row = by.get(sel[0]) if sel else None
            if not row or not row.get("selectable"):
                return
            win.destroy()
            self._install_app_update(row, rollback=True)

        install.configure(command=go)
        tv.bind("<<TreeviewSelect>>", picked)
        install.pack(side="left")
        ttk.Button(b, text="Cancel", command=win.destroy).pack(side="right")
        return win

    def _install_app_update(self, info, rollback=False):
        if self.running or self.live_procs or self.busy_tools:
            return messagebox.showinfo(APP_NAME, "Wait for downloads, recordings and tool updates to finish first.")
        self.log("Getting %s v%s ..." % (APP_NAME, info["version"]))

        def work():
            try:
                script = prepare_app_update(info, lambda t: self.q.put(("log", t)), rollback=rollback)
            except Exception as e:
                if rollback:
                    msg = ("Couldn't install v%s:\n\n%s\n\nYou can download it from the release page "
                           "instead." % (info["version"], e))
                else:
                    msg = ("Couldn't get the update:\n\n%s\n\nYou can download it from the release page "
                           "instead." % e)
                self.ui(lambda msg=msg: messagebox.showerror(APP_NAME, msg))
                return

            def go():
                if self.running or self.live_procs:
                    return messagebox.showinfo(APP_NAME, "A download started meanwhile - try the update again when it's done.")
                try:
                    subprocess.Popen(["cmd", "/c", script], cwd=APP_UPDATE_DIR, creationflags=0x00000010,  # new console
                                     close_fds=True)
                except OSError as e:
                    return messagebox.showerror(APP_NAME, "Couldn't start the update: %s" % e)
                self.v["running_beta"].set(bool(info.get("prerelease")))  # what this install came from
                self.save_settings()
                self.log("Closing to install the update ...")
                self.on_close()
            self.ui(go)
        self.bg(work)

    # ---- finished rows
    def export_clicked(self):
        self.save_settings()
        flush_queue()  # an in-flight background save must not land after this one
        save_queue(list(self.items.values()))
        dest = filedialog.asksaveasfilename(title="Export my Royal Ripper setup", defaultextension=".zip",
                                            initialfile="RoyalRipper-setup-%s.zip" % time.strftime("%Y%m%d"),
                                            filetypes=[("Zip file", "*.zip")])
        if not dest:
            return
        try:
            n = export_setup(dest)
        except Exception as e:
            return messagebox.showerror(APP_NAME, "Couldn't export: %s" % e)
        self.log("Exported %d file(s) to %s" % (n, dest))
        messagebox.showinfo(APP_NAME, "Saved your settings, watch list, history, site engines and archive to:\n\n%s\n\n"
                                      "Your 10 password is not included. On the other PC: Tools > Import setup."
                            % dest)

    def import_clicked(self):
        src = filedialog.askopenfilename(title="Import a Royal Ripper setup", filetypes=[("Zip file", "*.zip")])
        if not src:
            return
        if not messagebox.askyesno(APP_NAME, "Replace this PC's settings, watch list, history and archive with the "
                                             "ones in that file? (The current ones are kept as .bak files.)"):
            return
        try:
            done = import_setup(src)
        except Exception as e:
            return messagebox.showerror(APP_NAME, "Couldn't import: %s" % e)
        self.log("Imported: %s" % ", ".join(done))
        messagebox.showinfo(APP_NAME, "Imported %s.\n\nRoyal Ripper will close now - start it again to use them." % ", ".join(done))
        self.running = False
        self.items = {}
        self.save_settings = lambda: None  # keep the imported settings.json
        self.root.destroy()

    # ---- 1.0.8: remembered queue
    def update_ytdlp(self, quiet=False):
        """Update yt-dlp on the chosen channel (stable or nightly). quiet: the automatic daily check."""
        exe = tool_path("yt-dlp")
        if not exe:
            return self.tool_job(install_ytdlp)
        if self.busy_tools or self.running:
            if not quiet:
                self.busy_note()
            return
        self.busy_tools = True
        channel = "nightly" if ripper.paths.USE_NIGHTLY else "stable"

        def work():
            try:
                p = popen([exe, "--update-to", channel] + tls_args())
                lines = [line.rstrip() for line in p.stdout]
                code = p.wait()
                shown = [l for l in lines if l and not l.startswith("[debug]")]
                if quiet and code == 0 and any("up to date" in l.lower() for l in shown):
                    self.log("yt-dlp is up to date (%s)." % channel)
                else:
                    for l in shown:
                        self.log(l)
                if code == 0:
                    write_stamp(LAST_UPDATE_FILE)  # atomic, like the other stamps
            except OSError as e:
                self.log("Update failed: %s" % e)
            self.q.put(("tools_done", False))
        self.bg(work)

    def _auto_update(self):
        """Sites change often, so check for a newer yt-dlp once a day, in the background."""
        try:
            with open(LAST_UPDATE_FILE, encoding="utf-8") as fh:
                last = float(fh.read().strip())
        except (OSError, ValueError):
            last = 0
        if not self.v["autoupdate"].get():
            return
        if time.time() - last >= AUTO_UPDATE_EVERY and tool_path("yt-dlp") == os.path.join(BIN_DIR, "yt-dlp" + EXE):
            self.log("Checking for a newer yt-dlp ...")
            self.update_ytdlp(quiet=True)

    # ---- downloading
    def install_check(self):
        """Tools > Check the installation: look the install over and repair what's broken."""
        if getattr(self, "_install_checking", False):
            return
        self._install_checking = True
        self.log("Checking the installation ...")

        def job():
            try:
                install_selfcheck(lambda t: self.q.put(("log", t)))
            except Exception as e:
                self.q.put(("log", "The install check couldn't finish: %s" % e))
            self.ui(self._install_check_done)

        self.bg(job)

    def _install_check_done(self):
        self._install_checking = False
        self.log("Install check finished.")

    def _check_tools(self):
        """Fetch any missing tool (yt-dlp, ffmpeg, N_m3u8DL-RE, aria2c) by itself, no questions."""
        if IS_WIN and _install_check_due():
            self.log("First start of v%s - checking the installation ..." % VERSION)
            try:
                install_selfcheck(self.log)
            except Exception as e:
                self.log("The install check couldn't finish: %s" % e)
        gone = vanished_tools()
        if gone and IS_WIN:
            self.log("These tools were here before but have disappeared: %s - usually an antivirus "
                     "quarantining them. Getting them again ..." % ", ".join(gone))
            self.root.after(1500, lambda: self.antivirus_dialog(names=gone))
        extras = [(label, getattr(ripper.tools, fn)) for label, name, fn in EXTRA_TOOLS if not tool_path(name)] if IS_WIN else []
        missing = [(label, getattr(ripper.tools, fn)) for label, name, fn in self.SETUP_TOOLS if not tool_path(name)]
        if extras and not missing:
            self.bg(lambda: install_extras(lambda t: self.q.put(("log", t))))
        if not missing:
            self.log("Ready. yt-dlp: " + tool_path("yt-dlp"))
            if ripper.paths.SWITCH_TO_NIGHTLY and tool_path("yt-dlp") == os.path.join(BIN_DIR, "yt-dlp" + EXE):
                self.log("yt-dlp now uses the nightly builds by default (newest site fixes) - switching ...")
                self.update_ytdlp(quiet=True)
            else:
                self._auto_update()
            self.root.after(20000, self._auto_watch)
            self.root.after(5 * 60 * 1000, self._auto_tool_update)
            return
        names = ", ".join(label for label, _ in missing)
        self.log("Setting up: downloading %s into the bin folder - one moment ..." % names)
        self.status.set("Setting up: downloading %s ..." % names)

        jobs = missing + (extras if stamp_age(EXTRA_RETRY_FILE) > 20 * 3600 else [])
        self._setup_window([label for label, _ in jobs])

        def job(log):
            if extras:
                write_stamp(EXTRA_RETRY_FILE)
            for label, fn in jobs:
                self.ui(lambda l=label: self._setup_update(l, 0, "downloading ..."))
                try:
                    fn(self._progress_log(label, log))
                    self.ui(lambda l=label: self._setup_update(l, 100, "\u2713 done"))
                except Exception as e:  # keep going: one tool failing shouldn't stop the rest
                    log("Couldn't get %s: %s" % (label, e))
                    self.ui(lambda l=label: self._setup_update(l, None, "\u2717 failed (see log)"))
            vanished_tools()  # remember what's installed now
        self.tool_job(job, setup_done=True)

    def _offer_ffmpeg(self):
        self._check_tools()

    def busy_note(self):
        """The 'wait for the current job' note, shared by the actions that can't run
        while a download or a tools job is in flight."""
        messagebox.showinfo(APP_NAME, "Wait for the current job to finish first.")

    def tool_job(self, fn, then_ffmpeg=False, setup_done=False):
        if self.busy_tools or self.running:
            self.busy_note()
            return
        self.busy_tools = True

        def work():
            try:
                fn(self.log)
            except Exception as e:  # network errors, no build for this OS, etc.
                self.log("Failed: %s" % e)
            self.q.put(("tools_done", then_ffmpeg, setup_done))
        self.bg(work)

    def _nightly_changed(self):
        ripper.paths.set_use_nightly(self.v["nightly"].get())
        self.save_settings()
        self.log("yt-dlp channel: %s. Switching now ..." % ("nightly" if ripper.paths.USE_NIGHTLY else "stable"))
        self.update_ytdlp()

    def _syscerts_changed(self):
        ripper.net.set_use_system_certs(self.v["syscerts"].get())
        self.log("Windows certificate checks %s." % ("on" if ripper.net.USE_SYSTEM_CERTS else "off"))
        self.save_settings()

    def _doh_changed(self):
        on = self.v["doh_fallback"].get()
        ripper.net.set_doh_fallback(on)
        self.save_settings()
        self.log("Blocked-DNS workaround %s." % ("on" if on else "off"))

    def diagnose_clicked(self):
        """Ask for a URL, list what the site offers for it, and save a shareable report."""
        if self.busy_tools or self.running:
            return self.busy_note()
        exe = tool_path("yt-dlp")
        if not exe:
            return self._check_tools()
        sel = self.tree.selection()
        start = self.items[sel[0]]["url"] if sel and sel[0] in self.items else ""
        url = simpledialog.askstring(
            APP_NAME, "URL to diagnose (nothing is downloaded).\n\nUses the current 'Browser cookies' "
                      "setting and any site login.", initialvalue=start, parent=self.root)
        if not url or not url.strip():
            return
        self.busy_tools = True
        self.tabs.select(0)
        o, login = self.opts(), self.login
        site = login_site(url.strip())
        if site and not login:
            login = saved_login_usable(site, self.log) or self.site_logins.get(site)
        self.log("\nDiagnosing %s ..." % url.strip())

        def work():
            try:
                path = diagnose(exe, url.strip(), o, login, self.log)
                self.log("\nReport saved: %s\nAccount details and tokens are removed; it is safe to share." % path)
            except Exception as e:
                self.log("Diagnose failed: %s" % e)
            self.q.put(("tools_done", False))
        self.bg(work)

    def build_exe_clicked(self):
        if messagebox.askyesno(
                APP_NAME, "Build %s in this folder?\n\nIt runs on this computer without needing "
                          "Python. The build uses its own private Python environment, so this "
                          "computer's Python isn't changed. Takes a few minutes the first time; "
                          "progress shows in the log." % APP_FILE):
            self.tabs.select(0)
            self.tool_job(build_exe)

