"""Everything site-specific: the recipe sites and the 10 repairs, sign-ins
(Firefox, Edge/Chrome, saved logins, per-browser verdicts), the show search,
the audio/podcast pages, and the episode listings yt-dlp can't read itself."""
import atexit
import glob
import html
import json
import os
import platform
import re
import shlex
import shutil
import tempfile
import threading
import time
import urllib.parse
import urllib.request

from ripper.paths import BASE_DIR, IS_MAC, IS_WIN, SIGNIN_BROWSER_CHOICES, _load_json, write_atomic
from ripper.net import canonical_site, fetch_text, open_site, url_host, host_matches

# ------------------------------------------------------------- site recipes
# Ported from the Rip Pack scripts. A recipe site is downloaded as: read the page with
# yt-dlp, try a higher-quality stream address first (falling back to the standard one), fetch
# subtitles separately, then mux everything into one file with tidy track languages/flags.
RECIPES = {
    "abc.net.au": {"name": "ABC iView", "swaps": [("720.m3u8", "1080.m3u8")]},
    "10.com.au": {"name": "10", "swaps": [("300,150,75,55", "500,300,150,75,55")]},  # formerly 10 Play
    "sbs.com.au": {"name": "SBS On Demand"},
    "7plus.com.au": {"name": "7plus", "nm3u8": True},
    "9now.com.au": {"name": "9Now"},
    "tvnz.co.nz": {"name": "TVNZ+", "nm3u8": True},      # New Zealand; bring your own NZ connection
    "threenow.co.nz": {"name": "ThreeNow", "nm3u8": True},  # New Zealand; plays from anywhere
}
WORK_DIR = ".tasrip-work"  # kept from the the Rip Pack days so unfinished downloads still resume

class RecipeFallback(Exception):
    """The recipe couldn't run for this URL; download it the normal way instead."""


def recipe_for(url):
    """(site, recipe) for a URL from a recipe site, or None."""
    host = url_host(url)
    for site in sorted(RECIPES, key=len, reverse=True):
        if host_matches(host, site):
            return site, RECIPES[site]
    return None


# 10 show pages (10.com.au/<show>) aren't supported by yt-dlp, which only takes season pages
# (10.com.au/<show>/episodes/<season>) and episode pages. These expand a show into its seasons.
TEN_NOT_SHOWS = {"live", "shows", "search", "account", "login", "signin", "signup", "register",
                 "categories", "category", "channels", "channel", "news", "sport", "sports", "tv-guide",
                 "guide", "help", "faq", "privacy", "terms", "about", "contact", "watchlist", "my-list"}


def ten_show_slug(url):
    """The show name if this is a bare 10 show page like https://10.com.au/sam-pang-tonight, else None."""
    if not host_matches(url_host(url), "10.com.au"):
        return None
    parts = [p for p in urllib.parse.urlsplit(url.strip()).path.split("/") if p]
    if len(parts) == 1 and parts[0].lower() not in TEN_NOT_SHOWS and re.fullmatch(r"[a-z0-9-]+", parts[0].lower()):
        return parts[0].lower()
    return None


def _http_text(url, timeout=30):
    return fetch_text(url, {
        "User-Agent": BROWSER_UA, "Accept": "application/json, text/html;q=0.9, */*;q=0.8"},
        timeout=timeout)


def ten_show_seasons(show, log=lambda t: None, base="https://10.com.au"):
    """Season page URLs for a 10 show - or, for movies and one-off shows that have no seasons,
    their episode/video page URLs (ending in a tpv... id). From 10's show data or the show page."""
    host = r"(?:https?:)?(?://(?:www\.)?10(?:play)?\.com\.au)?"
    season_rx = re.compile(host + "/" + re.escape(show)
                           + r"/episodes/([a-z0-9][a-z0-9-]*)(?=[\"'?#/\\\s<]|$)", re.I)
    episode_rx = re.compile(host + r"(/" + re.escape(show) + r"(?:/[a-z0-9-]+)*/tpv\d{6}[a-z]{5})", re.I)
    seasons, episodes = [], []
    for src in ("%s/api/shows/%s" % (base, show), "%s/%s" % (base, show), "%s/%s/episodes" % (base, show)):
        try:
            text = _http_text(src).replace("\\/", "/")
        except Exception as e:
            log("Couldn't read %s (%s)" % (src, e))
            continue
        for slug in season_rx.findall(text):
            u = "https://10.com.au/%s/episodes/%s" % (show, slug.lower())
            if u not in seasons:
                seasons.append(u)
        # The show page no longer links the season pages; it embeds the season picker's
        # data instead - slugs in, season page addresses out.
        opts = re.search(r'seasonOptions\\?":\\?\[([^\]]+)\]', text)
        if opts:
            for slug in re.findall(r'\\?"slug\\?":\\?"(season-\d{4})\\?"', opts.group(1), re.I):
                u = "https://10.com.au/%s/episodes/%s" % (show, slug.lower())
                if u not in seasons:
                    seasons.append(u)
        for path in episode_rx.findall(text):
            u = "https://10.com.au" + path.lower()
            if u not in episodes:
                episodes.append(u)
        log("  %s: %d KB, %d season link(s), %d episode link(s)"
            % (src.split("//", 1)[-1], len(text) // 1024, len(seasons), len(episodes)))
        if seasons:
            break
    return seasons or episodes


def _ten_video_season(text, show):
    """The season's sh... id in a 10 page, from the show's own Watch-Latest /video/ link -
    the only place the id a 10 /video/ address needs still appears."""
    m = re.search("/" + re.escape(show) + r"/(sh\d{6}[a-z]{5})/video/", text, re.I)
    return m.group(1) if m else None


def _ten_episode_codes(text):
    """The (urlCode, episode number) pairs in a 10 page's episode data, newest first.
    The page's JSON escapes its quotes; the regex takes them with or without."""
    return [(c, int(n)) for c, n in re.findall(
        r'\\?"urlCode\\?":\\?"(tpv\d{6}[a-z]{5})\\?",\s*\\?"title\\?":\\?"Ep\.(\d+)\\?"', text, re.I)]


def ten_repair_episode(url, log=lambda t: None):
    """The live episode URL when a 10 episode link 404s. 10 retired old episode IDs when it
    moved from 10play.com.au to 10.com.au, but a show's season page always lists the current
    one - so the old show/season/episode-number path is re-matched against that page."""
    host = url_host(url)
    if not (host_matches(host, "10.com.au") or host_matches(host, "10play.com.au")):
        return None
    parts = [p for p in urllib.parse.urlsplit(url).path.split("/") if p]
    if len(parts) != 5 or parts[1].lower() != "episodes" \
            or not parts[2].lower().startswith("season-") or not parts[3].lower().startswith("episode-"):
        return None
    show, season, episode = parts[0].lower(), parts[2].lower(), parts[3].lower()

    def season_text():
        """The season data as text. 10's CDN occasionally answers plain readers with a 404-OK
        bot page, so this alternates the show-API JSON and the season page with pauses, then
        falls back to requests if it's there. One repair costs a handful of reads, once."""
        pages = ("https://10.com.au/api/shows/%s" % show,
                 "https://10.com.au/%s/episodes/%s" % (show, season))
        for wait in (0, 3, 0, 3):
            if wait:
                time.sleep(wait)
            for page in pages:
                try:
                    return _http_text(page)
                except Exception:
                    pass
        try:
            import requests
            for page in pages:
                r = requests.get(page, timeout=30, headers={
                    "User-Agent": BROWSER_UA,
                    "Accept": "application/json, text/html;q=0.9, */*;q=0.8"})
                if r.status_code == 200:
                    return r.text
        except Exception:
            pass
        return None

    raw = season_text()
    if raw is None:
        log("Couldn't read the season page to find this episode's new address (10's server kept refusing)")
        return None
    text = raw.replace("\\/", "/").replace("%2F", "/").replace("%2f", "/")
    host_rx = r"(?:https?:)?(?://(?:www\.)?10(?:play)?\.com\.au)?"
    m = re.search(host_rx + "/" + re.escape(show) + r"/episodes/" + re.escape(season) + "/" + re.escape(episode)
                  + r"/(tpv\d{6}[a-z]{5})(?=[\"'?#/\\\s<]|$)", text, re.I)
    if m:
        return "https://10.com.au/%s/episodes/%s/%s/%s" % (show, season, episode, m.group(1).lower())
    # The season page no longer carries old-shape links: 10's episode addresses are now
    # /<show>/<season id>/video/<tpv id>. Its episode data pairs each "Ep.N" title with a
    # urlCode, and the show's Watch-Latest link carries the season's sh... id.
    want = int(re.sub(r"\D", "", episode) or 0)
    shid = _ten_video_season(text, show)
    if shid and want:
        hit = next((c for c, n in _ten_episode_codes(text) if n == want), None)
        if hit:
            return "https://10.com.au/%s/%s/video/%s" % (show, shid, hit)
    return None


def ten_season_episodes(url, log=lambda t: None):
    """The episodes a 10 season page lists. The page no longer carries episode links - its
    data pairs each "Ep.N" title with a urlCode, and the show's Watch-Latest link carries
    the season's sh... id, which is what the /video/ addresses hang off. -> [(title, url)]
    newest first, or [] when the page doesn't parse."""
    host = url_host(url)
    if not (host_matches(host, "10.com.au") or host_matches(host, "10play.com.au")):
        return []
    parts = [p for p in urllib.parse.urlsplit(url).path.split("/") if p]
    if len(parts) != 3 or parts[1].lower() != "episodes" or not parts[2].lower().startswith("season-"):
        return []
    show = parts[0].lower()
    try:
        raw = _http_text("https://10.com.au/%s/episodes/%s" % (show, parts[2].lower()))
    except Exception:
        return []
    text = raw.replace("\\/", "/").replace("%2F", "/").replace("%2f", "/")
    shid = _ten_video_season(text, show)
    if not shid:
        log("No episode data on 10's %s season page (no /video/ link to hang the episodes off)." % show)
        return []
    out, seen = [], set()
    for code, n in _ten_episode_codes(text):
        u = "https://10.com.au/%s/%s/video/%s" % (show, shid, code)
        if u not in seen:
            seen.add(u)
            out.append(("Ep.%d" % n, u))
    return out


def ten_season_of(url):
    """The season page a 10 episode link belongs to (opt-in 'queue the whole season'), else None.
    A 10 share link can carry extra address parts or ?query junk on top of the usual
    show/episodes/season-N/episode-N/tpv... path - the season is whichever /episodes/<season>
    it sits in. A season page itself (3 parts) is already a season, so it returns None."""
    if not url_host(url):  # pasted without https://
        url = "https://" + url.strip()
    host = url_host(url)
    if not (host_matches(host, "10.com.au") or host_matches(host, "10play.com.au")):
        return None
    parts = [p for p in urllib.parse.urlsplit(url).path.split("/") if p]
    if len(parts) >= 4 and parts[1].lower() == "episodes" and parts[2].lower().startswith("season-"):
        return "https://10.com.au/%s/episodes/%s" % (parts[0].lower(), parts[2].lower())
    return None
# ------------------------------------------------------------ sign-in without argv passwords
# yt-dlp gets the sign-in from a private config file in the user's temp folder instead of
# --username/--password on its command line (which every process on the PC can read via
# WMI). The file is deleted as soon as the yt-dlp run that used it is over (and any
# leftover is swept at startup and when a queue finishes).
_LOGIN_CONFIGS = []                     # everything made this session (exit-sweep safety net)
_LOGIN_CONFIGS_TLS = threading.local()  # what the calling thread's current yt-dlp run uses


def login_args(user, password):
    """['--config-location', file] with the sign-in in it (never on the command line)."""
    fd, path = tempfile.mkstemp(prefix="RoyalRipper-login-%d-" % os.getpid(), suffix=".conf")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("--username=%s\n--password=%s\n" % (shlex.quote(user or ""), shlex.quote(password or "")))
    _LOGIN_CONFIGS.append(path)
    paths = getattr(_LOGIN_CONFIGS_TLS, "paths", None)
    if paths is None:
        paths = _LOGIN_CONFIGS_TLS.paths = []
    paths.append(path)
    return ["--config-location", path]


def drop_login_configs():
    """Delete the sign-in config files the calling thread's yt-dlp run just used."""
    paths = getattr(_LOGIN_CONFIGS_TLS, "paths", None) or []
    _LOGIN_CONFIGS_TLS.paths = []
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass


def _sweep_login_configs(own=False):
    """Delete sign-in config files: our own now (the app is exiting) or any other run's
    that has been sitting in temp for over an hour."""
    if own:
        for p in list(_LOGIN_CONFIGS):
            try:
                os.remove(p)
            except OSError:
                pass
        _LOGIN_CONFIGS[:] = []
        drop_login_configs()
        return
    try:
        for p in glob.glob(os.path.join(tempfile.gettempdir(), "RoyalRipper-login-*.conf")):
            if time.time() - os.path.getmtime(p) > 3600:
                os.remove(p)
    except OSError:
        pass


atexit.register(_sweep_login_configs, own=True)
# ------------------------------------------------------------ Firefox profiles and cookies on disk
SIGNIN_SITES = (("SBS On Demand", "https://www.sbs.com.au/ondemand", "sbs.com.au"),
                ("10", "https://10.com.au", "10.com.au"),
                ("9Now", "https://www.9now.com.au", "9now.com.au"),
                ("7plus", "https://7plus.com.au", "7plus.com.au"),
                ("TVNZ+", "https://www.tvnz.co.nz", "tvnz.co.nz"),
                ("ABC iView", "https://iview.abc.net.au", "abc.net.au"))
AUTH_COOKIE = re.compile(r"auth|token|sess|login|refresh|access|jwt|sso|user|account|member", re.I)
# Sites where yt-dlp needs one particular cookie: 7plus signs in only with its "glt_<key>" login
# cookie on 7plus.com.au itself - without it yt-dlp quietly downloads anonymously (max 504p).
SIGNIN_COOKIE = {"7plus.com.au": re.compile(r"^glt_", re.I)}


def firefox_exe():
    """Path to Firefox, or None."""
    if IS_WIN:
        try:
            import winreg
            for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\firefox.exe") as k:
                        path = (winreg.QueryValue(k, None) or "").strip('"')
                        if os.path.isfile(path):
                            return path
                except OSError:
                    pass
        except ImportError:
            pass
        for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(env)
            path = os.path.join(base, "Mozilla Firefox", "firefox.exe") if base else ""
            if path and os.path.isfile(path):
                return path
        return None
    return shutil.which("firefox")


def firefox_root():
    if IS_WIN:
        return os.path.join(os.environ.get("APPDATA", ""), "Mozilla", "Firefox")
    if IS_MAC:
        return os.path.expanduser("~/Library/Application Support/Firefox")
    return os.path.expanduser("~/.mozilla/firefox")


def firefox_profiles(root=None):
    """Firefox profile folders that hold cookies, most recently used first."""
    import configparser
    root = root or firefox_root()
    found = []
    cp = configparser.RawConfigParser()
    try:
        cp.read(os.path.join(root, "profiles.ini"), encoding="utf-8")
    except (configparser.Error, OSError):
        return []
    for sec in cp.sections():
        low = sec.lower()
        if low.startswith("profile"):
            path, rel = cp.get(sec, "Path", fallback=None), cp.get(sec, "IsRelative", fallback="1") == "1"
        elif low.startswith("install"):
            path, rel = cp.get(sec, "Default", fallback=None), True
        else:
            continue
        if not path:
            continue
        full = os.path.normpath(os.path.join(root, path) if rel else path)
        if os.path.isfile(os.path.join(full, "cookies.sqlite")) and full not in found:
            found.append(full)
    return sorted(found, key=lambda d: os.path.getmtime(os.path.join(d, "cookies.sqlite")), reverse=True)


def _profile_cookies(profile, domain, with_wal, exact=False):
    """Cookie names Firefox has for a site, read from a copy of its cookie database
    (exact: only cookies for the site itself, not its subdomains - what yt-dlp sends)."""
    import sqlite3
    tmp = tempfile.mkdtemp(prefix="royalripper_ff_")
    try:
        for suffix in ("", "-wal", "-shm") if with_wal else ("",):
            src = os.path.join(profile, "cookies.sqlite" + suffix)
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(tmp, "cookies.sqlite" + suffix))
        con = sqlite3.connect(os.path.join(tmp, "cookies.sqlite"))
        try:
            if exact:
                return [r[0] for r in con.execute(
                    "SELECT name FROM moz_cookies WHERE host = ? OR host = ?", (domain, "." + domain))]
            return [r[0] for r in con.execute(
                "SELECT name FROM moz_cookies WHERE host = ? OR host = ? OR host LIKE ?",
                (domain, "." + domain, "%." + domain))]
        finally:
            con.close()
    except Exception:
        return []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def firefox_signin(domain, root=None):
    """How Firefox stands with a site:
    'ready'         signed in, and Royal Ripper/yt-dlp can read it now
    'close_firefox' signed in, but Firefox is still holding the new sign-in - close Firefox
    'visited'       Firefox has been to the site but isn't signed in
    'no'            nothing for that site     'noprofile'  no Firefox profile found"""
    profiles = firefox_profiles(root)
    if not profiles:
        return "noprofile"
    need = SIGNIN_COOKIE.get(domain)
    signed = (lambda names: any(need.match(n) for n in names)) if need else \
        (lambda names: any(AUTH_COOKIE.search(n) for n in names))
    best = "no"
    for prof in profiles:
        # yt-dlp reads Firefox's main cookie file; a sign-in made while Firefox is still open can
        # sit in the side file (-wal) until Firefox closes.
        main = _profile_cookies(prof, domain, with_wal=False, exact=bool(need))
        if signed(main):
            return "ready"
        full = _profile_cookies(prof, domain, with_wal=True, exact=bool(need))
        if signed(full):
            best = "close_firefox"
        elif (main or full) and best == "no":
            best = "visited"
    return best


def cookie_domain_of(url):
    """Which sign-in domain a URL belongs to (abc.net.au for iview.abc.net.au), or ''."""
    host = (url_host(url) or "").lower().strip(".")
    for _name, _page, domain in SIGNIN_SITES:
        if host == domain or host.endswith("." + domain):
            return domain
    return ""


def firefox_cookie_copy(url="", root=None):
    """A private copy of Firefox's cookie database for one retried download: cookies.sqlite
    plus its -wal and -shm side files (a sign-in made while Firefox is still open can sit in
    the -wal alone) copied into a fresh temp folder, which the caller points yt-dlp at as
    --cookies-from-browser firefox:<folder> and deletes in its finally. The profile that
    actually holds the site's cookies is preferred. -> the folder path, or None when there
    is nothing to copy; the path is never logged."""
    profs = firefox_profiles(root)
    domain = cookie_domain_of(url)
    if domain:
        with_site = [p for p in profs if _profile_cookies(p, domain, with_wal=True)]
        profs = with_site or profs
    if not profs:
        return None
    tmp = tempfile.mkdtemp(prefix="RoyalRipper-cookies-")
    try:
        for suffix in ("", "-wal", "-shm"):
            src = os.path.join(profs[0], "cookies.sqlite" + suffix)
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(tmp, "cookies.sqlite" + suffix))
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)
        return None
    if not os.path.isfile(os.path.join(tmp, "cookies.sqlite")):
        shutil.rmtree(tmp, ignore_errors=True)
        return None
    return tmp


# ---------------------------------------------------- Edge and Chrome sign-ins, automatically
# Chromium's browsers keep their cookies in an sqlite database (the values are encrypted,
# but the names carry the sign-in state) and their localStorage in a folder of LevelDB
# files that read straight off disk - neither browser needs closing first.

_LDB_MAGICS = (b"\x57\xfb\x80\x8b\x24\x75\x47\xdb",   # the tail Chromium's LevelDB writes
               b"\x5f\x4d\x9b\x1b\xb8\x47\x47\xdb")   # upstream leveldb's


def chromium_exe(browser):
    """Path to Microsoft Edge or Google Chrome, or None."""
    exe = "msedge.exe" if browser == "edge" else "chrome.exe"
    if IS_WIN:
        try:
            import winreg
            for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\%s" % exe) as k:
                        path = (winreg.QueryValue(k, None) or "").strip('"')
                        if os.path.isfile(path):
                            return path
                except OSError:
                    pass
        except ImportError:
            pass
        dirs = {"edge": (("ProgramFiles(x86)", ("Microsoft", "Edge", "Application")),
                         ("ProgramFiles", ("Microsoft", "Edge", "Application"))),
                "chrome": (("ProgramFiles", ("Google", "Chrome", "Application")),
                           ("ProgramFiles(x86)", ("Google", "Chrome", "Application")),
                           ("LOCALAPPDATA", ("Google", "Chrome", "Application")))}[browser]
        for env, parts in dirs:
            base = os.environ.get(env)
            path = os.path.join(base, *parts) if base else ""
            if path and os.path.isfile(path):
                return path
        return None
    return shutil.which(exe[:-4])


def _chromium_roots():
    """Where the installed Chromium browsers keep their profiles ('edge'/'chrome' -> folder)."""
    local = os.environ.get("LOCALAPPDATA") or ""
    out = []
    for browser, parts in (("edge", ("Microsoft", "Edge", "User Data")),
                           ("chrome", ("Google", "Chrome", "User Data"))):
        root = os.path.join(local, *parts) if local else ""
        if root and os.path.isdir(root):
            out.append((browser, root))
    return out


def _varint(buf, pos):
    """A LevelDB varint: little-endian, seven bits at a time."""
    out = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        out |= (b & 0x7F) << shift
        if not b & 0x80:
            return out, pos
        shift += 7


def _snappy_decompress(data):
    """The snappy dialect Chromium's LevelDB writes: an uncompressed-length varint, then
    literal runs and back-copies."""
    _, pos = _varint(data, 0)
    out = bytearray()
    while pos < len(data):
        tag = data[pos]
        pos += 1
        kind = tag & 3
        if kind == 0:  # a literal run - its length rides on the tag or in bytes after it
            ln = (tag >> 2) + 1
            if tag >= 240:
                extra = (tag >> 2) - 59
                ln = int.from_bytes(data[pos:pos + extra], "little") + 1
                pos += extra
            out += data[pos:pos + ln]
            pos += ln
        else:  # a back-copy of something already written out
            if kind == 1:
                ln = 4 + ((tag >> 2) & 7)
                offset = ((tag >> 5) << 8) | data[pos]
                pos += 1
            elif kind == 2:
                ln = 1 + (tag >> 2)
                offset = int.from_bytes(data[pos:pos + 2], "little")
                pos += 2
            else:
                ln = 1 + (tag >> 2)
                offset = int.from_bytes(data[pos:pos + 4], "little")
                pos += 4
            start = len(out) - offset
            for i in range(ln):
                out.append(out[start + i])
    return bytes(out)


def _leveldb_block(buf, off, size):
    """The (key, value) pairs of one LevelDB block; its trailing byte says if it's compressed."""
    data = buf[off:off + size]
    if buf[off + size] == 1:
        data = _snappy_decompress(data)
    elif buf[off + size] != 0:
        return []
    # four trailing bytes count the restart points; the entries end just before them
    end = len(data) - 4 - 4 * int.from_bytes(data[-4:], "little")
    entries, last = [], b""
    pos = 0
    while pos < end:
        shared, pos = _varint(data, pos)
        non_shared, pos = _varint(data, pos)
        vlen, pos = _varint(data, pos)
        key = last[:shared] + data[pos:pos + non_shared]
        pos += non_shared
        entries.append((key, data[pos:pos + vlen]))
        pos += vlen
        last = key
    return entries


def _leveldb_table(path):
    """Every (key, value) a LevelDB table file (.ldb) holds."""
    try:
        with open(path, "rb") as f:
            buf = f.read()
    except OSError:
        return []
    if len(buf) < 52 or buf[-8:] not in _LDB_MAGICS:
        return []
    foot = buf[-48:]  # metaindex handle, index handle, padding, magic
    _, p = _varint(foot, 0)
    _, p = _varint(foot, p)
    idx_off, p = _varint(foot, p)
    idx_sz, p = _varint(foot, p)
    out = []
    try:
        for _, handle in _leveldb_block(buf, idx_off, idx_sz):
            off, p2 = _varint(handle, 0)
            size, p2 = _varint(handle, p2)
            out += _leveldb_block(buf, off, size)
    except IndexError:  # a torn read beats a crash
        return out
    return out


def _writebatch(batch):
    """The (key, value) writes inside one LevelDB WriteBatch record (12 header bytes first)."""
    if len(batch) < 12:
        return []
    out = []
    pos = 12
    while pos < len(batch):
        op = batch[pos]
        pos += 1
        if op == 0:
            _, pos = _varint(batch, pos)
        elif op == 1:
            klen, pos = _varint(batch, pos)
            key = batch[pos:pos + klen]
            pos += klen
            vlen, pos = _varint(batch, pos)
            out.append((key, batch[pos:pos + vlen]))
            pos += vlen
        else:
            break
    return out


def _leveldb_log(path):
    """Every (key, value) a LevelDB write-ahead log (.log) holds; records can straddle its
    32 KiB blocks, so their pieces are stitched together first."""
    try:
        with open(path, "rb") as f:
            buf = f.read()
    except OSError:
        return []
    out = []
    pos = 0
    frag = b""
    while pos + 7 <= len(buf):
        left = 32768 - (pos % 32768)
        if left < 7:  # a block's tail is too small for another record header
            pos += left
            continue
        ln = int.from_bytes(buf[pos + 4:pos + 6], "little")
        typ = buf[pos + 6]
        payload = buf[pos + 7:pos + 7 + ln]
        pos += 7 + ln
        if typ == 1:
            batch, frag = payload, payload
        elif typ == 2:
            frag = payload
            continue
        elif typ == 3:
            frag = frag + payload
            continue
        elif typ == 4:
            batch, frag = frag + payload, b""
        else:  # 0: filler after a compaction - everything behind it is dead
            frag = b""
            continue
        out += _writebatch(batch)
    return out


def _ls_name(tail):
    """The localStorage name at the end of a record key - Chromium writes these as UTF-16."""
    if tail and len(tail) % 2 == 0:
        t = tail.decode("utf-16-le", "replace")
        if "\x00" not in t:
            return t
    return tail.decode("latin-1", "replace")


def _ls_value(raw):
    """A localStorage value's first byte marks its encoding: 0 = one-byte chars, 1 = UTF-16."""
    if raw and raw[0] == 1:
        return raw[1:].decode("utf-16-le", "replace")
    if raw and raw[0] == 0:
        return raw[1:].decode("latin-1", "replace")
    return raw.decode("latin-1", "replace")


def chromium_ls_records():
    """(origin, name, value) for every localStorage entry Edge and Chrome hold. Each entry's
    record key is '_<origin>\\x00\\x01<name>'."""
    for _, root in _chromium_roots():
        for prof in sorted(glob.glob(os.path.join(root, "*"))):
            ls = os.path.join(prof, "Local Storage", "leveldb")
            if not os.path.isdir(ls):
                continue
            for name in sorted(os.listdir(ls)):
                path = os.path.join(ls, name)
                try:
                    recs = _leveldb_table(path) if name.endswith(".ldb") else \
                        _leveldb_log(path) if name.endswith(".log") else []
                except Exception:
                    recs = []
                for key, val in recs:
                    sep = key.find(b"\x00\x01")
                    if sep < 0:
                        continue
                    origin = key[:sep].decode("latin-1", "replace")
                    yield origin.lstrip("_"), _ls_name(key[sep + 2:]), _ls_value(val)


def chromium_profiles(browser):
    """The profile folders Edge or Chrome keep ('Default', 'Profile 1', ...)."""
    root = dict(_chromium_roots()).get(browser)
    return [p for p in sorted(glob.glob(os.path.join(root, "*")))
            if os.path.isdir(p) and os.path.isfile(os.path.join(p, "Preferences"))] if root else []


def chromium_cookie_names(profile, domain, exact=False):
    """Cookie names an Edge/Chrome profile holds for a site, read from a copy of its cookie
    database (exact: only cookies for the site itself, not its subdomains - what yt-dlp sends)."""
    import sqlite3
    src = next((os.path.join(profile, *sub) for sub in (("Network", "Cookies"), ("Cookies",))
                if os.path.isfile(os.path.join(profile, *sub))), "")
    if not src:
        return []
    tmp = tempfile.mkdtemp(prefix="royalripper_cr_")
    try:
        shutil.copy2(src, os.path.join(tmp, "Cookies"))
        for suffix in ("-journal", "-wal"):
            if os.path.isfile(src + suffix):
                shutil.copy2(src + suffix, os.path.join(tmp, "Cookies" + suffix))
        con = sqlite3.connect(os.path.join(tmp, "Cookies"))
        try:
            if exact:
                rows = con.execute(
                    "SELECT name FROM cookies WHERE host_key = ? OR host_key = ?",
                    (domain, "." + domain)).fetchall()
            else:
                rows = con.execute(
                    "SELECT name FROM cookies WHERE host_key = ? OR host_key = ? OR host_key LIKE ?",
                    (domain, "." + domain, "%." + domain)).fetchall()
            return [r[0] for r in rows]
        finally:
            con.close()
    except Exception:
        return []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def chromium_signin(browser, domain):
    """How Edge or Chrome stands with a site - the same verdicts as firefox_signin, minus
    'close_firefox': their cookie database is readable while the browser is open.
    'ready'      signed in
    'visited'    the browser has been to the site but isn't signed in
    'no'         nothing for that site     'noprofile'  no browser profile found"""
    profiles = chromium_profiles(browser)
    if not profiles:
        return "noprofile"
    need = SIGNIN_COOKIE.get(domain)
    signed = (lambda names: any(need.match(n) for n in names)) if need else \
        (lambda names: any(AUTH_COOKIE.search(n) for n in names))
    best = "no"
    for prof in profiles:
        names = chromium_cookie_names(prof, domain, exact=bool(need))
        if signed(names):
            return "ready"
        if names and best == "no":
            best = "visited"
    return best
# ------------------------------------------------------------ saved site logins
# 10 signs in with email + password only (yt-dlp can't use browser cookies for it). If the user
# ticks "remember", the password is stored encrypted with Windows' own per-user encryption (DPAPI),
# so the file is useless on another PC or Windows account. It is never put in problem reports.
LOGINS_FILE = os.path.join(BASE_DIR, "logins.dat")
PASSWORD_SITES = {"10.com.au": "10"}


def _dpapi(data, protect):
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
    buf = ctypes.create_string_buffer(data, len(data))
    src, dst = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), BLOB()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(dst)):  # 0x1: no UI
        raise OSError("Windows couldn't %s the password" % ("encrypt" if protect else "decrypt"))
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(dst.pbData)


def load_logins():
    d = _load_json(LOGINS_FILE, None, shape=dict)  # corrupt -> .broken + a plain line
    return d if isinstance(d, dict) else {}


def saved_login(site):
    """(email, password) saved for a site, or None - or the string "other-pc" when there IS
    a saved login but it can't be decrypted on this PC (Windows encrypts it per machine,
    so one remembered on another PC is unreadable here)."""
    e = load_logins().get(site)
    if not (IS_WIN and isinstance(e, dict) and e.get("user") and e.get("pw")):
        return None
    try:
        import base64
        return e["user"], _dpapi(base64.b64decode(e["pw"]), False).decode("utf-8")
    except Exception:
        return "other-pc"


def saved_login_usable(site, log=None):
    """saved_login() with the "other-pc" case turned into None and explained: the caller
    shouldn't hand a stray string on as if it were (user, password)."""
    login = saved_login(site)
    if login != "other-pc":
        return login
    pc = load_logins().get(site, {}).get("pc") or ""
    if log:
        log("Your saved %s login was saved on a different PC%s - please sign in again here."
            % (PASSWORD_SITES.get(site, site), " (%s)" % pc if pc else ""))
    return None


def save_login(site, user, password):
    if not IS_WIN:
        raise OSError("remembering passwords needs Windows")
    import base64
    d = load_logins()
    d[site] = {"user": user, "pw": base64.b64encode(_dpapi(password.encode("utf-8"), True)).decode("ascii"),
               "pc": platform.node(), "saved": time.strftime("%Y-%m-%d")}
    write_atomic(LOGINS_FILE, json.dumps(d, indent=2))


def forget_login(site):
    d = load_logins()
    if d.pop(site, None) is not None:
        write_atomic(LOGINS_FILE, json.dumps(d, indent=2))


def login_site(url):
    """Which password-login site a URL belongs to ("10.com.au"), or None."""
    host = canonical_site(url_host(url))
    return next((s for s in PASSWORD_SITES if host_matches(host, s)), None)


def check_ten_login(user, password):
    """Try the email + password with 10 (the same request yt-dlp makes). -> "ok", "bad" or an error."""
    import base64
    import datetime
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
    req = urllib.request.Request("https://10.com.au/api/user/auth", method="POST",
                                 data=json.dumps({"email": user, "password": password}).encode(),
                                 headers={"Content-Type": "application/json", "Referer": "https://10.com.au/",
                                          "X-Network-Ten-Auth": base64.b64encode(stamp.encode()).decode(),
                                          "User-Agent": BROWSER_UA})
    try:
        with open_site(req, timeout=20) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        return "ok" if (d.get("jwt") or {}).get("accessToken") else "unexpected reply from 10"
    except urllib.error.HTTPError as e:
        return "bad" if e.code in (400, 401, 403) else "10 said HTTP %d" % e.code
    except Exception as e:
        return str(e)
# ------------------------------------------------------------ show search (the 5 channels)
SEARCH_CHANNELS = ["ABC iView", "10", "SBS On Demand", "7plus", "9Now"]
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36")
# Show-page addresses for each channel (used to tidy and filter web search results)
SHOW_LINKS = {
    "ABC iView": (r"https?://iview\.abc\.net\.au/show/[a-z0-9-]+", "iview.abc.net.au/show"),
    "10": (r"https?://(?:www\.)?10(?:play)?\.com\.au/[a-z0-9-]+", "10.com.au"),
    "SBS On Demand": (r"https?://www\.sbs\.com\.au/ondemand/(?:tv-series|movie|tv-program)/[a-z0-9-]+",
                      "sbs.com.au/ondemand"),
    "7plus": (r"https?://7plus\.com\.au/[a-z0-9-]+", "7plus.com.au"),
    "9Now": (r"https?://www\.9now\.com\.au/[a-z0-9-]+", "9now.com.au"),
}
NOT_SHOWS = TEN_NOT_SHOWS | {"live-tv", "shows-a-z", "tv-guide", "categories", "my-list", "watchlist", "show",
                             "ondemand", "sport", "news", "movies", "genre", "channel", "channels", "help", "faq",
                             "privacy", "terms", "about", "contact", "kids", "collection", "collections"}


def _api_json(url, headers=None, timeout=15):
    h = {"User-Agent": BROWSER_UA, "Accept": "application/json"}
    h.update(headers or {})
    try:
        return json.loads(fetch_text(url, headers=h, timeout=timeout))
    except ValueError:
        # a content filter or an outage answers with a web page where the API lives
        raise RuntimeError("the site answered with a web page instead of data "
                           "(an outage or a content filter may have blocked it) "
                           "- try again in a while")


def _walk(obj):
    """Every dict inside a JSON document."""
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")


def search_7plus(q):
    params = {"searchTerm": q, "market-id": "4", "api-version": "4.4", "platform-id": "androidtv",
              "platform-version": "5.25.0.0"}
    data = _api_json("https://searchapi.swm.digital/3.0/api/Search?" + urllib.parse.urlencode(params),
                     headers={"x-swm-apikey": "kGcrNnuPClrkynfnKwG8IA/NhVG6ut5nPEdWF2jscvE="})
    out = []
    for d in _walk(data):
        link = d.get("contentLink")
        path = link.get("url") if isinstance(link, dict) else link if isinstance(link, str) else None
        if not path:
            continue
        slug = path.split("?")[0].strip("/").split("/")[0]
        title = d.get("title") or (d.get("image") or {}).get("altTag") or (d.get("cardData") or {}).get("title")
        if slug and slug not in NOT_SHOWS and title:
            out.append((str(title).strip(), "https://7plus.com.au/" + slug))
    return out


def search_9now(q):
    params = {"device": "web", "q": q, "region": "nsw"}
    data = _api_json("https://tv-api.9now.com.au/v2/pages/search?" + urllib.parse.urlencode(params))
    out = []
    for d in _walk(data.get("results", data)):
        if d.get("type") == "tv-series" and d.get("slug") and str(d.get("name", "")).strip():
            out.append((d["name"].strip(), "https://www.9now.com.au/" + d["slug"]))
    return out


TEN_SIG_KEY = "b918ff793563080c5821c89ee6c415c363cb36d369db1020369ac4b405a0211d"


def _ten_get(url):
    import hmac
    import hashlib
    import binascii
    ts = int(time.time())
    sig = hmac.new(binascii.unhexlify(TEN_SIG_KEY), ("%d:%s" % (ts, url)).encode(), hashlib.sha256).hexdigest()
    return _api_json(url, headers={"tp-acceptfeature": "v1/fw;v1/drm;v2/live", "tp-platform": "UAP",
                                   "X-N10-SIG": "%d_%s" % (ts, sig)})


def search_10(q):
    cfg = _ten_get("https://10.com.au/api/v1/config?SystemName=android&manufacturer=nvidia")
    data = _ten_get(cfg["searchApiEndpoint"] + urllib.parse.quote(q))
    out = []
    for d in _walk(data):
        if d.get("type") != "Show" or not d.get("title"):
            continue
        slug = None
        for key in ("showUrl", "url", "webUrl", "pageUrl", "link", "slug", "showSlug"):
            v = str(d.get(key) or "")
            m = re.search(r"(?:10(?:play)?\.com\.au)?/?([a-z0-9][a-z0-9-]+)/?$", v.split("?")[0])
            if m and m.group(1) not in NOT_SHOWS:
                slug = m.group(1)
                break
        out.append((d["title"].strip(), "https://10.com.au/" + (slug or _slugify(d["title"]))))
    return out


SBS_API_KEY = "ce3f270a-31fb-486e-855e-4f608a62640e"  # SBS's public catalogue-reader key


def search_sbs(q):
    data = _api_json("https://content-search.pr.sbsod.com/catalogue?" + urllib.parse.urlencode({"q": q, "limit": 30}),
                     headers={"x-api-key": SBS_API_KEY, "accept-language": "en"})
    kinds = {"TV_SERIES": "tv-series", "SPORTS_SERIES": "tv-series", "NEWS_SERIES": "news-series",
             "MOVIE": "movie", "TV_PROGRAM": "tv-program", "NEWS_PROGRAM": "tv-program", "SPORTS_PROGRAM": "tv-program"}
    out = []
    for d in data.get("items", []):
        kind = kinds.get(d.get("entityType"))
        if kind and d.get("slug") and d.get("title"):
            title = d["title"].strip()
            if d.get("liveStream"):
                # SBS's 24-hour FAST channel for the show shares the show's address shape
                # (Insight's does) - say so, or people queue the channel and record
                # whatever it happens to be airing instead of the catch-up episode
                title += " (live channel)"
            out.append((title, "https://www.sbs.com.au/ondemand/%s/%s" % (kind, d["slug"])))
    return out


def web_search(q, channel):
    """Search the web for a channel's show pages (iView has no public search; also the fallback
    when a channel's own search stops answering)."""
    pattern, domain = SHOW_LINKS[channel]
    found = []

    def keep(title, url):
        m = re.match(pattern, urllib.parse.unquote(url), re.I)
        if not m:
            return
        link = m.group(0).lower().replace("10play.com.au", "10.com.au")
        if link.rstrip("/").rsplit("/", 1)[-1] in NOT_SHOWS or any(link == f[1] for f in found):
            return
        title = html.unescape(re.sub(r"<[^>]+>", "", title))
        title = re.split(r"\s+[|\u2013\u2014-]\s+|\s*:\s*Watch\b", title)[0].strip() or link.rsplit("/", 1)[-1]
        found.append((title, link))
    query = "site:%s %s" % (domain, q)
    try:
        rss = fetch_text("https://www.bing.com/search?format=rss&count=30&q=" + urllib.parse.quote(query),
                         headers={"User-Agent": BROWSER_UA}, timeout=15)
        for item in re.findall(r"<item>(.*?)</item>", rss, re.S):
            t = re.search(r"<title>(.*?)</title>", item, re.S)
            l = re.search(r"<link>(.*?)</link>", item, re.S)
            if l:
                keep(t.group(1) if t else "", html.unescape(l.group(1).strip()))
    except Exception:
        pass
    if not found:
        try:
            page = fetch_text("https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query),
                              headers={"User-Agent": BROWSER_UA}, timeout=15)
            for href, title in re.findall(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S):
                u = urllib.parse.parse_qs(urllib.parse.urlsplit(html.unescape(href)).query).get("uddg", [href])[0]
                keep(title, u)
        except Exception:
            pass
    return found


SITE_SEARCH = {"10": search_10, "SBS On Demand": search_sbs, "7plus": search_7plus, "9Now": search_9now}


def search_channel(q, channel):
    """[(title, show page URL)] and where they came from ("site" or "web")."""
    fn = SITE_SEARCH.get(channel)
    if fn:
        try:
            rows = fn(q)
            seen, out = set(), []
            for t, u in rows:
                if u not in seen:
                    seen.add(u)
                    out.append((t, u))
            if out:
                return out, "site"
        except Exception:
            pass
    return web_search(q, channel), "web"
# ------------------------------------------------------------ sign-in verdicts, per browser and site
FIREFOX_SITES = {"7plus.com.au": "7plus", "sbs.com.au": "SBS On Demand", "9now.com.au": "9Now",
                 "abc.net.au": "ABC iView"}
_FF_CACHE = {}


def firefox_site(url):
    host = canonical_site(url_host(url))
    return next((d for d in FIREFOX_SITES if host_matches(host, d)), None)


def firefox_state(domain):
    """firefox_signin(), remembered for 10 minutes so a whole season doesn't re-read Firefox each time."""
    hit = _FF_CACHE.get(domain)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    try:
        state = firefox_signin(domain)
    except Exception:
        state = "no"
    _FF_CACHE[domain] = (time.time(), state)
    return state


BROWSER_LABEL = {"firefox": "Firefox", "edge": "Edge", "chrome": "Chrome"}
# SIGNIN_BROWSER_CHOICES lives in ripper.paths now (it is a settings choice list)


def signin_order(pref=None):
    """The browsers to try a sign-in in, with the Settings > 'Sign-in browser' choice
    first: Auto (Firefox first) keeps the long-standing Firefox, Edge, Chrome order -
    the order the sign-in dialog teaches - and a named browser jumps the queue."""
    if pref in SIGNIN_BROWSER_CHOICES[1:]:
        first = pref.lower()
        return (first,) + tuple(b for b in ("firefox", "edge", "chrome") if b != first)
    return ("firefox", "edge", "chrome")


def signin_browser(domain, pref=None):
    """Which browser holds a usable sign-in for a site: (browser, state), tried in
    Settings > 'Sign-in browser' order (see signin_order). browser is None when none
    of them is signed in - state then says what the first browser in the order made
    of the site, so 'close_firefox' still gets its close-Firefox coaching."""
    first_state = "no"
    for n, browser in enumerate(signin_order(pref)):
        state = firefox_state(domain) if browser == "firefox" else chromium_signin(browser, domain)
        if state == "ready":
            return browser, "ready"
        if n == 0:
            first_state = state
    return None, first_state


def signin_state(domain, pref=None, log=lambda t: None):
    """(browser, state) for one sign-in site, checked now - the one checker that the
    sign-in dialog's Check and Check-all buttons and the Sign-in status dialog all
    share, browser preference included. TVNZ+'s sign-in is tokens harvested from the
    browsers' local storage, so it harvests instead of looking for cookies and
    reports browser 'tvnz'."""
    if domain == "tvnz.co.nz":
        from ripper.nz import tvnz_harvest_chromium, tvnz_harvest_firefox, tvnz_signin_state
        had = tvnz_signin_state() == "ready"
        got = tvnz_harvest_firefox(log) or tvnz_harvest_chromium(log)
        return "tvnz", "ready" if (got or had) else "no"
    _FF_CACHE.pop(domain, None)  # a cached verdict would hide a sign-in made a moment ago
    return signin_browser(domain, pref)
# ------------------------------------------------------------ radio and podcasts
AUDIO_PAGES = re.compile(r"abc\.net\.au/(?:listen|radio|radionational|triplej|classic|jazz|kidslisten)\b|"
                         r"sbs\.com\.au/(?:audio|language/[^?#]*podcast)|\.(?:rss|xml)(?:$|\?)|/feed/?(?:$|\?)|"
                         r"/podcast\.xml|feeds\.", re.I)


def is_audio_page(url):
    return bool(AUDIO_PAGES.search(url))


def find_feed(page_url, html=None):
    """The podcast/RSS feed a page advertises (ABC Listen, SBS Audio, most podcast pages), or None."""
    if html is None:
        try:
            html = fetch_text(page_url, timeout=20)
        except Exception:
            return None
    if html.lstrip()[:200].lower().startswith(("<?xml", "<rss", "<feed")) or "<rss" in html[:500].lower():
        return page_url  # already a feed
    for tag in re.findall(r"<link\b[^>]*>", html, re.I):
        if re.search(r"""type\s*=\s*["']application/(?:rss|atom)\+xml""", tag, re.I):
            m = re.search(r"""href\s*=\s*["']([^"']+)""", tag, re.I)
            if m:
                return urllib.parse.urljoin(page_url, m.group(1).replace("&amp;", "&"))
    m = re.search(r"""["'](https?://[^"'\s]+?(?:/podcast\.xml|\.rss|/rss/?|/feed/?))["']""", html, re.I)
    return m.group(1) if m else None


def supported_link(url):
    """True when a link is one of the services README's Services table advertises, so
    the clipboard offer may propose it: a recipe site (iView, 10, SBS On Demand, 7plus,
    9Now, TVNZ+, ThreeNow - their hosts also cover the ABC Kids / ABC Entertains and
    ABC Listen / SBS Audio pages), Tubi, or a radio / podcast page is_audio_page and
    find_feed handle. YouTube and everything else generic stay out - no nagging."""
    try:
        host = url_host(url)
        if host_matches(host, "youtube.com") or host_matches(host, "youtu.be"):
            return False
        if recipe_for(url) or is_audio_page(url):
            return True
        return host_matches(host, "tubitv.com")   # Tubi: movies and whole series
    except Exception:
        return False


# ------------------------------------------------------------ iView channel / category pages
IVIEW_LIST = re.compile(r"iview\.abc\.net\.au/(channel|category|collection)/([a-z0-9-]+)", re.I)


def iview_shows(url, log=lambda t: None):
    """Show pages linked from an iView channel or category page (ABC Kids, ABC Entertains ...).

    iView builds those pages with JavaScript, so this reads the page and iView's own data feed
    and collects every /show/ link it can find. -> [(title, url)]"""
    m = IVIEW_LIST.search(url)
    if not m:
        return []
    kind, slug = m.group(1).lower(), m.group(2).lower()
    sources = [url, "https://api.iview.abc.net.au/v3/%s/%s" % ("category" if kind != "channel" else "channel", slug)]
    if kind == "channel":
        sources.append("https://api.iview.abc.net.au/v3/category/" + slug)
    found = {}
    for src in sources:
        try:
            text = fetch_text(src, headers={"Accept": "application/json, text/html"}, timeout=20)
        except Exception as e:
            log("  (couldn't read %s: %s)" % (src, e))
            continue
        text = text.replace("\\/", "/")
        for show in re.findall(r"/show/([a-z0-9][a-z0-9-]*)", text):
            found.setdefault(show, None)
        for title, show in re.findall(r'"title"\s*:\s*"([^"]{1,120})"[^{}]{0,400}?/show/([a-z0-9][a-z0-9-]*)', text):
            if found.get(show) is None:
                found[show] = title
    return [(title or show.replace("-", " ").title(), "https://iview.abc.net.au/show/" + show)
            for show, title in found.items()]


# Show pages that yt-dlp can't list by itself: 7plus, 9Now and SBS show pages only work in a
# browser (their episode data loads with JavaScript), and iView show pages trip over ABC's
# markup changes. Each site publishes the same data through the JSON API its own site reads,
# so these collect the episode list from there in the address form yt-dlp does understand.
SEVENPLUS_SHOW = re.compile(r"7plus\.com\.au/([a-z0-9][a-z0-9-]*)/?$", re.I)
NINENOW_SHOW = re.compile(r"9now\.com\.au/([a-z0-9][a-z0-9-]*)/?$", re.I)
SBS_SHOW = re.compile(r"sbs\.com\.au/ondemand/(tv-series|movie|tv-program)/([a-z0-9][a-z0-9-]*)/?$", re.I)
IVIEW_SHOW = re.compile(r"iview\.abc\.net\.au/show/([a-z0-9][a-z0-9-]*)", re.I)


def sevenplus_episodes(slug, log=lambda t: None):
    """(title, address) for a 7plus show - addresses like 7plus.com.au/<show>?episode-id=<id>,
    the one form yt-dlp's 7plus reader accepts. The show's page data is on the CDN that
    7plus.com.au itself reads, and every episode card on it carries an episode-id."""
    try:
        # market-id alone, like yt-dlp's own read of this CDN: with the old
        # api-version=4.11 request the CDN answered with a legacy payload that
        # carried only the first season (Fat Pizza: Back in Business listed 4 of
        # its 11 episodes; Home and Away 225 of 453).
        data = _api_json("https://component-cdn.swm.digital/content/%s?%s" % (
            slug, urllib.parse.urlencode({"market-id": "4"})), timeout=30)
    except Exception as e:
        log("  (couldn't read 7plus's show data: %s)" % e)
        return []
    out, seen = [], set()
    for d in _walk(data):
        link = d.get("contentLink")
        path = link.get("url") if isinstance(link, dict) else link if isinstance(link, str) else ""
        m = re.search(r"episode-id=([A-Za-z0-9][A-Za-z0-9-]*)", str(path))
        if m and m.group(1) not in seen:
            seen.add(m.group(1))
            title = d.get("title") or (d.get("image") or {}).get("altTag") or \
                (d.get("cardData") or {}).get("title")
            out.append((str(title or m.group(1)).strip(),
                        "https://7plus.com.au/%s?episode-id=%s" % (slug, m.group(1))))
    log("  7plus: %d episodes" % len(out))
    return out


def ninenow_episodes(slug, log=lambda t: None):
    """(title, address) for a 9Now show - addresses like
    www.9now.com.au/<show>/season-N/episode-N, which yt-dlp reads directly."""
    try:
        data = _api_json("https://api.9now.com.au/web/tv-series?%s" % urllib.parse.urlencode(
            {"region": "nsw", "tvSeries": slug}), timeout=30)
    except Exception as e:
        log("  (couldn't read 9Now's show data: %s)" % e)
        return []
    ep_rx = re.compile(r"%s/season-\d+/episode-\d+" % re.escape(slug), re.I)
    out, seen = [], set()

    def text_of(node):
        """A human-readable label from a card field - 9Now wraps titles in METADATA blobs."""
        if isinstance(node, str):
            return node.strip()
        if isinstance(node, list):
            for v in node:
                t = text_of(v)
                if t:
                    return t
        elif isinstance(node, dict):
            for k in ("title", "text"):
                v = node.get(k)
                if isinstance(v, str) and v.strip():
                    return v.strip()
            for v in node.values():
                if isinstance(v, (dict, list)):
                    t = text_of(v)
                    if t:
                        return t
        return ""

    def dig(node, found):
        if isinstance(node, dict):
            for v in node.values():
                if isinstance(v, str):
                    found.extend(m.lower() for m in ep_rx.findall(v))
                elif isinstance(v, (dict, list)):
                    dig(v, found)
        elif isinstance(node, list):
            for v in node[:600]:
                dig(v, found)

    def visit(node):
        if isinstance(node, dict):
            if "primaryTitle" in node or "primaryActions" in node:
                found = []
                dig(node.get("primaryActions") or node, found)
                title = text_of(node.get("primaryTitle")) or text_of(node.get("title"))
                for s in found:
                    if s not in seen:
                        seen.add(s)
                        out.append((title or s.rsplit("/", 1)[-1], "https://www.9now.com.au/" + s))
            for v in node.values():
                if isinstance(v, (dict, list)):
                    visit(v)
        elif isinstance(node, list):
            for v in node[:600]:
                visit(v)

    visit(data)
    for m in ep_rx.finditer(json.dumps(data)):  # slugs parked outside episode cards
        s = m.group(0).lower()
        if s not in seen:
            seen.add(s)
            out.append((s.rsplit("/", 1)[-1], "https://www.9now.com.au/" + s))
    log("  9Now: %d episodes" % len(out))
    return out
def _sbs_ld_episodes(main):
    """(title, mpx id) pairs off an ld+json TVSeries/TVSeason tree - the season/episode
    data SBS's React site streams with every show page."""
    out = []
    seasons = main.get("containsSeason") if isinstance(main, dict) else None
    branches = seasons if isinstance(seasons, list) and seasons else [main]
    for season in branches:
        if not isinstance(season, dict):
            continue
        for ep in (season.get("episode") or []):
            u = (ep.get("url") or ep.get("@id") or "") if isinstance(ep, dict) else ""
            m = re.search(r"/(\d{10,14})/?$", u)
            if m:
                out.append((str(ep.get("name") or m.group(1)).strip(), m.group(1)))
    return out


SBS_HEADERS = {"User-Agent": BROWSER_UA,
               "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
               "Accept-Language": "en-AU,en;q=0.9", "Sec-Fetch-Dest": "document",
               "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none",
               "Upgrade-Insecure-Requests": "1"}
# (no Accept-Encoding: urllib can't decompress brotli; and SBS's pages 404 a plain
# urllib read - they want the whole browser header set)


def sbs_episodes(kind, slug, log=lambda t: None):
    """(title, address) for an SBS show - addresses like www.sbs.com.au/ondemand/video/<id>,
    which yt-dlp reads directly. SBS retired their /api/v3 player API in 2026 and took the
    catalogue API with it, so the episodes now come off the show page's ld+json, which
    still carries the whole season tree with the same mpx ids; the old catalogue route
    stays as the fallback. (yt-dlp's SBS reader is waiting on an update for their player
    API, but the /video/<id> addresses it serves still extract as SBS.)"""
    out, seen = [], set()

    def add(title, vid):
        if re.match(r"^\d{10,14}$", vid) and vid not in seen:
            seen.add(vid)
            out.append((str(title or vid).strip(), "https://www.sbs.com.au/ondemand/video/" + vid))

    # 1. the show page's ld+json (today's live shape)
    try:
        req = urllib.request.Request("https://www.sbs.com.au/ondemand/%s/%s" % (kind, slug),
                                     headers=SBS_HEADERS)
        with open_site(req, timeout=30) as r:
            text = r.read().decode("utf-8", "replace")
        for block in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
                                text, re.S):
            try:
                main = json.loads(block).get("mainEntity", {})
            except (ValueError, AttributeError):
                continue
            for title, vid in _sbs_ld_episodes(main):
                add(title, vid)
    except Exception as e:
        log("  (couldn't read the SBS show page: %s)" % e)

    # 2. the catalogue API the listing used before SBS retired it (fallback). A show's
    # catch-up can sit under tv-series, news-series or tv-programs, and a 24-hour FAST
    # channel can share the slug with the real series (Insight does), so every matching
    # entity takes a turn - series shapes first - under its own base, then the others.
    if not out:
        try:
            search = _api_json("https://content-search.pr.sbsod.com/catalogue?%s" % urllib.parse.urlencode(
                {"q": slug.replace("-", " "), "limit": 30}),
                headers={"x-api-key": SBS_API_KEY, "accept-language": "en"}, timeout=20)
        except Exception as e:
            log("  (couldn't search SBS's catalogue: %s)" % e)
            search = None
        base_of = {"TV_SERIES": "tv-series", "SPORTS_SERIES": "tv-series", "NEWS_SERIES": "news-series",
                   "TV_PROGRAM": "tv-programs", "NEWS_PROGRAM": "tv-programs", "SPORTS_PROGRAM": "tv-programs"}
        hits, ids = [], set()
        for d in _walk(search or {}):
            if d.get("slug") == slug and d.get("id") and d.get("entityType") in base_of \
                    and d["id"] not in ids:
                ids.add(d["id"])
                hits.append((0 if str(d["entityType"]).endswith("SERIES") else 1,
                             d["id"], base_of[d["entityType"]]))
        if not hits:
            log("  (SBS's catalogue doesn't know %s)" % slug)
        hits.sort()
        for _, uuid, own in hits:
            for base in [own] + [b for b in ("tv-series", "news-series", "tv-programs") if b != own]:
                try:
                    data = _api_json("https://catalogue.pr.sbsod.com/%s/%s" % (base, uuid),
                                     headers={"x-api-key": SBS_API_KEY, "accept-language": "en"}, timeout=20)
                except Exception as e:
                    log("  (couldn't read SBS's show data: %s)" % e)
                    continue
                seasons = data.get("seasons") if isinstance(data, dict) else None
                if seasons:
                    for season in seasons:
                        for ep in (season.get("episodes") or []):
                            add(ep.get("title"), str(ep.get("mpxMediaID") or ""))
                else:  # programmes without seasons carry their latest episode as the preview
                    for d in _walk(data):
                        if d.get("mpxMediaID") and d.get("title"):
                            add(d["title"], str(d["mpxMediaID"]))
                if out:
                    break
            if out:
                break
    log("  SBS: %d episodes" % len(out))
    return out


def sbs_leaving(kind, slug, log=lambda t: None):
    """{mpxMediaID: when it leaves} for an SBS show's episodes, as the catalogue API
    states it (ISO text; the caller turns it into a date). The catalogue is the only
    place SBS publishes per-episode availability ends - the show page's ld+json that
    sbs_episodes reads doesn't carry them - so a watch check pays one search and one
    catalogue read here. A show's catch-up can sit under tv-series, news-series or
    tv-programs (and a FAST channel can share the slug), so every matching entity
    takes a turn - series shapes first - under its own base."""
    try:
        search = _api_json("https://content-search.pr.sbsod.com/catalogue?%s" % urllib.parse.urlencode(
            {"q": slug.replace("-", " "), "limit": 30}),
            headers={"x-api-key": SBS_API_KEY, "accept-language": "en"}, timeout=20)
    except Exception as e:
        log("  (couldn't search SBS's catalogue: %s)" % e)
        return {}
    base_of = {"TV_SERIES": "tv-series", "SPORTS_SERIES": "tv-series", "NEWS_SERIES": "news-series",
               "TV_PROGRAM": "tv-programs", "NEWS_PROGRAM": "tv-programs", "SPORTS_PROGRAM": "tv-programs"}
    hits, ids = [], set()
    for d in _walk(search or {}):
        if d.get("slug") == slug and d.get("id") and d.get("entityType") in base_of \
                and d["id"] not in ids:
            ids.add(d["id"])
            hits.append((0 if str(d["entityType"]).endswith("SERIES") else 1,
                         d["id"], base_of[d["entityType"]]))
    hits.sort()
    out = {}
    for _, uuid, own in hits:
        for base in [own] + [b for b in ("tv-series", "news-series", "tv-programs") if b != own]:
            try:
                data = _api_json("https://catalogue.pr.sbsod.com/%s/%s" % (base, uuid),
                                 headers={"x-api-key": SBS_API_KEY, "accept-language": "en"}, timeout=20)
            except Exception as e:
                log("  (couldn't read SBS's show data: %s)" % e)
                continue
            for d in _walk(data or {}):
                av = d.get("availability")
                end = av.get("end") if isinstance(av, dict) else None
                vid = str(d.get("mpxMediaID") or "")
                if end and re.match(r"^\d{10,14}$", vid) and vid not in out:
                    out[vid] = str(end)
            if out:
                break
    return out


def iview_show_episodes(slug, log=lambda t: None):
    """(title, address) for an iView show page - addresses like iview.abc.net.au/video/<id>.
    Reads the same page the browser gets; yt-dlp's own show-series reader has been tripping
    over ABC's markup changes."""
    try:
        text = fetch_text("https://iview.abc.net.au/show/" + slug, timeout=30)
    except Exception as e:
        log("  (couldn't read the iView show page: %s)" % e)
        return []
    text = text.replace("\\/", "/").replace('\\"', '"')
    ids = list(dict.fromkeys(re.findall(r"/video/([A-Za-z0-9][A-Za-z0-9_-]+)", text)))
    titles = {}
    # episode items read  "id":"<video id>","key":"item-...","title":"<show>","subtitle":"<episode>"
    for vid, title, sub in re.findall(
            r'"id":"([A-Za-z0-9_-]+)","key":"item-[^"]+","title":"([^"]{0,120})","subtitle":"([^"]{0,160})"', text):
        titles.setdefault(vid, sub.strip() or title.strip())
    for vid, title in re.findall(r'"id":"([A-Za-z0-9_-]+)","key":"item-[^"]+","title":"([^"]{1,120})"', text):
        titles.setdefault(vid, title)
    for title, vid in re.findall(r'"title"\s*:\s*"([^"]{1,120})"[^{}]{0,400}?/video/([A-Za-z0-9_-]+)', text):
        titles.setdefault(vid, title)
    log("  iView: %d episodes" % len(ids))
    return [(titles.get(vid) or vid, "https://iview.abc.net.au/video/" + vid) for vid in ids]
