"""The download job engine: building the yt-dlp/N_m3u8DL-RE command lines, the
runners and their progress, the steady-speed limiter, the phase words, the
re-encoding, mkvmerge muxing and SubtitleEdit conversion, the remembered queue,
the subtitle check, the daytime speed limit, the weather-aware retries, the
download receipts, the site status, decode-verify and the site-changed
detector, the slice crawler, DASH subtitles, live recording, and the
disk-space guard and notifications, and the save-folder volume guard."""
import ctypes
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

import ripper.nz
from ripper.library import probe_media
from ripper.paths import (ARCHIVE_FILE, BASE_DIR, BIN_DIR, ENC_CODECS,
                          ENC_QUALITY, ENC_SPEED, EXE, LANG2,
                          PROG_TAG,
                          FRAGMENTS, IS_WIN,
                          LANG3, LANG_NAMES, MEDIA_EXTS, NO_WINDOW, PROG_TEMPLATE,
                          QUEUE_FILE, TEMPLATES, WEATHER_CAP, WEATHER_STEADY)
from ripper.net import host_matches, open_site, proxy_for, tls_args, url_host
from ripper.tools import kill_tree, popen, tool_path
from ripper.sites import BROWSER_UA, login_args
from ripper.nz import (
    THREENOW_API, TVNZ_CDN, TVNZ_EV, nz_connection_test,
)

# ----------------------------------------------------------------- core logic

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


AUDIO_WORK = ".tasrip-audio-tmp"  # kept from the TasRip days so unfinished downloads still resume
# What each finished download reports back (its final path, and the details the folder layout needs).
SAVED_FIELDS = ("%(.{filepath,id,title,series,season_number,episode_number,episode,release_year,"
                "release_date,upload_date,playlist_title,uploader,channel,description,duration,extractor_key,"
                "webpage_url,genres,categories,age_limit,timestamp})j")
PARTIAL_EXTS = (".part", ".ytdl", ".temp", ".frag")


SAVE_FOLDER_GONE_TEXT = ("Your save folder on %s isn't there - plug the drive back in "
                         "or pick another folder")


class SaveFolderGone(Exception):
    """move_finished refused to recreate the save folder: its drive root is gone, or a
    different volume has taken the drive letter the recorded serial belongs to."""


def drive_root(path):
    """The drive a path sits on, as its root ('E:\\'); '/' where there are no drives."""
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    return drive + os.sep if drive else os.sep


def volume_serial(path):
    """The volume serial number of the drive `path` sits on, or None when it can't be
    measured (the drive is gone). It's the number 'dir' shows for the volume - it
    survives the drive letter moving and dies with the stick, so it tells a swapped
    stick from the one the save folder was last used on."""
    try:
        if os.name == "nt":
            serial = ctypes.c_ulong(0)
            if ctypes.windll.kernel32.GetVolumeInformationW(
                    ctypes.c_wchar_p(drive_root(path)), None, 0, ctypes.byref(serial),
                    None, None, None, 0):
                return serial.value
            return None
        return os.stat(path).st_dev  # a POSIX stand-in: the mounted file system's id
    except (OSError, ValueError):
        return None


def save_folder_problem(outdir, serial=None):
    """A plain message when the save folder can't be used as-is - its drive root is
    gone, or (when `serial` was recorded the last time the folder was used) a different
    volume has taken the letter. None when downloads can go ahead: a missing folder on
    a healthy drive is simply recreated."""
    root = drive_root(outdir)
    if not os.path.exists(root):
        return SAVE_FOLDER_GONE_TEXT % root
    if serial is not None and volume_serial(root) not in (None, serial):
        return SAVE_FOLDER_GONE_TEXT % root
    return None


def move_finished(src, dest, log, serial=None):
    """Move completed files from an audio job's working folder into the save folder.

    Partial downloads stay behind so a retry can resume them. Returns the number moved.

    A vanished save folder is recreated only when its drive root still exists and, when
    `serial` was recorded the last time the folder was used, the same volume still has
    the drive letter - otherwise SaveFolderGone is raised, so the queue pauses instead
    of writing onto whatever drive now has that letter.
    """
    if not os.path.isdir(dest):
        problem = save_folder_problem(dest, serial)
        if problem:
            raise SaveFolderGone(problem)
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


def aria2_args(o):
    """Hand stream fragments to aria2c, as the old Rip Pack did.

    Only builds of yt-dlp from 2025 and earlier still do this (e.g. the custom site engines);
    current yt-dlp quietly keeps using its own fragment downloader, so it's always safe to pass.
    """
    path = tool_path("aria2c") if o.get("aria2") else None
    return ["--downloader", "m3u8:" + path, "--downloader", "dash:" + path] if path else []


def auth_args(o, login):
    a = []
    if o.get("cookies", "None") != "None":
        a += ["--cookies-from-browser", o["cookies"]]
    if login and login[0]:
        a += login_args(login[0], login[1])
    return a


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


def quality_cap_note(heights, cap):
    """One plain sentence when the site's best is under what the user asked for, else ''.
    heights is best-first (stream_heights); cap is the requested height, or None for "Best"."""
    if heights and cap and heights[0] < cap:
        return ("The site's best today is %dp - you asked for %dp and the site doesn't offer it; "
                "kept the best available." % (heights[0], cap))
    return ""


# ---- the site's saved sign-in (yt-dlp cache) went stale -------------------------------
# Only these failure lines count as "the saved session went stale". A plain 403 is a
# refusal, not an expired sign-in, and "invalid username/password" is the user's to fix.
AUTH_STALE = re.compile(
    r"http error 401\b|\b401\s*:?\s*unauthori[sz]ed|unauthori[sz]ed\b|"
    r"login required|log ?in required|sign[- ]?in required|must be (?:logged|signed) in|"
    r"needs? (?:to be )?(?:logged|signed) in|sign in to confirm|"
    r"cookies? (?:are|have|is) (?:no longer valid|expired|stale|invalid)", re.I)
AUTH_NOT_STALE = re.compile(r"invalid username/password", re.I)

# yt-dlp keeps a site's cached sign-in under <cache dir>/<extractor folder>/. The folder is
# a fixed table keyed by the app's own site key - never built from the URL host.
SITE_CACHE_DIRS = {"sbs.com.au": "sbs"}


def auth_failure(lines):
    """True when these yt-dlp log lines say the site's saved session/sign-in went stale."""
    text = "\n".join(l for l in (lines or []) if l)
    if AUTH_NOT_STALE.search(text):
        return False
    return bool(AUTH_STALE.search(text))


def cached_session_folder(site):
    """The yt-dlp cache subfolder holding this site's saved sign-in, or None (fixed table)."""
    return SITE_CACHE_DIRS.get(site or "")


def ytdlp_cache_dir():
    """yt-dlp's cache root, resolved the way yt-dlp does: XDG_CACHE_HOME if set, else
    ~/.cache, then the yt-dlp subfolder."""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "yt-dlp")


def clear_stale_session(site, cache_dir=None):
    """Remove the folder yt-dlp keeps this site's cached sign-in in (SITE_CACHE_DIRS only,
    never anything built from the host). -> True when the folder was removed."""
    folder = cached_session_folder(site)
    if not folder:
        return False
    path = os.path.join(cache_dir or ytdlp_cache_dir(), folder)
    if not os.path.isdir(path):
        return False
    try:
        shutil.rmtree(path)
        return True
    except OSError:
        return False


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
    t = re.sub(r"[^\w.-]+", "_", str(text))[:80] or "item"
    # a bare device name (CON, NUL, COM1...) can't be a folder on older Windows 10
    return "_" + t if re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", t) else t


def with_outdir(path, outdir):
    """Bare file names get the output folder prepended. The NZ resolvers return just a
    file name ("Show S01E01 [mac_x].mp4") while yt-dlp's --print filename prints a full
    path - and the worker calls os.makedirs(os.path.dirname(final)), which raises
    [WinError 3] 'The system cannot find the path specified: '' on an empty dirname."""
    return path if os.path.dirname(path) else os.path.join(outdir, path)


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


class RenameStuck(RuntimeError):
    """The finished file couldn't take its final name - another program kept holding it."""


def _replace_when_free(src, dest, waits=(1, 1, 2, 3, 5, 8, 13, 21)):
    """os.replace that waits out the antivirus briefly holding a just-written file open.
    The waits escalate (about a minute in all - a multi-GB file on a slow USB drive can
    be scanned for far longer than the old 8 x 1 s). A read-only destination is cleared -
    the attribute alone blocks the rename with the same Access-denied. When the rename
    still won't go, the file is copied into place instead (reading a held file usually
    still works) and the .mrtmp temp is removed best-effort - one that won't delete
    stays for a later run to tidy. Raises RenameStuck (never OSError) when even the
    copy fails, so callers' RuntimeError handling sees a graceful failure."""
    err = None
    for n in range(len(waits) + 1):
        try:
            os.replace(src, dest)
            return
        except OSError as e:
            err = e
            if os.path.exists(dest):  # a read-only leftover blocks the rename
                try:
                    os.chmod(dest, 0o666)
                except OSError:
                    pass
            if n < len(waits):
                time.sleep(waits[n])
    try:
        shutil.copyfile(src, dest)
    except OSError:
        raise RenameStuck(
            "Couldn't move the finished file into place - another program kept holding "
            "it (often the antivirus scanning a fresh download): %s" % err)
    try:
        os.remove(src)
    except OSError:
        pass  # the .mrtmp stays; a later run tidies it


# One automatic retry is worth it for failures that usually clear themselves: a file the
# antivirus held for a moment, a network hiccup, SBS refusing a stale cookie session.
FILELOCK_TEXT = re.compile(r"being used by another process|winerror 32|permission denied|"
                           r"error opening file|unable to rename|failed to rename|"
                           r"couldn't move the finished file", re.I)
NET_RETRY_TEXT = re.compile(r"timed out|timeout|connection reset|connection refused|"
                            r"unable to download webpage|temporary failure|getaddrinfo failed|"
                            r"http error 5\d\d|remote end closed|no connection could be made|"
                            r"winerror 10054|winerror 10060|network is down|"
                            r"ssl:|eof occurred in violation of protocol|unexpected eof", re.I)
SBS_REGISTERED_TEXT = re.compile(r"only available for registered users", re.I)
CBC_TEXT = re.compile(r"padded to 16 byte boundary", re.I)


def filelock_hit(lines):
    """True if any collected output line reports the transient file-lock error. Catches
    yt-dlp's wording (WinError 32) and N_m3u8DL-RE's .NET wording ("The process cannot
    access the file because it is being used by another process") - a .NET crash line
    never says WinError 32, which is why the protected-stream retry used to miss it."""
    return any(FILELOCK_TEXT.search(l) for l in (lines or []))


def cbc_hit(lines):
    """True if any collected output line reports the truncated-fragment CBC error:
    a CDN connection that dies mid-segment leaves a short encrypted fragment in the
    work dir, and every plain retry then dies again on the AES padding (yt-dlp trusts
    the short file). See tidy_short_fragments."""
    return any(CBC_TEXT.search(l) for l in (lines or []))


def tidy_short_fragments(work, log=lambda t: None):
    """Drop the fragment files a cut-short download left behind, so the next run resumes
    instead of dying on the CBC padding (Martin's recipe, proven by the 1.4.5 R&D probes
    against a local AES-128 HLS fixture). Encrypted fragments are always whole 16-byte
    AES blocks, so any .part-Frag file whose size isn't a multiple of 16 is provably the
    short one. The appended prefix (.part) and yt-dlp's progress index (.ytdl) must stay:
    delete the .ytdl and the prefix gets downloaded again, doubling the start of the
    file. -> how many were dropped."""
    gone = 0
    try:
        names = os.listdir(work)
    except OSError:
        return 0
    for name in names:
        if ".part-Frag" not in name:
            continue
        path = os.path.join(work, name)
        try:
            if os.path.getsize(path) % 16 == 0:
                continue
            os.remove(path)
            gone += 1
        except OSError:
            continue  # held or already gone - the retry will sort it out
    if gone:
        log("A fragment was cut short mid-download - dropped %d half-written piece%s; "
            "the retry resumes where it left off." % (gone, "" if gone == 1 else "s"))
    return gone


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
                               encoding="utf-8", errors="replace", timeout=120, creationflags=NO_WINDOW)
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


def mux_pack(ffmpeg, media, subs, out, meta, on_start=None):
    """Mux like TasRip: video + audio (each track keeping its own language,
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
    code, so, se = run_row_tool(a, on_start=on_start)
    if code != 0 or not os.path.isfile(tmp):
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError("ffmpeg couldn't mux the file: " + (se.strip().splitlines() or ["?"])[-1])
    _replace_when_free(tmp, out)


# ---- the running row's per-thread state (row, item_lines, item_log, cert_failed)
# lives on QueueMixin._tls in the GUI; pump threads started here must carry the
# calling row's state so the row's log lines and the watchdog see their output.
def _row_tls():
    """The GUI's per-row thread-local (QueueMixin._tls) once that module is
    loaded, or None when there is no GUI (a headless run or a jobs-only test)."""
    q = sys.modules.get("ripper.gui.queue")
    return getattr(getattr(q, "QueueMixin", None), "_tls", None) if q else None


def row_state():
    """Snapshot of the calling thread's row state, or None before the GUI loads."""
    tls = _row_tls()
    if tls is None:
        return None
    return {"tls": tls, "row": getattr(tls, "row", None),
            "item_lines": getattr(tls, "item_lines", None),
            "item_log": getattr(tls, "item_log", None),
            "cert_failed": getattr(tls, "cert_failed", False)}


def start_row_pump(target):
    """Start |target| on a daemon thread that carries a copy of the calling row's
    thread-local state (the row's log reads it there), returning (thread, state)
    for join_row_pump."""
    state = row_state()

    def run():
        if state is not None:
            tls = state["tls"]
            tls.row = state["row"]
            tls.item_lines = state["item_lines"]
            tls.item_log = state["item_log"]
            tls.cert_failed = state["cert_failed"]
        try:
            target()
        finally:
            if state is not None:
                state["pump_cert_failed"] = getattr(state["tls"], "cert_failed", False)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, state


def join_row_pump(thread, state, timeout=5):
    """Wait for a row pump thread; a certificate failure it saw comes back to the
    calling row's own thread (the worker loop checks cert_failed there)."""
    thread.join(timeout)
    if state is not None and state.get("pump_cert_failed"):
        state["tls"].cert_failed = True


def run_capture(args, log, set_proc):
    """Run a command; stream its stderr to the log and return (exit code, stdout text)."""
    p = popen(args, stderr=subprocess.PIPE)
    set_proc(p)

    def pump():
        for line in p.stderr:
            line = line.rstrip()
            if line and not line.startswith("[debug]"):
                log(line)
    t, state = start_row_pump(pump)
    out = p.stdout.read()
    code = p.wait()
    join_row_pump(t, state, 5)
    return code, out


def run_row_tool(args, on_start=None):
    """Run one of the row's own tools (a mux or an encode) with its output captured.
    The process is handed to on_start the moment it exists - the queue registers it,
    so Stop, Pause and the hang watchdog can end it - and the tool's TIMING is the
    row watchdog's business (file growth with a long stall limit): a fixed timeout
    here would kill a legitimate long encode or a slow-disk mux.
    -> (returncode, stdout, stderr)."""
    p = popen(args, stderr=subprocess.PIPE)
    if on_start:
        try:
            on_start(p)
        except Exception:
            pass
    out, err = p.communicate()
    return p.returncode, out or "", err or ""


# ------------------------------------------------------------ size before downloading (1.4.1 task 10)
# What a row's chosen format would weigh, asked with --print only (nothing downloads):
# a merged video+audio selection prints the two chosen formats as a JSON list, a single
# format prints its own size, and a format the site won't price prints NA.
SIZE_PRINT = "%(requested_formats,filesize,filesize_approx)j"


def sizes_from_output(text):
    """The bytes yt-dlp's --print reported, summed over every line: a JSON list is a
    merged video+audio selection (each part's filesize / filesize_approx added), a bare
    number is one format's size, NA is a format that didn't say. -> the total, or None
    when nothing knew its size."""
    total, seen = 0, False
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            n = int(line)
        except ValueError:
            n = 0
            if line.startswith("["):
                try:
                    parts = json.loads(line)
                except ValueError:
                    parts = []
                n = sum(f.get("filesize") or f.get("filesize_approx") or 0
                        for f in parts if isinstance(f, dict))
        if n > 0:
            total += n
            seen = True
    return total if seen else None


def size_text(n):
    """A size in plain English: '1.5 GB', '450 MB', '< 1 MB', or '?' when it can't
    be known."""
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "?"
    if n <= 0:
        return "?"
    if n >= 1024 ** 3:
        return "%.1f GB" % (n / 1024 ** 3)
    if n < 1024 ** 2:
        return "< 1 MB"
    return "%.0f MB" % (n / 1024 ** 2)


def probe_size(exe, url, o, log=lambda t: None, set_proc=lambda p: None):
    """What the row's chosen format would weigh, in bytes: yt-dlp looks the link up
    with the row's own options (the same format selection, proxy and sign-in args the
    download would use) and --print only, so nothing is downloaded. -> the bytes, or
    None when it can't be told - the site doesn't say, or the lookup failed (a
    protected title without its sign-in, say)."""
    args = build_args(exe, url, o) + ["--simulate", "--print", SIZE_PRINT]
    code, out = run_capture(args, log, set_proc)
    return sizes_from_output(out)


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
                         start_new_session=True, close_fds=True, creationflags=NO_WINDOW)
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
        for line in re.split(r"[\r\n]+", pending):
            line = line.strip()
            if re.search(r"\b(INFO|WARN|ERROR)\s*:", line) and line != last:
                last = line
                on_text(line)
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
        ("Waiting - save folder missing",
         "The save folder's drive isn't there (the stick may be unplugged), or a "
         "different drive has taken its letter. Plug the drive back in or pick "
         "another folder in Settings, then press Start - nothing has been written "
         "in the meantime."),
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
        for piece in split_nm3u8_log(pending):
            if piece != last:
                last = piece
                on_text(piece)
    finally:
        if p.stdout:
            p.stdout.close()
    return p.wait()
# ------------------------------------------------------------ re-encoding
# Off by default: streams are copied as they are (fastest, no quality loss). The CPU encoders
# work on every PC; the graphics-card ones only where the card and its driver support them,
# which detect_hardware() checks by actually test-encoding.
# (the ENC_* / GPU_VENDORS choice tables themselves live in ripper.paths now)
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
            with open("/proc/cpuinfo", encoding="utf-8") as f:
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
        av1_note = (" It can also do AV1 (smaller still), but older TVs and some players can't play AV1."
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


def mux_mkvmerge(mkvmerge, media, subs, out, meta, on_start=None):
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
        code, so, se = run_row_tool(a, on_start=on_start)
    finally:
        if tag_file and os.path.exists(tag_file):
            os.remove(tag_file)
    if code not in (0, 1) or not os.path.isfile(tmp):  # 1 = finished with warnings
        if os.path.exists(tmp):
            os.remove(tmp)
        err = [l for l in (so + se).splitlines() if l.startswith("Error")] or ["exit %d" % code]
        raise RuntimeError("mkvmerge couldn't mux the file: " + err[-1])
    _replace_when_free(tmp, out)


def convert_subs_subtitleedit(folder, log=lambda t: None):
    """Convert subtitle files ffmpeg/yt-dlp couldn't (DFXP/TTML/odd WebVTT) to SRT with SubtitleEdit,
    the way TasRip did. Only touches subs.* files that have no .srt yet. -> files made"""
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


# ------------------------------------------------------------ 1.0.8: remembered queue
# QUEUE_FILE now lives in ripper.paths (defined once there; imported here so
# ripper.jobs.QUEUE_FILE stays the same name the tests and callers patch).


def queue_text(items):
    """The queue file's exact text (None when there is nothing to keep) - no disk
    I/O, so the Tk thread can build it while the worker threads mutate the rows."""
    keep = []
    for it in items:
        if it.get("live") or it["status"] not in ("Queued", "Working", "Failed", "Stopped", "Paused"):
            continue
        keep.append({"url": it["url"], "opts": it["opts"], "title": it.get("title", ""),
                     "status": "Queued" if it["status"] == "Working" else it["status"],
                     "shown": it.get("shown", ""),
                     "size": it.get("size", ""), "size_bytes": it.get("size_bytes")})
    if not keep:
        return None
    return json.dumps(keep, indent=2, ensure_ascii=False)


def _write_queue_file(text):
    """The queue saver's write fn: the same file rules as save_queue (an empty
    queue removes the file). write_atomic resolves at call time so a re-pointed
    BASE_DIR (tests, embedders) is followed; QUEUE_FILE is this module's own
    name, the one the tests and callers patch."""
    from ripper.paths import write_atomic
    try:
        if text is None:
            if os.path.exists(QUEUE_FILE):
                os.remove(QUEUE_FILE)
        else:
            write_atomic(QUEUE_FILE, text)
    except OSError as e:
        from ripper.saver import note_save_failure
        note_save_failure("the queue", e)


def save_queue(items):
    text = queue_text(items)
    _write_queue_file(text)


def save_queue_async(items, final=False):
    """The running app's save: build the text on the calling thread (the rows are
    only mutated there) and hand the write to the saver thread - the Tk thread
    never waits on the disk. final=True also cuts the saver's pacing window, for
    the moment the queue finishes."""
    _queue_saver().submit(queue_text(items), final=final)


def flush_queue(timeout=15.0):
    """Drain a pending background queue save now - the export path reads the file
    straight afterwards, and a sync save that follows must not be overwritten by
    an older in-flight background write."""
    _queue_saver().flush(timeout)


_QUEUE_SAVER = None


def _queue_saver():
    """The running app's queue saver; a closed one (close_app's close_all) is
    replaced on the next ask."""
    global _QUEUE_SAVER
    if _QUEUE_SAVER is None or _QUEUE_SAVER.is_closed():
        from ripper.saver import SAVE_INTERVAL, Saver
        _QUEUE_SAVER = Saver(_write_queue_file, interval=SAVE_INTERVAL, name="queue-saves")
    return _QUEUE_SAVER


def load_queue():
    from ripper.paths import _load_json
    d = _load_json(QUEUE_FILE, [], shape=list)  # corrupt -> .broken + a plain line
    return [x for x in d if isinstance(x, dict) and x.get("url") and isinstance(x.get("opts"), dict)] \
        if isinstance(d, list) else []
# ------------------------------------------------------------ 1.0.8: subtitle check
_SRT_TIME = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{1,3})\s*-->\s*(\d+):(\d\d):(\d\d)[,.](\d{1,3})")


def srt_cues(path):
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            text = f.read()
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
# ------------------------------------------------------------ 1.0.8: daytime speed limit
def scheduled_rate(o, now=None):
    """The speed limit to use right now: the daytime limit inside its hours, else the normal one."""
    if not o.get("sched_on"):
        return o.get("rate", "")
    lt = time.localtime(now) if now is not None else time.localtime()
    cur = lt.tm_hour * 60 + lt.tm_min

    def mins(t):
        m = re.match(r"^\s*(\d{1,2})[:.](\d{2})\s*$", str(t))
        return int(m.group(1)) * 60 + int(m.group(2)) if m else None
    a, b = mins(o.get("sched_from")), mins(o.get("sched_to"))
    if a is None or b is None or a == b:
        return o.get("rate", "")
    inside = a <= cur < b if a < b else (cur >= a or cur < b)
    return o.get("sched_rate", "") if inside else o.get("rate", "")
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
        if not ripper.nz._NZ_PROXY[0]:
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
    if not ripper.nz._NZ_PROXY[0]:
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
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-i", ts, "-map", "0",
                            "-c", "copy", out], capture_output=True, text=True, timeout=1800,
                           creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        r = None  # a hung tidy must not kill the recording - the .ts is kept below
    if r and r.returncode == 0 and os.path.isfile(out):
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
        if win.winfo_viewable():  # only a shown window needs the layout flush:
            win.update_idletasks()  # at startup it forced the whole widget
            # tree's geometry pass synchronously - ~270 ms of the cold start
            # - and the title bar takes the attribute at its first paint anyway
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        val = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)) == 0:
                break
    except Exception:
        pass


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

from ripper.paths import split_extra
from ripper.plugins import plugin_args


# ---- sidecar naming and yt-dlp progress parsing (from royalripper.py)


def srt_sidecar_target(path, lang):
    """Where a subtitle track's .srt sidecar lives: "Show [id].en.srt" next to the file.
    An unknown/unspecified language gets the plain name - players pick "Show.srt" up too."""
    stem = os.path.splitext(path)[0]
    lang = (lang or "").strip().lower()
    if lang in ("", "und"):
        return stem + ".srt"
    return "%s.%s.srt" % (stem, LANG2.get(lang, lang))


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
            msg = "Couldn't write %s%s" % (os.path.basename(target),
                                           ": " + detail[-1] if detail else " - ffmpeg wrote nothing")
            if os.path.isfile(target):
                # ffmpeg can leave the 0-byte target behind; an empty .srt on disk looks
                # like a real subtitle to the user (BanjoJ, 1.4.2) - don't leave it.
                try:
                    os.remove(target)
                    msg += "; removed the empty file"
                except OSError:
                    pass
            log(msg)
    return written
