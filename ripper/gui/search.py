"""The search tab."""
import subprocess
import json
import tkinter as tk
from tkinter import ttk




import urllib.parse
from ripper.jobs import auth_args, seven_stream_state, stream_heights, swap_candidates
from ripper.library import list_entries
from ripper.logs import friendly_error
from ripper.net import open_site, tls_args
from ripper.paths import NO_WINDOW
from ripper.plugins import plugin_args
from ripper.sites import BROWSER_LABEL, BROWSER_UA, SEARCH_CHANNELS, _FF_CACHE, recipe_for, saved_login_usable, search_channel, signin_browser
from ripper.tools import engine_for, open_url, tool_path
class SearchMixin:
    def search_clicked(self):
        q = self.s_term.get().strip()
        if not q:
            return
        chans = SEARCH_CHANNELS if self.v["search_in"].get() not in SEARCH_CHANNELS else [self.v["search_in"].get()]
        win = tk.Toplevel(self.root)
        win.title("Search: %s" % q)
        self._fit_geometry(win, 820, 480)
        status = tk.StringVar(value="Searching %s ..." % ", ".join(chans))
        ttk.Label(win, textvariable=status).pack(anchor="w", padx=10, pady=(10, 4))
        f = ttk.Frame(win)
        f.pack(fill="both", expand=True, padx=10, pady=4)
        tv = ttk.Treeview(f, columns=("chan", "title", "url"), show="headings", selectmode="extended")
        for cid, text, w in (("chan", "Channel", 110), ("title", "Show", 260), ("url", "Link", 400)):
            tv.heading(cid, text=text)
            tv.column(cid, width=w, anchor="w", stretch=cid == "url")
        sb = ttk.Scrollbar(f, command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        rows = {}
        pending = [len(chans)]
        counts = {}

        def chosen():
            return [rows[i] for i in tv.selection() if i in rows]

        def add_queue():
            for chan, title, url in chosen():
                self._enqueue(url, dict(self.opts(), playlist=True))
            self._summary()
            self.log("Added %d show(s) from the search" % len(chosen()))

        def pick():
            sel = chosen()
            if sel:
                self.pick_clicked(sel[0][2])

        def gaps():
            sel = chosen()
            if sel:
                self.gaps_clicked(sel[0][2])

        def watch():
            for chan, title, url in chosen():
                self.w_url.set(url); self.w_name.set(title); self.w_match.set("")
                self.watch_add()
            if chosen():
                self.tabs.select(1)

        def browser():
            for chan, title, url in chosen()[:3]:
                open_url(url)

        def got(chan, found, where):
            pending[0] -= 1
            counts[chan] = len(found)
            for title, url in found:
                try:
                    iid = tv.insert("", "end", values=(chan, title, url))
                except tk.TclError:  # window closed
                    return
                rows[iid] = (chan, title, url)
            done = ", ".join("%s %d" % (c, n) for c, n in counts.items())
            try:
                status.set(("Searching ... " if pending[0] else "Found: ") + done +
                           ("" if pending[0] else "   (double-click a show to pick its episodes)"))
            except tk.TclError:
                pass
            if where == "web" and found:
                self.log("Search: %s results for '%s' came from a web search" % (chan, q))

        for chan in chans:
            def work(chan=chan):
                try:
                    found, where = search_channel(q, chan)
                except Exception as e:
                    found, where = [], "error"
                    self.log("Search on %s failed: %s" % (chan, e))
                self.ui(lambda: got(chan, found, where))
            self.bg(work)
        tv.bind("<Double-1>", lambda ev: pick())
        b = ttk.Frame(win)
        b.pack(fill="x", padx=10, pady=(4, 10))
        ttk.Button(b, text="Pick episodes ...", command=pick).pack(side="left")
        ttk.Button(b, text="Find missing episodes ...", command=gaps).pack(side="left", padx=6)
        ttk.Button(b, text="Add whole show to queue", command=add_queue).pack(side="left", padx=6)
        ttk.Button(b, text="Add to watch list", command=watch).pack(side="left")
        ttk.Button(b, text="Open in browser", command=browser).pack(side="left", padx=6)
        ttk.Button(b, text="Close", command=win.destroy).pack(side="right")
        self.save_settings()

    def channel_test(self, chan, domain, query):
        """Sign-in state, a current episode and what quality it would download at. -> dict"""
        res = {"chan": chan, "signin": "", "episode": "", "quality": "", "result": "", "ok": False}
        o = self.opts()
        login = None
        if domain == "10.com.au":
            login = self.login or saved_login_usable(domain) or self.site_logins.get(domain)
            res["signin"] = "email + password set \u2713" if login else "not signed in \u2717 (needed)"
        else:
            _FF_CACHE.pop(domain, None)
            browser, state = signin_browser(domain, o.get("signin_browser"))
            if state == "ready":
                res["signin"] = "%s \u2713" % BROWSER_LABEL[browser]
            elif state == "close_firefox":
                res["signin"] = "Firefox (close it) !"
            elif state == "noprofile":
                res["signin"] = "no Firefox, Edge or Chrome"
            else:
                res["signin"] = "not signed in \u2717"
            if domain == "9now.com.au" and state in ("visited", "no", "noprofile"):
                # 9Now keeps its sign-in inside the browser session - it never lands in the
                # cookie file Royal Ripper reads, and yt-dlp's 9Now downloads don't use it.
                res["signin"] = "sign-in not needed \u2713"
            if state == "ready" and o.get("cookies", "None") == "None":
                o = dict(o, cookies=browser)
        std = tool_path("yt-dlp")
        if not std:
            res["result"] = "yt-dlp isn't installed yet"
            return res
        try:
            shows, _ = search_channel(query, chan)
            if not shows:
                res["result"] = "search found nothing (the channel's search may be down)"
                return res
            entries = list_entries(std, shows[0][1], dict(o, mode="Video"), lambda t: None)
            ep = next((e for e in entries if e.get("url") and not e.get("items") and e.get("episode") != "show"), None)
            if not ep:
                res["result"] = "couldn't find an episode of %s" % shows[0][0]
                return res
            res["episode"] = "%s - %s" % (shows[0][0], ep.get("title", ""))[:70]
            eng = engine_for(ep["url"])
            exe = eng[1] if eng else std
            r = subprocess.run([exe, "--ignore-config", "--no-warnings", "--simulate", "--no-playlist", "--print", "%()j"]
                               + tls_args() + plugin_args(exe) + auth_args(o, login) + ["--", ep["url"]],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240,
                               creationflags=NO_WINDOW)
            info = next((json.loads(l) for l in r.stdout.splitlines() if l.startswith("{")), None)
            if not info:
                errs = [l for l in r.stderr.splitlines() if l.startswith("ERROR")]
                res["result"] = "\u2717 " + (friendly_error(errs) or (errs[-1][7:] if errs else "couldn't read the episode"))
                return res
        except Exception as e:
            res["result"] = "\u2717 %s" % e
            return res
        heights = stream_heights(info)
        best = heights[0] if heights else 0
        rec = recipe_for(ep["url"])
        hd = None
        for u in swap_candidates(info, rec[1]) if rec else []:
            try:
                req = urllib.request.Request(u, headers={"User-Agent": BROWSER_UA, "Range": "bytes=0-1023"})
                with open_site(req, timeout=20) as resp:
                    hd = resp.status < 400
            except Exception:
                hd = False
            if hd:
                break
        res["quality"] = ("1080p (via the 1080p stream)" if hd else "%dp" % best if best else "not listed")
        seven = seven_stream_state(info) if domain == "7plus.com.au" else None
        if seven == "anonymous" or (domain == "7plus.com.au" and best and best < 720):
            res["result"] = "\u2717 anonymous stream - sign in to 7plus in Firefox, close Firefox"
        else:
            res["ok"] = True
            res["result"] = "\u2713 works" + (" (signed-in stream)" if seven == "signed" else "") + \
                (" - no 1080p for this episode" if hd is False else "")
        return res

