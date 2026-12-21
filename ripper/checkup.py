"""Royal Ripper's checkup: the mechanic's report (app_checkup, read-only),
the problem report zip, the GitHub new-issue link and the one-shot diagnose
helpers."""
import glob
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import zipfile
import urllib.parse

import ripper.update
from ripper.paths import (APP_NAME, BASE_DIR, IS_WIN, LOG_DIR, NO_WINDOW,
                          SETTINGS_FILE, SIGNIN_HINT, VERSION, load_settings,
                          subs_explainer)
from ripper.logs import scrub
from ripper.tools import (TOOL_UPDATE_FILE, engine_for, load_engines,
                          open_path, popen, tool_path, tool_version)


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
    s = load_settings() or {}
    pref = s.get("signin_browser") or None
    cookie_browser = s.get("cookies") or "None"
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
            elif cookie_browser == browser:
                label = BROWSER_LABEL.get(browser, browser)
                if browser == "firefox":
                    copy = firefox_cookie_copy(_url)  # the same copy a stuck download retries with
                    if copy:
                        shutil.rmtree(copy, ignore_errors=True)  # the copy's temp path never shows anywhere
                    else:
                        words += ", but the cookies couldn't be copied just now. " + SIGNIN_HINT
                else:
                    words += " - if a download says it couldn't read %s's cookies: %s" % (label, SIGNIN_HINT)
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
        with open(probe, "w", encoding="utf-8") as f:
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


def checkup_subtitles():
    """What the subtitle options will produce, in the same plain words the caption
    under the checkboxes shows."""
    s = load_settings() or {}
    return "OK", subs_explainer(s.get("subs", True), s.get("sidesubs", False))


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
        ("Subtitles", checkup_subtitles),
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
        return ("Note: SBS On Demand needs a signed-in account. " + SIGNIN_HINT +
                " Then pick that browser under 'Browser cookies', or use Tools > Site login. "
                "After one successful run the session is remembered on this PC.")
    if "tvnz.co.nz" in url.lower() and tvnz_signin_state() != "ready":
        return ("Note: TVNZ+ needs a one-time sign-in with the code TVNZ emails you: use 'Sign in to "
                "a site' > TVNZ+. " + SIGNIN_HINT + " It also needs your own NZ connection "
                "(Tools > 'Per-site proxies ...').")
    return None

from ripper.sites import (BROWSER_LABEL, SIGNIN_SITES, firefox_cookie_copy, login_args,
                          saved_login_usable, signin_state)
from ripper.nz import (nz_connection_test, tvnz_signin_expires_text,
                       tvnz_signin_state)
from ripper.jobs import STATUS_TARGETS, disk_free_gb, site_status
from ripper.net import tls_args
from ripper.library import stamp_age
from ripper.plugins import installed_plugins, plugin_args

check_app_update, APP_REPO_URL = ripper.update.check_app_update, ripper.update.APP_REPO_URL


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
    # 'extra' is free-form yt-dlp arguments and can hold account details - never report it
    info += ["", "Settings:"] + ["  %s = %s" % (k, scrub(str(v)))
                                 for k, v in sorted(settings.items()) if k != "extra"]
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
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)], creationflags=NO_WINDOW)
            return True
        except OSError:
            pass
    return open_path(os.path.dirname(path) if os.path.isfile(path) else path)


# ------------------------------------------------------------ .nfo files and thumbnails
