#!/usr/bin/env python3
"""Royal Ripper (formerly the Rip Pack, and before that MediaRipper) - a Windows GUI for yt-dlp, successor to the Rip Pack.

Everything lives next to this file (or the built app):
    bin/            yt-dlp, ffmpeg, ffprobe, aria2c, N_m3u8DL-RE (fetched on demand)
    downloads/      default output folder
    settings.json   remembered options
    archive.txt     list of already-downloaded IDs (optional)
    bin/yt-dlp-plugins/   extractor plugins installed from the Plugins tab
    bin/engines/    your own custom yt-dlp builds, used for the sites you assign (engines.json)
"""
import glob
import html
import json
import atexit
import hashlib
import os
import platform
import queue
import re
import shlex
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import stat
import sys
import tarfile
import tempfile
import threading
import time
import http.client
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zipfile

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
except ImportError:  # lets the core logic be imported/tested without a display
    tk = None

APP_NAME = "Royal Ripper"
APP_ID = "RoyalRipper"  # the name without a space: exe/app file, scene tag, User-Agent
VERSION = "1.4.0"
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
OS_NAME = "Windows" if IS_WIN else "macOS" if IS_MAC else "Linux"
ARM = platform.machine().lower() in ("arm64", "aarch64", "armv8l")
EXE = ".exe" if IS_WIN else ""
NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW: no console flashing up on Windows


def _base_dir():
    if not getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(__file__))
    d = os.path.dirname(os.path.abspath(sys.executable))
    marker = ".app" + os.sep + "Contents" + os.sep + "MacOS"
    if IS_MAC and marker in d:  # inside RoyalRipper.app: use the folder the app sits in
        d = os.path.dirname(d[:d.index(marker) + 4])
    return d


BASE_DIR = _base_dir()
BIN_DIR = os.path.join(BASE_DIR, "bin")
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
ARCHIVE_FILE = os.path.join(BASE_DIR, "archive.txt")
LOG_DIR = os.path.join(BASE_DIR, "logs")  # one file per day, emails/tokens/usernames removed
# The standalone yt-dlp auto-loads <its folder>/yt-dlp-plugins/<package>/yt_dlp_plugins/...
PLUGIN_DIR = os.path.join(BIN_DIR, "yt-dlp-plugins")
# How a plugin that arrived with the app is labelled on the Plugins tab. Its source.json
# says "bundled": true, so the updater leaves it to the app updates instead of GitHub.
BUNDLED_PLUGIN_SOURCE = "Royal Ripper (built in)"
ENGINE_DIR = os.path.join(BIN_DIR, "engines")
ENGINES_FILE = os.path.join(BASE_DIR, "engines.json")
# Suggested site for a custom build, from a word in its file name.
ENGINE_HINTS = (("9now", "9now.com.au"), ("iview", "abc.net.au"), ("abc", "abc.net.au"),
                ("modified", "10.com.au"),  # the Rip Pack's yt-dlp-modified.exe was its 10 Play build
                ("7plus", "7plus.com.au"), ("10play", "10.com.au"), ("tenplay", "10.com.au"),
                ("sbs", "sbs.com.au"), ("tubi", "tubitv.com"))
FRAGMENTS = ["1", "4", "8", "16", "32"]
GITHUB_API = "https://api.github.com"
PLUGIN_CACHE = os.path.join(BASE_DIR, "plugins_cache.json")
PLUGIN_QUERIES = ("topic:yt-dlp-plugins", "topic:yt-dlp-plugin", "topic:ytdlp-plugin",
                  "yt-dlp plugin in:name", "ytdlp plugin in:name")
# The catalogue leaves out decryption tooling.
PLUGIN_SKIP = ("drm", "decrypt", "widevine", "playready", "cdm")
CACHE_MAX_AGE = 24 * 3600

_GH = "https://github.com/yt-dlp/"
if IS_WIN:
    YTDLP_URL = _GH + "yt-dlp/releases/latest/download/" + ("yt-dlp_arm64.exe" if ARM else "yt-dlp.exe")
    if ARM:  # gyan.dev publishes no arm64 builds
        FFMPEG_URLS = [_GH + "FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-winarm64-gpl.zip"]
        FFMPEG_BACKUP = []
        FFMPEG_SOURCES = (("GitHub", FFMPEG_URLS),)
    else:
        # The essentials build is less than half the download and has every codec the app
        # uses (stream copy, mov_text/srt subtitles, x264 encode, thumbnails). BtbN's full
        # build stays as the fallback for when gyan.dev can't be reached.
        FFMPEG_URLS = ["https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"]
        FFMPEG_BACKUP = [_GH + "FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"]
        FFMPEG_SOURCES = (("gyan.dev (essentials)", FFMPEG_URLS), ("GitHub (full build)", FFMPEG_BACKUP))
elif IS_MAC:
    YTDLP_URL = _GH + "yt-dlp/releases/latest/download/yt-dlp_macos"
    _MR = "https://ffmpeg.martin-riedl.de/redirect/latest/macos/%s/release/" % ("arm64" if ARM else "amd64")
    FFMPEG_URLS = [_MR + "ffmpeg.zip", _MR + "ffprobe.zip"]
    FFMPEG_BACKUP = []
    FFMPEG_SOURCES = (("ffmpeg.martin-riedl.de", FFMPEG_URLS),)
else:
    YTDLP_URL = _GH + "yt-dlp/releases/latest/download/" + ("yt-dlp_linux_aarch64" if ARM else "yt-dlp_linux")
    FFMPEG_URLS = [_GH + "FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-%s-gpl.tar.xz"
                   % ("linuxarm64" if ARM else "linux64")]
    FFMPEG_BACKUP = []
    FFMPEG_SOURCES = (("GitHub", FFMPEG_URLS),)
# yt-dlp's official nightly builds get site fixes days or weeks before a stable release (default).
USE_NIGHTLY = True


def ytdlp_url():
    if USE_NIGHTLY:
        return YTDLP_URL.replace("/yt-dlp/yt-dlp/releases/", "/yt-dlp/yt-dlp-nightly-builds/releases/")
    return YTDLP_URL
ARIA2_WIN_FALLBACK = ("https://github.com/aria2/aria2/releases/download/release-1.37.0/"
                      "aria2-1.37.0-win-64bit-build1.zip")
NM3U8_ASSET = ("win-arm64" if ARM else "win-x64") if IS_WIN else \
              ("osx-arm64" if ARM else "osx-x64") if IS_MAC else ("linux-arm64" if ARM else "linux-x64")
# How to get a tool that has no official download for this OS.
SYSTEM_INSTALL = {
    "aria2c": "brew install aria2" if IS_MAC else "sudo apt install aria2  (or your distro's package manager)",
    "ffmpeg": "brew install ffmpeg" if IS_MAC else "sudo apt install ffmpeg",
}

PROG_TAG = "MRPROG"
PROG_TEMPLATE = ("download:" + PROG_TAG + "|%(progress._percent_str)s|%(progress._speed_str)s"
                 "|%(progress._eta_str)s|%(info.resolution)s|%(info.title)s")

QUALITIES = ["Best", "2160p", "1440p", "1080p", "720p", "480p", "360p"]
CONTAINERS = ["mp4", "mkv", "webm"]
AUDIO_FORMATS = ["mp3", "m4a", "opus", "flac", "wav"]
BROWSERS = ["None", "firefox", "chrome", "chromium", "edge", "brave", "opera", "vivaldi"] + \
    (["safari"] if IS_MAC else [])

_SHOW = "%(series,playlist_title,uploader|Unknown)s"
PLEX = "Plex / Jellyfin  (TV Shows + Movies folders)"
TEMPLATES = {
    "Title": "%(title)s [%(id)s].%(ext)s",
    PLEX: "%(title)s [%(id)s].%(ext)s",  # downloaded like this, then moved into the Plex layout
    "Channel / Title": "%(uploader|Unknown)s/%(title)s [%(id)s].%(ext)s",
    "Playlist / 01 - Title": "%(playlist_title|Singles)s/%(playlist_index|00)02d - %(title)s.%(ext)s",
    "TV: Show / Season 01 / Show - S01E01 - Title": (
        _SHOW + "/Season %(season_number|01)02d/" + _SHOW +
        " - S%(season_number|01)02dE%(episode_number,playlist_index|00)02d - %(episode,title)s.%(ext)s"),
}

DEFAULTS = {
    "outdir": os.path.join(BASE_DIR, "downloads"),
    "mode": "Video", "quality": "1080p", "container": "mp4", "audio_fmt": "mp3",
    "template": "Title", "compat": True, "subs": True, "sidesubs": False, "meta": True, "thumb": False,
    "playlist": True, "archive": False, "cookies": "None", "signin_browser": "Auto (Firefox first)",
    "rate": "", "extra": "", "frags": "4",
    "aria2": False, "recipes": True, "syscerts": False, "nightly": True,
    "advanced": False, "autoupdate": True, "recipes_off": "",
    "ten_season": False,  # on 10, a pasted episode link queues its whole season (opt-in)
    "onlynew": True,  # queueing a show page queues only the episodes the history doesn't have
    "encode": False, "enc_codec": "H.264", "enc_quality": "Balanced", "enc_speed": "Fast",
    "enc_resize": "Keep", "enc_audio": "Copy", "enc_gpu": False, "enc_vendor": "",
    "dark": False, "notify": True, "sound": True, "min_free_gb": "5", "watch_daily": True,
    "autoretry": False, "weatherretry": True, "receipts": False, "decodeverify": False,
    "audiodesc": False,
    "allaudio": False,  # keep every audio track the site offers (main + described), not one
    "nfo": "Off", "thumbfile": True, "search_in": "All 5 channels", "cfg_ver": "2",
    "use_mkvmerge": True, "min_quality": "720p", "parallel": "1", "tools_autoupdate": True,
    "sched_on": False, "sched_rate": "2M", "sched_from": "07:00", "sched_to": "23:00",
    "app_updates": True, "skip_version": "",
    "beta_updates": False,  # also offer GitHub pre-releases when checking for a new app version
    "running_beta": False,  # this install came from a pre-release (set when it's installed, cleared on a stable)
    "proxies": "",  # per-site proxy table: "host proxy-url" per line, parsed by set_proxies()
    "nz_proxy": "",  # your NZ connection for TVNZ+ (you bring the VPN; one proxy for the whole chain)
}
AUTO_RETRY_WAIT = 10 * 60  # a failed download's one automatic second try (Settings > General)
WEATHER_STEADY = 20     # seconds between the two probes a calm streak needs (one poll can lie)
WEATHER_CAP = 10 * 60   # the auto-retry gate gives up waiting and tries anyway after this
WEATHER_SPIN_CAP = 180  # the mid-download gates' shorter cap (their own retries run 30s apart)
HISTORY_FILE = os.path.join(BASE_DIR, "history.jsonl")
WATCH_FILE = os.path.join(BASE_DIR, "watchlist.json")
LAST_WATCH_FILE = os.path.join(BASE_DIR, "bin", ".last-watch-check")
STREAMLINK_DIR = os.path.join(BIN_DIR, "streamlink")
LAST_UPDATE_FILE = os.path.join(BASE_DIR, "bin", ".last-ytdlp-update")
AUTO_UPDATE_EVERY = 24 * 3600


# ----------------------------------------------------------------- core logic

def tool_path(name):
    """Prefer the copy in bin/, fall back to the system PATH (brew/apt installs). None if missing."""
    local = os.path.join(BIN_DIR, name + EXE)
    if name == "SubtitleEdit":  # bin\SubEdit, the same place the Rip Pack kept it
        found = glob.glob(os.path.join(BIN_DIR, "SubEdit", "SubtitleEdit" + EXE)) + \
            glob.glob(os.path.join(BIN_DIR, "SubEdit", "**", "SubtitleEdit" + EXE), recursive=True)
        found = [f for f in found if not os.path.basename(f).startswith(".")]
        return found[0] if found else None
    if name == "streamlink" and IS_WIN:  # the portable build keeps its own Python beside it
        found = glob.glob(os.path.join(STREAMLINK_DIR, "*", "bin", "streamlink.exe")) + \
            glob.glob(os.path.join(STREAMLINK_DIR, "bin", "streamlink.exe"))
        if found:
            return found[0]
    return local if os.path.isfile(local) else shutil.which(name)


def make_executable(path):
    if not IS_WIN and os.path.isfile(path):
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def open_path(path):
    """Open a folder or file in the system's file manager / default app. False if that failed."""
    try:
        if IS_WIN:
            os.startfile(path)
        else:
            subprocess.Popen(["open" if IS_MAC else "xdg-open", path],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def open_url(url):
    """Open a web address in the default browser.

    Windows' shell "open with" flow only shows a flash of a chooser and opens nothing when
    the default-browser registration is half broken (or is tied to a browser that has since
    been uninstalled), so this reads the registered browser directly and starts it itself,
    like the browser vendors' own updaters do. Falls back to Firefox, then to the shell.
    """
    if IS_WIN:
        try:
            import winreg
        except ImportError:
            winreg = None
        if winreg:
            for scheme in ("https", "http"):
                cmd = ""
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                        r"Software\Microsoft\Windows\Shell\Associations"
                                        r"\UrlAssociations\%s\UserChoice" % scheme) as k:
                        progid = winreg.QueryValueEx(k, "ProgId")[0]
                    cmd = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT,
                                            progid + r"\shell\open\command") or ""
                except OSError:
                    continue
                if cmd:
                    if "%1" in cmd:
                        cmd = cmd.replace('"%1"', '"%s"' % url).replace("%1", url)
                    else:
                        cmd = cmd.rstrip() + ' "%s"' % url
                    try:
                        subprocess.Popen(cmd, creationflags=NO_WINDOW,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        return True
                    except OSError:
                        break
        ff = firefox_exe()
        if ff:
            try:
                subprocess.Popen([ff, url], creationflags=NO_WINDOW,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except OSError:
                pass
    try:
        return webbrowser.open(url)
    except Exception:
        return False


def split_extra(text):
    """Split a free-text argument string, keeping Windows backslashes intact."""
    out = []
    for tok in shlex.split(text, posix=False):
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "\"'":
            tok = tok[1:-1]
        out.append(tok)
    return out


def seven_title_args(url):
    """7plus titles many episodes "Season 2 Episode 5" - not the "S2 E5" shape
    yt-dlp reads season/episode numbers from, so those downloads landed in
    folders as S01E00. This --parse-metadata reads the numbers straight out of
    the title; it runs pre-process, so the printed file name, the download and
    the saved details all get them. [] for every other site."""
    if host_matches(url_host(url), "7plus.com.au"):
        return ["--parse-metadata",
                r"title:(?i)\s*Season\s*(?P<season_number>\d+)\s*,?\s*Episode\s*"
                r"(?P<episode_number>\d+)(?:\s*[-:]\s*(?P<episode>.+))?\s*$"]
    return []


def build_args(ytdlp, url, o, login=None):
    """Build the full yt-dlp command line for one URL from an options dict.

    login is an optional (username, password) pair for sites that need an account.
    """
    a = [ytdlp, "--newline", "--no-colors", "--encoding", "utf-8", "--ignore-config",
         "--progress-template", PROG_TEMPLATE,
         "-P", o["outdir"], "-o", TEMPLATES.get(o["template"], TEMPLATES["Title"]),
         "--windows-filenames", "-N", o.get("frags") if o.get("frags") in FRAGMENTS else "4",
         "--yes-playlist" if o["playlist"] else "--no-playlist"]
    if os.path.isfile(os.path.join(BIN_DIR, "ffmpeg" + EXE)):
        a += ["--ffmpeg-location", BIN_DIR]
    a += aria2_args(o) + tls_args() + plugin_args(ytdlp)
    p = proxy_for(url)
    if p:
        a += ["--proxy", p]

    if o["mode"] == "Audio":
        a += ["-f", "ba/b", "-x", "--audio-format", o["audio_fmt"], "--audio-quality", "0"]
    else:
        sort = []
        if o["quality"] != "Best":
            sort.append("res:" + o["quality"].rstrip("p"))
        if o["compat"]:  # prefer streams that play everywhere; never forces a re-encode
            sort += ["vcodec:h264", "acodec:aac"]
        a += ["-f", "bv*+ba/b", "--merge-output-format", o["container"]]
        if sort:
            a += ["-S", ",".join(sort)]
        if o["subs"]:
            # Every subtitle track the site offers: SBS labels its tracks inconsistently and
            # TVNZ+ carries te reo Maori captions, so taking English only drops real tracks.
            # (live_chat is YouTube's chatter, not a subtitle.)
            # Convert to SRT first (embeds far more reliably than raw WebVTT); WebM can only hold
            # WebVTT, so use that there. Because --write-subs is given, the files are also kept.
            conv = "vtt" if o["container"] == "webm" else "srt"
            a += ["--write-subs", "--sub-langs", "all,-live_chat", "--convert-subs", conv,
                  "--embed-subs"]

    if o["meta"]:
        a += ["--embed-metadata"]
    if o["thumb"] and thumb_supported(o):
        a += ["--embed-thumbnail"]
    if o.get("thumbfile"):
        a += ["--write-thumbnail", "--convert-thumbnails", "jpg", "--no-write-playlist-metafiles"]
    if o["archive"]:
        a += ["--download-archive", ARCHIVE_FILE]
    if o["cookies"] != "None":
        a += ["--cookies-from-browser", o["cookies"]]
    if o["rate"].strip():
        a += ["-r", o["rate"].strip()]
    if o["extra"].strip():
        a += split_extra(o["extra"])
    if o.get("items"):
        a += ["--playlist-items", str(o["items"])]
    if o.get("match"):
        a += ["--match-filters", "title~='(?i)%s'" % re.escape(o["match"]).replace("'", "\\'")]
    if login and login[0]:
        a += login_args(login[0], login[1])
    a += seven_title_args(url)
    return a + ["--", url]


AUDIO_WORK = ".tasrip-audio-tmp"  # kept from the the Rip Pack days so unfinished downloads still resume
# What each finished download reports back (its final path, and the details Plex naming needs).
SAVED_FIELDS = ("%(.{filepath,id,title,series,season_number,episode_number,episode,release_year,"
                "release_date,upload_date,playlist_title,uploader,channel,description,duration,extractor_key,"
                "webpage_url,genres,categories,age_limit,timestamp})j")
PARTIAL_EXTS = (".part", ".ytdl", ".temp", ".frag")


def move_finished(src, dest, log):
    """Move completed files from an audio job's working folder into the save folder.

    Partial downloads stay behind so a retry can resume them. Returns the number moved.
    """
    moved = 0
    for folder, _, files in os.walk(src):
        for f in files:
            if f.lower().endswith(PARTIAL_EXTS) or ".part-" in f.lower():
                continue
            rel = os.path.relpath(os.path.join(folder, f), src)
            target = os.path.join(dest, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            try:
                os.replace(os.path.join(folder, f), target)
                moved += 1
            except OSError as e:
                log("Couldn't move %s into the save folder: %s" % (rel, e))
    for folder, _, _ in sorted(os.walk(src), key=lambda w: -len(w[0])):  # tidy empty folders
        try:
            os.rmdir(folder)
        except OSError:
            pass
    return moved


_ENGINES_CACHE: dict = {"key": None, "val": {}}


def load_engines():
    """{site domain: exe file name in bin/engines} - cached by (file, mtime); the file
    is tiny but was re-read on every queue item and checkup."""
    try:
        key = (ENGINES_FILE, os.path.getmtime(ENGINES_FILE))
    except OSError:
        key = (ENGINES_FILE, None)
    if _ENGINES_CACHE["key"] == key:
        return dict(_ENGINES_CACHE["val"])
    out = {}
    try:
        with open(ENGINES_FILE, encoding="utf-8") as f:
            d = json.load(f)
        out = {str(k).lower(): str(v) for k, v in d.items()} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        out = {}
    _ENGINES_CACHE["key"] = key
    _ENGINES_CACHE["val"] = out
    return dict(out)


def save_engines(engines):
    with open(ENGINES_FILE, "w", encoding="utf-8") as f:
        json.dump(engines, f, indent=2, sort_keys=True)
    _ENGINES_CACHE["key"] = None  # next load re-reads what was written


# Sites that changed address: old name -> current name. 10 Play became 10 (10.com.au) in mid-2025.
SITE_ALIASES = {"10play.com.au": "10.com.au"}


def canonical_site(name):
    name = (name or "").lower()
    for old, new in SITE_ALIASES.items():
        if name == old or name.endswith("." + old):
            return name[:-len(old)] + new
    return name


def host_matches(host, site):
    host, site = canonical_site(host), canonical_site(site)
    return host == site or host.endswith("." + site)


def url_host(url):
    try:
        return (urllib.parse.urlsplit(url.strip()).hostname or "").lower()
    except ValueError:
        return ""


# -------------------------------------------------------------- per-site proxies
# Settings > 'Per-site proxies ...' holds lines like:
#     sbs.com.au socks5://127.0.0.1:1080
#     abc.net.au = http://192.168.1.20:8080
# Every request to a matching site - yt-dlp, N_m3u8DL-RE and the app's own HTTP -
# goes through that proxy. Longest host suffix wins. Built for geo-locked sites.
# TVNZ+ instead gets its own one-line "NZ connection" in the same dialog: you bring
# the VPN (Royal Ripper never starts one) and the whole TVNZ+ chain rides it.
PROXY_SCHEMES = ("http://", "https://", "socks4://", "socks5://", "socks5h://")

_PROXY_MAP = {}


def set_proxies(text):
    """Replace the proxy table from Settings text. -> (entries kept, problem lines)."""
    m, problems = {}, []
    for n, line in enumerate((text or "").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        hit = re.match(r"^(\S+?)(?:\s*=\s*|\s+)(\S+)$", line)
        if not hit:
            problems.append("line %d: use 'host proxy-url', e.g. sbs.com.au http://127.0.0.1:8080" % n)
            continue
        host, proxy = hit.group(1).lower(), hit.group(2)
        if "://" in host or "." not in host or "@" in host:
            problems.append("line %d: '%s' isn't a site host" % (n, host))
            continue
        if not proxy.lower().startswith(PROXY_SCHEMES):
            problems.append("line %d: the proxy needs a scheme (http:// or socks5://)" % n)
            continue
        m[host] = proxy
    _PROXY_MAP.clear()
    _PROXY_MAP.update(m)
    return len(m), problems


def proxy_for(url):
    """The proxy to use for this URL's site, or None. Longest host suffix wins.
    Your NZ connection (one proxy for the whole TVNZ+ chain) wins over the table."""
    nz = nz_proxy_for(url)
    if nz:
        return nz
    host = url_host(url)
    if not host or not _PROXY_MAP:
        return None
    best = None
    for site in _PROXY_MAP:
        if host_matches(host, site) and (best is None or len(site) > len(best)):
            best = site
    return _PROXY_MAP.get(best)


_OPENERS = {}  # proxy URL -> OpenerDirector; built once (building per call was a
               # small tax the segment loop paid hundreds of times per episode)


def open_site(req, timeout, *a, **kw):
    """urlopen that honours the per-site proxy table; no entry means urlopen as before."""
    url = req.full_url if isinstance(req, urllib.request.Request) else req
    p = proxy_for(url)
    if not p:
        return urllib.request.urlopen(req, timeout=timeout, *a, **kw)
    opener = _OPENERS.get(p)
    if opener is None:
        opener = _OPENERS[p] = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": p, "https": p}))
    return opener.open(req, timeout=timeout, *a, **kw)


def engine_file_ok(path):
    """True if path looks like a real program, not a macOS "._" stub, an empty file or a
    half-deleted antivirus leftover (those make Windows say "not compatible"/"16-bit")."""
    name = os.path.basename(path)
    if name.startswith((".", "_")) or not os.path.isfile(path):
        return False
    try:
        if os.path.getsize(path) < 1024 * 1024:  # real yt-dlp builds are 15 MB+
            return False
        if path.lower().endswith(".exe"):
            with open(path, "rb") as f:
                return f.read(2) == b"MZ"
        return True
    except OSError:
        return False


BAD_ENGINES = set()  # engines that wouldn't start this session


def engine_for(url, engines=None):
    """(site, exe path) of the custom yt-dlp build assigned to this URL's site, or None."""
    host = url_host(url)
    engines = load_engines() if engines is None else engines
    for site in sorted(engines, key=len, reverse=True):  # most specific site wins
        if host_matches(host, site):
            path = os.path.join(ENGINE_DIR, os.path.basename(engines[site]))
            if not IS_WIN and path.lower().endswith(".exe"):
                continue  # a Windows build can't run here; standard yt-dlp handles the site
            if engine_file_ok(path) and path not in BAD_ENGINES:
                return site, path
    return None


def suggest_site(exe_name):
    low = exe_name.lower()
    for word, site in ENGINE_HINTS:
        if word in low:
            return site
    return ""


def aria2_args(o):
    """Hand stream fragments to aria2c, as the old Rip Pack did.

    Only builds of yt-dlp from 2025 and earlier still do this (e.g. the custom site engines);
    current yt-dlp quietly keeps using its own fragment downloader, so it's always safe to pass.
    """
    path = tool_path("aria2c") if o.get("aria2") else None
    return ["--downloader", "m3u8:" + path, "--downloader", "dash:" + path] if path else []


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
LANG3 = {"en": "eng", "fr": "fre", "de": "ger", "es": "spa", "it": "ita", "ja": "jpn", "ko": "kor",
         "zh": "chi", "ar": "ara", "hi": "hin", "vi": "vie", "el": "gre", "pt": "por", "ru": "rus",
         "nl": "dut", "tr": "tur", "th": "tha", "id": "ind", "pl": "pol", "sv": "swe", "da": "dan",
         "no": "nor", "fi": "fin", "he": "heb", "fa": "per", "tl": "tgl", "pa": "pan", "ta": "tam"}
LANG2 = {three: two for two, three in LANG3.items()}  # eng -> en, for ".en.srt" sidecar names
LANG_NAMES = {"en": "English", "fr": "French", "de": "German", "es": "Spanish", "it": "Italian",
              "ja": "Japanese", "ko": "Korean", "zh": "Chinese", "ar": "Arabic", "hi": "Hindi",
              "vi": "Vietnamese", "el": "Greek", "pt": "Portuguese", "ru": "Russian"}
MEDIA_EXTS = (".mkv", ".mp4", ".ts", ".webm", ".m4v", ".m4a", ".aac", ".mka", ".mp3", ".opus")
AUDIO_EXTS = (".m4a", ".aac", ".mka", ".mp3", ".opus")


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


def auth_args(o, login):
    a = []
    if o.get("cookies", "None") != "None":
        a += ["--cookies-from-browser", o["cookies"]]
    if login and login[0]:
        a += login_args(login[0], login[1])
    return a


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


def swapped_urls(manifest, recipe):
    """The higher-quality stream addresses a recipe knows how to ask for (may be empty)."""
    out = []
    for old, new in recipe.get("swaps", []):
        if manifest and old in manifest and new not in manifest:
            out.append(manifest.replace(old, new))
    return out


def manifests_of(info):
    """Every stream-list address yt-dlp found, best first (manifest_of's pick leads)."""
    first = manifest_of(info)
    out = [first] if first else []
    for f in info.get("formats") or []:
        mu = f.get("manifest_url")
        if mu and mu not in out:
            out.append(mu)
    return out


def swap_candidates(info, recipe):
    """The higher-quality addresses to try, from every stream list (iView's 720.m3u8 -> 1080.m3u8 etc.)."""
    out = []
    for mu in manifests_of(info):
        for u in swapped_urls(mu, recipe):
            if u not in out:
                out.append(u)
    return out


def seven_stream_state(info):
    """'signed' if 7plus handed out its signed-in stream (member markers in the address),
    'anonymous' if it says so, None if it can't be told."""
    text = " ".join(str(f.get("manifest_url") or f.get("url") or "") for f in info.get("formats") or [])
    if re.search(r"[?&]mstatus=true\b", text, re.I) or re.search(r"[?&]ppId=[^&\s]{6,}", text):
        return "signed"
    if re.search(r"[?&]mstatus=false\b", text, re.I):
        return "anonymous"
    return None


def manifest_of(info):
    """The stream manifest address yt-dlp found (what the pack pulled out with jq).

    Some sites (7plus) offer several stream lists for one episode, and the first isn't always
    the best one - so pick the list whose best picture is the biggest (HLS preferred)."""
    fmts = info.get("formats") or []
    best = {}
    for f in fmts:
        mu = f.get("manifest_url")
        if mu:
            score = (1 if "m3u8" in (f.get("protocol") or "") else 0, f.get("height") or 0, f.get("tbr") or 0)
            best[mu] = max(best.get(mu, (0, 0, 0)), score)
    if best:
        return max(best, key=lambda mu: best[mu])
    for f in fmts + [info]:  # a single-quality stream has no master manifest, just its own address
        if "m3u8" in (f.get("protocol") or "") and f.get("url"):
            return f["url"]
    return None


def stream_heights(info):
    """The picture sizes on offer, best first - e.g. [1080, 720, 405]."""
    return sorted({int(f["height"]) for f in info.get("formats") or [] if str(f.get("height") or "").isdigit()
                   and f.get("vcodec") != "none"}, reverse=True)


def video_height(path):
    probe = tool_path("ffprobe")
    if not probe:
        return 0
    try:
        out = subprocess.run([probe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=height",
                              "-of", "csv=p=0", path], capture_output=True, text=True, timeout=60,
                             creationflags=NO_WINDOW).stdout.strip()
        return int(out.split()[0]) if out else 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def safe_name(text):
    return re.sub(r"[^\w.-]+", "_", str(text))[:80] or "item"


def with_outdir(path, outdir):
    """Bare file names get the output folder prepended. The NZ resolvers return just a
    file name ("Show S01E01 [mac_x].mp4") while yt-dlp's --print filename prints a full
    path - and the worker calls os.makedirs(os.path.dirname(final)), which raises
    [WinError 3] 'The system cannot find the path specified: '' on an empty dirname."""
    return path if os.path.dirname(path) else os.path.join(outdir, path)


def nice_name(text, limit=120):
    """A readable file name: keeps spaces and punctuation, drops only what Windows refuses.
    An ASCII ':' is illegal in a Windows name, but instead of spacing it away the title's
    "Episode 5: Name" shape keeps a colon via the full-width one, which Windows allows
    (7plus writes its titles that way too)."""
    t = str(text).replace(":", "\uff1a")
    t = re.sub(r'[<>"\\/|?*\x00-\x1f]+', " ", t).replace("\u2019", "'")
    t = re.sub(r"\s+", " ", t).strip().rstrip(". ")[:limit].rstrip(". ")
    return "_" + t if re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?", t) else t


def sub_info(path):
    """(language code, is_forced) from a subtitle file name like subs.en-forced.srt / video.en.srt."""
    name = os.path.basename(path)[:-4]
    lang = name.split(".", 1)[1] if "." in name else "und"
    forced = "forced" in lang.lower() or lang.lower().endswith("_fe")
    base = re.split(r"[-_.]", lang)[0].lower() or "und"
    return base, forced


def pick_subs(files):
    """Subtitle files to mux: forced first, then English, then the rest; one per language/kind."""
    srts = [f for f in files if f.lower().endswith(".srt")]
    preferred = [f for f in srts if os.path.basename(f).startswith("subs.")]
    if preferred:  # yt-dlp's subtitles win over any that N_m3u8DL-RE also saved
        srts = preferred
    seen, out = set(), []
    for f in sorted(srts, key=lambda f: (not sub_info(f)[1], sub_info(f)[0] != "en", f)):
        if not srt_cues(f):  # a blank track would mux as an empty subtitle stream
            continue
        key = sub_info(f)
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


def _replace_when_free(src, dest, tries=8, wait=1):
    """os.replace that waits out the antivirus briefly holding a just-written file open."""
    for n in range(tries):
        try:
            os.replace(src, dest)
            return
        except OSError:
            if n == tries - 1:
                raise
            time.sleep(wait)


# One automatic retry is worth it for failures that usually clear themselves: a file the
# antivirus held for a moment, a network hiccup, SBS refusing a stale cookie session.
FILELOCK_TEXT = re.compile(r"being used by another process|winerror 32|permission denied|"
                           r"error opening file|unable to rename|failed to rename", re.I)
NET_RETRY_TEXT = re.compile(r"timed out|timeout|connection reset|connection refused|"
                            r"unable to download webpage|temporary failure|getaddrinfo failed|"
                            r"http error 5\d\d|remote end closed|no connection could be made|"
                            r"winerror 10054|winerror 10060|network is down|"
                            r"ssl:|eof occurred in violation of protocol|unexpected eof", re.I)
SBS_REGISTERED_TEXT = re.compile(r"only available for registered users", re.I)


def filelock_hit(lines):
    """True if any collected output line reports the transient file-lock error. Catches
    yt-dlp's wording (WinError 32) and N_m3u8DL-RE's .NET wording ("The process cannot
    access the file because it is being used by another process") - a .NET crash line
    never says WinError 32, which is why the protected-stream retry used to miss it."""
    return any(FILELOCK_TEXT.search(l) for l in (lines or []))


def keeps_item_line(text):
    """Which captured output lines the error/retry matchers get to see (App.log filters
    the firehose down to these). 'exception' catches N_m3u8DL-RE's crash text, which
    starts with a bare "Unhandled exception:" - none of the older prefixes."""
    return text.startswith(("ERROR", "WARNING", "Couldn't", "ffmpeg ")) \
        or "failed" in text.lower() or "exception" in text.lower()


def verify_media(files, log=lambda t: None):
    """ffprobe the finished files: a download that silently truncated still muxes but stops
    part-way through playback. -> the media files that don't look complete ([] = all good)."""
    ffprobe = tool_path("ffprobe")
    if not ffprobe:
        return []
    bad = []
    for f in files:
        if not f or os.path.splitext(f)[1].lower() not in MEDIA_EXTS:
            continue
        ok = False
        try:
            r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                                "-of", "json", f], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=120)
            d = (json.loads(r.stdout or "{}").get("format") or {}).get("duration")
            ok = r.returncode == 0 and d and float(d) > 0
        except Exception:
            ok = False
        if not ok:
            log("%s doesn't look complete (no readable duration)." % os.path.basename(f))
            bad.append(f)
    return bad


def _audio_langs(path):
    """The language tag of each audio stream in a media file, in stream order - ''
    where the container doesn't say. The mux keeps each audio track's own language
    with these (the all-audio preference can carry community-language tracks, so
    "everything is English" stopped being true); '' falls back to English there."""
    ffprobe = tool_path("ffprobe")
    if not ffprobe or not os.path.isfile(path):
        return []
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-show_streams", "-of", "json", path],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=120, creationflags=NO_WINDOW)
        streams = (json.loads(r.stdout or "{}").get("streams") or [])
    except Exception:
        return []
    out = []
    for s in streams:
        if s.get("codec_type") != "audio":
            continue
        lang = (s.get("tags") or {}).get("language") or ""
        out.append("" if lang.lower() == "und" else lang)
    return out


def mux_pack(ffmpeg, media, subs, out, meta):
    """Mux like the Rip Pack: video + audio (each track keeping its own language,
    English where the source doesn't say), subtitles tagged and titled, forced
    subtitles flagged forced, none switched on by default. Streams are copied, never re-encoded.
    media[0] is the main file; any further media files are extra audio tracks."""
    mp4 = out.lower().endswith(".mp4")
    tmp = out[:-4] + ".mrtmp" + out[-4:]
    a = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
    for f in list(media) + list(subs):
        a += ["-i", f]
    a += ["-map", "0:v?", "-map", "0:a?"]
    for i in range(1, len(media)):
        a += ["-map", "%d:a?" % i]
    for i in range(len(subs)):
        a += ["-map", "%d:0" % (len(media) + i)]
    a += ["-c", "copy", "-c:s", "mov_text" if mp4 else "srt"]
    alangs = []
    for f in list(media):
        alangs += _audio_langs(f)
    if alangs:  # each audio stream keeps its own language; untagged ones stay English
        for i, lang in enumerate(alangs):
            a += ["-metadata:s:a:%d" % i, "language=" + (lang or "eng")]
    else:       # nothing could be probed - keep the old everything-English stamp
        a += ["-metadata:s:a", "language=eng"]
    for i, f in enumerate(subs):
        base, forced = sub_info(f)
        name = LANG_NAMES.get(base, base.upper())
        a += ["-metadata:s:s:%d" % i, "language=" + LANG3.get(base, base if len(base) == 3 else "und"),
              "-metadata:s:s:%d" % i, "title=" + ("Forced " if forced else "") + name,
              "-disposition:s:%d" % i, "forced" if forced else "0"]
    for k, v in (meta or {}).items():
        if v not in (None, ""):
            a += ["-metadata", "%s=%s" % (k, v)]
    if mp4:
        a += ["-movflags", "+faststart"]
    a.append(tmp)
    p = subprocess.run(a, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=NO_WINDOW)
    if p.returncode != 0 or not os.path.isfile(tmp):
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError("ffmpeg couldn't mux the file: " + (p.stderr.strip().splitlines() or ["?"])[-1])
    _replace_when_free(tmp, out)


def run_capture(args, log, set_proc):
    """Run a command; stream its stderr to the log and return (exit code, stdout text)."""
    p = popen(args, stderr=subprocess.PIPE)
    set_proc(p)

    def pump():
        for line in p.stderr:
            line = line.rstrip()
            if line and not line.startswith("[debug]"):
                log(line)
    t = threading.Thread(target=pump, daemon=True)
    t.start()
    out = p.stdout.read()
    code = p.wait()
    t.join(5)
    return code, out


_ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")


def run_nm3u8(args, on_text, on_pct, set_proc, on_tracks=None):
    """Run N_m3u8DL-RE. It crashes when its output goes to a pipe (a bug in its progress
    display), so it gets a real terminal: a pseudo-terminal on macOS/Linux, its own minimised
    console window on Windows. Returns the exit code."""
    if IS_WIN:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 7  # SW_SHOWMINNOACTIVE: minimised, doesn't steal focus
        p = subprocess.Popen(args, creationflags=0x00000010, startupinfo=si)  # CREATE_NEW_CONSOLE
        set_proc(p)
        on_text("N_m3u8DL-RE is running in its own (minimised) window ...")
        return p.wait()
    import pty
    import select
    master, slave = pty.openpty()
    try:
        import fcntl
        import struct
        import termios
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 160, 0, 0))
    except Exception:
        pass
    env = dict(os.environ, TERM=os.environ.get("TERM") or "xterm-256color")
    p = subprocess.Popen(args, stdin=slave, stdout=slave, stderr=slave, env=env,
                         start_new_session=True, close_fds=True)
    os.close(slave)
    set_proc(p)
    pending, last, seen = "", None, {}
    try:
        while True:
            r, _, _ = select.select([master], [], [], 0.5)
            if r:
                try:
                    chunk = os.read(master, 65536)
                except OSError:  # the program closed its terminal
                    break
                if not chunk:
                    break
                text = _ANSI.sub("", chunk.decode("utf-8", "replace"))
                tracks = nm_tracks(text)
                if tracks:
                    vid = next((t for t in tracks if t[0] == "Vid"), None)
                    if vid:
                        on_pct(vid[3])
                    if on_tracks:
                        for t in tracks:
                            seen[t[0]] = t
                        on_tracks(list(seen.values()))
                else:
                    for m in re.findall(r"(\d{1,3}\.\d+)%", text):
                        on_pct(float(m))
                pending += text
                *lines, pending = re.split(r"[\r\n]+", pending)
                for line in lines:
                    line = line.strip()
                    if re.search(r"\b(INFO|WARN|ERROR)\s*:", line) and line != last:
                        last = line
                        on_text(line)
            elif p.poll() is not None:
                break
    finally:
        os.close(master)
    return p.wait()


# N_m3u8DL-RE in redirected mode glues whole log entries and progress-bar redraws
# together with hardly any newlines between them - one captured "line" can carry
# screens of text. The timestamp every log entry starts with is the reliable seam.
NM_LOG_ENTRY = re.compile(r"(?=\d{2}:\d{2}:\d{2}\.\d{3} (?:INFO|WARN|ERROR) :)")
# no leading \b: the bar label glues straight onto the previous word ("Type: cencVid 1280x720")
NM_PROGRESS_BAR = re.compile(r"(?:Vid|Aud) .{0,150}?-{3,}\s*\d+/\d+")


def split_nm3u8_log(line):
    """Split a captured N_m3u8DL-RE chunk back into single log entries, dropping the
    progress-bar redraws (they only matter for the live percentage, which on_pct already
    reports). A redraw carrying the unhandled-exception text is kept: N_m3u8DL-RE writes
    its crash reason mid-bar with no newline, and it is the only trace of why it died."""
    parts = NM_LOG_ENTRY.split(line)
    out = []
    for i, part in enumerate(parts):
        part = part.strip()
        if not part:
            continue
        if not i:   # before the first timestamp: bar leftovers, or the crash text
            if "exception" in part.lower():
                out.append(part)
            continue
        if "exception" not in part.lower():
            m = NM_PROGRESS_BAR.search(part)
            if m:
                part = part[:m.start()].strip()
        if part:
            out.append(part)
    return out


# One redraw of N_m3u8DL-RE's redirected progress bar. The shapes the tool
# prints (all captured verbatim from real runs):
#     Vid 1920x1080 | 4000 Kbps | Main ------------ 1/456 0.22% -0.00Bps00:02:52
#     Vid 1280x720 | 2992 Kbps | Main ------------ 12/376 3.19% 7.92MB/270.76MB1.31MBps00:02:55
#     Aud 128 Kbps | en | 2CH | Main   ------------ 0/100 0.00% -    -    --:--:--
# One redraw per track glued straight onto the next with no newline between them,
# the audio/subtitle bars sit at 0.00% until their turn (so a naive "every N.N%"
# scan reports 0.00 forever), and each track glues onto the previous track's eta
# ("...52Aud"), so the label must not demand a word boundary before it - only
# that it is not mid-word ("Sub" inside "Subtitle", "Vid" inside "cencVid").
NM_TRACK_BAR = re.compile(
    r"(?<![A-Za-z])(Vid|Aud|Sub)\b.{0,200}?(\d+)/(\d+)\s+(\d+(?:\.\d+)?)%"
    r"(?:\s+(?P<size>-?[\d.]+[KMG]?B/-?[\d.]+[KMG]?B))?"   # 7.92MB/270.76MB
    r"(?:\s*(?P<speed>-?[\d.]+[KMG]?B)ps)?"                # 1.31MBps / -0.00Bps
    r"(?:\s*(?P<eta>\d{2}:\d{2}:\d{2}))?")                 # glued: ...Bps00:02:52


def nm_tracks(text):
    """Latest progress bar per track from a captured N_m3u8DL-RE chunk.

    -> [(kind, done, total, pct, speed, eta)] with one entry per track kind
    seen in the chunk (the newest redraw of each wins), speed/eta possibly ''
    (early redraws print '-' for both). pct is the tool's own printed number -
    authoritative for both the video bar (done/total are segments) and the
    audio bar (whose total is a 0-100 scale)."""
    latest = {}
    for m in NM_TRACK_BAR.finditer(text):
        latest[m.group(1)] = m
    out = []
    for kind, m in latest.items():
        # N_m3u8DL-RE prints its just-started speed as -0.00Bps; lose the sign
        speed = "%s/s" % m.group("speed").lstrip("-") if m.group("speed") else ""
        out.append((kind, int(m.group(2)), int(m.group(3)), float(m.group(4)),
                    speed, m.group("eta") or ""))
    return out


def nm_row_text(tracks):
    """Queue-row values for the newest N_m3u8DL-RE track bars.

    The tool downloads the streams one after another (video first), each bar
    staying on screen at its finished state afterwards. The active track drives
    the row: video, then audio, then subtitles, then the binary merge.
    -> (status, pct, speed, eta) or None when nothing in this set changes what
    the row should say."""
    vid = next((t for t in tracks if t[0] == "Vid"), None)
    aud = next((t for t in tracks if t[0] == "Aud"), None)
    sub = next((t for t in tracks if t[0] == "Sub"), None)

    def done(t):
        return not t or not t[2] or t[1] >= t[2]

    if vid and vid[2] and vid[1] < vid[2]:
        return ("Downloading video %d/%d" % (vid[1], vid[2]),
                vid[3], vid[4], vid[5])
    if aud and aud[2] and aud[1] < aud[2] and done(vid):
        return ("Downloading audio %d/%d" % (aud[1], aud[2]),
                aud[3], aud[4], aud[5])
    if sub and sub[2] and sub[1] < sub[2] and done(vid) and done(aud):
        return ("Downloading subtitles %d/%d" % (sub[1], sub[2]),
                sub[3], sub[4], sub[5])
    if vid and vid[2] and done(vid) and done(aud) and done(sub):
        return "Merging segments", 100.0, "", ""
    return None


# ------------------------------------------------- 1.3.2: steady speed and ETA
# Both download tools recompute their speed and ETA from the last instant on
# every redraw, so the row's numbers jump around. A short rolling average tames
# them without hiding a real change for long.

_SPEED_FACTORS = (("T", 1024 ** 4), ("G", 1024 ** 3), ("M", 1024 ** 2), ("K", 1024))


def _speed_value(text):
    """A speed string like '5.20MiB/s' or '1.31MB/s' as bytes per second, or None."""
    m = re.search(r"([\d.]+)\s*([KMGT])i?B/s\b", text or "")
    if not m:
        return None
    return float(m.group(1)) * dict(_SPEED_FACTORS)[m.group(2)]


def _eta_value(text):
    """An ETA string like '00:03:12' as seconds, or None."""
    m = re.search(r"\b(\d{1,3}):(\d{2}):(\d{2})\b", text or "")
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))


def _speed_text(value):
    """Bytes per second back as a row-friendly string."""
    for letter, factor in _SPEED_FACTORS:
        if value >= factor:
            return "%.2f%siB/s" % (value / factor, letter)
    return "%.0fB/s" % value


def _eta_text(seconds):
    """Seconds back as 00:12:34."""
    seconds = max(0, int(seconds))
    return "%02d:%02d:%02d" % (seconds // 3600, seconds // 60 % 60, seconds % 60)


class SmoothProgress:
    """A rolling window average for one download's speed and ETA. Feed every raw
    pair; the answer is the mean of the last WINDOW seconds of samples, so the
    row stays steady while still following real changes within a few seconds.
    The window clears whenever the stage label changes (video -> audio, a new
    part), because those restart the download's own maths."""

    WINDOW = 15.0

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.samples = []  # (time, bytes per second or None, eta seconds or None)
        self.stage = None

    def feed(self, speed, eta, stage=None):
        now = self.clock()
        if stage != self.stage:
            self.stage = stage
            self.samples = []
        sp, et = _speed_value(speed), _eta_value(eta)
        if sp is not None or et is not None:
            self.samples.append((now, sp, et))
        self.samples = [t for t in self.samples if now - t[0] <= self.WINDOW]
        speeds = [s for _, s, _ in self.samples if s is not None]
        etas = [e for _, _, e in self.samples if e is not None]
        return (_speed_text(sum(speeds) / len(speeds)) if speeds else "",
                _eta_text(sum(etas) / len(etas)) if etas else "")


def nm_phase(line):
    """A short 'what is it doing now' label for a N_m3u8DL-RE log line, or ''.

    Fed the log entries that already pass through on_text, so the queue row can
    say more than a percentage: parsing, choosing streams, downloading, the
    binary merge, the CENC decrypt. Unrecognised lines keep the old label."""
    low = line.lower()
    if "loading url" in low or "parsing streams" in low or "selected streams" in low:
        return "Choosing streams"
    if "writing meta json" in low:
        return "Reading the stream list"
    if "start downloading" in low:
        return "Starting the download"
    if "merging" in low or "concat" in low:
        return "Merging segments"
    if "decrypt" in low:
        return "Decrypting"
    if "multiplexing" in low or "muxing" in low:
        return "Muxing"
    if "download complete" in low or "saving" in low:
        return "Finishing"
    return ""


# ---- explain this row: the phase in plain words ------------------------------------
# Right-click a queue row -> "Why is it doing this?": what the phase is, what
# usually makes it stick there, and the item's own log lines right beside it.
# Longest prefixes first - the parameterized phases match on their stem.

PHASE_EXPLAIN = tuple(
    (p, words) for prefixes, words in (
        ("Queued",
         "It's in line - rows run top to bottom, so this one starts when the ones "
         "above it are finished. Nothing is wrong. Stop pauses the whole queue, and "
         "removing a row above it lets this one go sooner."),
        ("Starting",
         "The download is being set up (its work folder, its receipt if receipts are "
         "on). This passes in a second or two."),
        ("Waiting - drive low on space",
         "The download folder's drive is below the free-space minimum (Settings > "
         "General). Free up space or lower the minimum - the download continues on "
         "its own once there's room."),
        (("Finding the season", "Finding seasons", "Finding episodes"),
         "This is a season link: the page is being read for its episode list so "
         "every episode can be queued. A long stay usually means the site is slow - "
         "give it a minute."),
        ("Reading page",
         "The episode's page is being read for the stream addresses and the title. "
         "It sticks when the site is slow or the connection is rough. If it fails "
         "here, trying the download again usually does it - the site's weather is "
         "the usual culprit."),
        ("Reading protected stream",
         "This show is DRM-protected: the stream's manifest is being read for its "
         "picture sizes and its licence details before anything downloads. It "
         "sticks when the site's connection is having a moment - trying again is "
         "worth it."),
        ("Reading the stream list",
         "The downloader is reading the stream's own list of video and audio "
         "tracks. A long stay means the manifest server is slow."),
        ("Choosing streams",
         "The downloader is picking which video and audio tracks to take (the "
         "picture size you asked for, the show's own sound). Usually quick; a long "
         "stay means the manifest server is being slow."),
        ("Starting the download",
         "The tracks are chosen - the segment downloads begin now."),
        ("Downloading (browser DRM)",
         "Your browser's own Widevine is signing the licence and decrypting this "
         "stream while it downloads. It's the slowest careful route, and a rough "
         "patch costs a retry of the whole download, not the episode."),
        ("Signing the licence",
         "The licence server is being asked for this episode's decryption keys. It "
         "sticks when the licence server is having a rough patch - the app waits "
         "and retries on its own (weather-aware retries help here)."),
        ("Waiting for the licence server",
         "The licence server is having a rough patch (its 502 waves). The app is "
         "waiting for it to settle before asking again - a few minutes here is "
         "normal, and the row moves on by itself."),
        ("Getting keys",
         "The decryption keys are being collected (from the .wvd device file, or "
         "the banked keys of an earlier grant). If it fails, the device file may be "
         "missing - the browser route then takes over on its own."),
        ("Keys granted",
         "The licence came back with the keys - the stream itself starts "
         "downloading now."),
        ("Decrypting",
         "The downloaded segments are being decrypted with the keys that were "
         "granted. Quick; if it sticks, the disk is busy with another download."),
        ("Retrying",
         "The site refused or dropped something - the app is having another go on "
         "its own. It keeps trying through the site's weather before calling a "
         "download failed."),
        ("Waiting for the CDN",
         "The CDN refused the connection after a burst of segment requests (a 403 "
         "wave on a busy edge). The app is letting it cool off for 30 seconds "
         "before the next attempt - this passes by itself."),
        ("Waiting for the site to settle",
         "The site's servers looked busy, so the app is waiting for a calm moment "
         "before trying again (weather-aware retries). It moves on by itself once "
         "the site answers briskly."),
        ("Waiting for the next episode",
         "This is the watch list checking a show: its next episode is dated ahead "
         "on the site, so the check noted the air date and left it off the queue. "
         "It queues at the first check after that day - the watch tab shows when."),
        (("Downloading video ", "Downloading audio "),
         "The stream's segments are coming down, one by one. The speed comes and "
         "goes with the site's mood; a long stay on one number means a rough patch "
         "- the app retries by itself, and the tmp files keep progress if it has to "
         "start the leg over."),
        (("Crawling segments video ", "Crawling segments audio "),
         "Both downloaders lost to the site's weather, so the app is fetching every "
         "segment in small 256 KB slices instead - the slow steady way that rides "
         "out a bad connection. Progress keeps across restarts. This is the last "
         "resort and it takes a while; it has landed episodes nothing else could."),
        ("Downloading",
         "The file is coming down. If the speed sits at zero for a long time, the "
         "site or the connection is having a rough patch - the app retries on its "
         "own."),
        ("Merging segments",
         "All the segments are down - they're being joined into one file. Quick; a "
         "long stay means the disk is busy."),
        ("Finishing",
         "The downloader is writing its final file. A long stay means the disk is "
         "busy (often the antivirus checking the big new file)."),
        ("Getting subs",
         "The subtitles are being fetched separately from the stream - from the "
         "episode page first, then the stream itself. A miss here still downloads "
         "the video; the row says so if the subs look incomplete."),
        ("Muxing",
         "The video, the audio and any subtitles are being packed into the finished "
         "file (mkvmerge or ffmpeg). Quick; a long stay means the disk is busy with "
         "another download."),
        ("Verifying",
         "Decode-verify is on: the finished file is being played through by ffmpeg "
         "in fast-forward, so a file that looks finished but won't play is caught "
         "before the app says Done. Adds a minute or two."),
        ("Encoding ",
         "The finished file is being re-encoded with the settings you chose "
         "(Settings > Re-encoding). Big files take a while; the GPU does it faster "
         "when your card supports it."),
        ("Finding the stream",
         "The live stream's address is being looked up. It sticks when the station "
         "hasn't published the stream yet."),
        ("Recording",
         "The live stream is being recorded right now. Stop (or right-click > Stop "
         "recording) ends it and keeps what was recorded."),
        ("Scheduled",
         "A live recording waiting for its start time. It begins on its own."),
        ("Working",
         "The download is running right now."),
        (("Done \u2713", "Done"),
         "Finished - the file is in your download folder. Right-click > Show in "
         "folder takes you to it."),
        ("Failed",
         "It didn't make it this time - the row's text says what went wrong, and "
         "double-click opens the item's own report. Retrying is free: right-click > "
         "Retry. Site weather (a busy CDN or licence server) is the usual culprit."),
        ("Stopped",
         "You stopped the queue while this was downloading. Right-click > Retry "
         "picks it up again; a partly-downloaded stream resumes where it left off."),
        ("Skipped (archive)",
         "You already have this one - it's in the archive, so the app didn't "
         "download it again. Re-queue it deliberately to have the app compare the "
         "site's copy against yours."),
        ("Skipped (filter)",
         "The title filter (Settings > General) didn't match this one, so it wasn't "
         "downloaded."),
    ) for p in ((prefixes,) if isinstance(prefixes, str) else prefixes))


def phase_explain(shown):
    """Plain words for a queue row's status text - the phase, what usually makes
    it stick there, what to try. None when the app doesn't name this text."""
    text = (shown or "").strip()
    if not text:
        return None
    for prefix, words in PHASE_EXPLAIN:
        if text == prefix or (len(prefix) > 4 and text.startswith(prefix)):
            return words
    return None


def explain_row_text(status_key, shown, log_lines):
    """The full 'Why is it doing this?' answer: plain words for the phase, then
    the item's own recent log lines (the tail - the freshest 30). |status_key| is
    the item's underlying state (Working/Failed/Done...), |shown| the row's own
    text; the row's text is tried first because it's the most specific."""
    para = phase_explain(shown) or phase_explain(status_key) or (
        'Royal Ripper says this row is "%s" - that\'s not one of its usual '
        "phrases, so its own log below says what it's actually doing."
        % (shown or status_key or "unknown"))
    return para, [l for l in (log_lines or []) if str(l).strip()][-30:]


def run_nm3u8_captured(args, on_text, on_pct, set_proc, on_tracks=None):
    """Run N_m3u8DL-RE with its output captured instead of in its own console window.
    The window hides progress and errors (a protected-stream run died mid-download with
    no trace), and a pipe is safe here because the args carry --no-ansi-color."""
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, creationflags=NO_WINDOW,
                         start_new_session=not IS_WIN)
    set_proc(p)
    pending, last, seen = "", None, {}
    try:
        while True:
            try:
                chunk = p.stdout.read1(65536)
            except OSError:
                break
            if not chunk:
                break
            text = _ANSI.sub("", chunk.decode("utf-8", "replace"))
            tracks = nm_tracks(text)
            if tracks:
                vid = next((t for t in tracks if t[0] == "Vid"), None)
                if vid:
                    on_pct(vid[3])
                if on_tracks:
                    for t in tracks:
                        seen[t[0]] = t
                    on_tracks(list(seen.values()))
            else:
                # no track bars in this chunk - fall back to any stray percent
                # (the audio/subtitle bars print 0.00% until their turn, so a
                # blind "every N.N%" scan would pin the row at 0 forever)
                for m in re.findall(r"(\d{1,3}\.\d+)%", text):
                    on_pct(float(m))
            pending += text
            *lines, pending = re.split(r"[\r\n]+", pending)
            for line in lines:
                for piece in split_nm3u8_log(line):
                    if piece != last:
                        last = piece
                        on_text(piece)
    finally:
        if p.stdout:
            p.stdout.close()
    return p.wait()


# ---- Protected (Widevine) streams -------------------------------------------------
# The route the parked C# build proved: Brightcove's playback response carries the DASH
# manifest (src), the Widevine licence URL (key_systems) and the captions (text_tracks).
# A local CDM asks the licence server for content keys; N_m3u8DL-RE decrypts as it downloads.

SEVEN_BROWSER_BEHAVIOUR = "acde4ed6-11dd-456b-9696-d788e9d12b93%2c"
DRM_TEXT = re.compile(r"drm protected|\bwidevine\b|\bplayready\b|\bdrm\b", re.I)


def drm_suspect(err):
    """A read failure that smells like DRM: the extractor said so outright, or every
    format it found was unplayable - a DRM-only title fails format selection with
    'Requested format is not available', naming no DRM at all."""
    return bool(DRM_TEXT.search(err or "")) \
        or "requested format is not available" in (err or "").lower()


def widevine_devices():
    """The .wvd device files the app may use: bin\\widevine\\*.wvd."""
    folder = os.path.join(BIN_DIR, "widevine")
    try:
        return sorted(os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(".wvd"))
    except OSError:
        return []


def bolt_url(value, path_part):
    """The protected route's guard: https, no userinfo, Brightcove's manifest host."""
    try:
        parts = urllib.parse.urlsplit(value or "")
    except ValueError:
        return False
    return (parts.scheme == "https" and not parts.username and not parts.password
            and (parts.hostname or "").lower() == "manifest.prod.boltdns.net"
            and path_part in parts.path)


def origin_of(url):
    """scheme://host/ of a page URL - the Origin/Referer the site's own player would send."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return ""
    if parts.scheme and parts.hostname:
        return "%s://%s/" % (parts.scheme, parts.netloc)
    return ""


def _find_protected_source(element, strict=True):
    """The playback-API object: {src, key_systems.com.widevine.alpha.license_url, text_tracks}.
    The strict shape is Brightcove's bolt host - what 7plus/9Now (and 10) serve. The loose
    one accepts any https manifest + Widevine licence pair, so a DRM title on the other
    recipe sites (iView, SBS) can ride the same route when one ever shows up."""
    if isinstance(element, dict):
        src, systems = element.get("src"), element.get("key_systems")
        if isinstance(src, str) and isinstance(systems, dict):
            wv = systems.get("com.widevine.alpha")
            if isinstance(wv, dict) and isinstance(wv.get("license_url"), str) \
                    and src.startswith("https://") and wv["license_url"].startswith("https://"):
                if not strict or (bolt_url(src, "/manifest/")
                                  and bolt_url(wv["license_url"], "/license/v1/cenc/widevine/")):
                    return element
        for v in element.values():
            if isinstance(v, (dict, list)):
                found = _find_protected_source(v, strict)
                if found:
                    return found
    elif isinstance(element, list):
        for v in element:
            if isinstance(v, (dict, list)):
                found = _find_protected_source(v, strict)
                if found:
                    return found
    return None


def _find_text_tracks(element):
    """The captions list - media.text_tracks, a sibling of sources, not inside them."""
    if isinstance(element, dict):
        tt = element.get("text_tracks")
        if isinstance(tt, list) and tt and all(isinstance(t, dict) for t in tt):
            return tt
        for v in element.values():
            if isinstance(v, (dict, list)):
                found = _find_text_tracks(v)
                if found:
                    return found
    elif isinstance(element, list):
        for v in element:
            if isinstance(v, (dict, list)):
                found = _find_text_tracks(v)
                if found:
                    return found
    return None


def protected_source_from_pages(folder):
    """Scan yt-dlp --write-pages dumps for the playback response's stream, licence and captions."""
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not os.path.isfile(path) or not name.lower().endswith((".dump", ".json", ".html", ".xml")):
            continue
        try:
            if os.path.getsize(path) > 16 * 1024 * 1024:
                continue
            with open(path, "rb") as fh:
                text = fh.read().decode("utf-8", "replace")
        except OSError:
            continue
        def scan(obj):
            """The strict bolt shape first (7plus/9Now/10), then any https pair."""
            found = _find_protected_source(obj)
            return found if found else _find_protected_source(obj, strict=False)

        try:  # whole-file JSON first (playback-API dumps are often pretty-printed)
            data = json.loads(text)
            found = scan(data)
            if found:
                return found, _find_text_tracks(data) or []
        except ValueError:
            pass
        for m in re.finditer(r'\{"src":', text):  # or the object embedded in an HTML dump
            depth, end = 0, m.start()
            for i in range(m.start(), len(text)):
                if text[i] == "{":
                    depth += 1
                elif text[i] == "}":
                    depth -= 1
                    if depth == 0:
                        end = i
                        break
            try:
                obj = json.loads(text[m.start():end + 1])
            except ValueError:
                continue
            found = scan(obj)
            if found:
                return found, _find_text_tracks(obj) or []
    return None, []


def seven_renditions(manifest, page_url):
    """7plus serves the app's ladder unless the browser's behaviour id sits in the address."""
    if not (page_url or "").lower().startswith("https://7plus.com.au"):
        return manifest
    if "/dash/live-baseurl/bccenc/" not in manifest or "behavior_id=" not in manifest \
            or "behavior_id=" + SEVEN_BROWSER_BEHAVIOUR in manifest:
        return manifest
    return manifest.replace("behavior_id=", "behavior_id=" + SEVEN_BROWSER_BEHAVIOUR, 1)


WV_PSSH_SYSID = bytes.fromhex("edef8ba979d64acea3c827dcd51d21ed")


def mpd_pssh_and_heights(manifest_url, page_url=None, mpd_text=None):
    """A DASH manifest's protection init data (PSSH), the picture sizes it really offers,
    and its text (the hosted-CDM route works the stream's segments out from it).
    |mpd_text| reuses a copy the NZ recipes already fetched."""
    text = mpd_text
    if not text:
        referer = origin_of(page_url) or "https://7plus.com.au/"
        nz = nz_proxy_for(manifest_url)  # with the NZ connection set, a 403 is the
        for attempt in range(10):        # request slipping out mid-flap, not a verdict
            try:
                req = urllib.request.Request(manifest_url, headers={"User-Agent": BROWSER_UA,
                                                                    "Referer": referer})
                with open_site(req, timeout=30) as r:
                    text = r.read().decode("utf-8", "replace")
                break
            except urllib.error.HTTPError as e:
                if 400 <= e.code < 500 and not (e.code == 403 and nz):
                    return None, [], ""  # a definitive answer - retrying won't change it
                if attempt == 9:
                    return None, [], ""
                time.sleep(3)
            except Exception:
                if attempt == 9:
                    return None, [], ""
                time.sleep(3)
    import base64
    wv = None
    for cand in re.finditer(r"<cenc:pssh[^>]*>([^<]+)</cenc:pssh>", text):
        # manifests often list several DRM systems' init data side by side - and some
        # (TVNZ+') put PlayReady's first. Widevine licence servers only accept their
        # own system's box, so prefer it over whatever came first.
        try:
            raw = base64.b64decode(cand.group(1).strip() + "=" * (-len(cand.group(1).strip()) % 4))
        except Exception:
            continue
        if len(raw) >= 28 and raw[12:28] == WV_PSSH_SYSID:
            wv = cand
            break
    m = wv or re.search(r"<cenc:pssh[^>]*>([^<]+)</cenc:pssh>", text) \
        or re.search(r"<pssh[^>]*>([^<]+)</pssh>", text, re.I)
    heights = sorted({int(h) for h in re.findall(r'<Representation[^>]+height="(\d+)"', text)}, reverse=True)
    if m is None:
        # Newer manifests (TVNZ+'s since late 2026) carry no init data at all - just the
        # key ids in cenc:default_KID attributes, the init data itself living in the
        # segments. A Widevine pssh box listing those key ids asks the licence server
        # for exactly the same keys.
        kids = []
        for kid in re.findall(r'cenc:default_KID="\s*([0-9a-fA-F-]{32,36})\s*"', text):
            try:
                raw = bytes.fromhex(kid.replace("-", ""))
            except ValueError:
                continue
            if len(raw) == 16 and raw not in kids:
                kids.append(raw)
        if kids:
            data = b"".join(b"\x12\x10" + k for k in kids[:8])
            box = (len(data) + 32).to_bytes(4, "big") + b"pssh" + b"\x00\x00\x00\x00" \
                + WV_PSSH_SYSID + len(data).to_bytes(4, "big") + data
            return base64.b64encode(box).decode("ascii"), heights, text
    return (m.group(1).strip() if m else None), heights, text

def _hex_or_b64(value):
    import base64
    value = value.strip()
    if re.fullmatch(r"[0-9a-fA-F]{32,64}", value):
        return value.lower()
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).hex()


WIDEVINE_KEYS_CACHE_FILE = os.path.join(BASE_DIR, "widevine-keys-cache.json")
WIDEVINE_KEYS_CACHE_TTL = 2 * 3600  # content keys are stable per key id; short trust window anyway


def _keys_cache_file():
    """The cache path, resolved at call time - embedders (and the test harness)
    re-point BASE_DIR after import, and the cache must follow the app."""
    return os.path.join(BASE_DIR, "widevine-keys-cache.json")


def widevine_keys_cached(pssh_b64, stale_ok=False):
    """Banked KID:KEY lines covering EVERY key id the stream's pssh asks for, or None.

    Granted keys are banked in widevine-keys-cache.json, keyed by content key id
    (stable per id; entries are trusted for WIDEVINE_KEYS_CACHE_TTL). During a
    licence-storm stretch, keys granted by ANY run - a download or a probe - let
    every later protected download skip the licence server and go straight to
    N_m3u8DL-RE's resumable download. With |stale_ok|, entries past the trust
    window still count (only a kid with no entry at all refuses) - the last-resort
    fallback for a licence server that stays unreachable, because content keys
    don't rotate for an episode that's still up."""
    try:
        import base64
        kids = _pssh_kids(base64.b64decode(pssh_b64))
    except Exception:
        return None
    if not kids:
        return None
    try:
        cache = _load_json(_keys_cache_file(), {}) or {}
        now = time.time()
        pairs = []
        for kid in kids:
            ent = cache.get(kid) or {}
            if not ent.get("key"):
                return None
            if not stale_ok and now - (ent.get("t") or 0) >= WIDEVINE_KEYS_CACHE_TTL:
                return None
            pairs.append((kid, ent["key"]))
        return "\n".join("%s:%s" % kv for kv in pairs)
    except Exception:
        return None


def _bank_widevine_keys(keys, context=None):
    """Merge granted kid:key pairs into the keys cache (see widevine_keys_cached).
    |context| - the request that produced the grant (pssh / licence / page /
    headers), stored per entry so the daily startup refresh can re-ask for it."""
    if not keys:
        return
    try:
        cache_file = _keys_cache_file()
        cache = _load_json(cache_file, {}) or {}
        now = time.time()
        for kid, key in keys.items():
            ent = {"key": key, "t": now}
            if context:
                ent.update(context)
            cache[kid] = ent
        _save_json(cache_file, cache)
    except Exception:
        pass


def widevine_keys(pssh_b64, licence_url, log, page_url=None, extra_headers=None):
    """Ask each bin\\widevine device for content keys. Returns a KID:KEY text block, or None."""
    cached = widevine_keys_cached(pssh_b64)
    if cached:
        log("Widevine keys already banked from an earlier licence - no licence request needed.")
        return cached
    origin = (origin_of(page_url) or "https://7plus.com.au/").rstrip("/")
    referer = origin + "/"
    devices = widevine_devices()
    if not devices:
        log("No Widevine device in bin\\widevine - a protected stream needs one to decrypt.")
        return None
    try:
        import base64 as _b64
        from pywidevine.cdm import Cdm
        from pywidevine.device import Device
        from pywidevine.pssh import PSSH
    except ImportError as e:
        log("The Widevine helper (pywidevine) isn't installed, so a licence can't be fetched: %s" % e)
        return None
    try:
        pssh = PSSH(_b64.b64decode(pssh_b64))
    except Exception as e:
        log("Couldn't read the stream's protection init data: %s" % e)
        return None
    for dev_path in devices:
        name = os.path.basename(dev_path)
        cdm = session = None
        try:
            cdm = Cdm.from_device(Device.load(dev_path))
            session = cdm.open()
            challenge = cdm.get_license_challenge(session, pssh)
            headers = {"Content-Type": "application/octet-stream", "User-Agent": BROWSER_UA,
                       "Origin": origin, "Referer": referer}
            headers.update(extra_headers or {})
            reply, ctype = _post_licence(licence_url, challenge, headers,
                                         tries=5, wait=2.0, log=log)
            ctype = ctype.lower()
            keys = {}
            if "json" in ctype or reply[:1] in (b"{", b"["):
                for k in json.loads(reply.decode("utf-8", "replace")).get("keys", []):
                    kid, key = k.get("kid") or k.get("kID"), k.get("k") or k.get("key")
                    if kid and key:
                        keys[_hex_or_b64(str(kid))] = _hex_or_b64(str(key))
            else:
                cdm.parse_license(session, reply)
                for k in cdm.get_keys(session):
                    if k.type == "CONTENT":
                        keys[k.kid.hex] = k.key.hex()
            if keys:
                log("Widevine licence OK via %s (%d key(s))." % (name, len(keys)))
                _bank_widevine_keys(keys, {"pssh": pssh_b64, "lic": licence_url,
                                           "page": page_url or "",
                                           "hdrs": dict(extra_headers or {})})
                return "\n".join("%s:%s" % kv for kv in keys.items())
            log("%s returned no content keys." % name)
        except Exception as e:
            log("%s didn't work: %s" % (name, e))
        finally:
            try:
                if session:
                    cdm.close(session)
            except Exception:
                pass
    return None


def widevine_keys_patient(pssh_b64, licence_url, log, page_url=None, extra_headers=None,
                          rounds=5, wait=45, stop=None):
    """widevine_keys with patience for the licence edge's 502 bursts: the devices
    get swept round after round (the banked cache is re-checked first every round -
    a parallel download's grant counts), waiting |wait|s between rounds, so a
    minutes-long storm costs announced minutes instead of the whole item. Each
    successful grant is banked by widevine_keys, so the first win protects the
    rest of the run. Returns the KID:KEY block, or None."""
    for attempt in range(rounds):
        if stop and stop():
            return None
        keys = widevine_keys_cached(pssh_b64)
        if not keys:
            keys = widevine_keys(pssh_b64, licence_url, log, page_url, extra_headers)
        if keys:
            return keys
        if attempt < rounds - 1:
            log("No Widevine keys yet (attempt %d of %d) - waiting %ds for the licence "
                "server's rough patch to pass." % (attempt + 1, rounds, wait))
            for _ in range(wait):
                if stop and stop():
                    return None
                time.sleep(1.0)
    # every round came up empty - a banked-but-aged grant still beats no keys:
    # the downloader proves them, and a wrong key costs what a dead licence
    # server costs anyway
    stale = widevine_keys_cached(pssh_b64, stale_ok=True)
    if stale:
        log("The licence server stayed unreachable - using the keys banked from an "
            "earlier grant (they're past the trust window, but content keys don't "
            "rotate for an episode that's still up).")
    return stale


def refresh_banked_keys(log=lambda t: None, max_contexts=6):
    """Re-grant the banked Widevine keys once a day at startup, so a licence storm
    later in the day finds a warm cache instead of an aged one. Every banked entry
    remembers the request that produced it (pssh / licence / page / headers), and
    widevine_keys skips the round-trip while an entry is fresh - so only cold
    streams actually cost a licence request. Returns how many streams re-granted."""
    try:
        cache = _load_json(_keys_cache_file(), {}) or {}
    except Exception:
        return 0
    contexts = {}
    for ent in cache.values():
        if isinstance(ent, dict) and ent.get("lic") and ent.get("pssh"):
            contexts.setdefault((ent["lic"], ent["pssh"]), ent)
    if not contexts:
        return 0
    log("Freshening the banked Widevine keys (%d stream(s) on file) ..." % len(contexts))
    todo = list(contexts.items())[:max_contexts]
    ok = 0
    for (lic, pssh), ent in todo:
        try:
            if widevine_keys(pssh, lic, log, ent.get("page") or None, ent.get("hdrs")):
                ok += 1
        except Exception as e:
            log("  (the keys refresh hit %s)" % e)
    log("The banked Widevine keys are as fresh as the licence server allows "
        "(%d of %d stream(s) re-granted)." % (ok, len(todo)))
    return ok


# ---- Per-user protection with no key files: the user's own installed browser CDM ----
# A static .wvd device can't sign for 7plus (the licence service checks the
# challenge against the certified key, and a dumped device isn't it - see
# docs/sign-time-integration.md), but the widevinecdm.dll that Chrome / Edge /
# Brave / Opera / Vivaldi / Firefox already installed CAN: hosted in this
# process it signs the licence exchange with its own Google-certified identity.
# The CDM keeps the content key opaque (proven: no raw-key occurrence anywhere
# in the process, docs/cdm_hosted_keyscan.py), so no key can be handed to
# N_m3u8DL-RE on this route - instead the app fetches the manifest's segments
# itself and decrypts every sample through the hosted CDM (vtable 9), writing
# a clear stream for the normal ffmpeg mux.

import ctypes
from ctypes import CFUNCTYPE, POINTER, addressof, c_bool, c_char_p, c_double, c_int, \
    c_int64, c_uint, c_ubyte, c_void_p, cast

_CDM_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\*\WidevineCdm\_platform_specific\win_x64\widevinecdm.dll",
    r"C:\Program Files (x86)\Google\Chrome\Application\*\WidevineCdm\_platform_specific\win_x86\widevinecdm.dll",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\*\WidevineCdm\_platform_specific\win_x64\widevinecdm.dll"),
    # NB: 64-bit Edge installs under "Program Files (x86)" - the usual case
    r"C:\Program Files (x86)\Microsoft\Edge\Application\*\WidevineCdm\_platform_specific\win_x64\widevinecdm.dll",
    r"C:\Program Files\Microsoft\Edge\Application\*\WidevineCdm\_platform_specific\win_x64\widevinecdm.dll",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\*\WidevineCdm\_platform_specific\win_x86\widevinecdm.dll",
    os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\*\WidevineCdm\_platform_specific\win_x64\widevinecdm.dll"),
    r"C:\Program Files\BraveSoftware\Brave-Browser\Application\*\WidevineCdm\_platform_specific\win_x64\widevinecdm.dll",
    os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\*\WidevineCdm\_platform_specific\win_x64\widevinecdm.dll"),
    os.path.expandvars(r"%LOCALAPPDATA%\Vivaldi\Application\*\WidevineCdm\_platform_specific\win_x64\widevinecdm.dll"),
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Opera\*\WidevineCdm\_platform_specific\win_x64\widevinecdm.dll"),
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Opera GX\*\WidevineCdm\_platform_specific\win_x64\widevinecdm.dll"),
    os.path.expandvars(r"%APPDATA%\Mozilla\Firefox\Profiles\*\gmp-widevinecdm\*\widevinecdm.dll"),
    os.path.expandvars(r"%LOCALAPPDATA%\Mozilla\Firefox\Profiles\*\gmp-widevinecdm\*\widevinecdm.dll"),
]
_CDM_PROVISION_URL = ("https://www.googleapis.com/certificateprovisioning/v1/deviceprovision/"
                      "videoplayerprovisioning")
_cdm_lock = threading.Lock()
_cdm_init_lock = threading.Lock()
_cdm_module_ready = [False]
_cdm_dlls = {}


def cdm_sources():
    """Installed browser Widevine CDMs, newest version first: [(label, path)]."""
    if not IS_WIN:
        return []
    out = []
    for pat in _CDM_CANDIDATES:
        for p in glob.glob(pat):
            m = re.search(r"(\d+)\.(\d+)\.(\d+)", p)
            ver = tuple(int(x) for x in m.groups()) if m else (0, 0, 0)
            if "Google\\Chrome" in p:
                label = "Chrome"
            elif "Microsoft\\Edge" in p:
                label = "Edge"
            elif "BraveSoftware" in p:
                label = "Brave"
            elif "Vivaldi" in p:
                label = "Vivaldi"
            elif "Opera" in p:
                label = "Opera"
            elif "Firefox" in p:
                label = "Firefox"
            else:
                label = "browser"
            out.append((ver, "%s %d.%d" % (label, ver[0], ver[1]), p))
    return [(label, path) for _ver, label, path in sorted(out, reverse=True)]


def _vt_read_ptr(p):
    return cast(p, POINTER(c_void_p)).contents.value


def _vt_call(obj, idx, restype, argtypes, *args):
    """Call virtual method |idx| on a foreign C++ object (the CDM's vtables)."""
    obj = getattr(obj, "value", obj)
    vtbl = _vt_read_ptr(c_void_p(obj))
    fn = _vt_read_ptr(c_void_p(vtbl + idx * 8))
    return cast(c_void_p(fn), CFUNCTYPE(restype, *argtypes))(*args)


def _vt_object(sigs, callbacks):
    """Build a C++-style object: memory whose first field points at a vtable."""
    types, keep = [], []
    for (restype, *argtypes), cb in zip(sigs, callbacks):
        t = CFUNCTYPE(restype, c_void_p, *argtypes)
        w = t(cb)
        keep.append(w)
        types.append(cast(w, c_void_p).value)
    funcs = (c_void_p * len(sigs))(*types)
    holder = (c_void_p * 1)()
    holder[0] = cast(funcs, c_void_p)
    keep.extend((funcs, holder))
    return addressof(holder), keep


class _BrowserCdmHost:
    """cdm::Host_10/11/12 - the callbacks the CDM uses to talk to us.

    Cdm vtable order (10/11/12 identical for the entries used here):
      0 Initialize, 2 SetServerCertificate, 3 CreateSessionAndGenerateRequest,
      5 UpdateSession, 6 CloseSession, 8 TimerExpired, 9 Decrypt, 19 Destroy.
    """

    EXC_NAMES = {0: "TypeError", 1: "NotSupportedError", 2: "InvalidStateError",
                 3: "QuotaExceededError", 4: "UnknownError"}
    MSG_INDIVIDUALIZATION = 3

    def __init__(self, storage_dir):
        self.storage = storage_dir
        self.cdm = None
        self.session_id = None
        self.messages = []
        self.rejects = []
        self.resolved = []
        self.key_ids = []
        self.keys_ok = None
        self.initialized = None
        self.lock = threading.Lock()
        self.event = threading.Event()
        self.written = {}
        self.objects = {}
        self.trace = []
        self.timers = []
        self.closing = False
        self.buf_sigs = [(None,), (c_uint,), (c_void_p,), (None, c_uint), (c_uint,)]
        self.fileio_sigs = [(None, c_char_p, c_uint), (None,), (None, c_void_p, c_uint), (None,)]
        self._tables = {}

    def say(self, msg):
        self.trace.append("[%s] %s" % (time.strftime("%H:%M:%S"), msg))

    def obj_for(self, version):
        with self.lock:
            if version not in self._tables:
                sigs = [
                    (c_void_p, c_uint),                                # Allocate
                    (None, c_int64, c_void_p),                         # SetTimer
                    (c_double,),                                       # GetCurrentWallTime
                    (None, c_bool),                                    # OnInitialized
                    (None, c_uint, c_uint),                            # OnResolveKeyStatusPromise
                    (None, c_uint, c_void_p, c_uint),                  # OnResolveNewSessionPromise
                    (None, c_uint),                                    # OnResolvePromise
                    (None, c_uint, c_uint, c_uint, c_void_p, c_uint),  # OnRejectPromise
                    (None, c_void_p, c_uint, c_uint, c_void_p, c_uint),  # OnSessionMessage
                    (None, c_void_p, c_uint, c_bool, c_void_p, c_uint),  # OnSessionKeysChange
                    (None, c_void_p, c_uint, c_double),                # OnExpirationChange
                    (None, c_void_p, c_uint),                          # OnSessionClosed
                    (None, c_void_p, c_uint, c_void_p, c_uint),        # SendPlatformChallenge
                    (None, c_uint),                                    # EnableOutputProtection
                    (None,),                                           # QueryOutputProtectionStatus
                    (None, c_uint, c_uint),                            # OnDeferredInitializationDone
                    (c_void_p, c_void_p),                              # CreateFileIO
                    (None, c_uint),                                    # RequestStorageId
                ]
                names = ["Allocate", "SetTimer", "GetCurrentWallTime", "OnInitialized",
                         "OnResolveKeyStatusPromise", "OnResolveNewSessionPromise",
                         "OnResolvePromise", "OnRejectPromise", "OnSessionMessage",
                         "OnSessionKeysChange", "OnExpirationChange", "OnSessionClosed",
                         "SendPlatformChallenge", "EnableOutputProtection",
                         "QueryOutputProtectionStatus", "OnDeferredInitializationDone",
                         "CreateFileIO", "RequestStorageId"]
                cbs = [getattr(self, n) for n in names]
                if version >= 11:
                    sigs.append((None,))                           # ReportMetrics
                    cbs.append(self.ReportMetrics)
                self._tables[version] = _vt_object(sigs, cbs)
            return self._tables[version][0]

    def _wrap(self, cb):
        def inner(*args):
            try:
                return cb(*args)
            except Exception as e:  # never let a Python error cross into the CDM
                self.say("callback error in %s: %s" % (getattr(cb, "__name__", "?"), e))
                return None
        return inner

    def Allocate(self, this, capacity):
        cap = max(int(capacity), 1)
        state = {"block": (c_ubyte * cap)(), "cap": cap, "size": 0}
        cbs = [lambda t: None,
               lambda t: state["cap"],
               lambda t: cast(state["block"], c_void_p).value,
               lambda t, s: state.__setitem__("size", int(s)),
               lambda t: state["size"]]
        obj, keep = _vt_object(self.buf_sigs, cbs)
        with self.lock:
            self.objects[obj] = ("buffer", state, keep)
        return obj

    def SetTimer(self, this, delay_ms, context):
        t = threading.Timer(max(delay_ms / 1000.0, 0.001), self._fire, (context,))
        t.daemon = True
        with self.lock:
            if self.closing:
                return
            self.timers.append(t)
        t.start()

    def _fire(self, context):
        if self.closing or not self.cdm:
            return
        _vt_call(self.cdm, 8, None, [c_void_p], self.cdm, context)  # TimerExpired

    @staticmethod
    def GetCurrentWallTime(this):
        return time.time()

    def OnInitialized(self, this, success):
        self.say("OnInitialized(success=%s)" % bool(success))
        self.initialized = bool(success)
        self.event.set()

    def OnResolveKeyStatusPromise(self, this, promise_id, status):
        self.say("OnResolveKeyStatusPromise(%s, %s)" % (promise_id, status))

    def OnResolveNewSessionPromise(self, this, promise_id, sid, sid_size):
        s = ctypes.string_at(sid, sid_size).decode("utf-8", "replace") if sid and sid_size else ""
        self.say("OnResolveNewSessionPromise(%s, session=%r)" % (promise_id, s))
        self.session_id = s
        self.event.set()

    def OnResolvePromise(self, this, promise_id):
        self.say("OnResolvePromise(%s)" % promise_id)
        with self.lock:
            self.resolved.append(int(promise_id))
        self.event.set()

    def OnRejectPromise(self, this, promise_id, exception, system_code, msg, size):
        text = ctypes.string_at(msg, size).decode("utf-8", "replace") if msg and size else ""
        self.say("OnRejectPromise(%s, %s, system_code=%s, %s)"
                 % (promise_id, self.EXC_NAMES.get(exception, exception), system_code, text))
        with self.lock:
            self.rejects.append((int(promise_id), int(exception), int(system_code), text))
        self.event.set()

    def OnSessionMessage(self, this, sid, sid_size, msg_type, msg, msg_size):
        # char* args are c_void_p on purpose: ctypes reads c_char_p up to the first
        # NUL, which truncated challenges.
        data = ctypes.string_at(msg, msg_size) if msg and msg_size else b""
        s = ctypes.string_at(sid, sid_size).decode("utf-8", "replace") if sid and sid_size else ""
        self.say("OnSessionMessage(session=%r, type=%s, %d bytes)" % (s, int(msg_type), len(data)))
        with self.lock:
            self.messages.append((s, int(msg_type), data))
        self.event.set()

    def OnSessionKeysChange(self, this, sid, sid_size, usable, keys, count):
        s = ctypes.string_at(sid, sid_size).decode("utf-8", "replace") if sid and sid_size else ""
        ids = []
        if keys and count:
            for i in range(int(count)):
                try:
                    ptr, _status, _sysc = struct.unpack("<QII", ctypes.string_at(keys + i * 16, 16))
                    ids.append(ctypes.string_at(ptr, 16).hex() if ptr else "")
                except Exception as e:
                    self.say("key entry %d unreadable: %s" % (i, e))
        self.say("OnSessionKeysChange(session=%r, usable=%s, %d entries) key_ids=%s"
                 % (s, bool(usable), count, ids))
        if usable:
            self.keys_ok = True
            with self.lock:
                self.key_ids = ids
        self.event.set()

    def OnExpirationChange(self, this, sid, sid_size, expiry):
        pass

    def OnSessionClosed(self, this, sid, sid_size):
        self.say("OnSessionClosed(session=%r)"
                 % (ctypes.string_at(sid, sid_size).decode("utf-8", "replace")
                    if sid and sid_size else ""))

    def SendPlatformChallenge(self, this, sid, sid_size, ch, ch_size):
        self.say("SendPlatformChallenge (unexpected for L3)")

    def EnableOutputProtection(self, this, mask):
        pass

    def QueryOutputProtectionStatus(self, this):
        if self.cdm:  # vtable 17: OnQueryOutputProtectionStatus(result, link, protection)
            _vt_call(self.cdm, 17, None, [c_void_p, c_uint, c_uint, c_uint], self.cdm, 1, 0, 0)

    def OnDeferredInitializationDone(self, this, stream, status):
        pass

    def CreateFileIO(self, this, client):
        state = {"client": client, "name": None, "fh": None}
        obj, keep = _vt_object(self.fileio_sigs,
                               [self._wrap(cb) for cb in
                                (self.fio_Open, self.fio_Read, self.fio_Write, self.fio_Close)])
        with self.lock:
            self.objects[obj] = ("fileio", state, keep)
        return obj

    def _state(self, this):
        entry = self.objects.get(this)
        return entry[1] if entry else {}

    def _client_reply(self, st, idx, argtypes, args):
        try:
            _vt_call(st["client"], idx, None, argtypes, st["client"], *args)
        except Exception as e:
            self.say("fileio client reply #%d failed: %s" % (idx, e))

    def fio_Open(self, this, name, name_size):
        st = self._state(this)
        fname = name[:name_size].decode("ascii", "replace") if name and name_size else ""
        st["name"] = fname
        try:
            st["fh"] = open(os.path.join(self.storage, fname), "a+b")
            status = 0  # kSuccess
        except OSError as e:
            self.say("FileIO: open %s failed: %s" % (fname, e))
            status = 2  # kError
        # the leading c_void_p in argtypes is the client's 'this' - without it ctypes
        # narrows the 64-bit pointer to 32 bits and the CDM faults on its own object
        self._client_reply(st, 0, [c_void_p, c_uint], (status,))

    def fio_Read(self, this):
        st = self._state(this)
        data, status = b"", 0
        try:
            st["fh"].seek(0)
            data = st["fh"].read()
        except (OSError, AttributeError) as e:
            self.say("FileIO: read %s failed: %s" % (st.get("name"), e))
            status = 2
        if data:
            buf = (c_ubyte * len(data)).from_buffer_copy(data)
            st["readbuf"] = buf  # alive until the reply has been delivered
            self._client_reply(st, 1, [c_void_p, c_uint, c_void_p, c_uint],
                               (status, cast(buf, c_void_p), len(data)))
        else:
            self._client_reply(st, 1, [c_void_p, c_uint, c_void_p, c_uint], (status, None, 0))

    def fio_Write(self, this, data, size):
        st = self._state(this)
        blob = ctypes.string_at(data, size) if data and size else b""
        status = 0
        try:
            st["fh"].seek(0)
            st["fh"].truncate()
            st["fh"].write(blob)
            st["fh"].flush()
            self.written[st["name"]] = blob
        except (OSError, AttributeError, KeyError) as e:
            self.say("FileIO: write %s failed: %s" % (st.get("name"), e))
            status = 2
        self._client_reply(st, 2, [c_void_p, c_uint], (status,))

    def fio_Close(self, this):
        entry = self.objects.pop(this, None)
        if entry and entry[1].get("fh"):
            try:
                entry[1]["fh"].close()
            except OSError:
                pass

    def RequestStorageId(self, this, version):
        # empty reply = no storage id: the CDM stays stateless and asks the licence
        # server for a service certificate (a fabricated id made it reject licences)
        if self.cdm:
            _vt_call(self.cdm, 18, None, [c_void_p, c_uint, c_void_p, c_uint],
                     self.cdm, int(version), None, 0)

    def ReportMetrics(self, this):
        pass

    def get_cdm_host(self, version, user_data):
        return self.obj_for(int(version))


class _InputBuffer(ctypes.Structure):
    _fields_ = [("data", c_void_p), ("data_size", c_uint), ("scheme", c_uint),
                ("key_id", c_void_p), ("key_id_size", c_uint), ("pad1", c_uint),
                ("iv", c_void_p), ("iv_size", c_uint), ("pad2", c_uint),
                ("subsamples", c_void_p), ("num_subsamples", c_uint), ("pad3", c_uint),
                ("crypt", c_uint), ("skip", c_uint), ("timestamp", c_int64)]


class _Subsample(ctypes.Structure):
    _fields_ = [("clear", c_uint), ("cipher", c_uint)]


def _decrypted_block(store):
    """cdm::DecryptedBlock - vtable: SetDecryptedBuffer, DecryptedBuffer, SetTimestamp, Timestamp."""
    sigs = [(None, c_void_p), (c_void_p,), (None, c_int64), (c_int64,)]

    def set_buf(this, buf):
        store["buffer"] = buf
    def get_buf(this):
        return store.get("buffer") or 0
    def set_ts(this, ts):
        store["ts"] = int(ts)
    def get_ts(this):
        return store.get("ts", 0)
    return _vt_object(sigs, [set_buf, get_buf, set_ts, get_ts])


def _buffer_state(host, buf_addr):
    entry = host.objects.get(buf_addr)
    if entry:
        return entry[1]
    for addr, (kind, state, _keep) in list(host.objects.items()):
        if kind == "buffer" and abs(addr - buf_addr) < 32:
            return state
    return None


def _signedmsg_cert(body):
    """The message bytes (the service certificate) inside a SignedMessage protobuf.

    The licence server answers a bare service-certificate request with
    SignedMessage{type=5, msg=SignedDeviceCertificate} (7plus/Bolt, 2026); older
    servers use type 4 - the type value isn't what matters, the shape is:
    field 1 varint, field 2 (0x12) length-delimited bytes.
    """
    if body[:1] != b"\x08":
        return None

    def varint(i):
        n = shift = 0
        while i < len(body) and shift < 35:
            ch = body[i]
            i += 1
            n |= (ch & 0x7F) << shift
            shift += 7
            if not ch & 0x80:
                return n, i
        return None, i

    _type, i = varint(1)
    if _type is None or i >= len(body) or body[i] != 0x12:
        return None
    n, i = varint(i + 1)
    cert = body[i:i + n] if n is not None else b""
    return cert if cert and len(cert) == n else None


def _post(url, data, headers, timeout=30):
    try:
        req = urllib.request.Request(url, data=data, headers=headers)
        with open_site(req, timeout=timeout) as r:
            body = r.read()
            return body or None
    except Exception:
        return None


def _post_licence(url, data, headers, timeout=30, tries=3, wait=1.5, log=None):
    """POST a licence request, riding out the 502/503 bursts TVNZ+'s licence edge
    throws (a single bad gateway otherwise burns a whole device attempt). Returns
    (body, content_type); raises the last error when it still won't answer.
    The hosted route passes a deeper net (more tries, longer gaps) and a log, so a
    minutes-long edge burst costs announced seconds inside each whole-download
    attempt instead of a silent burn-through."""
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with open_site(req, timeout=timeout) as r:
                return r.read(), (r.headers.get("Content-Type") or "")
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == tries - 1:
                raise
            last = e
        except (http.client.HTTPException, urllib.error.URLError, OSError) as e:
            last = e
        if log and attempt < tries - 1:
            log("The licence server didn't answer cleanly (%s) - trying again (attempt %d of %d)."
                % (last, attempt + 2, tries))
        time.sleep(wait)
    raise last if last is not None else RuntimeError("the licence server never answered")


# ---- MPD playlists and CENC boxes: parsing and decrypting the segments -----------
# The manifest's Period/AdaptationSet tree becomes flat tracks; each segment's
# boxes give the IV and subsamples that the CDM decrypts sample-set by sample-set.

class _Box:
    __slots__ = ("type", "start", "body", "end")

    def __init__(self, type_, start, body, end):
        self.type, self.start, self.body, self.end = type_, start, body, end


def _boxes(buf, start, end):
    o = start
    while o + 8 <= end:
        size = struct.unpack(">I", buf[o:o + 4])[0]
        typ = buf[o + 4:o + 8]
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", buf[o + 8:o + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - o
        if size < hdr or o + size > end:
            break
        yield _Box(typ, o, o + hdr, o + size)
        o += size


def _child(buf, s, e, name):
    for bx in _boxes(buf, s, e):
        if bx.type == name:
            return bx


def _find_box_in(data, lo, hi, name, must=None):
    """The box called |name| anywhere in [lo, hi) - sliding a byte at a time, because
    a sample entry's fixed fields aren't box-aligned. |must| has to be a child of it."""
    o = lo
    while o + 8 <= hi:
        if data[o + 4:o + 8] == name:
            size = struct.unpack(">I", data[o:o + 4])[0]
            if size >= 8 and o + size <= hi \
                    and (must is None or _child(data, o + 8, o + size, must)):
                return _Box(name, o, o + 8, o + size)
        o += 1
    return None


def _iso_secs(text):
    """ISO-8601 duration (PT43M14.840S) as seconds."""
    m = re.match(r"PT(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?((?:\d+(?:\.\d+)?)S)?$",
                 (text or "").strip())
    if not m:
        return 0.0
    h, mi, s = m.groups()
    return float(h or 0) * 3600 + float(mi or 0) * 60 + (float(s[:-1]) if s else 0.0)


def _mpd_tracks(mpd_url, mpd_text):
    """A DASH manifest worked out into downloadable tracks (the hosted-CDM route
    fetches the segments itself): for each audio/video/text adaptation set its
    segment template, timescale, per-segment duration, start number and
    renditions, plus the duration the manifest states (media segment counts
    derive from it). Text sets (wvtt captions - TVNZ+ serves them this way)
    come along for the subs step; the download itself only takes video/audio.

    SegmentTemplate manifests come in two addressing shapes: $Number$ (a fixed
    duration attribute says how long every segment is) and $Time$ + SegmentTimeline
    (every segment's start time is listed exactly - TVNZ+ serves that shape). The
    timeline ones carry their segment start times in "times"/"durs".

    None when the manifest isn't either shape or no manifest address was given
    (the segment URLs hang off it) - the device route handles the rest.
    """
    if not (mpd_text or "").strip() or not mpd_url:
        return None
    token = mpd_url.split("fastly_token=", 1)[1].split("&", 1)[0] \
        if "fastly_token=" in mpd_url else ""
    dm = re.search(r'mediaPresentationDuration="([^"]+)"', mpd_text)
    secs = _iso_secs(dm.group(1)) if dm else 0.0
    if secs <= 0:
        return None
    g = re.search(r"<BaseURL>([^<]+)</BaseURL>", mpd_text)
    gbase = g.group(1).strip() if g else mpd_url.split("?")[0]
    if not gbase.startswith("http"):
        gbase = mpd_url.rsplit("/", 1)[0] + "/" + gbase
    tracks = []
    for blk in re.finditer(r"<AdaptationSet\b.*?</AdaptationSet>", mpd_text, re.S):
        a = blk.group(0)
        kind = "video" if "video/mp4" in a else ("audio" if "audio/mp4" in a else None)
        if not kind and ('contentType="text"' in a or 'codecs="wvtt"' in a):
            kind = "text"  # captions on their own track (TVNZ+ serves wvtt this way)
        if not kind:
            continue
        st = re.search(r"<SegmentTemplate\b[^>]*>", a)
        if not st:
            continue
        t = st.group(0)
        init_t = re.search(r'initialization="([^"]+)"', t)
        media_t = re.search(r'media="([^"]+)"', t)
        ts = re.search(r'timescale="(\d+)"', t)
        du = re.search(r'duration="(\d+)"', t)
        sn = re.search(r'startNumber="(\d+)"', t)
        if not init_t or not media_t or not ts:
            continue
        times = durs = None
        if "SegmentTimeline" in a:
            # timeline addressing: walk the <S t d r> entries into exact segment
            # start times (r counts repeats after the first; a negative r repeats
            # until the manifest's duration is used up; a mid-list t re-anchors)
            if "$Time" not in media_t.group(1):
                continue
            tl = re.search(r"<SegmentTimeline>(.*?)</SegmentTimeline>", a, re.S)
            if not tl:
                continue
            times, durs = [], []
            cursor = 0
            for sm in re.finditer(r"<S\b([^>]*?)/?>", tl.group(1)):
                d = re.search(r'\bd="(\d+)"', sm.group(1))
                if not d:
                    continue
                d = int(d.group(1))
                if d <= 0:
                    continue
                at = re.search(r'\bt="(\d+)"', sm.group(1))
                if at:
                    cursor = int(at.group(1))
                rpt = re.search(r'\br="(-?\d+)"', sm.group(1))
                r = int(rpt.group(1)) if rpt else 0
                if r < 0:
                    span = int(round(secs * int(ts.group(1))))
                    r = max(0, (span - cursor) // d - 1) if span > cursor else 0
                for _ in range(r + 1):
                    times.append(cursor)
                    durs.append(d)
                    cursor += d
            if not times:
                continue
        elif not du or "$Number" not in media_t.group(1):
            continue
        reps = []
        for rm in re.finditer(r"<Representation\b[^>]*>", a):
            tag = rm.group(0)
            rid = re.search(r'id="([^"]+)"', tag)
            if rid:
                h = re.search(r'height="(\d+)"', tag)
                bw = re.search(r'bandwidth="(\d+)"', tag)
                reps.append((rid.group(1), int(h.group(1)) if h else 0,
                             int(bw.group(1)) if bw else 0))
        if not reps:
            continue
        b = re.search(r"<BaseURL>([^<]+)</BaseURL>", a)
        base = b.group(1).strip() if b else gbase
        if not base.startswith("http"):
            base = mpd_url.rsplit("/", 1)[0] + "/" + base
        role = re.search(r'<Role\b[^>]*value="([^"]*)"', a)
        lang = re.search(r'\blang="([^"]*)"', a)
        track = {"kind": kind, "base": base, "token": token,
                 "init_t": init_t.group(1), "media_t": media_t.group(1),
                 "timescale": int(ts.group(1)),
                 "segdur": int(du.group(1)) if du else 0,
                 "start": int(sn.group(1)) if sn else 1, "reps": reps,
                 "role": role.group(1) if role else "",
                 "lang": lang.group(1) if lang else ""}
        if times is not None:
            track["times"] = times
            track["durs"] = durs
        tracks.append(track)
    if not tracks:
        return None
    return {"duration": secs, "tracks": tracks}


def _dash_url(track, rid, number=None, time_val=None):
    """One absolute segment URL from a track's template (the init when both are None)."""
    t = track["init_t"] if number is None and time_val is None else track["media_t"]
    u = t.replace("$RepresentationID$", rid).replace("$Bandwidth$", "0")
    if time_val is not None:
        u = re.sub(r"\$Time(?:%0(\d+)d)?\$",
                   lambda m: ("%0" + m.group(1) + "d") % time_val
                   if m.group(1) else str(time_val), u)
    if number is not None:
        u = re.sub(r"\$Number(?:%0(\d+)d)?\$",
                   lambda m: ("%0" + m.group(1) + "d") % number
                   if m.group(1) else str(number), u)
    u = u.replace("$$", "$")
    base = track["base"]
    if not u.startswith("http"):
        if u.startswith("/"):
            m = re.match(r"(https?://[^/]+)", base)
            u = (m.group(1) if m else "") + u
        else:
            u = base.rsplit("/", 1)[0] + "/" + u
    if track["token"] and "fastly_token" not in u:
        u += ("&" if "?" in u else "?") + "fastly_token=" + track["token"]
    return u


_SEG_TLS = threading.local()  # one persistent keep-alive connection per fetcher thread


def _seg_drop():
    """Throw the thread's persistent connection away: after a cut body, a refused
    status or any transport trouble it isn't trustworthy for the next segment."""
    c = getattr(_SEG_TLS, "conn", None)
    if c is not None:
        try:
            c.close()
        except Exception:
            pass
    _SEG_TLS.conn = None
    _SEG_TLS.host = None


def _seg_open(url, headers, timeout):
    """A GET response via the thread's persistent keep-alive connection when the
    plain path can serve one (https, direct or through an http/s proxy with
    CONNECT), else open_site's fresh connection. -> (response, connection-or-None).
    The caller closes the response; the connection is only reused after a clean,
    complete read - the caller calls _seg_drop() after anything else."""
    p = proxy_for(url)
    m = re.match(r"https://([^/?#]+)(.*)", url)
    http_proxy = None
    if p:
        mp = re.match(r"https?://([^/:?#]+)(?::(\d+))?", str(p).strip())
        if not mp:  # socks/odd shapes ride open_site (PySocks), not a raw tunnel
            return open_site(urllib.request.Request(url, headers=headers), timeout=timeout), None
        http_proxy = (mp.group(1), int(mp.group(2) or 80))
    if not m:
        return open_site(urllib.request.Request(url, headers=headers), timeout=timeout), None
    host, path = m.group(1), m.group(2) or "/"
    conn = getattr(_SEG_TLS, "conn", None)
    if conn is not None and getattr(_SEG_TLS, "host", None) != host:
        _seg_drop()  # a different host answers through a different tunnel/connection
        conn = None
    if conn is None:
        try:
            if http_proxy:
                conn = http.client.HTTPSConnection(http_proxy[0], http_proxy[1], timeout=timeout)
                conn.set_tunnel(host, 443)
            else:
                conn = http.client.HTTPSConnection(host, 443, timeout=timeout)
        except Exception:
            return open_site(urllib.request.Request(url, headers=headers), timeout=timeout), None
        _SEG_TLS.conn = conn
        _SEG_TLS.host = host
    try:
        conn.request("GET", path, headers=headers)
        r = conn.getresponse()
    except (http.client.HTTPException, OSError, urllib.error.URLError):
        _seg_drop()  # a dead connection is exactly what a fresh handshake fixes
        raise
    return r, conn


def _fetch_bytes(url, referer, timeout=60, log=None, keepalive=False):
    """GET the whole body, surviving the mid-connection cuts CDNs hand out (TVNZ+'s
    origin truncates roughly every third response - IncompleteRead, SSL EOF). A cut
    body resumes with a Range request from where it stopped, so a rough patch costs
    a few tail fetches instead of full restarts that invite more throttling. A 403 -
    the CDN's short refusal waves on a busy edge - rides the same retries; a 404 is
    a real answer and comes straight back. Each retry is announced through |log|
    when the caller passes one, so a long rough patch never looks like a hang.
    |keepalive| (the segment fetchers): ride a per-thread keep-alive connection -
    a whole episode is hundreds of segments and a fresh TCP+TLS handshake each was
    the app's biggest wall-clock tax. The connection is only reused after a clean,
    complete read; anything else drops it and the retry loop does the same dance
    as before."""
    base = {"User-Agent": BROWSER_UA, "Referer": referer}
    buf = bytearray()
    last = None
    for attempt in range(8):
        try:
            h = dict(base)
            if buf:
                h["Range"] = "bytes=%d-" % len(buf)
            if keepalive:
                ctx = _seg_open(url, h, timeout)[0]
            else:
                ctx = open_site(urllib.request.Request(url, headers=h), timeout=timeout)
            code, expected = None, None
            with ctx as r:
                code = getattr(r, "status", None) or 200
                if code >= 400:  # the same answer urlopen would have raised
                    raise urllib.error.HTTPError(
                        url, code, str(getattr(r, "reason", "") or ("HTTP %d" % code)),
                        r.headers, None)
                if code != 206:  # a fresh 200 replaces whatever partial data sat here
                    buf = bytearray()
                cl = r.headers.get("Content-Length") if r.headers else None
                expected = len(buf) + int(cl) if cl and cl.isdigit() else None
                while True:
                    try:
                        piece = r.read(65536)
                    except http.client.IncompleteRead as e:
                        buf += e.partial or b""
                        raise
                    if not piece:
                        break
                    buf += piece
            if code is None or code >= 400 or not (expected is None or len(buf) >= expected):
                _seg_drop()  # refused, cut or short: don't trust the connection again
            if expected is None or len(buf) >= expected:
                return bytes(buf)
            last = http.client.IncompleteRead(bytes(buf), expected - len(buf))
        except urllib.error.HTTPError as e:
            _seg_drop()
            if e.code == 416 and buf:  # "range past the end": we hold the whole body
                return bytes(buf)
            if e.code != 403:  # a missing segment is a real answer - let the caller see it
                raise
            last = e  # a 403 is the CDN's short refusal wave on a busy edge - ride it out
        except (http.client.HTTPException, urllib.error.URLError, OSError) as e:
            _seg_drop()
            last = e
        if attempt < 7:
            if log:
                if isinstance(last, urllib.error.HTTPError):
                    log("The CDN refused the fetch (%s) - retrying (try %d of 8)."
                        % (last.code, attempt + 2))
                elif buf:
                    log("The CDN cut the fetch at %d bytes - resuming from there "
                        "(try %d of 8)." % (len(buf), attempt + 2))
                else:
                    log("The fetch didn't come through - retrying (try %d of 8)."
                        % (attempt + 2))
            time.sleep(1.0 + attempt)
    raise last


def _init_track(data, want=b"encv"):
    """The encrypted track an init segment sets up: (track id, iv size, tenc kid hex).

    |want| picks the sample entry: b"encv" (video) or b"enca" (audio). The KID
    comes back exactly as the tenc box carries it (which some writers get wrong;
    7plus writes 0 for the iv size and a shifted kid there) - callers trust the
    licence's key ids over it.
    """
    moov = _child(data, 0, len(data), b"moov")
    if not moov:
        raise ValueError("no moov box in the stream's init data")
    for tk in _boxes(data, moov.body, moov.end):
        if tk.type != b"trak":
            continue
        mdia = _child(data, tk.body, tk.end, b"mdia")
        minf = _child(data, mdia.body, mdia.end, b"minf") if mdia else None
        stbl = _child(data, minf.body, minf.end, b"stbl") if minf else None
        stsd = _child(data, stbl.body, stbl.end, b"stsd") if stbl else None
        if not stsd:
            continue
        for en in _boxes(data, stsd.body + 8, stsd.end):
            if data[en.start + 4:en.start + 8] != want:
                continue
            sinf = _find_box_in(data, en.body, en.end, b"sinf", must=b"schi")
            if not sinf:
                break
            schi = _child(data, sinf.body, sinf.end, b"schi")
            tenc = _child(data, schi.body, schi.end, b"tenc") if schi else None
            if not tenc:
                break
            tkhd = _child(data, tk.body, tk.end, b"tkhd")
            track = struct.unpack(">I", data[tkhd.body + 12:tkhd.body + 16])[0] if tkhd else 0
            body = data[tenc.body:tenc.end]
            return track, body[5], (body[6:22].hex() if body[6:22] else None)
    raise ValueError("the stream's init data carries no encrypted %s track"
                     % ("video" if want == b"encv" else "audio"))


def _clear_init(data):
    """Un-encrypt an init segment in place: every encv/enca sample entry renamed to
    the original fourcc its frma box names (avc1, mp4a, ...) and the sinf box
    dropped, so decrypted samples read as a normal clear stream. Ancestor box
    sizes are fixed up; everything else stays byte-identical."""
    out = bytearray(data)
    while True:
        hit = None
        moov = _child(out, 0, len(out), b"moov")
        if not moov:
            return bytes(out)
        for tk in _boxes(out, moov.body, moov.end):
            if tk.type != b"trak" or hit:
                continue
            mdia = _child(out, tk.body, tk.end, b"mdia")
            minf = _child(out, mdia.body, mdia.end, b"minf") if mdia else None
            stbl = _child(out, minf.body, minf.end, b"stbl") if minf else None
            stsd = _child(out, stbl.body, stbl.end, b"stsd") if stbl else None
            if not stsd:
                continue
            for en in _boxes(out, stsd.body + 8, stsd.end):
                nm = out[en.start + 4:en.start + 8]
                if nm not in (b"encv", b"enca"):
                    continue
                sinf = _find_box_in(out, en.body, en.end, b"sinf", must=b"schi")
                if sinf:
                    hit = ([moov, tk, mdia, minf, stbl, stsd], en, sinf, nm)
                    break
        if not hit:
            return bytes(out)
        chain, en, sinf, nm = hit
        frma = _child(out, sinf.body, sinf.end, b"frma")
        fresh = bytes(out[frma.body:frma.body + 4]) if frma and frma.end - frma.body >= 4 \
            else (b"avc1" if nm == b"encv" else b"mp4a")
        delta = sinf.end - sinf.start
        del out[sinf.start:sinf.end]
        out[en.start:en.start + 4] = struct.pack(
            ">I", struct.unpack(">I", out[en.start:en.start + 4])[0] - delta)
        out[en.start + 4:en.start + 8] = fresh
        for bx in chain:  # every one of them starts before the sinf box
            out[bx.start:bx.start + 4] = struct.pack(
                ">I", struct.unpack(">I", out[bx.start:bx.start + 4])[0] - delta)


def _segment_samples(data, track_id, iv_size):
    """All samples of one media segment: [(offset, size, iv, subs)], the offset into
    |data|. None when the segment doesn't parse. Follows the proven parser
    (docs/cdm_sample.py): senc's per-sample IV size is auto-detected - the right
    parse lands exactly on the senc box end (7plus's tenc reports iv_size 0) -
    and the trun sizes must add up to the mdat payload."""
    out = []
    for bx in _boxes(data, 0, len(data)):
        if bx.type != b"moof":
            continue
        traf = _child(data, bx.body, bx.end, b"traf")
        tfhd = _child(data, traf.body, traf.end, b"tfhd") if traf else None
        if not tfhd:
            return None
        if struct.unpack(">I", data[tfhd.body + 4:tfhd.body + 8])[0] != track_id:
            continue
        trun = _child(data, traf.body, traf.end, b"trun")
        if not trun:
            return None
        fl = struct.unpack(">I", data[trun.body:trun.body + 4])[0] & 0xFFFFFF
        n = struct.unpack(">I", data[trun.body + 4:trun.body + 8])[0]
        p = trun.body + 8
        doff = 0
        if fl & 0x1:
            doff = struct.unpack(">i", data[p:p + 4])[0]
            p += 4
        if fl & 0x4:
            p += 4
        sizes = []
        for _ in range(n):
            if fl & 0x100:
                p += 4
            if fl & 0x200:
                sizes.append(struct.unpack(">I", data[p:p + 4])[0])
                p += 4
            if fl & 0x400:
                p += 4
            if fl & 0x800:
                p += 4
        senc = _child(data, traf.body, traf.end, b"senc")
        mdat = _child(data, bx.end, len(data), b"mdat")
        if not senc or not mdat or not sizes:
            return None
        sf = struct.unpack(">I", data[senc.body:senc.body + 4])[0] & 0xFFFFFF
        sn = struct.unpack(">I", data[senc.body + 4:senc.body + 8])[0]
        entries = None
        # auto-detect the per-sample IV size: the correct parse lands exactly on
        # the end of the senc box (7plus's tenc reports iv_size 0, useless as-is)
        for cand in tuple(t for t in (iv_size, 8, 16) if t):
            if entries is not None:
                break
            p2, trial, ok = senc.body + 8, [], True
            for _ in range(sn):
                iv = data[p2:p2 + cand]
                p2 += cand
                subs = None
                if sf & 0x2:
                    if p2 + 2 > senc.end:
                        ok = False
                        break
                    cnt = struct.unpack(">H", data[p2:p2 + 2])[0]
                    p2 += 2
                    subs = []
                    for _ in range(cnt):
                        if p2 + 6 > senc.end:
                            ok = False
                            break
                        c = struct.unpack(">H", data[p2:p2 + 2])[0]
                        pr = struct.unpack(">I", data[p2 + 2:p2 + 6])[0]
                        subs.append((c, pr))
                        p2 += 6
                if not ok:
                    break
                trial.append((iv, subs))
            if ok and trial and p2 == senc.end:
                entries = trial
        if entries is None or sum(sizes) != mdat.end - mdat.body:
            return None
        off = bx.start + doff
        for size, (iv, subs) in zip(sizes, entries):
            out.append((off, size, iv, subs))
            off += size
    return out


def _cdm_decrypt(cdm, host, kid, sample, iv, subs, seq=0):
    """One encrypted sample through the hosted CDM (vtable 9). Returns the plaintext
    bytes, or raises. The CDM handles the subsample clear runs and the AES-CTR
    itself - the raw content key never leaves it (proven: docs/cdm_hosted_keyscan.py).

    Two quirks of the hosted browser CDMs (found on TVNZ+, where they killed every
    full title at a seemingly random segment while short downloads passed): any
    subsample list with MORE THAN ONE entry is refused outright (kNoKey), and a
    single-entry list with clear bytes is refused whenever the clear lead starts
    with an Annex-B start-code shape (00 00 01 xx / 00 00 00 01 - in practice every
    video sample whose first NAL is 256-511 bytes). The cure is free: decrypt just
    the encrypted run as a standalone (0, enc) call - a shape the CDM never
    refuses - and splice the untouched clear lead back in front. The CDM's CTR
    counter restarts at the encrypted run either way, so the splice is
    byte-identical to the natural decrypt (validated live on 2156 samples,
    including every refused one; mux + full ffmpeg decode clean)."""
    if subs and len(subs) == 1 and subs[0][0] and subs[0][1]:
        clear, enc = subs[0]
        return sample[:clear] + _cdm_decrypt(cdm, host, kid, sample[clear:], iv,
                                             [(0, enc)], seq)
    return _cdm_decrypt_raw(cdm, host, kid, sample, iv, subs or [(0, len(sample))],
                            seq)


def _cdm_decrypt_raw(cdm, host, kid, sample, iv, ranges, seq=0):
    """The vtable 9 decrypt itself - |ranges| is the already-normalized subsample
    list (a (clear, encrypted) pair per entry; no subsample table means the whole
    sample is encrypted)."""
    store = {}
    db_addr, _keep = _decrypted_block(store)
    sbuf = (c_ubyte * len(sample)).from_buffer_copy(sample)
    kbuf = (c_ubyte * 16).from_buffer_copy(kid)
    ivbuf = (c_ubyte * len(iv)).from_buffer_copy(iv)
    subarr = (_Subsample * len(ranges))(*[_Subsample(int(c), int(p)) for c, p in ranges])
    ib = _InputBuffer()
    ib.data = cast(sbuf, c_void_p)
    ib.data_size = len(sample)
    ib.scheme = 1  # cenc
    ib.key_id = cast(kbuf, c_void_p)
    ib.key_id_size = 16
    ib.iv = cast(ivbuf, c_void_p)
    ib.iv_size = len(iv)
    ib.subsamples = cast(subarr, c_void_p)
    ib.num_subsamples = len(ranges)
    ib.crypt = ib.skip = 0
    ib.timestamp = seq * 1000
    st = _vt_call(cdm, 9, c_uint, [c_void_p, c_void_p, c_void_p],
                  cdm, cast(addressof(ib), c_void_p), c_void_p(db_addr))
    buf_addr = store.get("buffer")
    state = _buffer_state(host, buf_addr) if st == 0 and buf_addr else None
    if not state:
        raise RuntimeError("the CDM refused to decrypt a sample (status %s, kid %s, "
                           "%d bytes, iv %d, %d subs)"
                           % (st, kid.hex(), len(sample), len(iv), len(ranges)))
    size = int(state.get("size") or 0)
    plain = ctypes.string_at(cast(state["block"], c_void_p), size or state["cap"])
    host.objects.pop(buf_addr, None)  # one Allocate per sample - don't hoard them
    if len(plain) != len(sample):
        raise RuntimeError("the CDM decrypted a sample to the wrong size (%d != %d)"
                           % (len(plain), len(sample)))
    return plain


def _main_video_track(vids):
    """The video adaptation set to download: the one whose best rendition is the
    tallest. TVNZ+ splits its ladder across two 'main' sets - the SD rungs and
    the HD ones - so the first video set isn't necessarily the good one."""
    return max(vids, key=lambda t: max(r[1] for r in t["reps"]))


def _pssh_kids(init_data):
    """The key ids a Widevine pssh box asks for, as hex - the manifest's
    cenc:default_KIDs when the box was built from them, the packager's own
    otherwise. The CDM session holds a key for every id the box carries."""
    out, pos = [], 0
    try:
        while pos + 32 <= len(init_data):
            (size,) = struct.unpack(">I", init_data[pos:pos + 4])
            if size < 32 or pos + size > len(init_data) \
                    or init_data[pos + 4:pos + 8] != b"pssh":
                break
            (dlen,) = struct.unpack(">I", init_data[pos + 28:pos + 32])
            data = init_data[pos + 32:min(pos + 32 + dlen, pos + size, len(init_data))]
            q = 0
            while q + 18 <= len(data):
                if data[q] == 0x12 and data[q + 1] == 16:
                    kid = data[q + 2:q + 18].hex()
                    if kid not in out:
                        out.append(kid)
                    q += 18
                else:
                    break
            pos += size
    except Exception:
        pass
    return out


def _track_key_id(tenc_kid, granted, fallback):
    """Which of the licence's granted keys belongs to a track.

    The tenc kid the init segment carries can sit a couple of bytes off (7plus writes
    a shifted one) or ride an odd two-byte header (TVNZ+'s 2026 manifests), and one
    title can carry several keys (TVNZ+ gives its video and audio streams different
    key ids), so match the licence's granted key ids against the id the box does
    carry and fall back to the first granted key when nothing fits."""
    clean = (tenc_kid or "").replace("-", "").lower()
    for k in granted:
        if not isinstance(k, str) or len(k) != 32:
            continue
        if k == clean or (len(clean) >= 4 and k.startswith(clean[4:])):
            return bytes.fromhex(k)
    return fallback


def _segment_retry_wait(e):
    """How long the segment fetcher waits before its next whole-fetch try. A 403
    is the CDN edge refusing the exit IP for a while (TVNZ+'s edge does it after
    a burst), and a connection-level failure - SSL EOF, the reset OpenSSL reports
    as the odd "[Errno 2] No such file or directory", a hung-up body - is the
    tunnel in one of its fits. Both get real patience; a definitive HTTP answer
    (a 404, say) only needs a breath."""
    if isinstance(e, urllib.error.HTTPError):
        return 20.0 if e.code == 403 else 3.0
    if isinstance(e, (urllib.error.URLError, http.client.HTTPException, OSError)):
        return 20.0
    return 3.0


def _decrypt_segment(body, track_id, iv_size, kid, cdm, host, kind, n,
                     refetch=None, log=None, tries=3):
    """Parse one media segment's samples and decrypt them in place, returning the
    clear bytes. The CDN sometimes hands over a complete-but-corrupt body that only
    falls over at decryption (the CDM answers status 2 on a perfectly good key), so
    a refusal or a parse failure costs a clean refetch and another try."""
    for dtry in range(tries):
        samples = _segment_samples(body, track_id, iv_size)
        if not samples:
            if refetch is None or dtry == tries - 1:
                raise RuntimeError("the %s stream's segment %d didn't parse as "
                                   "encrypted fMP4" % (kind, n))
            if log:
                log("The %s stream's segment %d didn't parse as encrypted fMP4 - "
                    "refetching it cleanly (try %d of %d)."
                    % (kind, n, dtry + 2, tries))
            body = refetch()
            continue
        buf = bytearray(body)
        try:
            for i, (off, size, iv, subs) in enumerate(samples):
                if size and iv:
                    buf[off:off + size] = _cdm_decrypt(cdm, host, kid,
                                                       bytes(buf[off:off + size]),
                                                       iv, subs, i)
            return bytes(buf)
        except RuntimeError as e:
            if refetch is None or dtry == tries - 1:
                raise
            if log:
                log("The %s stream's segment %d didn't decrypt (%s) - refetching "
                    "it cleanly (try %d of %d)."
                    % (kind, n, e, dtry + 2, tries))
            body = refetch()
    raise RuntimeError("the %s stream's segment %d never decrypted" % (kind, n))


# ---- the built-in downloader: fetch, decrypt and stitch the segments -------------
# The whole protected download for one episode: pick the tracks, pull segments
# in parallel, decrypt each in memory and let N_m3u8DL-RE stitch and mux them.

def frag_threads(o):
    """How many segments the hosted route fetches at once: the Fragments
    option, which until now only sized the external downloaders."""
    try:
        return max(1, int(str(o.get("frags") or 4).strip()))
    except ValueError:
        return 4


def pick_audio_track(auds, prefer_ad=False, log=None):
    """Which audio adaptation set gets downloaded: the show's own sound. TVNZ+ lists
    its audio-description service first, so the description track is skipped unless
    the preference says otherwise - described audio is that track's whole point."""
    mains = [t for t in auds if t.get("role") != "description"]
    descs = [t for t in auds if t.get("role") == "description"]
    if prefer_ad and descs:
        if log:
            log("Downloading the audio-description track (you asked for described audio).")
        return descs[0]
    if prefer_ad and log:
        log("No audio-description track on this one - the main sound it is.")
    return (mains or auds)[0]


def order_audio_tracks(auds, prefer_ad=False, all_audio=False):
    """The audio adaptation sets a download carries, in mux order. One set - the
    show's own sound, or the described one when the preference asks - unless the
    all-audio preference is on, when every set comes along: the show's own sound
    first (it stays the default track), the description services after it."""
    if not all_audio:
        return [pick_audio_track(auds, prefer_ad=prefer_ad)]
    mains = [t for t in auds if t.get("role") != "description"]
    descs = [t for t in auds if t.get("role") == "description"]
    ordered = mains + descs
    return ordered or list(auds)


def nm_protected_args(nm, src, work, o, keys_file=None, proxy=None, heights=(),
                      cap=0, ff=None):
    """The device route's full N_m3u8DL-RE argument list.

    --auto-select takes the best of every type and it ignores
    --select-video/--select-audio (proved against N_m3u8DL-RE 20260628: those
    only apply without it), so it is steered with DROPS instead: a quality cap
    drops the taller renditions, and TVNZ+'s audio-description service rides
    role=description (the manifest lists it before the show's own sound), so
    the description track is dropped by role and the main programme audio gets
    muxed - unless the audio-description preference is on, when the drop is
    left out and the description track is what auto-select picks first. A drop
    that matches nothing changes nothing, so manifests without roles or extra
    renditions behave exactly as before. The all-audio preference replaces
    --auto-select with explicit selectors instead: best video, every audio
    adaptation set (the show's own sound keeps riding role=description-less),
    and the mkvmerge tail keeps them all as tracks.
    """
    args = [nm, src, "--save-dir", work, "--save-name", "video", "--tmp-dir",
            os.path.join(work, "tmp"), "--no-log", "--no-ansi-color",
            "--disable-update-check", "--thread-count", o.get("frags") or "4",
            "--download-retry-count", "10", "--sub-format", "SRT"]
    above = [h for h in sorted(heights or []) if cap and h > cap]
    if above:
        args += ["--drop-video", "res=x(%s):for=all" % "|".join(str(h) for h in above)]
    if o.get("allaudio"):
        args += ["-sv", "best", "-sa", "all"]
    else:
        args += ["--auto-select"]
        if not o.get("audiodesc"):
            args += ["--drop-audio", "role=description:for=all"]
    if o.get("rate", "").strip():
        args += ["--max-speed", o["rate"].strip()]
    if ff:
        args += ["--ffmpeg-binary-path", ff]
    if keys_file:
        args += ["--decryption-engine", "FFMPEG", "--key-text-file", keys_file]
    if proxy:
        args += ["--use-system-proxy", "false", "--custom-proxy", proxy]
    return args


def _audio_lang_args(atracks):
    """Language tags for the hosted merge's audio outputs, one per audio track in
    order, taken from the manifest's own lang= attribute ('en-AU' rides as 'en';
    ffmpeg converts to the ISO form mp4 wants). No tag where the manifest doesn't
    say - the all-audio preference can carry community-language tracks."""
    out = []
    for i, t in enumerate(atracks or []):
        lang = (t.get("lang") or "").split("-", 1)[0].strip().lower()
        if lang and lang != "und":
            out += ["-metadata:s:a:%d" % i, "language=" + lang]
    return out


def hosted_download(pssh_b64, licence_url, manifest_url, mpd_text, page_url, work,
                    best=0, log=None, status=None, should_stop=None, *, limit=0,
                    extra_headers=None, threads=4, prefer_ad=False, all_audio=False):
    """Download + decrypt a protected DASH title with the user's own browser Widevine.

    Hosts the newest installed widevinecdm.dll in this process, lets it sign the
    licence exchange with its Google-certified identity (a static .wvd can't -
    the licence service verifies the signature), then fetches the manifest's
    init + media segments itself and decrypts every sample through the CDM (its
    content keys never leave it). The clear streams are written to the work dir
    and remuxed by ffmpeg into a normal video.mp4, so the usual mux takes over.
    Returns [video.mp4] on success, None on any failure - the caller then falls
    back to the .wvd device route. |limit| caps the segments per track (tests).
    """
    log = log or (lambda m: None)

    def done(msg):
        log("%s" % msg)

    host = None

    def trace_tail():
        for line in (host.trace[-14:] if host else []):
            log("  cdm: %s" % line)

    def stopped():
        try:
            return bool(should_stop and should_stop())
        except Exception:
            return False

    if not IS_WIN or not pssh_b64 or not licence_url:
        return None
    ffmpeg = tool_path("ffmpeg")
    if not ffmpeg:
        return None
    tracks = _mpd_tracks(manifest_url, mpd_text)
    if not tracks:
        return None
    vids = [t for t in tracks["tracks"] if t["kind"] == "video"]
    auds = [t for t in tracks["tracks"] if t["kind"] == "audio"]
    if not vids or not auds:
        return None
    vtrack = _main_video_track(vids)

    def seg_count(t):
        if t.get("times"):
            return len(t["times"])
        if not t["segdur"] or not t["timescale"]:
            return 0
        total = int(round(tracks["duration"] * t["timescale"]))
        return max(1, -(-total // t["segdur"]))

    atracks = [t for t in order_audio_tracks(auds, prefer_ad=prefer_ad, all_audio=all_audio)
               if seg_count(t)]
    if len(atracks) > 1:
        log("Keeping every audio track the site offers (%d of them)." % len(atracks))
    vcands = sorted(vtrack["reps"], key=lambda r: (-r[1], -r[2]))
    if best:
        vrep = next((r for r in vcands if r[1] <= best), vcands[-1])
    else:
        vrep = vcands[0]

    vcount = seg_count(vtrack)
    acounts = [seg_count(t) for t in atracks]
    if not vcount or not acounts:
        return None
    if limit:
        vcount = min(vcount, limit)
        acounts = [min(c, limit) for c in acounts]
    sources = cdm_sources()
    if not sources:
        return None
    label, dll_path = sources[0]

    try:
        with _cdm_init_lock:  # module init is once-per-process; the downloads themselves overlap
            if dll_path not in _cdm_dlls:
                _cdm_dlls[dll_path] = ctypes.CDLL(dll_path)
            dll = _cdm_dlls[dll_path]
            if not _cdm_module_ready[0]:
                dll.InitializeCdmModule_4()
                _cdm_module_ready[0] = True
            dll.CreateCdmInstance.restype = c_void_p
            dll.CreateCdmInstance.argtypes = [c_int, c_char_p, c_uint, c_void_p, c_void_p]
    except Exception:
        return None  # a broken CDM install costs this route, not the download
    storage = None
    cdm = None
    vfrag = None
    afrags = []
    merged = None
    ok = False
    try:
        log("Trying your installed browser's Widevine (%s widevinecdm): it signs the "
            "licence and decrypts the stream itself ..." % label)
        storage = tempfile.mkdtemp(prefix="rr-cdm-")
        import base64
        init_data = base64.b64decode(pssh_b64)
        asked = _pssh_kids(init_data)
        origin = (origin_of(page_url) or "https://7plus.com.au/").rstrip("/")
        headers = {"Content-Type": "application/octet-stream", "User-Agent": BROWSER_UA,
                   "Origin": origin, "Referer": origin + "/"}
        headers.update(extra_headers or {})
        deadline = time.time() + 120

        host = _BrowserCdmHost(storage)
        get_host = CFUNCTYPE(c_void_p, c_int, c_void_p)(host.get_cdm_host)
        for ver in (11, 12, 10):  # 11: the layout every step here is proven against
            cdm = dll.CreateCdmInstance(ver, b"com.widevine.alpha", 18, get_host, None)
            if cdm:
                break
        if not cdm:
            done("The browser's Widevine CDM refused to start, so its route is out.")
            return None
        host.cdm = c_void_p(cdm)
        _vt_call(cdm, 0, None, [c_void_p, c_bool, c_bool, c_bool], cdm, True, True, False)
        while host.initialized is None and time.time() < deadline:
            host.event.wait(0.5)
            host.event.clear()
        if host.initialized is not True:
            done("The browser's Widevine CDM didn't initialise (it may be busy).")
            return None

        # service certificate first: the CDM signs against the server's certificate
        promise = 1
        try:
            cert_body = _post_licence(licence_url, b"\x08\x04", headers,
                                      tries=5, wait=2.0, log=log)[0]
        except Exception:
            cert_body = None  # the route can proceed without the server cert
        cert = _signedmsg_cert(cert_body) if cert_body else None
        if cert:
            promise += 1
            buf = (c_ubyte * len(cert)).from_buffer_copy(cert)
            _vt_call(cdm, 2, None, [c_void_p, c_uint, c_void_p, c_uint],
                     cdm, promise, cast(buf, c_void_p), len(cert))
            t0 = time.time()
            while time.time() - t0 < 10:
                host.event.wait(0.5)
                host.event.clear()
                with host.lock:
                    if any(p == promise for p, *_ in host.rejects):
                        break
                    if promise in host.resolved:
                        break

        # create the session; CDM headers reordered InitDataType across versions,
        # so probe the orderings live (temporary sessions first: nothing written back)
        init = (c_ubyte * len(init_data)).from_buffer_copy(init_data)
        won = None
        for itype, stype, why in ((0, 0, "cenc"), (1, 0, "cenc-old"),
                                  (0, 1, "cenc/persistent"), (1, 1, "cenc-old/persistent")):
            promise += 1
            _vt_call(cdm, 3, None, [c_void_p, c_uint, c_uint, c_uint, c_void_p, c_uint],
                     cdm, promise, stype, itype, cast(init, c_void_p), len(init_data))
            t0, got = time.time(), False
            while time.time() - t0 < 10:
                host.event.wait(0.5)
                host.event.clear()
                with host.lock:
                    if any(p == promise for p, *_ in host.rejects):
                        break
                    if host.messages:
                        got = True
                        break
            if got:
                won = why
                break
        if not won:
            done("The browser's Widevine CDM wouldn't take the stream's protection init data.")
            trace_tail()
            return None

        # answer the CDM's messages: certificate requests, the licence challenge,
        # and any individualization (via Google's provisioning endpoint)
        while time.time() < deadline:
            host.event.wait(0.5)
            host.event.clear()
            with host.lock:
                msgs, host.messages = host.messages, []
            for sid, mtype, msg in msgs:
                try:
                    if mtype == host.MSG_INDIVIDUALIZATION:
                        body = _post(_CDM_PROVISION_URL, msg,
                                     {"Content-Type": "application/octet-stream",
                                      "User-Agent": BROWSER_UA})
                        if not body:
                            body = _post_licence(licence_url, msg, headers,
                                                 tries=5, wait=2.0, log=log)[0]
                    else:
                        body = _post_licence(licence_url, msg, headers,
                                             tries=5, wait=2.0, log=log)[0]
                except Exception as e:
                    done("The licence server didn't answer the browser's request (%s)." % e)
                    return None
                if not body:
                    done("The licence server didn't answer the browser's request.")
                    return None
                resp = (c_ubyte * len(body)).from_buffer_copy(body)
                promise += 1  # fresh promise: the previous one is already resolved
                _vt_call(cdm, 5, None, [c_void_p, c_uint, c_char_p, c_uint, c_void_p, c_uint],
                         cdm, promise, sid.encode("utf-8"), len(sid),
                         cast(resp, c_void_p), len(body))
            if host.keys_ok:
                break
        if not host.keys_ok:
            done("The browser's Widevine signed the request but no keys came back.")
            trace_tail()
            return None
        if not host.key_ids:
            done("The licence came back without any content keys.")
            return None
        done("Your browser's Widevine (%s) signed the licence - decrypting the "
             "stream with it." % label)
        kid = bytes.fromhex(host.key_ids[0])  # the licence's key id is the one that decrypts

        # ---- the segments: fetch, parse, decrypt every sample, write clear fMP4 ----
        v_init = _fetch_bytes(_dash_url(vtrack, vrep[0]), origin + "/", log=done)
        vinfo = _init_track(v_init, b"encv")
        # the licence grants every key the box asked for, but the CDM's keys-change
        # list only ever reads its first entry back cleanly - so the ids the box
        # itself carries count as granted too
        pool = list(host.key_ids) + [k for k in asked if k not in host.key_ids]
        v_kid = _track_key_id(vinfo[2], pool, kid)
        plan = [(os.path.join(work, "video.hfrag.mp4"), v_init, vinfo, vtrack, vrep[0],
                 vcount, v_kid, "video")]
        for ai, at in enumerate(atracks):
            arep = max(at["reps"], key=lambda r: r[2])
            a_init = _fetch_bytes(_dash_url(at, arep[0]), origin + "/", log=done)
            ainfo = _init_track(a_init, b"enca")
            a_kid = _track_key_id(ainfo[2], pool, kid)
            name = "audio.hfrag.mp4" if ai == 0 else "audio%d.hfrag.mp4" % (ai + 1)
            plan.append((os.path.join(work, name), a_init, ainfo, at, arep[0],
                         acounts[ai], a_kid, "audio"))
        for _, _, info, _, _, _, _, kind in plan:
            tkid = (info[2] or "").replace("-", "").lower()
            if tkid and tkid != kid.hex():
                done("Note: the %s stream's key id is %s but the licence granted %s."
                     % (kind, tkid, kid.hex()))
        vfrag = plan[0][0]
        afrags = [p[0] for p in plan[1:]]
        marks, run = [], 0
        for p in plan:
            marks.append((run, p[5], p[7]))
            run += p[5]
        total = float(run)
        done_n = [0]

        def prog():
            if status:
                n = done_n[0]
                # the video's segments come first, then each audio track's in
                # turn - named the way the N_m3u8DL-RE route does, so the row
                # says what is downloading instead of a bare "Downloading"
                for start, count, kind in marks:
                    if n <= start + count:
                        status("Downloading %s %d/%d" % (kind, n - start, count),
                               pct="%.1f%%" % (100.0 * n / total))
                        break

        for frag, raw, info, track, rid, count, t_kid, _kind in plan:
            with open(frag, "wb") as f:
                f.write(_clear_init(raw))
                pending = queue.Queue(maxsize=8)
                got, cv = {}, threading.Condition()

                def fetcher(pend=pending, results=got, cond=cv, trk=track, r_id=rid):
                    while True:
                        n = pend.get()
                        if n is None:
                            break
                        b = None
                        for try2 in range(3):  # the tunnel cuts long bodies often
                            try:                # enough that one more whole-fetch
                                if trk.get("times"):  # spin is worth it
                                    url = _dash_url(trk, r_id, time_val=trk["times"][n])
                                else:
                                    url = _dash_url(trk, r_id, trk["start"] + n)
                                b = _fetch_bytes(url, origin + "/", timeout=90,
                                                 log=done, keepalive=True)
                                break
                            except Exception as e:
                                b = e
                                if try2 < 2:
                                    done("The %s stream's segment fetch didn't "
                                         "answer (%s) - trying the whole fetch "
                                         "again." % (trk["kind"], e))
                                    time.sleep(_segment_retry_wait(e))
                        with cond:
                            results[n] = b
                            cond.notify_all()

                # not `threads = ...`: the pool must not rebind the int the next
                # track's max(1, threads) reads - that compare crashed every
                # browser-CDM download the moment its video track finished
                # ("'>' not supported between instances of 'list' and 'int'")
                pool = [threading.Thread(target=fetcher, daemon=True)
                        for _ in range(max(1, threads))]
                for th in pool:
                    th.start()
                try:
                    for n in range(count):
                        if stopped():
                            return None
                        pending.put(n)  # blocks at maxsize: prefetch stays bounded
                        with cv:
                            end = time.time() + 600  # a segment may need several
                            while n not in got and time.time() < end:  # retried fetches
                                if stopped():
                                    return None
                                cv.wait(1.0)
                            r = got.pop(n, None)
                        if r is None:
                            raise RuntimeError("the %s stream's segment %d didn't arrive"
                                               % (track["kind"], n))
                        if isinstance(r, Exception):
                            if n >= count - 1 and isinstance(r, urllib.error.HTTPError) \
                                    and getattr(r, "code", 0) == 404:
                                break  # the CDN says the stream ends here
                            raise RuntimeError("the %s stream's segment %d didn't download "
                                               "(%s)" % (track["kind"], n, r))
                        def refetch(n=n):
                            if track.get("times"):
                                url = _dash_url(track, rid, time_val=track["times"][n])
                            else:
                                url = _dash_url(track, rid, track["start"] + n)
                            return _fetch_bytes(url, origin + "/", timeout=90, log=done,
                                                keepalive=True)
                        f.write(_decrypt_segment(r, info[0], info[1], t_kid, cdm, host,
                                                 track["kind"], n, refetch, log=done))
                        done_n[0] += 1
                        prog()
                finally:
                    for th in pool:
                        pending.put(None)

        merged = os.path.join(work, "video.mp4")
        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", vfrag]
        for frag in afrags:
            cmd += ["-i", frag]
        if len(afrags) > 1:
            # every audio track rides along - ffmpeg's default stream pick would
            # keep a single audio stream, so each input's audio is named
            cmd += ["-map", "0:v:0"]
            for i in range(len(afrags)):
                cmd += ["-map", "%d:a:0" % (i + 1)]
        r = subprocess.run(cmd + ["-c", "copy"] + _audio_lang_args(atracks) + [merged],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=1800, creationflags=NO_WINDOW)
        if r.returncode != 0 or not os.path.isfile(merged) or os.path.getsize(merged) < 4096:
            raise RuntimeError("ffmpeg couldn't merge the decrypted streams: %s"
                               % ((r.stderr.strip().splitlines() or ["?"])[-1]))
        ok = True
        done("Downloaded and decrypted with your browser's Widevine (%s)." % label)
        return [merged]
    except Exception as e:
        try:
            done("The browser route didn't work: %s" % e)
            if host:
                trace_tail()
        except Exception:
            pass
        return None
    finally:
        try:
            if cdm and host:
                with host.lock:
                    host.closing = True
                for tmr in list(host.timers):
                    tmr.cancel()
                sid = host.session_id or ""
                if sid:
                    _vt_call(cdm, 6, None, [c_void_p, c_uint, c_char_p, c_uint],
                             cdm, 99, sid.encode("utf-8"), len(sid))
                _vt_call(cdm, 19, None, [c_void_p], cdm)  # Destroy
        except Exception:
            pass
        for p in [vfrag] + afrags:
            if p:
                try:
                    os.remove(p)
                except OSError:
                    pass
        if not ok and merged:
            try:
                os.remove(merged)
            except OSError:
                pass
        if storage:
            shutil.rmtree(storage, ignore_errors=True)


def hosted_download_retry(args, kw=None, attempts=3, wait=30, log=None, stop=None,
                          clear=None, weather=False, status=None):
    """hosted_download with one more net around the whole download.

    The browser-CDM route is the only DRM route an install without a .wvd device
    file has, and its per-segment nets, generous as they are, were still spent by
    one long CDN stall (7plus: segment 769 of a full title died with "The read
    operation timed out" after every retry - and then no route could finish the
    episode at all). So the whole download gets more spins: a rough patch costs
    minutes, not the episode. |args|/|kw| are hosted_download's arguments;
    -> its result. The spins sit 30s apart: TVNZ+'s edge 403s an exit IP for a
    stretch after a burst of segment requests, and squeezing the attempts
    together just spends licences inside the same weather. With |weather| the
    spin asks the manifest whether the site has settled first (weather-aware
    retries), which replaces the blind sleep with a capped calm-wait."""
    kw = dict(kw or {})
    probe_url = args[2] if isinstance(args, (list, tuple)) and len(args) > 2 else None
    for n in range(attempts):
        if stop and stop():
            return None
        if n:
            if clear:
                clear()
            if log:
                log("Trying the whole browser-DRM download again (attempt %d of %d)."
                    % (n + 1, attempts))
        got = hosted_download(*args, **kw)
        if got:
            return got
        if n < attempts - 1 and wait:
            if weather and probe_url:
                wait_site_calm("", probe_url, status=status, stop=stop, log=log,
                               cap=WEATHER_SPIN_CAP)
            else:
                time.sleep(wait)
    return None


# ---- the slice crawler: the third bite of the cherry ------------------------------
# When the device route and the hosted route have both lost to the site's
# weather, the 256 KiB slice crawl that landed Taskmaster NZ S07E10 (12-09/12-10,
# docs\_brute_tvnz.py: whole-segment transfers kept dying, audio-sized ones never
# did, and every segment fetched in 256 KiB slices landed - 230 of them, zero
# failures) runs as a route of its own, so a storm costs minutes instead of the
# episode. It never signs a licence of its own: the keys the routes above it
# banked are the ones it decrypts with.

CRAWL_CHUNK = 262144  # 256 KiB per request - the size that rode the tunnel out


def _fetch_slice(url, referer, dst, chunk=CRAWL_CHUNK, tries=14, should_stop=None,
                 log=None):
    """One segment, fetched in |chunk|-sized Range slices streamed straight to
    disk: a cut banks the bytes it delivered, and every request is short-lived
    like the audio-sized requests that never get cut. The half-fetched segment
    waits beside its destination as <dst>.part, so a restart resumes it.
    _fetch_bytes' bounded-range sibling (same opener, same 403 patience).
    -> True when the segment is complete on disk."""
    part = dst + ".part"
    base = {"User-Agent": BROWSER_UA, "Referer": referer}
    last = None
    for attempt in range(tries):
        if should_stop and should_stop():
            return False
        try:
            size = os.path.getsize(part) if os.path.exists(part) else 0
            headers = dict(base)
            headers["Range"] = "bytes=%d-%d" % (size, size + chunk - 1)
            with open_site(urllib.request.Request(url, headers=headers), timeout=45) as r:
                status = getattr(r, "status", None) or 200
                total = None
                cr = (r.headers.get("Content-Range") or "") if r.headers else ""
                if "/" in cr:
                    tail = cr.rsplit("/", 1)[-1]
                    if tail.isdigit():
                        total = int(tail)
                got = 0
                # a 206 continues the part; a 200 means the Range was ignored -
                # the whole body follows, so the part starts over
                with open(part, "ab" if (status == 206 and size) else "wb") as f:
                    while True:
                        if should_stop and should_stop():
                            return False
                        piece = r.read(1 << 16)
                        if not piece:
                            break
                        f.write(piece)  # banked even if the cut comes now
                        got += len(piece)
            size = os.path.getsize(part)
            if status == 200 or (total and size >= total):
                os.replace(part, dst)
                return True
            if got < chunk:
                # a clean short slice: confirm with an open-ended range - a 416
                # says the part already holds the whole segment
                try:
                    h = dict(base)
                    h["Range"] = "bytes=%d-" % size
                    with open_site(urllib.request.Request(url, headers=h), timeout=45) as r2:
                        st2 = getattr(r2, "status", None) or 200
                        with open(part, "ab" if st2 == 206 else "wb") as f2:
                            while True:
                                piece = r2.read(1 << 16)
                                if not piece:
                                    break
                                f2.write(piece)
                    continue  # more came - the next pass slices from the new size
                except urllib.error.HTTPError as e2:
                    if e2.code == 416:
                        os.replace(part, dst)
                        return True
                    last = e2
                    time.sleep(_segment_retry_wait(e2))
                except (http.client.HTTPException, urllib.error.URLError, OSError) as e2:
                    last = e2
                    time.sleep(_segment_retry_wait(e2))
            # a full slice received: if more remains, the next pass asks for it
        except urllib.error.HTTPError as e:
            if e.code == 416:  # range past the end - the part is whole
                if os.path.exists(part):
                    os.replace(part, dst)
                else:
                    open(dst, "wb").close()  # a 416 with nothing banked: an empty resource
                return True
            last = e
            time.sleep(_segment_retry_wait(e))
        except (http.client.HTTPException, urllib.error.URLError, OSError) as e:
            last = e
            time.sleep(_segment_retry_wait(e))
    if log:
        log("The CDN kept cutting this segment's slices%s - the crawl gave up on it."
            % (": %s" % last if last else ""))
    return False


def _slice_crawl(manifest_url, mpd_text, page_url, work, best=0, log=None,
                 status=None, should_stop=None, prefer_ad=False,
                 chunk=CRAWL_CHUNK):
    """The slice crawler as a route: both downloader routes lost to the site's
    weather, so the manifest's video and audio segments are fetched in 256 KiB
    slices into their own work subdir (resume across restarts), concatenated,
    and decrypted with the keys the routes above banked - ffmpeg's job, the same
    decrypt the .wvd device route hands over. Row phases say exactly what is
    crawling. -> [work\\video.mp4] on success, None on any skip or failure."""
    log = log or (lambda t: None)

    def say(msg):
        log(msg)
        return msg

    tracks = _mpd_tracks(manifest_url, mpd_text)
    if not tracks:
        return None
    vids = [t for t in tracks["tracks"] if t["kind"] == "video"]
    auds = [t for t in tracks["tracks"] if t["kind"] == "audio"]
    if not vids or not auds:
        return None
    ffmpeg = tool_path("ffmpeg")
    if not ffmpeg:
        say("No ffmpeg for the slice crawler's decrypt - the download stays lost.")
        return None
    vtrack = _main_video_track(vids)
    atrack = pick_audio_track(auds, prefer_ad=prefer_ad, log=log)
    vcands = sorted(vtrack["reps"], key=lambda r: (-r[1], -r[2]))
    vrep = next((r for r in vcands if r[1] <= best), vcands[-1]) if best else vcands[0]
    arep = max(atrack["reps"], key=lambda r: r[2])

    def seg_count(t):
        if t.get("times"):
            return len(t["times"])
        if not t["segdur"] or not t["timescale"]:
            return 0
        total = int(round(tracks["duration"] * t["timescale"]))
        return max(1, -(-total // t["segdur"]))

    vcount, acount = seg_count(vtrack), seg_count(atrack)
    if not vcount or not acount:
        return None
    origin = (origin_of(page_url) or "").rstrip("/")
    if not origin:
        return None
    referer = origin + "/"

    # the keys: banked by the routes above (a grant lands in the cache the
    # moment widevine_keys wins one) - the crawler never signs a licence itself
    try:
        cache = _load_json(_keys_cache_file(), {}) or {}
    except Exception:
        cache = {}
    crawl = os.path.join(work, "crawl")
    picked = []
    for track, rep, want, init_name in ((vtrack, vrep[0], b"encv", "video"),
                                        (atrack, arep[0], b"enca", "audio")):
        tdir = os.path.join(crawl, init_name)
        os.makedirs(tdir, exist_ok=True)
        ipath = os.path.join(tdir, "init.mp4")
        if os.path.exists(ipath):  # a restart picks the init up where it left it
            with open(ipath, "rb") as f:
                init = f.read()
        else:
            try:
                init = _fetch_bytes(_dash_url(track, rep), referer=referer)
            except Exception as e:
                say("The slice crawler couldn't read the %s stream's init segment (%s)."
                    % (init_name, e))
                return None
            with open(ipath, "wb") as f:
                f.write(init)
        try:
            info = _init_track(init, want)
        except ValueError:
            info = (0, 0, None)  # a clear stream: nothing to decrypt, no key needed
        except Exception as e:
            say("The slice crawler couldn't read the %s stream's init segment (%s)."
                % (init_name, e))
            return None
        match = _track_key_id(info[2], list(cache), None) if info[2] else None
        kid = match.hex() if match else None  # the cache is keyed by the hex id
        key = (cache.get(kid) or {}).get("key") if kid else None
        if info[2] and not key:
            say("No keys banked for the slice crawler (the %s stream's key id isn't "
                "in the cache) - the download stays lost." % init_name)
            return None
        picked.append((track, rep, key, init_name, tdir))

    say("Both downloaders lost to the site's weather - trying the slow steady way.")
    total = float(vcount + acount)
    done_n = [0]

    def prog(kind, count, n):
        if status:
            pct = 100.0 * done_n[0] / total if total else 0.0
            status("Crawling segments %s %d/%d" % (kind, n, count),
                   pct="%.1f%%" % pct, speed="", eta="")

    for track, rep, _key, name, tdir in picked:
        count = vcount if name == "video" else acount
        prog(name, count, 0)
        for n in range(count):
            if should_stop and should_stop():
                return None
            dst = os.path.join(tdir, "seg_%06d.m4s" % n)
            if not os.path.exists(dst):
                if track.get("times"):
                    url = _dash_url(track, rep, time_val=track["times"][n])
                else:
                    url = _dash_url(track, rep, track["start"] + n)
                if not _fetch_slice(url, referer, dst, chunk=chunk,
                                    should_stop=should_stop):
                    say("The slice crawler lost a %s segment - the download stays "
                        "lost." % name)
                    return None
            done_n[0] += 1
            prog(name, count, n + 1)

    # concatenate init + segments per track, then the device route's decrypt tail:
    # ffmpeg takes one -decryption_key per encrypted input and writes the finished
    # file where the usual mux tail expects it
    args = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
    for _track, _rep, key, name, tdir in picked:
        enc = os.path.join(crawl, "%s_enc.mp4" % name)
        with open(enc, "wb") as out:
            for f in ["init.mp4"] + sorted(f for f in os.listdir(tdir)
                                           if f.startswith("seg_")):
                with open(os.path.join(tdir, f), "rb") as src:
                    shutil.copyfileobj(src, out, 1 << 22)
        if key:
            args += ["-decryption_key", key]
        args += ["-i", enc]
    merged = os.path.join(work, "video.mp4")
    args += ["-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
             "-movflags", "+faststart", merged]
    try:
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=1800, creationflags=NO_WINDOW)
    except Exception as e:
        say("The slice crawler's decrypt didn't run (%s)." % e)
        return None
    if r.returncode != 0 or not os.path.isfile(merged) or os.path.getsize(merged) < 4096:
        say("The slice crawler's decrypt didn't come off (%s)."
            % ((r.stderr.strip().splitlines() or ["?"])[-1]))
        return None
    for _track, _rep, _key, name, tdir in picked:  # the crawl's scratch: spent
        shutil.rmtree(os.path.join(crawl, name), ignore_errors=True)
        try:
            os.remove(os.path.join(crawl, "%s_enc.mp4" % name))
        except OSError:
            pass
    try:
        os.rmdir(crawl)
    except OSError:
        pass
    log("The slice crawler landed it: %d video and %d audio segments, decrypted "
        "with the banked keys." % (vcount, acount))
    return [merged]


# ---- DASH subtitles: WebVTT in the manifest, .srt on disk ------------------------
# Captions arrive as WebVTT inside the DASH manifest (or the playback response);
# they're parsed to cues and stamped out as .srt sidecars the mux can embed.

def fetch_text_tracks(tracks, work, ffmpeg, log, page_url=None):
    """Save a playback response's captions as subs.<lang>.srt files the mux can embed."""
    saved = []
    for t in tracks or []:
        if not isinstance(t, dict):
            continue
        kind = str(t.get("kind") or "").lower()
        label = str(t.get("label") or "")
        if kind in ("metadata", "chapters") or "thumbnail" in label.lower():
            continue  # sprite/marker tracks, not captions
        u = t.get("src") or t.get("url")
        if not u:
            continue
        lang = str(t.get("srclang") or "").split("-")[0].lower()
        if not re.fullmatch(r"[a-z]{2,3}", lang or ""):
            lang = label.lower() if re.fullmatch(r"[a-z]{2,3}", label.lower()) else "en"
        forced = "forced" in (label + " " + kind).lower()
        vtt = os.path.join(work, "subs.%s%s.vtt" % (lang, ".forced" if forced else ""))
        try:
            req = urllib.request.Request(u, headers={"User-Agent": BROWSER_UA,
                                                     "Referer": origin_of(page_url)
                                                     or "https://7plus.com.au/"})
            with open_site(req, timeout=30) as r:
                content = r.read()
        except Exception as e:
            log("The %s caption couldn't be fetched: %s" % (lang, e))
            continue
        with open(vtt, "wb") as fh:
            fh.write(content)
        srt = vtt[:-4] + ".srt"
        p = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", vtt, srt],
                           capture_output=True, text=True, creationflags=NO_WINDOW)
        os.remove(vtt)
        if p.returncode == 0 and os.path.isfile(srt) and srt_cues(srt):
            saved.append(srt)
        elif os.path.isfile(srt):
            os.remove(srt)
    return saved


def _srt_stamp(ms):
    """Milliseconds as an SRT timestamp (00:00:04,200)."""
    ms = max(0, int(ms))
    h, r = divmod(ms, 3600000)
    m, r = divmod(r, 60000)
    s, ms = divmod(r, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def _wvtt_cues(data):
    """Cues out of a concatenated MP4-WebVTT (wvtt) text track - the shape DASH
    manifests carry captions in (TVNZ+ serves them this way). The init's mdhd
    sets the timescale; each moof's traf carries the sample table (tfhd's
    default_sample_size covers truns that list no sizes, and tfdt's base is
    64-bit and absolute - segments may jump); the samples in the mdat that
    follows are plain boxes: vttc holds a cue's text, vtte ends one, and a
    vttc repeating the cue's text just keeps it on screen.
    -> [(start_ms, end_ms, text)]"""
    timescale = 600
    for bx in _boxes(data, 0, len(data)):
        if bx.type != b"moov":
            continue
        for tk in _boxes(data, bx.body, bx.end):
            if tk.type != b"trak":
                continue
            mdia = _child(data, tk.body, tk.end, b"mdia")
            mdhd = _child(data, mdia.body, mdia.end, b"mdhd") if mdia else None
            if mdhd:
                at = mdhd.body + (20 if data[mdhd.body] else 12)
                timescale = struct.unpack(">I", data[at:at + 4])[0] or timescale
                break
    cues = []  # (start, end, text) in timescale units
    pending = None  # [start, text]
    last = 0
    stash = None
    for bx in _boxes(data, 0, len(data)):
        if bx.type == b"moof":
            base = default_dur = default_size = None
            samples = []
            for tr in _boxes(data, bx.body, bx.end):
                if tr.type != b"traf":
                    continue
                for hd in _boxes(data, tr.body, tr.end):
                    if hd.type == b"tfhd":
                        flags = struct.unpack(">I", data[hd.body:hd.body + 4])[0] & 0xFFFFFF
                        p = hd.body + 8  # past version/flags and track_id
                        if flags & 0x1:
                            p += 8
                        if flags & 0x2:
                            p += 4
                        if flags & 0x8:
                            default_dur = struct.unpack(">I", data[p:p + 4])[0]
                            p += 4
                        if flags & 0x10:
                            default_size = struct.unpack(">I", data[p:p + 4])[0]
                            p += 4
                    elif hd.type == b"tfdt":
                        base = struct.unpack(">Q", data[hd.body + 4:hd.body + 12])[0] \
                            if data[hd.body] \
                            else struct.unpack(">I", data[hd.body + 4:hd.body + 8])[0]
                    elif hd.type == b"trun":
                        flags = struct.unpack(">I", data[hd.body:hd.body + 4])[0] & 0xFFFFFF
                        count = struct.unpack(">I", data[hd.body + 4:hd.body + 8])[0]
                        p = hd.body + 8
                        if flags & 0x1:
                            p += 4
                        if flags & 0x4:
                            p += 4
                        for _ in range(count):
                            dur = size = None
                            if flags & 0x100:
                                dur = struct.unpack(">I", data[p:p + 4])[0]
                                p += 4
                            if flags & 0x200:
                                size = struct.unpack(">I", data[p:p + 4])[0]
                                p += 4
                            if flags & 0x400:
                                p += 4
                            if flags & 0x800:
                                p += 4
                            samples.append((size if size is not None else default_size,
                                            dur if dur is not None else default_dur))
            if base is not None and samples:
                stash = (base, samples)
        elif bx.type == b"mdat" and stash:
            base, samples = stash
            stash = None
            at = bx.body
            cursor = base
            for size, dur in samples:
                chunk = data[at:at + (size or 0)]
                at += size or 0
                kind = chunk[4:8]
                if kind == b"vttc":
                    text = b""
                    io = 8  # the sample is the vttc box itself; walk its inner boxes
                    while io + 8 <= len(chunk):
                        isz, inner = struct.unpack(">I4s", chunk[io:io + 8])
                        if isz < 8:
                            break
                        if inner == b"payl":
                            text += chunk[io + 8:io + isz]
                        io += isz
                    text = text.decode("utf-8", "replace")
                    if not pending or pending[1] != text:
                        if pending:
                            cues.append((pending[0], cursor, pending[1]))
                        pending = [cursor, text]
                elif kind == b"vtte" and pending:
                    cues.append((pending[0], cursor, pending[1]))
                    pending = None
                cursor += dur or 0
                last = cursor
    if pending:
        cues.append((pending[0], last, pending[1]))
    return [(a * 1000 // timescale, b * 1000 // timescale, t)
            for a, b, t in cues if t.strip()]


def fetch_dash_subs(mpd_url, mpd_text, work, log, referer, stop=None):
    """Captions off the DASH manifest when the playback data lists none (TVNZ+
    keeps its captions in a wvtt text track the playback JSON doesn't mention):
    pull the track the way the video was pulled - the init plus every timeline
    segment through _fetch_bytes - decode it with _wvtt_cues and save
    subs.<lang>.srt. -> the files saved"""
    tracks = _mpd_tracks(mpd_url, mpd_text)
    if not tracks:
        return []
    saved = []
    for t in [x for x in tracks["tracks"] if x["kind"] == "text"]:
        if not t["reps"]:
            continue
        rid = t["reps"][0][0]
        lang = (t.get("lang") or "en").split("-")[0].lower()
        if not re.fullmatch(r"[a-z]{2,3}", lang or ""):
            lang = "en"
        forced = t.get("role") == "forced"
        if t.get("times"):
            starts = list(t["times"])
            stamp = lambda at: _dash_url(t, rid, time_val=at)
        else:
            if not t["segdur"] or not t["timescale"]:
                continue
            total = int(round(tracks["duration"] * t["timescale"]))
            starts = [t["start"] + i for i in range(max(1, -(-total // t["segdur"])))]
            stamp = lambda at: _dash_url(t, rid, number=at)
        log("The %s captions live on the manifest itself - pulling %d segment(s) ..."
            % (lang, len(starts) + 1))
        try:
            data = bytearray(_fetch_bytes(_dash_url(t, rid), referer, log=log))
            for i, at in enumerate(starts):
                if stop and stop():
                    return []
                data += _fetch_bytes(stamp(at), referer, log=log)
                if (i + 1) % 100 == 0:
                    log("  captions: %d of %d segments." % (i + 1, len(starts)))
        except Exception as e:
            log("The manifest's caption track didn't come through: %s" % e)
            continue
        cues = _wvtt_cues(bytes(data))
        if not cues:
            log("The manifest's caption track carried no readable cues.")
            continue
        srt = os.path.join(work, "subs.%s%s.srt" % (lang, ".forced" if forced else ""))
        with open(srt, "w", encoding="utf-8") as f:
            for n, (a, b, text) in enumerate(cues, 1):
                f.write("%d\n%s --> %s\n%s\n" % (n, _srt_stamp(a), _srt_stamp(b), text))
        if srt_cues(srt):
            saved.append(srt)
        elif os.path.isfile(srt):
            os.remove(srt)
    return saved


# ---- already-downloaded archive and per-site engine choice -----------------------
# An episode's stable id decides whether it's already in the archive; the
# per-site engine table decides which downloader each site defaults to.

def archive_id(info):
    ek, vid = info.get("extractor_key") or info.get("extractor"), info.get("id")
    return ("%s %s" % (ek.lower(), vid)) if ek and vid else None


def in_archive(aid):
    try:
        with open(ARCHIVE_FILE, encoding="utf-8") as f:
            return aid in {l.strip() for l in f}
    except OSError:
        return False


def auto_assign_engines(log=lambda t: None):
    """Map custom builds dropped into bin/engines to their sites by file name (once each)."""
    if not os.path.isdir(ENGINE_DIR):
        return
    engines = load_engines()
    changed = False
    for site, name in list(engines.items()):  # repair: assigned to a stub or a broken copy
        if name and not engine_file_ok(os.path.join(ENGINE_DIR, os.path.basename(name))):
            log("Engine for %s ignored - %s isn't a working program (a macOS '._' file or a damaged copy)."
                % (site, name))
            del engines[site]
            changed = True
    used = set(engines.values())
    for name in sorted(os.listdir(ENGINE_DIR)):
        site = suggest_site(name)
        if name in used or not site or site in engines or not engine_file_ok(os.path.join(ENGINE_DIR, name)):
            continue
        engines[site] = name
        used.add(name)
        changed = True
        log("Engine auto-assigned: %s -> %s" % (site, name))
    if changed:
        try:
            save_engines(engines)
        except OSError:
            pass


# ------------------------------------------------------------- noisy warnings
# yt-dlp warnings that print on every run of a site and only worry people - App.log drops
# them from the window and the per-item report. (The protected route's UNPLAYABLE notice
# is filtered separately in _capture.)
NOISY_WARNINGS = ("Ignoring subtitle tracks found in the HLS manifest",)


def is_noisy_warning(text):
    return any(w in text for w in NOISY_WARNINGS)


# ------------------------------------------------------------- friendly errors
# yt-dlp's error text turned into one plain-English line for the Status column and the log.
# Checked in order; the first match wins.
FRIENDLY_ERRORS = (
    (r"invalid username/password", "10 didn't accept that email/password - check it in 'Sign in to a site' > 10"),
    (r"\[10play\].*(?:login required|log in)|login required to access this video",
     "10 needs your 10 email and password - press 'Sign in to a site' and choose 10"),
    (r"only available for registered users|login required|account credentials|needs a signed-in|"
     r"you need to log in|please log in|sign in to",
     "Needs you to be signed in - use 'Sign in to a site', then Retry"),
    (r"(?s)(?=.*\bwidevine)(?=.*http error 50[23]\b)",
     "The site's licence server is having a rough patch - wait a few minutes, then Retry"),
    (r"\bdrm\b|widevine|playready", "This one is protected, so it can't be downloaded"),
    (r"tvnz.*only plays in new zealand|tvnz.*wouldn't start this episode|40050151|20106",
     "TVNZ+ only plays in New Zealand - set up your NZ connection in Tools > 'Per-site proxies ...'"),
    (r"tvnz\+ needs a one-time sign-in|tvnz\+'s sign-in has run out|tvnz.*sign in again",
     "TVNZ+ needs a one-time sign-in - use 'Sign in to a site' > TVNZ+"),
    (r"video_not_found|geoblock",
     "ThreeNow says that episode isn't available from here - it may have left the service"),
    (r"not available from your location|geo.?restrict", "The site thinks you're overseas - see the log"),
    (r"http error 410", "The site has switched that address off (SBS: the SBS fix isn't loaded)"),
    (r"plutotv", "Pluto TV support in yt-dlp is broken right now - check the Plugins tab for a Pluto plugin"),
    (r"known to use drm", "This site protects everything, so it can't be downloaded"),
    (r"unsupported url", "That link isn't a downloadable page - paste an episode or season link"),
    (r"requested format is not available", "That quality isn't available - try Quality: Best"),
    (r"ffmpeg not found|ffprobe and ffmpeg not found|ffmpeg is not installed|ffmpeg is needed",
     "ffmpeg is missing - Settings > Tools & engines > Reinstall"),
    (r"could not find .*cookies|failed to decrypt with dpapi|could not copy chrome cookie|cookies database|"
     r"failed to load cookies",
     "Couldn't read the browser sign-in - close the browser, or use 'Sign in to a site'"),
    (r"certificate_verify_failed|certificate verify failed",
     "A security check was blocked (antivirus?) - see the log"),
    (r"no space left|errno 28|disk full|not enough space|low on space", "The save drive is full"),
    (r"permission denied|access is denied|errno 13", "Can't save there - pick another folder in Settings"),
    (r"http error 404|not found", "Not found - the episode may have expired or been removed"),
    (r"http error 429|too many requests", "The site is limiting you - wait a while, then Retry"),
    (r"http error 403|forbidden", "The site refused it - try Update yt-dlp, or sign in"),
    (r"http error 50[23]\b|\bbad gateway\b",
     "The site is having a rough patch on its end (bad gateway) - wait a few minutes, then Retry"),
    (r"timed out|timeout|connection reset|name resolution|getaddrinfo failed|network is unreachable|"
     r"connection refused|remote end closed",
     "Network problem - check the internet connection, then Retry"),
    (r"error while decoding|decoding error|error splitting the input|invalid nal unit",
     "The file doesn't decode cleanly - the download failed late."),
    (r"encoding failed|couldn't encode", "Re-encoding failed - see the log (the original was kept)"),
)


def friendly_error(lines):
    """Plain-English explanation of the first recognisable problem in these log lines, or None."""
    low = "\n".join(l for l in lines if l).lower()
    for pattern, message in FRIENDLY_ERRORS:
        if re.search(pattern, low):
            return message
    return None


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


# ------------------------------------------------------------ problem report
def tool_version(name):
    path = tool_path(name)
    if not path:
        return "not installed"
    if name == "SubtitleEdit":  # a window program: asking it for --version would open it
        try:
            ver = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "(Get-Item '%s').VersionInfo.ProductVersion" % path.replace("'", "''")],
                                 capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            ver = ""
        return scrub("SubtitleEdit %s   (%s)" % (ver or "installed", path))
    flag = "-version" if name.startswith("ffmpeg") else "" if name == "7zr" else "--version"
    try:
        out = subprocess.run([path] + ([flag] if flag else []), capture_output=True, text=True,
                             timeout=90 if name == "streamlink" else 30,
                             encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        first = ((out.stdout or out.stderr or "").strip().splitlines() or ["?"])[0]
        return scrub("%s   (%s)" % (first[:80], path))
    except (OSError, subprocess.SubprocessError) as e:
        return "error: %s" % e


def make_problem_report(queue_lines=(), item=None):
    """One zip with recent logs, the latest diagnostic and system details, in the Royal Ripper
    folder. Emails, tokens and the Windows user name are removed. Returns the zip's path.
    item: a failed queue item - its own full log goes in first, as failed-item.txt."""
    path = os.path.join(BASE_DIR, "RoyalRipper-problem-report-%s%s.zip" % (
        "item-" if item else "", time.strftime("%Y%m%d-%H%M%S")))
    info = ["%s v%s problem report - %s" % (APP_NAME, VERSION, time.strftime("%Y-%m-%d %H:%M")),
            "System: %s" % platform.platform(),
            "Python: %s%s" % (platform.python_version(), " (built exe)" if getattr(sys, "frozen", False) else ""),
            "Folder: %s" % scrub(BASE_DIR), "", "Tools:"]
    for name in ("yt-dlp", "ffmpeg", "N_m3u8DL-RE", "aria2c", "streamlink", "mkvmerge", "SubtitleEdit",
                 "7zr"):
        info.append("  %-12s %s" % (name, tool_version(name)))
    settings = load_settings()
    info += ["", "Settings:"] + ["  %s = %s" % (k, scrub(str(v))) for k, v in sorted(settings.items())]
    info += ["", "Site engines: %s" % (load_engines() or "none"),
             "Plugins: %s" % ([n for n, _, _ in installed_plugins()] or "none"),
             "", "Queue:"] + ["  " + scrub(l) for l in queue_lines]
    logs = sorted(glob.glob(os.path.join(LOG_DIR, "royalripper-*.txt")), key=os.path.getmtime)[-3:]
    diags = sorted(glob.glob(os.path.join(LOG_DIR, "diagnostic-*.txt")), key=os.path.getmtime)[-1:]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        if item:
            o = {k: v for k, v in (item.get("opts") or {}).items() if k not in ("extra",)}
            head = ["Failed item - %s v%s" % (APP_NAME, VERSION), "URL: %s" % item.get("url"),
                    "Status: %s" % item.get("shown", item.get("status")), "Title: %s" % item.get("title", ""),
                    "Options: %s" % json.dumps(o, sort_keys=True), "", "Everything logged for this item:", ""]
            z.writestr("failed-item.txt", scrub("\n".join(head + list(item.get("log") or ["(nothing logged)"])) + "\n"))
        z.writestr("system.txt", "\n".join(info) + "\n")
        for f in logs + diags:
            with open(f, encoding="utf-8", errors="replace") as fh:
                z.writestr(os.path.basename(f), scrub(fh.read()))
    return path


def show_in_folder(path):
    """Open the folder holding a file, with the file selected (Windows), else just the folder."""
    if IS_WIN and os.path.exists(path):
        try:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            return True
        except OSError:
            pass
    return open_path(os.path.dirname(path) if os.path.isfile(path) else path)


# ------------------------------------------------------------ re-encoding
# Off by default: streams are copied as they are (fastest, no quality loss). The CPU encoders
# work on every PC; the graphics-card ones only where the card and its driver support them,
# which detect_hardware() checks by actually test-encoding.
ENC_CODECS = ["H.264", "H.265 (HEVC)", "AV1"]
ENC_QUALITY = ["High", "Balanced", "Small"]
ENC_SPEED = ["Fast", "Balanced", "Smallest files"]
ENC_RESIZE = ["Keep", "1080p", "720p", "576p", "Upscale to 1080p"]
NFO_STYLES = ["Off", "Scene (text)", "Kodi / Jellyfin (XML)"]
MIN_QUALITIES = ["Off", "540p", "720p", "1080p"]
PARALLEL = ["1", "2", "3"]
ENC_AUDIO = ["Copy", "AAC 192k", "AAC 128k", "Opus 128k"]
GPU_VENDORS = ["NVIDIA", "AMD", "Intel"]
ENCODERS = {"CPU": ("libx264", "libx265", "libsvtav1"),
            "NVIDIA": ("h264_nvenc", "hevc_nvenc", "av1_nvenc"),
            "AMD": ("h264_amf", "hevc_amf", "av1_amf"),
            "Intel": ("h264_qsv", "hevc_qsv", "av1_qsv")}
QUALITY_VALUES = {  # High / Balanced / Small, in each encoder's own quality scale
    "libx264": (20, 23, 26), "libx265": (22, 26, 29), "libsvtav1": (28, 32, 36),
    "h264_nvenc": (21, 24, 28), "hevc_nvenc": (23, 27, 31), "av1_nvenc": (27, 31, 35),
    "h264_amf": (20, 23, 27), "hevc_amf": (22, 26, 30), "av1_amf": (26, 30, 34),
    "h264_qsv": (20, 24, 28), "hevc_qsv": (22, 26, 30), "av1_qsv": (26, 30, 34)}
VIDEO_EXTS = (".mkv", ".mp4", ".webm", ".m4v", ".mov", ".ts")


def _pick(options, value, default=0):
    return options.index(value) if value in options else default


def encoder_name(o, force_cpu=False):
    vendor = o.get("enc_vendor") if (o.get("enc_gpu") and not force_cpu) else "CPU"
    return ENCODERS.get(vendor, ENCODERS["CPU"])[_pick(ENC_CODECS, o.get("enc_codec"))]


def video_encode_args(enc, o):
    q = QUALITY_VALUES[enc][_pick(ENC_QUALITY, o.get("enc_quality"), 1)]
    sp = _pick(ENC_SPEED, o.get("enc_speed"))
    if enc in ("libx264", "libx265"):
        a = ["-c:v", enc, "-crf", str(q), "-preset", ("veryfast", "medium", "slow")[sp]]
        return a + (["-x265-params", "log-level=error"] if enc == "libx265" else [])
    if enc == "libsvtav1":
        return ["-c:v", enc, "-crf", str(q), "-preset", ("10", "8", "6")[sp]]
    if enc.endswith("_nvenc"):
        return ["-c:v", enc, "-rc", "vbr", "-cq", str(q), "-b:v", "0", "-preset", ("p2", "p4", "p6")[sp]]
    if enc.endswith("_amf"):
        return ["-c:v", enc, "-rc", "cqp", "-qp_i", str(q), "-qp_p", str(q),
                "-quality", ("speed", "balanced", "quality")[sp]]
    return ["-c:v", enc, "-global_quality", str(q), "-preset", ("veryfast", "medium", "slow")[sp]]


def audio_encode_args(o):
    return {"AAC 192k": ["-c:a", "aac", "-b:a", "192k"], "AAC 128k": ["-c:a", "aac", "-b:a", "128k"],
            "Opus 128k": ["-c:a", "libopus", "-b:a", "128k"]}.get(o.get("enc_audio"), ["-c:a", "copy"])


def resize_args(o):
    if o.get("enc_resize") == "Upscale to 1080p":
        # Lanczos upscale of anything under 1080 lines, plus light sharpening. It can't invent detail
        # that isn't in the 720p stream, but it looks cleaner on a 1080p/4K TV than the TV's own scaler.
        return ["-vf", "scale=-2:'max(1080,ih)':flags=lanczos,unsharp=5:5:0.5:5:5:0"]
    h = {"1080p": 1080, "720p": 720, "576p": 576}.get(o.get("enc_resize"))
    return ["-vf", "scale=-2:'min(%d,ih)'" % h] if h else []  # never upscale


def media_duration(path):
    probe = tool_path("ffprobe")
    if not probe:
        return None
    try:
        out = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                             capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW).stdout
        return float(out.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def encode_file(path, o, on_pct, set_proc, log, stopped=lambda: False):
    """Re-encode a downloaded video in place (the original is only replaced once the new file is
    complete). Falls back to the CPU if the graphics card refuses. Returns the encoder used."""
    ffmpeg = tool_path("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is needed for re-encoding")
    base, ext = os.path.splitext(path)
    tmp = base + ".mrenc" + ext
    dur = media_duration(path)

    def run(enc):
        a = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1",
             "-i", path, "-map", "0:v:0", "-map", "0:a?", "-map", "0:s?", "-map_metadata", "0",
             "-c", "copy"] + video_encode_args(enc, o) + resize_args(o) + audio_encode_args(o)
        if ext.lower() in (".mp4", ".m4v", ".mov"):
            a += ["-c:s", "mov_text", "-movflags", "+faststart"]
        a.append(tmp)
        p = popen(a)
        set_proc(p)
        tail = []
        for line in p.stdout:
            line = line.strip()
            if line.startswith(("out_time_us=", "out_time_ms=")) and dur:
                try:
                    on_pct(min(99.9, int(line.split("=", 1)[1]) / 1e6 / dur * 100))
                except ValueError:
                    pass
            elif line and "=" not in line:
                tail = (tail + [line])[-5:]
        return p.wait(), tail

    enc = encoder_name(o)
    code, tail = run(enc)
    if code != 0 and not stopped() and enc not in ENCODERS["CPU"]:
        log("The graphics card couldn't encode this one - using the CPU instead.")
        if tail:
            log("  (ffmpeg said: %s)" % tail[-1])
        enc = encoder_name(o, force_cpu=True)
        code, tail = run(enc)
    if code != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
        if os.path.exists(tmp):
            os.remove(tmp)
        if stopped():
            raise RuntimeError("stopped")
        raise RuntimeError("encoding failed: %s" % (tail[-1] if tail else "ffmpeg exit code %s" % code))
    os.replace(tmp, path)
    return enc


def test_encoder(ffmpeg, enc):
    """True if this encoder really works on this PC (hardware + driver), by encoding 5 frames."""
    try:
        p = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                            "color=c=black:s=256x256:d=0.5", "-frames:v", "5", "-c:v", enc, "-f", "null", "-"],
                           capture_output=True, timeout=60, creationflags=NO_WINDOW)
        return p.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def detect_hardware():
    """The CPU, graphics cards, and which encoders actually work here."""
    hw = {"cpu": "", "threads": os.cpu_count() or 1, "gpus": [], "works": {}}
    if IS_WIN:
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "'CPU:' + (Get-CimInstance Win32_Processor | Select-Object -First 1 -ExpandProperty Name); "
                 "Get-CimInstance Win32_VideoController | ForEach-Object { 'GPU:' + $_.Name }"],
                capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW).stdout
            for line in out.splitlines():
                if line.startswith("CPU:"):
                    hw["cpu"] = line[4:].strip()
                elif line.startswith("GPU:") and line[4:].strip():
                    hw["gpus"].append(line[4:].strip())
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            with open("/proc/cpuinfo") as f:
                hw["cpu"] = next((l.split(":", 1)[1].strip() for l in f if l.startswith("model name")), "")
        except OSError:
            pass
    hw["cpu"] = hw["cpu"] or platform.processor() or "unknown CPU"
    ffmpeg = tool_path("ffmpeg")
    for encs in ENCODERS.values():
        for enc in encs:
            hw["works"][enc] = bool(ffmpeg) and test_encoder(ffmpeg, enc)
    return hw


def recommend_encoder(hw):
    """(vendor or 'CPU', codec, explanation) - the best set-up that actually worked in the test."""
    w = hw["works"]
    for vendor, words in (("NVIDIA", ("nvidia", "geforce", "rtx", "quadro")), ("Intel", ("intel", "arc")),
                          ("AMD", ("amd", "radeon"))):
        h264, hevc, av1 = ENCODERS[vendor]
        card = next((g for g in hw["gpus"] if any(x in g.lower() for x in words)), vendor + " graphics")
        av1_note = (" It can also do AV1 (smaller still), but older TVs and some Plex apps can't play AV1."
                    if w.get(av1) else "")
        if w.get(hevc):
            return vendor, "H.265 (HEVC)", (
                "Recommended: your %s, H.265. Encoding on the card is many times faster than the CPU, and "
                "H.265 files are roughly half the size of H.264 at the same quality.%s Tick 'Use the graphics "
                "card' to use it." % (card, av1_note))
        if w.get(h264):
            return vendor, "H.264", ("Recommended: your %s, H.264 - fast, and plays on everything. Tick 'Use "
                                     "the graphics card' to use it." % card)
    if hw["threads"] >= 12 and w.get("libx265"):
        return "CPU", "H.265 (HEVC)", (
            "No graphics card encoder worked here, but your %d-thread CPU can manage H.265 at a reasonable "
            "speed, for files about half the size of H.264." % hw["threads"])
    return "CPU", "H.264", ("No graphics card encoder worked here. H.264 on the CPU at the Fast setting is "
                            "the quickest option that plays on everything.")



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
    try:
        with open(LOGINS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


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
    with open(LOGINS_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2)


def forget_login(site):
    d = load_logins()
    if d.pop(site, None) is not None:
        with open(LOGINS_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=2)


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
    return json.loads(fetch_text(url, headers=h, timeout=timeout))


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
    kinds = {"TV_SERIES": "tv-series", "SPORTS_SERIES": "tv-series", "NEWS_SERIES": "tv-series",
             "MOVIE": "movie", "TV_PROGRAM": "tv-program", "NEWS_PROGRAM": "tv-program", "SPORTS_PROGRAM": "tv-program"}
    out = []
    for d in data.get("items", []):
        kind = kinds.get(d.get("entityType"))
        if kind and d.get("slug") and d.get("title"):
            out.append((d["title"].strip(), "https://www.sbs.com.au/ondemand/%s/%s" % (kind, d["slug"])))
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


# ------------------------------------------------------------ .nfo files and thumbnails
SOURCE_TAGS = {"abc.net.au": ("ABC iView", "iVIEW"), "10.com.au": ("10", "TEN"), "sbs.com.au": ("SBS On Demand", "SBS"),
               "7plus.com.au": ("7plus", "7PLUS"), "9now.com.au": ("9Now", "9NOW"), "tubitv.com": ("Tubi", "TUBI"),
               "youtube.com": ("YouTube", "YT"), "youtu.be": ("YouTube", "YT")}


def probe_media(path):
    ffprobe = tool_path("ffprobe")
    if not ffprobe:
        return {}
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                           capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace",
                           creationflags=NO_WINDOW)
        return json.loads(r.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def srt_sidecar_target(path, lang):
    """Where a subtitle track's .srt sidecar lives: "Show [id].en.srt" next to the file.
    An unknown/unspecified language gets the plain name - players pick "Show.srt" up too."""
    stem = os.path.splitext(path)[0]
    lang = (lang or "").strip().lower()
    if lang in ("", "und"):
        return stem + ".srt"
    return "%s.%s.srt" % (stem, LANG2.get(lang, lang))


def write_srt_sidecars(path, log=lambda t: None):
    """One .srt per embedded subtitle track, written next to the finished file.

    Players without mov_text/WebVTT-in-mp4 support (Windows Movies & TV, WMP) show nothing
    for embedded subtitles even when the track carries the default flag - a sidecar file
    plays everywhere. Bitmap subtitle formats (PGS/DVB) can't be converted and are skipped
    with a note. -> number of sidecars written."""
    ffmpeg = tool_path("ffmpeg")
    if not ffmpeg or not os.path.isfile(path):
        return 0
    streams = [s for s in probe_media(path).get("streams", [])
               if s.get("codec_type") == "subtitle"]
    used, written = set(), 0
    for i, s in enumerate(streams):
        target = srt_sidecar_target(path, (s.get("tags") or {}).get("language"))
        if target in used:  # two tracks in one language: Show.en.srt, Show.en.2.srt
            base, k = target[:-4], 2
            while "%s.%d.srt" % (base, k) in used:
                k += 1
            target = "%s.%d.srt" % (base, k)
        used.add(target)
        try:
            r = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", path,
                                "-map", "0:s:%d" % i, "-c:s", "srt", target],
                               capture_output=True, text=True, timeout=120,
                               creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as e:
            log("Couldn't write %s: %s" % (os.path.basename(target), e))
            continue
        if os.path.isfile(target) and os.path.getsize(target) > 0:
            written += 1
            log("Wrote %s" % os.path.basename(target))
        else:
            detail = (r.stderr or "").strip().splitlines()
            log("Couldn't write %s%s" % (os.path.basename(target),
                                         ": " + detail[-1] if detail else " - ffmpeg wrote nothing"))
    return written


def _source_of(info):
    host = canonical_site(url_host(info.get("webpage_url") or ""))
    for site, names in SOURCE_TAGS.items():
        if host_matches(host, site):
            return names
    ek = info.get("extractor_key") or ""
    return (ek or "Web"), re.sub(r"[^A-Za-z0-9]", "", ek).upper()[:8] or "WEB"


def _codec_name(c):
    return {"h264": "H.264", "hevc": "H.265", "av1": "AV1", "vp9": "VP9", "mpeg2video": "MPEG-2", "aac": "AAC",
            "ac3": "DD", "eac3": "DDP", "opus": "Opus", "mp3": "MP3", "flac": "FLAC", "subrip": "SRT",
            "webvtt": "WebVTT", "mov_text": "TX3G", "ass": "ASS"}.get(c or "", (c or "?").upper())


def _channels(n):
    return {1: "1.0", 2: "2.0", 6: "5.1", 8: "7.1"}.get(n or 0, "%sch" % n if n else "")


def _lang(st):
    code = (st.get("tags") or {}).get("language", "")
    for two, three in LANG3.items():
        if code in (two, three):
            return LANG_NAMES.get(two, code)
    return {"eng": "English", "und": ""}.get(code, code)


def release_name(info, probe, audio=False):
    """Scene-style name, e.g. Bluey.S03E07.Pass.the.Parcel.1080p.iVIEW.WEB-DL.AAC2.0.H.264-RoyalRipper"""
    dot = lambda t: re.sub(r"\.+", ".", re.sub(r"[^A-Za-z0-9]+", ".", str(t))).strip(".")
    v = next((x for x in probe.get("streams", []) if x.get("codec_type") == "video"
              and not (x.get("disposition") or {}).get("attached_pic")), None)
    a = next((x for x in probe.get("streams", []) if x.get("codec_type") == "audio"), None)
    parts = []
    show, sn, en = info.get("series"), info.get("season_number"), info.get("episode_number")
    if show:
        parts.append(dot(show))
        if str(sn).isdigit() and str(en).isdigit():
            parts.append("S%02dE%02d" % (int(sn), int(en)))
        else:
            d = str(info.get("release_date") or info.get("upload_date") or "")
            if len(d) == 8:
                parts.append("%s.%s.%s" % (d[:4], d[4:6], d[6:]))
        ep = info.get("episode") or info.get("title")
        if ep and dot(ep).lower() != dot(show).lower():
            parts.append(dot(ep))
    else:
        parts.append(dot(info.get("title") or info.get("id") or "Untitled"))
        if info.get("release_year"):
            parts.append(str(info["release_year"]))
    src = _source_of(info)[1]
    if v and not audio:
        h = int(v.get("height") or 0)
        parts.append("%dp" % (2160 if h > 1440 else 1440 if h > 1080 else 1080 if h > 720 else 720 if h > 576 else 576 if h > 480 else h)
                     if h else "")
    parts += [src, "WEB-DL" if not audio else "WEB"]
    if a:
        parts.append(_codec_name(a.get("codec_name")) + (_channels(a.get("channels")) if not audio else ""))
    if v and not audio:
        parts.append(_codec_name(v.get("codec_name")))
    return ".".join(p for p in parts if p) + "-" + APP_ID


NFO_LOGO = r"""
        _____          ____  _
       |_   _|_ _  ___|  _ \(_)_ __
         | |/ _` |/ __| |_) | | '_ \
         | | (_| |\__ \  _ <| | |_) |
         |_|\__,_||___/_| \_\_| .__/
                              |_|
"""


def scene_nfo(path, info, probe, audio=False):
    w = 66
    line = lambda label, val: "  %-14s: %s" % (label, val) if val not in (None, "", []) else None
    rule = lambda title="": ("  -[ %s ]" % title).ljust(w, "-") if title else "  " + "-" * (w - 2)
    fmt = probe.get("format", {})
    out = [NFO_LOGO.rstrip("\n"), "", rule(), "  " + release_name(info, probe, audio), rule(), ""]
    show, sn, en = info.get("series"), info.get("season_number"), info.get("episode_number")
    d = str(info.get("release_date") or info.get("upload_date") or "")
    aired = "%s-%s-%s" % (d[:4], d[4:6], d[6:]) if len(d) == 8 else ""
    out += [x for x in (line("Title", info.get("episode") or info.get("title")), line("Show", show),
                        line("Season", sn if str(sn).isdigit() else None), line("Episode", en if str(en).isdigit() else None),
                        line("Aired", aired), line("Genre", ", ".join(info.get("genres") or info.get("categories") or [])),
                        line("Rating", ("M" if info.get("age_limit") == 15 else "MA15+" if info.get("age_limit") == 16 else
                                        "R18+" if (info.get("age_limit") or 0) >= 18 else None)),
                        line("Source", "%s (%s)" % (_source_of(info)[0], "WEB" if audio else "WEB-DL")),
                        line("Link", info.get("webpage_url"))) if x]
    secs = float(fmt.get("duration") or info.get("duration") or 0)
    size = os.path.getsize(path) if os.path.isfile(path) else 0
    out += ["", rule("FILE"), line("Name", os.path.basename(path)),
            line("Size", "%.2f GB (%s bytes)" % (size / 1024 ** 3, format(size, ",")) if size > 1024 ** 3 else
                 "%.1f MB (%s bytes)" % (size / 1024 ** 2, format(size, ","))),
            line("Runtime", "%dh %02dm %02ds" % (secs // 3600, secs % 3600 // 60, secs % 60) if secs >= 3600 else
                 "%dm %02ds" % (secs // 60, secs % 60) if secs else None),
            line("Container", (fmt.get("format_long_name") or "").split(" / ")[0] or os.path.splitext(path)[1][1:].upper()),
            line("Bitrate", "%d kb/s" % (int(fmt["bit_rate"]) // 1000) if str(fmt.get("bit_rate", "")).isdigit() else None)]
    vids = [x for x in probe.get("streams", []) if x.get("codec_type") == "video"
            and not (x.get("disposition") or {}).get("attached_pic")]
    for v in vids[:1]:
        fps = v.get("avg_frame_rate") or v.get("r_frame_rate") or "0/1"
        try:
            num, den = (int(x) for x in fps.split("/"))
            fps = ("%.3f" % (num / den)).rstrip("0").rstrip(".") if den else ""
        except ValueError:
            fps = ""
        br = v.get("bit_rate") or (v.get("tags") or {}).get("BPS")
        out += ["", rule("VIDEO"), line("Format", _codec_name(v.get("codec_name")) + (" (%s)" % v["profile"] if v.get("profile") else "")),
                line("Resolution", "%sx%s" % (v.get("width"), v.get("height"))),
                line("Frame rate", "%s fps" % fps if fps else None),
                line("Bitrate", "%d kb/s" % (int(br) // 1000) if str(br or "").isdigit() else None),
                line("Aspect", v.get("display_aspect_ratio"))]
    auds = [x for x in probe.get("streams", []) if x.get("codec_type") == "audio"]
    if auds:
        out += ["", rule("AUDIO")]
        for n, a in enumerate(auds, 1):
            br = a.get("bit_rate") or (a.get("tags") or {}).get("BPS")
            out.append(line("#%d" % n, " ".join(x for x in (_codec_name(a.get("codec_name")), _channels(a.get("channels")),
                                                            "%d kb/s" % (int(br) // 1000) if str(br or "").isdigit() else "",
                                                            "%s Hz" % a["sample_rate"] if a.get("sample_rate") else "",
                                                            _lang(a)) if x)))
    subs = [x for x in probe.get("streams", []) if x.get("codec_type") == "subtitle"]
    side = sorted(f for f in os.listdir(os.path.dirname(path) or ".")
                  if f.startswith(os.path.splitext(os.path.basename(path))[0] + ".") and f.lower().endswith((".srt", ".vtt", ".ass")))
    if subs or side:
        out += ["", rule("SUBTITLES")]
        for n, st in enumerate(subs, 1):
            forced = (st.get("disposition") or {}).get("forced")
            out.append(line("#%d" % n, " ".join(x for x in (_lang(st) or "Unknown", "(%s)" % _codec_name(st.get("codec_name")),
                                                            "[forced]" if forced else "") if x)))
        for f in side:
            out.append(line("External", f))
    desc = (info.get("description") or "").strip()
    if desc:
        import textwrap
        out += ["", rule("PLOT")] + ["  " + l for l in textwrap.wrap(re.sub(r"\s+", " ", desc), w - 4)]
    out += ["", rule(), "  Ripped %s with %s v%s (yt-dlp + ffmpeg)" % (time.strftime("%Y-%m-%d"), APP_NAME, VERSION), rule(), ""]
    return "\r\n".join(x for x in out if x is not None)


def kodi_nfo(path, info, probe):
    from xml.sax.saxutils import escape
    e = lambda tag, val: "  <%s>%s</%s>" % (tag, escape(str(val)), tag) if val not in (None, "", []) else None
    d = str(info.get("release_date") or info.get("upload_date") or "")
    aired = "%s-%s-%s" % (d[:4], d[4:6], d[6:]) if len(d) == 8 else ""
    secs = float((probe.get("format") or {}).get("duration") or info.get("duration") or 0)
    episode = bool(info.get("series"))
    root = "episodedetails" if episode else "movie"
    rows = [e("title", info.get("episode") or info.get("title")),
            e("showtitle", info.get("series")) if episode else None,
            e("season", info.get("season_number")) if episode else None,
            e("episode", info.get("episode_number")) if episode else None,
            e("plot", (info.get("description") or "").strip()),
            e("aired" if episode else "premiered", aired),
            e("year", info.get("release_year") or (d[:4] if d else "")) if not episode else None,
            e("runtime", int(round(secs / 60)) if secs else None),
            e("studio", _source_of(info)[0]),
            ('  <uniqueid type="%s" default="true">%s</uniqueid>' % (escape(_source_of(info)[1].lower()), escape(str(info["id"])))
             if info.get("id") else None)]
    rows += [e("genre", g) for g in (info.get("genres") or [])]
    if os.path.isfile(os.path.splitext(path)[0] + ".jpg"):
        rows.append(e("thumb", os.path.basename(os.path.splitext(path)[0] + ".jpg")))
    return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<%s>\n%s\n</%s>\n' % (
        root, "\n".join(r for r in rows if r), root)


def write_nfo(path, info, style, log=lambda t: None):
    """Write <file>.nfo next to a finished download. style: one of NFO_STYLES."""
    if style == "Off" or not os.path.isfile(path):
        return None
    audio = path.lower().endswith(AUDIO_EXTS + (".flac", ".wav"))
    if style.startswith("Kodi") and audio:
        return None
    probe = probe_media(path)
    text = kodi_nfo(path, info, probe) if style.startswith("Kodi") else scene_nfo(path, info, probe, audio)
    out = os.path.splitext(path)[0] + ".nfo"
    try:
        with open(out, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return out
    except OSError as e:
        log("Couldn't write %s: %s" % (os.path.basename(out), e))
        return None


def save_thumbnail(url, dest, log=lambda t: None):
    """Download a thumbnail picture to dest (.jpg), converting it if the site sent another format."""
    if not url or os.path.exists(dest):
        return None
    tmp = dest + ".download"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
        with open_site(req, timeout=30) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        with open(tmp, "rb") as f:
            is_jpeg = f.read(3) == b"\xff\xd8\xff"
        if is_jpeg:
            os.replace(tmp, dest)
        else:
            ffmpeg = tool_path("ffmpeg")
            if not ffmpeg:
                raise RuntimeError("needs ffmpeg to convert it")
            subprocess.run([ffmpeg, "-y", "-v", "error", "-i", tmp, "-frames:v", "1", "-q:v", "2", dest],
                           capture_output=True, creationflags=NO_WINDOW)
            if not os.path.isfile(dest):
                raise RuntimeError("couldn't convert it to JPEG")
        return dest
    except Exception as e:
        log("Couldn't save the thumbnail: %s" % e)
        return None
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


# ------------------------------------------------------------ the Rip Pack's other tools
# mkvmerge (MKVToolNix) and SubtitleEdit, laid out the way the pack's Extractors folder
# was (mkvmerge.exe in bin, SubtitleEdit in bin\SubEdit), plus 7zr to unpack MKVToolNix.
def _need_windows(name):
    if not IS_WIN:
        raise RuntimeError("%s is only fetched automatically on Windows - install it with your package manager" % name)


# 7-Zip publishes no checksums or signatures for 7zr.exe, so the exact release is pinned and
# its hash is checked (the pin is bumped deliberately when 7zr needs updating).
SEVENZIP_URL = "https://github.com/ip7z/7zip/releases/download/26.04/7zr.exe"
SEVENZIP_SHA256 = "256feca8e274e5da655e2a284fabafd9f554365eb164862089dacd4e8276d282"


def install_7zr(log):
    _need_windows("7zr")
    log("Downloading 7zr (7-Zip's small unpacker, needed for MKVToolNix) ...")
    dest = os.path.join(BIN_DIR, "7zr.exe")
    fetch(SEVENZIP_URL, dest, log)
    _sha_check(sha256_of(dest), SEVENZIP_SHA256, "7zr")
    log("7zr installed to bin (pinned release, SHA-256 verified).")


def install_mkvmerge(log):
    """mkvmerge.exe from the official MKVToolNix portable build (it runs on its own)."""
    _need_windows("mkvmerge")
    if not tool_path("7zr"):
        install_7zr(log)
    page = None
    for attempt in (1, 2):  # the MKVToolNix site can be slow from Australia
        try:
            page = fetch_text("https://mkvtoolnix.download/windows/releases/", timeout=90)
            break
        except Exception:
            if attempt == 2:
                raise
            log("MKVToolNix's site is slow - trying again ...")
            time.sleep(5)
    vers = set(re.findall(r'href="(\d+\.\d+(?:\.\d+)?)/"', page))
    if not vers:
        raise RuntimeError("couldn't find MKVToolNix's latest version")
    ver = max(vers, key=lambda v: tuple(int(x) for x in v.split(".")))
    log("Downloading MKVToolNix %s (for mkvmerge) ..." % ver)
    tmp = os.path.join(BIN_DIR, "_mkvtoolnix.7z")
    out = os.path.join(BIN_DIR, "_mkvtoolnix")
    try:
        url = "https://mkvtoolnix.download/windows/releases/%s/mkvtoolnix-64-bit-%s.7z" % (ver, ver)
        try:
            fetch(url, tmp, log)
        except Exception:
            log("MKVToolNix download stalled - trying again ...")
            time.sleep(5)
            fetch(url, tmp, log)
        verify_download(tmp, "https://mkvtoolnix.download/windows/releases/%s/sha256sums.txt" % ver,
                        os.path.basename(url), log, "MKVToolNix")
        shutil.rmtree(out, ignore_errors=True)
        r = subprocess.run([tool_path("7zr"), "x", "-y", "-o" + out, tmp], capture_output=True, text=True,
                           creationflags=NO_WINDOW)
        found = glob.glob(os.path.join(out, "*", "mkvmerge.exe")) + glob.glob(os.path.join(out, "mkvmerge.exe"))
        if not found:
            raise RuntimeError("mkvmerge.exe wasn't in the download (%s)" % (r.stderr or r.stdout).strip()[-200:])
        shutil.copy2(found[0], os.path.join(BIN_DIR, "mkvmerge.exe"))  # 1.1.0: the only one Royal Ripper uses
    finally:
        shutil.rmtree(out, ignore_errors=True)
        if os.path.exists(tmp):
            os.remove(tmp)
    log("mkvmerge installed")


def install_subtitleedit(log):
    """SubtitleEdit's portable build into bin\\SubEdit (needs .NET Framework 4.8, built into Windows 10/11)."""
    _need_windows("SubtitleEdit")
    log("Downloading SubtitleEdit (portable) ...")
    # SubtitleEdit 5 dropped "SubtitleEdit.exe /convert" (it has a separate SeConv tool), and the
    # old bats + Royal Ripper use /convert, so get the newest 4.x portable build ("SE4xxx.zip").
    url = _github_asset("SubtitleEdit/subtitleedit", r"^SE4\d+\.zip$", deep=True)
    if not url:
        raise RuntimeError("couldn't find SubtitleEdit's portable download")
    tmp = os.path.join(BIN_DIR, "_subtitleedit.zip")
    dest = os.path.join(BIN_DIR, "SubEdit")
    try:
        fetch(url, tmp, log)
        log("  (SubtitleEdit: the publisher publishes no checksum file - SHA-256 %s...)"
            % sha256_of(tmp)[:16])
        shutil.rmtree(dest, ignore_errors=True)
        extract_zip_safe(tmp, dest)
        # the bats expect bin\SubEdit\SubtitleEdit.exe: lift it up if the zip had a top folder
        exe = tool_path("SubtitleEdit")
        if exe and os.path.dirname(exe) != dest:
            inner = os.path.dirname(exe)
            for f in os.listdir(inner):
                shutil.move(os.path.join(inner, f), os.path.join(dest, f))
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    if not tool_path("SubtitleEdit"):
        shutil.rmtree(dest, ignore_errors=True)
        raise RuntimeError("SubtitleEdit.exe wasn't in the download")
    log("SubtitleEdit installed to bin\\\\SubEdit")


EXTRA_TOOLS = (("mkvmerge", "mkvmerge", "install_mkvmerge"), ("SubtitleEdit", "SubtitleEdit", "install_subtitleedit"),
               ("7zr", "7zr", "install_7zr"))
# 1.1.0: wget and jq are no longer downloaded - nothing in Royal Ripper uses them (they were only for old
# Rip Pack bats), and wget's download site was flagged by Malwarebytes. Copies older versions left in
# bin are deleted (RETIRED_TOOLS); one on the PATH is still found by old bats.
EXTRA_RETRY_FILE = os.path.join(BIN_DIR, ".extras-tried")


def install_extras(log, force=False):
    """The pack's extra tools, fetched quietly in the background (retried at most once a day)."""
    if not IS_WIN:
        return
    if not force and stamp_age(EXTRA_RETRY_FILE) < 20 * 3600:
        return
    write_stamp(EXTRA_RETRY_FILE)
    for label, name, fn in EXTRA_TOOLS:
        if not tool_path(name):
            try:
                globals()[fn](log)
            except Exception as e:
                log("Couldn't get %s (optional): %s" % (label, e))


# ------------------------------------------------------------ mkvmerge muxing and SubtitleEdit conversion
def _mkv_tracks(mkvmerge, path):
    r = subprocess.run([mkvmerge, "-J", path], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120, creationflags=NO_WINDOW)
    try:
        return json.loads(r.stdout).get("tracks", [])
    except ValueError:
        return []


def _mkv_tags(meta):
    from xml.sax.saxutils import escape
    blocks = []
    for level, items in ((70, (("TITLE", meta.get("show")),)),
                         (60, (("PART_NUMBER", meta.get("season_number")),)),
                         (50, (("TITLE", meta.get("title")), ("PART_NUMBER", meta.get("episode_sort")),
                               ("DESCRIPTION", meta.get("description"))))):
        simple = "".join("<Simple><Name>%s</Name><String>%s</String></Simple>" % (k, escape(str(v)))
                         for k, v in items if v not in (None, ""))
        if simple:
            blocks.append("<Tag><Targets><TargetTypeValue>%d</TargetTypeValue></Targets>%s</Tag>" % (level, simple))
    return '<?xml version="1.0" encoding="UTF-8"?>\n<Tags>%s</Tags>\n' % "".join(blocks) if blocks else None


def mux_mkvmerge(mkvmerge, media, subs, out, meta):
    """The Rip Pack's mkvmerge mux: video (und) + English audio, subtitles tagged and titled,
    forced ones flagged forced, none on by default, HD video tagged BT.709. Raises RuntimeError."""
    tmp = out[:-4] + ".mrtmp.mkv"
    a = [mkvmerge, "--priority", "lower", "-o", tmp]
    if meta and meta.get("title"):
        a += ["--title", str(meta["title"])]
    tags = _mkv_tags(meta or {})
    tag_file = None
    if tags:
        tag_file = tmp + ".tags.xml"
        with open(tag_file, "w", encoding="utf-8") as f:
            f.write(tags)
        a += ["--global-tags", tag_file]
    for n, f in enumerate(media):
        tracks = _mkv_tracks(mkvmerge, f)
        a += ["--no-global-tags", "--no-subtitles"] + ([] if n == 0 else ["--no-video"])
        probed = _audio_langs(f)  # each audio track keeps its own language; untagged stays English
        k = 0
        for t in tracks:
            if t.get("type") == "video" and n == 0:
                a += ["--language", "%d:und" % t["id"]]
                dims = str(t.get("properties", {}).get("pixel_dimensions", "0x0")).split("x")
                if len(dims) == 2 and dims[1].isdigit() and int(dims[1]) >= 720 \
                        and "color_matrix_coefficients" not in t.get("properties", {}):
                    a += ["--color-matrix-coefficients", "%d:1" % t["id"], "--color-transfer-characteristics",
                          "%d:1" % t["id"], "--color-primaries", "%d:1" % t["id"]]
            elif t.get("type") == "audio":
                lang = probed[k] if k < len(probed) else ""
                k += 1
                a += ["--language", "%d:%s" % (t["id"], lang or "en")]
        a.append(f)
    for f in subs:
        base, forced = sub_info(f)
        name = LANG_NAMES.get(base, base.upper())
        a += ["--sub-charset", "0:UTF-8", "--language", "0:%s" % (base if base != "und" else "und"),
              "--track-name", "0:%s" % (("Forced " if forced else "") + name),
              "--default-track-flag", "0:no", "--forced-display-flag", "0:%s" % ("yes" if forced else "no"), f]
    try:
        r = subprocess.run(a, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           creationflags=NO_WINDOW)
    finally:
        if tag_file and os.path.exists(tag_file):
            os.remove(tag_file)
    if r.returncode not in (0, 1) or not os.path.isfile(tmp):  # 1 = finished with warnings
        if os.path.exists(tmp):
            os.remove(tmp)
        err = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("Error")] or ["exit %d" % r.returncode]
        raise RuntimeError("mkvmerge couldn't mux the file: " + err[-1])
    _replace_when_free(tmp, out)


def convert_subs_subtitleedit(folder, log=lambda t: None):
    """Convert subtitle files ffmpeg/yt-dlp couldn't (DFXP/TTML/odd WebVTT) to SRT with SubtitleEdit,
    the way the Rip Pack did. Only touches subs.* files that have no .srt yet. -> files made"""
    se = tool_path("SubtitleEdit")
    if not se:
        return []
    made = []
    for f in sorted(os.listdir(folder)):
        stem, ext = os.path.splitext(f)
        if not f.startswith("subs.") or ext.lower() not in (".dfxp", ".ttml", ".xml", ".vtt", ".ass", ".ssa", ".sami", ".smi"):
            continue
        if os.path.exists(os.path.join(folder, stem + ".srt")):
            continue
        log("Converting %s to SRT with SubtitleEdit ..." % f)
        try:
            subprocess.run([se, "/convert", os.path.join(folder, f), "SubRip", "/outputfolder:" + folder,
                            "/encoding:utf-8", "/overwrite"], capture_output=True, timeout=180, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as e:
            log("SubtitleEdit couldn't convert it: %s" % e)
            continue
        if os.path.exists(os.path.join(folder, stem + ".srt")):
            made.append(os.path.join(folder, stem + ".srt"))
    return made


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
SIGNIN_BROWSER_CHOICES = ("Auto (Firefox first)", "Firefox", "Edge", "Chrome")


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
        had = tvnz_signin_state() == "ready"
        got = tvnz_harvest_firefox(log) or tvnz_harvest_chromium(log)
        return "tvnz", "ready" if (got or had) else "no"
    _FF_CACHE.pop(domain, None)  # a cached verdict would hide a sign-in made a moment ago
    return signin_browser(domain, pref)


# ------------------------------------------------------------ 1.0.8: keeping the tools up to date
TOOL_VERSIONS_FILE = os.path.join(BIN_DIR, ".tool-versions.json")
TOOL_UPDATE_FILE = os.path.join(BIN_DIR, ".last-tool-update")
# tool -> (files/folders it owns in bin, installer, days between checks)
TOOL_FILES = {
    "ffmpeg": (("ffmpeg" + EXE, "ffprobe" + EXE), "install_ffmpeg", 30),
    "N_m3u8DL-RE": (("N_m3u8DL-RE" + EXE,), "install_nm3u8", 7),
    "aria2c": (("aria2c" + EXE,), "install_aria2c", 7),
    "streamlink": (("streamlink",), "install_streamlink", 7),
    "mkvmerge": (("mkvmerge.exe",), "install_mkvmerge", 7),
    "SubtitleEdit": (("SubEdit",), "install_subtitleedit", 7),
}


def _gh_asset_ref(repo, pattern, deep=False):
    """'url|updated' of a repo's newest matching release file (changes when a new build is out)."""
    for path in ("/releases/latest", "/releases?per_page=%d" % (100 if deep else 5)):
        data = gh_json(GITHUB_API + "/repos/" + repo + path)
        for rel in (data if isinstance(data, list) else [data]):
            for a in rel.get("assets", []):
                if re.search(pattern, a.get("name", ""), re.I):
                    return "%s|%s" % (a["browser_download_url"], a.get("updated_at", ""))
    return None


def latest_tool_ref(name):
    """Something that changes whenever a new version of the tool is published (or None)."""
    if name == "ffmpeg":
        return _gh_asset_ref("yt-dlp/FFmpeg-Builds", r"master-latest-win64-gpl\.zip$")
    if name == "N_m3u8DL-RE":
        return _gh_asset_ref("nilaoda/N_m3u8DL-RE", r"_%s_.*\.(zip|tar\.gz)$" % re.escape(NM3U8_ASSET))
    if name == "aria2c":
        return _gh_asset_ref("aria2/aria2", r"win-64bit.*\.zip$")
    if name == "streamlink":
        return _gh_asset_ref("streamlink/windows-builds", r"x86_64\.zip$")
    if name == "SubtitleEdit":
        return _gh_asset_ref("SubtitleEdit/subtitleedit", r"^SE4\d+\.zip$", deep=True)
    if name == "mkvmerge":
        page = fetch_text("https://mkvtoolnix.download/windows/releases/", timeout=90)
        vers = re.findall(r'href="(\d+\.\d+(?:\.\d+)?)/"', page)
        return max(vers, key=lambda v: tuple(int(x) for x in v.split("."))) if vers else None
    return None


def _load_json(path, default):
    try:
        # utf-8-sig: a settings.json saved by something else (PowerShell, an editor)
        # may carry a BOM - plain utf-8 throws on it and the app would silently
        # start with default settings and then overwrite the real ones.
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save_json(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except OSError:
        pass


def tool_works(name):
    v = tool_version(name)
    return bool(v) and not v.startswith(("not installed", "error", "couldn't", "Couldn't"))


def update_tool(name, log, busy=lambda: False):
    """Replace one tool with its newest version - the old files are only deleted once the new
    one runs; if anything goes wrong the old ones go back. -> "updated", "same", "skipped" or an error"""
    files, installer, _ = TOOL_FILES[name]
    versions = _load_json(TOOL_VERSIONS_FILE, {})
    ref = latest_tool_ref(name)
    if not ref:
        return "no version information"
    have = [f for f in files if os.path.exists(os.path.join(BIN_DIR, f))]
    if not have:
        return "skipped"  # not installed here - first start / Reinstall handles that
    if versions.get(name) == ref:
        return "same"
    if name not in versions:
        newest = max(os.path.getmtime(os.path.join(BIN_DIR, f)) for f in have)
        if time.time() - newest < 30 * 86400:  # installed recently by an older Royal Ripper: just note it
            versions[name] = ref
            _save_json(TOOL_VERSIONS_FILE, versions)
            return "same"
    if busy():
        return "skipped"
    old = os.path.join(BIN_DIR, ".old", name)
    shutil.rmtree(old, ignore_errors=True)
    os.makedirs(old, exist_ok=True)
    moved = []
    try:
        for f in have:
            os.replace(os.path.join(BIN_DIR, f), os.path.join(old, f))
            moved.append(f)
    except OSError as e:  # in use right now (a download is running it) - put back, try next time
        for f in moved:
            os.replace(os.path.join(old, f), os.path.join(BIN_DIR, f))
        return "skipped (in use: %s)" % e
    try:
        globals()[installer](log)
        if not tool_works(name):
            raise RuntimeError("the new version didn't run")
    except Exception as e:
        for f in files:
            target = os.path.join(BIN_DIR, f)
            if os.path.isdir(target):
                shutil.rmtree(target, ignore_errors=True)
            elif os.path.exists(target):
                os.remove(target)
        for f in moved:
            os.replace(os.path.join(old, f), os.path.join(BIN_DIR, f))
        shutil.rmtree(old, ignore_errors=True)
        return "kept the old version (%s)" % e
    shutil.rmtree(old, ignore_errors=True)
    versions[name] = ref
    _save_json(TOOL_VERSIONS_FILE, versions)
    return "updated"


def update_all_tools(log, busy=lambda: False, force=False):
    """Weekly check of every helper tool (yt-dlp updates itself daily). -> {tool: result}"""
    if not IS_WIN:
        return {}
    out = {}
    checked = _load_json(TOOL_UPDATE_FILE, {}) if not force else {}
    for name, (_, _, days) in TOOL_FILES.items():
        if busy():
            break
        if not force and time.time() - float(checked.get(name, 0)) < days * 86400:
            continue
        try:
            out[name] = update_tool(name, log, busy)
        except Exception as e:
            out[name] = "couldn't check (%s)" % e
        checked[name] = time.time()
        if out[name] == "updated":
            log("Updated %s: %s" % (name, tool_version(name)))
    _save_json(TOOL_UPDATE_FILE, checked)
    return out


# ------------------------------------------------------------ 1.0.8: antivirus, Mac junk
SEEN_TOOLS_FILE = os.path.join(BIN_DIR, ".tools-seen.json")


# Tools older versions put in bin that Royal Ripper no longer uses: removed on start and by the updater.
RETIRED_TOOLS = ("wget.exe", "jq.exe", "mkvextract.exe", "mkvinfo.exe", "mkvpropedit.exe")


def remove_retired_tools(log=lambda t: None):
    gone = []
    for f in RETIRED_TOOLS:
        path = os.path.join(BIN_DIR, f)
        try:
            if os.path.isfile(path):
                os.remove(path)
                gone.append(f)
        except OSError:
            pass  # in use or blocked - try again next start
    if gone:
        log("Removed tools Royal Ripper no longer uses: %s" % ", ".join(gone))
    return gone


def vanished_tools():
    """Tools that were here before but have gone (usually an antivirus quarantining them)."""
    known = {n for _, n, _ in SETUP_TOOLS + EXTRA_TOOLS}
    seen = [t for t in _load_json(SEEN_TOOLS_FILE, []) if t in known]  # retired tools aren't "missing"
    gone = [t for t in seen if not tool_path(t)]
    now = sorted(set([t for t in seen if tool_path(t)] +
                     [n for _, n, _ in SETUP_TOOLS + EXTRA_TOOLS if tool_path(n)]))
    _save_json(SEEN_TOOLS_FILE, now)
    return gone


def is_virus_block(err):
    t = str(err).lower()
    return "winerror 225" in t or "contains a virus" in t or "potentially unwanted" in t or "winerror 216" in t


APPLEDOUBLE = b"\x00\x05\x16\x07"


def clean_mac_junk(root=None, log=lambda t: None):
    """Delete the "._name" and .DS_Store files (and __MACOSX folders) a Mac leaves behind - they
    once made Royal Ripper pick a fake engine. Only real AppleDouble stubs are removed. -> count"""
    root = root or BASE_DIR
    n = 0
    for dirpath, dirs, files in os.walk(root):
        if "__MACOSX" in dirs:
            shutil.rmtree(os.path.join(dirpath, "__MACOSX"), ignore_errors=True)
            dirs.remove("__MACOSX")
            n += 1
        dirs[:] = [d for d in dirs if d not in (WORK_DIR, ".old")]
        for f in files:
            full = os.path.join(dirpath, f)
            try:
                if f == ".DS_Store" or (f.startswith("._") and open(full, "rb").read(4) == APPLEDOUBLE):
                    os.remove(full)
                    n += 1
            except OSError:
                pass
    if n:
        log("Cleaned up %d leftover Mac file(s) (\"._\" / .DS_Store)." % n)
    return n


# ------------------------------------------------------------ 1.0.8: remembered queue
QUEUE_FILE = os.path.join(BASE_DIR, "queue.json")


def save_queue(items):
    keep = []
    for it in items:
        if it.get("live") or it["status"] not in ("Queued", "Working", "Failed", "Stopped"):
            continue
        keep.append({"url": it["url"], "opts": it["opts"], "title": it.get("title", ""),
                     "status": "Queued" if it["status"] == "Working" else it["status"],
                     "shown": it.get("shown", "")})
    if keep:
        _save_json(QUEUE_FILE, keep)
    elif os.path.exists(QUEUE_FILE):
        try:
            os.remove(QUEUE_FILE)
        except OSError:
            pass


def load_queue():
    d = _load_json(QUEUE_FILE, [])
    return [x for x in d if isinstance(x, dict) and x.get("url") and isinstance(x.get("opts"), dict)] \
        if isinstance(d, list) else []


# ------------------------------------------------------------ 1.0.8: subtitle check
_SRT_TIME = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{1,3})\s*-->\s*(\d+):(\d\d):(\d\d)[,.](\d{1,3})")


def srt_cues(path):
    try:
        text = open(path, encoding="utf-8-sig", errors="replace").read()
    except OSError:
        return []
    out = []
    for m in _SRT_TIME.finditer(text):
        g = [int(x) for x in m.groups()]
        out.append((g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000.0, g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000.0))
    return sorted(out)


def _mmss(sec):
    sec = int(sec)
    return "%d:%02d:%02d" % (sec // 3600, sec % 3600 // 60, sec % 60) if sec >= 3600 else "%d:%02d" % (sec // 60, sec % 60)


def subtitle_problems(path, duration):
    """Signs a subtitle file is incomplete (the 7plus missing-lines problem). -> list of findings"""
    cues = srt_cues(path)
    if not cues:
        return ["no subtitle lines at all"]
    found = []
    last_end = max(e for _, e in cues)
    if duration and duration > 600 and last_end < duration * 0.75 - 60:
        found.append("they stop at %s of %s" % (_mmss(last_end), _mmss(duration)))
    gap, at = 0, 0
    for (s1, e1), (s2, _) in zip(cues, cues[1:]):
        if s2 - e1 > gap:
            gap, at = s2 - e1, e1
    if gap > 300 and (not duration or at < duration - 300):
        found.append("a %d-minute gap at %s" % (gap // 60, _mmss(at)))
    if duration and duration > 600 and len(cues) < duration / 60 * 1.5:
        found.append("only %d lines for a %d-minute show" % (len(cues), duration // 60))
    return found


# ------------------------------------------------------------ 1.0.8: expiry dates (where a site gives one)
_EXPIRY_KEY = re.compile(r"expir|available_?(until|to|end)|availability_?end|end_?date|offline_?date", re.I)


def expiry_of(info):
    """When an episode leaves the site, if the details yt-dlp returned say so (many sites don't).
    -> epoch seconds or None"""
    import datetime
    for k, v in (info or {}).items():
        if not _EXPIRY_KEY.search(str(k)) or v in (None, "", 0):
            continue
        try:
            if isinstance(v, (int, float)) or str(v).isdigit():
                n = float(v)
                if len(str(int(n))) == 8:  # YYYYMMDD
                    return datetime.datetime.strptime(str(int(n)), "%Y%m%d").timestamp()
                return n / 1000.0 if n > 1e11 else n
            text = str(v).replace("Z", "+00:00")
            return datetime.datetime.fromisoformat(text[:25]).timestamp()
        except (ValueError, OverflowError):
            continue
    return None


# ------------------------------------------------------------ 1.0.8: daytime speed limit
def scheduled_rate(o, now=None):
    """The speed limit to use right now: the daytime limit inside its hours, else the normal one."""
    if not o.get("sched_on"):
        return o.get("rate", "")
    lt = time.localtime(now) if now else time.localtime()
    cur = lt.tm_hour * 60 + lt.tm_min

    def mins(t):
        m = re.match(r"^\s*(\d{1,2})[:.](\d{2})\s*$", str(t))
        return int(m.group(1)) * 60 + int(m.group(2)) if m else None
    a, b = mins(o.get("sched_from")), mins(o.get("sched_to"))
    if a is None or b is None or a == b:
        return o.get("rate", "")
    inside = a <= cur < b if a < b else (cur >= a or cur < b)
    return o.get("sched_rate", "") if inside else o.get("rate", "")


# ------------------------------------------------------------ 1.0.8: export / import setup
EXPORT_FILES = ("settings.json", "watchlist.json", "history.jsonl", "engines.json", "archive.txt", "queue.json")


def export_setup(dest):
    """Settings, watch list, history, engines and archive in one zip. Passwords (logins.dat) never."""
    n = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for f in EXPORT_FILES:
            src = os.path.join(BASE_DIR, f)
            if os.path.isfile(src):
                z.write(src, f)
                n += 1
        z.writestr("royalripper-setup.txt", "%s v%s setup export - %s\n" % (APP_NAME, VERSION, time.strftime("%Y-%m-%d %H:%M")))
    return n


def import_setup(src):
    """Restore an export_setup() zip (only the known files; the current ones are kept as .bak). -> names"""
    done = []
    with zipfile.ZipFile(src) as z:
        names = {os.path.basename(n): n for n in z.namelist()}
        if not any(f in names for f in EXPORT_FILES):
            raise RuntimeError("that isn't a %s setup file" % APP_NAME)
        for f in EXPORT_FILES:
            if f in names:
                target = os.path.join(BASE_DIR, f)
                if os.path.exists(target):
                    shutil.copy2(target, target + ".bak")
                with z.open(names[f]) as r, open(target, "wb") as w:
                    shutil.copyfileobj(r, w)
                done.append(f)
    return done


# ------------------------------------------------------------ Plex / Jellyfin naming
def plex_rel(info, ext, audio=False):
    """Where Plex/Jellyfin expect this file, relative to the save folder."""
    t = lambda v: nice_name(v) if v not in (None, "") else ""
    title = t(info.get("episode") or info.get("title")) or t(info.get("id")) or "Untitled"
    if audio:
        show = t(info.get("series") or info.get("playlist_title") or info.get("uploader")) or "Audio"
        return os.path.join("Audio", show, title + ext)
    show = t(info.get("series"))
    sn, en = info.get("season_number"), info.get("episode_number")
    if show or (sn is not None and en is not None):
        show = show or t(info.get("playlist_title") or info.get("uploader")) or "Unknown show"
        sn = int(sn) if str(sn).isdigit() else 1
        if str(en).isdigit():
            name = "%s - S%02dE%02d - %s" % (show, sn, int(en), title)
        else:  # date-based shows (news, talk shows)
            d = str(info.get("release_date") or info.get("upload_date") or "")
            day = "%s-%s-%s" % (d[:4], d[4:6], d[6:8]) if len(d) == 8 else ""
            name = "%s - %s - %s" % (show, day, title) if day else "%s - %s" % (show, title)
        return os.path.join("TV Shows", show, "Season %02d" % sn, name + ext)
    year = str(info.get("release_year") or (info.get("release_date") or info.get("upload_date") or "")[:4] or "")
    movie = t(info.get("title")) or title
    name = "%s (%s)" % (movie, year) if year.isdigit() else movie
    return os.path.join("Movies", name, name + ext)


def plex_move(path, info, outdir, audio=False, log=lambda t: None):
    """Move a downloaded file and its subtitles/thumbnail into the Plex layout. -> new path."""
    if not os.path.isfile(path):
        return path
    stem, ext = os.path.splitext(path)
    target = os.path.join(outdir, plex_rel(info, ext, audio))
    if os.path.normcase(os.path.abspath(target)) == os.path.normcase(os.path.abspath(path)):
        return path
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tstem = os.path.splitext(target)[0]
    folder, base = os.path.split(stem)
    for f in os.listdir(folder or "."):  # sidecars: "Title [id].en.srt", "Title [id].jpg"
        full = os.path.join(folder, f)
        if f.startswith(base + ".") and os.path.isfile(full):
            try:
                os.replace(full, tstem + f[len(base):])
            except OSError as e:
                log("Couldn't move %s: %s" % (f, e))
    log("Filed for Plex/Jellyfin: %s" % os.path.relpath(target, outdir))
    return target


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




# ---------------------------------------------------------------- resilient DNS
# Some networks (and some VPN tunnels) filter or break ordinary DNS lookups. When the
# system resolver refuses a name, the app asks two public DoH resolvers over HTTPS
# instead - their own addresses are IP literals, so that lookup can never recurse.
_DOH_RESOLVERS = ["https://1.1.1.1/dns-query?name=%s&type=A",
                  "https://8.8.8.8/resolve?name=%s&type=A"]
_doh_cache = {}          # host -> (expires, [ip, ...])
_doh_state = {"on": False, "orig": None, "busy": False}


def _doh_query(template, host):
    """One DoH JSON lookup. -> the IPv4 answers, [] for 'no such address'."""
    req = urllib.request.Request(template % host,
                                 headers={"accept": "application/dns-json",
                                          "User-Agent": "%s/%s" % (APP_ID, VERSION)})
    with open_site(req, timeout=10) as r:
        answer = (json.loads(r.read().decode("utf-8", "replace")).get("Answer")) or []
    return [a["data"] for a in answer if a.get("type") == 1]


def doh_resolve(host):
    """The addresses for host via the public DoH resolvers (the system resolver already
    said no). -> [] when they don't know it either; results are cached for a bit."""
    host = (host or "").strip().strip(".").lower()
    if not host or _doh_state["busy"]:
        return []
    hit = _doh_cache.get(host)
    if hit and hit[0] > time.time():
        return list(hit[1])
    _doh_state["busy"] = True
    try:
        for template in _DOH_RESOLVERS:
            try:
                ips = _doh_query(template, host)
            except Exception:
                continue
            if ips:
                _doh_cache[host] = (time.time() + 300, list(ips))
                return list(ips)
        _doh_cache[host] = (time.time() + 60, [])  # nobody knows it - don't hammer them
        return []
    finally:
        _doh_state["busy"] = False


def _install_doh_fallback():
    """Route every failed system lookup through doh_resolve first. Harmless when DNS
    works (the fallback only runs after a gaierror), and it's what lets the app keep
    working inside networks that filter names out."""
    if _doh_state["on"]:
        return
    _doh_state["orig"] = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        try:
            return _doh_state["orig"](host, port, *args, **kwargs)
        except socket.gaierror:
            ips = doh_resolve(host)
            if not ips:
                raise
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                     (ip, port if isinstance(port, int) else 0)) for ip in ips]

    socket.getaddrinfo = getaddrinfo
    _doh_state["on"] = True


_install_doh_fallback()


# ------------------------------------------------------------ NZ services (TVNZ+, ThreeNow)
# Both sites are Widevine-protected and feed the protected route above through their own
# APIs - no yt-dlp read. ThreeNow isn't geo-locked behind its APIs at all (its player
# complains about VPNs, its licence server doesn't care). TVNZ+ is geo-locked in exactly
# one place: the authorize call that hands out the play data checks the caller's IP.
# Royal Ripper never sets a VPN up itself: you bring your own NZ connection (any VPN or
# proxy that answers from New Zealand) and paste it into Tools > 'Per-site proxies ...',
# and the whole TVNZ+ chain - the geo-checked call, the manifest, the licence and the
# stream - then runs through it. TVNZ+ also needs a one-time sign-in: the site logs
# people in with a code emailed to them (a browser-only flow), so Royal Ripper reads the
# sign-in out of Firefox's localStorage after the user signs in once - it never sees or
# stores the password.
TVNZ_CDN = "https://data-store-cdn.cms-api.tvnz.co.nz"
TVNZ_EV = "https://rest-prod-tvnz.evergentpd.com/tvnz"
TVNZ_EDGE = "https://watch-cdn.edge-api.tvnz.co.nz"
TVNZ_QUERY = "reg=nz&dt=web&client=tvnz-tvnz-web&pf=Regular&allowpg=true"
# TVNZ's own public web-app credentials, straight from their site's JavaScript bundle:
TVNZ_API_USER = "qpapiuser"
TVNZ_API_PASSWORD = "Tv9z@pi2026$"
TVNZ_TOKEN_FILE = os.path.join(BASE_DIR, "tvnz-signin.json")   # the user's sign-in, stays local
TVNZ_DEVICE_FILE = os.path.join(BASE_DIR, "tvnz-device.json")  # the registered play device
THREENOW_API = "https://now-api.fullscreen.nz/v5"
THREENOW_ACCOUNT = "3812193411001"
THREENOW_POLICY = ("BCpkADawqM2eH6Jh3sPiuWVBGA1Gqs5DuEJxCIXeh0NBi48ZbNJUuKEXyD8xOSRc2PcW2GA3wquVP9X_"
                   "pieRDHDPl-6QaYIqevxgSxcet4vT3NFrxb4mbhyeRHAxaW2P5tTkY113kdYrh3w4")
TVNZ_SHOW = re.compile(r"tvnz\.co\.nz/tvseries/([a-z0-9][a-z0-9-]*)(?:[/?#]|$)", re.I)
TVNZ_EPISODE = re.compile(r"tvnz\.co\.nz/(?:player/)?tvepisode/([a-z0-9][a-z0-9-]*)", re.I)
THREENOW_SHOW = re.compile(r"threenow\.co\.nz/shows/([a-z0-9-]+)/mac_sh_(\d+)(?:[/?#]|$)", re.I)
THREENOW_EPISODE = re.compile(r"threenow\.co\.nz/shows/([a-z0-9-]+)/(?:episode-\d+/)?mac_sh_(\d+)"
                              r"/([a-z0-9][a-z0-9_.-]*)", re.I)  # the last segment is the
# episode's videoId verbatim - the catalogue hands out both "mac_<digits>" ids and
# newer "M<digits>-<digits>" ones, so never assume the mac_ prefix.
# One proxy for the whole TVNZ+ chain (list = mutable module state), plus the stream/CDN
# hosts learned from an authorize reply at run time (its manifest and licence live on
# ordinary-looking CDNs that only hand tokens to NZ addresses).
_NZ_PROXY = [""]
_NZ_STREAM_HOSTS = []


class NZError(Exception):
    """A TVNZ+/ThreeNow problem, worded for the status column and the log."""


class TVNZSigninError(NZError):
    """The saved TVNZ+ sign-in is missing or has run out."""


class TVNZGeoError(NZError):
    """TVNZ+ refused to start the episode from outside New Zealand."""


def set_nz_proxy(text):
    """Remember the NZ connection proxy from Settings. -> a problem line, or ''."""
    p = (text or "").strip()
    if p and not p.lower().startswith(PROXY_SCHEMES):
        return "the NZ connection proxy needs a scheme (http:// or socks5://)"
    _NZ_PROXY[0] = p
    return ""


def nz_proxy_for(url):
    """The NZ connection proxy for a URL in the TVNZ+ chain (its APIs and its stream
    CDNs), else None - ThreeNow and everything else goes direct."""
    if not _NZ_PROXY[0]:
        return None
    host = url_host(url)
    if not host:
        return None
    if host in _NZ_STREAM_HOSTS or host_matches(host, "tvnz.co.nz") or host_matches(host, "evergentpd.com"):
        return _NZ_PROXY[0]
    return None


def nz_connection_test(proxy=None):
    """A plain-English verdict on the NZ connection: which country it answers from."""
    proxy = _NZ_PROXY[0] if proxy is None else (proxy or "").strip()
    if not proxy:
        return ("No NZ connection set - TVNZ+ only plays in New Zealand, and Royal Ripper doesn't "
                "provide the VPN: bring your own (any NZ VPN or proxy) and paste it into "
                "Tools > 'Per-site proxies ...'. ThreeNow works anywhere.")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    try:
        with opener.open(urllib.request.Request("https://www.cloudflare.com/cdn-cgi/trace",
                                                headers={"User-Agent": BROWSER_UA}), timeout=20) as r:
            fields = dict(line.split("=", 1) for line in r.read().decode("utf-8", "replace").splitlines()
                          if "=" in line)
    except Exception as e:
        return "The NZ connection didn't work (%s). Check the proxy address - an http:// " \
               "proxy is the safest kind here." % e
    ip, country = fields.get("ip") or "?", fields.get("loc") or "?"
    if country == "NZ":
        return "The NZ connection works: %s answers from New Zealand. TVNZ+ will play." % ip
    return "The NZ connection answers from %s (%s), not New Zealand - TVNZ+ will still refuse." % (ip, country)


# ---- weather-aware retries: ask the site to settle before spending a retry ---------
# The lesson the TVNZ+ campaign taught the hard way (12-09/12-11): blind retries fire
# into storms. A licence server's 502 wave, a CDN's 403 burst and a flapping tunnel all
# pass on their own - but a retry fired inside one burns itself and sometimes the
# episode. So before an automatic retry (and before the mid-download re-spins), one
# cheap probe of the component that failed answers "is it calm yet?", and the retry
# waits for two clean probes in a row (one healthy poll can lie) - capped, so a stuck
# wait can never replace a download.

def weather_target(why, url):
    """Which address one probe should ask, from what the failure said: -> (url, kind)
    with kind 'licence' | 'cdn' | 'site'. An NZ host with no NZ connection configured
    probes to (None, 'unknown') - there is no fair route to ask, so the caller goes
    ahead instead of waiting out weather it can't see."""
    low = (why or "").lower()
    host = url_host(url) or ""
    if host_matches(host, "tvnz.co.nz"):
        if not _NZ_PROXY[0]:
            return None, "unknown"
        if "licence" in low:
            return TVNZ_EV, "licence"          # the 502 waves live on the licence/authorize API
        return TVNZ_CDN, "cdn"                 # data-store-cdn fronts the same edge family
    if host_matches(host, "threenow.co.nz"):
        return THREENOW_API, "site"            # plays from anywhere - ask the API direct
    return url, "site"                         # everywhere else: the page itself is the site


def weather_probe(url, kind="site", timeout=20):
    """One cheap ranged GET of |url| - the probe behind weather-aware retries. Any
    answer at all means the host is up; -> (calm, detail) with calm False only for
    what a download would choke on: 5xx, and a 403 on a page/manifest (that 403 IS
    the refusal wave we'd be waiting out). Connection trouble is never calm."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Referer": url,
                                                   "Range": "bytes=0-65535"})
        with open_site(req, timeout=timeout) as r:   # honours the NZ connection + proxy table
            code = getattr(r, "status", None) or 200
            try:
                r.read(4096)  # headers answered; a stalled body isn't the question here
            except Exception:
                pass
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception as e:
        return False, (str(e)[:120] or type(e).__name__)
    calm = not (code >= 500 or (code == 403 and kind in ("cdn", "site")))
    return calm, "HTTP %s" % code


def site_calm(why, url, log=None):
    """What one round of probing says about the failing site: -> "calm", "stormy" or
    "unknown", plus a short detail for the log. |why| is the failure text the row and
    log already carry; |url| the item's address."""
    target, kind = weather_target(why, url)
    if not target:
        return "unknown", "no NZ connection to probe through"
    calm, detail = weather_probe(target, kind)
    return ("calm" if calm else "stormy"), detail


def wait_site_calm(why, url, status=None, stop=None, log=None, cap=WEATHER_CAP,
                   probe_url=None):
    """The streak rule as a wait: calm is TWO clean probes |WEATHER_STEADY| apart - one
    healthy poll can lie. Stormy keeps the wait going (the row says
    'Waiting for the site to settle') until |cap| runs out, then the download is
    attempted anyway; 'unknown' doesn't wait at all. |probe_url| - the mid-download
    gates know the exact manifest that was refused - is probed directly as 'cdn'
    instead of classifying from |why|. stop() -> False (don't spend the retry)."""
    end = time.time() + cap
    clean = 0
    rounds = 0
    while True:
        if stop and stop():
            return False
        rounds += 1
        if probe_url:
            calm, detail = weather_probe(probe_url, "cdn")
            verdict = "calm" if calm else "stormy"
        else:
            verdict, detail = site_calm(why, url, log)
        if verdict == "unknown":
            if log:
                log("Can't tell how the site is doing (%s) - trying now." % detail)
            return True
        if verdict == "calm":
            clean += 1
            if clean >= 2:
                if log:
                    log("The site looks calm again (%s) - going ahead." % detail)
                return True
        else:
            clean = 0
        if time.time() >= end:
            if log:
                log("The site still looks rough after %s (%s) - trying anyway."
                    % ("%d s" % cap if cap < 120 else "%d min" % (cap // 60), detail))
            return True
        if status:
            status("Waiting for the site to settle (try %d)" % rounds)
        if log and rounds == 1:
            log("The site looks rough right now (%s) - waiting for it to settle before "
                "trying again." % detail)
        nap_end = time.time() + WEATHER_STEADY  # small steps: stop() stays responsive
        while time.time() < nap_end:
            if stop and stop():
                return False
            time.sleep(0.5)


# ---- download receipts: what a download was, and what it survived -----------------
# The release ritual as a user-facing artifact: every finished download can leave
# a small .json in the receipts folder recording the phases it rode through, the
# retries it spent, where its Widevine keys came from, the engines that made it
# and the SHA-256 of what landed. Off by default; one file per download, and a
# re-download overwrites its receipt.

def _receipts_file(name):
    """A receipt's path in the central receipts folder (never beside the videos).
    Resolved at call time, like the keys cache, so a re-pointed BASE_DIR (tests,
    embedders) is followed."""
    return os.path.join(BASE_DIR, "receipts", name + ".receipt.json")


def _sha256_file(path):
    """The file's SHA-256, streamed - a full-length recording never sits in memory."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---- site status: each service's servers, asked politely ---------------------------
# Before queueing a night's worth of downloads, see whether the sites are having a
# day. One cheap probe per service - the same kinds the weather-aware retries use -
# plus, for TVNZ+, the NZ connection question (the tunnel is the usual culprit
# there). 'Test all channels' signs in and checks quality; this only asks whether
# the servers are answering at all.

STATUS_TARGETS = (
    ("ABC iView", "https://iview.abc.net.au", "site"),
    ("SBS On Demand", "https://www.sbs.com.au/ondemand", "site"),
    ("7plus", "https://7plus.com.au", "site"),
    ("10", "https://10.com.au", "site"),
    ("9Now", "https://www.9now.com.au", "site"),
    ("ThreeNow", THREENOW_API, "site"),
    ("TVNZ+", TVNZ_EV, "licence"),
)


def weather_word(calm, detail):
    """A probe outcome in plain words for a status row."""
    if calm:
        return "fine"
    return "rough right now" if detail.startswith("HTTP") else "no answer"


def site_status(target):
    """One service's health in plain words: -> (verdict, detail).

    One cheap probe of the service's own address (through its per-site or NZ proxy
    where one applies). TVNZ+ gets its NZ connection asked too: when none is set
    the row says so - the site can look fine from overseas while TVNZ+ still won't
    play - and when the tunnel answers from the wrong country, or not at all, the
    row names that instead of blaming the site."""
    name, url, kind = target
    calm, detail = weather_probe(url, kind)
    verdict = weather_word(calm, detail)
    if name != "TVNZ+":
        return verdict, detail
    if not _NZ_PROXY[0]:
        return verdict, "%s - no NZ connection set (TVNZ+ needs one)" % detail
    nz = nz_connection_test()
    if "works:" in nz:
        return verdict, "%s - the NZ connection checks out" % detail
    if "answers from" in nz:
        return "rough right now", nz  # the tunnel is alive but not in New Zealand
    return "no answer", nz           # "The NZ connection didn't work (...)"


# ---- decode-verify: the finished file plays all the way through --------------------
# Every release validation ended the same way: a hand-run full ffmpeg decode of the
# final file before it was called good. This makes the app do it, opt-in, before it
# says Done - and the same pass packet-hashes every stream on the way out, which the
# site-changed compare uses as its fingerprints later. One ffmpeg invocation, two
# answers.

def decode_verified(path, ff=None, ffprobe=None, timeout=None, stop=None):
    """A full ffmpeg decode of one finished file: every video and audio frame goes
    through the decoder and is thrown away (subtitles and data streams are skipped -
    text can't rot the way compressed frames can). The exit code alone lies: a corrupt
    frame decodes with error concealment and still exits 0, so the stderr lines are
    the verdict - rc 0 AND no error lines means verified. While it's there, the same
    pass packet-hashes every stream (streamhash md5) for the site-changed compare.
    -> (ok, detail, hash lines); detail is 'stopped' when the stop callback fired."""
    ff = ff or tool_path("ffmpeg")
    if not ff:
        return False, "ffmpeg is missing - Settings > Tools & engines > Reinstall", []
    if timeout is None:
        dur = 0.0
        try:
            ffprobe = ffprobe or tool_path("ffprobe")
            if ffprobe:
                r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                                    "-of", "json", path], capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=120,
                                   creationflags=NO_WINDOW)
                dur = float((json.loads(r.stdout or "{}").get("format") or {}).get("duration") or 0)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        # decode is many times faster than playback, but not on every machine: a
        # 45-min file gets ~15 min before the check gives up
        timeout = max(120.0, 60.0 + dur / 3)
    fd, hash_tmp = tempfile.mkstemp(suffix=".streamhash")
    os.close(fd)
    try:
        # -y: the hash file was just mkstemp'd, so it exists - and with -nostdin
        # ffmpeg can't be asked to overwrite, it quits instead ("File ... already
        # exists. Exiting."), which read as a corrupt file and failed good
        # downloads late. Found live (2026-12-12, AU sandbox rig).
        a = [ff, "-v", "error", "-nostdin", "-y", "-i", path, "-map", "0", "-sn", "-dn",
             "-f", "null", os.devnull, "-map", "0", "-c", "copy",
             "-f", "streamhash", "-hash", "md5", hash_tmp]
        deadline = time.time() + timeout
        with tempfile.TemporaryFile() as errf:  # stderr to a file: no pipe to deadlock on
            try:
                p = subprocess.Popen(a, stdout=errf, stderr=errf, creationflags=NO_WINDOW)
            except OSError as e:
                return False, str(e), []
            while p.poll() is None:
                if stop and stop():
                    kill_tree(p)
                    return False, "stopped", []
                if time.time() >= deadline:
                    kill_tree(p)
                    return False, "the decode check ran out of time", []
                time.sleep(0.5)
            errf.seek(0)
            err = errf.read().decode("utf-8", "replace").strip()
        hashes = []
        try:
            with open(hash_tmp, encoding="utf-8", errors="replace") as fh:
                hashes = [l.strip() for l in fh if l.strip()]
        except OSError:
            pass
        return (p.returncode == 0 and not err), err, hashes
    finally:
        try:
            os.remove(hash_tmp)
        except OSError:
            pass


# ---- the site-changed detector: stream memory, not filename memory -----------------
# Re-queueing an episode the archive already has is a deliberate act, so the app
# downloads it again and compares content instead of refusing: same size, length and
# streams means the site's copy is identical and yours is kept; anything else and the
# app says exactly what changed and asks. Every finished download records its
# fingerprint in history, so the compare knows what this episode was when it landed.

def media_fingerprint(path, ohash=None):
    """What the site delivered, content-wise - a download's identity without decoding
    it: duration, the streams' codecs and shape, the file size. The packet hash rides
    along only when decode-verify ran (it needs that same pass).
    -> the fingerprint dict, or None when the file can't be read."""
    d = probe_media(path)
    if not (d and os.path.isfile(path)):
        return None
    streams = d.get("streams") or []
    try:
        dur = round(float((d.get("format") or {}).get("duration") or 0), 1)
    except (TypeError, ValueError):
        dur = 0
    fp = {"duration": dur, "size": os.path.getsize(path)}
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if v:
        fp["video"] = {"codec": v.get("codec_name"), "w": v.get("width"), "h": v.get("height")}
    if a:
        fp["audio"] = {"codec": a.get("codec_name"), "rate": a.get("sample_rate")}
    if ohash:
        fp["ohash"] = ohash
    return fp


def ohash_from_streamhash(lines):
    """The video+audio packet hashes a decode-verify pass collected, as one stable
    string - None when there are none (decode-verify didn't run). Subtitle streams
    aren't hashed: they follow the language settings, not the site.
    Two shapes pass through: the bare hash lines a test stub writes ("0,v,MD5=..")
    and ffmpeg's real streamhash file - header lines first ("#media_type 0: video"
    naming each stream), then one "stream#, size, hash" line per stream (found
    live 2026-12-12: the hash is bare hex, not "MD5=", and the types ride the
    headers, so subs are told apart by #media_type, not by a column)."""
    types, keep = {}, []
    for l in lines or []:
        l = l.strip()
        m = re.match(r"#media_type\s+(\d+)\s*:\s*(\w+)", l)
        if m:
            types[m.group(1)] = m.group(2)
            continue
        parts = [p.strip() for p in l.split(",")]
        if len(parts) >= 3 and parts[1] in ("v", "a"):
            h = parts[2]
            mh = re.fullmatch(r"[A-Za-z0-9]+?=([0-9a-f]{32})", h)
            if mh:  # some builds write "MD5=<hex>", not the bare hex (ffmpeg 9.0.1)
                h = mh.group(1)
            keep.append("%s%s=%s" % (parts[0], parts[1], h))
        elif len(parts) == 3 and parts[0].isdigit() and re.fullmatch(r"[0-9a-f]{32}", parts[2]) \
                and types.get(parts[0]) in ("video", "audio"):
            keep.append("%s%s=%s" % (parts[0], types[parts[0]][0], parts[2]))
    return " ".join(keep) or None


def fingerprints_match(new, old):
    """Same download? Size, length and the streams' shape must agree - and the packet
    hash too, when both copies carry one (decode-verify ran for both)."""
    if not new or not old:
        return False
    for k in ("duration", "size", "video", "audio"):
        if new.get(k) != old.get(k):
            return False
    return not (new.get("ohash") and old.get("ohash") and new["ohash"] != old["ohash"])


def _fp_len(dur):
    m, s = divmod(int(dur or 0), 60)
    return "%d:%02d" % (m, s) if m else "%ss" % int(dur or 0)


def _fp_shape(v):
    return "%dp %s" % (v.get("h") or 0, v.get("codec") or "unknown") if v else "no picture"


def fingerprint_why(new, old):
    """Plain words for what changed between the copy you had and the site's new one."""
    bits = []
    if new and old:
        if new.get("duration") != old.get("duration"):
            bits.append("it runs %s now (was %s)" % (_fp_len(new.get("duration")),
                                                     _fp_len(old.get("duration"))))
        if new.get("video") != old.get("video"):
            bits.append("the picture is %s now (was %s)" % (_fp_shape(new.get("video")),
                                                            _fp_shape(old.get("video"))))
        if new.get("audio") != old.get("audio"):
            bits.append("the sound changed")
        if new.get("size") != old.get("size"):
            bits.append("the file size changed (%s MB vs %s MB)" % (
                round((new.get("size") or 0) / 1e6, 1), round((old.get("size") or 0) / 1e6, 1)))
        elif not bits and new.get("ohash") and old.get("ohash") and new["ohash"] != old["ohash"]:
            bits.append("same shape, different bytes")
    return " and ".join(bits) if bits else "the streams changed"


def site_tagged_path(final, tag):
    """Where the site's copy is filed when both copies are kept: beside the old one,
    with the service's name on it ('Ep 1 (TVNZ+).mp4'), numbered when taken."""
    stem, ext = os.path.splitext(final)
    out = "%s (%s)%s" % (stem, tag, ext)
    n = 2
    while os.path.exists(out):
        out = "%s (%s %d)%s" % (stem, tag, n, ext)
        n += 1
    return out


def stored_fingerprint(history, item, aid, log=lambda t: None):
    """What the archive's copy of this episode was when it landed: the newest history
    entry for the same archive id (or the same address) that carries a fingerprint -
    and for entries from before fingerprints existed, the file's fingerprint read
    fresh off the disk. None when there's nothing to compare against."""
    for e in reversed(list(history or [])):
        if e.get("aid") != aid and e.get("url") != item["url"]:
            continue
        if e.get("fingerprint"):
            return e["fingerprint"]
        f = (e.get("files") or [None])[0]
        if f and os.path.isfile(f):
            log("No stored fingerprint for the old copy - reading it off the file.")
            return media_fingerprint(f)
    return None


def _nz_text_tracks(subs, default_lang="en"):
    """A captions list in any of the shapes the sites use -> the {src, srclang, label}
    entries fetch_text_tracks() saves as subtitle files."""
    out = []

    def add(src, lang="", label="", kind=""):
        src = str(src or "").strip()
        if src.startswith(("http://", "https://")):
            out.append({"src": src, "srclang": str(lang or default_lang).split("-")[0].lower(),
                        "label": str(label or lang or "subtitles"), "kind": kind or "captions"})

    if isinstance(subs, str):
        add(subs)
    elif isinstance(subs, dict):  # {"en": url, "mi": url} - a language -> caption table
        for lang, u in subs.items():
            if isinstance(u, str):
                add(u, lang)
    elif isinstance(subs, list):
        for t in subs:
            if isinstance(t, str):
                add(t)
            elif isinstance(t, dict):
                add(t.get("url") or t.get("src") or t.get("href"),
                    t.get("language") or t.get("srclang") or t.get("lang"),
                    t.get("label") or t.get("name") or t.get("title"), t.get("kind") or "")
    return out


def _nz_num(value):
    """An int when the site's number really is one, else None."""
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return None


def _nz_expired(text, slack=86400):
    """True when an ISO date-time (2026-07-31T20:00:00Z) is clearly in the past."""
    import datetime
    try:
        t = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, OverflowError):
        return False
    return t < time.time() - slack


def _tvnz_post(url, body, headers=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": BROWSER_UA,
                                          **(headers or {})})
    text = err = None
    for attempt in range(3):  # the NZ tunnel hangs up mid-call now and then; a 4xx/5xx is final
        err = None
        try:
            with open_site(req, timeout=30) as r:
                text = r.read().decode("utf-8", "replace")
            break
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:120]
            except Exception:
                pass
            raise NZError("TVNZ+ didn't answer (%s%s)" % (e, (" " + detail) if detail else ""))
        except Exception as e:
            err = e
            if attempt < 2:
                time.sleep(1.5)
    if text is None:
        raise NZError("TVNZ+ didn't answer (%s)" % err)
    try:
        return json.loads(text)
    except ValueError:
        raise NZError("TVNZ+ sent a reply Royal Ripper couldn't read (%s...)" % text[:80])


def _tvnz_tokens():
    return _load_json(TVNZ_TOKEN_FILE, {}) or {}


def tvnz_signin_state():
    """'ready' when a TVNZ+ sign-in is saved and its access token isn't nearly run out."""
    t = _tvnz_tokens()
    return "ready" if t.get("accessToken") and t.get("expiresAt", 0) - 600 > time.time() else "no"


def tvnz_signin_expires_text():
    """How long the saved TVNZ+ sign-in still has, in plain words - '' when the
    tokens don't say, or have already run out."""
    left = (_tvnz_tokens().get("expiresAt") or 0) - time.time()
    if left <= 0:
        return ""
    if left >= 2 * 86400:
        return "about %d days" % round(left / 86400)
    if left >= 3600:
        return "about %d h" % round(left / 3600)
    return "under %d min" % max(5, round(left / 60))


def tvnz_harvest_firefox(log=lambda t: None):
    """Pick up the TVNZ+ sign-in the user made in Firefox (the site signs people in with a
    code from an email, which only a browser can do). Reads a copy of Firefox's
    localStorage database and saves the two identifiers Royal Ripper needs. -> True if new
    tokens were saved."""
    import sqlite3
    saved = False
    for prof in firefox_profiles():
        db = os.path.join(prof, "webappsstore.sqlite")
        if not os.path.isfile(db):
            continue
        copy = os.path.join(tempfile.gettempdir(), "rr-localstorage-%d.sqlite" % os.getpid())
        try:
            shutil.copy2(db, copy)
            for suffix in ("-wal", "-shm"):
                if os.path.exists(db + suffix):
                    shutil.copy2(db + suffix, copy + suffix)
            con = sqlite3.connect(copy)
            rows = dict(con.execute(
                "SELECT key, value FROM webappsstore2 WHERE scope LIKE '%tvnz%' "
                "AND key IN ('accessToken','contactID','deviceref')").fetchall())
            con.close()
        except (OSError, sqlite3.Error) as e:
            log("  (couldn't read Firefox's storage: %s)" % e)
            continue
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(copy + suffix)
                except OSError:
                    pass
        at = rows.get("accessToken") or ""
        if not at:
            continue
        _save_json(TVNZ_TOKEN_FILE, _tvnz_tokens_from(
            at, rows.get("contactID") or "", rows.get("deviceref") or ""))
        saved = True
        break
    return saved


def _tvnz_tokens_from(at, contact, device_ref):
    """The sign-in tokens to save from a browser's identifiers. The access token is a signed
    blob whose middle part says when it runs out."""
    import base64

    tokens = {"accessToken": at, "contactID": contact, "deviceId": device_ref}
    try:
        mid = at.split(".")[1]
        payload = json.loads(base64.urlsafe_b64decode(mid + "=" * (-len(mid) % 4)).decode("utf-8", "replace"))
        tokens["expiresAt"] = float(payload.get("exp") or 0)
    except Exception:
        tokens["expiresAt"] = time.time() + 6 * 24 * 3600
    return tokens


def tvnz_harvest_chromium(log=lambda t: None):
    """Pick up the TVNZ+ sign-in the user made in Edge or Chrome - the same three
    identifiers tvnz_harvest_firefox reads out of Firefox's localStorage, here from the
    browsers' Local Storage files. -> True if new tokens were saved."""
    found = {}
    for origin, name, value in chromium_ls_records():
        if "tvnz" in origin.lower() and name in ("accessToken", "contactID", "deviceref"):
            found.setdefault(origin, {})[name] = value
    for rows in found.values():
        at = rows.get("accessToken") or ""
        if not at:
            continue
        _save_json(TVNZ_TOKEN_FILE, _tvnz_tokens_from(
            at, rows.get("contactID") or "", rows.get("deviceref") or ""))
        return True
    return False


def _tvnz_device_jwt(device_id, secret):
    """The 30-second token TVNZ+'s play service checks on every request: signed with the
    registered device's secret - whose bytes are base64, decoded before signing."""
    import base64
    import hmac

    def part(obj):
        return base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode()).rstrip(b"=").decode()

    head = part({"alg": "HS256", "typ": "JWT"})
    iat = round(time.time(), 3)
    body = part({"deviceId": device_id, "aud": "playback-auth-service", "iat": iat, "exp": iat + 30})
    sig = base64.urlsafe_b64encode(hmac.new(base64.b64decode(secret),
                                            ("%s.%s" % (head, body)).encode(), hashlib.sha256).digest()
                                   ).rstrip(b"=").decode()
    return "%s.%s.%s" % (head, body, sig)


def _tvnz_clean_manifest_url(url):
    """The play service's DASH address asks for the ad-stitched manifest (its ads.*
    query params): the ad breaks then arrive as extra unencrypted periods that split
    the stream into a patchwork downloaders stumble over. Dropping those params yields
    the clean episode as a single period."""
    if not url or "ads." not in url:
        return url
    try:
        parts = urllib.parse.urlsplit(url)
        q = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if not k.startswith("ads.")]
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path,
                                        urllib.parse.urlencode(q), parts.fragment))
    except Exception:
        return url


def tvnz_authorize(content_id, log=lambda t: None):
    """The play data for one TVNZ+ episode: its DASH manifest, Widevine licence and
    captions. Raises TVNZSigninError / TVNZGeoError / NZError, worded for people."""
    tokens = _tvnz_tokens()
    at, contact = tokens.get("accessToken") or "", tokens.get("contactID") or ""
    if not (at and contact) or tvnz_signin_state() != "ready":
        # a sign-in made in a browser since - or a token that has run out - can be picked
        # up from Firefox, Edge or Chrome without bothering anyone
        if tvnz_harvest_firefox(log) or tvnz_harvest_chromium(log):
            tokens = _tvnz_tokens()
            at, contact = tokens.get("accessToken") or "", tokens.get("contactID") or ""
    if not (at and contact):
        raise TVNZSigninError("TVNZ+ needs a one-time sign-in - use 'Sign in to a site' > TVNZ+")
    ent = _tvnz_post(TVNZ_EV + "/getEntitlements", {
        "GetEntitlementsRequestMessage": {
            "contactID": contact, "channelPartnerID": "TVNZ_NZ",
            "apiUser": TVNZ_API_USER, "apiPassword": TVNZ_API_PASSWORD,
            "returnUpgradableFlag": "true", "returnProductAttributes": "true"}},
        {"Authorization": "Bearer " + at})
    ovat = ((ent.get("GetEntitlementsResponseMessage") or {}).get("ovatToken")) or ""
    if not ovat:
        raise TVNZSigninError("The saved TVNZ+ sign-in has run out (they last about a week) - "
                              "sign in again with 'Sign in to a site' > TVNZ+")
    token_req = urllib.request.Request(TVNZ_EDGE + "/oauth2/token", data=urllib.parse.urlencode({
        "client_id": "webclient-ui-app", "client_secret": "f99d00b8-5b20-4c27-983d-d2895f3e9fec",
        "grant_type": "client_credentials", "audience": "edge-service",
        "scope": "offline openid"}).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                 "User-Agent": BROWSER_UA})
    edge_token = None
    err = None
    for attempt in range(3):  # the NZ tunnel hangs up mid-call now and then
        err = None
        try:
            with open_site(token_req, timeout=30) as r:
                edge_token = json.loads(r.read().decode())["access_token"]
            break
        except Exception as e:
            err = e
            if attempt < 2:
                time.sleep(1.5)
    if not edge_token:
        raise NZError("TVNZ+'s play service didn't hand out a play ticket (%s)" % err)
    import uuid
    device = _load_json(TVNZ_DEVICE_FILE, {}) or {}
    device_id, secret = device.get("deviceId") or "", device.get("secret") or ""
    if not device_id:
        # the sign-in minted a device id (the site stores it as 'deviceref' in the browser) -
        # registering that one works; a made-up one is refused as an unknown device
        device_id = tokens.get("deviceId") or str(uuid.uuid4())
    try:
        reg = _tvnz_post(TVNZ_EDGE + "/device/app/register", {"uniqueId": device_id},
                         {"Authorization": "Bearer " + edge_token, "x-authorization": ovat,
                          "x-client-id": "tvnz-tvnz-mobileweb"})
        data = reg.get("data") or {}
        secret = data.get("secret") or secret
        device_id = data.get("deviceId") or device_id
    except NZError as e:
        log("  (TVNZ+ device note: %s)" % e)
    if not (device_id and secret):
        raise NZError("TVNZ+ wouldn't set this device up for playback - sign in again with "
                      "'Sign in to a site' > TVNZ+, then try the download again.")
    _save_json(TVNZ_DEVICE_FILE, {"deviceId": device_id, "secret": secret})
    jwt = _tvnz_device_jwt(device_id, secret)
    auth = _tvnz_post(TVNZ_EDGE + "/media/content/authorize", {
        "deviceName": "mobileweb", "deviceId": device_id, "contentId": content_id,
        "contentTypeId": "vod", "catalogType": "tvepisode", "mediaFormat": "dash",
        "drm": "widevine", "delivery": "streaming", "disableSsai": "false",
        "disableCsai": "false", "deviceManufacturer": "web",
        "deviceModelName": "Chrome browser on Windows", "deviceModelNumber": "Chrome",
        "deviceOs": BROWSER_UA, "supportedAudioCodecs": "mp4a",
        "supportedVideoCodecs": "avc,hevc,av01", "deviceToken": jwt,
    }, {"Authorization": "Bearer " + edge_token, "x-authorization": ovat,
        "x-client-id": "tvnz-tvnz-mobileweb", "x-device-id": jwt, "x-device-type": "web"})
    data = auth.get("data") or {}
    if not data.get("contentUrl"):
        errs = ((auth.get("header") or {}).get("errors") or [{}])[0]
        code = str(errs.get("code") or "")
        if code == "40050151" or "not entitled" in json.dumps(auth).lower():
            # TVNZ+ answers 40050151 for geo AND for a lost entitlement, and the two
            # need opposite fixes (NZ connection vs sign in again) - carry the edge's
            # own words so the log says which one actually happened
            raise TVNZGeoError(
                "TVNZ+ only plays in New Zealand, and this download went out from another "
                "country or lost its entitlement (TVNZ+ said: %s) - check the NZ connection "
                "in Tools > 'Per-site proxies ...', or sign in to TVNZ+ again."
                % (errs.get("description") or code or "not entitled"))
        if code == "40020101":
            raise TVNZSigninError("TVNZ+'s sign-in has run out - sign in again with "
                                  "'Sign in to a site' > TVNZ+")
        raise NZError("TVNZ+ wouldn't start this episode: %s" % json.dumps(auth)[:160])
    for u in (data.get("contentUrl"), data.get("licenseUrl")):
        host = url_host(u or "")
        if host and host not in _NZ_STREAM_HOSTS:
            _NZ_STREAM_HOSTS.append(host)
    data["contentUrl"] = _tvnz_clean_manifest_url(data.get("contentUrl"))
    data["edgeToken"] = edge_token  # the licence proxy refuses requests without it
    return data


def _tvnz_licence_headers(play):
    """The extra headers a TVNZ+ licence request must carry: the play service's edge
    token (its licence proxy answers 401 without one), plus the DASH-IF common access
    token when the response still issues one."""
    headers = {}
    if play.get("edgeToken"):
        headers["Authorization"] = "Bearer " + play["edgeToken"]
    if play.get("licenseToken"):
        headers["common-access-token"] = play["licenseToken"]
    return headers or None


def tvnz_show_episodes(slug, log=lambda t: None):
    """(title, address, season, episode) for a TVNZ+ show - addresses like
    www.tvnz.co.nz/player/tvepisode/<episode>, the form the TVNZ+ recipe reads."""
    try:
        data = (_api_json("%s/content/urn/resource/catalog/tvseries/%s?%s"
                          % (TVNZ_CDN, slug, TVNZ_QUERY), timeout=30).get("data")) or {}
        sid = data.get("id")
    except Exception as e:
        log("  (couldn't read TVNZ+'s show data: %s)" % e)
        return []
    if not sid:
        log("  (TVNZ+'s catalogue doesn't know that show)")
        return []
    out, seen = [], set()
    for page in range(1, 40):  # seasons: shows have a handful, but don't trust that forever
        try:
            res = _api_json("%s/content/series/%s/seasons?pageNumber=%d&pageSize=30&sortBy=snum"
                            "&sortOrder=asc&%s" % (TVNZ_CDN, sid, page, TVNZ_QUERY), timeout=30)
        except Exception as e:
            log("  (couldn't read TVNZ+'s seasons: %s)" % e)
            break
        seasons = res.get("data") or []
        for season in seasons:
            sn = _nz_num(season.get("snum"))
            for page2 in range(1, 200):  # some shows run for decades - page through them
                try:
                    res2 = _api_json("%s/content/series/%s/episodes?seasonId=%s&pageNumber=%d"
                                     "&pageSize=50&sortBy=epnum&sortOrder=asc&%s"
                                     % (TVNZ_CDN, sid, season.get("id"), page2, TVNZ_QUERY), timeout=30)
                except Exception as e:
                    log("  (couldn't read TVNZ+'s episodes: %s)" % e)
                    break
                eps = res2.get("data") or []
                for ep in eps:
                    nu = ep.get("nu") or ""
                    if not nu or nu in seen or _nz_expired(ep.get("ed_dt")):
                        continue
                    seen.add(nu)
                    title = ((ep.get("lon") or [{}])[0].get("n")) or nu
                    en = _nz_num(ep.get("epnum"))
                    label = "S%02dE%02d - %s" % (sn or 0, en or 0, title) if (sn and en) else title
                    out.append((label, "https://www.tvnz.co.nz/player/tvepisode/" + nu,
                                str(sn or ""), str(en or "")))
                if len(eps) < 50:
                    break
        if len(seasons) < 30:
            break
    log("  TVNZ+: %d episodes" % len(out))
    return out


def tvnz_resolve(url, log=lambda t: None):
    """Everything the protected route needs for a TVNZ+ episode. Raises NZError
    (worded for people) when the sign-in, the connection or the episode won't co-operate."""
    m = TVNZ_EPISODE.search(url)
    if not m:
        raise NZError("That's not a TVNZ+ episode address Royal Ripper understands "
                      "(they look like tvnz.co.nz/player/tvepisode/<episode>)")
    content_id = m.group(1)
    title, series, sn, en, ed = content_id, "", None, None, None
    try:
        data = (_api_json("%s/content/urn/resource/catalog/tvepisode/%s?%s"
                          % (TVNZ_CDN, content_id, TVNZ_QUERY), timeout=30).get("data")) or {}
        title = ((data.get("lon") or [{}])[0].get("n")) or title
        series = ((data.get("lostl") or data.get("losetl") or [{}])[0].get("n")) or ""
        sn, en, ed = _nz_num(data.get("snum")), _nz_num(data.get("epnum")), data.get("ed_dt")
    except Exception as e:
        log("  (couldn't read TVNZ+'s catalogue details: %s)" % e)
    play = tvnz_authorize(content_id, log)
    info = {"id": content_id, "title": title, "extractor": "tvnz", "extractor_key": "TVNZ",
            "webpage_url": url}
    if series:
        info["series"] = series
    if sn:
        info["season_number"] = sn
    if en:
        info["episode_number"] = en
    if ed:
        info["expiry_date"] = ed
    label = ("%s S%02dE%02d - %s" % (series, sn, en, title) if series else "S%02dE%02d - %s" % (sn, en, title)) \
        if (sn and en) else title
    return {"fname": "%s [%s].mp4" % (nice_name(label), content_id), "info": info,
            "source": {"src": play["contentUrl"],
                       "key_systems": {"com.widevine.alpha": {"license_url": play.get("licenseUrl") or ""}}},
            "text_tracks": _nz_text_tracks(play.get("subtitle")),
            "licence_headers": _tvnz_licence_headers(play)}


def threenow_show_episodes(show_id, slug="", log=lambda t: None):
    """(title, address, season, episode) for a ThreeNow show, from the site's own catalogue."""
    try:
        data = _api_json("%s/shows/%s" % (THREENOW_API, show_id), timeout=30)
    except Exception as e:
        log("  (couldn't read ThreeNow's show data: %s)" % e)
        return []
    out = []
    for season in data.get("seasons") or []:
        sn = _nz_num(season.get("seasonNumber") or season.get("order"))
        for ep in season.get("episodes") or []:
            vid = str(ep.get("videoId") or "")
            if not vid or not ep.get("externalMediaId"):
                continue
            en = _nz_num(ep.get("episode"))
            tail = "/episode-%d/mac_sh_%s/%s" % (en, show_id, vid) if en else "/mac_sh_%s/%s" % (show_id, vid)
            title = ep.get("name") or "Episode %s" % (en or "?")
            label = "S%02dE%02d - %s" % (sn or 0, en or 0, title) if (sn and en) else title
            out.append((label, "https://www.threenow.co.nz/shows/%s%s" % (slug, tail),
                        str(sn or ""), str(en or "")))
    log("  ThreeNow: %d episodes" % len(out))
    return out


# ---- air dates: what the watch list waits for ---------------------------------------
# ThreeNow's catalogue dates every episode (availableDate, else airedDate, written
# like 2026-12-10T20:59:00+13:00). A watch check holds an episode dated after today
# and notes it on the watch entry instead of queueing a download the site can't
# serve yet; the first check after the date queues it. Every other site - and any
# read that fails - behaves exactly as it did before air dates.

def _air_day(value):
    """The 'YYYY-MM-DD' inside a site's air-date string, or '' when it carries
    no date that parses."""
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(value or ""))
    if not m:
        return ""
    try:
        time.strptime(m.group(1), "%Y-%m-%d")
    except ValueError:
        return ""
    return m.group(1)


def _pretty_day(day):
    """'Sat 14 Nov' for a 'YYYY-MM-DD' air date - the raw text when it won't parse."""
    try:
        return time.strftime("%a %d %b", time.strptime(day, "%Y-%m-%d"))
    except (ValueError, TypeError):
        return day or ""


def threenow_air_dates(show_id, log=lambda t: None):
    """{videoId: 'YYYY-MM-DD'} - the day each of a ThreeNow show's episodes goes
    up, from the same catalogue the episode list reads (availableDate when the
    episode has one, else airedDate). {} when the catalogue can't be read, so the
    watch list keeps yesterday's behavior."""
    try:
        data = _api_json("%s/shows/%s" % (THREENOW_API, show_id), timeout=30)
    except Exception as e:
        log("  (couldn't read ThreeNow's air dates: %s)" % e)
        return {}
    out = {}
    for season in data.get("seasons") or []:
        for ep in season.get("episodes") or []:
            vid = str(ep.get("videoId") or "")
            day = _air_day(ep.get("availableDate") or ep.get("airedDate"))
            if vid and day:
                out[vid] = day
    return out


def hold_future_episodes(eps, dates, today):
    """Split a show's episode list the air-time aware way: (keep, held). |held|
    are the episodes dated after |today| ({'label', 'ep', 'date'}, earliest
    first); the rest queue on as always, and an episode without a date always
    keeps - a site that doesn't say never holds anything back."""
    keep, held = [], []
    for label, url, sn, en in eps:
        day = dates.get(url.rsplit("/", 1)[-1]) or ""
        if day and day > today:
            held.append({"label": label, "ep": url, "date": day})
        else:
            keep.append((label, url, sn, en))
    held.sort(key=lambda h: h["date"])
    return keep, held


def expect_air_note(held):
    """Plain words for what the watch list is waiting for, earliest date first."""
    day = _pretty_day(held[0]["date"])
    if len(held) == 1:
        return "%s airs %s - will queue it then." % (held[0]["label"], day)
    return "%d new episodes air from %s - will queue them then." % (len(held), day)


def air_due(entries, today=None):
    """True when a watch entry is waiting for an episode whose air day has
    arrived - that is the catch-up check on next start (the site's own listing
    still decides what actually queues)."""
    day = today or time.strftime("%Y-%m-%d")
    for w in entries or []:
        d = (w.get("expect_air") or {}).get("date") or ""
        if d and d <= day:
            return True
    return False


def _threenow_playback(mid):
    """The Brightcove playback document for one episode's media id (anonymous, just
    the policy key header). The one fetcher for the whole ThreeNow chain - liveness
    probes and resolve share it, so a probed episode's play data is never fetched twice."""
    return _api_json("https://edge.api.brightcove.com/playback/v1/accounts/%s/videos/%s"
                     % (THREENOW_ACCOUNT, mid),
                     headers={"BCOV-Policy": THREENOW_POLICY,
                              "Accept": "application/json;application/vnd.brightcove.v1+json"},
                     timeout=30)


def _threenow_alive(media_id):
    """True when ThreeNow's player still serves an episode - its play data answers.
    The catalogue keeps listing episodes the player has let expire; the playback
    API answers honestly from any country, and an expired copy is a 403 there.
    A read that FAILED (timeout, the proxy down) is not the player saying 'expired':
    that raises, so the caller can tell the two apart."""
    try:
        _threenow_playback(media_id)
        return True
    except urllib.error.HTTPError as e:
        if e.code in (400, 401, 403, 404):
            return False  # the player saying it no longer serves the episode
        raise


def _threenow_hop(data, vid, slug, show_id, log=lambda t: None, limit=6):
    """When the player has let an episode go (its copy expired - the catalogue still
    lists it): the nearest episode of the same show it still serves, catch-up style,
    walking down from the asked-for episode first, then up past it. Episodes dated
    ahead, trailers and previews, and episodes the history already has are never
    picked. -> (episode, season#, episode#, videoId, mediaId, playData) with the play
    data the winning probe already fetched, so the resolve never re-fetches it; None
    when the asked-for episode can't be placed in the catalogue; NZError (plain words)
    when nothing new still plays or the probes couldn't reach the player at all."""
    today = time.strftime("%Y-%m-%d")
    seen = set()
    for e in load_history():
        if isinstance(e, dict):
            seen |= _url_keys(e.get("url"))
    req, cands = None, []
    for season in data.get("seasons") or []:
        sn2 = _nz_num(season.get("seasonNumber") or season.get("order")) or 0
        for ep2 in season.get("episodes") or []:
            vid2 = str(ep2.get("videoId") or "")
            if not vid2:
                continue
            en2 = _nz_num(ep2.get("episode")) or 0
            if vid2 == vid:
                req = (sn2, en2)
                continue
            mid2, name2 = ep2.get("externalMediaId") or "", ep2.get("name") or ""
            if not mid2 or any(w in name2.lower() for w in ("trailer", "preview")):
                continue
            day = _air_day(ep2.get("availableDate") or ep2.get("airedDate"))
            if day and day > today:
                continue  # not up yet - the player can't serve it
            u2 = ("https://www.threenow.co.nz/shows/%s/episode-%d/mac_sh_%s/%s"
                  % (slug, en2, show_id, vid2)) if en2 else \
                 ("https://www.threenow.co.nz/shows/%s/mac_sh_%s/%s"
                  % (slug, show_id, vid2))
            cands.append(((sn2, en2), ep2, sn2, en2, vid2, mid2, name2, u2))
    if req is None:
        return None
    below = sorted((c for c in cands if c[0] <= req), key=lambda c: c[0], reverse=True)
    above = sorted((c for c in cands if c[0] > req), key=lambda c: c[0])
    alive_but_had, probed = None, 0
    for _key, ep2, sn2, en2, vid2, mid2, name2, u2 in below + above:
        label2 = "S%02dE%02d - %s" % (sn2 or 0, en2 or 0, name2) if (sn2 and en2) else name2
        already_had = bool(_url_keys(u2) & seen)
        if already_had:
            if alive_but_had is None and probed < limit:
                probed += 1  # a history-had candidate costs a probe too
                try:
                    if _threenow_alive(mid2):
                        alive_but_had = label2  # something still plays, but it's not new
                except (urllib.error.URLError, OSError, http.client.HTTPException) as e2:
                    raise NZError("Couldn't reach ThreeNow to look for another episode "
                                  "(%s) - check the connection and try again." % e2)
            continue
        if probed >= limit:
            break
        probed += 1
        try:
            v2 = _threenow_playback(mid2)
        except urllib.error.HTTPError:
            log("  The player's copy of %s has expired too - trying the next one down." % label2)
            continue
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e2:
            raise NZError("Couldn't reach ThreeNow to look for another episode (%s) - "
                          "check the connection and try again." % e2)
        return ep2, sn2, en2, vid2, mid2, v2
    if alive_but_had:
        raise NZError("ThreeNow's player no longer serves that episode (its copy has expired), "
                      "and the newest one it still serves, %s, is already in your history - "
                      "nothing new to grab." % alive_but_had)
    raise NZError("ThreeNow's player no longer serves that episode - its copy has expired. "
                  "The catalogue keeps listing it, but the player won't play it any more.")


def threenow_resolve(url, log=lambda t: None):
    """Everything the protected route needs for a ThreeNow episode - works from any country:
    the site's geo wall lives in its player, not its APIs."""
    m = THREENOW_EPISODE.search(url)
    if not m:
        if re.search(r"threenow\.co\.nz/(?:movies|shorts)/", url or "", re.I):
            raise NZError("ThreeNow movies aren't in yet - TV-series episodes download fine "
                          "(addresses like threenow.co.nz/shows/<show>/episode-1/mac_sh_.../mac_...).")
        raise NZError("That's not a ThreeNow episode address Royal Ripper understands "
                      "(they look like threenow.co.nz/shows/<show>/episode-1/mac_sh_.../mac_...)")
    slug, show_id, vid = m.groups()
    try:
        data = _api_json("%s/shows/%s" % (THREENOW_API, show_id), timeout=30)
    except Exception as e:
        raise NZError("Couldn't read ThreeNow's show data: %s" % e)
    ep = sn = None
    for season in data.get("seasons") or []:
        for cand in season.get("episodes") or []:
            if str(cand.get("videoId") or "") == vid:
                ep, sn = cand, _nz_num(season.get("seasonNumber") or season.get("order"))
                break
        if ep:
            break
    if not ep:
        raise NZError("ThreeNow's catalogue doesn't list that episode any more - it may have "
                      "left the service.")
    media_id = ep.get("externalMediaId") or ""
    show = ep.get("showTitle") or data.get("name") or ""
    en = _nz_num(ep.get("episode"))
    if not media_id:
        raise NZError("ThreeNow's catalogue entry for that episode holds no play data.")

    def _label(e, s, n):
        t = e.get("name") or "Episode"
        return "S%02dE%02d - %s" % (s or 0, n or 0, t) if (s and n) else t

    try:
        v = _threenow_playback(media_id)
    except Exception as e:
        # a 400/403/404 here is the player saying it no longer serves the episode
        # (its copy expired; the catalogue keeps listing it) - anything else is a
        # read that failed, which gets the old honest error
        if getattr(e, "code", None) not in (400, 401, 403, 404):
            raise NZError("Couldn't read ThreeNow's play data (%s) - if this says the video "
                          "isn't found, the episode may have left the service." % e)
        asked = _label(ep, sn, en)
        try:
            hop = _threenow_hop(data, vid, slug, show_id, log)
        except NZError:
            raise
        except Exception as e2:  # the hop's probes couldn't reach the player either
            raise NZError("Couldn't read ThreeNow's play data (%s) - and looking for another "
                          "episode failed too (%s)." % (e, e2))
        if hop is None:
            raise NZError("Couldn't read ThreeNow's play data (%s) - if this says the video "
                          "isn't found, the episode may have left the service." % e)
        ep, sn, en, vid, media_id, v = hop  # v: the winner's play data, fetched once
        url = ("https://www.threenow.co.nz/shows/%s/episode-%d/mac_sh_%s/%s" % (slug, en, show_id, vid)
               if en else "https://www.threenow.co.nz/shows/%s/mac_sh_%s/%s" % (slug, show_id, vid))
        log("ThreeNow's player has let %s go - grabbing %s instead (the newest episode "
            "the player still serves)." % (asked, _label(ep, sn, en)))
    src = wv = None
    for s in v.get("sources") or []:
        ks = s.get("key_systems") or {}
        if isinstance(ks.get("com.widevine.alpha"), dict) and s.get("src") \
                and (s.get("type") == "application/dash+xml" or ".mpd" in str(s.get("src"))):
            src, wv = s["src"], ks["com.widevine.alpha"]
            break
    if not src:
        raise NZError("ThreeNow's play data holds no Widevine stream for that episode.")
    licence = (wv or {}).get("license_url") or ""
    mpd_text = None
    try:  # the manifest carries a fresher licence address than the catalogue reply
        req = urllib.request.Request(src, headers={"User-Agent": BROWSER_UA,
                                                   "Referer": "https://www.threenow.co.nz/"})
        with open_site(req, timeout=30) as r:
            mpd_text = r.read().decode("utf-8", "replace")
        m2 = re.search(r'bc:licenseAcquisitionUrl="([^"]+)"', mpd_text)
        if m2:
            licence = m2.group(1).replace("&amp;", "&")
    except Exception:
        mpd_text = None
    label = _label(ep, sn, en)
    info = {"id": vid, "title": label, "extractor": "threenow", "extractor_key": "ThreeNow",
            "webpage_url": url}
    if show:
        info["series"] = show
    if sn:
        info["season_number"] = sn
    if en:
        info["episode_number"] = en
    if ep.get("expiryDate") and not _nz_expired(ep.get("expiryDate"), 0):
        info["expiry_date"] = ep.get("expiryDate")
    return {"fname": "%s [%s].mp4" % (nice_name(label), vid), "info": info,
            "source": {"src": src, "key_systems": {"com.widevine.alpha": {"license_url": licence}}},
            "text_tracks": [t for t in (v.get("text_tracks") or []) if isinstance(t, dict)],
            "mpd_text": mpd_text}


def nz_resolve(site, url, log=lambda t: None):
    """The NZ recipe read: the site's own APIs -> the protected route's shape."""
    if site == "threenow.co.nz":
        return threenow_resolve(url, log)
    return tvnz_resolve(url, log)


def nz_prot_pssh(prot, url, resolve, log=lambda t: None, stop=None, sleep=time.sleep):
    """A protected NZ stream's init data, with the NZ connection's weather in mind.

    The manifest fetch inside mpd_pssh_and_heights already waits out short
    flaps; a burst that outlasts it also outlives the play data (TVNZ+'s
    contentUrl ages), so each round waits, re-reads the episode for a fresh
    address and reads its manifest again. |resolve| None (the non-NZ sites)
    keeps the single read the route always did. -> (pssh, heights, manifest
    text, prot), with |prot| the play data the last round ended on."""
    def read(p):
        src = seven_renditions(p["source"].get("src"), url)
        return mpd_pssh_and_heights(src, url, p.get("mpd_text")), src
    (pssh, heights, text), _src = read(prot)
    for _ in range(2):
        if pssh or text or resolve is None or (stop and stop()):
            break
        log("The stream's manifest didn't come through - waiting 30s and reading "
            "the episode again.")
        sleep(30)
        if stop and stop():
            break
        try:
            prot = resolve()
        except Exception as e:
            log("  (reading the episode again didn't work: %s)" % e)
            break
        (pssh, heights, text), _src = read(prot)
    return pssh, heights, text, prot


SBS_HEADERS = {"User-Agent": BROWSER_UA,
               "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
               "Accept-Language": "en-AU,en;q=0.9", "Sec-Fetch-Dest": "document",
               "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none",
               "Upgrade-Insecure-Requests": "1"}
# (no Accept-Encoding: urllib can't decompress brotli; and SBS's pages 404 a plain
# urllib read - they want the whole browser header set)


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

    # 2. the catalogue API the listing used before SBS retired it (fallback)
    if not out:
        try:
            search = _api_json("https://content-search.pr.sbsod.com/catalogue?%s" % urllib.parse.urlencode(
                {"q": slug.replace("-", " "), "limit": 30}),
                headers={"x-api-key": SBS_API_KEY, "accept-language": "en"}, timeout=20)
        except Exception as e:
            log("  (couldn't search SBS's catalogue: %s)" % e)
            search = None
        uuid = ""
        for d in _walk(search or {}):
            if d.get("slug") == slug and d.get("id") and \
                    d.get("entityType") in ("TV_SERIES", "NEWS_SERIES", "SPORTS_SERIES",
                                            "TV_PROGRAM", "NEWS_PROGRAM", "SPORTS_PROGRAM"):
                uuid = d["id"]
                break
        if not uuid:
            log("  (SBS's catalogue doesn't know %s)" % slug)
        for base in ("tv-series", "tv-programs") if uuid else ():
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
    log("  SBS: %d episodes" % len(out))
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


# ------------------------------------------------------------ live recording
def stream_address(url, o, log=lambda t: None):
    """(kind, address) for a live page: ("hls", stream URL) via yt-dlp, else ("streamlink", url)."""
    if re.search(r"\.(m3u8|mpd)(\?|$)", url, re.I):
        return "hls", url
    exe = tool_path("yt-dlp")
    if exe:
        args = [exe, "--ignore-config", "--no-warnings", "-g", "-f", "b/bv*+ba", "--no-playlist"] + \
            tls_args() + plugin_args(exe)
        if o.get("cookies", "None") != "None":
            args += ["--cookies-from-browser", o["cookies"]]
        p = proxy_for(url)
        if p:
            args += ["--proxy", p]
        try:
            r = subprocess.run(args + ["--", url], capture_output=True, text=True, timeout=90,
                               encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
            lines = [l.strip() for l in r.stdout.splitlines() if l.strip().startswith("http")]
            if r.returncode == 0 and lines:
                return "hls", lines[0]
            log("yt-dlp couldn't find a live stream there%s" % (": " + r.stderr.strip().splitlines()[-1]
                                                              if r.stderr.strip() else ""))
        except (OSError, subprocess.SubprocessError) as e:
            log("yt-dlp couldn't run: %s" % e)
    if tool_path("streamlink"):
        log("Trying Streamlink instead ...")
        return "streamlink", url
    raise RuntimeError("no live stream found on that page (and Streamlink isn't installed)")


def record_live(url, seconds, out, o, on_progress, set_proc, log, stopped=lambda: False):
    """Record a live stream for `seconds` into `out` (.mkv). Raises RuntimeError on failure."""
    kind, addr = stream_address(url, o, log)
    ffmpeg = tool_path("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is missing")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    ts = os.path.splitext(out)[0] + ".recording.ts"
    if kind == "hls":
        args = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1",
                "-user_agent", "Mozilla/5.0", "-i", addr, "-t", str(int(seconds)), "-map", "0:v?", "-map", "0:a?",
                "-c", "copy", "-f", "mpegts", ts]
    else:
        args = [tool_path("streamlink"), "--hls-duration", "%d:%02d:%02d" % (seconds // 3600, seconds % 3600 // 60, seconds % 60),
                "--force", "-o", ts, addr, "best"]
    log("Recording %d min from %s" % (seconds // 60, "the stream" if kind == "hls" else "Streamlink"))
    started = time.time()
    p = popen(args)
    set_proc(p)
    tail = []
    for line in p.stdout:
        line = line.strip()
        if line.startswith("out_time_ms="):
            try:
                on_progress(min(100.0, int(line[12:]) / 1e6 * 100 / seconds))
            except ValueError:
                pass
        elif kind != "hls":
            on_progress(min(100.0, (time.time() - started) * 100 / seconds))
        if line and not line.startswith(("frame=", "fps=", "stream_", "bitrate=", "total_size=", "out_time",
                                         "dup_frames=", "drop_frames=", "speed=", "progress=")):
            tail.append(line)
            tail = tail[-6:]
    p.wait()
    if not os.path.isfile(ts) or os.path.getsize(ts) < 10000:
        if os.path.exists(ts):
            os.remove(ts)
        if stopped():
            raise RuntimeError("stopped")
        raise RuntimeError(tail[-1] if tail else "nothing was recorded")
    r = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-i", ts, "-map", "0",
                        "-c", "copy", out], capture_output=True, text=True, creationflags=NO_WINDOW)
    if r.returncode == 0 and os.path.isfile(out):
        os.remove(ts)
        return out
    log("Couldn't tidy the recording into MKV, kept it as .ts")
    final = os.path.splitext(out)[0] + ".ts"
    os.replace(ts, final)
    return final


# ------------------------------------------------------------ disk, notifications
def disk_free_gb(path):
    while path and not os.path.isdir(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    try:
        return shutil.disk_usage(path or ".").free / 1024 ** 3
    except OSError:
        return None


def disk_minimum_gb(value):
    """The low-space limit, in GB, out of a settings string ('' or nonsense = 0)."""
    try:
        return float(str(value).strip() or 0)
    except (TypeError, ValueError):
        return 0.0


def start_disk_note(free, minimum):
    """The heads-up before a queue starts on a drive under its low-space limit -
    None when the drive is fine (or can't be measured). The queue also pauses by
    itself before each download; this is the friendly word before it starts."""
    if free is None or minimum <= 0 or free >= minimum:
        return None
    return ("Only %.1f GB free on the save drive - under the %g GB minimum in Settings.\n\n"
            "The queue pauses by itself when the drive runs out of room. Start anyway?"
            % (free, minimum))


def notify(title, message, sound=True):
    """A Windows notification (tray balloon) and sound. Quietly does nothing elsewhere.
    Title and message travel as environment variables, never inside the script text:
    a show named Don't ; rm $(x) can't break out of the PowerShell quoted that way."""
    if not IS_WIN:
        return
    if sound:
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:
            pass
    ps = ("Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
          "$n = New-Object System.Windows.Forms.NotifyIcon; $n.Icon = [System.Drawing.SystemIcons]::Information; "
          "$n.Visible = $true; $n.ShowBalloonTip(8000, $env:RR_TITLE, $env:RR_MSG, 'Info'); "
          "Start-Sleep -Seconds 9; $n.Dispose()")
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                         creationflags=NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env=dict(os.environ, RR_TITLE=title, RR_MSG=message))
    except OSError:
        pass


def set_titlebar_dark(win, dark):
    """Dark Windows title bar to match dark mode (Windows 10 2004+ / 11)."""
    if not IS_WIN:
        return
    try:
        import ctypes
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        val = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)) == 0:
                break
    except Exception:
        pass


# ------------------------------------------------------------ history and watch list
def add_history(entry):
    try:
        with open(HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass
    _HIST_CACHE["key"] = None  # the next read must see the new line, mtime granularity be damned


_HIST_CACHE: dict = {"key": None, "out": []}  # (file, mtime) -> parsed lines; the history
                                             # is re-read too often for a full parse each call


def load_history():
    try:
        key = (HISTORY_FILE, os.path.getmtime(HISTORY_FILE))
    except OSError:
        key = (HISTORY_FILE, None)
    if _HIST_CACHE["key"] == key:
        return list(_HIST_CACHE["out"])
    out = []
    try:
        with open(HISTORY_FILE, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                    if isinstance(e, dict):
                        out.append(e)
                except ValueError:
                    pass
    except OSError:
        pass
    _HIST_CACHE["key"] = key
    _HIST_CACHE["out"] = out
    return list(out)


def _url_keys(url):
    """The ways one episode's address is recognised again: written loosely (the
    scheme, www, a trailing slash and anything after # don't matter), the same
    without its query string, and - ThreeNow spells its episode addresses two
    ways - without the episode-N step. A youtube-style address keeps its query,
    because that's where the video's id lives."""
    u = re.sub(r"^[a-z]+://(www\.)?", "", str(url or "").lower()).split("#", 1)[0]
    u = u.rstrip("/")
    keys = {u}
    if "?" in u:
        base = u.split("?", 1)[0].rstrip("/")
        keys.add(u if re.search(r"(?:^|[?&])v=[^&]+", u) else base)
    keys.add(re.sub(r"/episode-\d+(?=/)", "", u).rstrip("/"))
    return keys


def unseen_episodes(urls, history=None):
    """The queue-only-new preference: which of a show's episode addresses the
    history doesn't have yet. -> (kept, how many were skipped)."""
    seen = set()
    for e in (load_history() if history is None else history):
        if isinstance(e, dict):
            seen |= _url_keys(e.get("url"))
    kept = [u for u in urls if not (_url_keys(u) & seen)]
    return kept, len(urls) - len(kept)


def load_watch():
    try:
        with open(WATCH_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return [w for w in d if isinstance(w, dict) and w.get("url")] if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def save_watch(items):
    try:
        with open(WATCH_FILE, "w", encoding="utf-8") as f:
            json.dump(items, f, indent=2, ensure_ascii=False)
    except OSError:
        pass


def stamp_age(path):
    try:
        return time.time() - float(open(path).read().strip())
    except (OSError, ValueError):
        return float("inf")


def write_stamp(path):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(str(time.time()))
    except OSError:
        pass


def list_entries(exe, url, o, log=lambda t: None):
    """Everything a season / series / playlist / feed / channel page holds, for the episode
    picker. -> [{"title", "url", "season", "episode", "items"}]"""
    show = ten_show_slug(url)
    if show:
        out = []
        for season in ten_show_seasons(show, log):
            out += list_entries(exe, season, o, log) if "/tpv" not in season else \
                [{"title": season.rsplit("/", 1)[-1], "url": season}]
        return out
    host = url_host(url)
    if host_matches(host, "10.com.au") or host_matches(host, "10play.com.au"):
        eps = ten_season_episodes(url, log)
        if eps:
            return [{"title": t, "url": u, "season": "", "episode": re.sub(r"\D", "", t) or ""}
                    for t, u in eps]
    if IVIEW_LIST.search(url):
        return [{"title": t, "url": u, "season": "", "episode": "show"} for t, u in iview_shows(url, log)]
    m = SEVENPLUS_SHOW.search(url)
    if m:
        return [{"title": t, "url": u, "season": "", "episode": ""} for t, u in sevenplus_episodes(m.group(1), log)]
    m = NINENOW_SHOW.search(url)
    if m:
        return [{"title": t, "url": u, "season": "", "episode": ""} for t, u in ninenow_episodes(m.group(1), log)]
    m = TVNZ_SHOW.search(url)
    if m:
        return [{"title": t, "url": u, "season": s, "episode": e}
                for t, u, s, e in tvnz_show_episodes(m.group(1), log)]
    m = THREENOW_SHOW.search(url)
    if m:
        return [{"title": t, "url": u, "season": s, "episode": e}
                for t, u, s, e in threenow_show_episodes(m.group(2), m.group(1), log)]
    m = SBS_SHOW.search(url)
    if m:
        return [{"title": t, "url": u, "season": "", "episode": ""} for t, u in sbs_episodes(m.group(1), m.group(2), log)]
    m = IVIEW_SHOW.search(url)
    if m:
        return [{"title": t, "url": u, "season": "", "episode": ""} for t, u in iview_show_episodes(m.group(1), log)]
    target = url
    if is_audio_page(url) or o.get("mode") == "Audio":
        target = find_feed(url) or url
    args = [exe, "--ignore-config", "--no-colors", "--encoding", "utf-8", "--flat-playlist", "--yes-playlist",
            "--simulate", "--print", "%()j"] + tls_args() + plugin_args(exe)
    if o.get("cookies", "None") != "None":
        args += ["--cookies-from-browser", o["cookies"]]
    r = subprocess.run(args + split_extra(o.get("extra", "")) + ["--", target], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=300, creationflags=NO_WINDOW)
    out = []
    for n, line in enumerate((l for l in r.stdout.splitlines() if l.startswith("{")), 1):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        u = e.get("url") if str(e.get("url", "")).startswith("http") else e.get("webpage_url")
        entry = {"title": e.get("title") or e.get("episode") or e.get("id") or "item %d" % n,
                 "season": e.get("season_number") or "", "episode": e.get("episode_number") or "",
                 "date": e.get("release_date") or e.get("upload_date") or ""}
        if str(u or "").startswith("http") and u != target and "__youtubedl_smuggle" not in u:
            entry["url"] = u
        else:  # no separate address: download it from the list by its position
            entry.update(url=target, items=str(e.get("playlist_index") or n))
        out.append(entry)
    if not out and r.returncode != 0:
        err = [l for l in r.stderr.splitlines() if l.startswith("ERROR")]
        raise RuntimeError(err[-1][7:] if err else "couldn't read that page")
    return out


# ------------------------------------------------------------ 1.0.8: Royal Ripper updates and bug reports on GitHub
APP_REPO = "cookedagain/Royal-Ripper"
APP_REPO_URL = "https://github.com/" + APP_REPO
APP_ASSET = r"^(RoyalRipper|the Rip Pack)-v[\d.]+\.zip$"  # the zip attached to each release
LAST_APP_CHECK_FILE = os.path.join(BIN_DIR, ".last-app-check")
APP_UPDATE_DIR = os.path.join(BIN_DIR, ".app-update")


def version_tuple(v):
    """'v1.0.10' -> (1, 0, 10); anything that isn't a version -> ()."""
    m = re.match(r"^\s*[vV]?(\d+(?:\.\d+)*)", v or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


# A checksum that ships with the same release only catches CORRUPTION (a broken upload,
# a bad mirror): whoever can replace the release zip on GitHub could replace the checksum
# file too. It is still worth checking - a silent bit-flip would otherwise install broken
# code - but it isn't proof of authenticity.
# TODO: sign releases with minisign (ship a public key constant in the app, check a
# .minisig file next to the zip). Not implemented yet.
def check_app_update():
    """Ask GitHub for the newest Royal Ripper release. With 'Get beta updates' on, betas
    (GitHub pre-releases, tagged with the plain next version number - no -beta suffix) count
    too and the highest one wins; drafts never do. OFF, only /releases/latest is asked.
    -> {"version", "zip", "page", "notes", "prerelease"} if it's newer than this one, else None."""
    want_beta = bool((load_settings() or {}).get("beta_updates"))
    if want_beta:
        rel, best = None, ()
        for r in gh_json(GITHUB_API + "/repos/" + APP_REPO + "/releases?per_page=20") or []:
            if r.get("draft"):
                continue  # a draft is the owner's staging copy; nobody else can download it
            t = version_tuple(r.get("tag_name") or "")
            if not t:
                continue
            if t > best or (t == best and rel is not None and rel.get("prerelease")
                            and not r.get("prerelease")):  # equal version: the stable wins
                rel, best = r, t
        if rel is None:
            return None
    else:
        rel = gh_json(GITHUB_API + "/repos/" + APP_REPO + "/releases/latest")
        if rel.get("draft") or rel.get("prerelease"):  # a proper stable is the only thing OFF offers
            return None
    tag = rel.get("tag_name") or ""
    if not version_tuple(tag) or version_tuple(tag) <= version_tuple(VERSION):
        return None
    asset = next((a for a in rel.get("assets") or [] if re.match(APP_ASSET, a.get("name") or "", re.I)), None)
    return {"version": tag.lstrip("vV"), "zip": asset.get("browser_download_url") if asset else None,
            "page": rel.get("html_url") or APP_REPO_URL + "/releases/latest", "notes": rel.get("body") or "",
            "prerelease": bool(rel.get("prerelease"))}


# ---- app checkup: the mechanic's report, read-only ----------------------------------
# One button that looks the whole machine over and says what it saw: the tools,
# the sign-ins, the sites, the NZ connection, the drive, the settings file and the
# update state. Every line carries an OK / NOTE / FIX verdict in plain words, and
# the only write it ever makes is the one-byte probe that proves the download
# folder takes writes. 'Check the installation' is the one that mends; this one
# only looks. Complements 'Test all channels' (that tests the channels; this tests
# the environment around them).

CORE_CHECKUP_TOOLS = (("yt-dlp", "--version"), ("ffmpeg", "-version"),
                      ("N_m3u8DL-RE", "--version"), ("ffprobe", "-version"))
EXTRA_CHECKUP_TOOLS = ("aria2c", "streamlink", "mkvmerge", "SubtitleEdit", "7zr")


def _probe_runnable(name, flag):
    """(first line of the tool's version ask, '') when the tool is there and runs,
    ('', 'not installed') when it isn't, ('', why) when it wouldn't run."""
    path = tool_path(name)
    if not path:
        return "", "not installed"
    try:
        out = subprocess.run([path, flag], capture_output=True, text=True, timeout=30,
                             encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        first = ((out.stdout or out.stderr or "").strip().splitlines() or [""])[0]
        return (scrub(first[:80]), "") if first else ("", "no answer")
    except (OSError, subprocess.SubprocessError) as e:
        return "", str(e)


def checkup_core_tools():
    """yt-dlp, ffmpeg, N_m3u8DL-RE and ffprobe: present and actually runnable."""
    missing, broken, good = [], [], []
    for name, flag in CORE_CHECKUP_TOOLS:
        first, err = _probe_runnable(name, flag)
        if err == "not installed":
            missing.append(name)
        elif err:
            broken.append("%s (%s)" % (name, err))
        else:
            good.append("%s %s" % (name, first))
    if missing or broken:
        parts = (["missing: %s" % ", ".join(missing)] if missing else []) + \
                (["won't run: %s" % ", ".join(broken)] if broken else [])
        return "FIX", "%s - Tools > 'Check the installation' mends the tools" % "; ".join(parts)
    return "OK", "all four run: %s" % "; ".join(good)


def checkup_extra_tools():
    """aria2c, streamlink, mkvmerge, SubtitleEdit, 7zr: nice to have, not vital."""
    missing, good = [], []
    for name in EXTRA_CHECKUP_TOOLS:
        if not tool_path(name):
            missing.append(name)
        else:
            good.append("%s: %s" % (name, tool_version(name)))
    if missing:
        return "NOTE", "here: %s. missing: %s (their jobs fall back to the built-ins where one exists)" % (
            "; ".join(good) or "nothing", ", ".join(missing))
    return "OK", "all five are here: %s" % "; ".join(good)


def checkup_signins():
    """The sign-in sites, with the one checker the sign-in dialogs all share."""
    pref = (load_settings() or {}).get("signin_browser") or None
    states, good = [], 0
    for name, _url, domain in SIGNIN_SITES:
        if domain == "10.com.au":  # email + password, not browser cookies
            if saved_login_usable(domain):
                good += 1
                states.append("10: email + password saved on this PC")
            else:
                states.append("10: no saved sign-in (a session one may still work)")
            continue
        browser, state = signin_state(domain, pref)
        if state == "ready":
            good += 1
            words = "saved tokens" if browser == "tvnz" else BROWSER_LABEL.get(browser, browser)
            if browser == "tvnz":
                left = tvnz_signin_expires_text()
                if left:
                    words += ", runs out in %s" % left
                    if "day" not in left:
                        words += " - sign in again to refresh it"
            states.append("%s: signed in (%s)" % (name, words))
        elif name == "9Now" and state in ("visited", "no", "noprofile"):
            good += 1
            states.append("9Now: downloads work without signing in")
        else:
            states.append("%s: not signed in" % name)
    verdict = "OK" if good == len(SIGNIN_SITES) else "NOTE"
    return verdict, "%d of %d signed in - %s" % (good, len(SIGNIN_SITES), "; ".join(states))


def checkup_sites():
    """The services' own servers, by the same polite probes the site status uses."""
    words, rough = [], []
    for target in STATUS_TARGETS:
        verdict, detail = site_status(target)
        words.append("%s: %s" % (target[0], detail))
        if verdict != "fine":
            rough.append(target[0])
    if rough:
        return "NOTE", "%s - nothing to fix on your side, wait it out. %s" % (
            " and ".join(rough), "; ".join(words))
    return "OK", "all %d answering fine" % len(STATUS_TARGETS)


def checkup_nz():
    """The NZ connection, by the plain-English verdict the NZ recipes use."""
    words = nz_connection_test()
    if "works:" in words:
        return "OK", words
    if "didn't work" in words:
        return "FIX", words
    return "NOTE", words  # none set, or answering from the wrong country


def checkup_disk():
    """Room on the drive the downloads land on, against the free-space minimum."""
    o = load_settings() or {}
    outdir = o.get("outdir") or ""
    free = disk_free_gb(outdir)
    if free is None:
        return "NOTE", "couldn't measure the drive under %s" % (outdir or "the download folder")
    minimum = float(o.get("min_free_gb") or 0)
    if minimum and free < minimum:
        return ("FIX", "%.1f GB free, under the %g GB minimum (Settings > General) - downloads "
                       "wait until there's room" % (free, minimum))
    if minimum and free < 2 * minimum:
        return "NOTE", "%.1f GB free - getting close to the %g GB minimum" % (free, minimum)
    return "OK", "%.1f GB free under %s" % (free, outdir or "the download folder")


def checkup_writable():
    """The download folder actually takes a file (and tidies its own probe away)."""
    outdir = (load_settings() or {}).get("outdir") or ""
    if outdir and not os.path.isdir(outdir):
        return "FIX", "%s doesn't exist (Settings > General)" % outdir
    probe = os.path.join(outdir or ".", ".rr-checkup-%d.tmp" % os.getpid())
    try:
        with open(probe, "w") as f:
            f.write("x")
        os.remove(probe)
    except OSError as e:
        return "FIX", "writes didn't land (%s) - check the folder's permissions" % e
    return "OK", "takes writes"


def checkup_settings_file():
    """The settings file still reads (the app runs on defaults when it doesn't)."""
    if not os.path.isfile(SETTINGS_FILE):
        return "OK", "no settings file yet - the defaults are in use"
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            json.load(f)
    except (OSError, ValueError) as e:
        return ("FIX", "settings.json didn't read (%s) - the app is running on its defaults; "
                       "fix or rename the file to keep your settings" % e)
    return "OK", "it reads"


def checkup_updates():
    """The app's own version against GitHub, and the tools' update check age."""
    words, verdict = [], "OK"
    try:
        upd = check_app_update()
        if upd:
            verdict = "NOTE"
            words.append("Royal Ripper v%s is out - Tools > 'Check for a %s update'"
                         % (upd["version"], APP_NAME))
        else:
            words.append("the app is up to date (v%s)" % VERSION)
    except Exception as e:
        verdict = "NOTE"
        words.append("couldn't ask GitHub about app updates (%s)" % e)
    if (load_settings() or {}).get("running_beta"):
        words.append("you're running a beta (v%s)" % VERSION)
    days = stamp_age(TOOL_UPDATE_FILE)
    if days == float("inf"):
        words.append("the tools have never been update-checked yet")
    elif days > 60 * 86400:
        verdict = "NOTE"
        words.append("the tools haven't been update-checked in %d days (Tools > 'Update all the "
                     "other tools now')" % int(days // 86400))
    return verdict, "; ".join(words)


def default_checkup_checks():
    """The mechanic's list: (title, check) pairs, each an existing function the app
    already trusts. The order here is the report's order."""
    return (
        ("The download tools", checkup_core_tools),
        ("The optional tools", checkup_extra_tools),
        ("The sign-ins", checkup_signins),
        ("The sites", checkup_sites),
        ("The NZ connection", checkup_nz),
        ("Room on the drive", checkup_disk),
        ("The download folder", checkup_writable),
        ("The settings file", checkup_settings_file),
        ("Updates", checkup_updates),
    )


def app_checkup(checks=None):
    """Run the checks, read-only. -> [(verdict, title, words)] with verdict one of
    OK / NOTE / FIX. A check that raises answers FIX with the error named rather
    than letting one bad probe sink the report."""
    out = []
    for title, fn in (checks if checks is not None else default_checkup_checks()):
        try:
            verdict, words = fn()
        except Exception as e:
            verdict, words = "FIX", "the check itself didn't run (%s)" % e
        out.append((verdict, title, words))
    return out


def checkup_report_text(lines):
    """The checkup as copyable text, scrubbed like a problem report - no emails,
    tokens or the Windows user name ever ride along."""
    return "\n".join(scrub("%-4s  %s: %s" % (v, t, w)) for v, t, w in lines)


def _bat_path(p):
    return p.replace("%", "%%")  # a % in a folder name would otherwise be read as a variable


def prepare_app_update(info, log=print):
    """Download and unpack a release, then write the script that installs it once this window
    has closed: it waits for Royal Ripper to exit, copies the new files over the app folder
    (settings, archive, downloads and tools aren't in the zip, so they're kept) and runs
    "Update RoyalRipper.bat", which tidies old files, rebuilds the exe if used and restarts.
    Windows only. -> path of the script to start."""
    if not info.get("zip"):
        raise RuntimeError("this release has no Royal Ripper zip attached")
    shutil.rmtree(APP_UPDATE_DIR, ignore_errors=True)
    os.makedirs(APP_UPDATE_DIR)
    zpath = os.path.join(APP_UPDATE_DIR, "release.zip")
    log("Downloading Royal Ripper v%s ..." % info["version"])
    fetch(info["zip"], zpath, log)
    want = checksum_from_sumfile(info["zip"].rsplit("/", 1)[0] + "/SHA256SUMS.txt",
                                 os.path.basename(info["zip"]))
    if not want:
        raise RuntimeError("This release has no checksum, so it wasn't installed. Download it "
                           "by hand from %s if you trust it." % (APP_REPO_URL + "/releases/latest"))
    _sha_check(sha256_of(zpath), want, "the update zip")
    log("  The update zip is SHA-256 verified against the release's checksum file.")
    unpacked = os.path.join(APP_UPDATE_DIR, "new")
    with zipfile.ZipFile(zpath) as z:
        for n in z.namelist():
            if zip_member_parts(n) is None:  # never write outside the folder
                raise RuntimeError("the release zip has an unsafe path in it: %s" % n)
        z.extractall(unpacked)
    found = glob.glob(os.path.join(unpacked, "royalripper.py")) + glob.glob(os.path.join(unpacked, "*", "royalripper.py"))
    if not found:
        raise RuntimeError("royalripper.py isn't in the release zip")
    src = os.path.dirname(found[0])
    with open(found[0], encoding="utf-8") as f:
        m = re.search(r'^VERSION = "([\d.]+)"', f.read(), re.M)
    if not m or version_tuple(m.group(1)) <= version_tuple(VERSION):
        raise RuntimeError("the downloaded zip isn't newer than this version")
    pids = {os.getpid()}
    if getattr(sys, "frozen", False):
        pids.add(os.getppid())  # a one-file exe runs as two processes; the outer one holds the exe open
    wait = "".join(':wait%d\r\ntasklist /fi "PID eq %d" 2>nul | find " %d " >nul\r\n'
                   'if not errorlevel 1 (timeout /t 1 /nobreak >nul & goto wait%d)\r\n' % (p, p, p, p) for p in pids)
    script = os.path.join(APP_UPDATE_DIR, "install-update.bat")
    with open(script, "w", newline="") as f:
        f.write("@echo off\r\ntitle %s update to v%s\r\necho Installing %s v%s - waiting for %s to close ...\r\n"
                % (APP_NAME, info["version"], APP_NAME, info["version"], APP_NAME) + wait +
                'robocopy "%s" "%s" /E /R:5 /W:2 /NFL /NDL /NJH /NJS /NP >nul\r\n'
                "if errorlevel 8 goto failed\r\n"
                'cd /d "%s"\r\n'
                'start "" cmd /c call "%s"\r\n'
                "exit /b 0\r\n"
                ":failed\r\n"
                "echo.\r\necho Couldn't copy the new files into the %s folder (is a file open somewhere?).\r\n"
                "echo Your settings and downloads are untouched. Get the zip from the releases page instead:\r\n"
                "echo %s/releases/latest\r\npause\r\nexit /b 1\r\n"
                % (_bat_path(src), _bat_path(BASE_DIR), _bat_path(BASE_DIR),
                   _bat_path(os.path.join(BASE_DIR, "Update RoyalRipper.bat")), APP_NAME, APP_REPO_URL))
    return script


def issue_url(report_path, item=None):
    """A new-issue page on GitHub with the basics filled in; the report zip is attached by hand."""
    if item:
        title = "Download failed: %s" % scrub(str(item.get("title") or item.get("url") or ""))[:90]
        what = ["**Link:** %s" % scrub(str(item.get("url") or "")),
                "**Status:** %s" % scrub(str(item.get("shown") or item.get("status") or ""))]
    else:
        title = "Problem: (describe it in a few words)"
        what = []
    body = "\n".join(
        ["**What happened:**", "", "(what you did, what you expected, what you got instead)", ""] + what +
        ["", "**Version:** %s v%s%s" % (APP_NAME, VERSION, " (exe)" if getattr(sys, "frozen", False) else ""),
         "**System:** %s" % platform.platform(), "",
         "**Report:** drag `%s` from the folder that just opened into this box." % os.path.basename(report_path)])
    return APP_REPO_URL + "/issues/new?" + urllib.parse.urlencode({"title": title, "body": body[:6000]})


# ------------------------------------------------------------ app updates and migration
OLD_NAMES = ("the Rip Pack", "MediaRipper")


def migrate_old_install(log=print):
    """First start: copy settings, archive, engines and tools from an old the Rip Pack or MediaRipper folder
    next to this one, so nothing has to be set up or downloaded again. -> list of what was copied"""
    if os.path.isfile(SETTINGS_FILE):
        return []
    parent = os.path.dirname(BASE_DIR)
    try:
        candidates = [os.path.join(parent, d) for d in os.listdir(parent)
                      if d.lower().startswith(tuple(n.lower() for n in OLD_NAMES))]
    except OSError:
        return []
    candidates = [c for c in candidates if os.path.isfile(os.path.join(c, "settings.json"))
                  and os.path.abspath(c) != os.path.abspath(BASE_DIR)]
    if not candidates:
        return []
    old = max(candidates, key=lambda c: os.path.getmtime(os.path.join(c, "settings.json")))
    copied = []
    for name in ("settings.json", "archive.txt", "engines.json", "history.jsonl", "watchlist.json",
                 "queue.json", "logins.dat"):
        src = os.path.join(old, name)
        if os.path.isfile(src) and not os.path.exists(os.path.join(BASE_DIR, name)):
            shutil.copy2(src, os.path.join(BASE_DIR, name))
            copied.append(name)
    os.makedirs(BIN_DIR, exist_ok=True)
    for tool in ("yt-dlp", "ffmpeg", "ffprobe", "N_m3u8DL-RE", "aria2c"):
        src = os.path.join(old, "bin", tool + EXE)
        if os.path.isfile(src) and not os.path.exists(os.path.join(BIN_DIR, tool + EXE)):
            shutil.copy2(src, os.path.join(BIN_DIR, tool + EXE))
            copied.append(tool)
    for folder in ("engines", "streamlink"):
        src = os.path.join(old, "bin", folder)
        if os.path.isdir(src) and not os.path.exists(os.path.join(BIN_DIR, folder)):
            shutil.copytree(src, os.path.join(BIN_DIR, folder))
            copied.append(folder)
    if copied:
        log("Brought across from %s: %s" % (os.path.basename(old), ", ".join(copied)))
    return copied


def headless_update(full=False, log=print):
    """Update.bat: fetch missing tools, update yt-dlp, and (full) reinstall every helper tool."""
    global USE_NIGHTLY, USE_SYSTEM_CERTS
    os.makedirs(BIN_DIR, exist_ok=True)
    remove_retired_tools(log)
    migrate_old_install(log)
    if _install_check_due():
        log("Checking the installation (first run of v%s) ..." % VERSION)
        try:
            install_selfcheck(log)
        except Exception as e:
            log("The install check couldn't finish: %s" % e)
    s = load_settings()
    USE_NIGHTLY, USE_SYSTEM_CERTS = bool(s.get("nightly")), bool(s.get("syscerts"))
    for label, name, fn in SETUP_TOOLS:
        if name == "yt-dlp" or (tool_path(name) and not full):
            continue
        try:
            globals()[fn](log)
        except Exception as e:
            log("Couldn't get %s: %s" % (label, e))
    try:
        ensure_engines(log)
    except Exception as e:
        log("Couldn't get the site engines: %s" % e)
    exe = tool_path("yt-dlp")
    try:
        if not exe:
            install_ytdlp(log)
        else:
            log("Updating yt-dlp (%s) ..." % ("nightly" if USE_NIGHTLY else "stable"))
            cmd = [exe, "--update-to", "nightly" if USE_NIGHTLY else "stable"]
            r = subprocess.run(cmd + tls_args(), capture_output=True, text=True, encoding="utf-8", errors="replace")
            text = (r.stdout + r.stderr).strip()
            if r.returncode != 0 and "CERTIFICATE_VERIFY_FAILED" in text and not USE_SYSTEM_CERTS:
                log("Security check blocked (antivirus HTTPS scanning?) - retrying with Windows' certificate checks ...")
                USE_SYSTEM_CERTS = True
                r = subprocess.run(cmd + tls_args(), capture_output=True, text=True, encoding="utf-8", errors="replace")
                text = (r.stdout + r.stderr).strip()
            for line in text.splitlines()[-3:]:
                log("  " + line)
        write_stamp(LAST_UPDATE_FILE)
    except Exception as e:
        log("Couldn't update yt-dlp: %s" % e)
    install_extras(log, force=True) if not full else None
    if full and IS_WIN:
        for label, name, fn in EXTRA_TOOLS:
            try:
                globals()[fn](log)
            except Exception as e:
                log("Couldn't get %s: %s" % (label, e))
    for label, name, _ in SETUP_TOOLS + EXTRA_TOOLS:
        log("  %-12s %s" % (label, "ok" if tool_path(name) else "MISSING"))


# ------------------------------------------------------------ 1.1.7: install self-check
# A botched unzip, an over-eager antivirus or a launcher left over from an older version can
# leave an install that starts but misbehaves. On the first start of every new version (and
# any time from Tools > Check the installation) the app looks the install over and repairs
# what it can, so an update that went sideways fixes itself instead of misbehaving.

INSTALL_CHECK_FILE = os.path.join(BIN_DIR, ".install-check.json")
BAT_MARKER_RE = re.compile(r"RoyalRipper-bat-version:\s*([\d.]+)")
APP_BATS = ("RoyalRipper.bat", "Update RoyalRipper.bat")
# Files the release zip puts on disk; a missing or empty one means the install is broken.
# (The AV-fix script ships beside the zip as a release asset: its Defender commands tripped
# one antivirus's own heuristic when it rode inside the archive.)
SHIPPED_FILES = ("RoyalRipper.bat", "Update RoyalRipper.bat",
                 "bin/yt-dlp-plugins/sbsfix2026/source.json",
                 "bin/yt-dlp-plugins/sbsfix2026/yt_dlp_plugins/extractor/sbsfix.py")
DEFAULT_ENGINES = {}
# The engines are retired as of 1.2.2 - stock yt-dlp now handles 10 and ABC iView itself
# (the patches the exes carried landed upstream and moved on). bin\engines is still read:
# engines.json maps a site to a custom yt-dlp build you drop in there by hand, and that
# build is used for that site's downloads.
ENGINE_DOWNLOADS = {}


def _install_check_due():
    return _load_json(INSTALL_CHECK_FILE, {}).get("last") != VERSION


def _restore_bat(name, log, base):
    """Replace a launcher that's older than the app (or gone) with this version's own,
    downloaded from this release's tag. -> True if the launcher is now current."""
    url = "https://raw.githubusercontent.com/%s/v%s/%s" % (APP_REPO, VERSION,
                                                           name.replace(" ", "%20"))
    tmp = os.path.join(base, name + ".new")
    try:
        fetch(url, tmp, log)
        with open(tmp, encoding="utf-8", errors="replace") as f:
            m = BAT_MARKER_RE.search(f.read())
        if not m or version_tuple(m.group(1)) != version_tuple(VERSION):
            raise RuntimeError("it isn't the v%s launcher" % VERSION)
        try:
            os.replace(os.path.join(base, name), os.path.join(base, name + ".bak"))
            log("  %s was from an older version - replaced it (the old one is %s)."
                % (name, name + ".bak"))
        except OSError:
            log("  %s was missing - restored it from the release." % name)
        os.replace(tmp, os.path.join(base, name))
        return True
    except Exception as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        log("  couldn't replace %s: %s" % (name, e))
        return False


def _restore_shipped(missing, log, base):
    """Re-fetch files that ship in the release zip (the SBS plugin, launchers)
    from this version's own release, SHA-verified the same way an update is."""
    try:
        rel = gh_json(GITHUB_API + "/repos/" + APP_REPO + "/releases/tags/v" + VERSION)
        assets = {a.get("name") or "": a.get("browser_download_url") or ""
                  for a in rel.get("assets") or []}
        zip_url = next((u for n, u in assets.items() if re.match(APP_ASSET, n, re.I)), "")
    except Exception as e:
        log("  couldn't reach the v%s release to restore them: %s" % (VERSION, e))
        return
    if not zip_url:
        log("  the v%s release has no zip attached, so they can't be restored automatically."
            % VERSION)
        return
    work = os.path.join(APP_UPDATE_DIR, "selfcheck")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    zpath = os.path.join(work, "release.zip")
    try:
        log("  fetching the v%s release zip to restore them ..." % VERSION)
        fetch(zip_url, zpath, log)
        want = checksum_from_sumfile(assets.get("SHA256SUMS.txt", ""), os.path.basename(zip_url))
        if want:
            _sha_check(sha256_of(zpath), want, "the release zip")
        with zipfile.ZipFile(zpath) as z:
            names = z.namelist()
            for rel_path in missing:
                member = "RoyalRipper/" + rel_path
                if member not in names:
                    cand = [n for n in names if n.replace("\\", "/").endswith("/" + rel_path)]
                    if not cand:
                        log("  %s isn't in the release zip - skipping it." % rel_path)
                        continue
                    member = cand[0]
                dest = os.path.join(base, *rel_path.split("/"))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with z.open(member) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                log("  restored %s from the release zip." % rel_path)
    except Exception as e:
        log("  couldn't restore the missing files: %s" % e)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def install_selfcheck(log=lambda t: None, base=None):
    """Look the installation over and fix what a botched unzip, an antivirus or an old
    launcher leaves behind. -> the list of things it found and did."""
    base = base or BASE_DIR
    found = []

    def note(t):
        found.append(t)
        log(t)

    if not IS_WIN:
        return found

    # state files a half-finished save left unparseable: keep the old bytes, start fresh
    for fname, label in (("settings.json", "Settings"), ("queue.json", "The queue"),
                         ("engines.json", "The engine list")):
        path = os.path.join(base, fname)
        try:
            # utf-8-sig like _load_json: a BOM from an outside editor or PowerShell
            # must not make a perfectly good file look broken
            with open(path, encoding="utf-8-sig") as f:
                json.load(f)
            continue
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            pass
        try:
            os.replace(path, path + ".broken")
            note("%s didn't parse any more - kept it as %s and starting a fresh one."
                 % (label, fname + ".broken"))
        except OSError:
            note("%s didn't parse any more, but the file couldn't be moved aside." % label)

    # 0-byte tool stubs: an empty file makes every later check believe the tool is there
    for _label, name, _fn in SETUP_TOOLS + EXTRA_TOOLS:
        stub = os.path.join(base, "bin", name + EXE)
        try:
            if os.path.isfile(stub) and os.path.getsize(stub) == 0:
                os.remove(stub)
                note("%s was a 0-byte stub - deleted, so it gets downloaded again." % name)
        except OSError:
            pass

    def shipped_ok(rel):
        p = os.path.join(base, *rel.split("/"))
        try:
            return os.path.isfile(p) and os.path.getsize(p) > 0
        except OSError:
            return False

    stale, missing = [], []
    for bat in APP_BATS:
        if not shipped_ok(bat):
            missing.append(bat)
            continue
        with open(os.path.join(base, bat), encoding="utf-8", errors="replace") as f:
            m = BAT_MARKER_RE.search(f.read())
        v = m.group(1) if m else ""
        if not v or version_tuple(v) < version_tuple(VERSION):
            stale.append(bat)
    missing += [f for f in SHIPPED_FILES if f not in APP_BATS and not shipped_ok(f)]

    if stale or missing:
        note("The installation needed attention:")
        for bat in sorted(set(stale) | {b for b in missing if b in APP_BATS}):
            if _restore_bat(bat, log, base):
                missing = [f for f in missing if f != bat]
        if missing:
            _restore_shipped(missing, log, base)
        still = [f for f in SHIPPED_FILES if not shipped_ok(f)]
        if still:
            note("  still missing: %s - unzip the release zip over the folder to replace them."
                 % ", ".join(still))
    if not found:
        log("The installation looks complete (v%s)." % VERSION)

    # the engine list is gone (fresh install or just reset): put the default site->engine
    # mapping back. The map is just names - whether each engine file actually exists is
    # checked when it's used, so this must happen even when nothing is downloaded yet
    # (a later download or a hand-supplied exe then gets picked up).
    if not os.path.isfile(os.path.join(base, "engines.json")):
        try:
            with open(os.path.join(base, "engines.json"), "w", encoding="utf-8") as f:
                json.dump(DEFAULT_ENGINES, f, indent=2, sort_keys=True)
            if DEFAULT_ENGINES:
                log("Restored the default engine list (%s)." % ", ".join(sorted(DEFAULT_ENGINES.values())))
        except OSError:
            pass

    try:
        ensure_engines(log, engines_dir=os.path.join(base, "bin", "engines"))
    except Exception as e:
        note("  the site engines couldn't be set up: %s" % e)

    _save_json(INSTALL_CHECK_FILE, {"last": VERSION})
    return found


SETUP_TOOLS = (("yt-dlp", "yt-dlp", "install_ytdlp"), ("ffmpeg", "ffmpeg", "install_ffmpeg"),
               ("N_m3u8DL-RE", "N_m3u8DL-RE", "install_nm3u8"), ("aria2c", "aria2c", "install_aria2c"),
               ("Streamlink", "streamlink", "install_streamlink"))


def thumb_supported(o):
    """yt-dlp errors out (failing the download) if asked to embed a thumbnail into WAV or WebM."""
    if o["mode"] == "Audio":
        return o["audio_fmt"] != "wav"
    return o["container"] != "webm"


# What yt-dlp is doing, from the tag at the start of its output lines. Shown in the Status
# column so the long quiet stretches (merging, embedding, retries) don't look like a hang.
PHASES = {
    "[Merger]": "Merging", "[SubtitlesConvertor]": "Converting subs", "[EmbedSubtitle]": "Embedding subs",
    "[Metadata]": "Adding metadata", "[EmbedThumbnail]": "Adding thumbnail", "[ExtractAudio]": "Converting audio",
    "[FixupM3u8]": "Fixing up", "[FixupStretched]": "Fixing up", "[FixupDuplicateMoov]": "Fixing up",
    "[FixupTimestamp]": "Fixing up", "[FixupDuration]": "Fixing up", "[MoveFiles]": "Finishing",
}


def phase_of(line):
    """Status text for a yt-dlp output line, or None if it doesn't change what's happening."""
    for tag, text in PHASES.items():
        if line.startswith(tag):
            return text
    low = line.lower()
    if "retrying" in low or "got error" in low:
        return "Retrying"
    if line.startswith("[download] Destination:"):
        return "Downloading"
    if line.startswith("[info]") and "subtitles" in low and "writing" in low:
        return "Getting subs"
    return None


def mask_args(args):
    """Copy of a command line that is safe to show: account details are starred out."""
    out, hide = [], False
    for a in args:
        out.append("****" if hide else a)
        hide = a in ("--username", "-u", "--password", "-p")
    return out


_SCRUB = (
    (re.compile(r"(?i)(?<=://)[^\s/@]+(?::[^@\s/]*)?@"), "[login]@"),  # user:password@host in URLs (per-site proxies)
    (re.compile(r"eyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]*"), "[token]"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[email]"),
    (re.compile(r"(?i)([A-Z]:[\\/]+Users[\\/]+)[^\\/'\"\r\n]+"), r"\1[user]"),
    (re.compile(r"(/(?:Users|home)/)[^/'\"\r\n]+"), r"\1[user]"),
    (re.compile(r"(?i)(--pass(?:word)?[= ])(\"[^\"]*\"|'[^']*'|\S+)"), r"\1[removed]"),
    (re.compile(r"(?i)(--username[= ])(\"[^\"]*\"|'[^']*'|\S+)"), r"\1[removed]"),
    # any query parameter whose NAME mentions a credential - by any site, not a fixed list
    # (token/sig/auth/key/hdn/policy/session/jwt anywhere in the parameter name)
    (re.compile(r"(?i)([?&][^=&\s]*(?:token|sig|auth|key|hdn|policy|session|jwt)[^=&\s]*=)[^&\s'\"]+"),
     r"\1[removed]"),
    (re.compile(r"(?i)(bearer\s+)\S+"), r"\1[token]"),
    # whole header values: Authorization, anything X-*-Auth, X-N10-SIG, and Cookie contents
    (re.compile(r"(?i)\b(authorization|x-[a-z0-9-]*auth|x-n10-sig|cookie)(\s*:\s*)[^\r\n]+"),
     r"\1\2[removed]"),
    # a bare 32+ char hex/base64-ish secret after "kid:" or "key:" (e.g. a JWK in a log line)
    (re.compile(r"(?i)(\b(?:kid|key)\b[\"']?\s*:\s*[\"']?)([A-Za-z0-9+/=_-]{32,})"), r"\1[removed]"),
    # ...or after "=" anywhere else - a value that long is a secret, not a name
    (re.compile(r"(?<==)[A-Za-z0-9+/=_-]{32,}"), "[removed]"),
)


def scrub(text):
    """Remove account details, tokens and Windows user names so a log is safe to share."""
    for rx, sub in _SCRUB:
        text = rx.sub(sub, text)
    return text


def diagnose(ytdlp, url, o, login, log):
    """List what a URL offers (formats, protection flags, subtitles) without downloading. Saves a report."""
    eng = engine_for(url)
    if eng:
        ytdlp = eng[1]
        log("Using engine %s for %s" % (os.path.basename(eng[1]), eng[0]))
    a = [ytdlp, "--ignore-config", "--no-colors", "--encoding", "utf-8", "-v", "-F", "--list-subs"] + tls_args() + plugin_args(ytdlp) + [
         "--yes-playlist" if o["playlist"] else "--no-playlist", "--playlist-items", "1"]
    if o["cookies"] != "None":
        a += ["--cookies-from-browser", o["cookies"]]
    if login and login[0]:
        a += login_args(login[0], login[1])
    a += ["--", url]
    lines = ["%s v%s diagnostic   %s" % (APP_NAME, VERSION, time.strftime("%Y-%m-%d %H:%M")),
             "URL: " + url,
             "Engine: " + (os.path.basename(eng[1]) if eng else "standard yt-dlp"),
             "Options: mode=%s quality=%s container=%s compat=%s subs=%s cookies=%s login=%s" % (
                 o["mode"], o["quality"], o["container"], o["compat"], o["subs"], o["cookies"],
                 "yes" if login and login[0] else "no"), ""]
    p = popen(a)
    for raw in p.stdout:
        line = scrub(raw.rstrip())
        lines.append(line)
        log(line)
    lines.append("\nexit code %s" % p.wait())
    os.makedirs(LOG_DIR, exist_ok=True)
    path = os.path.join(LOG_DIR, "diagnostic-%s.txt" % time.strftime("%Y%m%d-%H%M%S"))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def needs_account_hint(url, o, login):
    """A hint for sites that only work signed in, when no sign-in method is selected."""
    if "sbs.com.au" in url.lower() and o["cookies"] == "None" and not (login and login[0]):
        return ("Note: SBS On Demand needs a signed-in account. Sign in to SBS in your browser and pick "
                "that browser under 'Browser cookies' (Firefox is the most reliable), or use "
                "Tools > Site login. After one successful run the session is remembered on this PC.")
    if "tvnz.co.nz" in url.lower() and tvnz_signin_state() != "ready":
        return ("Note: TVNZ+ needs a one-time sign-in. Use 'Sign in to a site' > TVNZ+: open the site "
                "in Firefox, Edge or Chrome, sign in with the code TVNZ emails you, close the browser, "
                "press Check. It also needs your own NZ connection (Tools > 'Per-site proxies ...').")
    return None


def parse_progress(line):
    """Return (percent_float, percent_text, speed, eta, resolution, title) or None."""
    if not line.startswith(PROG_TAG + "|"):
        return None
    parts = line.split("|", 5)
    if len(parts) < 6:
        return None
    pct_txt = parts[1].strip()
    try:
        pct = float(pct_txt.rstrip("%"))
    except ValueError:
        pct = 0.0
    res = parts[4].strip()
    if not res[:1].isdigit():  # "NA", "unknown", "audio only"
        res = ""
    return pct, pct_txt, parts[2].strip(), parts[3].strip(), res, parts[5].strip()


# Some PCs have their secure connections inspected by antivirus "HTTPS scanning" or a network
# filter. Windows trusts the inspector's certificate, but Python's and yt-dlp's own certificate
# lists don't, so downloads fail with CERTIFICATE_VERIFY_FAILED. When that happens Royal Ripper
# downloads with Windows' own curl.exe instead, and tells yt-dlp to use Windows' certificates.
USE_SYSTEM_CERTS = False
CERT_CLOCK_WORDS = ("certificate has expired", "not yet valid", "certificate is not yet valid")


def is_cert_error(e):
    """True if an exception (or message) is a certificate-verification failure."""
    if isinstance(e, ssl.SSLCertVerificationError):
        return True
    if isinstance(e, urllib.error.URLError) and isinstance(getattr(e, "reason", None), ssl.SSLError):
        return True
    return "CERTIFICATE_VERIFY_FAILED" in str(e)


def cert_hint(text):
    """Plain-English advice for a certificate failure message."""
    low = str(text).lower()
    if any(w in low for w in CERT_CLOCK_WORDS):
        return ("This PC's date or time looks wrong, so secure websites can't be checked. "
                "Fix the clock (Settings > Time & language > Set time automatically) and try again.")
    return ("A secure connection was blocked from being checked - usually antivirus 'HTTPS / web "
            "scanning' (Avast, AVG, Kaspersky, ESET, Bitdefender...) or a work/school network filter. "
            "Royal Ripper will use Windows' own certificate checks instead.")


def plugin_args(exe):
    """Load Royal Ripper's plugins (like the SBS fix) whichever yt-dlp is running - it otherwise
    only finds them if it sits in the bin folder. Custom site engines are left as they are."""
    if os.path.isdir(PLUGIN_DIR) and not os.path.abspath(exe).startswith(os.path.abspath(ENGINE_DIR)):
        return ["--plugin-dirs", PLUGIN_DIR]
    return []


def tls_args():
    """yt-dlp options for this PC's certificate setup."""
    return ["--compat-options", "no-certifi"] if USE_SYSTEM_CERTS else []


def system_curl():
    if IS_WIN:
        path = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")
        return path if os.path.isfile(path) else None
    return shutil.which("curl")


def system_download(url, dest, headers=None, timeout=600):
    """Download with the operating system's own downloader, which uses Windows' certificate
    checks (so it works behind antivirus HTTPS scanning). Raises RuntimeError on failure."""
    headers = dict(headers or {})
    headers.setdefault("User-Agent", "%s/%s" % (APP_ID, VERSION))
    curl = system_curl()
    if curl:
        a = [curl, "-L", "--fail", "--silent", "--show-error", "--retry", "2", "--max-time", str(timeout)]
        for k, v in headers.items():
            a += ["-H", "%s: %s" % (k, v)]
        a += ["-o", dest, url]
    elif IS_WIN:
        hdr = "; ".join("'%s'='%s'" % (k.replace("'", "''"), str(v).replace("'", "''")) for k, v in headers.items())
        a = ["powershell", "-NoProfile", "-Command",
             "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
             "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; "
             "Invoke-WebRequest -UseBasicParsing -Headers @{%s} -Uri '%s' -OutFile '%s'"
             % (hdr, url.replace("'", "''"), dest.replace("'", "''"))]
    else:
        raise RuntimeError("no system downloader (curl) available")
    p = subprocess.run(a, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=NO_WINDOW, timeout=timeout + 30)
    if p.returncode != 0 or not os.path.isfile(dest):
        if os.path.exists(dest):
            os.remove(dest)
        msg = (p.stderr or p.stdout or "").strip().splitlines()
        raise RuntimeError("download failed: " + (msg[-1] if msg else "exit code %d" % p.returncode))


def fetch_text(url, headers=None, timeout=30):
    """GET a page/API as text; falls back to the system downloader on certificate errors."""
    headers = dict(headers or {})
    headers.setdefault("User-Agent", "%s/%s" % (APP_ID, VERSION))
    try:
        with open_site(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
            return r.read(16 * 1024 * 1024).decode("utf-8", "replace")
    except Exception as e:
        if not is_cert_error(e):
            raise
    fd, tmp = tempfile.mkstemp(prefix="royalripper_", suffix=".txt")
    os.close(fd)
    os.remove(tmp)
    try:
        system_download(url, tmp, headers, timeout=timeout)
        with open(tmp, encoding="utf-8", errors="replace") as f:
            return f.read()
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def fetch(url, dest, log):
    """Download url to dest, reporting progress through log()."""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    last = [-1]

    def hook(blocks, bs, total):
        if total > 0:
            step = int(blocks * bs * 10 / total)
            if step != last[0] and step <= 10:
                last[0] = step
                log("  %d%% of %.1f MB" % (step * 10, total / 1048576))

    req = urllib.request.Request(url, headers={"User-Agent": "%s/%s" % (APP_ID, VERSION)})
    try:
        with open_site(req, timeout=60) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            got = 0
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                hook(got, 1, total)
        os.replace(tmp, dest)
        return
    except BaseException as e:
        if os.path.exists(tmp):
            os.remove(tmp)
        if not is_cert_error(e):
            raise
        log(cert_hint(e))
        if any(w in str(e).lower() for w in CERT_CLOCK_WORDS):
            raise RuntimeError("the PC's date/time is wrong - fix the clock, then try again")
    log("Downloading with Windows' own downloader instead (no progress shown) ...")
    system_download(url, tmp, {"User-Agent": "%s/%s" % (APP_ID, VERSION)})
    os.replace(tmp, dest)


# ------------------------------------------------------------- download verification
def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def checksum_from_sumfile(sum_url, asset_name, fetcher=None):
    """The sha256 an upstream checksum file (SHA2-256SUMS / sha256sums.txt style) lists for
    asset_name. Also reads single-line .sha256 files. None if it can't be fetched or parsed."""
    try:
        text = (fetcher or fetch_text)(sum_url, timeout=30)
    except Exception:
        return None
    if not isinstance(text, str):
        return None
    for line in text.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and os.path.basename(parts[1].strip().lstrip("*")) == asset_name:
            d = parts[0].strip().lower()
            if re.fullmatch(r"[0-9a-f]{64}", d):
                return d
    m = re.fullmatch(r"\s*([0-9a-fA-F]{64})\s*", text)  # a one-line .sha256 for the one file
    return m.group(1).lower() if m else None


def _sha_check(got, want, what, strict=True):
    """True on match. A mismatch fails (strict) or is reported by the caller."""
    if got == want:
        return True
    if strict:
        raise RuntimeError("%s downloaded, but its SHA-256 (%s...) doesn't match the published "
                           "checksum (%s...) - it may have been tampered with or corrupted"
                           % (what, got[:16], want[:16]))
    return False


def verify_download(path, sum_url, asset_name, log, what):
    """Check a fresh single-file download against the publisher's checksum file. A checksum
    file that can't be fetched is only a WARNING (third-party publishers don't all publish
    one); a mismatch always fails."""
    want = checksum_from_sumfile(sum_url, asset_name)
    got = sha256_of(path)
    if not want:
        log("  WARNING: %s: the publisher publishes no checksum file, so this download can't "
            "be verified (SHA-256 %s...)." % (what, got[:16]))
        return
    if _sha_check(got, want, what):
        log("  %s verified against the publisher's SHA-256 checksum." % what)


def zip_member_parts(name):
    """A zip member's path split into its safe parts, or None when it would extract
    outside the target folder (../, drive letters, absolute paths) - the one traversal
    check shared by the app updater, the plugin installer and extract_zip_safe."""
    name = name.replace("\\", "/")
    if ":" in name or name.startswith("/"):
        return None
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts) or not parts:
        return None
    return parts


def extract_zip_safe(zpath, dest, max_total=2 << 30):
    """Extract a zip only after every member is proved to land inside dest (no ../, absolute
    paths or drive letters) and the total unpacked size is sane - zip bombs and traversal
    archives can't escape the target folder."""
    with zipfile.ZipFile(zpath) as z:
        total = sum(m.file_size for m in z.infolist())
        if total > max_total:
            raise RuntimeError("the zip unpacks to %.1f GB - more than the %.1f GB safety limit"
                               % (total / 1e9, max_total / 1e9))
        targets = []
        for m in z.infolist():
            parts = zip_member_parts(m.filename)
            if parts is None:
                raise RuntimeError("the zip holds a member that would extract outside the "
                                   "folder: %s" % m.filename)
            targets.append((m, os.path.normpath(os.path.join(dest, *parts))))
        for m, t in targets:
            if m.filename.endswith("/"):
                os.makedirs(t, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(t), exist_ok=True)
            with z.open(m) as src, open(t, "wb") as dst:
                shutil.copyfileobj(src, dst)


def extract_tools(archive, names, dest):
    """Pull the named programs out of a .zip / .tar.gz / .tar.xz into dest. Returns those found."""
    found = []
    os.makedirs(dest, exist_ok=True)
    if archive.lower().endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for member in z.namelist():
                base = os.path.basename(member)
                if base in names and base not in found:
                    with z.open(member) as src, open(os.path.join(dest, base), "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    found.append(base)
    else:
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                base = os.path.basename(m.name)
                if m.isfile() and base in names and base not in found:
                    with t.extractfile(m) as src, open(os.path.join(dest, base), "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    found.append(base)
    for base in found:
        make_executable(os.path.join(dest, base))
    return found


def _download_and_extract(url, names, log, sum_url=None, pinned_sha=None, strict=True,
                          what="the download"):
    ext = ".zip" if ".zip" in url.lower() else ".tar.xz" if ".tar.xz" in url.lower() else ".tar.gz"
    tmp = os.path.join(BIN_DIR, "_download" + ext)
    try:
        fetch(url, tmp, log)
        got = sha256_of(tmp)
        if sum_url:
            want = checksum_from_sumfile(sum_url, os.path.basename(url))
            if want and _sha_check(got, want, what, strict):
                log("  %s verified against the publisher's SHA-256 checksum." % what)
            elif not want:
                log("  WARNING: %s: the publisher publishes no checksum file, so this download "
                    "can't be verified (SHA-256 %s...)." % (what, got[:16]))
        elif pinned_sha:
            if got == pinned_sha:
                log("  %s verified against the pinned SHA-256 checksum." % what)
            elif strict:
                raise RuntimeError("%s downloaded, but its SHA-256 (%s...) doesn't match the "
                                   "pinned checksum - it may have been tampered with or corrupted"
                                   % (what, got[:16]))
            else:
                log("  (%s has a newer version than the pinned checksum - SHA-256 %s..., unverified)"
                    % (what, got[:16]))
        else:
            log("  WARNING: %s: no checksum is published or pinned for this download, so it "
                "can't be verified (SHA-256 %s...)." % (what, got[:16]))
        return extract_tools(tmp, names, BIN_DIR)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def install_ytdlp(log):
    log("Downloading yt-dlp for %s ..." % OS_NAME)
    dest = os.path.join(BIN_DIR, "yt-dlp" + EXE)
    url = ytdlp_url()
    fetch(url, dest, log)
    verify_download(dest, url.rsplit("/", 1)[0] + "/SHA2-256SUMS", os.path.basename(url), log, "yt-dlp")
    make_executable(dest)
    log("yt-dlp installed to bin%s" % (" (nightly build)" if USE_NIGHTLY else ""))


def ensure_engines(log, engines_dir=None):
    """Download any missing site engine (<engines_dir>/<name>) from ENGINE_DOWNLOADS, checked
    against the pinned SHA-256 strictly: a mismatch deletes the file and raises. A URL that
    isn't filled in means the engine is supplied by hand (the user just gets a note).
    -> the list of engines it downloaded."""
    engines_dir = engines_dir or ENGINE_DIR
    os.makedirs(engines_dir, exist_ok=True)
    got = []
    for name, (url, want) in ENGINE_DOWNLOADS.items():
        dest = os.path.join(engines_dir, name)
        if os.path.isfile(dest) and os.path.getsize(dest) > 0:
            continue
        if not url:
            log("Site engine %s is missing - download it by hand into bin%sengines%s "
                "(its download URL isn't set yet)." % (name, os.sep, os.sep))
            continue
        log("Downloading site engine %s ..." % name)
        tmp = dest + ".download"
        try:
            try:
                fetch(url, tmp, log)
                got_sha = sha256_of(tmp)
                if got_sha.lower() != want.lower():
                    raise RuntimeError(
                        "%s downloaded, but its SHA-256 (%s...) doesn't match the pinned checksum "
                        "- it may have been tampered with or corrupted. The file was deleted; get "
                        "the engine by hand from the releases page instead." % (name, got_sha[:16]))
                os.replace(tmp, dest)
                got.append(name)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise
    if got:
        log("Site engine%s downloaded and SHA-256 verified: %s." % ("" if len(got) == 1 else "s",
                                                                   ", ".join(got)))
    return got


def ffmpeg_works(path):
    try:
        p = subprocess.run([path, "-version"], capture_output=True, timeout=30, creationflags=NO_WINDOW)
        return p.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def install_ffmpeg(log):
    """ffmpeg (and ffprobe) into bin, from GitHub or the backup source; checked that it runs."""
    names = ("ffmpeg" + EXE, "ffprobe" + EXE)
    last_err = None
    for label, urls in FFMPEG_SOURCES:
        if not urls:
            continue
        log("Downloading ffmpeg for %s from %s (be patient) ..." % (OS_NAME, label))
        got = []
        try:
            for url in urls:
                _download_and_extract(url, names, log,
                                      sum_url=url.rsplit("/", 1)[0] + "/checksums.sha256"
                                      if "btbn" in url.lower() else (url + ".sha256"),
                                      what="ffmpeg")
        except Exception as e:
            last_err = e
            log("That didn't work (%s)%s" % (e, " - trying the backup source ..." if label == "GitHub" else ""))
            continue
        exe = os.path.join(BIN_DIR, "ffmpeg" + EXE)
        if "ffmpeg" + EXE in got and ffmpeg_works(exe):
            log("ffmpeg installed to bin")
            return
        last_err = RuntimeError("the downloaded ffmpeg didn't run")
        log("The downloaded ffmpeg didn't run%s" % (" - trying the backup source ..." if label == "GitHub" else ""))
    raise RuntimeError("%s. You can install it yourself instead: %s" % (last_err, SYSTEM_INSTALL["ffmpeg"]))


def _github_asset(repo, pattern, deep=False):
    """URL of the newest release file in a GitHub repo whose name matches the regex
    (deep: look through the last 100 releases, for older lines like SubtitleEdit 4.x)."""
    for path in ("/releases/latest", "/releases?per_page=%d" % (100 if deep else 5)):
        data = gh_json(GITHUB_API + "/repos/" + repo + path)
        for rel in (data if isinstance(data, list) else [data]):
            for a in rel.get("assets", []):
                if re.search(pattern, a.get("name", ""), re.I):
                    return a["browser_download_url"]
    return None


def install_aria2c(log):
    if not IS_WIN:  # aria2 publishes no official macOS/Linux binaries; the system package works fine
        raise RuntimeError("aria2c has no official download for %s. Install it with:  %s  "
                           "- Royal Ripper finds it automatically." % (OS_NAME, SYSTEM_INSTALL["aria2c"]))
    log("Downloading aria2c ...")
    try:
        url = _github_asset("aria2/aria2", r"win-64bit.*\.zip$") or ARIA2_WIN_FALLBACK
    except Exception:
        url = ARIA2_WIN_FALLBACK
    if "aria2c.exe" not in _download_and_extract(url, ("aria2c.exe",), log, what="aria2c"):
        raise RuntimeError("aria2c.exe wasn't in the download")
    log("aria2c installed to bin")


def install_streamlink(log):
    """Streamlink: a second engine for live streams, used when yt-dlp can't find one."""
    if not IS_WIN:
        raise RuntimeError("install Streamlink with your package manager (e.g. pipx install streamlink)")
    log("Downloading Streamlink (used for live TV when yt-dlp can't find the stream) ...")
    url = _github_asset("streamlink/windows-builds", r"x86_64\.zip$")
    if not url:
        raise RuntimeError("couldn't find a portable Streamlink build")
    tmp = os.path.join(BIN_DIR, "_streamlink.zip")
    try:
        fetch(url, tmp, log)
        log("  (Streamlink: the publisher publishes no checksum file - SHA-256 %s...)"
            % sha256_of(tmp)[:16])
        shutil.rmtree(STREAMLINK_DIR, ignore_errors=True)
        extract_zip_safe(tmp, STREAMLINK_DIR)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    if not tool_path("streamlink"):
        raise RuntimeError("streamlink.exe wasn't in the download")
    log("Streamlink installed to bin\\streamlink")


def install_nm3u8(log):
    log("Downloading N_m3u8DL-RE for %s ..." % OS_NAME)
    url = _github_asset("nilaoda/N_m3u8DL-RE", r"_%s_.*\.(zip|tar\.gz)$" % re.escape(NM3U8_ASSET))
    if not url:
        raise RuntimeError("couldn't find an N_m3u8DL-RE build for " + NM3U8_ASSET)
    if "N_m3u8DL-RE" + EXE not in _download_and_extract(url, ("N_m3u8DL-RE" + EXE,), log,
                                                        what="N_m3u8DL-RE"):
        raise RuntimeError("N_m3u8DL-RE wasn't in the download")
    log("N_m3u8DL-RE installed to bin")



# -------------------------------------------------------------------- plugins

def gh_json(url):
    return json.loads(fetch_text(url, {"Accept": "application/vnd.github+json"}))


def _repo_row(i):
    return {"full_name": i["full_name"], "desc": i.get("description") or "",
            "stars": i.get("stargazers_count", 0), "updated": (i.get("pushed_at") or "")[:10],
            "branch": i.get("default_branch") or "master", "url": i["html_url"]}


def fetch_catalog(log=lambda t: None):
    """Collect every yt-dlp plugin repo GitHub knows about, save it to the cache, return rows."""
    rows = {}
    for q in PLUGIN_QUERIES:
        for page in (1, 2, 3):
            url = GITHUB_API + "/search/repositories?" + urllib.parse.urlencode(
                {"q": q + " fork:false", "sort": "stars", "order": "desc", "per_page": 100, "page": page})
            try:
                items = gh_json(url).get("items", [])
            except Exception as e:
                if not rows:
                    raise
                log("Plugin list: skipped part of the scan (%s)" % e)
                break
            for i in items:
                text = (i["full_name"] + " " + (i.get("description") or "")).lower()
                if i.get("archived") or any(w in text for w in PLUGIN_SKIP):
                    continue
                name = i["name"].lower().replace("_", "-")
                if not q.startswith("topic:") and "yt-dlp" not in name and "ytdlp" not in name:
                    continue  # untagged repos only count if the name says it's for yt-dlp
                rows.setdefault(i["full_name"].lower(), _repo_row(i))
            if len(items) < 100:
                break
    out = sorted(rows.values(), key=lambda r: -r["stars"])
    try:
        with open(PLUGIN_CACHE, "w", encoding="utf-8") as f:
            json.dump({"fetched": time.time(), "rows": out}, f)
    except OSError:
        pass
    return out


def load_catalog_cache():
    """Returns (rows, age_seconds) from the last scan, or ([], None)."""
    try:
        with open(PLUGIN_CACHE, encoding="utf-8") as f:
            d = json.load(f)
        return d["rows"], time.time() - d["fetched"]
    except (OSError, ValueError, KeyError):
        return [], None


def parse_repo(text):
    """'owner/repo' or any github.com URL -> 'owner/repo' (None if not recognisable)."""
    t = text.strip()
    if "github.com" in t:
        t = t.split("github.com", 1)[1]
    parts = [x for x in t.replace(":", "/").split("/") if x]
    if len(parts) < 2 or " " in t:
        return None
    repo = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    return parts[0] + "/" + repo


def plugin_folder(full_name):
    return os.path.join(PLUGIN_DIR, full_name.replace("/", "."))


def extract_plugin(zpath, dest, max_total=2 << 30):
    """Copy the yt_dlp_plugins package out of a repo zip into dest, after the shared
    zip_member_parts safety checks (size limit, no ../, no drive letters, no absolute paths -
    a crafted plugin zip can't write outside the plugin folder). Returns file count."""
    with zipfile.ZipFile(zpath) as z:
        infos = z.infolist()
        total = sum(m.file_size for m in infos)
        if total > max_total:
            raise RuntimeError("the plugin zip unpacks to %.1f GB - more than the %.1f GB "
                               "safety limit" % (total / 1e9, max_total / 1e9))
        for m in infos:
            if zip_member_parts(m.filename) is None:
                raise RuntimeError("the plugin zip holds a member that would extract outside "
                                   "the folder: %s" % m.filename)
        names = [m.filename for m in infos if not m.filename.endswith("/")]
        roots = set()
        for n in names:
            parts = n.split("/")
            if "yt_dlp_plugins" in parts[:-1]:
                roots.add("".join(x + "/" for x in parts[:parts.index("yt_dlp_plugins")]))
        roots = sorted(roots, key=len)
        if not roots:
            raise ValueError("no yt_dlp_plugins folder in this repo - it isn't a drop-in plugin "
                             "(it may need 'pip install' instead)")
        prefix = roots[0] + "yt_dlp_plugins/"
        if os.path.isdir(dest):
            shutil.rmtree(dest)
        count = 0
        for n in names:
            if not n.startswith(prefix):
                continue
            rel = os.path.normpath(n[len(roots[0]):])
            if rel.startswith("..") or os.path.isabs(rel):  # never write outside dest
                continue
            target = os.path.join(dest, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(n) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            count += 1
    return count


def install_plugin(full_name, branch, log):
    """Download a plugin repo from GitHub and unpack it where yt-dlp.exe will load it.
    Installs the branch's current COMMIT (not whatever the branch head is when the zip
    lands), and records the commit and the zip's SHA-256 in source.json so updates can
    show what exactly changed."""
    if not branch:
        branch = gh_json("%s/repos/%s" % (GITHUB_API, full_name)).get("default_branch") or "master"
    commit = ""
    try:
        commit = (gh_json("%s/repos/%s/commits/%s" % (GITHUB_API, full_name, branch)) or {}).get("sha") or ""
    except Exception as e:
        log("  couldn't look up the branch's latest commit (%s) - installing the branch head."
            % e)
    os.makedirs(PLUGIN_DIR, exist_ok=True)
    zpath = os.path.join(PLUGIN_DIR, "_download.zip")
    log("Downloading plugin %s (%s%s) ..." % (full_name, branch, " @ %s" % commit[:7] if commit else ""))
    try:
        fetch("https://github.com/%s/archive/%s.zip" % (full_name, commit) if commit else
              "https://github.com/%s/archive/refs/heads/%s.zip" % (full_name, branch),
              zpath, lambda t: None)
        zip_sha = sha256_of(zpath)
        dest = plugin_folder(full_name)
        count = extract_plugin(zpath, dest)
    finally:
        if os.path.exists(zpath):
            os.remove(zpath)
    with open(os.path.join(dest, "source.json"), "w", encoding="utf-8") as f:
        json.dump({"repo": full_name, "branch": branch, "commit": commit, "zip_sha256": zip_sha,
                   "url": "https://github.com/" + full_name,
                   "installed": time.strftime("%Y-%m-%d")}, f, indent=2)
    log("Installed %s (%d files) -> %s" % (full_name, count, dest))


def installed_plugins():
    """[(folder name, source, installed date)] for everything in the plugin folder.
    Plugins that arrived with the app (source.json says "bundled": true) are labelled
    "Royal Ripper (built in)" - they update with the app, not from GitHub."""
    out = []
    if os.path.isdir(PLUGIN_DIR):
        for name in sorted(os.listdir(PLUGIN_DIR), key=str.lower):
            path = os.path.join(PLUGIN_DIR, name)
            if not os.path.isdir(os.path.join(path, "yt_dlp_plugins")):
                continue
            try:
                with open(os.path.join(path, "source.json"), encoding="utf-8") as f:
                    meta = json.load(f)
            except (OSError, ValueError):
                meta = {}
            repo = BUNDLED_PLUGIN_SOURCE if meta.get("bundled") else meta.get("repo", "(added by hand)")
            out.append((name, repo, meta.get("installed", "")))
    return out


def python_exe():
    """The console python next to pythonw.exe (pip and PyInstaller need a real one)."""
    exe = sys.executable
    if os.path.basename(exe).lower() == "pythonw.exe":
        alt = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.isfile(alt):
            return alt
    return exe


BUILD_ENV = os.path.join(tempfile.gettempdir(), "royalripper_buildenv")


def _run_step(title, cmd, log, keep=("error", "warning: lib not found", "successfully")):
    """Run one build command, showing progress lines; raise with the output tail if it fails."""
    log(title)
    p = popen(cmd)
    tail = []
    for raw in p.stdout:
        line = raw.rstrip()
        tail = (tail + [line])[-25:]
        low = line.lower()
        if any(k in low for k in keep) or (" info: " in low and ("building" in low or "completed" in low)):
            log("  " + line.split(" INFO: ", 1)[-1])
    if p.wait() != 0:
        log("\n".join("  " + t for t in tail))
        raise RuntimeError("build step failed: " + title.rstrip(" ."))


def _venv_python(env):
    return os.path.join(env, "Scripts", "python.exe") if IS_WIN else os.path.join(env, "bin", "python")


# Pinned build dependencies, installed with pip --require-hashes so a tampered or swapped
# copy can't be built into the app. The wheels listed cover Windows x64 (all the pure ones
# are universal); if pip can't honour them on this PC, the plain install is used and logged.
_PYINSTALLER_PINS = """\
pyinstaller==6.22.3 --hash=sha256:500bd58c7bf7e584a8435adccbd763a0b918d5c12b08d74ff50fd79b2915458b
altgraph==0.17.5 --hash=sha256:f3a22400bce1b0c701683820ac4f3b159cd301acab067c51c653e06961600597
packaging==26.4 --hash=sha256:81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2
pefile==2024.8.26 --hash=sha256:76f8b485dcd3b1bb8166f1128d395fa3d87af26360c2358fb75b80019b957c6f
pyinstaller-hooks-contrib==2026.10 --hash=sha256:dfc3cde20a7ce6c92e803016e66eed4b7050467e2c5f886a3745d89b258c6d6d
pywin32-ctypes==0.2.3 --hash=sha256:8a1513379d709975552d202d942d9837758905c8d01eb82b8bcc30918929e7b8
setuptools==84.2.1 --hash=sha256:ca140b45d5325a9478f880e351484f62fef15f336462e449ca0c03c873d589c2
"""

# pywidevine and everything it pulls in. construct 2.8.8 exists only as an sdist (pip builds
# it); the wheels are for Windows x64 on Python 3.12-3.14. On other setups the plain install
# is used and logged. The pycryptodome wheel is the cp37-abi3 one pywidevine 1.9.0 resolves to.
_PYWIDEVINE_PINS = """\
pywidevine==1.9.0 --hash=sha256:70b5726abc2c3fe763f070da853b7c87d6aeb6131a27778743187258bf97e492
certifi==2026.11.20 --hash=sha256:7422df25243767b9877031a2248cb14d09ddac9beee846f4cef3d5c9191d488f
charset-normalizer==3.5.3 --hash=sha256:40b2ba91f0851aa864994b3c7022e4d96d09026717e6a72e44410d6fb3a74a13 \
--hash=sha256:b66a0e045cf859d7418f26a554509b65f21ebb6d90a95152460781939e8264f4
click==8.5.1 --hash=sha256:8bb5376d2006950386f8c6427613334a2acadc5f559cb80e638d00b4df957e37
construct==2.8.8 --hash=sha256:1b84b8147f6fd15bcf64b737c3e8ac5100811ad80c830cb4b2545140511c4157
idna==3.21 --hash=sha256:387ab0bbea1ee7a196ea5b24eb007bad0242cc3127fe96713939942bc9e720d7
protobuf==6.33.6 --hash=sha256:0cd27b587afca21b7cfa59a74dcbd48a50f0a6400cfb59391340ad729d91d326
pycryptodome==3.24.1 --hash=sha256:c00aa444033bac0379413728e92223c7e2f2b5b85fb3e9284fee19239b6ad8a4
pymp4==1.4.0 --hash=sha256:3401666c1e2a97ac94dffb18c5a5dcbd46d0a436da5272d378a6f9f6506dd12d
pyyaml==6.0.4 --hash=sha256:131d11bd9b60d705a6388366d77ed67850995a4d2be85fe149785a257c17e531 \
--hash=sha256:0a3a351f04dc124f9357512bdb80ac37cd1750cf1371da33e7cbb96d80ac865f \
--hash=sha256:1d2f08c122727c86f8303bb1dd45159ca1de1f2d68798e671ec46974e321008e
requests==2.34.2 --hash=sha256:2a0d60c172f83ac6ab31e4554906c0f3b3588d37b5cb939b1c061f4907e278e0
Unidecode==1.4.0 --hash=sha256:c3c7606c27503ad8d501270406e345ddb480a7b5f38827eafe4fa82a137f0021
urllib3==2.8.0 --hash=sha256:0cf3cae568d36aa9576b28dfb35f11328f1cb974ca7647d9475ebb86c75ac6e3
"""


def _pip_step(py, extra, package, pins, log):
    """pip-install package into the build environment, checking the pinned SHA-256 hashes
    when pip can honour them; otherwise a plain install, said out loud."""
    base = [py, "-m", "pip", "install", "--disable-pip-version-check"] + extra
    pins_path = os.path.join(BUILD_ENV if os.path.isdir(BUILD_ENV) else tempfile.gettempdir(),
                             "requirements-%s.txt" % package)
    with open(pins_path, "w", encoding="utf-8") as f:
        f.write(pins)
    try:
        _run_step("Installing %s (SHA-256 verified) ..." % package,
                  base + ["--require-hashes", "-r", pins_path], log)
    except (RuntimeError, OSError):
        log("  (couldn't install the hash-verified build - installing %s without hash checks)"
            % package)
        _run_step("Installing %s ..." % package, base + [package], log)


def _build_python(log):
    """A private Python environment for the build, so this PC's own Python is never changed."""
    base = python_exe()
    vpy = _venv_python(BUILD_ENV)
    if not os.path.isfile(vpy):
        try:
            _run_step("Creating a private build environment (first build only) ...",
                      [base, "-m", "venv", BUILD_ENV], log)
        except RuntimeError:
            shutil.rmtree(BUILD_ENV, ignore_errors=True)
            log("  Couldn't create one; installing PyInstaller for this Windows user instead.")
            _pip_step(base, ["--user", "--upgrade"], "pyinstaller", _PYINSTALLER_PINS, log)
            return base
    try:
        _pip_step(vpy, ["--upgrade"], "pyinstaller", _PYINSTALLER_PINS, log)
    except (RuntimeError, OSError):
        # Usually a build environment made by a Python that has since been upgraded/removed.
        log("  The private build environment is out of date - recreating it ...")
        shutil.rmtree(BUILD_ENV, ignore_errors=True)
        _run_step("Creating a private build environment ...", [base, "-m", "venv", BUILD_ENV], log)
        _pip_step(vpy, [], "pyinstaller", _PYINSTALLER_PINS, log)
    return vpy


def _version_resource():
    """PyInstaller version-resource text for Windows builds, generated from VERSION."""
    parts = [int(x) for x in VERSION.split(".") if x.isdigit()] or [0]
    while len(parts) < 4:
        parts.append(0)
    ver = ", ".join(str(x) for x in parts[:4])
    return """VSVersionInfo(
  ffi=FixedFileInfo(filevers=(%(v)s), prodvers=(%(v)s), mask=0x3f, flags=0x0,
                    OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904b0', [
    StringStruct('CompanyName', 'Royal Ripper'),
    StringStruct('FileDescription', 'Royal Ripper - Australian TV stream downloader'),
    StringStruct('FileVersion', '%(ver)s'),
    StringStruct('InternalName', '%(app)s'),
    StringStruct('OriginalFilename', '%(app)s%(exe)s'),
    StringStruct('ProductName', 'Royal Ripper'),
    StringStruct('ProductVersion', '%(ver)s')])]),
         VarFileInfo([VarStruct('Translation', [1033, 1200])])])
""" % {"v": ver, "ver": VERSION, "app": APP_ID, "exe": EXE}


def _icon_ico(sizes=(16, 24, 32, 48)):
    """Draw the crown icon and pack it as a Windows .ico - pure Python, no assets shipped."""
    import struct
    BG, GOLD = (27, 42, 74, 255), (245, 197, 66, 255)

    def draw(s):
        px = bytearray(s * s * 4)
        u = float(s)
        r = u / 6.0

        def put(x, y, c):
            i = (y * s + x) * 4
            px[i:i + 4] = bytes(c)

        def tri(a, b, c, x, y):
            def sign(p1, p2, p3):
                return (p3[0] - p2[0]) * (p1[1] - p2[1]) - (p3[1] - p2[1]) * (p1[0] - p2[0])
            d1, d2, d3 = sign((x, y), a, b), sign((x, y), b, c), sign((x, y), c, a)
            return not ((d1 < 0 or d2 < 0 or d3 < 0) and (d1 > 0 or d2 > 0 or d3 > 0))

        band_y0, band_y1 = 0.68 * u, 0.80 * u
        band_x0, band_x1 = 0.24 * u, 0.76 * u
        spikes = [((0.22 * u, band_y0), (0.44 * u, band_y0), (0.30 * u, 0.40 * u)),
                  ((0.38 * u, band_y0), (0.62 * u, band_y0), (0.50 * u, 0.30 * u)),
                  ((0.56 * u, band_y0), (0.78 * u, band_y0), (0.70 * u, 0.40 * u))]
        dots = [(0.30 * u, 0.40 * u), (0.50 * u, 0.30 * u), (0.70 * u, 0.40 * u)]
        rad = 0.045 * u
        for y in range(s):
            for x in range(s):
                fx, fy = x + 0.5, y + 0.5
                cx, cy = min(max(fx, r), u - r), min(max(fy, r), u - r)
                if (fx - cx) ** 2 + (fy - cy) ** 2 > r * r:
                    continue   # outside the rounded square - transparent
                put(x, y, BG)
                hit = (band_x0 <= fx <= band_x1 and band_y0 <= fy <= band_y1
                       or any(tri(*t, fx, fy) for t in spikes)
                       or any((fx - dx) ** 2 + (fy - dy) ** 2 <= rad * rad for dx, dy in dots))
                if hit:
                    put(x, y, GOLD)
        return px

    def bmp(s, px):
        xor = []
        for y in range(s - 1, -1, -1):
            xor.append(b"".join(bytes((px[(y * s + x) * 4 + 2], px[(y * s + x) * 4 + 1],
                                       px[(y * s + x) * 4], px[(y * s + x) * 4 + 3]))
                                for x in range(s)))
        stride = ((s + 31) // 32) * 4
        mask = []
        for y in range(s - 1, -1, -1):
            row = bytearray(stride)
            for x in range(s):
                if px[(y * s + x) * 4 + 3] < 128:
                    row[x // 8] |= 0x80 >> (x % 8)
            mask.append(bytes(row))
        header = struct.pack("<IiiHHIIiiII", 40, s, s * 2, 1, 32, 0,
                             sum(len(r) for r in xor) + sum(len(r) for r in mask), 0, 0, 0, 0)
        return header + b"".join(xor) + b"".join(mask)

    images = [(s, bmp(s, draw(s))) for s in sizes]
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    body = b""
    for s, data in images:
        entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset)
        body += data
        offset += len(data)
    return out + entries + body


def build_exe(log):
    """Build the standalone Royal Ripper app (.exe / .app / binary) into the app folder, on this PC.

    Nothing prebuilt is shipped: each user builds their own exe from royalripper.py.
    """
    if sys.version_info < (3, 8):
        raise RuntimeError("Python 3.8 or newer is needed to build")
    py = _build_python(log)
    check = subprocess.run([py, "-c", "import tkinter; tkinter.Tcl()"], capture_output=True,
                           creationflags=NO_WINDOW)
    if check.returncode != 0:  # PyInstaller would quietly produce an exe that can't open a window
        raise RuntimeError("the build Python has no working Tkinter, so the app couldn't show its "
                           "window. " + TK_HINT)
    check = subprocess.run([py, "-c", "import pywidevine"], capture_output=True,
                           creationflags=NO_WINDOW)
    if check.returncode != 0:  # the protected route (7plus) needs it bundled
        try:
            _pip_step(py, [], "pywidevine", _PYWIDEVINE_PINS, log)
        except (RuntimeError, OSError):
            log("  Couldn't install pywidevine, so protected streams won't download in this build.")
    work = tempfile.mkdtemp(prefix="royalripper_build_")
    try:
        extras = []
        if IS_WIN:
            try:  # version resource + icon, generated on the spot (nothing ships in the repo)
                vf = os.path.join(work, "version_info.txt")
                with open(vf, "w", encoding="utf-8") as f:
                    f.write(_version_resource())
                icon = os.path.join(work, "app.ico")
                with open(icon, "wb") as f:
                    f.write(_icon_ico())
                extras = ["--version-file", vf, "--icon", icon]
            except (OSError, ValueError, struct.error) as e:
                log("  Couldn't generate the version resource/icon (%s) - continuing without." % e)
        _run_step("Building the exe (a minute or two) ...",
                  [py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
                   "--log-level", "WARN", "--name", APP_ID, "--distpath", os.path.join(work, "dist"),
                   "--workpath", os.path.join(work, "build"), "--specpath", work] + extras +
                  [os.path.abspath(__file__)], log)
        dist = os.path.join(work, "dist")
        app = os.path.join(dist, APP_ID + ".app")
        exe = app if IS_MAC and os.path.isdir(app) else os.path.join(dist, APP_ID + EXE)
        if not os.path.exists(exe):
            raise RuntimeError("PyInstaller finished but produced nothing")
        out = os.path.join(BASE_DIR, os.path.basename(exe))
        try:
            if os.path.isdir(exe):  # macOS .app bundle
                if os.path.isdir(out):
                    shutil.rmtree(out)
                shutil.copytree(exe, out, symlinks=True)
            else:
                shutil.copy2(exe, out)
                make_executable(out)
        except OSError as e:
            raise RuntimeError("couldn't write %s - close it if it's running, then build again (%s)"
                               % (os.path.basename(out), e))
        if not os.path.isdir(out):  # self-check: the fresh exe must report its own version
            check_file = os.path.join(work, "selfcheck.txt")
            try:
                subprocess.run([out, "--version", check_file], capture_output=True,
                               creationflags=NO_WINDOW, timeout=120)
            except subprocess.TimeoutExpired:
                raise RuntimeError("the freshly built exe didn't answer the version self-check")
            ok = False
            try:
                with open(check_file, encoding="utf-8") as f:
                    ok = f.read().strip() == VERSION
            except OSError:
                pass
            if not ok:
                raise RuntimeError("the freshly built exe didn't report version %s - it may be broken"
                                   % VERSION)
            log("Self-check passed: %s reports v%s." % (os.path.basename(out), VERSION))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    try:
        os.makedirs(BIN_DIR, exist_ok=True)
        with open(os.path.join(BIN_DIR, ".exe-version"), "w") as f:
            f.write(VERSION)
    except OSError:
        pass
    log("Built %s. It runs without Python - keep it in this folder next to bin." % out)
    return out


def kill_tree(proc):
    """Stop yt-dlp and any ffmpeg/aria2c child it spawned."""
    if proc.poll() is not None:
        return
    if IS_WIN:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True, creationflags=NO_WINDOW)
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()


def popen(args, stderr=subprocess.STDOUT):
    return subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=stderr, stdin=subprocess.DEVNULL,
        encoding="utf-8", errors="replace", bufsize=1, creationflags=NO_WINDOW,
        start_new_session=not IS_WIN)  # own process group, so Stop can end its children too


BUILDER = "build_exe.bat" if IS_WIN else "build.command" if IS_MAC else "build.sh"
APP_FILE = APP_ID + (".exe" if IS_WIN else ".app" if IS_MAC else "")
TK_HINT = ("Reinstall Python from python.org with 'tcl/tk and IDLE' ticked." if IS_WIN else
           "Install Python from python.org (it includes Tk), or: brew install python-tk" if IS_MAC else
           "Install Tk for Python, e.g.  sudo apt install python3-tk")


def stale_exe_note():
    """If this is a built exe and the royalripper.py next to it is a newer version, say so."""
    if not getattr(sys, "frozen", False):
        return None
    try:
        with open(os.path.join(BASE_DIR, "royalripper.py"), encoding="utf-8") as f:
            m = re.search(r'^VERSION = "([\d.]+)"', f.read(), re.M)
    except OSError:
        return None
    ver = lambda v: tuple(int(x) for x in v.split("."))
    if m and ver(m.group(1)) > ver(VERSION):
        return ("This %s is v%s, but the royalripper.py next to it is v%s. Run %s to rebuild it, "
                "or you'll keep getting the old version." % (APP_FILE, VERSION, m.group(1), BUILDER))
    return None


SWITCH_TO_NIGHTLY = False  # set when old settings are moved to the nightly default


def load_settings():
    s = dict(DEFAULTS)
    s["cfg_ver"] = ""  # unknown until read from the file
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        for k, v in (saved.items() if isinstance(saved, dict) else ()):
            if k not in DEFAULTS:
                continue
            if isinstance(DEFAULTS[k], bool):
                if isinstance(v, bool):
                    s[k] = v
            elif isinstance(v, (str, int, float)) and not isinstance(v, bool):
                s[k] = str(v)
    except (OSError, ValueError):
        pass
    if not os.path.isfile(SETTINGS_FILE):
        s["cfg_ver"] = DEFAULTS["cfg_ver"]
    for k, choices in (("mode", ("Video", "Audio")), ("quality", QUALITIES), ("container", CONTAINERS),
                       ("audio_fmt", AUDIO_FORMATS), ("template", list(TEMPLATES)), ("frags", FRAGMENTS),
                       ("cookies", BROWSERS), ("signin_browser", SIGNIN_BROWSER_CHOICES),
                       ("enc_codec", ENC_CODECS), ("enc_quality", ENC_QUALITY),
                       ("enc_speed", ENC_SPEED), ("enc_resize", ENC_RESIZE), ("enc_audio", ENC_AUDIO),
                       ("enc_vendor", [""] + GPU_VENDORS), ("nfo", NFO_STYLES), ("min_quality", MIN_QUALITIES),
                       ("parallel", PARALLEL)):
        if s[k] not in choices:
            s[k] = DEFAULTS[k]
    if not str(s["outdir"]).strip():
        s["outdir"] = DEFAULTS["outdir"]
    if s.get("cfg_ver") != DEFAULTS["cfg_ver"]:  # first start on 1.0.1: nightly becomes the default
        global SWITCH_TO_NIGHTLY
        SWITCH_TO_NIGHTLY = not s["nightly"] or SWITCH_TO_NIGHTLY
        s["nightly"] = True
        s["cfg_ver"] = DEFAULTS["cfg_ver"]
    # A USB stick gets a different drive letter on each PC: don't trust a dead path.
    if not os.path.isdir(os.path.splitdrive(s["outdir"])[0] + os.sep):
        s["outdir"] = DEFAULTS["outdir"]
    return s


# ---- display scaling --------------------------------------------------------
# The interface is designed at 1100x820 "design pixels" for a 1080-line screen. These
# helpers work out how large those should be on the screen the window is really on:
# Windows' own scaling (100-200%) times the display's resolution, clamped to fit. The
# mapping is a smooth ratio, not a table of known screens, so any resolution works - a
# 480p window and an 8K panel alike - and when Windows' scaling can't be read at all
# (or a driver reports nonsense) the display's own resolution drives the size alone.

# The knobs of the mapping, named so they read as policy:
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

def hard_exit():
    """End the process the blunt way. A close in the middle of the browser-CDM
    route leaves the browser's Widevine threads running, and letting Python wind
    down normally over them can wedge the exit - the window is gone but the
    process hangs around, keeps the work files locked, and the next run's queue
    freezes on those locks. So don't wind down: flush what's pending and end
    the process outright."""
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(0)


def close_app(app):
    """Everything the window's close does, with the queue saved FIRST and every
    step guarded on its own: a close that raised halfway used to skip the queue
    save and the destroy, leaving a dead window on screen; and the hard exit at
    the end (see hard_exit) is what keeps a mid-CDM close from wedging the
    process. The queue is saved before anything is killed, so even a kill that
    never returns leaves the queue intact - a Working item saves as Queued
    (save_queue does that mapping), ready for the next run."""
    try:
        app.save_settings()
    except Exception:
        pass
    try:
        save_queue(list(app.items.values()))
    except Exception:
        pass
    try:
        app.stop_flag = True
    except Exception:
        pass
    try:
        app._kill_all()
    except Exception:
        pass
    for p in list(getattr(app, "live_procs", {}).values()):
        try:
            kill_tree(p)
        except Exception:
            pass
    try:
        app.root.destroy()
    except Exception:
        pass
    hard_exit()


def clean_cdm_temp():
    """Delete rr-cdm-* temp dirs left behind by closes that killed the process
    mid-CDM (the hard exit can't run the CDM route's own cleanup). Only dirs
    older than an hour go, so a parallel instance's live CDM storage is safe."""
    if not IS_WIN:
        return
    try:
        cut = time.time() - 3600
        for p in glob.glob(os.path.join(tempfile.gettempdir(), "rr-cdm-*")):
            try:
                if os.path.getmtime(p) < cut:
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass
    except Exception:
        pass


class App:
    COLS = (("title", "Title / URL", 380), ("mode", "Mode", 90), ("status", "Status", 110),
            ("pct", "Progress", 80), ("speed", "Speed", 90), ("eta", "ETA", 70))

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
        try:
            with open(os.path.join(BASE_DIR, "scaling_debug.txt"), "w", encoding="utf-8") as _d:
                _d.write("Royal Ripper scaling diagnostic\n")
                _d.write("  python: %s\n" % sys.version.split()[0])
                _d.write("  primary screen (winfo): %dx%d\n" % (root.winfo_screenwidth(), root.winfo_screenheight()))
                _d.write("  window's monitor: %dx%d\n" % (sw, sh))
                _d.write("  window's monitor dpi scale: %.3f\n" % dpi)
                _d.write("  ui scale: %.3f\n" % self.ui_scale)
                _d.write("  window: %dx%d\n" % (w, h))
        except Exception:
            pass
        # follow the window to another monitor with different scaling (laptop <-> desktop),
        # and Windows scaling changes made while running
        root.bind("<Configure>", self._on_root_configure, add="+")
        self.q = queue.Queue()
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
        self.item_lines = None   # error/warning lines from the item being downloaded
        self.settings_win = None
        self.live_procs = {}     # iid -> running live recording process
        self.live_stop = set()
        self.run_stats = {"done": 0, "failed": 0, "new": []}
        self.history = load_history()
        self.watch = load_watch()

        s = load_settings()
        self.v = {k: (tk.BooleanVar(value=val) if isinstance(val, bool) else tk.StringVar(value=val))
                  for k, val in s.items()}
        set_proxies(s.get("proxies", ""))
        set_nz_proxy(s.get("nz_proxy", ""))
        global USE_SYSTEM_CERTS, USE_NIGHTLY
        USE_SYSTEM_CERTS = bool(s.get("syscerts"))
        USE_NIGHTLY = bool(s.get("nightly"))
        if SWITCH_TO_NIGHTLY:
            self.save_settings()
        self._build()
        self._mode_changed()
        self.root.bind_class("Toplevel", "<Map>", self._on_toplevel_map, add="+")
        self.apply_theme()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self._pump)
        root.after(300, self._check_tools)
        shutil.rmtree(APP_UPDATE_DIR, ignore_errors=True)  # left over from an update that's now installed
        root.after(30000, self._auto_app_check)
        root.after(45000, self._auto_keys_refresh)
        auto_assign_engines(self.log)
        note = stale_exe_note()
        if note:
            root.after(600, lambda: (self.log(note), messagebox.showwarning(APP_NAME, note)))
        self.refresh_installed()
        try:
            self._restore_queue()
        except Exception as e:
            self.log("Couldn't restore last time's queue: %s" % e)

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
        tools.add_command(label="Update yt-dlp now", command=self.update_ytdlp)
        tools.add_command(label="Update all the other tools now", command=lambda: self._auto_tool_update(force=True))
        tools.add_command(label="Check for a %s update" % APP_NAME, command=lambda: self._auto_app_check(force=True))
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
        self.root.config(menu=menu)
        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill="both", expand=True, padx=6, pady=(6, 2))
        page = ttk.Frame(self.tabs)
        self.tabs.add(page, text="  Downloads  ")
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
        self.w_subs = ttk.Checkbutton(r, text="Subtitles (embed)", variable=self.v["subs"])
        self.w_subs.pack(side="left", padx=8)
        self.w_sidesubs = ttk.Checkbutton(r, text="Sidecar .srt", variable=self.v["sidesubs"])
        self.w_sidesubs.pack(side="left", padx=8)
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

        r = ttk.Frame(opt); r.pack(fill="x", padx=6, pady=(3, 6))
        ttk.Label(r, text="Extra yt-dlp args").pack(side="left")
        ttk.Entry(r, textvariable=self.v["extra"]).pack(side="left", fill="x", expand=True, padx=4)

        bar = ttk.Frame(page); bar.pack(fill="x", **pad)
        self.b_start = ttk.Button(bar, text="Start", command=self.start)
        self.b_start.pack(side="left")
        self.b_stop = ttk.Button(bar, text="Stop", command=self.stop, state="disabled")
        self.b_stop.pack(side="left", padx=4)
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
        self.tree.bind("<Delete>", lambda e: self.remove_selected())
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

    # ---- plugins tab
    PCOLS = (("have", "", 30), ("repo", "Repository", 270), ("stars", "Stars", 60),
             ("updated", "Updated", 90), ("desc", "Description", 450))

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

    def _bg(self, fn, done):
        """Run fn() off the UI thread, then post `done` (a message tuple) with the result."""
        def work():
            try:
                self.q.put(done + (fn(), None))
            except Exception as e:
                self.q.put(done + (None, e))
        self.bg(work)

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

    def _enqueue(self, url, o, label=None, extra=None):
        self._maybe_ask_ten_login(url)
        if label is None:
            label = "Audio " + o["audio_fmt"] if o["mode"] == "Audio" else o["quality"] + " " + o["container"]
        iid = self.tree.insert("", "end", values=(url, label, "Queued", "", "", ""))
        self.items[iid] = dict({"url": url, "opts": dict(o), "status": "Queued"}, **(extra or {}))
        return iid

    # ---- show search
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
        ttk.Button(b, text="Add whole show to queue", command=add_queue).pack(side="left", padx=6)
        ttk.Button(b, text="Add to watch list", command=watch).pack(side="left")
        ttk.Button(b, text="Open in browser", command=browser).pack(side="left", padx=6)
        ttk.Button(b, text="Close", command=win.destroy).pack(side="right")
        self.save_settings()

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
            jobs = [(label, globals()[fn]) for label, name, fn in self.SETUP_TOOLS + EXTRA_TOOLS if not tool_path(name)]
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
    def export_clicked(self):
        self.save_settings()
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
    def _save_queue_soon(self):
        if getattr(self, "_queue_save_pending", False):
            return
        self._queue_save_pending = True

        def go():
            self._queue_save_pending = False
            try:
                save_queue(list(self.items.values()))
            except Exception:
                pass
        self.root.after(1500, go)

    def _restore_queue(self):
        saved = load_queue()
        if not saved:
            return
        for it in saved:
            o = dict(self.opts(), **it["opts"])
            st = it.get("status") if it.get("status") in ("Queued", "Failed", "Stopped") else "Queued"
            label = "Audio " + o.get("audio_fmt", "") if o.get("mode") == "Audio" else "%s %s" % (o.get("quality", ""), o.get("container", ""))
            iid = self.tree.insert("", "end", values=(it["url"], label, it.get("shown") or st, "", it.get("title", ""), ""))
            self.items[iid] = {"url": it["url"], "opts": o, "status": st, "title": it.get("title", ""),
                               "shown": it.get("shown", "")}
        n_q = sum(1 for it in saved if it.get("status") in ("Queued", "Working"))
        self.log("Restored %d download(s) from last time%s." % (len(saved), " - press Start to carry on" if n_q else ""))
        self._summary()

    # ---- 1.0.8: helper tools kept up to date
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
        tv = ttk.Treeview(f, columns=("pick", "s", "e", "title"), show="headings", selectmode="extended")
        for cid, text, w, anchor in (("pick", "Get", 40, "center"), ("s", "Season", 60, "center"),
                                     ("e", "Ep", 60, "center"), ("title", "Title", 540, "w")):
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
                                                          "" if ep == "show" else ep, e["title"]))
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
        add_history(entry)
        self.history = getattr(self, "history", [])
        self.history.append(entry)
        self._fill_history()

    # ---- history tab
    def _build_history_tab(self):
        page = ttk.Frame(self.tabs)
        self.tabs.add(page, text="  History  ")
        r = ttk.Frame(page); r.pack(fill="x", padx=8, pady=6)
        ttk.Label(r, text="Search").pack(side="left")
        self.h_term = tk.StringVar()
        ttk.Entry(r, textvariable=self.h_term, width=34).pack(side="left", padx=6)
        self.h_term.trace_add("write", lambda *a: self._fill_history())
        self.h_count = tk.StringVar()
        ttk.Label(r, textvariable=self.h_count).pack(side="left", padx=8)
        f = ttk.Frame(page); f.pack(fill="both", expand=True, padx=8, pady=4)
        self.h_tree = ttk.Treeview(f, columns=("when", "title", "site", "file"), show="headings", selectmode="browse")
        for cid, text, w in (("when", "Downloaded", 120), ("title", "Title", 360), ("site", "Site", 120),
                             ("file", "File", 320)):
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
            self.h_tree.insert("", "end", iid=str(n), values=(e.get("time", ""), e.get("title", ""),
                                                               e.get("site", ""), os.path.basename(files[0])))
            shown += 1
            if shown >= 2000:
                break
        self.h_count.set("%d download(s)" % len(self.history))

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
            "Downloads tab. Only episodes that aren't in archive.txt are fetched.")).pack(anchor="w", padx=8, pady=(8, 2))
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
        self.w_tree = ttk.Treeview(f, columns=("name", "url", "match", "last", "got"), show="headings")
        for cid, text, w in (("name", "Name", 200), ("url", "Link", 360), ("match", "Titles containing", 120),
                             ("last", "Last checked", 120), ("got", "Episodes got", 90)):
            self.w_tree.heading(cid, text=text)
            self.w_tree.column(cid, width=w, anchor="w", stretch=cid == "url")
        self.w_tree.pack(fill="both", expand=True)
        b = ttk.Frame(page); b.pack(fill="x", padx=8, pady=(4, 8))
        ttk.Button(b, text="Check all now", command=lambda: self.watch_check()).pack(side="left")
        ttk.Button(b, text="Check selected", command=lambda: self.watch_check(self.w_tree.selection())).pack(side="left", padx=6)
        ttk.Button(b, text="Remove selected", command=self.watch_remove).pack(side="left")
        ttk.Checkbutton(b, text="Check once a day by itself", variable=self.v["watch_daily"],
                        command=self.save_settings).pack(side="left", padx=12)
        self.w_status = tk.StringVar()
        ttk.Label(b, textvariable=self.w_status).pack(side="right")
        self._fill_watch()

    def _fill_watch(self):
        self.w_tree.delete(*self.w_tree.get_children())
        for n, w in enumerate(self.watch):
            last = w.get("last", "never")
            ea = w.get("expect_air") or {}
            if ea.get("date"):  # the premiere the watch list is waiting for
                last += " - next airs %s" % _pretty_day(ea["date"])
            self.w_tree.insert("", "end", iid=str(n), values=(w.get("name", ""), w["url"], w.get("match", ""),
                                                              last, w.get("got", 0)))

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
            count = lambda: sum(1 for _ in open(ARCHIVE_FILE, encoding="utf-8")) if os.path.isfile(ARCHIVE_FILE) else 0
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
            o = dict(self.opts(), archive=True, playlist=True, watch=w.get("name") or w["url"],
                     match=w.get("match", ""))
            self._enqueue(w["url"], o, label="Watch: " + (w.get("name") or "")[:30])
            w["last"] = time.strftime("%Y-%m-%d %H:%M")
        save_watch(self.watch)
        self._fill_watch()
        write_stamp(LAST_WATCH_FILE)
        self.log("Watch list: checking %d show(s) for new episodes ..." % len(todo))
        self._summary()
        if not self.running:
            self.start()

    def _auto_watch(self):
        try:
            # the daily engine stays as it was; an entry waiting for an episode
            # whose air day has arrived gets its catch-up check on next start
            if self.watch and tool_path("yt-dlp") and not self.busy_tools and (
                    air_due(self.watch) or (self.v["watch_daily"].get()
                                            and stamp_age(LAST_WATCH_FILE) > 20 * 3600)):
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

    # ---- settings window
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
        ttk.Checkbutton(g, text="On 10, a pasted episode link queues its whole season (not just that episode)",
                        variable=self.v["ten_season"]).pack(anchor="w", **pad)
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
        ttk.Checkbutton(t, text="Build MKV files with mkvmerge, like the Rip Pack (ffmpeg if it isn't installed)",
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
                self.tool_job(globals()[fn])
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
        ttk.Label(win, wraplength=460, justify="left", text=(
            "Some sites only let signed-in accounts download. For SBS, 9Now, 7plus, iView and TVNZ+ "
            "Royal Ripper uses your sign-in from Firefox, Edge or Chrome (it never sees that password; "
            "TVNZ+ signs you in with a code it emails you). 10 needs your email and password instead.")
            ).pack(anchor="w", padx=14, pady=(14, 8))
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
                    subprocess.Popen([exe, chosen()[1]])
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

    def _install_app_update(self, info):
        if self.running or self.live_procs or self.busy_tools:
            return messagebox.showinfo(APP_NAME, "Wait for downloads, recordings and tool updates to finish first.")
        self.log("Getting %s v%s ..." % (APP_NAME, info["version"]))

        def work():
            try:
                script = prepare_app_update(info, lambda t: self.q.put(("log", t)))
            except Exception as e:
                self.ui(lambda e=e: messagebox.showerror(
                    APP_NAME, "Couldn't get the update:\n\n%s\n\nYou can download it from the release page "
                    "instead." % e))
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

    def _row_menu(self, event):
        iid = self.tree.identify_row(event.y)
        item = self.items.get(iid)
        if not item:
            return
        self.tree.selection_set(iid)
        f = self._row_file(iid)
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label="Play / open the file", state="normal" if f else "disabled",
                      command=lambda: open_path(f))
        m.add_command(label="Show in folder", command=lambda: show_in_folder(f) if f else open_path(item["opts"]["outdir"]))
        m.add_separator()
        if item.get("live"):
            m.add_command(label="Stop recording" if item["status"] == "Recording" else "Cancel recording",
                          state="normal" if item["status"] in ("Recording", "Scheduled") else "disabled",
                          command=lambda: self.stop_live(iid))
        m.add_command(label="Retry", state="normal" if item["status"] in ("Failed", "Stopped", "Done") else "disabled",
                      command=lambda: self._retry_one(iid))
        m.add_command(label="Remove from list", state="disabled" if item["status"] in ("Working", "Recording") else "normal",
                      command=self.remove_selected)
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
    def bg(self, fn):
        """Run fn on its own daemon thread - the one way fire-and-forget background
        work starts."""
        threading.Thread(target=fn, daemon=True).start()

    def ui(self, fn):
        """Run fn on the window thread: the pump queue delivers it to the widget code,
        where a crash in one ui job can't take a worker down."""
        self.q.put(("call", fn))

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

    def opts(self):
        return {k: var.get() for k, var in self.v.items()}

    def save_settings(self):
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(self.opts(), f, indent=2)
        except OSError:
            pass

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
        stays 'Queued' so the worker will claim it."""
        it = self.items[iid]
        it["status"] = status
        if self.tree.exists(iid):
            self.tree.item(iid, values=(it["url"], self.tree.set(iid, "mode"),
                                        row_text or status, "", "", ""))

    def retry_failed(self):
        for iid, it in self.items.items():
            if it["status"] in ("Failed", "Stopped") and not it.get("live"):
                self._requeue_row(iid)
        self._summary()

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
        self.status.set("%d queued, %d done, %d failed%s" % (
            st.count("Queued"), st.count("Done"), st.count("Failed"),
            "  -  running" if self.running else ""))

    # ---- per-download-thread state (several downloads can run at once)
    _tls = threading.local()

    def _proc_get(self):
        return getattr(App._tls, "proc", None)

    def _proc_set(self, p):
        running = self.__dict__.setdefault("_running_procs", set())
        old = getattr(App._tls, "proc", None)
        if old is not None:
            running.discard(old)
        App._tls.proc = p
        if p is not None:
            running.add(p)
    proc = property(_proc_get, _proc_set)
    item_lines = property(lambda self: getattr(App._tls, "item_lines", None),
                          lambda self, v: setattr(App._tls, "item_lines", v))
    item_log = property(lambda self: getattr(App._tls, "item_log", None),
                        lambda self, v: setattr(App._tls, "item_log", v))
    cert_failed = property(lambda self: getattr(App._tls, "cert_failed", False),
                           lambda self, v: setattr(App._tls, "cert_failed", v))

    def _kill_all(self):
        for p in list(self.__dict__.get("_running_procs", ())):
            kill_tree(p)

    # ---- tools (yt-dlp / ffmpeg)
    SETUP_TOOLS = SETUP_TOOLS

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
        extras = [(label, globals()[fn]) for label, name, fn in EXTRA_TOOLS if not tool_path(name)] if IS_WIN else []
        missing = [(label, globals()[fn]) for label, name, fn in self.SETUP_TOOLS if not tool_path(name)]
        if extras and not missing:
            self.bg(lambda: install_extras(lambda t: self.q.put(("log", t))))
        if not missing:
            self.log("Ready. yt-dlp: " + tool_path("yt-dlp"))
            if SWITCH_TO_NIGHTLY and tool_path("yt-dlp") == os.path.join(BIN_DIR, "yt-dlp" + EXE):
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
        global USE_NIGHTLY
        USE_NIGHTLY = bool(self.v["nightly"].get())
        self.save_settings()
        self.log("yt-dlp channel: %s. Switching now ..." % ("nightly" if USE_NIGHTLY else "stable"))
        self.update_ytdlp()

    def _syscerts_changed(self):
        global USE_SYSTEM_CERTS
        USE_SYSTEM_CERTS = bool(self.v["syscerts"].get())
        self.log("Windows certificate checks %s." % ("on" if USE_SYSTEM_CERTS else "off"))
        self.save_settings()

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
        channel = "nightly" if USE_NIGHTLY else "stable"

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
                    try:
                        with open(LAST_UPDATE_FILE, "w") as f:
                            f.write(str(time.time()))
                    except OSError:
                        pass
            except OSError as e:
                self.log("Update failed: %s" % e)
            self.q.put(("tools_done", False))
        self.bg(work)

    def _auto_update(self):
        """Sites change often, so check for a newer yt-dlp once a day, in the background."""
        try:
            last = float(open(LAST_UPDATE_FILE).read().strip())
        except (OSError, ValueError):
            last = 0
        if not self.v["autoupdate"].get():
            return
        if time.time() - last >= AUTO_UPDATE_EVERY and tool_path("yt-dlp") == os.path.join(BIN_DIR, "yt-dlp" + EXE):
            self.log("Checking for a newer yt-dlp ...")
            self.update_ytdlp(quiet=True)

    # ---- downloading
    def start(self):
        if self.running or self.busy_tools:
            return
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
            self.log("Save drive: %.1f GB free." % free)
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

    def _bump(self, key, value=1):
        with self.__dict__.setdefault("_stats_lock", threading.Lock()):
            if key == "new":
                self.run_stats["new"].append(value)
            else:
                self.run_stats[key] = self.run_stats.get(key, 0) + value

    def _worker_loop(self, exe):
        while not self.stop_flag:
            iid = self._next()
            if iid is None:
                break
            item = self.items.get(iid)
            if item is None:  # removed from the queue a moment ago
                continue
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

            try:
                result, errors, label = attempt()
                if result == "Failed" and self.cert_failed and not USE_SYSTEM_CERTS and not self.stop_flag:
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
            self.proc = None
            item["status"] = result
            if result == "Failed":
                why = label or friendly_error(self.item_lines) or "Failed - see the log"
                self.log("FAILED: %s - %s%s" % (item["url"], why, " (%d error lines above)" % errors if errors else ""))
                why = self._arm_auto_retry(iid, item, why)
                exp = item.get("expires")
                if exp and exp - time.time() < 7 * 86400:
                    why += " (leaves %s)" % time.strftime("%a %d %b", time.localtime(exp))
                    notify(APP_NAME, "%s failed and leaves the site %s - retry before then" % (
                        item.get("title") or "An episode", time.strftime("%a %d %b", time.localtime(exp))),
                        item["opts"].get("sound", True))
                shown = why + "  - double-click for a report"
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

    def _encode_item(self, iid, item, label):
        """Re-encode this item's newly downloaded videos if Settings > Encoding says so."""
        o = item["opts"]
        if not o.get("encode") or o["mode"] != "Video":
            return "Done", label
        files = [f for f in item.get("files") or [] if f.lower().endswith(VIDEO_EXTS) and os.path.isfile(f)
                 and os.path.getmtime(f) >= item.get("started", 0) - 5]  # never re-encode older files
        for n, f in enumerate(files, 1):
            if self.stop_flag:
                return "Stopped", label
            name = os.path.basename(f)
            before = os.path.getsize(f)
            self.log("Re-encoding %s (%s) ..." % (name, encoder_name(o)))
            last = [0.0]

            def on_pct(v, n=n):
                if v - last[0] >= 1 or v >= 99:
                    last[0] = v
                    self.q.put(("item", iid, {"status": "Encoding %d%%" % v + (" (%d/%d)" % (n, len(files)) if len(files) > 1 else ""),
                                              "pct": "%.0f%%" % v, "speed": "", "eta": ""}))
            try:
                used = encode_file(f, o, on_pct, self._set_proc, self.log, stopped=lambda: self.stop_flag)
            except RuntimeError as e:
                if self.stop_flag:
                    return "Stopped", label
                self.log("Couldn't encode %s: %s (the original download was kept)" % (name, e))
                return "Failed", "Re-encoding failed - the original was kept"
            self.log("Re-encoded %s with %s: %.0f MB -> %.0f MB" % (name, used, before / 1048576, os.path.getsize(f) / 1048576))
            item.setdefault("reencoded", []).append(os.path.normcase(os.path.abspath(f)))
        return "Done", label

    def _use_system_certs(self):
        """Called from the download thread when yt-dlp hits a certificate failure."""
        global USE_SYSTEM_CERTS
        USE_SYSTEM_CERTS = True
        self.log(cert_hint("CERTIFICATE_VERIFY_FAILED"))
        self.q.put(("syscerts_on",))

    def _set_proc(self, p):
        self.proc = p
        if self.stop_flag:  # Stop was pressed while this was starting
            kill_tree(p)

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
            move_finished(work, o["outdir"], self.log)
            for i in infos:
                if i["filepath"].startswith(work):
                    i["filepath"] = os.path.join(o["outdir"], os.path.relpath(i["filepath"], work))
        if o["template"] == PLEX:
            for i in infos:
                i["filepath"] = plex_move(i["filepath"], i, o["outdir"], o["mode"] == "Audio", self.log)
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
        """Run a yt-dlp download, feeding progress and stages to the queue row. -> (code, errors)"""
        errors, tail, told, phase, parts, last_post = 0, "", None, None, 0, 0.0
        smooth = SmoothProgress()
        try:
            try:
                self._set_proc(popen(args))
            except OSError as e:
                self.log("Could not run yt-dlp: %s" % e)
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
        t = threading.Thread(target=pump, daemon=True)
        t.start()
        out = p.stdout.read()
        code = p.wait()
        t.join(5)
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
        page can't be read the recipe way (the caller then downloads normally)."""
        site, r = rec
        o, url = item["opts"], item["url"]
        auth = auth_args(o, login)
        have_ff = os.path.isfile(os.path.join(BIN_DIR, "ffmpeg" + EXE))

        def status(text, **kw):
            self.q.put(("item", iid, dict(status=text, **kw)))
        status("Reading page", speed="", eta="")
        self.log("\n%s recipe: %s" % (r["name"], url))

        # 1. Read the page. Each video found prints its save path, then its details as JSON;
        # a season/series page prints one pair per episode (works on old and new yt-dlp alike).
        extra = split_extra(o.get("extra", ""))
        prot = None
        if site in ("tvnz.co.nz", "threenow.co.nz"):
            # the NZ recipes skip yt-dlp entirely: the sites' own APIs say everything
            try:
                prot = nz_resolve(site, url, self.log)
            except NZError as e:
                self.log(str(e))
                raise RecipeFallback(str(e))
            found, fname, err, code = [(prot["fname"], prot["info"])], prot["fname"], "", 0
        else:
            def read_the_page(u):
                c, out, err = self._capture(
                    [exe, "--ignore-config", "--no-colors", "--encoding", "utf-8", "--simulate", "--flat-playlist"] + tls_args() + plugin_args(exe) + [
                     "--yes-playlist" if o["playlist"] else "--no-playlist", "--windows-filenames",
                     "-P", o["outdir"], "-o", TEMPLATES.get(o["template"], TEMPLATES["Title"]),
                     "--print", "filename", "--print", "%()j"] + seven_title_args(u) + auth + extra + ["--", u])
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
                return c, found, fname, err

            code, found, fname, err = read_the_page(url)
            if self.stop_flag:
                return "Stopped", 0
            if code != 0 or not found:
                fixed = ten_repair_episode(url, self.log)
                if fixed and fixed.lower() != url.strip().rstrip("/").lower():
                    self.log("10 moved this episode - using its current address: %s" % fixed)
                    url = item["url"] = fixed
                    code, found, fname, err = read_the_page(url)
                    if self.stop_flag:
                        return "Stopped", 0
        if code != 0 or not found:
            host = url_host(url)
            if host_matches(host, "10.com.au") or host_matches(host, "10play.com.au"):
                # A 10 season page: it no longer carries the episode links yt-dlp reads, so
                # expand the page's own episode data instead.
                eps = ten_season_episodes(url, self.log)
                if eps:
                    urls, _skipped = self._only_new([u for _, u in eps], o)
                    if urls:
                        self._queue_after(iid, urls)
                        self.log("Queued %d episode(s) from the 10 season page." % len(urls))
                        return "Done", 0, "Queued %d episodes" % len(urls)
                    self.log("Every episode of that season is already in your history - nothing new to queue.")
                    return "Done", 0, "Nothing new - all in history"
            if drm_suspect(err):
                self.log("This one is DRM-protected - trying the protected (Widevine) route.")
                prot = self._protected_resolve(exe, o, url, auth, extra)
                if prot:
                    found = [(prot["fname"], prot["info"])]
            if not prot:
                raise RecipeFallback("couldn't read the page")
        fname, info = found[0]
        if len(found) > 1 or info.get("_type") in ("url", "url_transparent", "playlist"):
            urls = []
            for _, e in found:  # a series page lists links to each episode's own page
                u = e.get("url") if e.get("_type") in ("url", "url_transparent") else e.get("webpage_url")
                if (u or "").startswith(("http://", "https://")) and u != url and u not in urls:
                    if o.get("match") and e.get("title") and o["match"].lower() not in str(e["title"]).lower():
                        continue
                    urls.append(u)
            if not urls and o.get("match"):
                self.log("Nothing on %s matches '%s'." % (url, o["match"]))
                return "Done", 0, "Nothing matches the filter"
            if not urls:  # several videos on this one page, not links to episode pages
                raise RecipeFallback("this page holds several videos rather than episode links")
            urls, _skipped = self._only_new(urls, o)
            if not urls:
                self.log("Every episode on that page is already in your history - nothing new to queue.")
                return "Done", 0, "Nothing new - all in history"
            self._queue_after(iid, urls)
            self.log("Queued %d episode(s) from %s" % (len(urls), info.get("playlist_title") or url))
            return "Done", 0, "Queued %d episodes" % len(urls)

        # 2. Where it will be saved, and whether it's already there.
        if not fname:
            raise RecipeFallback("no file name")
        # Honour the container setting (MP4 by default). MKV is what the pack used and still
        # keeps forced-subtitle flags and track titles best; webm can't hold these streams
        # without re-encoding, so recipe sites save MKV when webm is asked for.
        ext = ".mkv" if o["container"] == "webm" else "." + o["container"]
        if o["container"] == "webm":
            self.log("webm can't hold these streams without re-encoding - saving as MKV instead.")
        final = with_outdir(os.path.splitext(fname)[0] + ext, o["outdir"])
        if o["template"] == PLEX:
            final = os.path.join(o["outdir"], plex_rel(info, ext))
        title = info.get("title") or os.path.basename(final)
        item["title"] = title
        if o.get("match") and o["match"].lower() not in title.lower():
            self.log("Skipped (title doesn't contain '%s'): %s" % (o["match"], title))
            return "Done", 0, "Skipped (filter)"
        self.q.put(("item", iid, {"title": title}))
        exp = expiry_of(info)
        if exp:
            item["expires"] = exp
            self.log("Available until %s." % time.strftime("%a %d %b %Y", time.localtime(exp)))
        aid = archive_id(info)
        item["site_compare"] = None  # reset per episode: a season page loops through here
        if o["archive"] and aid and in_archive(aid):
            old_fp = None if o.get("watch") else stored_fingerprint(
                getattr(self, "history", []), item, aid, self.log)
            if not old_fp:
                self.log("Already downloaded (in archive.txt): " + title)
                item["infos"] = [dict(info, filepath=final, webpage_url=info.get("webpage_url") or item["url"])]
                return "Done", 0, "Skipped (archive)"
            item["site_compare"] = old_fp
            self.log("Already in the archive - downloading again to compare "
                     "(the site may have changed this one).")
        if not item["site_compare"] and os.path.exists(final):
            self.log("Already downloaded: " + final)
            item["infos"] = [dict(info, filepath=final, webpage_url=info.get("webpage_url") or item["url"])]
            return "Done", 0
        os.makedirs(os.path.dirname(final), exist_ok=True)
        if o["thumb"]:
            self.log("Note: thumbnails aren't added to %s downloads." % r["name"])
        work = os.path.join(o["outdir"], WORK_DIR, safe_name(info.get("id") or title))
        os.makedirs(work, exist_ok=True)

        # 3. Video: protected (7plus DRM), N_m3u8DL-RE (7plus), the higher-quality stream, the
        # standard stream, the page.
        manifest = manifest_of(info)
        heights = stream_heights(info)

        # 2b. A DRM-protected episode: get its real ladder, init data and content keys up front,
        # so everything after this downloads through the protected route.
        keys_file = protected_src = licence = None
        if prot:
            status("Reading protected stream", pct="")
            pssh, pheights, mpd_text, prot = nz_prot_pssh(
                prot, url,
                (lambda: nz_resolve(site, url, self.log))
                if site in ("tvnz.co.nz", "threenow.co.nz") else None,
                log=self.log, stop=lambda: self.stop_flag)
            protected_src = seven_renditions(prot["source"].get("src"), url)
            if pheights:
                heights = pheights
            if not pssh:
                if not mpd_text:
                    self.log("The stream's manifest didn't come through the NZ connection "
                             "- try the download again.")
                    return "Failed", 0, "the manifest didn't come through"
                self.log("The protected stream carries no DRM init data (PSSH) - can't ask for a licence.")
                return "Failed", 0, "DRM-protected, no PSSH"
            licence = prot["source"]["key_systems"]["com.widevine.alpha"]["license_url"]

        if heights:
            self.log("Picture sizes on offer: %s" % ", ".join("%dp" % h for h in heights))
        cap = None if o["quality"] == "Best" else int(o["quality"].rstrip("p"))
        swaps = swap_candidates(info, r) if cap is None or cap >= 1080 else []
        seven = None if prot else (seven_stream_state(info) if host_matches(url_host(url), "7plus.com.au") else None)
        best = min(heights[0], cap) if heights and cap else (heights[0] if heights else 0)
        self.log("About to download: %s | %s | %s%s%s" % (
            title, r["name"], "%dp" % best if best else "quality not listed",
            " (trying 1080p first)" if swaps else "",
            {"signed": " | 7plus signed-in stream \u2713", "anonymous": " | 7plus ANONYMOUS stream (max 504p)"}.get(seven, "")))
        self._journal_note(item, picked=("%dp" % best) if best else "")
        low = self._below_minimum(item, title, r["name"], best, swaps, seven)
        if low:
            return "Failed", 0, low
        tries = []
        if cap is None or cap >= 1080:
            tries += [("higher-quality stream", u) for u in swap_candidates(info, r)]
        if tries:
            tries.append(("standard stream", manifest))
        tries.append(("page", url))
        nm = tool_path("N_m3u8DL-RE") if r.get("nm3u8") else None
        if r.get("nm3u8") and not nm:
            self.log("Tip: %s downloads best with N_m3u8DL-RE (Tools > Get N_m3u8DL-RE). "
                     "Using yt-dlp for now." % r["name"])
        if protected_src:
            # the browser-DRM route below doesn't need N_m3u8DL-RE - it only comes
            # in as the fallback when that route can't run
            tries.insert(0, ("protected stream", protected_src))
        elif nm and manifest:
            tries.insert(0, ("N_m3u8DL-RE", manifest))
        media = []
        fallback_small = None
        retried = {}
        n = 0
        while n < len(tries):
            label, src = tries[n]
            n += 1
            if self.stop_flag:
                return "Stopped", 0
            self._clear_work_video(work)
            self.log("Downloading with N_m3u8DL-RE ..." if label == "N_m3u8DL-RE" else "Downloading the %s ..." % label)
            status("Downloading", pct="")
            if label == "N_m3u8DL-RE" or label == "protected stream":
                code = None
                if label == "protected stream":
                    keys = widevine_keys_cached(pssh)
                    if keys:
                        # banked from an earlier licence grant: skip the browser route
                        # (which re-signs every storm cycle and can't resume) and go
                        # straight to the resumable downloader.
                        self.log("Widevine keys banked from an earlier licence - going "
                                 "straight to the resumable downloader.")
                        keys_file = os.path.join(work, "widevine-keys.txt")
                        with open(keys_file, "w", encoding="utf-8") as fh:
                            fh.write(keys)
                        self._journal_note(item, licence="banked keys cache")
                    else:
                        # the per-user route first: the user's own browser Widevine signs
                        # the licence and decrypts every sample itself - no device files
                        # needed. Device files (bin\widevine) stay as the fallback.
                        status("Downloading (browser DRM)", pct="")

                        def prot_log(line):
                            self.log(line)
                            # the protected route's storms (licence 502s, geo-walled
                            # segment 403s, device attempts) used to leave the row
                            # saying nothing - turn its log lines into the same
                            # plain-words phases the downloader reports
                            low = line.lower()
                            if "signs the licence" in low:
                                status("Signing the licence", speed="", eta="")
                            elif "signed the licence" in low:
                                status("Decrypting", speed="", eta="")
                            elif "licence ok" in low:
                                status("Keys granted", speed="", eta="")
                            elif "rough patch" in low:
                                status("Waiting for the licence server", speed="", eta="")
                            elif ("didn't answer" in low or "didn't come through" in low
                                  or "didn't work" in low or "trying the whole" in low):
                                status("Retrying", speed="", eta="")

                        got = hosted_download_retry(
                            (pssh, licence, protected_src, mpd_text, url, work, best,
                             prot_log, status, lambda: self.stop_flag),
                            kw={"extra_headers": prot.get("licence_headers"),
                                "threads": frag_threads(o),
                                "prefer_ad": bool(o.get("audiodesc")),
                                "all_audio": bool(o.get("allaudio"))},
                            log=self.log, stop=lambda: self.stop_flag,
                            clear=lambda: self._clear_work_video(work),
                            weather=o.get("weatherretry", True), status=status)
                        if got:
                            self._journal_note(item, route="browser CDM", licence="browser CDM")
                            code = 0
                        else:
                            status("Getting keys", pct="")
                            keys = widevine_keys_patient(pssh, licence, prot_log, url,
                                                         prot.get("licence_headers"),
                                                         stop=lambda: self.stop_flag)
                            if keys:
                                self._journal_note(item, licence="Widevine licence (device)")
                                keys_file = os.path.join(work, "widevine-keys.txt")
                                with open(keys_file, "w", encoding="utf-8") as fh:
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
                        args = nm_protected_args(nm, src, work, o, keys_file=keys_file,
                                                 proxy=proxy_for(src), heights=heights,
                                                 cap=cap, ff=tool_path("ffmpeg"))
                        last = [0.0]
                        smooth = SmoothProgress()

                        def on_pct(v):
                            if abs(v - last[0]) >= 0.5 or v >= 100:
                                last[0] = v
                                status("Downloading", pct="%.1f%%" % v)

                        def on_tracks(tracks):
                            row = nm_row_text(tracks)
                            if row:
                                speed, eta = smooth.feed(
                                    row[2], row[3], re.sub(r"\s+\d+/\d+$", "", row[0]))
                                status(row[0], pct="%.1f%%" % row[1],
                                       speed=speed, eta=eta)

                        def nm_log(line):
                            self.log(line)
                            tag = nm_phase(line)
                            if tag:
                                status(tag, speed="", eta="")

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
                                    status("Waiting for the CDN", speed="", eta="")
                                    for _ in range(30):
                                        if self.stop_flag:
                                            break
                                        time.sleep(1.0)
                                    if o.get("weatherretry", True) and len(args) > 1:
                                        # the 403 wave that spent the tool's own retries is
                                        # usually still standing - ask it to settle first
                                        wait_site_calm("", args[1],
                                                       status=lambda t: status(t, speed="", eta=""),
                                                       stop=lambda: self.stop_flag, log=self.log,
                                                       cap=WEATHER_SPIN_CAP)
                                        if self.stop_flag:
                                            code = 1
                                            break
                                code = run_nm3u8_captured(args, nm_log, on_pct, self._set_proc,
                                                          on_tracks)
                                if code != 0:
                                    self.log("The downloader stopped (exit code %s)." % code)
                                done = any(f.startswith("video") and f.lower().endswith(MEDIA_EXTS)
                                           and not f.endswith(".small")
                                           for f in os.listdir(work))
                                if code == 0 and done:
                                    break
                        else:
                            self._journal_note(item, route="N_m3u8DL-RE")
                            code = run_nm3u8(args, nm_log, on_pct, self._set_proc, on_tracks)
            else:
                self._journal_note(item, route="yt-dlp")
                args = [exe, "--newline", "--no-colors", "--encoding", "utf-8", "--ignore-config",
                        "--progress-template", PROG_TEMPLATE, "--windows-filenames",
                        "-N", o.get("frags") if o.get("frags") in FRAGMENTS else "4",
                        "-f", "bv*+ba/b", "--merge-output-format", "mkv", "--no-playlist",
                        "-P", work, "-o", "video.%(ext)s"]
                sort = (["res:%d" % cap] if cap else []) + (["vcodec:h264", "acodec:aac"] if o["compat"] else [])
                if sort:
                    args += ["-S", ",".join(sort)]
                if have_ff:
                    args += ["--ffmpeg-location", BIN_DIR]
                if o.get("rate", "").strip():
                    args += ["-r", o["rate"].strip()]
                args += aria2_args(o) + tls_args() + plugin_args(exe) + extra + (auth if label == "page" else [])
                p = proxy_for(src)
                if p:
                    args += ["--proxy", p]
                args += ["--", src]
                code, _ = self._run_ytdlp(args, iid, o, title)
            if self.stop_flag:
                return "Stopped", 0
            media = sorted((os.path.join(work, f) for f in os.listdir(work)
                            if f.startswith("video") and f.lower().endswith(MEDIA_EXTS)
                            and not f.endswith(".small")),
                           key=os.path.getsize, reverse=True)
            if code == 0 and not media:
                self.log("The downloader reported success (exit code 0) but left no finished "
                         "file in the work dir - treating the attempt as a failure.")
            if code == 0 and media:
                got = video_height(media[0])
                want = min(heights[0], cap) if heights and cap else (heights[0] if heights else 0)
                if got:
                    self.log("Got %dp%s" % (got, " (best on offer: %dp)" % heights[0] if heights and heights[0] != got else ""))
                if label == "N_m3u8DL-RE" and got and want and got < want and len(tries) > 1:
                    self.log("N_m3u8DL-RE picked a smaller picture than the site offers - trying yt-dlp instead.")
                    keep = media[0] + ".small"
                    os.replace(media[0], keep)
                    media = []
                    fallback_small = keep
                    continue
                break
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
                    media = []
                    continue
            self.log("%s didn't work%s" % ("N_m3u8DL-RE" if label == "N_m3u8DL-RE" else "The " + label,
                                            " - trying the next option." if src != url else "."))
            media = []
        if not media and fallback_small and os.path.exists(fallback_small):
            self.log("The other options didn't work - keeping N_m3u8DL-RE's download.")
            os.replace(fallback_small, fallback_small[:-6])
            media = [fallback_small[:-6]]
        if not media and prot and pssh and mpd_text:
            # third bite of the cherry: the slice crawler, run only when every
            # downloader route above has lost - it needs the keys those routes
            # banked, decrypts with them, and hands the finished file to the
            # same mux tail every route shares. The manifest address must be the
            # one the protected flow itself read (a DRM episode's yt-dlp formats
            # carry no manifest_url, and the crawler's parser refuses to guess
            # where the segments hang without one).
            got = _slice_crawl(protected_src or manifest, mpd_text, url, work, best=best, log=self.log,
                               status=status, should_stop=lambda: self.stop_flag,
                               prefer_ad=bool(o.get("audiodesc")))
            if got:
                self._journal_note(item, route="slice crawler")
                media = got
        if not media:
            return "Failed", 1

        # 4. Subtitles, fetched separately like the pack did.
        if o["subs"]:
            status("Getting subs", pct="")
            # From the episode page first; 7plus (and sometimes others) keep captions inside the
            # stream instead, which is where the Rip Pack fetched them from.
            fetched = None
            if prot and prot.get("text_tracks") and tool_path("ffmpeg"):
                fetched = fetch_text_tracks(prot["text_tracks"], work, tool_path("ffmpeg"),
                                            self.log, url)
                if fetched:
                    self.log("Fetched %d caption track(s) from the playback data." % len(fetched))
            if not fetched:
                for src in [url] + ([manifest] if manifest else []):
                    run_capture([exe, "--ignore-config", "--no-colors", "--encoding", "utf-8", "--skip-download"]
                                + tls_args() + plugin_args(exe) + [
                                 "--write-subs", "--sub-langs", "all,-live_chat", "--convert-subs", "srt",
                                 "--no-playlist", "-P", work, "-o", "subs.%(ext)s"]
                                + (["--ffmpeg-location", BIN_DIR] if have_ff else [])
                                + (auth if src == url else []) + extra + ["--", src],
                                self.log, self._set_proc)
                    if self.stop_flag:
                        return "Stopped", 0
                    if any(f.startswith("subs.") and f.lower().endswith(".srt") for f in os.listdir(work)):
                        break
                    if src == url and manifest:
                        self.log("No subtitles on the page - checking the stream itself ...")
                if not any(f.startswith("subs.") and f.lower().endswith(".srt")
                           for f in os.listdir(work)) and prot and mpd_text \
                        and protected_src and media \
                        and not any(x.get("codec_type") == "subtitle"
                                    for x in probe_media(media[0]).get("streams", [])):
                    # TVNZ+ keeps its captions on the manifest's own wvtt text track,
                    # which the playback data doesn't mention - pull them from there.
                    # The manifest's address is the protected route's own src, the one
                    # mpd_text was read from; the recipe's manifest_of is often None
                    # on these sites.
                    got = fetch_dash_subs(protected_src, mpd_text, work, self.log, url,
                                          stop=lambda: self.stop_flag)
                    if got:
                        self.log("Pulled %d caption track(s) from the DASH manifest." % len(got))
        if o["subs"]:
            convert_subs_subtitleedit(work, self.log)
        subs = pick_subs([os.path.join(work, f) for f in os.listdir(work)]) if o["subs"] else []
        if o["subs"] and not subs:
            item.setdefault("sub_warn", []).append("no subtitle tracks found")
            self.log("Subtitle check: %s gave no subtitle tracks at all." % r["name"])
        if subs and media:
            dur = media_duration(media[0])
            for sf in subs:
                if sub_info(sf)[1] or not sf.lower().endswith(".srt"):
                    continue  # forced subtitles are meant to be sparse
                for problem in subtitle_problems(sf, dur):
                    item.setdefault("sub_warn", []).append(problem)
                    self.log("Subtitle check (%s): %s - the site's file may be incomplete." % (os.path.basename(sf), problem))

        # 5. Mux into the final file.
        ffmpeg = tool_path("ffmpeg")
        if not ffmpeg:
            self.log("ffmpeg is needed to finish %s downloads (Tools > Get ffmpeg)." % r["name"])
            return "Failed", 1
        status("Muxing", pct="")
        meta = {}
        if o["meta"]:
            meta = {"title": info.get("episode") or info.get("title"), "show": info.get("series"),
                    "season_number": info.get("season_number"), "episode_sort": info.get("episode_number"),
                    "description": (info.get("description") or "")[:500]}
        os.makedirs(os.path.dirname(final) or ".", exist_ok=True)
        tracks = media[:1] + [m for m in media[1:] if m.lower().endswith(AUDIO_EXTS)]
        mkvmerge = tool_path("mkvmerge") if o.get("use_mkvmerge", True) and final.lower().endswith(".mkv") else None
        new_final = final
        if item.get("site_compare"):
            # the old copy must not be touched before the verdict: the new one is muxed
            # inside the work dir and only moves out once the compare has had its say
            new_final = os.path.join(work, os.path.basename(final))
        try:
            if mkvmerge:
                try:
                    mux_mkvmerge(mkvmerge, tracks, subs, new_final, meta)
                    self.log("Muxed with mkvmerge")
                except RuntimeError as e:
                    self.log("%s - using ffmpeg instead" % e)
                    mux_pack(ffmpeg, tracks, subs, new_final, meta)
            else:
                mux_pack(ffmpeg, tracks, subs, new_final, meta)
        except RuntimeError as e:
            self.log(str(e))
            return "Failed", 1
        if item.get("site_compare"):
            verdict = self._site_changed_resolve(iid, item, info, final, new_final, work, r["name"])
            if not isinstance(verdict, str):
                return verdict  # identical or kept mine: nothing more to publish
            final = verdict  # the site's new copy is the one being published
        self.log("Saved %s%s" % (final, " with %d subtitle track(s)" % len(subs) if subs else ""))
        item["files"] = [final]
        item["infos"] = [dict(info, filepath=final, webpage_url=info.get("webpage_url") or url)]
        if o.get("thumbfile") and info.get("thumbnail"):
            if save_thumbnail(info["thumbnail"], os.path.splitext(final)[0] + ".jpg", self.log):
                self.log("Saved the thumbnail")
        shutil.rmtree(work, ignore_errors=True)
        try:
            os.rmdir(os.path.join(o["outdir"], WORK_DIR))
        except OSError:
            pass
        if o["archive"] and aid and not item.get("site_compare"):
            try:
                with open(ARCHIVE_FILE, "a", encoding="utf-8") as f:
                    f.write(aid + "\n")
            except OSError:
                pass
        return "Done", 0

    # ---- UI thread message pump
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
                        self.log("\nQueue stopped." if self.stop_flag else "\nAll done.")
                        _sweep_login_configs()  # nothing of ours should outlive a run
                        st = self.run_stats
                        if not self.stop_flag and self.v["notify"].get() and (st["done"] or st["failed"]):
                            if st["new"]:
                                text = "New episodes: " + ", ".join(st["new"][:4]) + (" ..." if len(st["new"]) > 4 else "")
                            else:
                                text = "%d done%s" % (st["done"], ", %d failed" % st["failed"] if st["failed"] else "")
                            notify(APP_NAME + " - queue finished", text, self.v["sound"].get())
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
        except queue.Empty:
            pass
        self._flush(logs, rows)
        self.root.after(100, self._pump)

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
                                   values=(url, mode, "Queued", "", "", ""))
            new.append((iid, {"url": url, "opts": dict(p["opts"], items=""), "status": "Queued"}))
        order = list(self.items.items())  # keep the worker's order the same as the screen's
        at = next(i for i, (k, _) in enumerate(order) if k == parent) + 1
        self.items = dict(order[:at] + new + order[at:])
        self._summary()

    def _write_log_file(self, logs):
        """Keep a copy of the log on disk (logs/royalripper-YYYY-MM-DD.txt) for problem reports."""
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            path = os.path.join(LOG_DIR, "royalripper-%s.txt" % time.strftime("%Y-%m-%d"))
            with open(path, "a", encoding="utf-8") as f:
                if not getattr(self, "log_started", False):
                    self.log_started = True
                    f.write("\n===== %s v%s started %s =====\n" % (APP_NAME, VERSION, time.strftime("%H:%M:%S")))
                f.write("\n".join(scrub(l) for l in logs) + "\n")
        except OSError:
            pass

    def _flush(self, logs, rows):
        if logs:
            self._write_log_file(logs)
            self.log_box.configure(state="normal")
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

    def on_close(self):
        if (self.running or self.live_procs) and not messagebox.askyesno(
                APP_NAME, "Downloads or recordings are running. Quit anyway?"):
            return
        close_app(self)


def main():
    if "--build" in sys.argv:  # used by build_exe.bat: build without opening the window
        try:
            build_exe(print)
        except Exception as e:
            print("\nBUILD FAILED: %s" % e)
            sys.exit(1)
        return
    if "--update" in sys.argv:  # used by the Update bat
        clean_mac_junk(BASE_DIR, print)
        headless_update(full="--full" in sys.argv)
        return
    if "--version" in sys.argv:  # build self-check; windowed exes have no stdout
        i = sys.argv.index("--version")
        target = (sys.argv[i + 1] if len(sys.argv) > i + 1
                  and not sys.argv[i + 1].startswith("-") else None)
        if target:
            try:
                with open(target, "w") as f:
                    f.write(VERSION)
            except OSError:
                pass
            return
        print(VERSION)
        return
    if tk is None:
        sys.exit("Tkinter is missing, so the window can't open. " + TK_HINT)
    os.makedirs(BIN_DIR, exist_ok=True)
    try:
        migrate_old_install(lambda t: None)
    except Exception:
        pass
    try:
        clean_mac_junk(BASE_DIR)
    except Exception:
        pass
    remove_retired_tools()
    clean_cdm_temp()
    if IS_WIN:
        try:  # crisp text on high-DPI screens: per-monitor v2, with fallbacks for older Windows
            import ctypes
            try:
                ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            except Exception:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                try:  # last resort (Vista/7): at least system-DPI aware, so text isn't stretched
                    ctypes.windll.user32.SetProcessDPIAware()
                except Exception:
                    pass
    root = tk.Tk()
    App(root)
    root.mainloop()
    hard_exit()  # on_close already hard-exits; this covers any other mainloop exit


if __name__ == "__main__":
    main()
