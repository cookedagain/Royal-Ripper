"""The history and watch-list tabs."""
import os
import re
import subprocess
import time
import tkinter as tk
from royalripper import refresh_banked_keys
from tkinter import ttk, messagebox, filedialog

from ripper.checkup import show_in_folder
from ripper.library import (WATCH_DAILY_GAP, archive_set, expiring_soon, forget_history, leave_badge, leave_text,
                            save_watch, save_watch_async, service_label, stamp_age, watch_next_text, write_stamp)
from ripper.net import tls_args
from ripper.nz import (air_due, expect_air_note, hold_future_episodes,
                       threenow_air_dates)
from ripper.paths import (APP_NAME, ARCHIVE_FILE, BASE_DIR, HISTORY_FILE,
                          LAST_WATCH_FILE, NO_WINDOW, QUALITIES, TEMPLATES, split_extra)
from ripper.plugins import plugin_args
from ripper.sites import find_feed, is_audio_page, ten_show_seasons, ten_show_slug
from ripper.tools import open_path, tool_path


class LibraryMixin:
    def _build_history_tab(self):
        page = ttk.Frame(self.tabs)
        self.tabs.add(page, text="  History  ")
        self.history_page = page
        r = ttk.Frame(page); r.pack(fill="x", padx=8, pady=6)
        ttk.Label(r, text="Search").pack(side="left")
        self.h_term = tk.StringVar()
        self.h_entry = ttk.Entry(r, textvariable=self.h_term, width=34)
        self.h_entry.pack(side="left", padx=6)
        self.h_term.trace_add("write", lambda *a: self._fill_history())
        self.h_count = tk.StringVar()
        ttk.Label(r, textvariable=self.h_count).pack(side="left", padx=8)
        f = ttk.Frame(page); f.pack(fill="both", expand=True, padx=8, pady=4)
        self.h_tree = ttk.Treeview(f, columns=("when", "title", "site", "file", "leaves"),
                                   show="headings", selectmode="browse")
        for cid, text, w in (("when", "Downloaded", 120), ("title", "Title", 360), ("site", "Site", 120),
                             ("file", "File", 320), ("leaves", "Leaves", 90)):
            self.h_tree.heading(cid, text=text)
            self.h_tree.column(cid, width=w, anchor="w", stretch=cid in ("title", "file"))
        sb = ttk.Scrollbar(f, command=self.h_tree.yview)
        self.h_tree.configure(yscrollcommand=sb.set)
        self.h_tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.h_tree.bind("<Double-1>", lambda e: self._history_action("folder"))
        b = ttk.Frame(page); b.pack(fill="x", padx=8, pady=(4, 8))
        for text, act in (("Play / open", "open"), ("Show in folder", "folder"), ("Copy link", "copy"),
                          ("Download again", "again")):
            ttk.Button(b, text=text, command=lambda a=act: self._history_action(a)).pack(side="left", padx=(0, 6))
        ttk.Button(b, text="Clear history", command=self._clear_history).pack(side="right")
        self._fill_history()

    def _fill_history(self):
        if not hasattr(self, "h_tree"):
            return
        self.h_tree.delete(*self.h_tree.get_children())
        term = self.h_term.get().strip().lower()
        shown = 0
        for n in range(len(self.history) - 1, -1, -1):
            e = self.history[n]
            files = e.get("files") or [""]
            if term and term not in ("%s %s %s %s" % (e.get("title"), e.get("site"), e.get("url"), files[0])).lower():
                continue
            exp = e.get("expires")
            self.h_tree.insert("", "end", iid=str(n), values=(e.get("time", ""), e.get("title", ""),
                                                              e.get("site", ""), os.path.basename(files[0]),
                                                              time.strftime("%a %d %b", time.localtime(exp))
                                                              if isinstance(exp, (int, float))
                                                              and not isinstance(exp, bool) else ""))
            shown += 1
            if shown >= 2000:
                break
        self.h_count.set("%d download(s)" % len(self.history))
        self._resort("history")

    def _history_action(self, act):
        sel = self.h_tree.selection()
        if not sel:
            return
        e = self.history[int(sel[0])]
        f = next((x for x in e.get("files") or [] if os.path.exists(x)), None)
        if act == "copy":
            self.root.clipboard_clear()
            self.root.clipboard_append(e.get("url", ""))
        elif act == "again":
            self._enqueue(e["url"], self.opts())
            self._summary()
            self.tabs.select(0)
        elif not f:
            messagebox.showinfo(APP_NAME, "That file isn't there any more (moved or deleted).")
        elif act == "open":
            open_path(f)
        else:
            show_in_folder(f)

    def _clear_history(self):
        if messagebox.askyesno(APP_NAME, "Clear the download history? (The files themselves aren't touched.)"):
            self.history = []
            forget_history()  # the pending lines die with the file - otherwise the
            # saver's next flush would write the cleared entries straight back
            try:
                os.remove(HISTORY_FILE)
            except OSError:
                pass
            self._fill_history()

    # ---- watch list tab
    def _build_watch_tab(self):
        page = ttk.Frame(self.tabs)
        self.tabs.add(page, text="  Watch list  ")
        ttk.Label(page, wraplength=940, justify="left", text=(
            "Shows here are checked for new episodes, which are downloaded with the options on the "
            "Downloads tab - or a show's own quality, save folder and file naming (Show options ...). "
            "Only episodes that aren't in archive.txt are fetched.")).pack(anchor="w", padx=8, pady=(8, 2))
        add = ttk.LabelFrame(page, text="Add a show, season, channel or podcast")
        add.pack(fill="x", padx=8, pady=4)
        self.w_url, self.w_name, self.w_match = tk.StringVar(), tk.StringVar(), tk.StringVar()
        self.w_skip = tk.BooleanVar(value=True)
        r = ttk.Frame(add); r.pack(fill="x", padx=6, pady=3)
        ttk.Label(r, text="Link").pack(side="left")
        ttk.Entry(r, textvariable=self.w_url).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Label(r, text="Name").pack(side="left")
        ttk.Entry(r, textvariable=self.w_name, width=22).pack(side="left", padx=6)
        r = ttk.Frame(add); r.pack(fill="x", padx=6, pady=(3, 6))
        ttk.Label(r, text="Only titles containing").pack(side="left")
        ttk.Entry(r, textvariable=self.w_match, width=20).pack(side="left", padx=6)
        ttk.Label(r, text="(optional)").pack(side="left")
        ttk.Checkbutton(r, text="Skip the episodes already out (only get new ones)",
                        variable=self.w_skip).pack(side="left", padx=12)
        ttk.Button(r, text="Add to watch list", command=self.watch_add).pack(side="right")
        f = ttk.Frame(page); f.pack(fill="both", expand=True, padx=8, pady=4)
        self.w_tree = ttk.Treeview(f, columns=("name", "url", "match", "last", "found", "next", "got"),
                                   show="headings")
        for cid, text, w in (("name", "Name", 170), ("url", "Link", 290), ("match", "Titles containing", 105),
                             ("last", "Last checked", 130), ("found", "Last new episode", 120),
                             ("next", "Next check", 155), ("got", "Episodes got", 80)):
            self.w_tree.heading(cid, text=text)
            self.w_tree.column(cid, width=w, anchor="w", stretch=cid == "url")
        self.w_tree.pack(fill="both", expand=True)
        self.w_tree.bind("<Double-1>", self._watch_dblclick)
        lv = ttk.LabelFrame(f, text="Leaving soon")
        lv.pack(fill="x", pady=(8, 0))
        self.l_tree = ttk.Treeview(lv, columns=("show", "episode", "service", "leaves"),
                                   show="headings", height=5)
        for cid, text, w in (("show", "Show", 170), ("episode", "Episode", 330),
                             ("service", "Service", 110), ("leaves", "Leaves", 150)):
            self.l_tree.heading(cid, text=text)
            self.l_tree.column(cid, width=w, anchor="w", stretch=cid in ("episode", "leaves"))
        self.l_tree.pack(fill="x")
        lb = ttk.Frame(lv); lb.pack(fill="x", pady=(4, 4))
        self.l_get = ttk.Button(lb, text="Get them now", command=self._get_leaving, state="disabled")
        self.l_get.pack(side="left")
        ttk.Label(lb, text="the selected rows, or all of them").pack(side="left", padx=8)
        self.l_count = tk.StringVar()
        ttk.Label(lb, textvariable=self.l_count).pack(side="right")
        b = ttk.Frame(page); b.pack(fill="x", padx=8, pady=(4, 8))
        ttk.Button(b, text="Check all now", command=lambda: self.watch_check()).pack(side="left")
        ttk.Button(b, text="Check selected", command=lambda: self.watch_check(self.w_tree.selection())).pack(side="left", padx=6)
        ttk.Button(b, text="Remove selected", command=self.watch_remove).pack(side="left")
        ttk.Button(b, text="Show options ...", command=self.watch_options_dialog).pack(side="left", padx=6)
        ttk.Checkbutton(b, text="Check once a day by itself", variable=self.v["watch_daily"],
                        command=self.save_settings).pack(side="left", padx=12)
        self.w_status = tk.StringVar()
        ttk.Label(b, textvariable=self.w_status).pack(side="right")
        self._fill_watch()

    def _fill_watch(self):
        days = self.v["expiring_days"].get()
        daily = bool(self.v["watch_daily"].get()) if "watch_daily" in self.v else True
        age = stamp_age(LAST_WATCH_FILE)  # inf when the daily check never ran
        got = archive_set()
        self.w_tree.delete(*self.w_tree.get_children())
        for n, w in enumerate(self.watch):
            last = w.get("last", "never")
            leaving = [r for r in expiring_soon(w.get("leaving") or [], days)
                       if r.get("aid") not in got]  # its episodes still to grab
            last += leave_badge(len(leaving))
            self.w_tree.insert("", "end", iid=str(n), values=(
                w.get("name", ""), w["url"], w.get("match", ""), last,
                w.get("found") or "never", watch_next_text(w, daily, age), w.get("got", 0)))
        self._resort("watch")
        self._fill_leaving(got)

    def _fill_leaving(self, got=None):
        """The leaving-soon list under the watch list: episodes of watched shows the site
        drops within the setting's days and that haven't been downloaded yet, soonest
        first. The store is what the watch checks record - a show the site gives no
        dates for simply never appears. |got| is the archive set the caller already
        read: one read per fill, not one per row - a year-sized archive read once
        for every leaving row is a blocking call the scale sweep caught."""
        if not hasattr(self, "l_tree"):
            return
        self.l_tree.delete(*self.l_tree.get_children())
        if got is None:
            got = archive_set()
        rows = []
        for w in self.watch:
            name = w.get("name") or w["url"]
            for r in expiring_soon(w.get("leaving") or [], self.v["expiring_days"].get()):
                if r.get("aid") in got:
                    continue  # already downloaded - it isn't going anywhere
                rows.append((r["expires"], name, r))
        rows.sort(key=lambda p: p[0])
        for n, (exp, name, r) in enumerate(rows):
            self.l_tree.insert("", "end", iid=str(n), values=(
                name, r.get("title") or "", service_label(r.get("url") or ""), leave_text(exp)))
        self.l_rows = rows
        self.l_count.set("%d leaving soon" % len(rows) if rows else "")
        self.l_get.state(["!disabled"] if rows else ["disabled"])
        self._resort("leaving")

    def _get_leaving(self):
        """Get them now: queue the leaving-soon list's episodes (the selected rows, or
        all of them) that aren't downloaded yet, the way each show's watch check would."""
        sel = self.l_tree.selection()
        picks = [self.l_rows[int(i)] for i in sel] if sel else list(self.l_rows)
        if not picks:
            return
        known = {i["url"] for i in self.items.values() if i["status"] in ("Queued", "Working")}
        got = archive_set()
        queued = 0
        for _exp, name, r in picks:
            if r.get("aid") in got or r["url"] in known:
                continue  # already downloaded, or already waiting in the queue
            w = next((x for x in self.watch if (x.get("name") or x["url"]) == name), None)
            o = self._watch_opts(w) if w else dict(self.opts(), archive=True, playlist=True,
                                                   watch=name, match="")
            self._enqueue(r["url"], o, label="Watch: " + name[:30])
            queued += 1
        if queued:
            self.log("Get them now: queued %d episode(s) the site drops soon." % queued)
            self._summary()
        else:
            self.log("Get them now: nothing to queue - they're downloaded or already in the queue.")

    def _watch_leaving(self, name, records):
        """What a watch check learned about a show's episodes leaving the site: one
        record per episode the site gives a leaving date for (from the check's own
        resolve details, or SBS's catalogue read). Merged by archive id so a re-check
        refreshes the dates; records whose day has passed are dropped."""
        for w in self.watch:
            if (w.get("name") or w["url"]) != name:
                continue
            now = time.time()
            got = {r["aid"]: r for r in (w.get("leaving") or [])
                   if isinstance(r, dict) and r.get("aid")
                   and isinstance(r.get("expires"), (int, float))
                   and not isinstance(r.get("expires"), bool) and r["expires"] > now}
            for r in records or []:
                if isinstance(r, dict) and r.get("aid") \
                        and isinstance(r.get("expires"), (int, float)) \
                        and not isinstance(r.get("expires"), bool) and r["expires"] > now:
                    got[r["aid"]] = r
            w["leaving"] = [got[k] for k in sorted(got, key=lambda k: got[k]["expires"])]
        save_watch_async(self.watch)  # leave the fsync to the saver thread, never the Tk thread
        self._fill_watch()

    def watch_add(self):
        url = self.w_url.get().strip()
        if not url:
            return messagebox.showinfo(APP_NAME, "Paste the show's link first.")
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        if any(w["url"] == url for w in self.watch):
            return messagebox.showinfo(APP_NAME, "That's already on the watch list.")
        name = self.w_name.get().strip() or url.rstrip("/").rsplit("/", 1)[-1].replace("-", " ").title()[:60]
        entry = {"url": url, "name": name, "match": self.w_match.get().strip(), "last": "never", "got": 0,
                 "added": time.strftime("%Y-%m-%d")}
        self.watch.append(entry)
        save_watch(self.watch)
        self._fill_watch()
        self.w_url.set(""); self.w_name.set(""); self.w_match.set("")
        self.log("Watch list: added %s" % name)
        if self.w_skip.get():
            self._watch_mark_existing(entry)

    def _watch_mark_existing(self, entry):
        """Record the episodes already out in archive.txt, so only new ones get downloaded."""
        exe = tool_path("yt-dlp")
        if not exe:
            return
        self.w_status.set("Noting the episodes already out for %s ..." % entry["name"])
        o = self.opts()

        def work():
            urls = [entry["url"]]
            show = ten_show_slug(entry["url"])
            if show:
                urls = ten_show_seasons(show, self.log) or urls
            elif is_audio_page(entry["url"]):
                urls = [find_feed(entry["url"]) or entry["url"]]
            def count():
                if not os.path.isfile(ARCHIVE_FILE):
                    return 0
                with open(ARCHIVE_FILE, encoding="utf-8", errors="replace") as fh:
                    return sum(1 for _ in fh)
            before = count()

            def mark(u):
                args = [exe, "--ignore-config", "--no-warnings", "--simulate", "--force-write-archive",
                        "--download-archive", ARCHIVE_FILE, "--yes-playlist", "--ignore-errors"] + tls_args() + plugin_args(exe)
                if o["cookies"] != "None":
                    args += ["--cookies-from-browser", o["cookies"]]
                args += split_extra(o.get("extra", ""))
                if entry.get("match"):
                    args += ["--match-filters", "title~='(?i)%s'" % re.escape(entry["match"]).replace("'", "\\'")]
                try:
                    subprocess.run(args + ["--", u], capture_output=True, timeout=1800, creationflags=NO_WINDOW)
                except (OSError, subprocess.SubprocessError) as e:
                    self.log("Couldn't list %s: %s" % (u, e))
            for u in urls:
                mark(u)
            if count() == before and not show:  # a page yt-dlp can't read: try the feed it advertises
                feed = find_feed(entry["url"])
                if feed and feed not in urls:
                    mark(feed)
            after = count()
            msg = "%s: %d episode(s) already out - only new ones will be downloaded." % (entry["name"], after - before)
            self.log("Watch list: " + msg)
            self.ui(lambda: self.w_status.set(msg))
        self.bg(work)

    def watch_remove(self):
        drop = {int(i) for i in self.w_tree.selection()}
        self.watch = [w for n, w in enumerate(self.watch) if n not in drop]
        save_watch(self.watch)
        self._fill_watch()

    def watch_check(self, rows=None, auto=False):
        todo = [self.watch[int(i)] for i in rows] if rows else list(self.watch)
        if not todo:
            if not auto:
                messagebox.showinfo(APP_NAME, "The watch list is empty - add a show first.")
            return
        known = {i["url"] for i in self.items.values() if i["status"] in ("Queued", "Working")}
        for w in todo:
            if w["url"] in known:
                continue
            o = self._watch_opts(w)
            self._enqueue(w["url"], o, label="Watch: " + (w.get("name") or "")[:30], probe=False)
            w["last"] = time.strftime("%Y-%m-%d %H:%M")
        save_watch(self.watch)
        self._fill_watch()
        write_stamp(LAST_WATCH_FILE)
        self.log("Watch list: checking %d show(s) for new episodes ..." % len(todo))
        self._summary()
        self._on_tab_seen_queue()   # sizes for the new rows, if the user is on the queue tab
        if not self.running:
            self.start()

    def _auto_watch(self):
        try:
            # the daily engine stays as it was; an entry waiting for an episode
            # whose air day has arrived gets its catch-up check on next start
            if self.watch and tool_path("yt-dlp") and not self.busy_tools and (
                    air_due(self.watch) or (self.v["watch_daily"].get()
                                            and stamp_age(LAST_WATCH_FILE) > WATCH_DAILY_GAP)):
                self.watch_check(auto=True)
        finally:
            self.root.after(3600 * 1000, self._auto_watch)

    def _auto_keys_refresh(self):
        # the banked Widevine keys get re-granted once a day at startup, so a
        # licence storm later in the day finds a warm cache instead of an aged
        # one (a cold cache is what let yesterday's storm kill the downloads)
        try:
            stamp = os.path.join(BASE_DIR, ".keys-refresh-day")
            if stamp_age(stamp) > 24 * 3600:
                def job():
                    try:
                        refresh_banked_keys(self.log)
                    finally:
                        write_stamp(stamp)
                self.bg(job)
        finally:
            self.root.after(3600 * 1000, self._auto_keys_refresh)

    def _watch_got(self, name, n):
        for w in self.watch:
            if (w.get("name") or w["url"]) == name:
                w["got"] = int(w.get("got", 0)) + n
                if n:  # a new episode landed: remember when the last one was found (task 11)
                    w["found"] = time.strftime("%Y-%m-%d %H:%M")
        save_watch(self.watch)
        self._fill_watch()

    def _watch_expect_air(self, name, held):
        """Record what a watch entry is waiting for: the next unaired episode of
        its show (|held| earliest first, from the show's own listing). No dates
        worth waiting for drops the note - old entries never had one."""
        for w in self.watch:
            if (w.get("name") or w["url"]) == name:
                if held:
                    w["expect_air"] = {"ep": held[0]["ep"], "date": held[0]["date"],
                                       "label": held[0]["label"]}
                else:
                    w.pop("expect_air", None)
        save_watch(self.watch)
        self._fill_watch()

    def _watch_hold_unaired(self, o, show_id, eps):
        """The air-time aware half of a watch check on a ThreeNow show page:
        episodes the catalogue dates after today wait instead of queueing a
        download the site can't serve yet. A manual queue (no watch name) takes
        them all, as always. -> (episodes to queue now, the note or '')."""
        name = o.get("watch")
        if not name:
            return eps, ""
        dates = threenow_air_dates(show_id, self.log)
        if not dates:
            return eps, ""  # no readable dates: exactly the old behavior
        keep, held = hold_future_episodes(eps, dates, time.strftime("%Y-%m-%d"))
        self.ui(lambda w=name, h=held: self._watch_expect_air(w, h))  # the note now says what this listing says
        if not held:
            return keep, ""
        note = expect_air_note(held)
        self.log("Watch list: %s" % note)
        return keep, note

    # ---- per-show options (1.4.1 task 11)
    def _watch_opts(self, w):
        """The options a watch entry's downloads run with: the main options, with the
        show's own quality, save folder and file naming filled in where set. A blank
        or unrecognised override falls back to the main setting."""
        o = dict(self.opts(), archive=True, playlist=True,
                 watch=w.get("name") or w["url"], match=w.get("match", ""))
        if w.get("quality") in QUALITIES:
            o["quality"] = w["quality"]
        if w.get("template") in TEMPLATES:
            o["template"] = w["template"]
        folder = (w.get("outdir") or "").strip()
        if folder:
            o["outdir"] = folder
        return o

    def _watch_save_options(self, row, quality, outdir, template):
        """Store one watch entry's own options. Blank or unrecognised values mean the
        main setting: the key is dropped. Saves the watch list and redraws the tab."""
        if not (0 <= int(row) < len(self.watch)):
            return
        w = self.watch[int(row)]
        for key, val, ok in (("quality", (quality or "").strip(), QUALITIES),
                             ("template", (template or "").strip(), TEMPLATES)):
            if val in ok:
                w[key] = val
            else:
                w.pop(key, None)
        folder = (outdir or "").strip()
        if folder:
            w["outdir"] = folder
        else:
            w.pop("outdir", None)
        save_watch(self.watch)
        self._fill_watch()
        self.log("Watch list: saved options for %s." % (w.get("name") or w["url"]))

    def _watch_dblclick(self, event):
        """Double-clicking a watch row opens its show options."""
        try:
            row = self.w_tree.identify_row(event.y)
        except Exception:
            return
        if row not in (None, ""):
            self.watch_options_dialog(row)

    def watch_options_dialog(self, row=None):
        """Show options: one watched show's own quality, save folder and file naming
        (blank = the main settings). Opened by the Watch list tab's Show options ...
        button (the selected row) or by double-clicking a row."""
        if row is None:
            sel = self.w_tree.selection()
            if not sel:
                return messagebox.showinfo(APP_NAME, "Select a show in the watch list first.")
            row = sel[0]
        try:
            row = int(row)
        except (TypeError, ValueError):
            return
        if not (0 <= row < len(self.watch)):
            return
        w = self.watch[row]
        name = w.get("name") or w["url"]
        main = "Use the main setting"
        win = tk.Toplevel(self.root)
        win.title("Show options - %s" % name)
        win.transient(self.root)
        win.resizable(False, False)
        ttk.Label(win, wraplength=520, justify="left", text=(
            "These apply when %s's episodes are downloaded from the watch list. Anything left "
            "blank or on the main setting uses the Downloads tab's options." % name)
            ).grid(row=0, column=0, columnspan=3, padx=12, pady=(12, 8), sticky="w")
        qual = tk.StringVar(value=w.get("quality") if w.get("quality") in QUALITIES else main)
        templ = tk.StringVar(value=w.get("template") if w.get("template") in TEMPLATES else main)
        folder = tk.StringVar(value=w.get("outdir") or "")
        ttk.Label(win, text="Quality").grid(row=1, column=0, padx=(12, 6), pady=4, sticky="w")
        ttk.Combobox(win, textvariable=qual, values=[main] + list(QUALITIES), state="readonly",
                     width=30).grid(row=1, column=1, columnspan=2, padx=(0, 12), pady=4, sticky="w")
        ttk.Label(win, text="File naming").grid(row=2, column=0, padx=(12, 6), pady=4, sticky="w")
        ttk.Combobox(win, textvariable=templ, values=[main] + list(TEMPLATES), state="readonly",
                     width=52).grid(row=2, column=1, columnspan=2, padx=(0, 12), pady=4, sticky="w")
        ttk.Label(win, text="Save folder").grid(row=3, column=0, padx=(12, 6), pady=4, sticky="w")
        ttk.Entry(win, textvariable=folder, width=44).grid(row=3, column=1, padx=(0, 6), pady=4, sticky="we")

        def pick():
            d = filedialog.askdirectory(parent=win,
                                        initialdir=folder.get() or self.opts().get("outdir") or BASE_DIR)
            if d:
                folder.set(d)

        ttk.Button(win, text="Browse ...", command=pick).grid(row=3, column=2, padx=(0, 12), pady=4)
        ttk.Label(win, foreground="#888", text="Blank = the main save folder").grid(
            row=4, column=1, sticky="w", padx=(2, 0))

        def save():
            self._watch_save_options(row, "" if qual.get() == main else qual.get(),
                                     folder.get(), "" if templ.get() == main else templ.get())
            win.destroy()

        b = ttk.Frame(win)
        b.grid(row=5, column=0, columnspan=3, pady=12)
        ttk.Button(b, text="Save", command=save).pack(side="left", padx=4)
        ttk.Button(b, text="Cancel", command=win.destroy).pack(side="left", padx=4)
        win.bind("<Return>", lambda ev: save())
        win.bind("<Escape>", lambda ev: win.destroy())

    # ---- settings window
