"""The helper tools: finding and opening them, the site engines, checksums and
safe zip extraction, every installer (yt-dlp, ffmpeg, aria2c, Streamlink,
N_m3u8DL-RE, mkvmerge, SubtitleEdit, 7zr), the weekly tool updater, the
antivirus/Mac-junk cleanups and the build-your-own-exe machinery."""
import glob
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import webbrowser
import zipfile

import ripper
import ripper.paths
from ripper.paths import (APP_ID, ARIA2_WIN_FALLBACK, BASE_DIR, BIN_DIR, ENGINE_DIR,
                          ENGINES_FILE, ENGINE_HINTS, EXE, FFMPEG_SOURCES, GITHUB_API,
                          IS_MAC, IS_WIN, NM3U8_ASSET, NO_WINDOW, OS_NAME, STREAMLINK_DIR,
                          SYSTEM_INSTALL, VERSION, _load_json, write_atomic, ytdlp_url)
from ripper.logs import scrub
from ripper.net import fetch, fetch_text, host_matches, url_host

def tool_path(name):
    """Prefer the copy in bin/, fall back to the system PATH (brew/apt installs). None if missing."""
    local = os.path.join(BIN_DIR, name + EXE)
    if name == "SubtitleEdit":  # bin\SubEdit, the same place TasRip kept it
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
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=NO_WINDOW)
        return True
    except OSError:
        return False


_POWERCFG_AVAIL = "the following sleep states are available on this system:"
_POWERCFG_NOT_AVAIL = "the following sleep states are not available on this system:"
UNCERTAIN_SLEEP_LABEL = "Sleep (or hibernate, if this PC uses it)"


def hibernation_available():
    """True when `powercfg /a` confidently lists Hibernate among the sleep states
    available on this PC, False when it confidently lists it as not available, None
    when the output can't be read confidently (non-English, unexpected, an error,
    a timeout, not Windows). SetSuspendState's sleep command hibernates when
    hibernation is on, so the 'when the queue is done' choice is labelled to say
    what will really happen - and says so honestly when that can't be told (1.4.1
    task 12 and its follow-up)."""
    if not IS_WIN:
        return None
    try:
        r = subprocess.run(["powercfg", "/a"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=15, creationflags=NO_WINDOW)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    lines = [l.strip() for l in (r.stdout or "").splitlines()]
    heads = {}
    for n, line in enumerate(lines):
        low = line.lower()
        if low == _POWERCFG_AVAIL:
            heads.setdefault("avail", n)
        elif low == _POWERCFG_NOT_AVAIL:
            heads.setdefault("not", n)
    if "avail" not in heads or "not" not in heads:
        return None  # not the English output we know how to read: don't guess
    a, n = sorted((heads["avail"], heads["not"]))
    has = lambda part: any(l.lower() == "hibernate" for l in part)
    if has(lines[a + 1:n]):
        return True
    if has(lines[n + 1:]):
        return False
    return None


def sleep_label():
    """What the 'Sleep' choice will really do on this PC: 'Hibernate' when Windows
    confidently says it can hibernate (what SetSuspendState does then), 'Sleep' when
    it confidently says it can't, or the honest uncertain label when powercfg /a
    couldn't be read confidently."""
    state = hibernation_available()
    if state is True:
        return "Hibernate"
    if state is False:
        return "Sleep"
    return UNCERTAIN_SLEEP_LABEL


def open_url(url):
    """Open a web address in the default browser.

    Windows' shell "open with" flow only shows a flash of a chooser and opens nothing when
    the default-browser registration is half broken (or is tied to a browser that has since
    been uninstalled), so this reads the registered browser directly and starts it itself,
    like the browser vendors' own updaters do. Falls back to Firefox, then to the shell.
    """
    from ripper.sites import firefox_exe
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
_ENGINES_CACHE: dict = {"key": None, "val": {}}


def load_engines():
    """{site domain: exe file name in bin/engines} - cached by (file, mtime, size);
    the file is tiny but was re-read on every queue item and checkup."""
    try:
        key = (ENGINES_FILE, os.path.getmtime(ENGINES_FILE), os.path.getsize(ENGINES_FILE))
    except OSError:
        key = (ENGINES_FILE, None, None)
    if _ENGINES_CACHE["key"] == key:
        return dict(_ENGINES_CACHE["val"])
    d = _load_json(ENGINES_FILE, None, shape=dict)  # corrupt -> .broken + a plain line
    out = {str(k).lower(): str(v) for k, v in d.items()} if isinstance(d, dict) else {}
    _ENGINES_CACHE["key"] = key
    _ENGINES_CACHE["val"] = out
    return dict(out)


def save_engines(engines):
    write_atomic(ENGINES_FILE, json.dumps(engines, indent=2, sort_keys=True))
    _ENGINES_CACHE["key"] = None  # next load re-reads what was written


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
# ------------------------------------------------------------ TasRip's other tools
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
        try:
            r = subprocess.run([tool_path("7zr"), "x", "-y", "-o" + out, tmp], capture_output=True, text=True,
                               timeout=600, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as e:
            raise RuntimeError("mkvmerge's download couldn't be unpacked: %s" % e)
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
    from ripper.library import stamp_age, write_stamp  # lazy: library imports tools at import time
    if not IS_WIN:
        return
    if not force and stamp_age(EXTRA_RETRY_FILE) < 20 * 3600:
        return
    write_stamp(EXTRA_RETRY_FILE)
    for label, name, fn in EXTRA_TOOLS:
        if not tool_path(name):
            try:
                getattr(ripper.tools, fn)(log)
            except Exception as e:
                log("Couldn't get %s (optional): %s" % (label, e))
SETUP_TOOLS = (("yt-dlp", "yt-dlp", "install_ytdlp"), ("ffmpeg", "ffmpeg", "install_ffmpeg"),
               ("N_m3u8DL-RE", "N_m3u8DL-RE", "install_nm3u8"), ("aria2c", "aria2c", "install_aria2c"),
               ("Streamlink", "streamlink", "install_streamlink"))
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
    from ripper.plugins import gh_json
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
def tool_works(name):
    v = tool_version(name)
    return bool(v) and not v.startswith(("not installed", "error", "couldn't", "Couldn't"))


def update_tool(name, log, busy=lambda: False):
    """Replace one tool with its newest version - the old files are only deleted once the new
    one runs; if anything goes wrong the old ones go back. -> "updated", "same", "skipped" or an error"""
    from ripper.paths import _load_json, _save_json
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
        getattr(ripper.tools, installer)(log)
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
    from ripper.paths import _load_json, _save_json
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
    from ripper.paths import _load_json, _save_json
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
    from ripper.sites import WORK_DIR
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
                if f == ".DS_Store":
                    os.remove(full)
                    n += 1
                elif f.startswith("._"):
                    with open(full, "rb") as fh:
                        if fh.read(4) == APPLEDOUBLE:
                            os.remove(full)
                            n += 1
            except OSError:
                pass
    if n:
        log("Cleaned up %d leftover Mac file(s) (\"._\" / .DS_Store)." % n)
    return n
DEFAULT_ENGINES = {}
# The engines are retired as of 1.2.2 - stock yt-dlp now handles 10 and ABC iView itself
# (the patches the exes carried landed upstream and moved on). bin\engines is still read:
# engines.json maps a site to a custom yt-dlp build you drop in there by hand, and that
# build is used for that site's downloads.
ENGINE_DOWNLOADS = {}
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
    log("yt-dlp installed to bin%s" % (" (nightly build)" if ripper.paths.USE_NIGHTLY else ""))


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
    from ripper.plugins import gh_json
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
    from royalripper import _PYWIDEVINE_PINS  # lazy: R1 keeps the pins in the main module
    if sys.version_info < (3, 8):
        raise RuntimeError("Python 3.8 or newer is needed to build")
    py = _build_python(log)
    try:
        check = subprocess.run([py, "-c", "import tkinter; tkinter.Tcl()"], capture_output=True,
                               timeout=120, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError("the build Python's Tkinter check didn't finish (%s). %s" % (e, TK_HINT))
    if check.returncode != 0:  # PyInstaller would quietly produce an exe that can't open a window
        raise RuntimeError("the build Python has no working Tkinter, so the app couldn't show its "
                           "window. " + TK_HINT)
    try:
        check = subprocess.run([py, "-c", "import pywidevine"], capture_output=True,
                               timeout=120, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        log("  Couldn't ask the build Python about pywidevine (%s) - trying to install it." % e)
        check = None
    if check is None or check.returncode != 0:  # the protected route (7plus) needs it bundled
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
                  [os.path.join(BASE_DIR, "royalripper.py")], log)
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
        write_atomic(os.path.join(BIN_DIR, ".exe-version"), VERSION)
    except OSError:
        pass
    log("Built %s. It runs without Python - keep it in this folder next to bin." % out)
    return out


def kill_tree(proc):
    """Stop yt-dlp and any ffmpeg/aria2c child it spawned."""
    if proc.poll() is not None:
        return
    if IS_WIN:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=30, creationflags=NO_WINDOW)
        except Exception:
            pass  # the kill is best effort - Stop/Pause must never go down with it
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
