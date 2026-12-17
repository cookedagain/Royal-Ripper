"""The episode picker."""
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog




from ripper.library import leaves_cell, list_entries
from ripper.paths import APP_NAME
from ripper.tools import tool_path
class PickMixin:
    def pick_clicked(self, url=None):
        lines = [] if url else [l.strip() for l in self.urls.get("1.0", "end").splitlines() if l.strip()]
        url = url or (lines[0] if lines else None) or simpledialog.askstring(
            "Pick episodes", "Paste a season, show, playlist, podcast or iView channel link:", parent=self.root)
        if not url:
            return
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        exe = tool_path("yt-dlp")
        if not exe:
            return messagebox.showinfo(APP_NAME, "yt-dlp isn't set up yet - give it a moment and try again.")
        if lines:
            self.urls.delete("1.0", "2.0")
        o = self.opts()
        self.status.set("Reading the episode list ...")
        self.log("Reading the episode list for %s ..." % url)

        def work():
            try:
                entries = list_entries(exe, url, o, self.log)
            except Exception as e:
                self.ui(lambda e=e: (self.status.set("Ready"), messagebox.showerror(
                    APP_NAME, "Couldn't read the episodes on that page:\n\n%s" % e)))
                return
            self.ui(lambda: (self._summary(), self._pick_window(url, entries, o)))
        self.bg(work)

    def _pick_window(self, url, entries, o):
        if not entries:
            return messagebox.showinfo(APP_NAME, "No episodes found on that page. Paste it into the box and "
                                                 "press Add to queue to download it normally.")
        win = tk.Toplevel(self.root)
        win.title("Pick episodes - %d found" % len(entries))
        self._fit_geometry(win, 760, 520)
        r = ttk.Frame(win)
        r.pack(fill="x", padx=10, pady=(10, 4))
        ttk.Label(r, text="Show only titles containing").pack(side="left")
        flt = tk.StringVar()
        ttk.Entry(r, textvariable=flt, width=24).pack(side="left", padx=6)
        count = tk.StringVar()
        ttk.Label(r, textvariable=count).pack(side="right")
        f = ttk.Frame(win)
        f.pack(fill="both", expand=True, padx=10, pady=4)
        tv = ttk.Treeview(f, columns=("pick", "s", "e", "leaves", "title"), show="headings", selectmode="extended")
        for cid, text, w, anchor in (("pick", "Get", 40, "center"), ("s", "Season", 60, "center"),
                                     ("e", "Ep", 60, "center"), ("leaves", "Leaves", 110, "w"),
                                     ("title", "Title", 440, "w")):
            tv.heading(cid, text=text)
            tv.column(cid, width=w, anchor=anchor, stretch=cid == "title")
        sb = ttk.Scrollbar(f, command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        picked = set(range(len(entries)))
        shown = []
        TICK, NO = "\u2611", "\u2610"

        def fill():
            tv.delete(*tv.get_children())
            term = flt.get().strip().lower()
            shown[:] = []
            for n, e in enumerate(entries):
                if term and term not in str(e["title"]).lower():
                    continue
                shown.append(n)
                ep = e.get("episode", "")
                tv.insert("", "end", iid=str(n), values=(TICK if n in picked else NO, e.get("season", ""),
                                                          "" if ep == "show" else ep, leaves_cell(e), e["title"]))
            count.set("%d of %d ticked" % (len(picked), len(entries)))

        def toggle(event=None, rows=None):
            for iid in rows or tv.selection():
                n = int(iid)
                picked.symmetric_difference_update({n})
                tv.set(iid, "pick", TICK if n in picked else NO)
            count.set("%d of %d ticked" % (len(picked), len(entries)))

        def click(event):
            iid = tv.identify_row(event.y)
            if iid and tv.identify_column(event.x) == "#1":
                toggle(rows=[iid])
                return "break"

        def set_all(on):
            if on:
                picked.update(shown)
            else:
                picked.difference_update(shown)
            fill()

        def add():
            n_added = 0
            for n, e in enumerate(entries):
                if n not in picked:
                    continue
                opts = dict(o, playlist=e.get("episode") == "show" or bool(e.get("items")), items=e.get("items", ""))
                self._enqueue(e["url"], opts)
                n_added += 1
            self.log("Added %d picked item(s) from %s" % (n_added, url))
            self.save_settings()
            self._summary()
            win.destroy()
        flt.trace_add("write", lambda *a: fill())
        tv.bind("<Button-1>", click)
        tv.bind("<space>", toggle)
        tv.bind("<Double-1>", lambda ev: toggle(rows=[tv.identify_row(ev.y)]) if tv.identify_row(ev.y) else None)
        b = ttk.Frame(win)
        b.pack(fill="x", padx=10, pady=(4, 10))
        ttk.Button(b, text="Tick all shown", command=lambda: set_all(True)).pack(side="left")
        ttk.Button(b, text="Untick all shown", command=lambda: set_all(False)).pack(side="left", padx=6)
        ttk.Label(b, foreground="#888", text="Click a box (or press Space) to tick / untick").pack(side="left", padx=8)
        ttk.Button(b, text="Add ticked to queue", command=add).pack(side="right")
        ttk.Button(b, text="Cancel", command=win.destroy).pack(side="right", padx=6)
        fill()

    # ---- live recording
