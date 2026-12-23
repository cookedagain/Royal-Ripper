"""The queue tab and the worker: enqueueing, rows, receipts, the journal,
the worker loop, _run_recipe and the per-item machinery."""
import os
import re
import subprocess
import threading
import time
import json
import queue as queue_mod
import tkinter as tk
from types import SimpleNamespace
from tkinter import ttk, messagebox
from ripper.tools import SETUP_TOOLS

COLS = (("title", "Title / URL", 380), ("mode", "Mode", 90), ("status", "Status", 110),
        ("pct", "Progress", 80), ("speed", "Speed", 90), ("eta", "ETA", 70), ("size", "Size", 90))

# At least this long between size lookups on one site (1.4.1 task 12): a 40-episode
# season queued at once must not fire 40 requests back to back. (The weather gate
# site_calm wasn't used for this: it probes NZ connections for a failing site, it
# isn't a per-site timer.) Recorded per site when a lookup finishes.
SIZE_GAP_SECONDS = 3.0




import shutil
import tempfile
import ripper
from ripper.checkup import needs_account_hint, show_in_folder
from ripper.jobs import (phase_of, fingerprint_why, thumb_supported,
                           AUDIO_WORK, FILELOCK_TEXT, NET_RETRY_TEXT, SAVED_FIELDS, RenameStuck, SBS_REGISTERED_TEXT, SaveFolderGone, SmoothProgress, VIDEO_EXTS, _receipts_file, _sha256_file, aria2_args, auth_args, auth_failure, build_args, cached_session_folder, cbc_hit, clear_stale_session, convert_subs_subtitleedit, decode_verified, disk_free_gb, disk_minimum_gb, encode_file, encoder_name, explain_row_text, filelock_hit, fingerprints_match, load_queue, manifest_of, media_duration, media_fingerprint, move_finished, mux_mkvmerge, mux_pack, nm_phase, nm_row_text, notify, join_row_pump, ohash_from_streamhash, parse_progress, pick_subs, probe_size, quality_cap_note, run_capture, run_nm3u8, run_nm3u8_captured, safe_name, save_folder_problem, save_queue_async, scheduled_rate, seven_stream_state, seven_title_args, size_text, site_tagged_path, start_disk_note, start_row_pump, stored_fingerprint, stream_heights, sub_info, subtitle_problems, swap_candidates, tidy_short_fragments, verify_media, video_height, volume_serial, wait_site_calm, with_outdir, write_srt_sidecars)
from ripper.library import (add_history, archive_id, days_setting, expiry_of, in_archive, leaving_day,
                            leaving_note, probe_media, save_thumbnail, show_season_move, show_season_rel,
                            unseen_episodes, write_nfo)
from ripper.logs import friendly_error, mask_args, scrub
from ripper.net import canonical_site, cert_hint, host_matches, proxy_for, tls_args, url_host
from ripper.nz import NZError, THREENOW_SHOW, TVNZ_SHOW, threenow_show_episodes, tvnz_show_episodes
from ripper.paths import APP_NAME, ARCHIVE_FILE, AUDIO_EXTS, AUTO_RETRY_WAIT, BIN_DIR, EXE, FRAGMENTS, IS_WIN, LOG_DIR, MEDIA_EXTS, NO_WINDOW, PROG_TEMPLATE, SHOW_SEASON, SIGNIN_HINT, SYSTEM_INSTALL, TEMPLATES, VERSION, WEATHER_CAP, WEATHER_SPIN_CAP, _save_json, split_extra
from ripper.plugins import plugin_args
from ripper.sites import (BROWSER_LABEL, FIREFOX_SITES, IVIEW_LIST, PASSWORD_SITES, RecipeFallback,
                          SBS_SHOW, WORK_DIR, drop_login_configs, find_feed, firefox_cookie_copy,
                          firefox_site, is_audio_page,
                          login_site, recipe_for, saved_login_usable, sbs_leaving, signin_browser,
                          ten_repair_episode, ten_season_episodes, ten_season_of, ten_show_seasons,
                          ten_show_slug)
from ripper.tools import BAD_ENGINES, auto_assign_engines, engine_for, install_aria2c, is_virus_block, kill_tree, open_path, popen, sleep_label, tool_path, tool_version
from royalripper import seven_renditions, _slice_crawl, drm_suspect, fetch_dash_subs, fetch_text_tracks, frag_threads, hosted_download_retry, nm_protected_args, nz_prot_pssh, nz_resolve, protected_source_from_pages, widevine_keys_cached, widevine_keys_patient

_LOG_SAVER = None
_LOG_LOCK = threading.Lock()
_LOG_PENDING = []    # log blocks waiting for the saver's next append
LOG_KEEP_DAYS = 90   # daily logs older than this are pruned, once a session
                     # (the owner's Phase 0 decision: 90 days, not 30)
REPORT_LOGS = 3      # a problem report zips the 3 newest daily logs
                     # (checkup.make_problem_report) - the prune never takes one
_LOGS_PRUNED = False  # this session already pruned the old daily logs
_LOG_NAME = re.compile(r"^royalripper-(\d{4}-\d{2}-\d{2})\.txt$")


def _log_saver():
    """The daily log file's saver (replaced after a close, like the queue's):
    log batches append off the Tk thread, where one append could block for a
    fifth of a second on a USB stick."""
    global _LOG_SAVER
    if _LOG_SAVER is None or _LOG_SAVER.is_closed():
        from ripper.saver import SAVE_INTERVAL, Saver
        _LOG_SAVER = Saver(lambda poke: _append_log_lines(poke),
                           interval=SAVE_INTERVAL, name="log-saves")
    return _LOG_SAVER


def _append_log_lines(_poke=None):
    """The log saver's write fn: every pending block appended in one open.
    Blocks only leave the list once they're on disk - a failed write keeps them
    for the next flush."""
    global _LOGS_PRUNED
    with _LOG_LOCK:
        blocks = _LOG_PENDING[:]
    if not blocks:
        return
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        path = os.path.join(LOG_DIR, "royalripper-%s.txt" % time.strftime("%Y-%m-%d"))
        with open(path, "a", encoding="utf-8") as f:
            f.write("".join(blocks))
    except OSError as e:
        from ripper.saver import note_save_failure
        note_save_failure("the log file", e)
        _log_saver().submit(True)  # try again on the next window
        return
    with _LOG_LOCK:
        del _LOG_PENDING[:len(blocks)]  # exactly the blocks just written; newer ones stay
    if not _LOGS_PRUNED:   # first write of a session: the old daily logs go, on this
        _LOGS_PRUNED = True  # saver thread - never the window's (see _prune_old_logs)
        _prune_old_logs()


def _prune_old_logs(keep_days=None, now=None):
    """The daily log files would pile up forever: delete the ones older than
    LOG_KEEP_DAYS days (the owner's decision: 90). Runs on the log saver's
    thread once a session; anything that isn't a dated royalripper log is left
    alone, and the REPORT_LOGS newest dated logs always stay - they are the
    ones a problem report zips (checkup.make_problem_report takes the 3 newest
    by mtime), so a report can never lose its logs to the prune. |keep_days|
    and |now| are injectable so tests don't wait a month."""
    keep = LOG_KEEP_DAYS if keep_days is None else keep_days
    now = time.time() if now is None else now
    cut = time.strftime("%Y-%m-%d", time.localtime(now - max(0, keep) * 86400))
    try:
        names = [n for n in os.listdir(LOG_DIR) if _LOG_NAME.match(n)]
    except OSError:
        return

    def newest_last(name):
        try:
            return (os.path.getmtime(os.path.join(LOG_DIR, name)), name)
        except OSError:
            return (0.0, name)

    keep_names = set(sorted(names, key=newest_last)[-REPORT_LOGS:])
    for name in names:
        m = _LOG_NAME.match(name)
        if name in keep_names or not (m and m.group(1) < cut):
            continue
        try:
            os.remove(os.path.join(LOG_DIR, name))
        except OSError:
            pass  # best effort - whatever survived goes next session

# The ways yt-dlp says it couldn't read the browser's cookies (the same family
# ripper.logs maps to plain words) - these are worth one private-copy retry for Firefox.
COOKIE_READ = re.compile(r"could not find .*cookies|failed to decrypt with dpapi|"
                         r"could not copy .* cookie|cookies database|failed to load cookies", re.I)

# When the queue is done, Sleep / Shut down gets this many seconds of countdown
# window (with a big Cancel button) before the Windows command runs.
WHEN_DONE_SECONDS = 60

# The hang watchdog: a download tool that prints nothing new AND grows no file for
# WATCHDOG_DOWN seconds is hung - its process tree is killed and the row fails with
# plain words, and the queue carries on. The mux/encode steps can be silent by
# nature, so their stall limit is the longer WATCHDOG_MUX, judged by file growth
# alone. A gap between the watchdog's OWN ticks far longer than the tick interval
# (WATCHDOG_SLEEP) is the PC having slept, not a tool hanging: every running row's
# no-progress clock restarts and one plain line says so. (These are module
# constants, not Settings: tests shrink them via plain app attributes -
# watchdog_down / watchdog_mux / watchdog_sleep / watchdog_tick / watch_clock.)
WATCHDOG_DOWN = 600
WATCHDOG_MUX = 1800
WATCHDOG_SLEEP = 120
WATCHDOG_TICK = 5.0


def _watch_minutes(seconds):
    """600 -> '10 minutes', 90 -> '90 seconds' - for the plain words."""
    if seconds >= 120:
        return "%g minutes" % (seconds / 60.0)
    return "%g seconds" % seconds


class QueueMixin:
    def _enqueue(self, url, o, label=None, extra=None, probe=True):
        self._maybe_ask_ten_login(url)
        if label is None:
            label = "Audio " + o["audio_fmt"] if o["mode"] == "Audio" else o["quality"] + " " + o["container"]
        iid = self.tree.insert("", "end", values=(url, label, "Queued", "", "", "", ""))
        self.items[iid] = dict({"url": url, "opts": dict(o), "status": "Queued"}, **(extra or {}))
        if probe:  # a watch-list check adds rows quietly: sizes come when the user looks
            self._size_soon(iid)
        return iid

    # ---- size before downloading (1.4.1 task 10, paced per the follow-up): after a
    # row is queued, one background worker asks yt-dlp what the row's chosen format
    # would weigh and the answer lands in the Size column - one lookup at a time, at
    # most one per site, never while that site is downloading, and never for a site
    # that signs in with a password (10: a lookup must never touch the saved
    # sign-in, so it reads "?"). The answer is cached per URL + options, and nothing
    # is ever downloaded.
    def _size_soon(self, iid):
        if not self.v["size_estimates"].get():
            return
        it = self.items.get(iid)
        if not it or it["status"] != "Queued":
            return
        key = self._size_key(it["url"], it["opts"])
        cache = self.__dict__.setdefault("_size_cache", {})
        if key in cache:  # already looked this link up with these options
            self._apply_size(iid, size_text(cache[key]), cache[key])
            return
        waiting = self.__dict__.setdefault("_size_waiting", set())
        if iid in waiting:
            return
        waiting.add(iid)
        self.__dict__.setdefault("_size_q", queue_mod.Queue()).put(iid)
        if not getattr(self, "_size_thread", None):
            self._size_thread = True
            self.bg(self._size_worker)

    def _size_key(self, url, o):
        return json.dumps([url, o], sort_keys=True, default=str)

    def _size_site(self, url):
        """The per-site key a lookup paces by: the link's canonical site, or its own
        host when canonical_site doesn't know it."""
        return canonical_site(url_host(url)) or url_host(url) or ""

    def _site_downloading(self, site):
        """True while a download of |site| is running - a lookup would read the same
        pages that download is reading, so it steps aside. Runs on the worker thread
        while the window thread adds rows, so a queue that changes under it just
        reads as quiet for this round."""
        try:
            return any(i.get("status") in ("Working", "Recording")
                       and self._size_site(i.get("url", "")) == site
                       for i in list(self.items.values()))
        except RuntimeError:
            return False

    def _size_worker(self):
        """Runs on its own daemon thread for the app's whole life: works through the
        pending rows one yt-dlp lookup at a time (so never two lookups at once, let
        alone two for the same site). Only plain data is touched here - the answer
        lands on the window thread through the pump."""
        q = self.__dict__.setdefault("_size_q", queue_mod.Queue())
        while True:
            iid = q.get()
            if self._size_pace(iid):
                self._size_one(iid)

    def _size_pace(self, iid):
        """The per-site pacing a lookup gets, like the downloads' own gates: while a
        download of the row's site is running the row goes back in the pending line
        and is tried again a moment later; and one site's lookups are spaced at least
        SIZE_GAP_SECONDS apart. -> True when it can be looked up now."""
        it = self.items.get(iid)
        if not it or it.get("status") != "Queued":
            self.__dict__.setdefault("_size_waiting", set()).discard(iid)
            return False
        site = self._size_site(it["url"])
        if self._site_downloading(site):
            time.sleep(2)
            self.__dict__.setdefault("_size_q", queue_mod.Queue()).put(iid)
            return False
        last = self.__dict__.setdefault("_size_last", {}).get(site)
        if last is not None:
            left = SIZE_GAP_SECONDS - (time.time() - last)
            if left > 0:
                time.sleep(left)  # the previous lookup on this site only just finished
        return True

    def _size_one(self, iid):
        it = self.items.get(iid)
        if not it or it["status"] != "Queued":
            return
        self.__dict__.setdefault("_size_waiting", set()).discard(iid)
        key = self._size_key(it["url"], it["opts"])
        cache = self.__dict__.setdefault("_size_cache", {})
        if key not in cache:
            if login_site(it["url"]):
                cache[key] = None  # 10 signs in with a password: a lookup never does
            else:
                locks = self.__dict__.setdefault("_size_site_locks", {})
                site = self._size_site(it["url"])
                with locks.setdefault(site, threading.Lock()):
                    if key not in cache:  # answered while this one waited, maybe
                        n = None
                        exe = tool_path("yt-dlp")
                        if exe:
                            try:
                                n = probe_size(exe, it["url"], it["opts"])
                            except Exception:
                                n = None
                            self.__dict__.setdefault("_size_last", {})[site] = time.time()
                        cache[key] = n  # the bytes, or None -> the cell reads "?"
        self._apply_size(iid, size_text(cache[key]), cache[key])

    def _apply_size(self, iid, text, n):
        """Land a row's size on the window thread: the Size cell and the item's
        record (which is how it survives a restart), then the summary so the
        queue's total moves."""
        def go():
            it = self.items.get(iid)
            if it is None:
                return
            it["size"], it["size_bytes"] = text, n
            if self.tree.exists(iid):
                self.tree.set(iid, "size", text)
            self._summary()
        self.ui(go)

    def _on_tab_seen_queue(self, event=None):
        """The user is looking at the queue tab (it's the first tab): rows waiting
        for a size estimate - a watch-list check adds its rows without looking any
        up - start theirs now, so the Size column fills when the user looks."""
        try:
            if self.tabs.index(self.tabs.select()) != 0:
                return None
        except Exception:
            return None
        items = getattr(self, "items", None)
        if not items:
            return None
        for iid, it in list(items.items()):
            if it.get("status") == "Queued" and not it.get("size"):
                self._size_soon(iid)
        return None

    def _queued_bytes(self):
        """The estimated size of the rows that still have to download, in bytes
        (0 when nothing knows its size yet). A working row counts its full size -
        close enough for a fit check."""
        return sum(i.get("size_bytes") or 0 for i in self.items.values()
                   if i.get("size_bytes") and i["status"] in ("Queued", "Working", "Paused"))

    def _start_disk_log(self, free):
        """The save-drive line for the Start-up log: the free space, and next to it
        the queue's estimated total when the Size column knows enough."""
        need = self._queued_bytes()
        extra = ""
        if need:
            extra = " - the queued downloads need about %s" % size_text(need)
            if need > free * 1024 ** 3:
                extra += ", more than the drive has"
        return "Save drive: %.1f GB free%s." % (free, extra)

    # ---- show search
    def _save_queue_soon(self):
        if getattr(self, "_queue_save_pending", False):
            return
        self._queue_save_pending = True

        def go():
            self._queue_save_pending = False
            try:
                save_queue_async(list(self.items.values()))
            except Exception:
                pass
        self.root.after(1500, go)

    def _restore_queue(self):
        saved = load_queue()
        if not saved:
            return
        for it in saved:
            o = dict(self.opts(), **it["opts"])
            st = it.get("status") if it.get("status") in ("Queued", "Failed", "Stopped", "Paused") else "Queued"
            label = "Audio " + o.get("audio_fmt", "") if o.get("mode") == "Audio" else "%s %s" % (o.get("quality", ""), o.get("container", ""))
            # the stored title shows in the Title / URL column (it used to land in Speed, task 12)
            iid = self.tree.insert("", "end", values=(it.get("title") or it["url"], label, it.get("shown") or st,
                                                      "", "", "", it.get("size", "")))
            self.items[iid] = {"url": it["url"], "opts": o, "status": st, "title": it.get("title", ""),
                               "shown": it.get("shown", ""),
                               "size": it.get("size", ""), "size_bytes": it.get("size_bytes")}
        n_q = sum(1 for it in saved if it.get("status") in ("Queued", "Working"))
        self.log("Restored %d download(s) from last time%s." % (len(saved), " - press Start to carry on" if n_q else ""))
        for iid, it in self.items.items():
            if not it.get("size"):  # rows saved before the Size column get one quietly
                self._size_soon(iid)
        self._summary()

    # ---- 1.0.8: helper tools kept up to date
    def _row_file(self, iid):
        item = self.items.get(iid) or {}
        for f in reversed(item.get("files") or []):
            if os.path.exists(f):
                return f
        return None

    def _row_double_click(self, event):
        iid = self.tree.identify_row(event.y)
        item = self.items.get(iid)
        if not item:
            return
        f = self._row_file(iid)
        if item["status"] == "Failed":
            self.report_item(iid)
        elif f:
            show_in_folder(f)
        elif item["status"] == "Done":
            open_path(item["opts"]["outdir"])

    def _menu_selection(self, iid):
        """Right-click: a click on a row outside the selection selects just that row;
        a click inside the selection keeps the multi-selection, so the menu's actions
        hit every selected row."""
        if iid not in self.tree.selection():
            self.tree.selection_set(iid)
        return list(self.tree.selection())

    def _movable(self, iid):
        """A row the move/download-next actions may reorder: anything not running."""
        it = self.items.get(iid) or {}
        return it.get("status") not in ("Working", "Recording", "Scheduled") and not it.get("live")

    def _pause_state(self, sel):
        """(enabled, menu label) for Pause over the selected rows. A queued row or a
        running row whose download is a tool process can be paused. A running row
        whose download runs inside Royal Ripper (the slice crawler) can't be
        half-stopped, and a live recording is stopped, not paused."""
        rows = [self.items.get(s, {}) for s in sel]
        if any(it.get("live") for it in rows):
            return False, "Pause (a recording can't be paused - stop it instead)"
        if any(it.get("status") == "Working" and it.get("in_process") for it in rows):
            return False, "Pause (this download can't be paused - let it finish or Remove it after it stops)"
        ok = any(it.get("status") in ("Queued", "Working") and not it.get("live") for it in rows)
        return ok, "Pause"

    def _stop_live_clicked(self, iid):
        """The row menu's Stop / Cancel recording: confirm first - stopping keeps
        whatever has been recorded so far."""
        item = self.items.get(iid) or {}
        if not messagebox.askyesno(APP_NAME, "Stop this recording?\n\nWhat's been recorded so far is kept."
                                   if item.get("status") == "Recording" else "Cancel this scheduled recording?"):
            return
        self.stop_live(iid)

    def _row_menu(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid or iid not in self.items:
            return
        sel = self._menu_selection(iid)
        item = self.items[iid]
        f = self._row_file(iid)
        stats = [self.items.get(s, {}).get("status", "") for s in sel]
        movable = any(self._movable(s) for s in sel)
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label="Play / open the file", state="normal" if f else "disabled",
                      command=lambda: open_path(f))
        m.add_command(label="Show in folder", command=lambda: show_in_folder(f) if f else open_path(item["opts"]["outdir"]))
        m.add_separator()
        if item.get("live"):
            m.add_command(label="Stop recording (what's recorded is kept)"
                          if item["status"] == "Recording" else "Cancel recording",
                          state="normal" if item["status"] in ("Recording", "Scheduled") else "disabled",
                          command=lambda: self._stop_live_clicked(iid))
        m.add_command(label="Move up", state="normal" if movable else "disabled",
                      command=lambda: self._move_selected(-1))
        m.add_command(label="Move down", state="normal" if movable else "disabled",
                      command=lambda: self._move_selected(1))
        m.add_command(label="Download next", state="normal" if any(
            s in ("Queued", "Paused") for s in stats) else "disabled", command=self._download_next)
        pausable, pause_label = self._pause_state(sel)
        m.add_command(label=pause_label, state="normal" if pausable else "disabled",
                      command=self._pause_selected)
        m.add_command(label="Resume", state="normal" if "Paused" in stats else "disabled",
                      command=self._resume_selected)
        m.add_command(label="Retry", state="normal" if any(
            s in ("Failed", "Stopped", "Done") for s in stats) else "disabled",
                      command=self._retry_selected)
        m.add_command(label="Remove from list", state="disabled" if any(
            s in ("Working", "Recording") for s in stats) else "normal", command=self.remove_selected)
        m.add_command(label="Copy link", command=lambda: (self.root.clipboard_clear(), self.root.clipboard_append(item["url"])))
        m.add_command(label="Why is it doing this?", command=lambda: self._explain_row(iid))
        m.add_command(label="Make a report for this item", state="normal" if item.get("log") else "disabled",
                      command=lambda: self.report_item(iid))
        try:
            m.tk_popup(event.x_root, event.y_root)
        finally:
            m.grab_release()

    def _explain_row(self, iid):
        """Right-click > 'Why is it doing this?': the phase in plain words, then
        the item's own log lines. Running rows read the worker's live log (the
        item holds the list while it runs); finished rows read the final one."""
        item = self.items.get(iid)
        if not item:
            return
        shown = self.tree.set(iid, "status") if self.tree.exists(iid) \
            else item.get("shown") or item.get("status") or ""
        para, lines = explain_row_text(item.get("status") or "", shown, item.get("log"))
        win = tk.Toplevel(self.root)
        win.title("Why is it doing this?")
        win.transient(self.root)
        ttk.Label(win, wraplength=520, justify="left", font=("Segoe UI", 10, "bold"),
                  text=(item.get("title") or item["url"])).pack(anchor="w", padx=14, pady=(14, 2))
        ttk.Label(win, wraplength=520, justify="left", foreground="#555",
                  text='the row says "%s"' % shown).pack(anchor="w", padx=14, pady=2)
        ttk.Label(win, wraplength=520, justify="left", text=para).pack(anchor="w", padx=14, pady=6)
        if lines:
            ttk.Label(win, wraplength=520, justify="left", foreground="#888",
                      text="What it logged for this item (latest %d):" % len(lines)
                      ).pack(anchor="w", padx=14, pady=(6, 2))
            box = tk.Text(win, height=min(14, max(4, len(lines))), width=76, wrap="none",
                          font=("Consolas", 9))
            box.pack(fill="both", expand=True, padx=14, pady=(0, 4))
            box.insert("1.0", "\n".join(lines))
            box.configure(state="disabled")
        else:
            ttk.Label(win, wraplength=520, justify="left", foreground="#888",
                      text="It hasn't started yet, so nothing is logged for it."
                      ).pack(anchor="w", padx=14, pady=4)
        ttk.Button(win, text="Close", command=win.destroy).pack(pady=(2, 12))
        win.lift()

    def _retry_one(self, iid):
        it = self.items.get(iid)
        if it and it.get("live"):
            if it["status"] not in ("Recording", "Scheduled"):
                self.live_stop.discard(iid)
                it["status"] = "Scheduled"
                self._start_live(iid)
            return
        if it and it["status"] != "Working":
            self._requeue_row(iid)
            self._summary()

    # ---- small helpers
    def remove_selected(self):
        for iid in self.tree.selection():
            if self.items.get(iid, {}).get("status") not in ("Working", "Recording"):
                if self.items.get(iid, {}).get("live"):
                    self.stop_live(iid)
                self.tree.delete(iid)
                self.items.pop(iid, None)
        self._summary()

    def clear_finished(self):
        for iid, it in list(self.items.items()):
            if it["status"] in ("Done", "Failed", "Stopped"):
                self.tree.delete(iid)
                del self.items[iid]
        self._summary()

    def _requeue_row(self, iid, status="Queued", row_text=None):
        """Put a row back in the waiting state: the item's status is set and the row
        shows it in the Status column with progress, speed and ETA cleared. row_text
        lets the row carry a note ('Queued (auto-retry)') while the item's real status
        stays 'Queued' so the worker will claim it. The size estimate is kept - the
        options haven't changed."""
        it = self.items[iid]
        it["status"] = status
        if self.tree.exists(iid):
            self.tree.item(iid, values=(it["url"], self.tree.set(iid, "mode"),
                                        row_text or status, "", "", "", it.get("size", "")))

    def retry_failed(self):
        for iid, it in self.items.items():
            if it["status"] in ("Failed", "Stopped") and not it.get("live"):
                self._requeue_row(iid)
        self._summary()

    # ---- queue control (1.4.1 task 4): reorder, download next, pause / resume
    def _sync_order(self):
        """The claim order is the items dict's order (the worker threads can't touch
        Tk widgets), so every tree move is copied into the dict - and the next
        save_queue call then writes the new order too."""
        items = self.items
        ordered = {}
        for iid in self.tree.get_children():
            if iid in items:
                ordered[iid] = items[iid]
        for iid, it in items.items():  # anything the tree no longer shows stays at the end
            ordered.setdefault(iid, it)
        self.items = ordered

    def _move_selected(self, delta):
        """Move the selected rows up or down one place, block intact (Ctrl+Up/Down
        and the row menu). Rows that are running don't move."""
        order = list(self.tree.get_children())
        sel = set(self.tree.selection())
        picked = [i for i in order if i in sel and self._movable(i)]
        if not picked:
            return "break"
        if delta < 0:
            for iid in picked:  # topmost first, so a block keeps its shape
                n = order.index(iid)
                if n > 0 and order[n - 1] not in sel:
                    order[n - 1], order[n] = order[n], order[n - 1]
        else:
            for iid in reversed(picked):  # bottommost first
                n = order.index(iid)
                if n < len(order) - 1 and order[n + 1] not in sel:
                    order[n + 1], order[n] = order[n], order[n + 1]
        for pos, iid in enumerate(order):
            self.tree.move(iid, "", pos)
        self._sync_order()
        self._save_queue_soon()
        return "break"

    def _download_next(self):
        """Move the selected rows to the front of the queue - the next rows the
        workers claim."""
        order = list(self.tree.get_children())
        sel = set(self.tree.selection())
        picked = [i for i in order if i in sel and self._movable(i)
                  and self.items.get(i, {}).get("status") in ("Queued", "Paused")]
        if not picked:
            return
        rest = [i for i in order if i not in set(picked)]
        for pos, iid in enumerate(picked + rest):
            self.tree.move(iid, "", pos)
        self._sync_order()
        self.log("Download next: %d row(s) moved to the front of the queue." % len(picked))
        self._save_queue_soon()

    def _pause_selected(self):
        """Pause the selected rows. A queued one just waits; a running one is asked to
        stop after this attempt and its processes are ended, so yt-dlp's partial
        files stay where they are."""
        for iid in self.tree.selection():
            item = self.items.get(iid)
            if not item or item.get("live"):
                continue
            if item["status"] == "Working":
                if item.get("in_process"):
                    self.log("This download can't be paused - let it finish, or Remove it once it stops.")
                    continue
                item["pause_req"] = True
                for p in list(self.__dict__.get("_row_procs", {}).get(iid, ())):
                    kill_tree(p)
                self.log("Pausing %s - it stops this attempt and waits." %
                         (item.get("title") or item["url"]))
            elif item["status"] == "Queued":
                self._requeue_row(iid, "Paused")
                self.log("Paused %s - it hadn't started yet." % (item.get("title") or item["url"]))
        self._summary()

    def _resume_selected(self):
        """Resume the selected paused rows: back into the queue. The log says whether
        yt-dlp will pick up from the partial files it left or start from the top."""
        for iid in self.tree.selection():
            item = self.items.get(iid)
            if not item or item.get("live") or item["status"] != "Paused":
                continue
            gone = 0
            for t in item.pop("paused_step_tmps", None) or []:  # the half-written
                try:                                            # re-encode / mux output
                    os.remove(t)
                    gone += 1
                except OSError:
                    pass
            if gone:
                self.log("Deleted %d half-written output file(s) from the interrupted step - "
                         "the step will be redone." % gone)
            n = item.pop("paused_partials", 0) or 0
            self.log("Resuming %s%s." % (item.get("title") or item["url"],
                      " - its %d partial file(s) are kept and the download picks up from them" % n
                      if n else " - no partial file was left, so it starts from the top"))
            self._requeue_row(iid, "Queued", "Queued (resumed)")
        self._summary()

    def _partial_stems(self, item):
        """How many of this row's downloads are part-way - yt-dlp's .part / .ytdl
        files newer than the row started - for the pause and resume log lines."""
        outdir, started = item["opts"].get("outdir") or "", item.get("started", 0)
        stems = set()
        for root, dirs, files in os.walk(outdir):
            for f in files:
                low = f.lower()
                if not (low.endswith((".part", ".ytdl")) or re.search(r"\.part-frag\d+$", low)):
                    continue
                try:
                    if os.path.getmtime(os.path.join(root, f)) < started - 5:
                        continue
                except OSError:
                    continue
                stems.add(re.sub(r"(\.part-frag\d+)?\.(part|ytdl)$", "", f))
        return len(stems)

    def _apply_pause(self, item, result):
        """A pause asked while the attempt ran: its processes were ended and yt-dlp's
        partial files stay, so the row lands as Paused, not Failed. A row that finished
        anyway stays Done."""
        if item.pop("pause_req", None) and result != "Done":
            result = self._paused_result(item)
        return result

    def _paused_result(self, item):
        """The worker's attempt unwound because the row was paused (not failed): say
        whether a resume will pick up from the partial files or start from the top,
        and remember any half-written re-encode / mux output so resume can clear it
        and the step is redone."""
        n = self._partial_stems(item)
        tmps = [t for t in (item.pop("step_tmps", None) or []) if os.path.isfile(t)]
        if tmps:
            item["paused_step_tmps"] = tmps
            redos = [s for s in (item.pop("step_redo", None) or []) if os.path.isfile(s)]
            if redos:
                item["redo_encode"] = redos
        else:
            item.pop("step_redo", None)
        item["paused_partials"] = n
        self.log("Paused %s - %s" % (item["url"],
                 "%d download(s) were part-way; resuming picks up from them." % n if n
                 else "nothing was part-way yet; it starts from the top when you resume."))
        return "Paused"

    def _retry_selected(self):
        """Retry every selected row that can retry (the row menu's Retry with a
        multi-selection); _retry_one skips the ones that can't."""
        for iid in self.tree.selection():
            self._retry_one(iid)
        self._summary()

    # ---- start later (1.4.1 task 5)

    def _later_button(self):
        """The queue bar's Start later button: opens the time picker, or - once a
        timed start is waiting - cancels it (the button then reads Cancel start)."""
        if getattr(self, "_timed_start_after", None):
            self._timed_start_cancel()
            return
        self._start_later_dialog()

    def _start_later_dialog(self):
        """'Start the queue at ...': hour and minute pickers plus today/tomorrow.
        Royal Ripper has to stay open for the timed start to fire - the dialog says
        so, because if the app is closed, nothing happens."""
        win = tk.Toplevel(self.root)
        win.title("Start the queue later")
        win.transient(self.root)
        f = ttk.Frame(win)
        f.pack(fill="both", expand=True, padx=14, pady=10)
        r = ttk.Frame(f)
        r.pack(anchor="w")
        ttk.Label(r, text="Start the queue at").pack(side="left")
        hours = ["%02d" % n for n in range(24)]
        minutes = ["%02d" % (5 * n) for n in range(12)]
        hh = tk.StringVar(value=hours[(time.localtime().tm_hour + 1) % 24])
        mm = tk.StringVar(value="00")
        ttk.Combobox(r, textvariable=hh, state="readonly", width=5, values=hours).pack(side="left", padx=4)
        ttk.Label(r, text=":").pack(side="left")
        ttk.Combobox(r, textvariable=mm, state="readonly", width=5, values=minutes).pack(side="left", padx=4)
        day = tk.StringVar(value="today")
        dr = ttk.Frame(f)
        dr.pack(anchor="w", pady=(6, 0))
        for text, val in (("Today", "today"), ("Tomorrow", "tomorrow")):
            ttk.Radiobutton(dr, text=text, value=val, variable=day).pack(side="left")
        ttk.Label(f, foreground="#888", wraplength=380, justify="left", text=(
            "The queue starts by itself at that time. Royal Ripper has to stay open - "
            "if the app is closed, nothing happens.")).pack(anchor="w", pady=6)
        b = ttk.Frame(f)
        b.pack(fill="x", pady=(4, 0))
        ttk.Button(b, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(b, text="Set it", command=lambda: (
            self._timed_start_set(hh.get(), mm.get(), day.get()) and win.destroy())).pack(side="right", padx=6)
        win.protocol("WM_DELETE_WINDOW", win.destroy)
        win.lift()

    def _timed_start_set(self, h, m, day="today"):
        """Arm the timed start for h:m today or tomorrow; a time that has already
        gone today is refused. -> True when armed."""
        try:
            hh, mm = int(h), int(m)
        except ValueError:
            return False
        lt = time.localtime()
        target = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + (1 if day == "tomorrow" else 0),
                              hh, mm, 0, 0, 0, -1))
        if day != "tomorrow" and target <= time.time():
            messagebox.showinfo(APP_NAME, "That time today has already gone - pick a "
                                          "later time, or choose tomorrow.")
            return False
        self._timed_start_cancel(silent=True)  # re-arming replaces the previous timer
        when = "%02d:%02d %s" % (hh, mm, day)
        self._timed_start_when = when
        self._timed_start_after = self.root.after(
            max(1000, int((target - time.time()) * 1000)), self._timed_start_go)
        if hasattr(self, "b_later"):
            self.b_later.configure(text="Cancel start")
        self.log("The queue will start by itself at %s." % when)
        self._summary()
        return True

    def _timed_start_cancel(self, silent=False):
        """Drop the timed start (the button's Cancel, or a manual Start that makes
        it pointless). silent=True inside re-arming, where the new line tells it."""
        aid = getattr(self, "_timed_start_after", None)
        if aid:
            try:
                self.root.after_cancel(aid)
            except Exception:
                pass
        self.__dict__.pop("_timed_start_after", None)
        self.__dict__.pop("_timed_start_when", None)
        if hasattr(self, "b_later"):
            self.b_later.configure(text="Start later")
        if not silent:
            self.log("Cancelled the timed start.")
            self._summary()

    def _timed_start_go(self):
        """The timed start fired: start the queue - unless nothing is queued any
        more, in which case nothing happens beyond a line in the log."""
        self.__dict__.pop("_timed_start_after", None)
        when = self.__dict__.pop("_timed_start_when", None) or ""
        if hasattr(self, "b_later"):
            self.b_later.configure(text="Start later")
        if not any(i["status"] == "Queued" for i in self.items.values()):
            self.log("The timed start came around%s, but nothing is queued."
                     % (" (%s)" % when if when else ""))
            self._summary()
            return
        self.log("It's %s - starting the queue as planned." % when)
        self.start()

    # ---- when the queue is done (1.4.1 task 5)

    def _when_done_begin(self, mode):
        """The queue finished on its own: Sleep or Shut down the PC if the setting
        asks for it - but never over a running recording or a failure, and only
        once the 60-second countdown window has finished (its Cancel stops it)."""
        if mode not in ("Sleep", "Shut down"):
            return
        st = [i["status"] for i in self.items.values()]
        if "Failed" in st:
            self.log("The queue is done, but something failed, so the PC stays on.")
            return
        if self.running or any(i.get("live") or i.get("in_process") for i in self.items.values()):
            self.log("The queue is done, but a recording is running, so the PC stays on.")
            return
        self._when_done_mode = mode
        self._when_done_left = WHEN_DONE_SECONDS
        self._when_done_after = None
        # task 12: SetSuspendState hibernates when hibernation is on - label it so
        self._when_done_word = sleep_label() if mode == "Sleep" else ""
        try:
            self._when_done_window()
        except Exception:
            pass  # windowless tests keep counting down to the (mocked) command
        self.log("The queue is done: %s in %d seconds - press Cancel to stay up."
                 % (self._when_done_doing(), WHEN_DONE_SECONDS))
        self._when_done_after = self.root.after(1000, self._when_done_tick)

    def _when_done_doing(self, capital=False):
        """What the countdown will really do: 'hibernating'/'sleeping' (or
        'Hibernating'/'Sleeping'), 'shutting the PC down'/'Shutting down' - Hibernate
        when this PC's hibernation is on, since SetSuspendState then hibernates."""
        if self.__dict__.get("_when_done_mode") == "Sleep":
            word = self.__dict__.get("_when_done_word") or sleep_label()
            if capital:
                return "Hibernating" if word == "Hibernate" else "Sleeping"
            return "hibernating" if word == "Hibernate" else "sleeping"
        return "Shutting down" if capital else "shutting the PC down"

    def _when_done_window(self):
        """The 60-second countdown with the big Cancel button."""
        win = tk.Toplevel(self.root)
        self._when_done_win = win
        win.title("When the queue is done")
        win.transient(self.root)
        f = ttk.Frame(win)
        f.pack(fill="both", expand=True, padx=18, pady=14)
        self._when_done_msg = tk.StringVar(value="%s in %d seconds" % (
            self._when_done_doing(capital=True), self._when_done_left))
        ttk.Label(f, textvariable=self._when_done_msg, font=("", 12, "bold"),
                  wraplength=380, justify="center").pack(pady=(0, 10))
        ttk.Button(f, text="Cancel", command=self._when_done_cancel).pack(ipadx=24, ipady=8)
        win.lift()

    def _when_done_tick(self):
        self._when_done_left -= 1
        if self._when_done_left <= 0:
            mode = self._when_done_mode
            self.log("The queue is done - %s now." % self._when_done_doing())
            self._when_done_cleanup()
            self._power_now(mode)
            return
        msg = getattr(self, "_when_done_msg", None)
        if msg is not None:
            msg.set("%s in %d seconds" % (self._when_done_doing(capital=True), self._when_done_left))
        self._when_done_after = self.root.after(1000, self._when_done_tick)

    def _when_done_cancel(self):
        self._when_done_cleanup()
        self.log("Cancelled - the PC stays on.")

    def _when_done_cleanup(self):
        aid = getattr(self, "_when_done_after", None)
        if aid:
            try:
                self.root.after_cancel(aid)
            except Exception:
                pass
        win = getattr(self, "_when_done_win", None)
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        for k in ("_when_done_after", "_when_done_win", "_when_done_msg",
                  "_when_done_mode", "_when_done_left", "_when_done_word"):
            self.__dict__.pop(k, None)

    def _power_now(self, mode):
        """Windows' own commands: shutdown /s /t 0 to shut down, sleep via the
        power profiler's SetSuspendState. The tests mock these - nothing real
        ever sleeps from a test run."""
        if not IS_WIN:
            return
        word = sleep_label() if mode == "Sleep" else ""
        args = (["shutdown", "/s", "/t", "0"] if mode == "Shut down"
                else ["rundll32.exe", "powrprof.dll,SetSuspendState 0,1,0"])
        self.log("%s the PC now." % ("Shutting down" if mode == "Shut down" else
                                     "Hibernating" if word == "Hibernate" else "Sleeping"))
        subprocess.Popen(args, creationflags=NO_WINDOW)

    def _arm_auto_retry(self, iid, item, why):
        """The one automatic second try for a failed download (Settings > General),
        armed to fire about ten minutes later - site rough patches like a licence
        server's 502 storm usually pass by then. Returns the row label, extended
        when armed. The retried flag lives only in memory, so a fresh start of the
        app lets an old failure try once again."""
        if not item["opts"].get("autoretry") or item.get("retried") or item.get("live"):
            return why
        item["retried"] = True
        item["fail_why"] = why  # the weather-aware gate classifies the retry from this
        self.log("Will auto-retry this once in about %d minutes." % (AUTO_RETRY_WAIT // 60))
        timer = threading.Timer(AUTO_RETRY_WAIT, lambda: self.ui(
            lambda: self._auto_retry_due(iid)))
        timer.daemon = True
        timer.start()
        return why + " - will retry once in about %d minutes" % (AUTO_RETRY_WAIT // 60)

    def _auto_retry_due(self, iid):
        """The auto-retry timer fired (on the window thread): requeue the item unless
        the user has retried it themselves, removed it, or it isn't failed any more."""
        item = self.items.get(iid)
        if not item or item["status"] != "Failed":
            return
        if (item.get("opts") or {}).get("weatherretry", True):
            item["weather_check"] = True  # the worker asks the site to settle before trying
        self._requeue_row(iid, "Queued", "Queued (auto-retry)")
        self.log("Auto-retrying %s." % (item.get("title") or item["url"]))
        self._summary()
        if not self.running:
            self.start()

    def _weather_wait(self, iid, item):
        """The weather-aware retry's gate: ask the failing site to settle (two clean
        probes in a row) before the retry is spent. The row says what's happening;
        the wait is capped, so a stuck site can never hold the queue hostage."""
        status = lambda t: self.q.put(("item", iid, dict(status=t, speed="", eta="")))
        wait_site_calm(item.get("fail_why") or "", item["url"], status=status,
                       stop=lambda: self.stop_flag, log=self.log, cap=WEATHER_CAP)

    # ---- download receipts
    def _journal_start(self, item):
        """The download's receipt journal, carried on the item and kept across the
        automatic retry - the counters accumulate, never reset."""
        j = item.get("journal")
        if not j:
            j = item["journal"] = {"url": item["url"], "site": url_host(item["url"]) or "",
                                   "app": VERSION, "start": time.time(), "phases": [],
                                   "attempts": 0, "retries": 0,
                                   "quality": item["opts"].get("quality", "")}
        j["url"] = item["url"]  # a 10 season expansion or address repair may have moved it
        j["attempts"] += 1
        return j

    def _journal_note(self, item, **fields):
        """What the running route learned (which route ran, where the keys came from,
        the picture size picked) - a no-op when receipts are off or there's no journal."""
        j = item.get("journal")
        if j:
            for k, v in fields.items():
                if v:
                    j[k] = v

    def _journal_phase(self, iid, kw):
        """Every row status a running item announces, timestamped - the pump calls
        this for each item message, so no phase can dodge the receipt. The same
        status repeated (the percent ticks) isn't recorded twice, and months-long
        queues can't grow the list without bound."""
        try:
            j = (self.items.get(iid) or {}).get("journal")
            st = kw.get("status")
            if j and st and (not j["phases"] or j["phases"][-1][1] != st):
                j["phases"].append([round(time.time(), 3), st])
                del j["phases"][:-120]
        except Exception:
            pass

    def _write_receipt(self, item):
        """The finished download's receipt: engines, phases, counts, keys source,
        files with sizes and SHA-256. One .json per download in the receipts
        folder; a re-download overwrites its receipt. Never raises."""
        try:
            j = item.get("journal")
            files = [f for f in (item.get("files") or []) if f and os.path.isfile(f)]
            if not j or not files:
                return
            j["end"] = time.time()
            j["duration_s"] = round(j["end"] - j["start"], 1)
            j["tools"] = {name: tool_version(name) for name in
                          ("yt-dlp", "ffmpeg", "N_m3u8DL-RE", "aria2c")}
            if item.get("expires"):
                j["expires"] = item["expires"]
            if item.get("streamhash"):
                j["streamhash"] = item["streamhash"]  # per-stream packet hashes (decode-verify ran)
            j["files"] = [{"name": os.path.basename(f), "size": os.path.getsize(f),
                           "sha256": _sha256_file(f)} for f in files]
            stem = os.path.splitext(os.path.basename(files[0]))[0]
            safe = "".join(c if c not in '<>:"/\\|?*' else "_" for c in stem) or "download"
            path = _receipts_file(safe)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            _save_json(path, j)
            self.log("Wrote the receipt to receipts\\%s.receipt.json" % safe)
        except Exception as e:
            self.log("The receipt couldn't be written (%s)." % e)

    # ---- decode-verify: the ritual, automated
    def _decode_verify(self, iid, item, label):
        """Settings > General says so: the finished file is decoded all the way through
        before the app says Done - the release ritual, automated. The row says
        'Verifying' while it runs; success marks the row and the history, and a file
        that won't decode cleanly fails late, where the same net as any other failure
        (the auto-retry included) takes it from there."""
        if self.stop_flag or not item["opts"].get("decodeverify"):
            return "Done", label
        files = [f for f in item.get("files") or [] if f and os.path.splitext(f)[1].lower() in MEDIA_EXTS]
        if not files:
            return "Done", label
        self.q.put(("item", iid, {"status": "Verifying", "speed": "", "eta": ""}))
        self.log("Decoding %s to check it plays all the way through ..." % os.path.basename(files[0]))
        for f in files:
            ok, detail, hashes = decode_verified(f, stop=lambda: self.stop_flag)
            if hashes and not item.get("streamhash"):
                item["streamhash"] = hashes  # the site-changed compare's fingerprints, collected on the way
            if detail == "stopped":
                return "Stopped", label
            if ok:
                self._journal_note(item, verified=True)
                continue
            first = (detail.splitlines() or ["no answer from ffmpeg"])[0]
            self.log("Decoding found a problem in %s: %s" % (os.path.basename(f), first))
            return "Failed", "The file doesn't decode cleanly - the download failed late."
        item["decoded"] = True
        return "Done", "Done \u2713 (decode-verified)"

    # ---- the site-changed compare
    def _site_changed_resolve(self, iid, item, info, final, new_final, work, tag):
        """The compare verdict. Identical: the new copy is dropped, the row says the old
        one was kept, nothing is recorded twice. Changed: the user chooses - keep both
        (the site's copy filed beside yours under the service's name), replace (the old
        copy moved into a .old folder one level deep), or keep theirs.
        -> (result, errors, label), or the path to publish when the new copy won."""
        old_fp = item.get("site_compare")
        new_fp = media_fingerprint(new_final, ohash_from_streamhash(item.get("streamhash")))
        if new_fp and fingerprints_match(new_fp, old_fp):
            self.log("The site's copy is the same as the one you have (same size, length and streams).")
            shutil.rmtree(work, ignore_errors=True)
            item["infos"] = [dict(info, filepath=final, webpage_url=info.get("webpage_url") or item["url"])]
            return "Done", 0, "Done \u2713 - the site's copy is identical; kept the copy you had"
        why = fingerprint_why(new_fp, old_fp)
        ans, done = {}, threading.Event()
        self.ui(lambda: self._ask_site_changed(item.get("title") or os.path.basename(final), why,
                                               old_fp, new_fp, ans, done))
        while not done.wait(0.5):
            if self.stop_flag:
                break  # the run stopped: nothing gets lost - the new copy is kept
        choice = ans.get("choice") if done.is_set() else "both"
        if choice == "mine":
            shutil.rmtree(work, ignore_errors=True)
            self.log("Kept your copy; the site's copy was different (%s)." % why)
            item["infos"] = [dict(info, filepath=final, webpage_url=info.get("webpage_url") or item["url"])]
            return "Done", 0, "Done \u2713 - the site's copy changed; kept yours"
        if choice == "replace":
            old_dir = os.path.join(os.path.dirname(final), ".old")
            os.makedirs(old_dir, exist_ok=True)
            shutil.move(final, os.path.join(old_dir, os.path.basename(final)))
            shutil.move(new_final, final)
            self.log("Replaced your copy - the old one is kept in .old\\%s." % os.path.basename(final))
        else:  # keep both
            final = site_tagged_path(final, tag)
            shutil.move(new_final, final)
            self.log("Kept both - the site's copy saved as %s." % os.path.basename(final))
        return final

    def _ask_site_changed(self, title, why, old_fp, new_fp, ans, done):
        win = tk.Toplevel(self.root)
        win.title("The site's copy changed")
        win.transient(self.root)
        win.resizable(False, False)
        ttk.Label(win, wraplength=460, justify="left", font=("Segoe UI", 10, "bold"),
                  text=title).pack(anchor="w", padx=14, pady=(14, 4))
        ttk.Label(win, wraplength=460, justify="left", text=(
            "You already have this one, and the site's new copy is different: %s.\n\n"
            "Keep both files, replace your copy with the site's new one, or keep yours "
            "as it is?" % why)).pack(anchor="w", padx=14, pady=4)

        def pick(choice):
            ans.update(choice=choice)
            win.destroy()
            done.set()
        b = ttk.Frame(win)
        b.pack(fill="x", padx=14, pady=(6, 14))
        ttk.Button(b, text="Keep both", command=lambda: pick("both")).pack(side="left")
        ttk.Button(b, text="Replace mine", command=lambda: pick("replace")).pack(side="left", padx=6)
        ttk.Button(b, text="Keep mine", command=lambda: pick("mine")).pack(side="right")
        win.protocol("WM_DELETE_WINDOW", lambda: pick("mine"))
        win.lift()

    def _summary(self):
        if hasattr(self, "root"):
            self._save_queue_soon()
        st = [i["status"] for i in self.items.values()]
        done = sum(x in ("Done", "Failed", "Stopped") for x in st)
        self.total.configure(value=100 * done / len(st) if st else 0)
        n_paused = st.count("Paused")
        paused = (", %d paused" % n_paused) if n_paused else ""
        timed = getattr(self, "_timed_start_when", "")
        fit = ""
        tot = self._queued_bytes()
        if tot:  # the Size column knows enough to check the queue against the drive
            left = [i for i in self.items.values() if i["status"] in ("Queued", "Working", "Paused")]
            outdir = (left[0]["opts"].get("outdir") if left else None) or self.v["outdir"].get()
            free = disk_free_gb(outdir)
            if free is not None and tot > free * 1024 ** 3:
                fit = ("  -  the queue needs about %s but the save drive has only %.1f GB free"
                       % (size_text(tot), free))
        self.status.set("%d queued, %d done, %d failed%s%s%s%s" % (
            st.count("Queued"), st.count("Done"), st.count("Failed"), paused,
            "  -  running" if self.running else "",
            "  -  starts %s" % timed if timed else "",
            fit))

    # ---- per-download-thread state (several downloads can run at once)
    _tls = threading.local()

    def _proc_get(self):
        return getattr(QueueMixin._tls, "proc", None)

    def _proc_set(self, p):
        running = self.__dict__.setdefault("_running_procs", set())
        rows = self.__dict__.setdefault("_row_procs", {})
        row = getattr(QueueMixin._tls, "row", "")
        old = getattr(QueueMixin._tls, "proc", None)
        if old is not None:
            running.discard(old)
            got = rows.get(row)
            if got:
                got.discard(old)
                if not got:
                    rows.pop(row, None)
        QueueMixin._tls.proc = p
        if p is not None:
            running.add(p)
            rows.setdefault(row, set()).add(p)
    proc = property(_proc_get, _proc_set)
    item_lines = property(lambda self: getattr(QueueMixin._tls, "item_lines", None),
                          lambda self, v: setattr(QueueMixin._tls, "item_lines", v))
    item_log = property(lambda self: getattr(QueueMixin._tls, "item_log", None),
                        lambda self, v: setattr(QueueMixin._tls, "item_log", v))
    cert_failed = property(lambda self: getattr(QueueMixin._tls, "cert_failed", False),
                           lambda self, v: setattr(QueueMixin._tls, "cert_failed", v))

    def _kill_all(self):
        for p in list(self.__dict__.get("_running_procs", ())):
            kill_tree(p)

    # ---- tools (yt-dlp / ffmpeg)
    SETUP_TOOLS = SETUP_TOOLS

    def start(self):
        if self.running or self.busy_tools:
            return
        if getattr(self, "_timed_start_after", None):
            self._timed_start_cancel(silent=True)  # a manual Start beats the timed one
        if self.urls.get("1.0", "end").strip():
            self.add_urls()
        if not any(i["status"] == "Queued" for i in self.items.values()):
            return messagebox.showinfo(APP_NAME, "Nothing queued. Paste some URLs first.")
        exe = tool_path("yt-dlp")
        if not exe:
            return self._check_tools()
        wants_aria = any(i["opts"].get("aria2") for i in self.items.values() if i["status"] == "Queued")
        if wants_aria and not tool_path("aria2c"):
            if IS_WIN:
                if messagebox.askyesno(APP_NAME, "aria2c is ticked but not installed.\n\nDownload it now? "
                                                 "(Press Start again when it's done.)"):
                    return self.tool_job(install_aria2c)
            else:
                messagebox.showinfo(APP_NAME, "aria2c is ticked but not installed. Install it with:\n\n  %s"
                                              "\n\nDownloading without it for now." % SYSTEM_INSTALL["aria2c"])
        qitems = [i for i in self.items.values() if i["status"] == "Queued"]
        # the heads-up describes the drive the QUEUED items will actually land on -
        # the save folder in the GUI may have moved on since they were queued
        outdir = qitems[0]["opts"]["outdir"] if qitems else self.v["outdir"].get()
        min_gb = (qitems[0]["opts"].get("min_free_gb") if qitems else None) \
            or self.v["min_free_gb"].get()
        free = disk_free_gb(outdir)
        note = start_disk_note(free, disk_minimum_gb(min_gb))
        if note and not messagebox.askyesno(APP_NAME, note):
            return
        if free is not None:
            self.log(self._start_disk_log(free))
        auto_assign_engines(self.log)
        self.run_stats = {"done": 0, "failed": 0, "new": []}
        self.low_choice = None
        try:
            self.parallel_n = int(self.v["parallel"].get())
        except (ValueError, KeyError):
            self.parallel_n = 1
        self.running, self.stop_flag = True, False
        self.b_start.configure(state="disabled")
        self.b_stop.configure(state="normal")
        self.bg(lambda: self._worker(exe))

    def stop(self):
        self.stop_flag = True
        for iid in list(getattr(self, "live_procs", {})):
            self.stop_live(iid)
        self._kill_all()
        self.log("Stopping ...")

    def _next(self):
        # Runs on a worker thread: only touch plain data here, never Tk widgets. Claims the item
        # under a lock so two download threads never take the same one.
        with self.__dict__.setdefault("_claim_lock", threading.Lock()):
            for iid, item in list(self.items.items()):
                if item["status"] == "Queued":
                    item["status"] = "Working"
                    return iid
        return None

    def _save_folder_problem(self, outdir):
        """A plain message when the save folder can't be used as-is - its drive root is
        gone, or (when a serial was recorded on the folder's last use) a different
        volume has taken the letter. None when downloads can go ahead."""
        return save_folder_problem(outdir, getattr(self, "_save_serial", None))

    def _record_save_volume(self, outdir):
        """Remember the save folder's volume serial - its 'last used' mark, taken while
        the folder is fine - so a different stick that takes the same drive letter is
        caught later (see _save_folder_problem). Plain attributes: the worker thread
        runs this, and opts()/save_settings() carry the pair into settings.json."""
        self._save_serial = volume_serial(outdir)
        self._save_serial_path = outdir

    def _pause_for_save_folder(self, iid, item, msg):
        """Pause the whole queue: the save folder's drive isn't there (the stick may be
        unplugged) or a different drive took its letter. Say so plainly and wait for
        Start instead of writing anywhere - the low-on-space pause's big sibling."""
        first = not self.stop_flag
        self.log(msg)
        self.q.put(("item", iid, {"status": "Waiting - save folder missing"}))
        if first:
            self.ui(lambda m=msg: messagebox.showwarning(APP_NAME, m))
            if item["opts"].get("notify", True):
                notify(APP_NAME, "Paused - your save folder isn't there",
                       item["opts"].get("sound", True))
        self.stop_flag = True

    def _worker(self, exe):
        """Run the queue with 1-3 downloads at once (Settings: 'At once')."""
        if not hasattr(self, "run_stats"):
            self.run_stats = {"done": 0, "failed": 0, "new": []}
        n = max(1, min(3, int(getattr(self, "parallel_n", 1) or 1)))
        try:
            extra = [threading.Thread(target=self._worker_loop, args=(exe,), daemon=True) for _ in range(n - 1)]
            for i, t in enumerate(extra):
                time.sleep(0.4 if i == 0 else 0.2)  # stagger the starts a little
                t.start()
            self._worker_loop(exe)
            for t in extra:
                t.join()
        finally:
            self.q.put(("finished",))

    def _worker_loop(self, exe):
        while not self.stop_flag:
            iid = self._next()
            if iid is None:
                break
            item = self.items.get(iid)
            if item is None:  # removed from the queue a moment ago
                continue
            QueueMixin._tls.row = iid  # so Pause can find this row's processes
            gone = self._save_folder_problem(item["opts"]["outdir"])
            if gone:  # the drive is gone, or a different stick took its letter: pause, don't write
                self._pause_for_save_folder(iid, item, gone)
                item["status"] = "Queued"
                self.stop_flag = True
                break
            self._record_save_volume(item["opts"]["outdir"])
            free, need = disk_free_gb(item["opts"]["outdir"]), 0.0
            need = disk_minimum_gb(item["opts"].get("min_free_gb"))
            if free is not None and need > 0 and free < need:
                msg = ("The save drive has only %.1f GB free (the limit in Settings is %g GB), so the queue "
                       "is paused. Free up some space or pick another save folder, then press Start." % (free, need))
                self.log(msg)
                self.q.put(("item", iid, {"status": "Waiting - drive low on space"}))
                self.ui(lambda m=msg: messagebox.showwarning(APP_NAME, m))
                if item["opts"].get("notify", True):
                    notify(APP_NAME, "Paused - the save drive is nearly full", item["opts"].get("sound", True))
                item["status"] = "Queued"
                self.stop_flag = True
                break
            item["status"] = "Working"
            self.q.put(("item", iid, {"status": "Starting"}))
            if item["opts"].get("receipts"):
                self._journal_start(item)  # started before the gate: the settle-wait is receipted too
            else:
                item.pop("journal", None)
            if item.pop("weather_check", None):
                self._weather_wait(iid, item)
                if self.stop_flag:  # stop mid-wait: the row goes back to the queue
                    item["status"] = "Queued"
                    self.q.put(("item", iid, {"status": "Queued"}))
                    break
            label = None
            self.item_lines = []
            self.item_log = ["%s  %s" % (time.strftime("%H:%M:%S"), item["url"])]
            item["log"] = self.item_log  # live: the row menu reads it while it runs
            item.pop("sub_warn", None)
            item["files"] = []
            item["infos"] = []
            item["started"] = time.time()

            def attempt():
                self.cert_failed = False
                j = item.get("journal")
                if j:
                    if j.get("ran"):
                        j["retries"] += 1  # a whole-attempt re-run: certs, file lock, net hiccup, verify
                    j["ran"] = True
                result, errors, *extra = self._run_item(exe, iid, item)
                return result, errors, (extra[0] if extra else None)

            wd = self._watch_start(iid, item)
            try:
                try:
                    result, errors, label = attempt()
                    if result == "Failed" and self.cert_failed and not ripper.net.USE_SYSTEM_CERTS and not self.stop_flag:
                        self._use_system_certs()
                        self.log("Retrying with Windows' certificate checks ...")
                        result, errors, label = attempt()
                        if result == "Failed" and self.cert_failed:
                            self.log("Still failing the security check. If the error says 'expired' or "
                                     "'not yet valid', fix this PC's date and time. Otherwise turn off "
                                     "your antivirus's HTTPS/web scanning for a moment and try again.")
                    text = "\n".join(self.item_lines or [])
                    if result == "Failed" and not self.stop_flag and FILELOCK_TEXT.search(text):
                        self.log("A file was briefly locked (often the antivirus finishing its scan) - "
                                 "trying the download once more; it resumes where it left off.")
                        result, errors, label = attempt()
                    elif result == "Failed" and not self.stop_flag and NET_RETRY_TEXT.search(text):
                        self.log("That looks like a network hiccup - waiting a moment and trying once more ...")
                        for _ in range(24):
                            if self.stop_flag:
                                break
                            time.sleep(0.5)
                        result, errors, label = attempt()
                    elif (result == "Failed" and not self.stop_flag and "sbs.com.au" in item["url"].lower()
                          and SBS_REGISTERED_TEXT.search(text)
                          and item["opts"].get("cookies", "None") != "None"):
                        self.log("SBS says this needs a signed-in account even though cookies were sent "
                                 "(the saved session may have expired) - trying once without them ...")
                        saved_cookies = item["opts"].get("cookies", "None")
                        item["opts"]["cookies"] = "None"
                        result, errors, label = attempt()
                        item["opts"]["cookies"] = saved_cookies
                    if result == "Done" and not self.stop_flag:
                        bad = verify_media(item.get("files") or [], self.log)
                        if bad and not self.stop_flag:
                            self.log("%s may be incomplete - downloading once more ..." %
                                     ", ".join(os.path.basename(b) for b in bad))
                            result, errors, label = attempt()
                            if result == "Done" and verify_media(item.get("files") or [], self.log):
                                result = "Failed"
                                label = ("The downloaded file doesn't check out (it may be incomplete) "
                                         "- Retry to try again")
                    if result == "Done" and not self.stop_flag:
                        result, label = self._encode_item(iid, item, label)
                    if result == "Done":
                        self._write_sidecars(item)
                    if result == "Done":
                        self._check_item_subs(item)
                    if result == "Done" and not self.stop_flag:
                        result, label = self._decode_verify(iid, item, label)
                    if result == "Done":
                        self._write_receipt(item)
                    if result == "Done":
                        self._fingerprint_item(item)  # what the site delivered, for the site-changed compare
                except Exception as e:  # e.g. the save folder's drive was unplugged
                    self.log("Couldn't download %s: %s" % (item["url"], e))
                    if is_virus_block(e):
                        self.ui(lambda e=e: self.antivirus_dialog(reason=str(e)))
                    result, errors = "Failed", 0
                    if not self.stop_flag:  # don't burn through the rest on a gone save drive
                        gone = self._save_folder_problem(item["opts"]["outdir"])
                        if gone:
                            self._pause_for_save_folder(iid, item, gone)
            finally:
                self._watch_stop(iid, wd)
            self.proc = None
            result = self._apply_pause(item, result)
            item["status"] = result
            if result == "Failed":
                why = label or friendly_error(self.item_lines) or "Failed - see the log"
                self.log("FAILED: %s - %s%s" % (item["url"], why, " (%d error lines above)" % errors if errors else ""))
                why = self._arm_auto_retry(iid, item, why)
                note = leaving_note(item.get("expires"), item["opts"].get("expiring_days"))
                if note:
                    why += note
                    notify(APP_NAME, "%s failed and leaves the site %s - retry before then" % (
                        item.get("title") or "An episode", leaving_day(item.get("expires"))),
                        item["opts"].get("sound", True))
                shown = why + "  - double-click for a report"
            elif result == "Paused":
                shown = "Paused - Resume from the row's right-click menu to carry on"
            elif result == "Done":
                shown = label or ("Done \u2713 - subtitles look incomplete" if item.get("sub_warn") else "Done \u2713")
            else:
                shown = label or result
            item["shown"] = shown
            item["log"] = self.item_log or []
            self.item_lines = None
            self.item_log = None
            self._bump("done" if result == "Done" else "failed" if result == "Failed" else "other")
            watch = item["opts"].get("watch")
            got = [f for f in item.get("files") or [] if os.path.exists(f)]
            if result == "Done" and got:
                self.ui(lambda i=iid, it=item: self._finished_file(i, it))
                if watch:
                    self._bump("new", item.get("title") or os.path.basename(got[0]))
                    self.ui(lambda w=watch, n=len(got): self._watch_got(w, n))
            if watch and result == "Done" and not got:  # nothing new for this show: tidy the row away
                self.ui(lambda i=iid: (self.tree.delete(i) if self.tree.exists(i) else None,
                                       self.items.pop(i, None), self._summary()))
                continue
            self.q.put(("item", iid, {"status": shown, "speed": "", "eta": "",
                                      **({"pct": "100%"} if result == "Done" else {})}))

    def _bump(self, key, value=1):
        with self.__dict__.setdefault("_stats_lock", threading.Lock()):
            if key == "new":
                self.run_stats["new"].append(value)
            else:
                self.run_stats[key] = self.run_stats.get(key, 0) + value

    def _encode_item(self, iid, item, label):
        """Re-encode this item's newly downloaded videos if Settings > Encoding says so."""
        o = item["opts"]
        if not o.get("encode") or o["mode"] != "Video":
            return "Done", label
        files = [f for f in item.get("files") or [] if f.lower().endswith(VIDEO_EXTS) and os.path.isfile(f)
                 and os.path.getmtime(f) >= item.get("started", 0) - 5]  # never re-encode older files
        for f in item.pop("redo_encode", None) or []:  # paused mid-encode last attempt:
            if os.path.isfile(f) and f not in files:   # the step is redone regardless
                files.append(f)
        for n, f in enumerate(files, 1):
            if self.stop_flag:
                return "Stopped", label
            self._watch_stage(iid, "mux")  # silent step: the watchdog's longer limit
            name = os.path.basename(f)
            before = os.path.getsize(f)
            self.log("Re-encoding %s (%s) ..." % (name, encoder_name(o)))
            last = [0.0]

            def on_pct(v, n=n):
                if v - last[0] >= 1 or v >= 99:
                    last[0] = v
                    self.q.put(("item", iid, {"status": "Encoding %d%%" % v + (" (%d/%d)" % (n, len(files)) if len(files) > 1 else ""),
                                              "pct": "%.0f%%" % v, "speed": "", "eta": ""}))
            tmp = os.path.splitext(f)[0] + ".mrenc" + os.path.splitext(f)[1]
            item["step_tmps"] = [tmp]  # so a pause here can clear it on resume
            item["step_redo"] = [f]
            try:
                used = encode_file(f, o, on_pct, self._set_proc, self.log, stopped=lambda: self.stop_flag)
            except RuntimeError as e:
                if self.stop_flag:
                    return "Stopped", label
                self.log("Couldn't encode %s: %s (the original download was kept)" % (name, e))
                return "Failed", "Re-encoding failed - the original was kept"
            finally:
                if not item.get("pause_req"):  # a pause keeps the record for resume
                    item.pop("step_tmps", None)
                    item.pop("step_redo", None)
            self.log("Re-encoded %s with %s: %.0f MB -> %.0f MB" % (name, used, before / 1048576, os.path.getsize(f) / 1048576))
            item.setdefault("reencoded", []).append(os.path.normcase(os.path.abspath(f)))
        return "Done", label

    def _use_system_certs(self):
        """Called from the download thread when yt-dlp hits a certificate failure."""
        ripper.net.set_use_system_certs(True)
        self.log(cert_hint("CERTIFICATE_VERIFY_FAILED"))
        self.q.put(("syscerts_on",))

    def _set_proc(self, p):
        self.proc = p
        if self.stop_flag:  # Stop was pressed while this was starting
            kill_tree(p)

    # ---- the hang watchdog (one per running row)
    def _watch_start(self, iid, item):
        """Watch this row's tools while they run: a tool that prints nothing new AND
        grows no file for WATCHDOG_DOWN seconds (WATCHDOG_MUX for the silent mux and
        encode steps) is hung - its process tree is killed and the row fails with
        plain words, and the queue carries on. Live recordings are exempt: a live
        stream's quiet spells aren't a hang. Returns the stop event, or None when
        there is nothing to watch."""
        if item.get("live") or not getattr(self, "watchdog_down", WATCHDOG_DOWN):
            return None
        clock = getattr(self, "watch_clock", time.monotonic)
        acts = self.__dict__.setdefault("_watch_acts", {})
        act = acts[iid] = {"out": clock(), "stage": "tool", "files": None}
        if not self.__dict__.get("_watch_hook"):
            # One shared log hook for the whole app, installed on the first watched
            # row: every tool line is logged on that row's own worker thread, so the
            # row id from thread-local picks the right clock - two or three rows at
            # once never refresh each other. It stays installed (it no-ops once no
            # row is watched): unwinding it mid-run would drop a running row's
            # refreshes and read a quiet row as hung.
            real_log, tls = self.log, QueueMixin._tls

            def logged(t, _acts=acts, _clock=clock, _real=real_log, _tls=tls):
                a = _acts.get(getattr(_tls, "row", None))
                if a is not None:
                    a["out"] = _clock()  # new output IS progress
                return _real(t)
            self.log = logged
            self._watch_hook = True
        tick = getattr(self, "watchdog_tick", WATCHDOG_TICK)
        with self.__dict__.setdefault("_sleep_lock", threading.Lock()):
            # a fresh row re-anchors the shared tick stamp, so a long quiet spell
            # between runs can't be misread as a sleep by this row's first tick
            slot = self.__dict__.setdefault("_sleep_last", [clock()])
            slot[0] = clock()
        ev = threading.Event()

        def run():
            down = getattr(self, "watchdog_down", WATCHDOG_DOWN)
            while not ev.wait(tick):
                if self.stop_flag:
                    return
                if self._watch_slept(clock):
                    continue   # the PC slept: every row just got a fresh window
                limit = getattr(self, "watchdog_mux", WATCHDOG_MUX) \
                    if act["stage"] == "mux" else down
                if self._watch_progress(item, act, limit, clock):
                    continue
                procs = [p for p in list((self.__dict__.get("_row_procs") or {})
                                         .get(iid) or ()) if p.poll() is None]
                if not procs:
                    continue  # between tools - a wait or a probe, nothing hung
                args = getattr(procs[0], "args", None)
                tool = os.path.basename(args[0]) \
                    if isinstance(args, (list, tuple)) and args else "the tool"
                self.log("Couldn't finish: %s stopped responding - it was stopped "
                         "after %s with no progress; Retry to try again."
                         % (tool, _watch_minutes(limit)))
                for p in procs:
                    kill_tree(p)
                act["out"] = clock()  # the next tool (say, a fallback mux) gets its own full window
        threading.Thread(target=run, name="watchdog", daemon=True).start()
        return ev

    def _watch_stage(self, iid, stage):
        """Tell this row's watchdog which kind of step is running: downloads get the
        shorter stall limit, the silent mux/encode steps the longer one."""
        act = (self.__dict__.get("_watch_acts") or {}).get(iid)
        if act:
            act["stage"] = stage

    def _watch_slept(self, clock):
        """The ticks are the app's own pulse: a gap between two of them far longer
        than the tick interval means the PC was asleep or hibernating - not the
        tools' fault. Every watched row's no-progress clock restarts and one plain
        line is logged, once: the shared tick stamp makes the first loop to notice
        the waker and silences the rest. -> True when that happened."""
        limit = getattr(self, "watchdog_sleep", WATCHDOG_SLEEP)
        tick = getattr(self, "watchdog_tick", WATCHDOG_TICK)
        if not limit or limit <= tick * 5:
            return False   # misconfigured: never mistake normal ticks for a sleep
        now = clock()
        lock = self.__dict__.setdefault("_sleep_lock", threading.Lock())
        with lock:
            slot = self.__dict__.setdefault("_sleep_last", [now])
            last, slot[0] = slot[0], now
        if now - last <= limit:
            return False
        for a in (self.__dict__.get("_watch_acts") or {}).values():
            a["out"] = now   # every running row gets a fresh window
        self.log("The PC was asleep - downloads carry on.")
        return True

    def _watch_progress(self, item, act, limit, clock):
        """Has anything moved since the last look? New output already refreshes
        act["out"]; so does any file in the save folder newer than this row that has
        grown or changed (yt-dlp's .part files, the mux's .mrtmp, the encoder's
        .mrenc). Keeps the sampler's snapshot in act["files"]. -> True when it moved."""
        now = clock()
        if now - act["out"] < limit:
            return True
        outdir = item["opts"].get("outdir") or ""
        # the floor never sits in the future: if the wall clock steps backwards
        # mid-row (NTP or a manual change), files written after the step carry
        # mtimes behind the row's start - they must still be seen, or a silently
        # working tool would be read as hung and killed
        started = min(item.get("started", 0), time.time()) - 5
        snap, fresh, grew = act["files"], {}, False
        for root, dirs, files in os.walk(outdir):
            for f in files:
                path = os.path.join(root, f)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                if st.st_mtime < started:
                    continue
                fresh[path] = (st.st_size, st.st_mtime)
                if snap is None or snap.get(path) != (st.st_size, st.st_mtime):
                    grew = True
        act["files"] = fresh
        if grew:
            act["out"] = now  # growth is progress: the stall clock restarts
        return grew

    def _watch_stop(self, iid, wd):
        """The row is done: stop its watchdog."""
        if not wd:
            return
        wd.set()
        self.__dict__.get("_watch_acts", {}).pop(iid, None)

    def _queue_after(self, iid, urls):
        """Insert URLs into the queue right after this row (done on the window's thread)."""
        done = threading.Event()
        self.q.put(("expand", iid, urls, done))
        done.wait(10)

    def _only_new(self, urls, o):
        """The queue-only-new preference: drop the episode addresses the history
        already has. -> (kept, how many were dropped)."""
        if not o.get("onlynew"):
            return urls, 0
        kept, skipped = unseen_episodes(urls)
        if skipped:
            self.log("Queue only new: %d of those %d episode(s) are already in your history "
                     "- queued the other %d." % (skipped, len(urls), len(kept)))
        return kept, skipped

    def _sbs_leaving_map(self, name, show_url, urls, o):
        """One catalogue read per SBS watch check: yt-dlp's own listing doesn't carry
        the episodes' leaving dates, SBS's catalogue does. The dates are remembered
        by the exact address each child will queue (read back when the child's details
        come in), inside the setting's window so a long-running show doesn't hoard
        every episode it ever had."""
        m = SBS_SHOW.search(show_url or "")
        want = {}
        for u in urls:
            v = re.search(r"/ondemand/video/(\d{10,14})", u or "")
            if v:
                want[v.group(1)] = u
        if not (m and want):
            return
        try:
            ends = sbs_leaving(m.group(1), m.group(2), self.log)
        except Exception as e:
            self.log("  (couldn't read SBS's leaving dates: %s)" % e)
            return
        now = time.time()
        horizon = now + days_setting(o.get("expiring_days")) * 86400
        found = {want[v]: expiry_of({"availability_end": t}) for v, t in ends.items() if v in want}
        self._leaving_map = getattr(self, "_leaving_map", {})
        self._leaving_map[name] = {u: e for u, e in found.items() if e and now <= e <= horizon}

    def _run_item(self, exe, iid, item):
        """Download one queue item. Returns (result, error_count[, status label])."""
        o = item["opts"]
        base = item.setdefault("base_rate", o.get("rate", ""))
        rate = scheduled_rate(dict(o, rate=base))
        if rate != o.get("rate", ""):
            o = item["opts"] = dict(o, rate=rate)
        if o.get("sched_on") and rate and rate != base:
            self.log("Daytime speed limit: %s (until %s)." % (rate, o.get("sched_to")))
        os.makedirs(o["outdir"], exist_ok=True)
        site = login_site(item["url"])
        login = self.login or (saved_login_usable(site, self.log) if site else None) or \
            (self.site_logins.get(site) if site else None)
        ff = firefox_site(item["url"])
        if ff and o.get("cookies", "None") == "None":
            browser, state = signin_browser(ff, o.get("signin_browser"))
            if state == "ready":
                self.log("Using your %s sign-in for %s." % (BROWSER_LABEL[browser], FIREFOX_SITES[ff]))
                o = item["opts"] = dict(o, cookies=browser)
            elif state == "close_firefox":
                self.log("Your %s sign-in is in Firefox, but Firefox is open so it can't be read yet - close "
                         "Firefox and Retry for the best quality." % FIREFOX_SITES[ff])
            elif ff == "7plus.com.au":
                self.log("Note: 7plus only gives full quality to signed-in accounts (otherwise often around "
                         "504p). Use 'Sign in to a site' > 7plus.")
        if site and not login:
            self.log("Note: %s needs your %s email and password (it can't use browser sign-ins). Press "
                     "'Sign in to a site' and choose %s." % (PASSWORD_SITES[site], PASSWORD_SITES[site], PASSWORD_SITES[site]))
        season = ten_season_of(item["url"])
        if season and o.get("ten_season"):
            self.q.put(("item", iid, {"status": "Finding the season"}))
            self.log("\n10 episode link - 'a pasted episode link queues its whole season' is on, "
                     "so queueing %s instead of just that episode." % season)
            self._queue_after(iid, [season])
            self.log("Queued the season: %s" % season)
            return "Done", 0, "Queued the season"
        show = ten_show_slug(item["url"])
        if show:
            self.q.put(("item", iid, {"status": "Finding seasons"}))
            self.log("\n10 show page: %s - looking up its seasons ..." % show)
            seasons = ten_show_seasons(show, self.log)
            if seasons:
                kind = "season" if "/episodes/" in seasons[0] and "/tpv" not in seasons[0] else "episode"
                self._queue_after(iid, seasons)
                self.log("Queued %d %s(s): %s" % (len(seasons), kind, ", ".join(u.rsplit("/", 1)[-1] for u in seasons)))
                return "Done", 0, "Queued %d %ss" % (len(seasons), kind)
            self.log("Couldn't find the seasons for this show. On 10's site, open the show, pick a season "
                     "under Episodes and paste that address (it ends in /episodes/season-...), or paste "
                     "a single episode's address.")
            return "Failed", 1, "Show page - paste a season URL"
        m = TVNZ_SHOW.search(item["url"])
        if m:
            self.q.put(("item", iid, {"status": "Finding episodes"}))
            self.log("\nTVNZ+ show page: %s - listing its episodes ..." % item["url"])
            eps = tvnz_show_episodes(m.group(1), self.log)
            if eps:
                urls, _skipped = self._only_new([u for _, u, _, _ in eps], o)
                if urls:
                    self._queue_after(iid, urls)
                    self.log("Queued %d episode(s): %s" % (len(urls), ", ".join(u.rsplit("/", 1)[-1] for u in urls)))
                    return "Done", 0, "Queued %d episodes" % len(urls)
                self.log("Every episode of that show is already in your history - nothing new to queue.")
                return "Done", 0, "Nothing new - all in history"
            self.log("Couldn't list that show's episodes (see the log) - if it's a single episode, "
                     "paste its own address instead.")
            return "Failed", 1, "Show page - no episodes found"
        m = THREENOW_SHOW.search(item["url"])
        if m:
            self.q.put(("item", iid, {"status": "Finding episodes"}))
            self.log("\nThreeNow show page: %s - listing its episodes ..." % item["url"])
            eps = threenow_show_episodes(m.group(2), m.group(1), self.log)
            if eps:
                keep, note = self._watch_hold_unaired(o, m.group(2), eps)
                if keep:
                    urls, _skipped = self._only_new([u for _, u, _, _ in keep], o)
                    if urls:
                        self._queue_after(iid, urls)
                        self.log("Queued %d episode(s): %s" % (len(urls), ", ".join(u.rsplit("/", 1)[-1] for u in urls)))
                        return "Done", 0, "Queued %d episodes" % len(urls)
                    if note:  # the fresh ones are all had; the rest are dated ahead
                        return "Done", 0, "Waiting for the next episode"
                    self.log("Every episode of that show is already in your history - nothing new to queue.")
                    return "Done", 0, "Nothing new - all in history"
                if note:  # every episode is dated ahead: the check did its job
                    return "Done", 0, "Waiting for the next episode"
            self.log("Couldn't list that show's episodes (see the log) - if it's a single episode, "
                     "paste its own address instead.")
            return "Failed", 1, "Show page - no episodes found"
        if IVIEW_LIST.search(item["url"]):
            self.log("This is an iView channel/category page with lots of shows. Use 'Pick episodes' to "
                     "choose the shows you want from it.")
            return "Done", 0, "Channel page - use 'Pick episodes'"
        if is_audio_page(item["url"]) and o["mode"] == "Video":
            self.log("Radio / podcast page - saving it as audio (%s)." % o["audio_fmt"])
            o = item["opts"] = dict(o, mode="Audio")
        if o["mode"] == "Audio" and is_audio_page(item["url"]) and not item.get("feed"):
            feed = find_feed(item["url"])
            if feed and feed != item["url"]:
                self.log("Found its podcast feed: %s" % feed)
                item["feed"] = feed
        eng = engine_for(item["url"])
        if eng:
            standard = exe
            exe = eng[1]
            self.log("Using engine %s for %s" % (os.path.basename(exe), eng[0]))
            try:
                return self._run_item_with(exe, iid, item, o, login)
            except OSError as e:  # e.g. WinError 216/193: antivirus-damaged or wrong file
                spot = getattr(e, "filename", "") or ""
                if getattr(e, "winerror", None) not in (193, 216) and exe not in (spot, str(e)):
                    raise  # a download/mux hiccup, not an engine problem - report it honestly
                BAD_ENGINES.add(exe)
                if is_virus_block(e):
                    self.ui(lambda n=os.path.basename(exe), e=e: self.antivirus_dialog(
                        names=[n], reason=str(e)))
                self.log("The %s engine won't start on this PC (%s) - using the standard yt-dlp instead. "
                         "If your antivirus quarantined it, restore it or set this site to 'standard yt-dlp' "
                         "in Settings > Tools & engines." % (eng[0], str(e).split(".")[0]))
                exe = standard
        return self._run_item_with(exe, iid, item, o, login)

    def _run_item_with(self, exe, iid, item, o, login):
        hint = needs_account_hint(item["url"], o, login)
        if hint:
            self.log(hint)
        rec = recipe_for(item["url"]) if o.get("recipes", True) and o["mode"] == "Video" else None
        if rec and rec[0] in set(filter(None, o.get("recipes_off", "").split(","))):
            self.log("%s recipe is switched off in Settings - downloading the plain way." % rec[1]["name"])
            rec = None
        if rec:
            try:
                return self._run_recipe(exe, iid, item, rec, login)
            except RecipeFallback as e:
                if self.stop_flag:
                    return "Stopped", 0
                self.log("%s recipe skipped (%s) - downloading the normal way." % (rec[1]["name"], e))
        work = None
        run_opts = o
        if o["mode"] == "Audio":
            # Audio jobs run in a private folder. Otherwise, if the same video was also saved as
            # Video, yt-dlp reuses that file for the audio and then deletes it after converting.
            work = os.path.join(o["outdir"], AUDIO_WORK)
            os.makedirs(work, exist_ok=True)
            run_opts = dict(o, outdir=work)
        args = build_args(exe, item.get("feed") or item["url"], run_opts, login)
        self.log("\n> " + subprocess.list2cmdline(mask_args(args[:1] + args[8:])))
        fd, saved_list = tempfile.mkstemp(prefix="royalripper_files_", suffix=".txt")
        os.close(fd)
        args = args[:-2] + ["--print-to-file", "after_move:" + SAVED_FIELDS, saved_list] + args[-2:]
        if o["thumb"] and not thumb_supported(o):
            self.log("Note: %s files can't hold a thumbnail, so that option is skipped for this item."
                     % (o["audio_fmt"] if o["mode"] == "Audio" else o["container"]).upper())
        code, errors = self._run_ytdlp(args, iid, o)
        infos = []
        try:
            with open(saved_list, encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        infos.append(json.loads(line))
                    except ValueError:
                        pass
            os.remove(saved_list)
        except OSError:
            pass
        infos = [i for i in infos if isinstance(i, dict) and i.get("filepath")]
        if work:
            try:
                move_finished(work, o["outdir"], self.log,
                              serial=getattr(self, "_save_serial", None))
            except SaveFolderGone as e:
                self._pause_for_save_folder(iid, item, str(e))
                return "Stopped", 0, "Waiting - save folder missing"
            for i in infos:
                if i["filepath"].startswith(work):
                    i["filepath"] = os.path.join(o["outdir"], os.path.relpath(i["filepath"], work))
        if o["template"] == SHOW_SEASON:
            for i in infos:
                i["filepath"] = show_season_move(i["filepath"], i, o["outdir"], o["mode"] == "Audio", self.log)
        item["files"] = [i["filepath"] for i in infos]
        item["infos"] = infos
        if code != 0 and not self.stop_flag and not item.get("feed") and \
                any("unsupported url" in l.lower() for l in self.item_lines or []):
            feed = find_feed(item["url"])
            if feed and feed != item["url"]:
                self.log("That page has a podcast/RSS feed - downloading from it as audio instead: %s" % feed)
                item["feed"] = feed
                item["opts"] = dict(o, mode="Audio")
                return self._run_item(exe, iid, item)
        if self.stop_flag:
            return "Stopped", errors
        if code == 0 and not infos and not any(
                "has already been recorded" in l.lower() for l in (self.item_log or [])):
            # yt-dlp exited 0 but saved nothing and didn't say "already archived" -
            # a silently misbehaving tool must not read as Done
            self.log("Couldn't save anything: yt-dlp finished without saving a file - "
                     "nothing landed in the save folder.")
            return "Failed", 1
        if code != 0 and not item.get("feed") and not rec and o["mode"] == "Video" \
                and o.get("recipes", True) \
                and drm_suspect("\n".join(self.item_lines or [])):
            # A DRM-only title on a site with no recipe: the plain route can't pick a
            # format, but the pack's protected (Widevine) route is site-agnostic - its
            # page read, licence finder and browser-CDM download all work on any URL.
            # A bare recipe dict keeps the site-specific bits (swaps, N_m3u8DL-RE) off.
            self.log("This one is DRM-protected - trying the protected (Widevine) route.")
            try:
                return self._run_recipe(exe, iid, item,
                                        (None, {"name": "the DRM route"}), login)
            except RecipeFallback:
                pass  # the protected route couldn't resolve this one either - the plain
                      # failure above stands
        return ("Done" if code == 0 else "Failed"), errors

    def _run_ytdlp(self, args, iid, o, title=None):
        """Run a yt-dlp download, feeding progress and stages to the queue row. When the
        browser's cookies couldn't be read, Firefox gets one more go from a private copy of
        its cookie database; other browsers get the plain sign-in advice instead.
        -> (code, errors)"""
        code, errors = self._run_ytdlp_once(args, iid, o, title=title)
        if code == 0 or self.stop_flag or o.get("cookies", "None") == "None" \
                or "--cookies-from-browser" not in args \
                or not COOKIE_READ.search("\n".join(self.item_lines or [])):
            return code, errors
        if o["cookies"] != "firefox":
            label = BROWSER_LABEL.get(o["cookies"], o["cookies"])
            self.log("It couldn't read %s's cookies. %s" % (label, SIGNIN_HINT))
            return code, errors
        copy = firefox_cookie_copy(args[-1])
        if not copy:
            self.log("It couldn't read Firefox's cookies, and no private copy could be made. " + SIGNIN_HINT)
            return code, errors
        self.log("It couldn't read Firefox's cookies (Firefox may be open, or has just updated "
                 "and locked them) - trying once more from a private copy of them.")
        swapped = list(args)
        swapped[swapped.index("--cookies-from-browser") + 1] = "firefox:" + copy
        real_log, had_own = self.log, "log" in self.__dict__
        try:
            self.log = lambda t: real_log(t.replace(copy, "the private copy"))
            try:
                code, errors = self._run_ytdlp_once(swapped, iid, o, title=title)
            finally:
                if had_own:
                    self.log = real_log
                else:
                    try:
                        del self.log
                    except AttributeError:
                        pass
                self.item_lines = [l.replace(copy, "the private copy")
                                   for l in (self.item_lines or [])]
        finally:
            shutil.rmtree(copy, ignore_errors=True)  # the private copy never outlives the run
        return code, errors

    def _run_ytdlp_once(self, args, iid, o, title=None):
        """Run a yt-dlp download, feeding progress and stages to the queue row. -> (code, errors)"""
        self._watch_stage(iid, "tool")  # the watchdog's short stall limit applies here
        errors, tail, told, phase, parts, last_post = 0, "", None, None, 0, 0.0
        smooth = SmoothProgress()
        try:
            try:
                self._set_proc(popen(args))
            except OSError as e:
                self.log("Couldn't run yt-dlp: %s" % e)
                return 1, 1
            for raw in self.proc.stdout:
                line = raw.rstrip()
                prog = parse_progress(line)
                if prog:
                    pct, pct_txt, speed, eta, res, ptitle = prog
                    if res and o["mode"] == "Video" and told != res:
                        told = res
                        want = o["quality"]
                        height = res.split("x")[-1]
                        short = want != "Best" and height.isdigit() and int(height) < int(want.rstrip("p"))
                        self.log("Getting %s%s" % (res, (
                            " - the best this site offers for this title without DRM (you asked for up to %s)"
                            % want) if short else ""))
                    now = time.monotonic()
                    fresh = phase != "Downloading"
                    if fresh or pct >= 100 or now - last_post >= 0.25:  # don't flood the window
                        last_post = now
                        phase = "Downloading"
                        label = "Downloading" + (" part %d" % parts if parts > 1 else "")
                        speed, eta = smooth.feed(speed, eta, "part %d" % parts)
                        if ptitle and iid in self.items:
                            self.items[iid]["title"] = title or ptitle
                        self.q.put(("item", iid, {"title": tail + (title or ptitle), "pct": pct_txt,
                                                  "speed": speed, "eta": eta, "status": label}))
                    continue
                new = phase_of(line)
                if new == "Downloading":
                    parts += 1  # video and audio arrive as separate parts, each starting at 0%
                elif new and new != phase:
                    phase = new
                    upd = {"status": new}
                    if new != "Retrying":
                        upd.update(speed="", eta="")
                    self.q.put(("item", iid, upd))
                if line.startswith("[download] Downloading item "):
                    tail = "[%s] " % line[28:].replace(" of ", "/")
                    parts = 0
                if line.startswith("ERROR:"):
                    errors += 1
                if line:
                    self.log(line)
            return self.proc.wait(), errors
        finally:
            drop_login_configs()

    def _clear_work_video(self, work):
        for f in os.listdir(work):  # leftovers of a failed attempt
            if f.startswith("video"):
                path = os.path.join(work, f)
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    os.remove(path)

    def _capture(self, args, cwd=None):
        """Like run_capture, but also returns the stderr text so failure reasons can be read."""
        p = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace", bufsize=1,
                             creationflags=NO_WINDOW, start_new_session=not IS_WIN)
        self._set_proc(p)
        err_lines = []

        def pump():
            for line in p.stderr:
                line = line.rstrip()
                # the "UNPLAYABLE formats" notice is developer noise - the protected route
                # asks for it on purpose, so it would print on every DRM download
                if line and not line.startswith("[debug]") \
                        and not line.startswith("WARNING: You have asked for UNPLAYABLE formats") \
                        and "If you experience any issues while using this option" not in line:
                    err_lines.append(line)
                    self.log(line)
        t, state = start_row_pump(pump)
        out = p.stdout.read()
        code = p.wait()
        join_row_pump(t, state, 5)
        return code, out, "\n".join(err_lines)

    def _protected_resolve(self, exe, o, url, auth, extra):
        """The recipe's own read, with unplayable formats allowed and pages written, so a
        DRM-protected episode still yields its details plus stream, licence and captions."""
        tmp = os.path.join(o["outdir"], WORK_DIR, "protected-pages")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, exist_ok=True)
        args = [exe, "--ignore-config", "--no-colors", "--encoding", "utf-8", "--simulate", "--flat-playlist"] \
            + tls_args() + plugin_args(exe) + [
             "--yes-playlist" if o["playlist"] else "--no-playlist", "--windows-filenames",
             "-P", o["outdir"], "-o", TEMPLATES.get(o["template"], TEMPLATES["Title"]),
             "--print", "filename", "--print", "%()j",
             "--allow-unplayable-formats", "--ignore-no-formats-error", "--write-pages"] \
            + seven_title_args(url) + auth + extra + ["--", url]
        code, out, err = self._capture(args, cwd=tmp)
        found, fname = [], None
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    found.append((fname, json.loads(line)))
                except ValueError:
                    pass
                fname = None
            elif line:
                fname = line
        if code != 0 or not found:
            self.log("The protected read couldn't read the page either.")
            return None
        source, text_tracks = protected_source_from_pages(tmp)
        if not source:
            self.log("The playback data didn't hold a Widevine DASH source.")
            return None
        shutil.rmtree(tmp, ignore_errors=True)  # the dumps served their purpose
        fname, info = found[0]
        return {"fname": fname, "info": info, "source": source, "text_tracks": text_tracks or []}

    def _run_recipe(self, exe, iid, item, rec, login):
        """Rip Pack-style download for an Australian service. Raises RecipeFallback if the
        page can't be read the recipe way (the caller then downloads normally).

        The work runs in four phases over a shared state object |st|:
        _recipe_prepare reads the page and decides where the file will go,
        _recipe_run downloads it, _recipe_verify fetches and checks subtitles,
        _recipe_finish muxes and publishes. Each early return comes back as a
        (status, code[, note]) tuple the phases hand to the caller unchanged."""
        st = SimpleNamespace()

        def status(text, **kw):
            self.q.put(("item", iid, dict(status=text, **kw)))
        st.status = status
        res = self._recipe_prepare(exe, iid, item, rec, login, st)
        if res is not None:
            return res
        res = self._recipe_run(exe, iid, item, st)
        if res is not None:
            return res
        res = self._recipe_verify(exe, iid, item, st)
        if res is not None:
            return res
        return self._recipe_finish(exe, iid, item, st)

    def _recipe_prepare(self, exe, iid, item, rec, login, st):
        """Read the page (or the site's API), pick the save name and folder, and
        skip out early when the episode is already here."""
        st.site, st.r = rec
        st.o, st.url = item["opts"], item["url"]
        st.auth = auth_args(st.o, login)
        st.have_ff = os.path.isfile(os.path.join(BIN_DIR, "ffmpeg" + EXE))

        st.status("Reading page", speed="", eta="")
        self.log("\n%s recipe: %s" % (st.r["name"], st.url))

        # 1. Read the page. Each video found prints its save path, then its details as JSON;
        # a season/series page prints one pair per episode (works on old and new yt-dlp alike).
        st.extra = split_extra(st.o.get("extra", ""))
        st.prot = None
        if st.site in ("tvnz.co.nz", "threenow.co.nz"):
            # the NZ recipes skip yt-dlp entirely: the sites' own APIs say everything
            try:
                st.prot = nz_resolve(st.site, st.url, self.log)
            except NZError as e:
                self.log(str(e))
                raise RecipeFallback(str(e))
            st.found, st.fname, err, code = [(st.prot["fname"], st.prot["info"])], st.prot["fname"], "", 0
        else:
            def read_the_page(u):
                c, out, err = self._capture(
                    [exe, "--ignore-config", "--no-colors", "--encoding", "utf-8", "--simulate", "--flat-playlist"] + tls_args() + plugin_args(exe) + [
                     "--yes-playlist" if st.o["playlist"] else "--no-playlist", "--windows-filenames",
                     "-P", st.o["outdir"], "-o", TEMPLATES.get(st.o["template"], TEMPLATES["Title"]),
                     "--print", "filename", "--print", "%()j"] + seven_title_args(u) + st.auth + st.extra + ["--", u])
                st.found, st.fname = [], None
                for line in out.splitlines():
                    line = line.strip()
                    if line.startswith("{"):
                        try:
                            st.found.append((st.fname, json.loads(line)))
                        except ValueError:
                            pass
                        st.fname = None
                    elif line:
                        st.fname = line
                return c, st.found, st.fname, err

            code, st.found, st.fname, err = read_the_page(st.url)
            if self.stop_flag:
                return "Stopped", 0
            if code != 0 or not st.found:
                fixed = ten_repair_episode(st.url, self.log)
                if fixed and fixed.lower() != st.url.strip().rstrip("/").lower():
                    self.log("10 moved this episode - using its current address: %s" % fixed)
                    st.url = item["url"] = fixed
                    code, st.found, st.fname, err = read_the_page(st.url)
                    if self.stop_flag:
                        return "Stopped", 0
        if code != 0 or not st.found:
            host = url_host(st.url)
            if host_matches(host, "10.com.au") or host_matches(host, "10play.com.au"):
                # A 10 season page: it no longer carries the episode links yt-dlp reads, so
                # expand the page's own episode data instead.
                eps = ten_season_episodes(st.url, self.log)
                if eps:
                    urls, _skipped = self._only_new([u for _, u in eps], st.o)
                    if urls:
                        self._queue_after(iid, urls)
                        self.log("Queued %d episode(s) from the 10 season page." % len(urls))
                        return "Done", 0, "Queued %d episodes" % len(urls)
                    self.log("Every episode of that season is already in your history - nothing new to queue.")
                    return "Done", 0, "Nothing new - all in history"
            if drm_suspect(err):
                self.log("This one is DRM-protected - trying the protected (Widevine) route.")
                st.prot = self._protected_resolve(exe, st.o, st.url, st.auth, st.extra)
                if st.prot:
                    st.found = [(st.prot["fname"], st.prot["info"])]
            if not st.prot:
                raise RecipeFallback("couldn't read the page")
        st.fname, st.info = st.found[0]
        if len(st.found) > 1 or st.info.get("_type") in ("url", "url_transparent", "playlist"):
            urls = []
            for _, e in st.found:  # a series page lists links to each episode's own page
                u = e.get("url") if e.get("_type") in ("url", "url_transparent") else e.get("webpage_url")
                if (u or "").startswith(("http://", "https://")) and u != st.url and u not in urls:
                    if st.o.get("match") and e.get("title") and st.o["match"].lower() not in str(e["title"]).lower():
                        continue
                    urls.append(u)
            if not urls and st.o.get("match"):
                self.log("Nothing on %s matches '%s'." % (st.url, st.o["match"]))
                return "Done", 0, "Nothing matches the filter"
            if not urls:  # several videos on this one page, not links to episode pages
                raise RecipeFallback("this page holds several videos rather than episode links")
            if st.o.get("watch"):
                self._sbs_leaving_map(st.o["watch"], st.url, urls, st.o)
            urls, _skipped = self._only_new(urls, st.o)
            if not urls:
                self.log("Every episode on that page is already in your history - nothing new to queue.")
                return "Done", 0, "Nothing new - all in history"
            self._queue_after(iid, urls)
            self.log("Queued %d episode(s) from %s" % (len(urls), st.info.get("playlist_title") or st.url))
            return "Done", 0, "Queued %d episodes" % len(urls)

        # 2. Where it will be saved, and whether it's already there.
        if not st.fname:
            raise RecipeFallback("no file name")
        # Honour the container setting (MP4 by default). MKV is what the pack used and still
        # keeps forced-subtitle flags and track titles best; webm can't hold these streams
        # without re-encoding, so recipe sites save MKV when webm is asked for.
        ext = ".mkv" if st.o["container"] == "webm" else "." + st.o["container"]
        if st.o["container"] == "webm":
            self.log("webm can't hold these streams without re-encoding - saving as MKV instead.")
        st.final = with_outdir(os.path.splitext(st.fname)[0] + ext, st.o["outdir"])
        if st.o["template"] == SHOW_SEASON:
            st.final = os.path.join(st.o["outdir"], show_season_rel(st.info, ext))
        st.title = st.info.get("title") or os.path.basename(st.final)
        item["title"] = st.title
        if st.o.get("match") and st.o["match"].lower() not in st.title.lower():
            self.log("Skipped (title doesn't contain '%s'): %s" % (st.o["match"], st.title))
            return "Done", 0, "Skipped (filter)"
        self.q.put(("item", iid, {"title": st.title}))
        exp = expiry_of(st.info)
        watch_name = st.o.get("watch")
        if not exp and watch_name:  # SBS: the date came from the catalogue read at expansion time
            exp = (getattr(self, "_leaving_map", {}) or {}).get(watch_name, {}).get(st.url)
        if exp:
            item["expires"] = exp
            self.log("Available until %s." % time.strftime("%a %d %b %Y", time.localtime(exp)))
        st.aid = archive_id(st.info)
        if watch_name and exp and st.aid:  # the check notes what the site will drop, had or not
            self.ui(lambda w=watch_name, r={"aid": st.aid, "url": st.url, "title": st.title,
                                            "expires": exp}: self._watch_leaving(w, [r]))
        item["site_compare"] = None  # reset per episode: a season page loops through here
        if st.o["archive"] and st.aid and in_archive(st.aid):
            old_fp = None if st.o.get("watch") else stored_fingerprint(
                getattr(self, "history", []), item, st.aid, self.log)
            if not old_fp:
                self.log("Already downloaded (in archive.txt): " + st.title)
                item["infos"] = [dict(st.info, filepath=st.final, webpage_url=st.info.get("webpage_url") or item["url"])]
                return "Done", 0, "Skipped (archive)"
            item["site_compare"] = old_fp
            self.log("Already in the archive - downloading again to compare "
                     "(the site may have changed this one).")
        if not item["site_compare"] and os.path.exists(st.final):
            self.log("Already downloaded: " + st.final)
            item["infos"] = [dict(st.info, filepath=st.final, webpage_url=st.info.get("webpage_url") or item["url"])]
            return "Done", 0
        os.makedirs(os.path.dirname(st.final), exist_ok=True)
        if st.o["thumb"]:
            self.log("Note: thumbnails aren't added to %s downloads." % st.r["name"])
        st.work = os.path.join(st.o["outdir"], WORK_DIR, safe_name(st.info.get("id") or st.title))
        os.makedirs(st.work, exist_ok=True)

        # 3. Video: protected (7plus DRM), N_m3u8DL-RE (7plus), the higher-quality stream, the
        # standard stream, the page.
        st.manifest = manifest_of(st.info)
        st.heights = stream_heights(st.info)
        return None
    def _recipe_run(self, exe, iid, item, st):
        """Download the video: the protected/browser-CDM route, N_m3u8DL-RE, the
        stream list, or the page - then the slice crawler as the last resort."""
        # 2b. A DRM-protected episode: get its real ladder, init data and content keys up front,
        # so everything after this downloads through the protected route.
        st.keys_file = st.protected_src = st.licence = None
        if st.prot:
            st.status("Reading protected stream", pct="")
            st.pssh, pheights, st.mpd_text, st.prot = nz_prot_pssh(
                st.prot, st.url,
                (lambda: nz_resolve(st.site, st.url, self.log))
                if st.site in ("tvnz.co.nz", "threenow.co.nz") else None,
                log=self.log, stop=lambda: self.stop_flag)
            st.protected_src = seven_renditions(st.prot["source"].get("src"), st.url)
            if pheights:
                st.heights = pheights
            if not st.pssh:
                if not st.mpd_text:
                    self.log("The stream's manifest didn't come through the NZ connection "
                             "- try the download again.")
                    return "Failed", 0, "the manifest didn't come through"
                self.log("The protected stream carries no DRM init data (PSSH) - can't ask for a licence.")
                return "Failed", 0, "DRM-protected, no PSSH"
            st.licence = st.prot["source"]["key_systems"]["com.widevine.alpha"]["license_url"]

        if st.heights:
            self.log("Picture sizes on offer: %s" % ", ".join("%dp" % h for h in st.heights))
        if st.info.get("is_live") and host_matches(url_host(st.url), "sbs.com.au"):
            self.log("Note: this address is SBS's live channel for the show - it records whatever the "
                     "channel is airing now, starting where the channel is up to, so the episode's start "
                     "can be gone. A catch-up episode's own video page downloads the whole thing.")
        cap = None if st.o["quality"] == "Best" else int(st.o["quality"].rstrip("p"))
        swaps = swap_candidates(st.info, st.r) if cap is None or cap >= 1080 else []
        seven = None if st.prot else (seven_stream_state(st.info) if host_matches(url_host(st.url), "7plus.com.au") else None)
        best = min(st.heights[0], cap) if st.heights and cap else (st.heights[0] if st.heights else 0)
        self.log("About to download: %s | %s | %s%s%s" % (
            st.title, st.r["name"], "%dp" % best if best else "quality not listed",
            " (trying 1080p first)" if swaps else "",
            {"signed": " | 7plus signed-in stream \u2713", "anonymous": " | 7plus ANONYMOUS stream (max 504p)"}.get(seven, "")))
        self._journal_note(item, picked=("%dp" % best) if best else "")
        low = self._below_minimum(item, st.title, st.r["name"], best, swaps, seven)
        if low:
            return "Failed", 0, low
        tries = []
        if cap is None or cap >= 1080:
            tries += [("higher-quality stream", u) for u in swap_candidates(st.info, st.r)]
        if tries:
            tries.append(("standard stream", st.manifest))
        tries.append(("page", st.url))
        nm = tool_path("N_m3u8DL-RE") if st.r.get("nm3u8") else None
        if st.r.get("nm3u8") and not nm:
            self.log("Tip: %s downloads best with N_m3u8DL-RE (Tools > Get N_m3u8DL-RE). "
                     "Using yt-dlp for now." % st.r["name"])
        if st.protected_src:
            # the browser-DRM route below doesn't need N_m3u8DL-RE - it only comes
            # in as the fallback when that route can't run
            tries.insert(0, ("protected stream", st.protected_src))
        elif nm and st.manifest:
            tries.insert(0, ("N_m3u8DL-RE", st.manifest))
        st.media = []
        fallback_small = None
        retried = {}
        auth_healed = False
        cbc_healed = False
        keep_work = False  # the CBC retry keeps the work dir so yt-dlp can resume in it
        n = 0
        while n < len(tries):
            label, src = tries[n]
            n += 1
            lines_before = len(self.item_lines or [])
            if self.stop_flag:
                return "Stopped", 0
            if not keep_work:
                self._clear_work_video(st.work)
            keep_work = False
            self.log("Downloading with N_m3u8DL-RE ..." if label == "N_m3u8DL-RE" else "Downloading the %s ..." % label)
            st.status("Downloading", pct="")
            if label == "N_m3u8DL-RE" or label == "protected stream":
                code = None
                if label == "protected stream":
                    keys = widevine_keys_cached(st.pssh)
                    if keys:
                        # banked from an earlier licence grant: skip the browser route
                        # (which re-signs every storm cycle and can't resume) and go
                        # straight to the resumable downloader.
                        self.log("Widevine keys banked from an earlier licence - going "
                                 "straight to the resumable downloader.")
                        st.keys_file = os.path.join(st.work, "widevine-keys.txt")
                        with open(st.keys_file, "w", encoding="utf-8") as fh:
                            fh.write(keys)
                        self._journal_note(item, licence="banked keys cache")
                    else:
                        # the per-user route first: the user's own browser Widevine signs
                        # the licence and decrypts every sample itself - no device files
                        # needed. Device files (bin\widevine) stay as the fallback.
                        st.status("Downloading (browser DRM)", pct="")

                        def prot_log(line):
                            self.log(line)
                            # the protected route's storms (licence 502s, geo-walled
                            # segment 403s, device attempts) used to leave the row
                            # saying nothing - turn its log lines into the same
                            # plain-words phases the downloader reports
                            low = line.lower()
                            if "signs the licence" in low:
                                st.status("Signing the licence", speed="", eta="")
                            elif "signed the licence" in low:
                                st.status("Decrypting", speed="", eta="")
                            elif "licence ok" in low:
                                st.status("Keys granted", speed="", eta="")
                            elif "rough patch" in low:
                                st.status("Waiting for the licence server", speed="", eta="")
                            elif ("didn't answer" in low or "didn't come through" in low
                                  or "didn't work" in low or "trying the whole" in low):
                                st.status("Retrying", speed="", eta="")

                        got = hosted_download_retry(
                            (st.pssh, st.licence, st.protected_src, st.mpd_text, st.url, st.work, best,
                             prot_log, st.status, lambda: self.stop_flag),
                            kw={"extra_headers": st.prot.get("licence_headers"),
                                "threads": frag_threads(st.o),
                                "prefer_ad": bool(st.o.get("audiodesc")),
                                "all_audio": bool(st.o.get("allaudio"))},
                            log=self.log, stop=lambda: self.stop_flag,
                            clear=lambda: self._clear_work_video(st.work),
                            weather=st.o.get("weatherretry", True), status=st.status)
                        if got:
                            self._journal_note(item, route="browser CDM", licence="browser CDM")
                            code = 0
                        else:
                            st.status("Getting keys", pct="")
                            keys = widevine_keys_patient(st.pssh, st.licence, prot_log, st.url,
                                                         st.prot.get("licence_headers"),
                                                         stop=lambda: self.stop_flag)
                            if keys:
                                self._journal_note(item, licence="Widevine licence (device)")
                                st.keys_file = os.path.join(st.work, "widevine-keys.txt")
                                with open(st.keys_file, "w", encoding="utf-8") as fh:
                                    fh.write(keys)
                            else:
                                self.log("No Widevine keys for the protected stream (no device "
                                         "file and the browser route didn't work).")
                                code = 1
                if code is None:
                    if not nm:
                        self.log("N_m3u8DL-RE is needed to download a protected stream "
                                 "(Tools > Get N_m3u8DL-RE).")
                        code = 1
                    else:
                        self._journal_note(item, route="device keys")
                        args = nm_protected_args(nm, src, st.work, st.o, keys_file=st.keys_file,
                                                 proxy=proxy_for(src), heights=st.heights,
                                                 cap=cap, ff=tool_path("ffmpeg"))
                        last = [0.0]
                        smooth = SmoothProgress()

                        def on_pct(v):
                            if abs(v - last[0]) >= 0.5 or v >= 100:
                                last[0] = v
                                st.status("Downloading", pct="%.1f%%" % v)

                        def on_tracks(tracks):
                            row = nm_row_text(tracks)
                            if row:
                                speed, eta = smooth.feed(
                                    row[2], row[3], re.sub(r"\s+\d+/\d+$", "", row[0]))
                                st.status(row[0], pct="%.1f%%" % row[1],
                                       speed=speed, eta=eta)

                        def nm_log(line):
                            self.log(line)
                            tag = nm_phase(line)
                            if tag:
                                st.status(tag, speed="", eta="")

                        if label == "protected stream":
                            # captured, not the console window: the window swallows errors and its
                            # run died mid-download without a trace. --no-ansi-color makes a pipe safe.
                            # The CDN 403s an exit for a stretch after a burst of segment
                            # requests (proved 13:38: the manifest itself answered 403 ten
                            # times, then 200 on the same exit minutes later), and the leg's
                            # own 10 retries are spent inside ~30s - inside one burst. The
                            # keys are already in hand, so the leg re-spins 30s apart instead
                            # of costing the episode; tmp segments persist, so a mid-download
                            # death resumes too. And a death need not say so: rerun #4 died
                            # at 68/456 with the tool exiting 0 and cleaning its own tmp, so
                            # the spin ends on a finished file in the work dir, not on the
                            # exit code.
                            for spin in range(3):
                                if self.stop_flag:
                                    code = 1
                                    break
                                if spin:
                                    self.log("The downloader didn't come back with a finished "
                                             "file - waiting 30s for the CDN to cool "
                                             "(attempt %d of 3)." % (spin + 1))
                                    st.status("Waiting for the CDN", speed="", eta="")
                                    for _ in range(30):
                                        if self.stop_flag:
                                            break
                                        time.sleep(1.0)
                                    if st.o.get("weatherretry", True) and len(args) > 1:
                                        # the 403 wave that spent the tool's own retries is
                                        # usually still standing - ask it to settle first
                                        wait_site_calm("", args[1],
                                                       status=lambda t: st.status(t, speed="", eta=""),
                                                       stop=lambda: self.stop_flag, log=self.log,
                                                       cap=WEATHER_SPIN_CAP)
                                        if self.stop_flag:
                                            code = 1
                                            break
                                self._watch_stage(iid, "tool")
                                code = run_nm3u8_captured(args, nm_log, on_pct, self._set_proc,
                                                          on_tracks)
                                if code != 0:
                                    self.log("The downloader stopped (exit code %s)." % code)
                                done = any(f.startswith("video") and f.lower().endswith(MEDIA_EXTS)
                                           and not f.endswith(".small")
                                           for f in os.listdir(st.work))
                                if code == 0 and done:
                                    break
                        else:
                            self._journal_note(item, route="N_m3u8DL-RE")
                            self._watch_stage(iid, "tool")
                            code = run_nm3u8(args, nm_log, on_pct, self._set_proc, on_tracks)
            else:
                self._journal_note(item, route="yt-dlp")
                args = [exe, "--newline", "--no-colors", "--encoding", "utf-8", "--ignore-config",
                        "--progress-template", PROG_TEMPLATE, "--windows-filenames",
                        "-N", st.o.get("frags") if st.o.get("frags") in FRAGMENTS else "4",
                        "-f", "bv*+ba/b", "--merge-output-format", "mkv", "--no-playlist",
                        "-P", st.work, "-o", "video.%(ext)s"]
                sort = (["res:%d" % cap] if cap else []) + (["vcodec:h264", "acodec:aac"] if st.o["compat"] else [])
                if sort:
                    args += ["-S", ",".join(sort)]
                if st.have_ff:
                    args += ["--ffmpeg-location", BIN_DIR]
                if st.o.get("rate", "").strip():
                    args += ["-r", st.o["rate"].strip()]
                args += aria2_args(st.o) + tls_args() + plugin_args(exe) + st.extra + (st.auth if label == "page" else [])
                p = proxy_for(src)
                if p:
                    args += ["--proxy", p]
                args += ["--", src]
                code, _ = self._run_ytdlp(args, iid, st.o, st.title)
            if self.stop_flag:
                return "Stopped", 0
            st.media = sorted((os.path.join(st.work, f) for f in os.listdir(st.work)
                            if f.startswith("video") and f.lower().endswith(MEDIA_EXTS)
                            and not f.endswith(".small")),
                           key=os.path.getsize, reverse=True)
            if code == 0 and not st.media:
                self.log("The downloader reported success (exit code 0) but left no finished "
                         "file in the work dir - treating the attempt as a failure.")
            if code == 0 and st.media:
                got = video_height(st.media[0])
                want = min(st.heights[0], cap) if st.heights and cap else (st.heights[0] if st.heights else 0)
                if got:
                    self.log("Got %dp%s" % (got, " (best on offer: %dp)" % st.heights[0] if st.heights and st.heights[0] != got else ""))
                note = quality_cap_note(st.heights, cap)
                if note:
                    self.log(note)
                if label == "N_m3u8DL-RE" and got and want and got < want and len(tries) > 1:
                    self.log("N_m3u8DL-RE picked a smaller picture than the site offers - trying yt-dlp instead.")
                    keep = st.media[0] + ".small"
                    os.replace(st.media[0], keep)
                    st.media = []
                    fallback_small = keep
                    continue
                break
            if code != 0 and not auth_healed and auth_failure((self.item_lines or [])[lines_before:]):
                # a site's saved sign-in (yt-dlp's cache of it) can go stale - SBS's playback
                # API started requiring a session (Dec 2026) and a refresh can fail mid-outage.
                # Clear only that site's cached folder (fixed table) and try this option once more.
                if cached_session_folder(st.site):
                    auth_healed = True
                    clear_stale_session(st.site)
                    self.log("The site's saved sign-in had gone stale - cleared it and trying again.")
                    tries.insert(n, (label, src))
                    st.media = []
                    continue
            if code != 0 and not cbc_healed and cbc_hit((self.item_lines or [])[lines_before:]):
                # a CDN connection that died mid-segment leaves a short encrypted fragment
                # in the work dir, and every plain retry then dies again on the CBC
                # padding (yt-dlp trusts the short file it finds). Drop the short piece -
                # the retry re-downloads just that fragment and resumes where it left off.
                cbc_healed = True
                tidy_short_fragments(st.work, self.log)
                keep_work = True  # the wipe would throw away the resume state itself
                tries.insert(n, (label, src))
                st.media = []
                continue
            if code != 0 and filelock_hit(self.item_lines):
                waits = (10, 25, 50)   # escalating backoff - the lock is usually the antivirus
                done = retried.get((label, src), 0)
                if done < len(waits):
                    retried[(label, src)] = done + 1
                    tries.insert(n, (label, src))
                    self.log("The file was briefly locked while it was being written (often the "
                             "antivirus checking a big file) - trying %s again in %d seconds "
                             "(attempt %d of %d)." % (label, waits[done], done + 1, len(waits)))
                    time.sleep(waits[done])
                    st.media = []
                    continue
            self.log("%s didn't work%s" % ("N_m3u8DL-RE" if label == "N_m3u8DL-RE" else "The " + label,
                                            " - trying the next option." if src != st.url else "."))
            st.media = []
        if not st.media and fallback_small and os.path.exists(fallback_small):
            self.log("The other options didn't work - keeping N_m3u8DL-RE's download.")
            os.replace(fallback_small, fallback_small[:-6])
            st.media = [fallback_small[:-6]]
        if not st.media and st.prot and st.pssh and st.mpd_text:
            # third bite of the cherry: the slice crawler, run only when every
            # downloader route above has lost - it needs the keys those routes
            # banked, decrypts with them, and hands the finished file to the
            # same mux tail every route shares. The manifest address must be the
            # one the protected flow itself read (a DRM episode's yt-dlp formats
            # carry no manifest_url, and the crawler's parser refuses to guess
            # where the segments hang without one).
            got = None
            item["in_process"] = True  # a pause can't end a download that runs in here
            try:
                got = _slice_crawl(st.protected_src or st.manifest, st.mpd_text, st.url, st.work, best=best, log=self.log,
                                   status=st.status, should_stop=lambda: self.stop_flag,
                                   prefer_ad=bool(st.o.get("audiodesc")))
            finally:
                item.pop("in_process", None)
            if got:
                self._journal_note(item, route="slice crawler")
                st.media = got
        if not st.media:
            return "Failed", 1
        return None
    def _recipe_verify(self, exe, iid, item, st):
        """Fetch subtitles the way the pack did and check them for gaps."""
        # 4. Subtitles, fetched separately like the pack did.
        if st.o["subs"]:
            st.status("Getting subs", pct="")
            # From the episode page first; 7plus (and sometimes others) keep captions inside the
            # stream instead, which is where TasRip fetched them from.
            fetched = None
            if st.prot and st.prot.get("text_tracks") and tool_path("ffmpeg"):
                fetched = fetch_text_tracks(st.prot["text_tracks"], st.work, tool_path("ffmpeg"),
                                            self.log, st.url)
                if fetched:
                    self.log("Fetched %d caption track(s) from the playback data." % len(fetched))
            if not fetched:
                for src in [st.url] + ([st.manifest] if st.manifest else []):
                    run_capture([exe, "--ignore-config", "--no-colors", "--encoding", "utf-8", "--skip-download"]
                                + tls_args() + plugin_args(exe) + [
                                 "--write-subs", "--sub-langs", "all,-live_chat", "--convert-subs", "srt",
                                 "--no-playlist", "-P", st.work, "-o", "subs.%(ext)s"]
                                + (["--ffmpeg-location", BIN_DIR] if st.have_ff else [])
                                + (st.auth if src == st.url else []) + st.extra + ["--", src],
                                self.log, self._set_proc)
                    if self.stop_flag:
                        return "Stopped", 0
                    if any(f.startswith("subs.") and f.lower().endswith(".srt") for f in os.listdir(st.work)):
                        break
                    if src == st.url and st.manifest:
                        self.log("No subtitles on the page - checking the stream itself ...")
                if not any(f.startswith("subs.") and f.lower().endswith(".srt")
                           for f in os.listdir(st.work)) and st.prot and st.mpd_text \
                        and st.protected_src and st.media \
                        and not any(x.get("codec_type") == "subtitle"
                                    for x in probe_media(st.media[0]).get("streams", [])):
                    # TVNZ+ keeps its captions on the manifest's own wvtt text track,
                    # which the playback data doesn't mention - pull them from there.
                    # The manifest's address is the protected route's own src, the one
                    # mpd_text was read from; the recipe's manifest_of is often None
                    # on these sites.
                    got = fetch_dash_subs(st.protected_src, st.mpd_text, st.work, self.log, st.url,
                                          stop=lambda: self.stop_flag)
                    if got:
                        self.log("Pulled %d caption track(s) from the DASH manifest." % len(got))
        if st.o["subs"]:
            convert_subs_subtitleedit(st.work, self.log)
        st.subs = pick_subs([os.path.join(st.work, f) for f in os.listdir(st.work)]) if st.o["subs"] else []
        if st.o["subs"] and not st.subs:
            item.setdefault("sub_warn", []).append("no subtitle tracks found")
            self.log("Subtitle check: %s gave no subtitle tracks at all." % st.r["name"])
        if st.subs and st.media:
            dur = media_duration(st.media[0])
            for sf in st.subs:
                if sub_info(sf)[1] or not sf.lower().endswith(".srt"):
                    continue  # forced subtitles are meant to be sparse
                for problem in subtitle_problems(sf, dur):
                    item.setdefault("sub_warn", []).append(problem)
                    self.log("Subtitle check (%s): %s - the site's file may be incomplete." % (os.path.basename(sf), problem))
        return None
    def _recipe_finish(self, exe, iid, item, st):
        """Mux video and subs into the final file, publish it, and remember it."""
        # 5. Mux into the final file.
        ffmpeg = tool_path("ffmpeg")
        if not ffmpeg:
            self.log("ffmpeg is needed to finish %s downloads (Tools > Get ffmpeg)." % st.r["name"])
            return "Failed", 1
        st.status("Muxing", pct="")
        self._watch_stage(iid, "mux")  # silent step: the watchdog's longer, growth-only limit
        meta = {}
        if st.o["meta"]:
            meta = {"title": st.info.get("episode") or st.info.get("title"), "show": st.info.get("series"),
                    "season_number": st.info.get("season_number"), "episode_sort": st.info.get("episode_number"),
                    "description": (st.info.get("description") or "")[:500]}
        gone = self._save_folder_problem(st.o["outdir"])
        if gone:  # the save drive left mid-recipe: pause rather than write to a wrong stick
            self._pause_for_save_folder(iid, item, gone)
            return "Stopped", 0, "Waiting - save folder missing"
        os.makedirs(os.path.dirname(st.final) or ".", exist_ok=True)
        tracks = st.media[:1] + [m for m in st.media[1:] if m.lower().endswith(AUDIO_EXTS)]
        mkvmerge = tool_path("mkvmerge") if st.o.get("use_mkvmerge", True) and st.final.lower().endswith(".mkv") else None
        new_final = st.final
        if item.get("site_compare"):
            # the old copy must not be touched before the verdict: the new one is muxed
            # inside the work dir and only moves out once the compare has had its say
            new_final = os.path.join(st.work, os.path.basename(st.final))
        item["step_tmps"] = [new_final[:-4] + ".mrtmp" + new_final[-4:]] + (
            [new_final[:-4] + ".mrtmp.mkv.tags.xml"] if mkvmerge else [])
        item.pop("step_redo", None)  # the whole recipe re-runs on resume: nothing to redo here
        try:
            if mkvmerge:
                try:
                    mux_mkvmerge(mkvmerge, tracks, st.subs, new_final, meta, on_start=self._set_proc)
                    self.log("Muxed with mkvmerge")
                except RenameStuck:
                    raise  # the mux itself succeeded - a re-mux can't fix a held file
                except RuntimeError as e:
                    self.log("%s - using ffmpeg instead" % e)
                    mux_pack(ffmpeg, tracks, st.subs, new_final, meta, on_start=self._set_proc)
            else:
                mux_pack(ffmpeg, tracks, st.subs, new_final, meta, on_start=self._set_proc)
        except RuntimeError as e:
            self.log(str(e))
            return "Failed", 1
        finally:
            if not item.get("pause_req"):  # a pause keeps the record for resume
                item.pop("step_tmps", None)
        if item.get("site_compare"):
            verdict = self._site_changed_resolve(iid, item, st.info, st.final, new_final, st.work, st.r["name"])
            if not isinstance(verdict, str):
                return verdict  # identical or kept mine: nothing more to publish
            st.final = verdict  # the site's new copy is the one being published
        self.log("Saved %s%s" % (st.final, " with %d subtitle track(s)" % len(st.subs) if st.subs else ""))
        item["files"] = [st.final]
        item["infos"] = [dict(st.info, filepath=st.final, webpage_url=st.info.get("webpage_url") or st.url)]
        if st.o.get("thumbfile") and st.info.get("thumbnail"):
            if save_thumbnail(st.info["thumbnail"], os.path.splitext(st.final)[0] + ".jpg", self.log):
                self.log("Saved the thumbnail")
        shutil.rmtree(st.work, ignore_errors=True)
        try:
            os.rmdir(os.path.join(st.o["outdir"], WORK_DIR))
        except OSError:
            pass
        if st.o["archive"] and st.aid and not item.get("site_compare"):
            try:
                with open(ARCHIVE_FILE, "a", encoding="utf-8") as f:
                    f.write(st.aid + "\n")
            except OSError:
                pass
        return "Done", 0

    # ---- UI thread message pump
    def _expand(self, parent, urls):
        """Put a season's episodes into the queue right after the season row."""
        p = self.items.get(parent)
        if not p:
            return
        idx = self.tree.index(parent) if self.tree.exists(parent) else None
        mode = self.tree.set(parent, "mode") if self.tree.exists(parent) else ""
        known = {i["url"] for i in self.items.values() if i["status"] in ("Queued", "Working")}
        new = []
        for n, url in enumerate(u for u in urls if u not in known):
            iid = self.tree.insert("", "end" if idx is None else idx + 1 + n,
                                   values=(url, mode, "Queued", "", "", "", ""))
            new.append((iid, {"url": url, "opts": dict(p["opts"], items=""), "status": "Queued"}))
        order = list(self.items.items())  # keep the worker's order the same as the screen's
        at = next(i for i, (k, _) in enumerate(order) if k == parent) + 1
        self.items = dict(order[:at] + new + order[at:])
        for iid, _it in new:  # the new episodes get their size estimates too
            self._size_soon(iid)
        self._summary()

    def _write_log_file(self, logs):
        """Keep a copy of the log on disk (logs/royalripper-YYYY-MM-DD.txt) for problem
        reports. The append runs on the log saver's thread; this only builds the
        batch, so the window never waits on the disk for it. Batches accumulate -
        none is dropped while another waits."""
        try:
            first = not getattr(self, "log_started", False)
            self.log_started = True
            block = "\n".join(scrub(l) for l in logs) + "\n"
            if first:
                block = ("\n===== %s v%s started %s =====\n"
                         % (APP_NAME, VERSION, time.strftime("%H:%M:%S"))) + block
            with _LOG_LOCK:
                _LOG_PENDING.append(block)
            _log_saver().submit(True)
        except Exception:
            pass

    def _flush(self, logs, rows):
        if logs:
            self._write_log_file(logs)
            self.log_box.configure(state="normal")
            if len(logs) > 3000:
                # a burst that would be pruned anyway: hand Tk only the surviving tail
                self.log_box.delete("1.0", "end")
                self.log_box.insert("end", "\n".join(logs[-2500:]) + "\n")
            else:
                self.log_box.insert("end", "\n".join(logs) + "\n")
                lines = int(self.log_box.index("end-1c").split(".")[0])
                if lines > 3000:
                    self.log_box.delete("1.0", "%d.0" % (lines - 2500))
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        if rows:
            for iid, cols in rows.items():
                if self.tree.exists(iid):
                    for col, val in cols.items():
                        self.tree.set(iid, col, val)
            self._summary()

    def add_urls(self):
        lines = [l.strip() for l in self.urls.get("1.0", "end").splitlines() if l.strip()]
        # "10.com.au/show" or "www.sbs.com.au/..." pasted without https:// - add it
        lines = ["https://" + l if re.match(r"^(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/|$)", l, re.I) else l
                 for l in lines]
        bad = [l for l in lines if not l.lower().startswith(("http://", "https://"))]
        if bad:
            messagebox.showwarning(APP_NAME, "Not a URL, skipped:\n" + "\n".join(bad[:5]))
        known = {i["url"] for i in self.items.values() if i["status"] in ("Queued", "Working")}
        o = self.opts()
        for url in lines:
            if url in bad or url in known:
                continue
            known.add(url)
            self._enqueue(url, o)
        self.urls.delete("1.0", "end")
        self.save_settings()
        self._summary()

    def _write_sidecars(self, item):
        """.nfo and .srt sidecars next to each finished file (after any re-encode, so the details match)."""
        o = item["opts"]
        style = o.get("nfo", "Off")
        reencoded = set(item.get("reencoded") or [])
        for info in item.get("infos") or []:
            f = info.get("filepath")
            if not (f and os.path.isfile(f) and f.lower().endswith(MEDIA_EXTS + (".flac", ".wav"))):
                continue
            if style != "Off":
                if style.startswith("Scene") and os.path.normcase(os.path.abspath(f)) in reencoded:
                    # A scene .nfo labels the file WEB-DL (untouched from the site); a re-encoded
                    # file isn't one, so it gets no scene .nfo rather than a wrong label.
                    self.log("No scene .nfo for %s - it was re-encoded, so it isn't an untouched WEB-DL."
                             % os.path.basename(f))
                else:
                    out = write_nfo(f, info, style, self.log)
                    if out:
                        self.log("Wrote %s" % os.path.basename(out))
            if o.get("sidesubs"):
                write_srt_sidecars(f, self.log)

    def _below_minimum(self, item, title, channel, best, swaps, seven):
        """If the best on offer is under the minimum quality, ask (or decide for watch-list runs).
        -> None to carry on, or a status label for a skipped item."""
        o = item["opts"]
        try:
            want = int(str(o.get("min_quality", "Off")).rstrip("p"))
        except ValueError:
            return None
        if not best or best >= want or swaps:  # unknown, fine, or a 1080p try still to come
            return None
        why = ("7plus gave the anonymous stream - it only gives 720p to accounts signed in through Firefox. "
               "Use 'Sign in to a site' > 7plus, close Firefox, then Retry."
               if seven == "anonymous" or (channel == "7plus" and seven != "signed") else
               "%s doesn't offer more for this one." % channel)
        label = "Only %dp - %s" % (best, "sign in to 7plus, then Retry" if "7plus gave" in why else "below %dp" % want)
        choice = getattr(self, "low_choice", None)
        if o.get("watch"):
            choice = "skip"
        if choice is None:
            ans, done = {}, threading.Event()
            self.ui(lambda: self._ask_low(title, channel, best, want, why, ans, done))
            while not done.wait(0.5):
                if self.stop_flag:
                    return "Stopped before download"
            choice = ans.get("choice", "skip")
            if ans.get("all"):
                self.low_choice = choice
        self.log(("Downloading anyway at %dp (below the %dp minimum)." % (best, want)) if choice == "download" else
                 "Skipped %s: only %dp on offer (minimum %dp). %s" % (title, best, want, why))
        return None if choice == "download" else label

    def _ask_low(self, title, channel, best, want, why, ans, done):
        win = tk.Toplevel(self.root)
        win.title("Below %dp" % want)
        win.transient(self.root)
        win.resizable(False, False)
        ttk.Label(win, wraplength=460, justify="left", font=("Segoe UI", 10, "bold"), text=title).pack(anchor="w", padx=14, pady=(14, 4))
        ttk.Label(win, wraplength=460, justify="left", text="%s only offers %dp for this one - your minimum is %dp.\n\n%s"
                  % (channel, best, want, why)).pack(anchor="w", padx=14, pady=4)
        every = tk.BooleanVar(value=False)
        ttk.Checkbutton(win, text="Do the same for the rest of this run", variable=every).pack(anchor="w", padx=14, pady=4)

        def pick(choice):
            ans.update(choice=choice, all=every.get())
            win.destroy()
            done.set()
        b = ttk.Frame(win)
        b.pack(fill="x", padx=14, pady=(6, 14))
        ttk.Button(b, text="Download anyway (%dp)" % best, command=lambda: pick("download")).pack(side="left")
        ttk.Button(b, text="Skip it", command=lambda: pick("skip")).pack(side="right")
        win.protocol("WM_DELETE_WINDOW", lambda: pick("skip"))
        win.lift()

    # ---- channel self-test
    SELFTEST = (("ABC iView", "abc.net.au", "Gardening Australia"), ("10", "10.com.au", "The Project"),
                ("SBS On Demand", "sbs.com.au", "Insight"), ("7plus", "7plus.com.au", "Home and Away"),
                ("9Now", "9now.com.au", "A Current Affair"))

    def _fingerprint_item(self, item):
        """The download's content fingerprint, taken while the worker is here - the
        site-changed compare needs to know what this episode was when it landed.
        Never raises."""
        try:
            f = next((f for f in item.get("files") or []
                      if f and os.path.splitext(f)[1].lower() in MEDIA_EXTS and os.path.isfile(f)), None)
            if f:
                fp = media_fingerprint(f, ohash_from_streamhash(item.get("streamhash")))
                if fp:
                    item["fingerprint"] = fp
        except Exception:
            pass

    def _finished_file(self, iid, item, title=None):
        """History entry for a finished download (runs on the window's thread)."""
        files = [f for f in item.get("files") or [] if os.path.exists(f)]
        if not files:
            return
        entry = {"time": time.strftime("%Y-%m-%d %H:%M"), "title": title or item.get("title") or
                 os.path.splitext(os.path.basename(files[0]))[0], "url": item["url"],
                 "site": canonical_site(url_host(item["url"])).replace("www.", ""), "files": files}
        if item.get("decoded"):
            entry["verified"] = True  # the decode-verify pass gave it the all-clear
        if item.get("fingerprint"):
            entry["fingerprint"] = item["fingerprint"]  # what the site delivered, content-wise
            entry["aid"] = archive_id((item.get("infos") or [{}])[0])
        if item.get("expires"):
            entry["expires"] = item["expires"]  # when the site drops this episode (the leaving-soon view)
        if (item.get("opts") or {}).get("watch"):
            entry["watch"] = item["opts"]["watch"]  # it came from the watch list (the leaving-soon badge)
        add_history(entry)
        self.history = getattr(self, "history", [])
        self.history.append(entry)
        self._fill_history()

    # ---- history tab
    def _progress_log(self, label, log):
        """A log() for one tool's installer that turns '  40% of 80.0 MB' lines into its progress bar."""
        def out(text):
            m = re.match(r"^\s+(\d+)% of ([\d.]+) MB", text)
            if m:
                self.ui(lambda: self._setup_update(label, int(m.group(1)), "%s%% of %s MB" % m.groups()))
            else:
                log(text)
        return out

    # ---- episode picker


QueueMixin.COLS = COLS  # the original App carried it as a class attribute
