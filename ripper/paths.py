"""Royal Ripper's identity, paths and saved settings.

Everything here is stdlib-only: every other module (and the main royalripper
module) is built on these names.

VERSION is defined here AND as the literal line `VERSION = "1.4.5"` in
royalripper.py (released 1.3.2 installs read it from the zip's royalripper.py
with a ^VERSION = " regex, and RoyalRipper.bat reads it with findstr) - a
test fails if the two ever differ.

USE_NIGHTLY is reassigned at runtime, so it lives here with its setter and
everyone outside this module reads it as ripper.paths.USE_NIGHTLY.
"""
import json
import locale
import os
import re
import shlex
import sys
import time

APP_NAME = "Royal Ripper"
APP_ID = "RoyalRipper"  # the name without a space: exe/app file, scene tag, User-Agent
VERSION = "1.4.5"
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
OS_NAME = "Windows" if IS_WIN else "macOS" if IS_MAC else "Linux"
def _arm_arch():
    """The CPU architecture, lowercase. On Windows platform.machine() costs
    ~170 ms at startup (WMI behind platform.uname) and the very same answer is
    one environment read - the exact expression platform.py itself uses; only
    other systems ask platform."""
    if IS_WIN:
        return (os.environ.get("PROCESSOR_ARCHITEW6432")
                or os.environ.get("PROCESSOR_ARCHITECTURE") or "").lower()
    import platform
    return platform.machine().lower()


ARM = _arm_arch() in ("arm64", "aarch64", "armv8l")
EXE = ".exe" if IS_WIN else ""
NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW: no console flashing up on Windows

# The one sign-in message the wizard, the Sign in dialog, README's "Signing in" section and
# the cookie-fallback error / checkup text all say (1.4.1 task 13 follow-up).
SIGNIN_HINT = ("Sign in to the sites in your browser. Firefox works most reliably; Chrome and Edge "
               "usually work too. If a sign-in isn't picked up, close the browser completely and try "
               "again, or use Firefox.")


def _base_dir():
    if os.environ.get("RR_BASE_DIR"):
        # test isolation (and any embedding that wants its own tree): every derived
        # path lands in this folder instead of the app's real one
        return os.environ["RR_BASE_DIR"]
    if not getattr(sys, "frozen", False):
        # the folder that contains royalripper.py: this package's parent
        # (paths.py sits in ripper/, one level below the app folder)
        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = os.path.dirname(os.path.abspath(sys.executable))
    marker = ".app" + os.sep + "Contents" + os.sep + "MacOS"
    if IS_MAC and marker in d:  # inside RoyalRipper.app: use the folder the app sits in
        d = os.path.dirname(d[:d.index(marker) + 4])
    return d


BASE_DIR = _base_dir()
BIN_DIR = os.path.join(BASE_DIR, "bin")
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
ARCHIVE_FILE = os.path.join(BASE_DIR, "archive.txt")
QUEUE_FILE = os.path.join(BASE_DIR, "queue.json")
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
                ("modified", "10.com.au"),  # TasRip's yt-dlp-modified.exe was its 10 Play build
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


def set_use_nightly(v):
    """The one way to change the yt-dlp channel at runtime (read back as ripper.paths.USE_NIGHTLY)."""
    global USE_NIGHTLY
    USE_NIGHTLY = bool(v)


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
# re-encoding / GUI choice lists (moved here from jobs.py and sites.py in the
# split - load_settings validates against them and paths imports no ripper
# modules, so they live at the bottom of the dependency graph)
ENC_CODECS = ["H.264", "H.265 (HEVC)", "AV1"]
ENC_QUALITY = ["High", "Balanced", "Small"]
ENC_SPEED = ["Fast", "Balanced", "Smallest files"]
ENC_RESIZE = ["Keep", "1080p", "720p", "576p", "Upscale to 1080p"]
NFO_STYLES = ["Off", "Scene (text)"]
MIN_QUALITIES = ["Off", "540p", "720p", "1080p"]
PARALLEL = ["1", "2", "3"]
ENC_AUDIO = ["Copy", "AAC 192k", "AAC 128k", "Opus 128k"]
GPU_VENDORS = ["NVIDIA", "AMD", "Intel"]
SIGNIN_BROWSER_CHOICES = ("Auto (Firefox first)", "Firefox", "Edge", "Chrome")

# subtitle/track language tables and the media file extensions - shared by the site,
# library and jobs code, so they live beside the other settings constants.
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

_SHOW = "%(series,playlist_title,uploader|Unknown)s"
SHOW_SEASON = "Show / Season folders"
# what 1.4.0 and earlier called these (first start of 1.4.1 migrates the saved settings)
_OLD_SHOW_SEASON = "Plex / Jellyfin  (TV Shows + Movies folders)"
_OLD_NFO_XML = "Kodi / Jellyfin (XML)"
TEMPLATES = {
    "Title": "%(title)s [%(id)s].%(ext)s",
    SHOW_SEASON: "%(title)s [%(id)s].%(ext)s",  # downloaded flat like this, then moved into the show/season folders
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
    "aria2": False, "recipes": True, "syscerts": False, "nightly": True, "doh_fallback": True,
    "advanced": False, "autoupdate": True, "recipes_off": "",
    "ten_season": False,  # on 10, a pasted episode link queues its whole season (opt-in)
    "onlynew": True,  # queueing a show page queues only the episodes the history doesn't have
    "encode": False, "enc_codec": "H.264", "enc_quality": "Balanced", "enc_speed": "Fast",
    "enc_resize": "Keep", "enc_audio": "Copy", "enc_gpu": False, "enc_vendor": "",
    "dark": False, "notify": True, "sound": True, "min_free_gb": "5", "watch_daily": True,
    "autoretry": False, "weatherretry": True, "receipts": False, "decodeverify": False,
    "audiodesc": False,
    "when_done": "Nothing",  # when the queue is done: Nothing / Sleep / Shut down
    "allaudio": False,  # keep every audio track the site offers (main + described), not one
    "nfo": "Off", "thumbfile": True, "search_in": "All 5 channels", "cfg_ver": "2",
    "use_mkvmerge": True, "min_quality": "720p", "parallel": "1", "tools_autoupdate": True,
    "sched_on": False, "sched_rate": "2M", "sched_from": "07:00", "sched_to": "23:00",
    "app_updates": True, "skip_version": "",
    "beta_updates": False,  # also offer GitHub pre-releases when checking for a new app version
    "running_beta": False,  # this install came from a pre-release (set when it's installed, cleared on a stable)
    "proxies": "",  # per-site proxy table: "host proxy-url" per line, parsed by set_proxies()
    "nz_proxy": "",  # your NZ connection for TVNZ+ (you bring the VPN; one proxy for the whole chain)
    "expiring_days": "7",  # how soon "leaving soon" means, in days (the History tab's leaving-soon view)
    "clipboard_offer": False,  # offer a copied supported link in a bar when the window comes
                               # to the front (opt-in; the clipboard is only read, never kept)
    "size_estimates": True,  # estimate each queued row's size in the Size column - a small
                             # yt-dlp lookup per row, nothing downloaded (off for slow
                             # connections or touchy accounts)
}

def subs_explainer(subs, sidesubs):
    """What the two subtitle options will produce, in plain words (the caption under
    the checkboxes and the App checkup's Subtitles line)."""
    if subs and sidesubs:
        return "Subs go inside the video and as separate .srt files next to it"
    if subs:
        return ("Subs go inside the video only - some players (Windows Movies & TV) need the "
                "separate .srt files instead")
    if sidesubs:
        return "Separate .srt files next to the video only"
    return "No subtitles"


# The Options panel's keys - what an option preset captures and fills (Task 6).
# The save folder stays out of a preset: presets travel between machines in the
# setup zip, and a folder from another PC would be a bad thing to fill in.
PRESET_KEYS = ("mode", "quality", "container", "audio_fmt", "cookies",
               "compat", "subs", "sidesubs", "meta", "thumb", "thumbfile",
               "playlist", "archive", "nfo", "template", "rate", "frags",
               "aria2", "recipes", "min_quality", "parallel", "extra")


def _starter_presets():
    """The two presets a fresh install ships: the Options panel's defaults with the
    few twists that make each one useful."""
    base = {k: DEFAULTS[k] for k in PRESET_KEYS}
    return {"Best quality (MKV)": dict(base, quality="Best", container="mkv", compat=False),
            "Audio only": dict(base, mode="Audio", audio_fmt="m4a", subs=False, sidesubs=False)}


DEFAULTS["presets"] = json.dumps(_starter_presets())  # option presets travel as JSON in settings.json
DEFAULTS["layout"] = "{}"  # the remembered window layout (task 8): win, cols, sort, tab - a JSON object
# The save folder's volume serial, recorded the last time the folder was used - not a
# widget: a different stick that takes the same drive letter must not be written to.
DEFAULTS["outdir_serial"] = ""
DEFAULTS["outdir_serial_path"] = ""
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

SWITCH_TO_NIGHTLY = False  # set when old settings are moved to the nightly default


def set_switch_to_nightly(v):
    """The one way to flip the one-time nightly default at runtime
    (read back as ripper.paths.SWITCH_TO_NIGHTLY, never a copied bare name)."""
    global SWITCH_TO_NIGHTLY
    SWITCH_TO_NIGHTLY = bool(v)


MIGRATION_NOTES = []  # plain-English lines about the one-time settings migrations applied on
                      # first start (the GUI and Update.bat log them once, then the list is drained)


def first_run_needed():
    """True only on a very first start: no settings.json yet AND no sign the app was
    ever used - no archive.txt, history.jsonl, watchlist.json or queue.json either. An
    existing user who never saved settings must not get the setup wizard after an
    update (1.4.1 task 13 follow-up). The wizard saves settings.json as it closes, so
    it is shown once; main() asks this - App's own construction never starts it, so
    tests and the smoke never see it."""
    return not any(os.path.exists(p) for p in (
        SETTINGS_FILE, ARCHIVE_FILE, HISTORY_FILE, WATCH_FILE, QUEUE_FILE))


def load_settings():
    s = dict(DEFAULTS)
    s["cfg_ver"] = ""  # unknown until read from the file
    # _load_json reads UTF-8 (BOM allowed), keeps a corrupt file as .broken with a
    # plain line in the log and hands back None - the app then starts with defaults
    # instead of crashing or silently overwriting the user's real settings.
    saved = _load_json(SETTINGS_FILE, None, shape=dict)
    for k, v in (saved or {}).items():
        if k not in DEFAULTS:
            continue
        if isinstance(DEFAULTS[k], bool):
            if isinstance(v, bool):
                s[k] = v
        elif isinstance(v, (str, int, float)) and not isinstance(v, bool):
            s[k] = str(v)
    # 1.4.1 renamed the media-server-flavoured choices to plain ones. The saved
    # file keeps the old strings until it's rewritten here, so this runs before
    # the choice checks below would quietly reset them to the defaults.
    migrated = []
    if os.path.isfile(SETTINGS_FILE):
        if s.get("template") == _OLD_SHOW_SEASON:
            s["template"] = SHOW_SEASON
            migrated.append("file naming '%s' is now called '%s' (the folders it makes didn't change)"
                            % (_OLD_SHOW_SEASON, SHOW_SEASON))
        if s.get("nfo") == _OLD_NFO_XML:
            s["nfo"] = "Off"
            migrated.append("the XML .nfo option was retired - .nfo is now Off")
    if not os.path.isfile(SETTINGS_FILE):
        s["cfg_ver"] = DEFAULTS["cfg_ver"]
    for k, choices in (("mode", ("Video", "Audio")), ("quality", QUALITIES), ("container", CONTAINERS),
                       ("audio_fmt", AUDIO_FORMATS), ("template", list(TEMPLATES)), ("frags", FRAGMENTS),
                       ("cookies", BROWSERS), ("signin_browser", SIGNIN_BROWSER_CHOICES),
                       ("enc_codec", ENC_CODECS), ("enc_quality", ENC_QUALITY),
                       ("enc_speed", ENC_SPEED), ("enc_resize", ENC_RESIZE), ("enc_audio", ENC_AUDIO),
                       ("enc_vendor", [""] + GPU_VENDORS), ("nfo", NFO_STYLES), ("min_quality", MIN_QUALITIES),
                       ("parallel", PARALLEL), ("when_done", ("Nothing", "Sleep", "Shut down"))):
        if s[k] not in choices:
            s[k] = DEFAULTS[k]
    try:  # option presets (Task 6): a JSON object of name -> options, nothing fancier
        got = json.loads(s["presets"])
    except (ValueError, TypeError):
        got = None
    if not (isinstance(got, dict) and all(
            isinstance(name, str) and name.strip() and isinstance(preset, dict)
            and all(isinstance(val, (str, bool)) for val in preset.values())
            for name, preset in got.items())):
        s["presets"] = DEFAULTS["presets"]
    try:  # the remembered window layout (task 8): a JSON object, checked piece by piece on use
        got = json.loads(s["layout"])
    except (ValueError, TypeError):
        got = None
    if not isinstance(got, dict):
        s["layout"] = DEFAULTS["layout"]
    if not str(s["outdir"]).strip():
        s["outdir"] = DEFAULTS["outdir"]
    if migrated:
        MIGRATION_NOTES.append("Your settings moved over: %s." % " and ".join(migrated))
        _save_json(SETTINGS_FILE, s)  # write the new names down so this stays a one-time move
    if s.get("cfg_ver") != DEFAULTS["cfg_ver"]:  # first start on 1.0.1: nightly becomes the default
        set_switch_to_nightly(not s["nightly"] or SWITCH_TO_NIGHTLY)
        s["nightly"] = True
        s["cfg_ver"] = DEFAULTS["cfg_ver"]
    # A USB stick gets a different drive letter on each PC: don't trust a dead path.
    if not os.path.isdir(os.path.splitdrive(s["outdir"])[0] + os.sep):
        s["outdir"] = DEFAULTS["outdir"]
    return s


# the settings choice tables above (ENC_*, SIGNIN_BROWSER_CHOICES, ...) are
# defined in this module so load_settings needs no other ripper module


# ---- state-file and stamp helpers (moved from royalripper.py in the split;
#     every ripper module imports them from here, never lazily from main)

MAX_STATE_BYTES = 64 * 1024 * 1024  # a state file bigger than this is a broken save, not data


def write_atomic(path, text):
    """The one way state files are written: a temp file in the same folder, flush +
    fsync, then os.replace - a kill or power cut at any moment leaves the old file
    intact. The .new temp is deterministically named, so the next save overwrites
    the one a kill left behind instead of littering. A reader holding the target
    (the app's own panels read these files while the saver replaces them) makes
    os.replace fail once on Windows; the swap is retried for about a second
    instead of losing the save."""
    tmp = path + ".new"
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    deadline = time.monotonic() + 1.0
    while True:
        try:
            os.replace(tmp, path)
            return
        except OSError:
            if time.monotonic() >= deadline:
                try:  # a handled failure leaves no temp behind - the old file is untouched
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            time.sleep(0.02)  # the reader closes within milliseconds; wait it out


def read_saved_text(path, raw):
    """A saved file's bytes as text: UTF-8 first (a BOM allowed - an editor or
    PowerShell may have saved it), and a file an older version wrote in the
    locale encoding falls back to that encoding once and is rewritten as UTF-8,
    so the fallback can't repeat on every start. None when it's neither."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        enc = locale.getpreferredencoding(False) or "utf-8"
        try:
            text = raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            return None
        try:
            write_atomic(path, text)  # the one-time conversion to UTF-8
            MIGRATION_NOTES.append("%s was written in the old Windows text encoding - "
                                   "converted it to UTF-8." % os.path.basename(path))
        except OSError:
            pass  # the text is still good; the file just stays as it was
        return text


def _quarantine_broken(path, note):
    """Keep a corrupt state file as <name>.broken (the install self-check's
    convention) and log one plain line, then the caller starts fresh."""
    try:
        os.replace(path, path + ".broken")
        MIGRATION_NOTES.append("%s - kept it as %s and starting a fresh one."
                               % (note, os.path.basename(path) + ".broken"))
    except OSError:
        MIGRATION_NOTES.append("%s, but the file couldn't be moved aside." % note)


def _load_json(path, default, shape=None):
    """The saved-JSON reader every loader uses: UTF-8 (BOM allowed) with the one-time
    locale fallback for files older versions wrote, a size sanity cap, and a corrupt
    or wrong-shaped file kept as <name>.broken with one plain line in the log - never
    a silent reset."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return default
    fname = os.path.basename(path)
    if len(raw) > MAX_STATE_BYTES:
        _quarantine_broken(path, "%s is unusually large (%d MB)" % (fname, len(raw) >> 20))
        return default
    text = read_saved_text(path, raw)
    if text is None:
        _quarantine_broken(path, "%s isn't readable text" % fname)
        return default
    try:
        data = json.loads(text)
    except ValueError:
        _quarantine_broken(path, "%s didn't parse any more" % fname)
        return default
    if shape is not None and not isinstance(data, shape):
        _quarantine_broken(path, "%s isn't the expected shape" % fname)
        return default
    return data


def _save_json(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_atomic(path, json.dumps(data, indent=2, ensure_ascii=False))
    except OSError:
        pass


# The state files write_atomic writes (a <name>.new left behind by a kill mid-write
# is only ours when the name is one of these, or when the written file sits beside it).
KNOWN_TEMP_TARGETS = frozenset((
    "settings.json", "queue.json", "history.jsonl", "watchlist.json", "engines.json",
    "logins.dat", "plugins_cache.json", "source.json", "tvnz-signin.json",
    "tvnz-device.json", "widevine-keys-cache.json", ".tools-seen.json",
    ".tool-versions.json", ".last-tool-update", ".extras-tried", ".last-app-check",
    ".install-check.json", ".last-watch-check", ".last-ytdlp-update", ".exe-version",
))


def sweep_new_temps():
    """Delete leftover <name>.new temp files from atomic writes a kill left behind:
    only our own pattern (the written file exists beside it, or the name is one of
    our state files, or it is one of the receipts), only in the app's own folders.
    Runs once per start, after the single-copy lock is held. -> how many went."""
    folders = [BASE_DIR, LOG_DIR, os.path.join(BASE_DIR, "bin"),
               os.path.join(BASE_DIR, "receipts"), os.path.join(BASE_DIR, "bin", "yt-dlp-plugins")]
    try:  # the plugin folders a level down carry source.json
        plugins = os.path.join(BASE_DIR, "bin", "yt-dlp-plugins")
        folders += [os.path.join(plugins, n) for n in os.listdir(plugins)
                    if os.path.isdir(os.path.join(plugins, n))]
    except OSError:
        pass
    removed = 0
    for folder in folders:
        try:
            names = os.listdir(folder)
        except OSError:
            continue  # a folder that doesn't exist yet has no temps in it
        for n in names:
            if not n.endswith(".new"):
                continue
            target = n[:-4]
            full = os.path.join(folder, n)
            if not os.path.isfile(full):
                continue
            if (os.path.exists(os.path.join(folder, target))
                    or target in KNOWN_TEMP_TARGETS
                    or target.endswith(".receipt.json")):
                try:
                    os.remove(full)
                    removed += 1
                except OSError:
                    pass  # something holds it; the next save overwrites it anyway
    if removed:
        MIGRATION_NOTES.append("Removed %d leftover .new temp file%s from an interrupted "
                               "save." % (removed, "" if removed == 1 else "s"))
    return removed





# ---- plain-text helpers every module needs


def nice_name(text, limit=120):
    """A readable file name: keeps spaces and punctuation, drops only what Windows refuses.
    An ASCII ':' is illegal in a Windows name, but instead of spacing it away the title's
    "Episode 5: Name" shape keeps a colon via the full-width one, which Windows allows
    (7plus writes its titles that way too)."""
    t = str(text).replace(":", "\uff1a")
    t = re.sub(r'[<>"\\/|?*\x00-\x1f]+', " ", t).replace("\u2019", "'")
    t = re.sub(r"\s+", " ", t).strip().rstrip(". ")[:limit].rstrip(". ")
    return "_" + t if re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?", t) else t


def split_extra(text):
    """Split a free-text argument string, keeping Windows backslashes intact."""
    out = []
    for tok in shlex.split(text, posix=False):
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "\"'":
            tok = tok[1:-1]
        out.append(tok)
    return out
