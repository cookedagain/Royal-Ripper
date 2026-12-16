"""The gaps finder: which of a show's episodes the folder on disk doesn't hold yet.
The folder is only ever read - nothing in it is moved, renamed or deleted."""
import os
import tkinter as tk
from tkinter import ttk, messagebox, filedialog




from ripper.library import disk_episodes, gaps_mismatch, gaps_missing, list_entries
from ripper.paths import APP_NAME
from ripper.tools import tool_path
class GapsMixin:
    def gaps_clicked(self, url=None):
        win = tk.Toplevel(self.root)
        win.title("Find missing episodes")
        self._fit_geometry(win, 640, 170)
        watch = list(getattr(self, "watch", None) or [])
        by_name = {}
        for w in watch:
            label = w.get("name") or w.get("url") or ""
            if label and label not in by_name:
                by_name[label] = w.get("url", "")

        r = ttk.Frame(win)
        r.pack(fill="x", padx=10, pady=(10, 4))
        ttk.Label(r, text="Show:").pack(side="left")
        show = tk.StringVar(value=url or "")
        ttk.Combobox(r, textvariable=show, values=list(by_name), width=48).pack(side="left", padx=6)
        status = tk.StringVar()
        ttk.Label(win, textvariable=status).pack(anchor="w", padx=10)

        r2 = ttk.Frame(win)
        r2.pack(fill="x", padx=10, pady=4)
        ttk.Label(r2, text="Folder:").pack(side="left")
        folder = tk.StringVar()
        ttk.Entry(r2, textvariable=folder, width=46).pack(side="left", padx=6, fill="x", expand=True)

        def browse():
            got = filedialog.askdirectory(parent=win, title="Which folder holds this show?",
                                          initialdir=folder.get() or None)
            if got:
                folder.set(got)

        ttk.Button(r2, text="Browse ...", command=browse).pack(side="left")
        ttk.Label(win, text="Your folder is only read - nothing in it is moved, renamed or "
                            "deleted. Pick a show from your watch list, paste its link, or "
                            "find one on the Search tab.").pack(anchor="w", padx=10, pady=(2, 6))

        def find():
            picked = show.get().strip()
            url = by_name.get(picked, picked)
            if not url:
                messagebox.showinfo(APP_NAME, "Pick a show from your watch list or paste its link.",
                                    parent=win)
                return
            if not url.lower().startswith(("http://", "https://")):
                url = "https://" + url
            where = folder.get().strip()
            if not where or not os.path.isdir(where):
                messagebox.showinfo(APP_NAME, "Choose the folder to check first.", parent=win)
                return
            exe = tool_path("yt-dlp")
            if not exe:
                messagebox.showinfo(APP_NAME, "yt-dlp isn't set up yet - give it a moment and "
                                              "try again.", parent=win)
                return
            o = self.opts()
            status.set("Reading the episode list and the folder ...")
            self.log("Gaps: checking %s against %s ..." % (url, where))

            def work():
                try:
                    entries = list_entries(exe, url, o, self.log)
                except Exception as e:
                    self.ui(lambda e=e: (status.set("Ready"), messagebox.showerror(
                        APP_NAME, "Couldn't read the episodes on that page:\n\n%s" % e, parent=win)))
                    return
                disk = disk_episodes(where, self.log)
                missing, had, unmatched = gaps_missing(entries, disk)
                self.ui(lambda: (status.set("Ready"),
                                 self._gaps_result(win, url, where, entries, missing, had,
                                                   unmatched, len(disk), o)))
            self.bg(work)

        b = ttk.Frame(win)
        b.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(b, text="Find the gaps", command=find).pack(side="left")

    def _gaps_result(self, win, url, folder, entries, missing, had, unmatched, files, o):
        for c in win.winfo_children():
            c.destroy()
        win.title("Missing episodes - %d of %d" % (len(missing), len(entries)))
        tail = os.path.basename(os.path.normpath(folder)) or folder
        head = ("%d of the %d listed episodes aren't in %s" % (len(missing), len(entries), tail)
                if len(missing) != len(entries) or len(entries) == 1 else
                "None of the %d listed episodes are in %s" % (len(entries), tail))
        if not entries:
            head = "No episodes were listed for %s" % url
        ttk.Label(win, text=head).pack(anchor="w", padx=10, pady=(10, 2))
        warn = ""
        if gaps_mismatch(missing, entries, unmatched, files):
            warn = "Your files and the site number episodes differently - check before adding"
            ttk.Label(win, text=warn).pack(anchor="w", padx=10)
        if unmatched:
            ttk.Label(win, text="%d file name(s) in the folder didn't match any listed episode."
                      % unmatched).pack(anchor="w", padx=10)
        if missing:
            r = ttk.Frame(win)
            r.pack(fill="x", padx=10, pady=(4, 2))
            ttk.Label(r, text="Show only titles containing").pack(side="left")
            flt = tk.StringVar()
            ttk.Entry(r, textvariable=flt, width=24).pack(side="left", padx=6)
            count = tk.StringVar()
            ttk.Label(r, textvariable=count).pack(side="right")
            have = tk.BooleanVar(value=False)
            f = ttk.Frame(win)
            f.pack(fill="both", expand=True, padx=10, pady=4)
            tv = ttk.Treeview(f, columns=("pick", "s", "e", "title", "by"), show="headings",
                              selectmode="extended")
            for cid, text, w, anchor in (("pick", "Get", 40, "center"), ("s", "Season", 60, "center"),
                                         ("e", "Ep", 60, "center"), ("title", "Title", 360, "w"),
                                         ("by", "Matched by", 90, "w")):
                tv.heading(cid, text=text)
                tv.column(cid, width=w, anchor=anchor, stretch=cid == "title")
            sb = ttk.Scrollbar(f, command=tv.yview)
            tv.configure(yscrollcommand=sb.set)
            tv.pack(side="left", fill="both", expand=True)
            sb.pack(side="right", fill="y")
            # the mismatch warning leaves everything unticked - the list can't be trusted
            picked = set() if warn else set(range(len(missing)))
            all_rows = ([{"kind": "missing", "n": n, "entry": e, "by": ""}
                         for n, e in enumerate(missing)] +
                        [{"kind": "had", "n": -1, "entry": h["entry"], "by": h["by"]} for h in had])
            shown = []
            TICK, NO, HAD = "\u2611", "\u2610", "\u2713"

            def fill():
                tv.delete(*tv.get_children())
                term = flt.get().strip().lower()
                shown[:] = []
                for n, row in enumerate(all_rows):
                    if row["kind"] == "had" and not have.get():
                        continue
                    e = row["entry"]
                    if term and term not in str(e["title"]).lower():
                        continue
                    shown.append(n)
                    tick = HAD if row["kind"] == "had" else (TICK if row["n"] in picked else NO)
                    tv.insert("", "end", iid=str(n),
                              values=(tick, e.get("season", ""),
                                      "" if e.get("episode") == "show" else e.get("episode", ""),
                                      e["title"], row["by"]))
                count.set("%d of %d ticked" % (len(picked), len(missing)))

            def toggle(event=None, rows_sel=None):
                for iid in rows_sel or tv.selection():
                    row = all_rows[int(iid)]
                    if row["kind"] != "missing":
                        continue
                    picked.symmetric_difference_update({row["n"]})
                    tv.set(iid, "pick", TICK if row["n"] in picked else NO)
                count.set("%d of %d ticked" % (len(picked), len(missing)))

            def click(event):
                iid = tv.identify_row(event.y)
                if iid and tv.identify_column(event.x) == "#1":
                    toggle(rows_sel=[iid])
                    return "break"

            def add():
                n_added = 0
                for n, e in enumerate(missing):
                    if n not in picked:
                        continue
                    opts = dict(o, playlist=bool(e.get("items")), items=e.get("items", ""))
                    self._enqueue(e["url"], opts)
                    n_added += 1
                self.log("Gaps: added %d missing episode(s) from %s" % (n_added, url))
                self.save_settings()
                self._summary()
                win.destroy()

            flt.trace_add("write", lambda *a: fill())
            tv.bind("<Button-1>", click)
            tv.bind("<space>", toggle)
            ttk.Checkbutton(r, text="Show what I have", variable=have, command=fill).pack(side="right")
            b = ttk.Frame(win)
            b.pack(fill="x", padx=10, pady=(4, 10))
            ttk.Button(b, text="Add to queue", command=add).pack(side="left")
            win._gaps_tv = tv
            win._gaps_warn = warn
            win._gaps_have = have
            win._gaps_fill = fill
            fill()
        else:
            b = ttk.Frame(win)
            b.pack(fill="x", padx=10, pady=(4, 10))
            win._gaps_tv = None
            win._gaps_warn = warn
            win._gaps_have = None
        ttk.Button(b, text="Done", command=win.destroy).pack(side="right")
