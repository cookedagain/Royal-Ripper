"""The Ripper window: build, layout, theme, DPI, the log box and the pumps."""
import json
import os
import queue as queue_mod
import re
import shutil
import ripper
import sys
import threading
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog
from ripper.jobs import keeps_item_line, notify, save_queue_async, set_titlebar_dark
from ripper.library import flush_history, load_history, load_watch
from ripper.logs import is_noisy_warning
from ripper.net import set_proxies
from ripper.nz import set_nz_proxy
from ripper.paths import APP_NAME, AUDIO_FORMATS, BASE_DIR, BROWSERS, CONTAINERS, FRAGMENTS, IS_WIN, LOG_DIR, MIGRATION_NOTES, MIN_QUALITIES, NFO_STYLES, PARALLEL, PRESET_KEYS, QUALITIES, SETTINGS_FILE, TEMPLATES, VERSION, load_settings, subs_explainer, write_atomic
from ripper.sites import SEARCH_CHANNELS, _sweep_login_configs, supported_link
from ripper.tools import APP_FILE, auto_assign_engines, open_path, open_url, stale_exe_note, tool_path
from ripper.update import APP_REPO_URL, APP_UPDATE_DIR, finish_pending_update, restore_rollback_settings


# The three actions that live at the bottom of the Presets dropdown (Task 6) -
# picking any other name in the list applies that preset instead.
PRESET_ACTIONS = ("Save current options as ...", "Rename", "Delete")

_SETTINGS_SAVER = None


def _settings_saver():
    """The settings saver for off-thread saves (heading-sort clicks); replaced
    after close_all, like the queue and history savers."""
    global _SETTINGS_SAVER
    if _SETTINGS_SAVER is None or _SETTINGS_SAVER.is_closed():
        from ripper.saver import SAVE_INTERVAL, Saver
        _SETTINGS_SAVER = Saver(lambda text: write_atomic(SETTINGS_FILE, text),
                                interval=SAVE_INTERVAL, name="settings-saves",
                                label="your settings")
    return _SETTINGS_SAVER

# The main window's keyboard shortcuts (1.4.1 task 7): the bind sequence, the method
# that handles it, the key's plain name and what it does. Bound on the top window, so
# they work wherever the focus is; Ctrl+V steps aside while any text box has the
# focus, and Delete only acts while the queue list itself has the focus. Help >
# Keyboard shortcuts lists the same rows (KEYHELP, which adds the queue tree's own
# Ctrl+Up / Ctrl+Down row moves from task 4).
KEYBINDS = (
    ("<Control-v>", "_key_paste", "Ctrl+V", "Paste the clipboard into the links box"),
    ("<Control-Return>", "_key_add", "Ctrl+Enter", "Add the links box to the queue"),
    ("<Delete>", "_key_delete", "Delete",
     "Remove the selected queue rows - asks first when one is still running"),
    ("<Control-f>", "_key_history_search", "Ctrl+F", "Search in History"),
    ("<F5>", "_key_watch_check", "F5", "Check the watch list now"),
    ("<Control-comma>", "_key_settings", "Ctrl+,", "Open Settings"),
)
KEYHELP = tuple((key, does) for _seq, _name, key, does in KEYBINDS) + (
    ("Ctrl+Up / Ctrl+Down", "Move the selected queue rows up / down"),
)

# Remember the layout (1.4.1 task 8): the main window's tables as (settings key,
# tree attribute). Every table remembers its column widths; every table but the
# queue also gets a sort hook - the queue's row order IS the download order
# (task 4's Move up / Move down), so its headings don't sort it.
LAYOUT_TABLES = (("queue", "tree"), ("history", "h_tree"), ("watch", "w_tree"),
                 ("leaving", "l_tree"), ("plugins", "p_tree"), ("installed", "p_inst"))
SORT_TABLES = tuple((name, attr) for name, attr in LAYOUT_TABLES if name != "queue")
SORT_ATTRS = dict(LAYOUT_TABLES)


def clamped_geometry(w, h, x, y, sw, sh, margin=100):
    """Pull a saved window back where it can be seen (the app travels on USB sticks,
    and the monitor it was saved on may not exist any more): the size never grows
    past the screen, and the position keeps at least `margin` pixels of the window
    inside it on each edge that is out of range."""
    w = max(1, min(int(w), int(sw)))
    h = max(1, min(int(h), int(sh)))
    x = min(max(int(x), margin - w), int(sw) - margin)
    y = min(max(int(y), 0), int(sh) - margin)
    return w, h, x, y


def _monitor_at(px, py):
    """The handle of the monitor holding a point, or None when no real monitor does
    (MONITOR_DEFAULTTONULL) - a saved window whose monitor is gone answers None."""
    if not IS_WIN:
        return None
    try:
        import ctypes

        class _PT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        return ctypes.windll.user32.MonitorFromPoint(_PT(int(px), int(py)), 0) or None
    except Exception:
        return None


class WindowMixin:
    def __init__(self, root):
        self.root = root
        root.title("%s v%s" % (APP_NAME, VERSION))
        # Size for the monitor the window is actually on (not just the primary), scaled by
        # that monitor's own Windows scaling and resolution, clamped to fit (see ui_scale).
        self._display_after = None
        sw, sh = _screen_for_window(root)
        mon = _monitor_of_window(root)
        dpi = _monitor_dpi_scale(mon)
        if dpi is None:
            dpi = _system_dpi_scale()
        self._display_state = (mon, round(dpi, 3))
        self.ui_scale = ui_scale(root, sh, dpi=dpi)
        w, h = _window_size(self.ui_scale, sw, sh)
        root.geometry("%dx%d" % (w, h))
        root.minsize(min(int(820 * self.ui_scale), w), min(int(600 * self.ui_scale), h))
        # one-line scaling diagnostic (overwritten each start) so display sizing can be checked
        # - only when the RR_SCALING_DEBUG env var is on (F0-3: every start used to drop
        # this dev file in the app folder)
        if os.environ.get("RR_SCALING_DEBUG"):
            write_scaling_debug(BASE_DIR, root, sw, sh, dpi, self.ui_scale, w, h)
        # follow the window to another monitor with different scaling (laptop <-> desktop),
        # and Windows scaling changes made while running
        root.bind("<Configure>", self._on_root_configure, add="+")
        self.q = queue_mod.Queue()
        self.items = {}          # iid -> {"url", "opts", "status"}
        self.proc = None
        self.running = False
        self.stop_flag = False
        self.busy_tools = False
        self.plugin_rows = {}    # tree iid -> repo row
        self.cert_failed = False
        self.catalog = []        # every plugin from the last GitHub scan
        self.catalog_loading = False
        self.login = None        # (username, password) for this session only - never saved
        self.site_logins = {}    # site -> (email, password) entered without "remember"
        self._sort_state = {}    # table -> (column, descending) the user sorted by
        self._sort_labels = {}   # table -> {column: heading text without the sort arrow}
        self._clip_bar_showing = None  # the link the slim offer bar holds right now
        self._clip_declined = None     # the link said no to - this session only, never saved
        self.item_lines = None   # error/warning lines from the item being downloaded
        self.settings_win = None
        self.wizard_win = None   # the first-run setup wizard's window while it's open
        self.live_procs = {}     # iid -> running live recording process
        self.live_stop = set()
        self.run_stats = {"done": 0, "failed": 0, "new": []}
        self.history = load_history()
        self.watch = load_watch()

        restore_rollback_settings(MIGRATION_NOTES.append)  # after a roll-back: bring newer settings back
        s = load_settings()
        self.v = {k: (tk.BooleanVar(value=val) if isinstance(val, bool) else tk.StringVar(value=val))
                  for k, val in s.items()}
        # The save folder's volume serial, recorded the last time the folder was used, so
        # a different stick that takes the same drive letter is caught before the app
        # writes to it (see QueueMixin._save_folder_problem). Not widgets: folded out of
        # self.v here and back in by opts().
        self._save_serial = None
        self._save_serial_path = ""
        try:
            serial = self.v.pop("outdir_serial", None)
            path = self.v.pop("outdir_serial_path", None)
            if serial is not None and path is not None and path.get() == s.get("outdir"):
                self._save_serial = int(serial.get())
                self._save_serial_path = path.get()
        except (AttributeError, TypeError, ValueError):
            pass
        set_proxies(s.get("proxies", ""))
        set_nz_proxy(s.get("nz_proxy", ""))
        ripper.net.set_use_system_certs(s.get("syscerts"))
        ripper.net.set_doh_fallback(s.get("doh_fallback", True))  # Work around blocked DNS
        ripper.net.set_doh_log(self.log)
        from ripper.saver import set_save_log
        set_save_log(self.log)  # a failed settings/watch/queue save says so once, in the log
        ripper.paths.set_use_nightly(s.get("nightly"))
        if ripper.paths.SWITCH_TO_NIGHTLY:
            self.save_settings()
        self._build()
        self._mode_changed()
        self.root.bind_class("Toplevel", "<Map>", self._on_toplevel_map, add="+")
        self.apply_theme()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self._pump)
        root.after(300, self._check_tools)
        finish_pending_update(self.log)   # say whether the last update finished, and tidy its marker
        shutil.rmtree(APP_UPDATE_DIR, ignore_errors=True)  # anything the resolver left behind
        root.after(30000, self._auto_app_check)
        root.after(45000, self._auto_keys_refresh)
        auto_assign_engines(self.log)
        note = stale_exe_note()
        if note:
            root.after(600, lambda: (self.log(note), messagebox.showwarning(APP_NAME, note)))
        while MIGRATION_NOTES:  # one-time settings migrations this version applied on first start
            self.log(MIGRATION_NOTES.pop(0))
        self.refresh_installed()
        try:
            self._restore_queue()
        except Exception as e:
            self.log("Couldn't restore last time's queue: %s" % e)
        try:
            self._install_layout()
        except Exception as e:
            self.log("Couldn't put last time's layout back: %s" % e)

    # ---- display scaling (the window follows the screen it is on)
    def _on_root_configure(self, event):
        # <Configure> also fires for every child widget, and continuously while dragging:
        # debounce, and only look at the window itself
        if event.widget is not self.root:
            return
        if self._display_after is not None:
            self.root.after_cancel(self._display_after)
        self._display_after = self.root.after(350, self._recheck_display)

    def _recheck_display(self):
        """The window settled after a move/resize: if it is on a different monitor now, or
        that monitor's Windows scaling changed, re-fit the fonts and the window to it."""
        self._display_after = None
        root = self.root
        try:
            mon = _monitor_of_window(root)
            dpi = _monitor_dpi_scale(mon) if mon else None
            if dpi is None:
                dpi = _system_dpi_scale()
            sw, sh = _screen_for_window(root)
        except Exception:
            return
        state = (mon, round(dpi, 3))
        if state == self._display_state:
            return
        self._display_state = state
        self.ui_scale = ui_scale(root, sh, dpi=dpi)
        if root.state() == "zoomed":  # maximised: the fonts follow, the window stays put
            return
        w, h = _window_size(self.ui_scale, sw, sh)
        root.geometry("%dx%d" % (w, h))
        root.minsize(min(int(820 * self.ui_scale), w), min(int(600 * self.ui_scale), h))

    def _fit_geometry(self, win, w, h):
        """Size a dialog for this display: design pixels x UI scale, clamped to the screen."""
        s = self.ui_scale
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        win.geometry("%dx%d" % (max(min(int(w * s), int(sw * 0.94)), 420),
                                max(min(int(h * s), int(sh * 0.90)), 260)))

    # ---- layout
    def _build(self):
        pad = {"padx": 8, "pady": 4}
        menu = tk.Menu(self.root)
        tools = tk.Menu(menu, tearoff=0)
        tools.add_command(label="Settings ...", command=self.settings_dialog)
        tools.add_command(label="Run setup again", command=self.first_run_wizard)
        tools.add_command(label="Sign in to a site ...", command=self.signin_dialog)
        tools.add_command(label="Per-site proxies ...", command=self.proxies_dialog)
        tools.add_command(label="Make a problem report", command=self.report_problem)
        tools.add_command(label="Test all channels ...", command=self.selftest_dialog)
        tools.add_command(label="Site status ...", command=self.status_dialog)
        tools.add_command(label="App checkup ...", command=self.checkup_dialog)
        tools.add_command(label="Check the installation", command=self.install_check)
        tools.add_command(label="Sign-in status ...", command=self.signin_status_dialog)
        tools.add_command(label="Antivirus helper ...", command=lambda: self.antivirus_dialog())
        tools.add_separator()
        tools.add_command(label="Record live TV ...", command=self.live_dialog)
        tools.add_command(label="Pick episodes from a season / feed ...", command=self.pick_clicked)
        tools.add_command(label="Find missing episodes ...", command=self.gaps_clicked)
        tools.add_command(label="Update yt-dlp now", command=self.update_ytdlp)
        tools.add_command(label="Update all the other tools now", command=lambda: self._auto_tool_update(force=True))
        tools.add_command(label="Check for a %s update" % APP_NAME, command=lambda: self._auto_app_check(force=True))
        tools.add_command(label="Install a different version ...", command=self.rollback_dialog)
        tools.add_command(label="Diagnose a URL ...", command=self.diagnose_clicked)
        tools.add_command(label="Site login for this session (email + password) ...", command=self.login_dialog)
        tools.add_command(label="Site engines (custom yt-dlp builds) ...", command=self.engines_dialog)
        tools.add_separator()
        tools.add_command(label="Build %s ..." % APP_FILE, command=self.build_exe_clicked,
                          state="disabled" if getattr(sys, "frozen", False) else "normal")
        tools.add_command(label="Export my setup ...", command=self.export_clicked)
        tools.add_command(label="Import a setup ...", command=self.import_clicked)
        tools.add_separator()
        tools.add_command(label="Open app folder", command=lambda: open_path(BASE_DIR))
        tools.add_command(label="Open logs folder", command=lambda: (os.makedirs(LOG_DIR, exist_ok=True), open_path(LOG_DIR)))
        tools.add_command(label="%s on GitHub (releases, issues)" % APP_NAME, command=lambda: open_url(APP_REPO_URL))
        menu.add_cascade(label="Tools", menu=tools)
        menu.add_command(label="\u263e Dark mode", command=self.toggle_dark)
        self.menubar, self.dark_index = menu, menu.index("end")
        help_menu = tk.Menu(menu, tearoff=0)
        help_menu.add_command(label="Keyboard shortcuts", command=self.shortcuts_dialog)
        menu.add_cascade(label="Help", menu=help_menu)
        self.root.config(menu=menu)
        self.install_keys()
        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill="both", expand=True, padx=6, pady=(6, 2))
        page = ttk.Frame(self.tabs)
        self.tabs.add(page, text="  Downloads  ")
        # the Size column fills when the user actually looks at the queue (1.4.1
        # task 10 follow-up): rows a watch-list check added look their sizes up now
        self.tabs.bind("<<NotebookTabChanged>>", self._on_tab_seen_queue, add="+")
        self._build_watch_tab()
        self._build_history_tab()
        self._build_plugins_tab()
        sr = ttk.Frame(page)
        sr.pack(fill="x", padx=8, pady=(6, 0))
        ttk.Label(sr, text="Search shows").pack(side="left")
        self.s_term = tk.StringVar()
        e = ttk.Entry(sr, textvariable=self.s_term, width=34)
        e.pack(side="left", padx=6)
        e.bind("<Return>", lambda ev: self.search_clicked())
        ttk.Combobox(sr, textvariable=self.v["search_in"], values=["All 5 channels"] + SEARCH_CHANNELS,
                     width=15, state="readonly").pack(side="left")
        ttk.Button(sr, text="Search", command=self.search_clicked).pack(side="left", padx=6)
        ttk.Label(sr, foreground="#888", text="iView, 10, SBS, 7plus and 9Now").pack(side="left", padx=4)
        top = ttk.LabelFrame(page, text="URLs (one per line - videos, playlists, channels)")
        top.pack(fill="x", **pad)
        self.urls = tk.Text(top, height=5, wrap="none", undo=True)
        self.urls.pack(side="left", fill="x", expand=True, padx=6, pady=6)
        bcol = ttk.Frame(top)
        bcol.pack(side="right", fill="y", padx=6, pady=6)
        ttk.Button(bcol, text="Paste", command=self.paste).pack(fill="x")
        ttk.Button(bcol, text="Add to queue", command=self.add_urls).pack(fill="x", pady=4)
        ttk.Button(bcol, text="Pick episodes ...", command=self.pick_clicked).pack(fill="x")
        ttk.Button(bcol, text="Record live ...", command=self.live_dialog).pack(fill="x", pady=(4, 0))

        opt = ttk.LabelFrame(page, text="Options (applied to items when you add them)")
        opt.pack(fill="x", **pad)
        r = ttk.Frame(opt); r.pack(fill="x", padx=6, pady=3)
        ttk.Label(r, text="Mode").pack(side="left")
        for m in ("Video", "Audio"):
            ttk.Radiobutton(r, text=m, value=m, variable=self.v["mode"],
                            command=self._mode_changed).pack(side="left", padx=4)
        self.w_quality = self._combo(r, "Quality", "quality", QUALITIES, 8)
        self.w_container = self._combo(r, "Container", "container", CONTAINERS, 6)
        self.w_audio = self._combo(r, "Audio format", "audio_fmt", AUDIO_FORMATS, 6)
        self._combo(r, "Browser cookies", "cookies", BROWSERS, 9)
        ttk.Button(r, text="Settings ...", command=self.settings_dialog).pack(side="right")
        ttk.Button(r, text="Sign in to a site ...", command=self.signin_dialog).pack(side="right", padx=6)

        r = ttk.Frame(opt); r.pack(fill="x", padx=6, pady=3)
        self.w_compat = ttk.Checkbutton(r, text="Prefer H.264/AAC", variable=self.v["compat"])
        self.w_compat.pack(side="left")
        subs_box = ttk.Frame(r)
        subs_box.pack(side="left", padx=8)
        subs_row = ttk.Frame(subs_box); subs_row.pack(anchor="w")
        self.w_subs = ttk.Checkbutton(subs_row, text="Subtitles (embed)", variable=self.v["subs"])
        self.w_subs.pack(side="left")
        self.w_sidesubs = ttk.Checkbutton(subs_row, text="Sidecar .srt", variable=self.v["sidesubs"])
        self.w_sidesubs.pack(side="left", padx=8)
        self._subs_note = tk.StringVar(value=subs_explainer(self.v["subs"].get(), self.v["sidesubs"].get()))
        ttk.Label(subs_box, textvariable=self._subs_note, foreground="#888").pack(anchor="w")
        def _show_subs_note(*_a):
            self._subs_note.set(subs_explainer(self.v["subs"].get(), self.v["sidesubs"].get()))
        self.v["subs"].trace_add("write", _show_subs_note)
        self.v["sidesubs"].trace_add("write", _show_subs_note)
        ttk.Checkbutton(r, text="Embed metadata", variable=self.v["meta"]).pack(side="left")
        ttk.Checkbutton(r, text="Embed thumbnail", variable=self.v["thumb"]).pack(side="left", padx=8)
        ttk.Checkbutton(r, text="Save thumbnail (.jpg)", variable=self.v["thumbfile"]).pack(side="left")
        ttk.Checkbutton(r, text="Whole playlist", variable=self.v["playlist"]).pack(side="left")
        ttk.Checkbutton(r, text="Skip already downloaded", variable=self.v["archive"]).pack(side="left", padx=8)
        self._combo(r, ".nfo", "nfo", NFO_STYLES, 18)

        r = ttk.Frame(opt); r.pack(fill="x", padx=6, pady=3)
        self._combo(r, "File naming", "template", list(TEMPLATES), 44, first=True)
        ttk.Label(r, text="Speed limit").pack(side="left", padx=(12, 4))
        ttk.Entry(r, textvariable=self.v["rate"], width=7).pack(side="left")
        ttk.Label(r, text="(e.g. 2M)").pack(side="left", padx=4)
        self._combo(r, "Fragments at once", "frags", FRAGMENTS, 4)
        ttk.Checkbutton(r, text="Use aria2c", variable=self.v["aria2"]).pack(side="left", padx=(12, 0))
        ttk.Checkbutton(r, text="AU site recipes", variable=self.v["recipes"]).pack(side="left", padx=(12, 0))
        self._combo(r, "Ask if below", "min_quality", MIN_QUALITIES, 6)
        self._combo(r, "At once", "parallel", PARALLEL, 3)

        r = ttk.Frame(opt); r.pack(fill="x", padx=6, pady=3)
        ttk.Label(r, text="Save to").pack(side="left")
        ttk.Entry(r, textvariable=self.v["outdir"]).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(r, text="Browse", command=self.browse).pack(side="left")
        ttk.Button(r, text="Open", command=self.open_folder).pack(side="left", padx=4)

        r = ttk.Frame(opt); r.pack(fill="x", padx=6, pady=(3, 0))
        ttk.Label(r, text="Extra yt-dlp args").pack(side="left")
        ttk.Entry(r, textvariable=self.v["extra"]).pack(side="left", fill="x", expand=True, padx=4)

        r = ttk.Frame(opt); r.pack(fill="x", padx=6, pady=(3, 6))
        ttk.Label(r, text="Presets").pack(side="left")
        self._preset_sel = tk.StringVar()
        self._preset_current = ""
        self.cb_presets = ttk.Combobox(r, textvariable=self._preset_sel, state="readonly", width=24,
                                       values=self._preset_values())
        self.cb_presets.pack(side="left", padx=4)
        self.cb_presets.bind("<<ComboboxSelected>>", lambda e: self._presets_picked())
        ttk.Label(r, foreground="#888",
                  text="a preset fills the options above - the save folder isn't part of one").pack(side="left", padx=4)

        bar = ttk.Frame(page); bar.pack(fill="x", **pad)
        self.b_start = ttk.Button(bar, text="Start", command=self.start)
        self.b_start.pack(side="left")
        self.b_stop = ttk.Button(bar, text="Stop", command=self.stop, state="disabled")
        self.b_stop.pack(side="left", padx=4)
        self.b_later = ttk.Button(bar, text="Start later", command=self._later_button)
        self.b_later.pack(side="left", padx=4)
        ttk.Button(bar, text="Remove selected", command=self.remove_selected).pack(side="left")
        ttk.Button(bar, text="Retry failed", command=self.retry_failed).pack(side="left", padx=4)
        ttk.Button(bar, text="Clear finished", command=self.clear_finished).pack(side="left")
        ttk.Button(bar, text="Report a problem", command=self.report_problem).pack(side="right")
        ttk.Button(bar, text="Test channels", command=self.selftest_dialog).pack(side="right", padx=6)

        panes = ttk.PanedWindow(page, orient="vertical")
        panes.pack(fill="both", expand=True, **pad)
        qf = ttk.Frame(panes)
        self.tree = ttk.Treeview(qf, columns=[c[0] for c in self.COLS], show="headings", height=8)
        for cid, text, width in self.COLS:
            self.tree.heading(cid, text=text)
            self.tree.column(cid, width=width, anchor="w" if cid == "title" else "center",
                             stretch=cid == "title")
        sb = ttk.Scrollbar(qf, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Control-Up>", lambda e: self._move_selected(-1))
        self.tree.bind("<Control-Down>", lambda e: self._move_selected(1))
        self.tree.bind("<Double-1>", self._row_double_click)
        self.tree.bind("<Button-3>", self._row_menu)
        panes.add(qf, weight=3)

        lf = ttk.Frame(panes)
        self.log_box = tk.Text(lf, height=8, state="disabled", wrap="word",
                               bg="#111", fg="#ddd", insertbackground="#ddd", font="TkFixedFont")
        sb2 = ttk.Scrollbar(lf, command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=sb2.set)
        self.log_box.pack(side="left", fill="both", expand=True)
        sb2.pack(side="right", fill="y")
        panes.add(lf, weight=2)

        self.total = ttk.Progressbar(self.root, maximum=100)
        self.total.pack(fill="x", padx=8)
        self.status = tk.StringVar(value="Ready")
        ttk.Label(self.root, textvariable=self.status, anchor="w").pack(fill="x", padx=8, pady=(2, 6))

        # ---- the clipboard offer bar (1.4.1 task 9), built hidden: "Offer links
        # I've copied" packs it along the bottom edge while a link is on offer
        self.clip_bar = ttk.Frame(self.root, padding=(8, 3))
        self._clip_offer_label = tk.StringVar(value="")
        ttk.Label(self.clip_bar, textvariable=self._clip_offer_label).pack(side="left")
        ttk.Button(self.clip_bar, text="Add", width=8, command=self._clip_add).pack(side="left", padx=(10, 4))
        ttk.Button(self.clip_bar, text="Pick episodes", command=self._clip_pick).pack(side="left")
        ttk.Button(self.clip_bar, text="x", width=3, command=self._clip_dismiss).pack(side="right")
        self.root.bind("<FocusIn>", self._on_focus_clip, add="+")
        # from here on, a crash in any worker thread reaches the log and the status
        # line instead of vanishing (the extras thread died silently once - rehearsal 1.4.0)
        from ripper.logs import install_thread_hooks
        install_thread_hooks(self.log,
                             lambda t: self.ui(lambda text=t: self.status.set(text)))

    def _combo(self, parent, label, key, values, width, first=False):
        ttk.Label(parent, text=label).pack(side="left", padx=(0 if first else 12, 4))
        c = ttk.Combobox(parent, textvariable=self.v[key], values=values, width=width, state="readonly")
        c.pack(side="left")
        return c

    def _mode_changed(self):
        video = self.v["mode"].get() == "Video"
        for w in (self.w_quality, self.w_container):
            w.configure(state="readonly" if video else "disabled")
        for w in (self.w_compat, self.w_subs, self.w_sidesubs):
            w.configure(state="normal" if video else "disabled")
        self.w_audio.configure(state="disabled" if video else "readonly")

    # ---- option presets (1.4.1 task 6)

    def _presets(self):
        """The saved option presets, name -> {option: value}. load_settings keeps the
        stored JSON valid; an unreadable var still falls back to nothing here."""
        try:
            got = json.loads(self.v["presets"].get())
        except (ValueError, TypeError):
            return {}
        return got if isinstance(got, dict) else {}

    def _preset_values(self):
        """What the Presets dropdown lists: every preset name, then the three actions."""
        return list(self._presets()) + list(PRESET_ACTIONS)

    def _presets_store(self, presets):
        """Write the presets back into settings and refresh the dropdown's list."""
        self.v["presets"].set(json.dumps(presets))
        self.save_settings()
        self.cb_presets.configure(values=self._preset_values())

    def _presets_picked(self):
        """The Presets dropdown: a preset's name fills the options with it; the three
        actions at the bottom of the list do their thing instead."""
        picked = self._preset_sel.get()
        if picked == PRESET_ACTIONS[0]:
            self._preset_save_as()
        elif picked == PRESET_ACTIONS[1]:
            self._preset_rename()
        elif picked == PRESET_ACTIONS[2]:
            self._preset_delete()
        elif picked:
            self._preset_apply(picked)
        if picked in PRESET_ACTIONS:  # an action isn't a selection: show the current preset again
            self._preset_sel.set(self._preset_current)

    def _preset_apply(self, name):
        """Fill the options with a preset's values (the save folder is never touched)."""
        preset = self._presets().get(name)
        if not isinstance(preset, dict):
            return
        for key, value in preset.items():
            if key in self.v:
                self.v[key].set(value)
        self._preset_current = name
        self._mode_changed()
        self.save_settings()
        self.log("Options filled from the preset '%s'." % name)

    def _preset_save_as(self):
        """Save the options exactly as they stand under a new name."""
        name = (simpledialog.askstring(APP_NAME, "Name for these options:", parent=self.root)
                or "").strip()[:60]
        if not name:
            return
        presets = self._presets()
        if name in PRESET_ACTIONS or name in presets:
            if name in PRESET_ACTIONS or not messagebox.askyesno(
                    APP_NAME, "'%s' exists already - replace it with the current options?" % name):
                return
        presets[name] = {k: self.v[k].get() for k in PRESET_KEYS if k in self.v}
        self._presets_store(presets)
        self._preset_current = name
        self._preset_sel.set(name)
        self.log("Saved the options as the preset '%s'." % name)

    def _preset_rename(self):
        name = self._preset_current
        if not name or name not in self._presets():
            messagebox.showinfo(APP_NAME, "Pick a preset in the dropdown first, then Rename.")
            return
        new = (simpledialog.askstring(APP_NAME, "New name for the preset '%s':" % name,
                                      initialvalue=name, parent=self.root) or "").strip()[:60]
        if not new or new == name or new in PRESET_ACTIONS or new in self._presets():
            if new:
                messagebox.showinfo(APP_NAME, "That name is taken - pick another.")
            return
        presets = self._presets()
        presets[new] = presets.pop(name)
        self._presets_store(presets)
        self._preset_current = new
        self._preset_sel.set(new)
        self.log("The preset '%s' is now called '%s'." % (name, new))

    def _preset_delete(self):
        name = self._preset_current
        if not name or name not in self._presets():
            messagebox.showinfo(APP_NAME, "Pick a preset in the dropdown first, then Delete.")
            return
        if not messagebox.askyesno(APP_NAME, "Delete the preset '%s'? The options stay as they are." % name):
            return
        presets = self._presets()
        presets.pop(name, None)
        self._presets_store(presets)
        self._preset_current = ""
        self._preset_sel.set("")
        self.log("Deleted the preset '%s'." % name)

    # ---- keyboard shortcuts (1.4.1 task 7)

    def install_keys(self, root=None):
        """Bind the main window's shortcuts (KEYBINDS) on the top window, so they work
        wherever the focus is; the ones that would get in the way of typing step aside
        while a text box has the focus."""
        root = root if root is not None else self.root
        for seq, name, _key, _does in KEYBINDS:
            root.bind(seq, getattr(self, name))

    def _focused_text(self):
        """The widget with the keyboard focus when it's a text-entry kind (an entry,
        text box, spin box or combobox) - the typing keys leave those alone - else None."""
        try:
            w = self.root.focus_get()
        except (AttributeError, KeyError, tk.TclError):
            return None
        try:
            cls = w.winfo_class()
        except (AttributeError, KeyError, tk.TclError):
            return None
        return w if cls in ("Entry", "TEntry", "Text", "Spinbox", "TSpinbox", "TCombobox") else None

    def _key_paste(self, event=None):
        if self._focused_text() is None:  # in a text box the box pastes for itself
            self.paste()
        return None

    def _key_add(self, event=None):
        self.add_urls()
        return None

    def _key_delete(self, event=None):
        """Delete removes the selected queue rows - but only while the queue list
        itself has the focus, so every text box and every other list keeps its own
        Delete. It asks first when any selected row is still working or recording:
        those rows stay until they finish (the same rule the row menu's Remove
        follows) and the finished rows go."""
        try:
            focused = self.root.focus_get()
        except (AttributeError, KeyError, tk.TclError):
            return None
        tree = getattr(self, "tree", None)
        if tree is None or focused is not tree:
            return None
        busy = [iid for iid in tree.selection()
                if self.items.get(iid, {}).get("status") in ("Working", "Recording")]
        if busy:
            msg = ("The selected row is still working or recording - it stays until it's "
                   "done. Remove the other selected rows?"
                   if len(busy) == 1 else
                   "%d of the selected rows are still working or recording - they stay "
                   "until they're done. Remove the other selected rows?" % len(busy))
            if not messagebox.askyesno(APP_NAME, msg):
                return None
        self.remove_selected()
        return None

    def _key_history_search(self, event=None):
        page = getattr(self, "history_page", None)
        entry = getattr(self, "h_entry", None)
        if page is not None and entry is not None:
            self.tabs.select(page)
            entry.focus_set()
        return None

    def _key_watch_check(self, event=None):
        self.watch_check()
        return None

    def _key_settings(self, event=None):
        self.settings_dialog()
        return None

    # ---- remember the layout (1.4.1 task 8)

    def _install_layout(self):
        """Wire the tables' sort hooks and put last time's layout back: the window's
        size and position, the columns' widths, each sortable table's sort, and the
        last open tab. Runs once at the end of the start-up build."""
        for name, attr in SORT_TABLES:
            tree = getattr(self, attr, None)
            if tree is not None:
                self._install_sort(tree, name)
        self._restore_layout()

    def _install_sort(self, tree, name):
        """Make a table's headings clickable: click once to sort by that column,
        click it again to flip the direction. The original heading texts are kept
        so the direction marks never pile up."""
        self._sort_labels[name] = {cid: tree.heading(cid, "text") for cid in tree["columns"]}

        def click(cid):
            col, desc = self._sort_state.get(name, (None, False))
            self._sort_state[name] = (cid, not desc if col == cid else False)
            self._sort_tree(tree, name, *self._sort_state[name])
            self.save_settings_async()  # _remember_layout runs inside; the fsync stays off the Tk thread

        for cid in tree["columns"]:
            tree.heading(cid, command=lambda c=cid: click(c))

    def _sort_tree(self, tree, name, col, desc):
        """Re-sort a table's rows by one column - numbers as numbers, everything else
        case-blind - and mark the sorted heading with the direction."""
        try:
            cols = list(tree["columns"])
            if col not in cols:
                return
            rows = [(self._sort_key(tree.set(iid, col)), iid) for iid in tree.get_children()]
            rows.sort(reverse=desc)
            for n, (_key, iid) in enumerate(rows):
                tree.move(iid, "", n)
            for cid in cols:
                text = self._sort_labels.get(name, {}).get(cid)
                if text is not None:
                    tree.heading(cid, text=text + ("\u25be" if cid == col and desc else
                                                   "\u25b4" if cid == col else ""))
        except tk.TclError:
            pass

    @staticmethod
    def _sort_key(text):
        t = (text or "").strip().replace(",", "")
        try:
            return (0, float(t), "")
        except ValueError:
            return (1, 0.0, t.lower())

    def _resort(self, name):
        """Re-apply a table's remembered sort after a refill puts the rows back in the
        store's order. Nothing (or a table with no hook) is a no-op."""
        tree = getattr(self, SORT_ATTRS.get(name, ""), None)
        state = self._sort_state.get(name)
        if tree is not None and state:
            self._sort_tree(tree, name, *state)

    def _layout_screen(self, px, py):
        """(width, height, clamp) for putting a saved window back. A point on a real
        monitor is trusted as it is - a window living on a second display must not be
        yanked back. No monitor over the point (its monitor is gone, or the Windows
        API couldn't be asked) means clamp it into the primary screen."""
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        return sw, sh, _monitor_at(px, py) is None

    def _remember_layout(self):
        """Fold the current layout into the layout setting so the next save writes it:
        the window's size and position, every table's column widths, each sortable
        table's sort, and the last open tab. It merges into what the setting already
        holds, so a save before the window is laid out (still 1px) keeps last time's
        shape, and every piece is guarded on its own."""
        got = {}
        try:
            if self.root.winfo_width() > 1:
                got["win"] = "%dx%d+%d+%d" % (self.root.winfo_width(), self.root.winfo_height(),
                                              self.root.winfo_x(), self.root.winfo_y())
        except Exception:
            pass
        cols = {}
        for name, attr in LAYOUT_TABLES:
            tree = getattr(self, attr, None)
            if tree is None:
                continue
            try:
                cols[name] = {cid: int(tree.column(cid, "width")) for cid in tree["columns"]}
            except Exception:
                pass
        if cols:
            got["cols"] = cols
        if self._sort_state:
            got["sort"] = {k: [c, d] for k, (c, d) in self._sort_state.items()}
        try:
            got["tab"] = self.tabs.index(self.tabs.select())
        except Exception:
            pass
        try:
            old = json.loads(self.v["layout"].get())
        except (ValueError, TypeError):
            old = {}
        if isinstance(old, dict):
            old.update(got)
            got = old
        self.v["layout"].set(json.dumps(got))

    def _restore_layout(self):
        """Put last time's layout back - nothing of it has to be there: the window's
        size and position (clamped back on-screen when its monitor is gone), the
        tables' column widths, each table's sort, and the last open tab."""
        try:
            got = json.loads(self.v["layout"].get())
        except (ValueError, TypeError):
            got = {}
        if not isinstance(got, dict):
            got = {}
        win = got.get("win")
        if isinstance(win, str) and win:
            m = re.match(r"^(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$", win)
            if m:
                w, h, x, y = (int(g) for g in m.groups())
                try:
                    sw, sh, clamp = self._layout_screen(x + w // 2, y + h // 2)
                except Exception:
                    sw, sh, clamp = 1920, 1080, True
                if clamp:
                    w, h, x, y = clamped_geometry(w, h, x, y, sw, sh)
                self.root.geometry("%dx%d+%d+%d" % (w, h, x, y))
                # the window now sits where last time had it: tell the display
                # re-check, so it doesn't mistake our own placement for a move
                # onto another monitor and re-fit the size over the saved one
                try:
                    mon = _monitor_at(x + w // 2, y + h // 2)
                    if mon:
                        dpi = _monitor_dpi_scale(mon) or _system_dpi_scale()
                        self._display_state = (mon, round(dpi, 3))
                except Exception:
                    pass
        cols = got.get("cols")
        if isinstance(cols, dict):
            for name, widths in cols.items():
                tree = getattr(self, SORT_ATTRS.get(name, ""), None)
                if not isinstance(widths, dict) or tree is None:
                    continue
                for cid, wd in widths.items():
                    try:
                        tree.column(cid, width=int(wd))
                    except (tk.TclError, TypeError, ValueError):
                        pass
        sort = got.get("sort")
        if isinstance(sort, dict):
            for name, sp in sort.items():
                try:
                    col, desc = sp
                except (TypeError, ValueError):
                    continue
                col, desc = str(col), bool(desc)
                tree = getattr(self, SORT_ATTRS.get(name, ""), None)
                if tree is not None:
                    self._sort_state[name] = (col, desc)
                    self._sort_tree(tree, name, col, desc)
        tab = got.get("tab")
        if isinstance(tab, int) and 0 <= tab < len(self.tabs.tabs()):
            try:
                self.tabs.select(tab)
            except tk.TclError:
                pass

    # ---- the clipboard offer (1.4.1 task 9)

    def _on_focus_clip(self, event=None):
        """The window came to the front: with "Offer links I've copied" on, and a
        supported link on the clipboard that isn't queued or in the history, show
        the slim offer bar. The clipboard is only read here - never logged or
        stored - and nothing is added unless the user clicks Add."""
        try:
            if not self.v["clipboard_offer"].get():
                return None
            text = self._clip_text()
        except Exception:
            return None
        url = self._clip_link(text)
        if url is None:
            self._hide_clip_bar()
            return None
        if url == self._clip_bar_showing or url == self._clip_declined:
            return None                      # already offering it, or already said no
        if self._link_known(url):
            self._hide_clip_bar()
            return None
        self._offer_clip(url)
        return None

    def _clip_text(self):
        """The clipboard's text, or "" when it holds something else (a screenshot,
        nothing at all). Read-only - the clipboard is never written."""
        try:
            return self.root.clipboard_get()
        except tk.TclError:
            return ""

    def _clip_link(self, text):
        """The supported link in clipboard text, or None: the first http(s) URL in
        it - or a bare www. host, which the links box also accepts - that the app
        serves (supported_link: the seven recipe services, Tubi, radio / podcast
        pages). Anything else - YouTube, other sites - is None."""
        if not text:
            return None
        m = re.search(r"https?://\S+", text)
        if m:
            url = m.group(0).rstrip(".,);\"'")
        else:
            url = text.strip()
            if not re.match(r"^(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/|$)", url, re.I):
                return None
            url = "https://" + url
        try:
            return url if supported_link(url) else None
        except Exception:
            return None

    @staticmethod
    def _short_link(url):
        """A short rendering of a link for the offer bar: the scheme and www. come
        off and the middle is elided past 60 characters. Only shown - never logged."""
        text = re.sub(r"^https?://(?:www\.)?", "", url, flags=re.I)
        return text if len(text) <= 60 else text[:57] + "..."

    def _link_known(self, url):
        """True when the link is already in the queue (any row) or the history."""
        try:
            if any(i.get("url") == url for i in self.items.values()):
                return True
        except Exception:
            pass
        try:
            return any(isinstance(e, dict) and e.get("url") == url for e in self.history)
        except Exception:
            return False

    def _offer_clip(self, url):
        """Show the slim bar offering one link. Nothing is added by itself."""
        self._clip_bar_showing = url
        self._clip_offer_label.set("Add this link?  %s" % self._short_link(url))
        self.clip_bar.pack(side="bottom", fill="x")

    def _hide_clip_bar(self, event=None):
        self._clip_bar_showing = None
        self.clip_bar.pack_forget()
        return None

    def _clip_add(self, event=None):
        """The offer bar's Add: queue the link exactly like the links box would -
        the same dedupe against rows already queued or running - then hide the bar."""
        url = self._clip_bar_showing
        self._hide_clip_bar()
        if url:
            known = {i.get("url") for i in self.items.values()
                     if i.get("status") in ("Queued", "Working")}
            if url not in known:
                self._enqueue(url, self.opts())
                self._summary()
        return None

    def _clip_pick(self, event=None):
        """The offer bar's Pick episodes: the same picker the Tools menu uses, on
        the offered link. This link isn't offered again this session."""
        url = self._clip_bar_showing
        self._clip_declined = url
        self._hide_clip_bar()
        if url:
            self.pick_clicked(url)
        return None

    def _clip_dismiss(self, event=None):
        """The offer bar's x: no to this link - it stays unoffered until the
        clipboard holds something else. Only remembered for this session."""
        self._clip_declined = self._clip_bar_showing
        self._hide_clip_bar()
        return None

    # ---- plugins tab
    PCOLS = (("have", "", 30), ("repo", "Repository", 270), ("stars", "Stars", 60),
             ("updated", "Updated", 90), ("desc", "Description", 450))

    def toggle_dark(self):
        self.v["dark"].set(not self.v["dark"].get())
        self.apply_theme()
        self.save_settings()

    def apply_theme(self):
        dark = bool(self.v["dark"].get())
        st = ttk.Style(self.root)
        if not hasattr(self, "_light_theme"):
            self._light_theme = st.theme_use()
        c = self.DARK
        if dark:
            st.theme_use("clam")
            st.configure(".", background=c["bg"], foreground=c["fg"], fieldbackground=c["field"],
                         bordercolor=c["border"], darkcolor=c["bg"], lightcolor=c["bg"], troughcolor=c["field"],
                         selectbackground=c["select"], selectforeground=c["fg"], insertcolor=c["fg"],
                         arrowcolor=c["fg"])
            st.map(".", foreground=[("disabled", c["muted"])])
            st.configure("TButton", background=c["button"], padding=(10, 3))
            st.map("TButton", background=[("pressed", c["select"]), ("active", c["hover"]), ("disabled", c["bg"])])
            for w in ("TCheckbutton", "TRadiobutton"):
                st.map(w, background=[("active", c["bg"])],
                       indicatorcolor=[("selected", c["accent"]), ("!selected", c["field"])])
            st.configure("TNotebook", background=c["bg"], tabmargins=(2, 4, 2, 0))
            st.configure("TNotebook.Tab", background=c["button"], foreground=c["fg"], padding=(10, 4))
            st.map("TNotebook.Tab", background=[("selected", c["bg"]), ("active", c["hover"])])
            st.configure("Treeview", background=c["field"], fieldbackground=c["field"], foreground=c["fg"])
            st.map("Treeview", background=[("selected", c["select"])], foreground=[("selected", c["fg"])])
            st.configure("Treeview.Heading", background=c["button"], foreground=c["fg"], relief="flat")
            st.map("Treeview.Heading", background=[("active", c["hover"])])
            st.map("TCombobox", fieldbackground=[("readonly", c["field"]), ("disabled", c["bg"])],
                   selectbackground=[("readonly", c["field"])], selectforeground=[("readonly", c["fg"])],
                   background=[("readonly", c["button"])])
            st.configure("TEntry", fieldbackground=c["field"], foreground=c["fg"])
            st.configure("TLabelframe", background=c["bg"], bordercolor=c["border"])
            st.configure("TLabelframe.Label", background=c["bg"], foreground=c["fg"])
            st.configure("TProgressbar", background=c["accent"], troughcolor=c["field"])
        else:
            st.theme_use(self._light_theme)
        lb_bg, lb_fg = (c["field"], c["fg"]) if dark else ("white", "black")
        for opt, val in (("*TCombobox*Listbox.background", lb_bg), ("*TCombobox*Listbox.foreground", lb_fg),
                         ("*TCombobox*Listbox.selectBackground", c["select"] if dark else "#0078d7"),
                         ("*Menu.background", lb_bg), ("*Menu.foreground", lb_fg)):
            self.root.option_add(opt, val)
        base = c["bg"] if dark else st.lookup(".", "background") or "SystemButtonFace"
        try:
            self.root.configure(bg=base)
            self.urls.configure(bg=c["field"] if dark else "white", fg=c["fg"] if dark else "black",
                                insertbackground=c["fg"] if dark else "black")
            self.menubar.entryconfig(self.dark_index, label="\u2600 Light mode" if dark else "\u263e Dark mode")
        except (tk.TclError, AttributeError):
            pass
        for w in [self.root] + [x for x in self.root.winfo_children() if isinstance(x, tk.Toplevel)]:
            if w is not self.root:
                try:
                    w.configure(bg=base)
                except tk.TclError:
                    pass
            set_titlebar_dark(w, dark)
        _pin_treeview_rowheight(self.root)  # a theme switch drops the row height - re-pin it

    def _on_toplevel_map(self, event):
        w = event.widget
        if isinstance(w, tk.Toplevel) and not getattr(w, "_themed", False):
            w._themed = True
            if self.v["dark"].get():
                try:
                    w.configure(bg=self.DARK["bg"])
                except tk.TclError:
                    pass
                set_titlebar_dark(w, True)

    # ---- queue helper
    def _setup_window(self, labels):
        win = tk.Toplevel(self.root)
        win.title("Setting up Royal Ripper")
        win.transient(self.root)
        win.resizable(False, False)
        ttk.Label(win, wraplength=460, text="Downloading the tools Royal Ripper uses - this happens once and takes a few "
                                            "minutes. You can keep using the window meanwhile.").pack(anchor="w", padx=14, pady=(14, 8))
        rows = {}
        grid = ttk.Frame(win)
        grid.pack(fill="x", padx=14)
        for n, label in enumerate(labels):
            ttk.Label(grid, text=label, width=14).grid(row=n, column=0, sticky="w", pady=2)
            bar = ttk.Progressbar(grid, length=260, maximum=100)
            bar.grid(row=n, column=1, padx=6, pady=2)
            st = tk.StringVar(value="waiting")
            ttk.Label(grid, textvariable=st, width=22).grid(row=n, column=2, sticky="w")
            rows[label] = (bar, st)
        ttk.Button(win, text="Hide", command=win.withdraw).pack(anchor="e", padx=14, pady=10)
        self._setup_rows, self._setup_win = rows, win

    def _setup_update(self, label, pct=None, text=None):
        row = getattr(self, "_setup_rows", {}).get(label)
        if not row:
            return
        try:
            if pct is not None:
                row[0].configure(value=pct)
            if text is not None:
                row[1].set(text)
            if all(r[1].get().startswith(("\u2713", "\u2717")) for r in self._setup_rows.values()):
                self.root.after(4000, lambda: self._setup_win.destroy())
        except tk.TclError:
            pass

    def log(self, text):
        if is_noisy_warning(text):
            return  # yt-dlp prints this on every run of the site - the app fetches subs itself
        full = getattr(self, "item_log", None)
        if full is not None and len(full) < 5000:
            full.append(text)
        lines = getattr(self, "item_lines", None)
        if lines is not None and keeps_item_line(text):
            lines.append(text)
        if "CERTIFICATE_VERIFY_FAILED" in text or "SSLCertVerificationError" in text:
            self.cert_failed = True
        low = text.lower()
        if ("not available from your location" in low or "geo restriction" in low or "geo-restrict" in low) \
                and not getattr(self, "geo_warned", False):
            self.geo_warned = True
            self.q.put(("log", "Note: the site thinks this connection is outside Australia. Some Australian "
                               "connections get flagged this way (it's the site, not Royal Ripper). If the show "
                               "plays in your browser on this PC, try again later; if it doesn't, the site is "
                               "blocking this connection - an Australian VPN server is the only known fix."))
        if text.startswith("[SBS] ") and not getattr(self, "sbs_warned", False):
            self.sbs_warned = True  # the old built-in SBS support, which SBS has shut off (HTTP 410)
            self.q.put(("log", "Note: the SBS fix plugin isn't loaded, so SBS will fail. Check that "
                               "bin\\yt-dlp-plugins\\sbsfix2026 exists (re-extract the Royal Ripper zip "
                               "if not), or reinstall it from the Plugins tab."))
        self.q.put(("log", text))

    def _pump(self):
        logs, rows = [], {}
        try:
            for _ in range(2000):  # bounded, so a burst of output can't freeze the window
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind == "log":
                    logs.append(msg[1])
                elif kind == "item":
                    rows.setdefault(msg[1], {}).update(msg[2])  # keep only the latest values
                    self._journal_phase(msg[1], msg[2])  # the receipt's phase timeline
                else:
                    self._flush(logs, rows)
                    logs, rows = [], {}
                    if kind == "finished":
                        self.running = False
                        self.b_start.configure(state="normal")
                        self.b_stop.configure(state="disabled")
                        self._summary()
                        try:  # the queue finished: the last state goes to disk now,
                            save_queue_async(list(self.items.values()), final=True)
                        except Exception:
                            pass
                        try:  # and no history line waits for the next debounce
                            flush_history()
                        except Exception:
                            pass
                        self.log("\nQueue stopped." if self.stop_flag else "\nAll done.")
                        _sweep_login_configs()  # nothing of ours should outlive a run
                        st = self.run_stats
                        if not self.stop_flag and self.v["notify"].get() and (st["done"] or st["failed"]):
                            if st["new"]:
                                text = "New episodes: " + ", ".join(st["new"][:4]) + (" ..." if len(st["new"]) > 4 else "")
                            else:
                                text = "%d done%s" % (st["done"], ", %d failed" % st["failed"] if st["failed"] else "")
                            notify(APP_NAME + " - queue finished", text, self.v["sound"].get())
                        if not self.stop_flag:
                            self._when_done_begin(self.v["when_done"].get())
                    elif kind in ("plugin_results", "plugin_installed"):
                        self._plugin_msg(msg)
                    elif kind == "call":
                        try:
                            msg[1]()
                        except Exception as e:  # a window closed meanwhile, etc.
                            self.q.put(("log", "(display update skipped: %s)" % e))
                    elif kind == "syscerts_on":
                        self.v["syscerts"].set(True)
                        self.save_settings()
                    elif kind == "expand":
                        try:
                            self._expand(msg[1], msg[2])
                        finally:
                            msg[3].set()
                    elif kind == "tools_done":
                        self.busy_tools = False
                        if msg[1] and not tool_path("ffmpeg"):
                            self._offer_ffmpeg()
                        elif msg[1] or (len(msg) > 2 and msg[2]):
                            still = [label for label, name, _ in self.SETUP_TOOLS if not tool_path(name)]
                            if not getattr(self, "watch_timer", False):
                                self.watch_timer = True
                                self.root.after(20000, self._auto_watch)
                            if not still:
                                self.log("Setup finished - ready to download.")
                            elif tool_path("yt-dlp") and tool_path("ffmpeg"):
                                self.log("Ready to download. Still missing (optional): %s - it'll try again "
                                         "next start, or use the Tools menu." % ", ".join(still))
                            else:
                                self.log("Setup didn't finish (missing: %s). Check the internet connection "
                                         "and restart Royal Ripper, or use the Tools menu." % ", ".join(still))
                            self._summary()
        except queue_mod.Empty:
            pass
        self._flush(logs, rows)
        self.root.after(100, self._pump)

    def on_close(self):
        if (self.running or self.live_procs) and not messagebox.askyesno(
                APP_NAME, "Downloads or recordings are running. Quit anyway?"):
            return
        from ripper.gui import close_app  # the package finishes loading after this module
        close_app(self)
    def paste(self):
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            return
        self.urls.insert("end", text.strip() + "\n")

    def browse(self):
        d = filedialog.askdirectory(initialdir=self.v["outdir"].get() or BASE_DIR)
        if d:
            self.v["outdir"].set(os.path.normpath(d))
            self.save_settings()

    def open_folder(self):
        d = self.v["outdir"].get()
        try:
            os.makedirs(d, exist_ok=True)
            if not open_path(d):
                raise OSError("no file manager could be opened - the folder is: " + d)
        except OSError as e:
            messagebox.showerror(APP_NAME, "Can't open the save folder:\n%s\n\n%s" % (d, e))

    # ---- queue management
    def bg(self, fn):
        """Run fn on its own daemon thread - the one way fire-and-forget background
        work starts."""
        threading.Thread(target=fn, daemon=True).start()

    def ui(self, fn):
        """Run fn on the window thread: the pump queue delivers it to the widget code,
        where a crash in one ui job can't take a worker down."""
        self.q.put(("call", fn))
    def _bg(self, fn, done):
        """Run fn() off the UI thread, then post `done` (a message tuple) with the result."""
        def work():
            try:
                self.q.put(done + (fn(), None))
            except Exception as e:
                self.q.put(done + (None, e))
        self.bg(work)

    def opts(self):
        out = {k: var.get() for k, var in self.v.items()}
        # the save folder's recorded volume serial rides along (not a widget: see __init__)
        out["outdir_serial"] = str(getattr(self, "_save_serial", None) or "")
        out["outdir_serial_path"] = getattr(self, "_save_serial_path", "")
        return out

    def save_settings(self):
        try:  # the layout rides along on every save, so a crash keeps it too
            self._remember_layout()
        except Exception:
            pass
        try:
            write_atomic(SETTINGS_FILE, json.dumps(self.opts(), indent=2))
        except OSError as e:
            from ripper.saver import note_save_failure
            note_save_failure("your settings", e)

    def save_settings_async(self):
        """Settings saved off the Tk thread: the caller builds the snapshot
        (the options and layout only change there), the saver thread writes it -
        used by heading clicks, which must not wait on the settings file's fsync."""
        try:  # the layout rides along, as in save_settings
            self._remember_layout()
        except Exception:
            pass
        _settings_saver().submit(json.dumps(self.opts(), indent=2))


def write_scaling_debug(base, root, sw, sh, dpi, scale, w, h):
    """One-line scaling diagnostic (overwritten each start) so display sizing can be
    checked from a run someone else had - only written when RR_SCALING_DEBUG is set
    (F0-3: the app used to drop this dev file in the app folder on every start)."""
    if not os.environ.get("RR_SCALING_DEBUG"):
        return
    try:
        with open(os.path.join(base, "scaling_debug.txt"), "w", encoding="utf-8") as _d:
            _d.write("Royal Ripper scaling diagnostic\n")
            _d.write("  python: %s\n" % sys.version.split()[0])
            _d.write("  primary screen (winfo): %dx%d\n" % (root.winfo_screenwidth(), root.winfo_screenheight()))
            _d.write("  window's monitor: %dx%d\n" % (sw, sh))
            _d.write("  window's monitor dpi scale: %.3f\n" % dpi)
            _d.write("  ui scale: %.3f\n" % scale)
            _d.write("  window: %dx%d\n" % (w, h))
    except Exception:
        pass


def _monitor_dpi_scale(mon):
    """Windows' scaling factor for one particular monitor (1.0 = 100%) - the right answer
    when monitors disagree, e.g. a 200% laptop panel next to a 100% desktop. None when it
    can't be asked or the answer is nonsense, so callers fall back to the system scale."""
    if not IS_WIN or not mon:
        return None
    try:
        import ctypes
        dx, dy = ctypes.c_uint(), ctypes.c_uint()
        # 0 = MDT_EFFECTIVE_DPI: the scale Windows actually applies to apps on that monitor
        if ctypes.windll.shcore.GetDpiForMonitor(mon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
            scale = dx.value / 96.0
            if _sane_dpi(scale):
                return scale
    except Exception:
        pass
    return None


def _screen_for_window(root):
    """(width, height) in physical pixels of the monitor the window is actually on, so a
    second (non-primary) display is sized correctly too. Falls back to the primary
    screen's dimensions when the Windows API can't be reached."""
    if IS_WIN:
        try:
            import ctypes

            class _MONINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint),
                            ("rcMonitor", ctypes.c_int * 4),
                            ("rcWork", ctypes.c_int * 4),
                            ("dwFlags", ctypes.c_uint)]
            mi = _MONINFO()
            mi.cbSize = ctypes.sizeof(_MONINFO)
            mon = _monitor_of_window(root)
            if mon and ctypes.windll.user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                w = abs(mi.rcMonitor[2] - mi.rcMonitor[0])
                h = abs(mi.rcMonitor[3] - mi.rcMonitor[1])
                if w > 0 and h > 0:
                    return w, h
        except Exception:
            pass
    try:
        return root.winfo_screenwidth(), root.winfo_screenheight()
    except Exception:
        return 1920, 1080


def _scale_for(dpi, screen_h=None):
    """The maths behind ui_scale, on its own so it can be tested without a display.
    Works for any resolution - there is no table of known screens, just a smooth ratio:
    the resolution factor is screen_h / 1080 (720p -> 0.67, 1080p -> 1.0, 1440p -> 1.33,
    4K and everything above capped at 1.5), multiplied by Windows' DPI scale, clamped to
    [_SCALE_MIN, _SCALE_MAX]. When screen_h is unknown the resolution is ignored; when
    the DPI can't be detected, callers pass 1.0 and the resolution does the adapting."""
    res = 1.0
    if screen_h:
        res = min(_RES_FACTOR_MAX, screen_h / _RES_REFERENCE)
    return min(_SCALE_MAX, max(_SCALE_MIN, dpi * res))


def _window_size(scale, sw, sh):
    """(width, height) for the main window on a sw x sh screen at the given UI scale:
    design pixels x scale, never bigger than 94% / 90% of the screen, and never squeezed
    below the design minimum while the screen has room."""
    w = max(min(int(1100 * scale), int(sw * 0.94)), min(860, int(sw * 0.94)))
    h = max(min(int(820 * scale), int(sh * 0.90)), min(540, int(sh * 0.90)))
    return w, h


def _pin_treeview_rowheight(root):
    """ttk::treeview rows keep the system-DPI height and ignore tk's scaling, so on a big
    display the queue's lines get cut in half. Pin the row height to the scaled font
    (+4 is the theme's usual padding). Re-run after a ttk theme switch too: dark mode
    swaps themes, and style settings don't follow it."""
    try:
        import tkinter.font as tkfont
        linespace = tkfont.nametofont("TkDefaultFont").metrics("linespace")
        ttk.Style(root).configure("Treeview", rowheight=linespace + 4)
    except Exception:
        pass


def _apply_tk_scaling(root, scale):
    """Make every font follow the UI scale: Tk's point-to-pixel ratio (so named fonts and
    explicit point sizes all scale together, without double-counting the DPI a
    high-DPI-aware process already applies to text - the old per-font scaling did exactly
    that, blowing fonts up on 125/150%), plus the Treeview row height, which ignores it."""
    try:
        # pixels per point: 96/72 is the 100% reference, multiplied by our factor
        root.tk.call("tk", "scaling", (96.0 / 72.0) * scale)
    except Exception:
        pass
    _pin_treeview_rowheight(root)


def ui_scale(root=None, screen_h=None, dpi=None):
    """The factor to multiply design pixels by so the interface is the same physical size
    on any screen and respects the user's Windows scaling - the maths is _scale_for,
    which handles any resolution. When dpi is given it is used directly (the window's own
    monitor, from _monitor_dpi_scale); otherwise the system DPI chain is asked, with every
    answer sanity-checked and the screen resolution as the final generic fallback. When a
    window is passed, Tk's scaling and the Treeview row height are set to match. Window
    sizes multiply their design pixels by the returned factor and clamp to the screen
    (_window_size)."""
    if dpi is None:
        dpi = _system_dpi_scale()
    scale = _scale_for(dpi, screen_h)
    if root is not None:
        _apply_tk_scaling(root, scale)
    return scale


# ------------------------------------------------------------------------ GUI


_SCALE_MIN, _SCALE_MAX = 0.75, 2.0  # never smaller/larger than this, whatever the screen
_RES_REFERENCE = 1080.0             # the design screen: 1080 lines -> resolution factor 1.0
_RES_FACTOR_MAX = 1.5               # 4K, 5K, 8K ... all share this ceiling


def _sane_dpi(scale):
    """True for a believable Windows scale factor (50%-400%). Remote-desktop and virtual
    display drivers sometimes return 0 or nonsense; such an answer must fall through to
    the next detection source instead of shrinking or blowing up the interface."""
    return bool(scale) and 0.5 <= scale <= 4.0


def _registry_dpi_scale():
    """Scaling factor from the registry - AppliedDPI is what Windows writes when the user
    picks 125/150/200% in Settings. Fallback for when the DPI APIs can't be reached.
    Returns 1.0 (the screen resolution then takes over, see _scale_for) if it can't be
    read or the value is nonsense."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop\WindowMetrics") as k:
            dpi, _ = winreg.QueryValueEx(k, "AppliedDPI")
            scale = int(dpi) / 96.0
            if _sane_dpi(scale):
                return scale
    except Exception:
        pass
    return 1.0


def _system_dpi_scale():
    """Windows' scaling factor for the system (1.0 = 100%, 1.25 = 125%, 1.5 = 150%):
    the DPI APIs in order, then the registry, else 1.0 - the screen resolution takes
    over as the generic fallback (see _scale_for). Every answer is sanity-checked, so
    a virtual display driver returning 0 or nonsense falls through to the next source.
    (GetDeviceCaps lives in gdi32, not user32 - an earlier version called the wrong
    DLL, so the probe always threw and silently fell through to the registry.)"""
    if not IS_WIN:
        return 1.0
    try:
        import ctypes
        try:
            scale = ctypes.windll.shcore.GetDpiForSystem() / 96.0
            if _sane_dpi(scale):
                return scale
        except Exception:
            pass
        try:
            dc = ctypes.windll.user32.GetDC(None)
            try:
                scale = ctypes.windll.gdi32.GetDeviceCaps(dc, 88) / 96.0  # 88 = LOGPIXELSX
            finally:
                if dc:
                    ctypes.windll.user32.ReleaseDC(None, dc)
            if _sane_dpi(scale):
                return scale
        except Exception:
            pass
    except Exception:
        pass
    return _registry_dpi_scale()


def _monitor_of_window(root):
    """Handle of the monitor the window is on (MONITOR_DEFAULTTONEAREST), or None."""
    if not IS_WIN:
        return None
    try:
        import ctypes
        return ctypes.windll.user32.MonitorFromWindow(root.winfo_id(), 2)
    except Exception:
        return None
