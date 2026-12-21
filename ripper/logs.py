"""Log hygiene: scrubbing account details and turning yt-dlp's error text plain."""
import re
import sys
import threading
import traceback

from ripper.paths import SIGNIN_HINT

# ------------------------------------------------------------- noisy warnings
# yt-dlp warnings that print on every run of a site and only worry people - App.log drops
# them from the window and the per-item report. (The protected route's UNPLAYABLE notice
# is filtered separately in _capture.)
NOISY_WARNINGS = ("Ignoring subtitle tracks found in the HLS manifest",
                  "unsupported firefox cookies database version")


def is_noisy_warning(text):
    return any(w in text for w in NOISY_WARNINGS)


# ------------------------------------------------------------- friendly errors
# yt-dlp's error text turned into one plain-English line for the Status column and the log.
# Checked in order; the first match wins.
FRIENDLY_ERRORS = (
    (r"invalid username/password", "10 didn't accept that email/password - check it in 'Sign in to a site' > 10"),
    (r"\[10play\].*(?:login required|log in)|login required to access this video",
     "10 needs your 10 email and password - press 'Sign in to a site' and choose 10"),
    # the cookie-fallback advice comes before the generic signed-in line: the advice itself
    # says "Sign in to the sites in your browser", which must not be read as a site error
    (r"could not copy .* cookie|failed to decrypt with dpapi", SIGNIN_HINT),
    (r"could not find .*cookies|cookies database|failed to load cookies", SIGNIN_HINT),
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
    (r"couldn't run yt-dlp",
     "yt-dlp won't start on this PC (it may be missing, or your antivirus quarantined it) - Tools & engines > Reinstall"),
    (r"finished without saving a file",
     "yt-dlp ran but saved no file - Retry to try again; if it keeps happening, press Update yt-dlp"),
    (r"yt-dlp stopped responding",
     "yt-dlp stopped responding - it was stopped after 10 minutes with no progress; Retry to try again"),
    (r"stopped responding",
     "the tool stopped responding - it was stopped after 30 minutes with no progress; Retry to try again"),
    (r"certificate_verify_failed|certificate verify failed",
     "A security check was blocked (antivirus?) - see the log"),
    (r"no space left|errno 28|disk full|not enough space|low on space", "The save drive is full"),
    (r"couldn't move the finished file into place",
     "The finished file was held by another program (often the antivirus scanning a fresh "
     "download) - Retry; the download resumes where it left off"),
    (r"permission denied|access is denied|errno 13", "Can't save there - pick another folder in Settings"),
    (r"cannot find the path|no such file or directory",
     "The save folder is gone - plug the drive back in or pick another folder in Settings"),
    (r"being used by another process|winerror 32|unable to rename|failed to rename",
     "Windows held a file (antivirus?) - it usually clears; Retry in a minute"),
    (r"\[error 206\]|filename or extension is too long|file name too long",
     "The save path is too long for Windows - pick a shorter folder in Settings"),
    (r"http error 404|not found", "Not found - the episode may have expired or been removed"),
    (r"http error 429|too many requests", "The site is limiting you - wait a while, then Retry"),
    (r"http error 401\b",
     "The site wants you signed in, or your sign-in ran out - sign in again, then Retry"),
    (r"http error 403|forbidden", "The site refused it - try Update yt-dlp, or sign in"),
    (r"http error 50[23]\b|\bbad gateway\b",
     "The site is having a rough patch on its end (bad gateway) - wait a few minutes, then Retry"),
    (r"http error 5\d\d\b",
     "The site is having a rough patch on its end - wait a few minutes, then Retry"),
    (r"web page instead of data",
     "The site sent a web page where data was expected (a filter or an outage may have blocked it) - wait a bit, then Retry"),
    (r"timed out|timeout|connection reset|name resolution|getaddrinfo failed|network is unreachable|"
     r"connection refused|no connection could be made|winerror 10061|winerror 10054|"
     r"forcibly closed|remote end closed",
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
    # passwords and user names: --password / --pass / any --*password option and
    # the short -p / -u forms, with = or whitespace (values may be quoted)
    (re.compile(r"(?i)((?<!\S)(?:--[\w-]*pass(?:word)?|-p)(?:=|[ \t]+))(\"[^\"]*\"|'[^']*'|\S+)"),
     r"\1[removed]"),
    (re.compile(r"(?i)((?<!\S)(?:--username|-u)(?:=|[ \t]+))(\"[^\"]*\"|'[^']*'|\S+)"),
     r"\1[removed]"),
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


def install_thread_hooks(log, status=None):
    """Never lose a background crash: threading.excepthook sends any uncaught
    exception in any thread to the app log (the GUI log path scrubs on the way to
    the file) and, when `status` is given, posts one short status-line note.
    In the frozen exe (no console to print on) sys.excepthook catches the main
    thread the same way. Found live in the 1.4.0 rehearsal: an ImportError in the
    startup extras thread killed it and nothing anywhere said so."""
    def _thread_hook(args):
        name = args.thread.name if args.thread is not None else "thread"
        try:
            log(scrub("[thread %s] crashed: %s" % (
                name, "".join(traceback.format_exception(args.exc_type, args.exc_value,
                                                         args.exc_traceback)).strip())))
        except Exception:
            pass
        if status is not None:
            try:
                status("A background step failed - see the log")
            except Exception:
                pass

    threading.excepthook = _thread_hook
    if getattr(sys, "frozen", False):
        def _main_hook(typ, val, tb):
            try:
                log(scrub("[main] crashed: " +
                          "".join(traceback.format_exception(typ, val, tb)).strip()))
            except Exception:
                pass
        sys.excepthook = _main_hook
