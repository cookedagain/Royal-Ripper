"""Royal Ripper's library: the already-downloaded archive, the download history
and watch list, the .nfo files and thumbnails, the scene-style release names,
the expiry dates, the show/season folder layout and the episode lister for the
picker. Media facts come from ffprobe (probe_media)."""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request

from ripper.paths import (APP_ID, APP_NAME, ARCHIVE_FILE, AUDIO_EXTS, HISTORY_FILE,
                          LANG3, LANG_NAMES, NO_WINDOW, VERSION, WATCH_FILE,
                          _load_json, nice_name, read_saved_text, split_extra, write_atomic)
from ripper.net import canonical_site, host_matches, open_site, tls_args, url_host
from ripper.tools import tool_path
from ripper.sites import (BROWSER_UA, IVIEW_LIST, IVIEW_SHOW, NINENOW_SHOW,
                          SEVENPLUS_SHOW, SBS_SHOW, find_feed, is_audio_page,
                          iview_show_episodes, iview_shows, ninenow_episodes,
                          sbs_episodes, sbs_leaving, sevenplus_episodes, ten_season_episodes,
                          ten_show_seasons, ten_show_slug)
from ripper.nz import THREENOW_SHOW, TVNZ_SHOW, _pretty_day, threenow_show_episodes, tvnz_show_episodes
from ripper.plugins import plugin_args

def archive_id(info):
    ek, vid = info.get("extractor_key") or info.get("extractor"), info.get("id")
    return ("%s %s" % (ek.lower(), vid)) if ek and vid else None


_ARCHIVE_CACHE = {"key": None, "ids": set()}


def archive_set():
    """The archive file's ids in one read (the leaving-soon view checks a batch at a
    time). Cached until the file's size/mtime changes - a year-sized archive is not
    re-read for every checklist row or every queued item."""
    try:
        st = os.stat(ARCHIVE_FILE)
        key = (ARCHIVE_FILE, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (ARCHIVE_FILE, None, None)
    if _ARCHIVE_CACHE["key"] == key:
        return set(_ARCHIVE_CACHE["ids"])
    ids = set()
    try:
        with open(ARCHIVE_FILE, encoding="utf-8", errors="replace") as f:
            ids = {l.strip() for l in f}
    except OSError:
        pass
    _ARCHIVE_CACHE["key"] = key
    _ARCHIVE_CACHE["ids"] = ids
    return set(ids)


def in_archive(aid):
    return aid in archive_set()
SOURCE_TAGS = {"abc.net.au": ("ABC iView", "iVIEW"), "10.com.au": ("10", "TEN"), "sbs.com.au": ("SBS On Demand", "SBS"),
               "7plus.com.au": ("7plus", "7PLUS"), "9now.com.au": ("9Now", "9NOW"), "tubitv.com": ("Tubi", "TUBI"),
               "youtube.com": ("YouTube", "YT"), "youtu.be": ("YouTube", "YT")}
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


def write_nfo(path, info, style, log=lambda t: None):
    """Write <file>.nfo next to a finished download. style: one of NFO_STYLES."""
    if style == "Off" or not os.path.isfile(path):
        return None
    audio = path.lower().endswith(AUDIO_EXTS + (".flac", ".wav"))
    probe = probe_media(path)
    text = scene_nfo(path, info, probe, audio)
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
                           capture_output=True, timeout=120, creationflags=NO_WINDOW)
            if not os.path.isfile(dest):
                raise RuntimeError("couldn't convert it to JPEG")
        return dest
    except Exception as e:
        log("Couldn't save the thumbnail: %s" % e)
        return None
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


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


def days_setting(v, default=7):
    """The 'within N days' number a saved setting holds (a string, like the other
    number settings) - the default when it's blank, junk or negative."""
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return default
    return n if n >= 0 else default


def expiring_soon(history, days, now=None):
    """History entries the site drops within the next |days| days, soonest first.
    Only entries carrying a leaving date (taken from the site's own details at
    download time) can be listed - older entries never recorded one."""
    now = time.time() if now is None else now
    days = days_setting(days)
    if days <= 0:
        return []
    end = now + days * 86400
    out = [e for e in history if isinstance(e, dict) and isinstance(e.get("expires"), (int, float))
           and not isinstance(e["expires"], bool) and now <= e["expires"] <= end]
    out.sort(key=lambda e: e["expires"])
    return out


def leave_badge(count):
    """The watch row's leaving-soon note: '' or ' - 2 leave soon'."""
    if count <= 0:
        return ""
    return " - %d %s soon" % (count, "leaves" if count == 1 else "leave")


WATCH_DAILY_GAP = 20 * 3600  # the daily watch check is due once this long has passed since the last one


def watch_next_text(w, daily, age):
    """The Watch list's Next check column (1.4.1 task 11): when the show will next be
    looked at by itself. A waited-for premiere's air day wins (the check runs once it
    has aired); otherwise the daily check's next due time - |age| is the seconds since
    the last check, inf when it never ran - or that only the buttons check it."""
    ea = w.get("expect_air") or {}
    if ea.get("date"):
        return "When it airs, %s" % _pretty_day(ea["date"])
    if not daily:
        return "Only when I check"
    if not isinstance(age, (int, float)) or age == float("inf"):
        return "On the next start"
    left = WATCH_DAILY_GAP - age
    if left <= 0:
        return "Due now"
    return "In about %d h" % max(1, int(round(left / 3600.0)))


def _archive_suffixes(lines):
    """Every suffix of an archive line that follows a space - the O(1) lookup table
    for "does any line end with ' ' + id" without scanning every line per episode."""
    ends = set()
    for line in lines:
        start = 0
        while True:
            i = line.find(" ", start)
            if i < 0:
                break
            ends.add(line[i + 1:])
            start = i + 1
    return ends


def leave_text(exp, now=None):
    """The leaving-soon list's last column: 'Fri 26 Dec - in 3 days' (whole days left,
    today and tomorrow by name)."""
    import datetime
    now = time.time() if now is None else now
    day = time.strftime("%a %d %b", time.localtime(exp))
    left = (datetime.date.fromtimestamp(exp) - datetime.date.fromtimestamp(now)).days
    if left < 0:
        return "%s - gone" % day
    if left == 0:
        return "%s - today" % day
    if left == 1:
        return "%s - tomorrow" % day
    return "%s - in %d days" % (day, left)


def leaving_day(exp):
    """The short day an episode leaves the site: 'Fri 26 Dec'."""
    return time.strftime("%a %d %b", time.localtime(exp))


def leaves_cell(entry):
    """The Pick episodes dialog's Leaves cell (1.4.1 task 12): 'Fri 26 Dec' when the
    service gave the episode a leaving date, else ''."""
    exp = (entry or {}).get("expires")
    if isinstance(exp, (int, float)) and not isinstance(exp, bool):
        return leaving_day(exp)
    return ""


def _leaving_of(text):
    """An episode's leaving date (epoch seconds) from the site's own date text -
    None when there is none, it won't parse, or the day has passed already."""
    if not text:
        return None
    exp = expiry_of({"expiry_date": text})
    return exp if exp and exp > time.time() else None


def leaving_note(exp, days, now=None):
    """A failed download's warning tail when the site drops it inside the setting's
    window: ' (leaves Fri 26 Dec)' - '' when there's time, no date, or 0 days."""
    if not isinstance(exp, (int, float)) or isinstance(exp, bool):
        return ""
    days = days_setting(days)
    now = time.time() if now is None else now
    if days <= 0 or exp - now >= days * 86400:
        return ""
    return " (leaves %s)" % leaving_day(exp)


def service_label(url):
    """Which service an address belongs to, in words (the leaving-soon list's column)."""
    host = canonical_site(url_host(url or "")).replace("www.", "")
    for site, names in SOURCE_TAGS.items():
        if host_matches(host, site):
            return names[0]
    return {"tvnz.co.nz": "TVNZ+", "threenow.co.nz": "ThreeNow"}.get(host, host or "")


# ---------------------------------------------  gaps finder
VIDEO_EXTS = (".mkv", ".mp4", ".ts", ".avi", ".mov", ".wmv", ".flv", ".webm",
              ".m4v", ".mpg", ".mpeg", ".m2ts") + tuple(AUDIO_EXTS)
_PARTIAL_ENDS = (".part", ".tmp", ".download", ".crdownload", ".ytdl")
_SEASON_DIR_RE = re.compile(r"(?i)(?:\bseason|(?<![a-z0-9])s)[\s._-]*(\d{1,2})\b")


def episode_of_name(name):
    """The (season, episode) numbers a file name or episode title states - ("1", "2")
    for "S01E02" and "1x02", ("", "12") when only the episode is stated ("Episode 12",
    "Ep 12"), None when the name carries no episode numbers. The SxxExy and NxNN
    shapes say both numbers; the "Episode" shape says only one."""
    text = os.path.splitext(str(name or ""))[0].replace("_", " ")
    m = re.search(r"(?i)\bs(\d{1,2})[\s._-]?e(\d{1,3})(?!\d)", text)
    if m:
        return str(int(m.group(1))), str(int(m.group(2)))
    m = re.search(r"(?i)(?<![0-9a-z])(\d{1,2})x(\d{1,3})(?![0-9])", text)
    if m:
        return str(int(m.group(1))), str(int(m.group(2)))
    m = re.search(r"(?i)\bep(?:isode)?s?[\s._#-]*(\d{1,3})(?!\d)", text)
    if m:
        return "", str(int(m.group(1)))
    return None


def _season_of_dir(path):
    """The season a parent folder name states - 'Season 02', 'S02' - '' when none does."""
    m = _SEASON_DIR_RE.search(os.path.basename(os.path.normpath(str(path or ""))))
    return str(int(m.group(1))) if m else ""


def disk_episodes(folder, log=lambda t: None):
    """What a show's folder already holds, read-only: the video (and audio) file names
    in folder and its subfolders, with the (season, episode) numbers their names state -
    a file that only says "Episode 12" takes the season from its "Season 02" parent
    folder. -> [{"name", "path", "season", "episode"}]. Nothing in the folder is
    changed, moved or deleted."""
    exts = {e.lower() for e in VIDEO_EXTS}
    out = []
    for root, dirs, files in os.walk(str(folder or "")):
        for name in files:
            if name.startswith(".") or name.lower().endswith(_PARTIAL_ENDS):
                continue
            if os.path.splitext(name)[1].lower() not in exts:
                continue
            row = {"name": name, "path": os.path.join(root, name), "season": "", "episode": ""}
            got = episode_of_name(name)
            if got:
                row["season"], row["episode"] = got
                if not row["season"]:
                    row["season"] = _season_of_dir(root)
            out.append(row)
    out.sort(key=lambda r: r["path"].lower())
    return out


def _url_id_bits(url):
    """The identifying bits of an episode address, for matching archive.txt lines:
    the values of its query options (7plus spells its episodes ?episode-id=...) and
    the last few path segments (sbs's /video/<mpx id>, 10's /video/<tpv code>)."""
    bits = []
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        return bits
    try:
        for k, v in urllib.parse.parse_qsl(parts.query):
            if len(v) >= 4 and v.lower() not in bits:
                bits.append(v.lower())
    except ValueError:
        pass
    segs = [s for s in parts.path.split("/") if s]
    for seg in reversed(segs[-3:]):
        if len(seg) >= 4 and seg.lower() not in bits:
            bits.append(seg.lower())
    return bits


def _flat_name(s):
    """A file name or episode title boiled down for comparing: lowercase alphanumerics only."""
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def gaps_missing(entries, disk, history=None, archive=None):
    """The service's episode rows a folder doesn't hold yet: a row is had when its
    numbers match a file name's SxxExy / 1x02 / "Episode N", its title matches a
    file name, its address is in the history, or an archive.txt line ends with its
    id (it was downloaded under an earlier naming). -> (missing rows, the had rows
    with why each counted - {"entry", "by": "number"/"title"/"history"/"archive"} -
    and how many file names matched none of the service's rows)."""
    seen = set()
    for e in (load_history() if history is None else history):
        if isinstance(e, dict):
            seen |= _url_keys(e.get("url"))
    lines = [l.strip().lower() for l in (archive_set() if archive is None else archive) if l.strip()]
    archive_ends = _archive_suffixes(lines)

    def norm(v):
        s = str(v or "").strip()
        return str(int(s)) if s.isdigit() else s

    numbered, titled = {}, {}
    for f in disk:
        if f.get("episode"):
            numbered.setdefault((norm(f.get("season")), norm(f["episode"])), set()).add(f["path"])
        titled.setdefault(_flat_name(os.path.splitext(f["name"])[0]), set()).add(f["path"])

    missing, had, claimed = [], [], set()
    for entry in entries:
        url = entry.get("url") or ""
        if _url_keys(url) & seen:
            had.append({"entry": entry, "by": "history"})
            continue
        if any(b in archive_ends for b in _url_id_bits(url)):
            had.append({"entry": entry, "by": "archive"})
            continue
        name = _flat_name(entry.get("title"))
        s, e = norm(entry.get("season")), norm(entry.get("episode"))
        if e and e.isdigit() and (s, e) in numbered:
            claimed |= numbered[(s, e)]
            had.append({"entry": entry, "by": "number"})
            continue
        if name and name in titled:
            claimed |= titled[name]
            had.append({"entry": entry, "by": "title"})
            continue
        missing.append(entry)
    unmatched = sum(1 for f in disk if f["path"] not in claimed)
    return missing, had, unmatched


def gaps_mismatch(missing, entries, unmatched, files):
    """True when the folder and the service number episodes differently enough that
    the list can't be trusted: more than half the files on disk matched no listed
    episode, or more than half the listing shows as missing while the folder holds
    files. The finder warns and unticks everything when this is set."""
    if files <= 0:
        return False
    return unmatched * 2 > files or len(missing) * 2 > len(entries)
# ---------------------------------------------  show / season folder layout
def show_season_rel(info, ext, audio=False):
    """Where the Show / Season folders layout puts this file, relative to the save folder."""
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


def show_season_move(path, info, outdir, audio=False, log=lambda t: None):
    """Move a downloaded file and its subtitles/thumbnail into the show/season folders. -> new path."""
    if not os.path.isfile(path):
        return path
    stem, ext = os.path.splitext(path)
    target = os.path.join(outdir, show_season_rel(info, ext, audio))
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
    log("Filed into the show/season folders: %s" % os.path.relpath(target, outdir))
    return target
# ------------------------------------------------------------ history and watch list
_HIST_LOCK = threading.Lock()
_HIST_PENDING = []   # history lines waiting for the saver's next append
_HIST_INFLIGHT = None  # the lines of the write in flight: set when the writer takes
                       # them, cleared once they're on disk AND out of _HIST_PENDING
                       # (load_history reads this so a read mid-write never double-counts)
_HIST_SAVER = None


def _history_saver():
    """The history saver; a closed one (close_app's close_all) is replaced on
    the next ask."""
    global _HIST_SAVER
    if _HIST_SAVER is None or _HIST_SAVER.is_closed():
        from ripper.saver import SAVE_INTERVAL, Saver
        _HIST_SAVER = Saver(lambda poke: _write_history_pending(poke),
                            interval=SAVE_INTERVAL, name="history-saves")
    return _HIST_SAVER


def add_history(entry):
    """Append to the history through the saver thread: the line is built here
    (cheap, no I/O) and the append is debounced - about one disk write every
    2 s instead of one per finished row, and never on the Tk thread. The one
    trade: a hard crash can lose the last interval's entries."""
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with _HIST_LOCK:
        _HIST_PENDING.append(line)
    _HIST_CACHE["key"] = None  # the next read must see the new line, mtime granularity be damned
    _history_saver().submit(True)


def flush_history(timeout=15.0):
    """Write the pending history lines now - the queue-finished branch and
    close_app call this, so a normal exit loses nothing."""
    _history_saver().flush(timeout)


def forget_history():
    """Clear history's library side (the Library tab's Clear button): the
    pending lines die with the file, so the saver's next flush can't write
    just-cleared entries back into the fresh file. A write already in flight
    can still land its lines - the file is open, the GUI's remove fails, and
    that's 'the clear didn't take', not a resurrection."""
    global _HIST_INFLIGHT
    with _HIST_LOCK:
        _HIST_PENDING[:] = []
        _HIST_INFLIGHT = None
    _HIST_CACHE["key"] = None  # the next read starts from the (new) file


def _write_history_pending(_poke=None):
    """The history saver's write fn: every pending line appended in one open.
    Lines only leave the list once they're on disk, so a read that runs while
    the write is in flight still sees them (load_history merges the pending
    lines, minus the in-flight ones the file already shows, see
    _HIST_INFLIGHT) - and a failed write just leaves them pending for the
    next flush."""
    global _HIST_INFLIGHT
    with _HIST_LOCK:
        lines = _HIST_PENDING[:]
        _HIST_INFLIGHT = lines  # a read mid-write must not count these twice
    if not lines:
        return
    try:
        os.makedirs(os.path.dirname(HISTORY_FILE), exist_ok=True)
        with open(HISTORY_FILE, "a", encoding="utf-8") as f:
            f.writelines(lines)
            f.flush()
            os.fsync(f.fileno())
    except OSError as e:
        from ripper.saver import note_save_failure
        note_save_failure("the history", e)
        with _HIST_LOCK:
            _HIST_INFLIGHT = None
        _history_saver().submit(True)  # try again on the next window
        return
    with _HIST_LOCK:
        del _HIST_PENDING[:len(lines)]  # exactly the lines just written; newer ones stay
        _HIST_INFLIGHT = None
    _HIST_CACHE["key"] = None  # the lines are on disk now; the next read starts from the file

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
    d = _load_json(WATCH_FILE, None, shape=list)  # corrupt -> .broken + a plain line
    return [w for w in d if isinstance(w, dict) and w.get("url")] if isinstance(d, list) else []


def _write_watch_file(text):
    try:
        write_atomic(WATCH_FILE, text)
    except OSError as e:
        from ripper.saver import note_save_failure
        note_save_failure("the watch list", e)


def save_watch(items):
    _write_watch_file(json.dumps(items, indent=2, ensure_ascii=False))


_WATCH_SAVER = None


def _watch_saver():
    """The watch list's saver (replaced after close_all, like the history one)."""
    global _WATCH_SAVER
    if _WATCH_SAVER is None or _WATCH_SAVER.is_closed():
        from ripper.saver import SAVE_INTERVAL, Saver
        _WATCH_SAVER = Saver(_write_watch_file, interval=SAVE_INTERVAL,
                             name="watch-saves", label="the watch list")
    return _WATCH_SAVER


def save_watch_async(items):
    """Save the watch list off the Tk thread (the per-episode leaving-date
    records): serialise here, write on the saver thread - the last snapshot wins."""
    _watch_saver().submit(json.dumps(items, indent=2, ensure_ascii=False))

def _entries_with_leaves(rows, dates):
    """The NZ show listings' rows as picker entries: (title, address, season,
    episode) plus expires (epoch seconds) where the catalogue gave a leaving date."""
    out = []
    for t, u, s, e in rows:
        entry = {"title": t, "url": u, "season": s, "episode": e}
        exp = _leaving_of((dates or {}).get(u))
        if exp:
            entry["expires"] = exp
        out.append(entry)
    return out


def list_entries(exe, url, o, log=lambda t: None):
    """Everything a season / series / playlist / feed / channel page holds, for the episode
    picker. -> [{"title", "url", "season", "episode", "items"}] and, where the service says
    when an episode leaves (SBS, TVNZ+, ThreeNow), "expires" (epoch seconds)."""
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
        dates = {}
        return _entries_with_leaves(tvnz_show_episodes(m.group(1), log, leaving=dates), dates)
    m = THREENOW_SHOW.search(url)
    if m:
        dates = {}
        return _entries_with_leaves(threenow_show_episodes(m.group(2), m.group(1), log, leaving=dates), dates)
    m = SBS_SHOW.search(url)
    if m:
        eps = sbs_episodes(m.group(1), m.group(2), log)
        try:  # the catalogue's leaving dates - one extra read, only for the picker
            dates = sbs_leaving(m.group(1), m.group(2), log) or {}
        except Exception:
            dates = {}
        out = []
        for t, u in eps:
            v = re.search(r"/ondemand/video/(\d{10,14})", u or "")
            entry = {"title": t, "url": u, "season": "", "episode": ""}
            exp = _leaving_of(dates.get(v.group(1))) if v else None
            if exp:
                entry["expires"] = exp
            out.append(entry)
        return out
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


def stamp_age(path):
    try:
        with open(path, encoding="utf-8") as f:
            return time.time() - float(f.read().strip())
    except (OSError, ValueError):
        return float("inf")


def write_stamp(path):
    try:
        write_atomic(path, str(time.time()))
    except OSError:
        pass


_HIST_CACHE: dict = {"key": None, "out": []}  # (file, mtime) -> parsed lines; the history
                                             # is re-read too often for a full parse each call


def load_history():
    try:
        key = (HISTORY_FILE, os.path.getmtime(HISTORY_FILE), os.path.getsize(HISTORY_FILE))
    except OSError:
        key = (HISTORY_FILE, None, None)
    if _HIST_CACHE["key"] == key:
        return list(_HIST_CACHE["out"])
    out = []
    try:
        with open(HISTORY_FILE, "rb") as f:
            raw = f.read()
    except OSError:
        raw = None
    if raw is not None:
        # UTF-8 first; a file an older version wrote in the locale encoding is
        # decoded and rewritten as UTF-8 once (read_saved_text logs that line)
        text = read_saved_text(HISTORY_FILE, raw)
        if text is None:  # neither UTF-8 nor the locale's: keep the line-tolerant read
            text = raw.decode("utf-8", errors="replace")
        for line in text.splitlines():
            try:
                e = json.loads(line)
                if isinstance(e, dict):
                    out.append(e)
            except ValueError:
                pass
    _HIST_CACHE["key"] = key
    _HIST_CACHE["out"] = out
    out = list(out)
    # entries added since the last saver flush aren't on disk yet, but a read
    # right after add_history must see them all the same
    with _HIST_LOCK:
        pending = list(_HIST_PENDING)
        inflight = _HIST_INFLIGHT
    if inflight and raw is not None:
        # a read can land between the writer's flush (the lines just became
        # visible in the file) and its prune of _HIST_PENDING: the file then
        # ends with the first k of the in-flight lines, so exactly that prefix
        # must not be counted again from the pending list. The pending lines
        # end \n while the file on Windows carries \r\n - compare newline-agnostically.
        plain = text.replace("\r\n", "\n")
        drop = 0
        for k in range(len(inflight), 0, -1):
            if plain.endswith("".join(inflight[:k])):
                drop = k
                break
        if drop:
            pending = pending[drop:]  # pending always starts with the in-flight lines
    for line in pending:
        try:
            e = json.loads(line)
            if isinstance(e, dict):
                out.append(e)
        except ValueError:
            pass
    return out
