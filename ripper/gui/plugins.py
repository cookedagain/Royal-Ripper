"""The plugins tab: catalogue, install, update, remove."""
import os
import json
import tkinter as tk
from tkinter import ttk, messagebox




import shutil
from ripper.paths import APP_NAME, BUNDLED_PLUGIN_SOURCE, CACHE_MAX_AGE, GITHUB_API, PLUGIN_DIR
from ripper.plugins import fetch_catalog, gh_json, install_plugin, installed_plugins, load_catalog_cache, parse_repo
from ripper.tools import open_path, open_url
class PluginsMixin:
    def _build_plugins_tab(self):
        page = ttk.Frame(self.tabs)
        self.tabs.add(page, text="  Plugins  ")
        pad = {"padx": 8, "pady": 4}
        r = ttk.Frame(page); r.pack(fill="x", **pad)
        ttk.Label(r, text="Filter").pack(side="left")
        self.p_term = tk.StringVar()
        ttk.Entry(r, textvariable=self.p_term, width=30).pack(side="left", padx=4)
        self.p_term.trace_add("write", lambda *a: self._show_catalog())
        ttk.Button(r, text="Refresh list from GitHub", command=self.catalog_refresh).pack(side="right")
        self.tabs.bind("<<NotebookTabChanged>>", self._tab_changed)

        f = ttk.Frame(page); f.pack(fill="both", expand=True, **pad)
        self.p_tree = ttk.Treeview(f, columns=[c[0] for c in self.PCOLS], show="headings", height=10,
                                   selectmode="browse")
        for cid, text, width in self.PCOLS:
            self.p_tree.heading(cid, text=text)
            self.p_tree.column(cid, width=width, anchor="center" if cid in ("have", "stars", "updated") else "w",
                               stretch=cid == "desc")
        sb = ttk.Scrollbar(f, command=self.p_tree.yview)
        self.p_tree.configure(yscrollcommand=sb.set)
        self.p_tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.p_tree.bind("<Double-1>", lambda ev: self.plugin_open_page())

        r = ttk.Frame(page); r.pack(fill="x", **pad)
        ttk.Button(r, text="Install selected", command=self.plugin_install_selected).pack(side="left")
        ttk.Button(r, text="View on GitHub", command=self.plugin_open_page).pack(side="left", padx=4)
        self.p_status = tk.StringVar(value="")
        ttk.Label(r, textvariable=self.p_status).pack(side="left", padx=8)

        r = ttk.Frame(page); r.pack(fill="x", **pad)
        ttk.Label(r, text="Or install from GitHub URL / owner/repo").pack(side="left")
        self.p_url = tk.StringVar()
        ttk.Entry(r, textvariable=self.p_url).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(r, text="Install", command=self.plugin_install_url).pack(side="left")

        inst = ttk.LabelFrame(page, text="Installed (loaded automatically by yt-dlp)")
        inst.pack(fill="x", **pad)
        self.p_inst = ttk.Treeview(inst, columns=("folder", "repo", "date"), show="headings", height=5)
        for cid, text, width in (("folder", "Folder", 300), ("repo", "Source", 300), ("date", "Installed", 100)):
            self.p_inst.heading(cid, text=text)
            self.p_inst.column(cid, width=width, anchor="w")
        self.p_inst.pack(side="left", fill="x", expand=True, padx=6, pady=6)
        b = ttk.Frame(inst); b.pack(side="right", fill="y", padx=6, pady=6)
        ttk.Button(b, text="Update", command=self.plugin_update).pack(fill="x")
        ttk.Button(b, text="Remove", command=self.plugin_remove).pack(fill="x", pady=4)
        ttk.Button(b, text="Open folder", command=self.plugin_open_folder).pack(fill="x")

        ttk.Label(page, foreground="#a40", wraplength=940, justify="left", text=(
            "Plugins are third-party Python code that runs on this PC with your permissions. "
            "Check the repository before installing anything you don't recognise.")
        ).pack(fill="x", padx=8, pady=(0, 6))

    def _tab_changed(self, event=None):
        """First visit to the Plugins tab: show the saved list, re-scan GitHub if it's stale."""
        if self.tabs.index("current") != 1 or self.catalog or self.catalog_loading:
            return
        self.catalog, age = load_catalog_cache()
        self._show_catalog()
        if age is None or age > CACHE_MAX_AGE:
            self.catalog_refresh()

    def catalog_refresh(self):
        if self.catalog_loading:
            return
        self.catalog_loading = True
        self.p_status.set("Scanning GitHub for plugins ...")
        self._bg(lambda: fetch_catalog(self.log), ("plugin_results",))

    def _show_catalog(self):
        words = self.p_term.get().lower().split()
        have = {repo.lower() for _, repo, _ in installed_plugins()}
        self.p_tree.delete(*self.p_tree.get_children())
        self.plugin_rows = {}
        for row in self.catalog:
            text = (row["full_name"] + " " + row["desc"]).lower()
            if all(w in text for w in words):
                iid = self.p_tree.insert("", "end", values=(
                    "\u2713" if row["full_name"].lower() in have else "", row["full_name"],
                    row["stars"], row["updated"], row["desc"]))
                self.plugin_rows[iid] = row
        if not self.catalog_loading:
            self.p_status.set("%d of %d plugins shown. Double-click to read about one."
                              % (len(self.plugin_rows), len(self.catalog)))
        self._resort("plugins")

    def _selected_row(self):
        sel = self.p_tree.selection()
        return self.plugin_rows.get(sel[0]) if sel else None

    def plugin_open_page(self):
        row = self._selected_row()
        if row:
            open_url(row["url"])

    def plugin_install_selected(self):
        row = self._selected_row()
        if row:
            self._plugin_install(row["full_name"], row["branch"])

    def plugin_install_url(self):
        full = parse_repo(self.p_url.get())
        if not full:
            return messagebox.showwarning(APP_NAME, "Enter a GitHub repo URL or owner/repo.")
        self._plugin_install(full, None)

    def _plugin_install(self, full_name, branch, ask=True):
        if self.running:
            return messagebox.showinfo(APP_NAME, "Wait for downloads to finish first.")
        if ask and not messagebox.askyesno(
                APP_NAME, "This downloads and runs code written by %s. Royal Ripper hasn't "
                          "checked it. Only install plugins you trust."
                          % full_name.split("/")[0], icon="warning", default="no"):
            return
        self.p_status.set("Installing %s ..." % full_name)
        self._bg(lambda: install_plugin(full_name, branch, self.log), ("plugin_installed", full_name))

    def _selected_installed(self):
        sel = self.p_inst.selection()
        return self.p_inst.item(sel[0], "values") if sel else None

    def plugin_update(self):
        v = self._selected_installed()
        if not v:
            return
        if v[1] == BUNDLED_PLUGIN_SOURCE:
            return messagebox.showinfo(
                APP_NAME, "%s is built in - it came with Royal Ripper, so it's updated when "
                          "Royal Ripper is. There's nothing to update it from here." % v[0])
        if "/" not in v[1]:
            return messagebox.showinfo(APP_NAME, "That one didn't come from GitHub, so there's nothing to update it from.")
        full = v[1]
        src = {}
        try:
            with open(os.path.join(PLUGIN_DIR, v[0], "source.json"), encoding="utf-8") as f:
                src = json.load(f)
        except (OSError, ValueError):
            pass
        old, branch = src.get("commit") or "", src.get("branch") or None
        new = ""
        if branch:
            try:
                new = (gh_json("%s/repos/%s/commits/%s" % (GITHUB_API, full, branch)) or {}).get("sha") or ""
            except Exception:
                pass
        if new and old and new != old:
            msg = ("Update %s?\n\nInstalled commit:  %s\nLatest commit:   %s\n\n"
                   "Compare the two:\nhttps://github.com/%s/compare/%s...%s"
                   % (full, old[:12], new[:12], full, old[:12], new[:12]))
        elif new and not old:
            msg = ("Update %s?\n\nThe installed copy isn't pinned to a commit (installed by an "
                   "older version).\nLatest commit: %s" % (full, new[:12]))
        else:
            msg = ("Update %s? The latest commit couldn't be looked up just now - it will be "
                   "installed as whatever the branch is at when it downloads." % full)
        if not messagebox.askyesno(APP_NAME, msg, icon="warning", default="no"):
            return
        self._plugin_install(full, branch, ask=False)

    def plugin_remove(self):
        v = self._selected_installed()
        if v and not self.running and messagebox.askyesno(APP_NAME, "Remove plugin %s?" % v[0]):
            shutil.rmtree(os.path.join(PLUGIN_DIR, v[0]), ignore_errors=True)
            self.refresh_installed()
            self._show_catalog()

    def plugin_open_folder(self):
        os.makedirs(PLUGIN_DIR, exist_ok=True)
        open_path(PLUGIN_DIR)

    def refresh_installed(self):
        self.p_inst.delete(*self.p_inst.get_children())
        for row in installed_plugins():
            self.p_inst.insert("", "end", values=row)
        self._resort("installed")

    def _plugin_msg(self, msg):
        result, err = msg[-2], msg[-1]
        if msg[0] == "plugin_results":
            self.catalog_loading = False
            if err:
                self.p_status.set("Couldn't reach GitHub (%s)%s" % (
                    err, " - showing the saved list." if self.catalog else ""))
                return
            self.catalog = result
            self._show_catalog()
        else:
            self.refresh_installed()
            self._show_catalog()
            if err:
                self.p_status.set("Install failed")
                self.log("Plugin install failed (%s): %s" % (msg[1], err))
                messagebox.showerror(APP_NAME, "Couldn't install %s:\n\n%s" % (msg[1], err))
            else:
                self.p_status.set("Installed %s" % msg[1])

    # ---- dark mode
    DARK = {"bg": "#1f2023", "fg": "#e6e6e6", "field": "#2a2b2f", "button": "#33353a", "hover": "#41444b",
            "select": "#3d5a80", "border": "#45474d", "accent": "#7fb2f0", "muted": "#8a8d93"}

