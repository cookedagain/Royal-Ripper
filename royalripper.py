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
import sys
# the ripper modules may do "from royalripper import ..." (the protected-stream
# helpers): make that reuse this running module instead of loading the file twice
sys.modules.setdefault("royalripper", sys.modules[__name__])
import glob
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import http.client
import urllib.error
import urllib.parse
import urllib.request

try:
    import tkinter as tk
except ImportError:  # lets the core logic be imported/tested without a display
    tk = None

import ripper
import ripper.paths
import ripper.lock
import ripper.logs
import ripper.net
import ripper.tools
import ripper.sites
import ripper.nz
import ripper.jobs
import ripper.saver
import ripper.library
import ripper.update
import ripper.checkup
import ripper.plugins
ripper.MODULES.append(ripper.paths)
ripper.MODULES.append(ripper.lock)
ripper.MODULES.append(ripper.logs)
ripper.MODULES.append(ripper.net)
ripper.MODULES.append(ripper.tools)
ripper.MODULES.append(ripper.sites)
ripper.MODULES.append(ripper.nz)
ripper.MODULES.append(ripper.jobs)
ripper.MODULES.append(ripper.saver)
ripper.MODULES.append(ripper.library)
ripper.MODULES.append(ripper.plugins)
ripper.MODULES.append(ripper.update)
ripper.MODULES.append(ripper.checkup)
from ripper.paths import APP_NAME, BASE_DIR, BIN_DIR, IS_WIN, NO_WINDOW, WEATHER_SPIN_CAP, _load_json, _save_json, first_run_needed, nice_name
from ripper.net import open_site, proxy_for, url_host
from ripper.tools import (TK_HINT, build_exe, clean_mac_junk, remove_retired_tools, tool_path)
from ripper.sites import BROWSER_UA, _api_json
from ripper.nz import (NZError, THREENOW_API, THREENOW_EPISODE, TVNZGeoError, TVNZSigninError, TVNZ_API_PASSWORD, TVNZ_API_USER, TVNZ_CDN, TVNZ_DEVICE_FILE, TVNZ_EDGE, TVNZ_EPISODE, TVNZ_EV, TVNZ_QUERY, _NZ_STREAM_HOSTS, _nz_expired, _nz_num, _nz_text_tracks, _threenow_hop, _threenow_playback, _tvnz_clean_manifest_url, _tvnz_device_jwt, _tvnz_post, _tvnz_tokens, nz_proxy_for, tvnz_harvest_chromium, tvnz_harvest_firefox, tvnz_signin_state)
from ripper.update import headless_update, migrate_old_install, prune_stale_modules
from ripper.jobs import srt_cues, wait_site_calm



# The literal VERSION line stays in this file: released 1.3.2 installs read it from
# the zip's royalripper.py with a ^VERSION = " regex, and RoyalRipper.bat findstr's
# it. ripper/paths.py carries the same value; a test fails if the two ever differ.
VERSION = "1.4.1"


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

# ------------------------------------------------------------ problem report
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


# ---- display scaling --------------------------------------------------------
# The interface is designed at 1100x820 "design pixels" for a 1080-line screen. These
# helpers work out how large those should be on the screen the window is really on:
# Windows' own scaling (100-200%) times the display's resolution, clamped to fit. The
# mapping is a smooth ratio, not a table of known screens, so any resolution works - a
# 480p window and an 8K panel alike - and when Windows' scaling can't be read at all
# (or a driver reports nonsense) the display's own resolution drives the size alone.

# The knobs of the mapping, named so they read as policy:
import ripper.gui
from ripper.gui import App, hard_exit
ripper.MODULES.append(ripper.gui.window)
ripper.MODULES.append(ripper.gui.queue)
ripper.MODULES.append(ripper.gui.dialogs)
ripper.MODULES.append(ripper.gui.search)
ripper.MODULES.append(ripper.gui.pick)
ripper.MODULES.append(ripper.gui.plugins)
ripper.MODULES.append(ripper.gui.library)
ripper.MODULES.append(ripper.gui.updates)
ripper.MODULES.append(ripper.gui)  # close_app/hard_exit live here; patches must reach them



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


def run_update(full=False, log=print):
    """The Update bat's --update step under the single-copy lock. The bat's
    tasklist check only sees RoyalRipper.exe, so a copy started from the .py is
    invisible to it - the lock is what catches that: when a GUI copy is running,
    say so and change nothing."""
    if not ripper.lock.acquire(BASE_DIR):
        log("Close Royal Ripper first, then run the update again.")
        return False
    try:
        clean_mac_junk(BASE_DIR, log)
        prune_stale_modules(log)
        headless_update(full=full, log=log)
        return True
    finally:
        ripper.lock.release()


def main():
    if "--build" in sys.argv:  # used by build_exe.bat: build without opening the window
        try:
            build_exe(print)
        except Exception as e:
            print("\nBUILD FAILED: %s" % e)
            sys.exit(1)
        return
    if "--update" in sys.argv:  # used by the Update bat
        run_update(full="--full" in sys.argv)
        return
    if "--version" in sys.argv:  # build self-check; windowed exes have no stdout
        i = sys.argv.index("--version")
        target = (sys.argv[i + 1] if len(sys.argv) > i + 1
                  and not sys.argv[i + 1].startswith("-") else None)
        if target:
            try:
                with open(target, "w", encoding="utf-8") as f:
                    f.write(VERSION)
            except OSError:
                pass
            return
        print(VERSION)
        return
    if tk is None:
        sys.exit("Tkinter is missing, so the window can't open. " + TK_HINT)
    if not ripper.lock.acquire(BASE_DIR):
        # A second copy on the same folder (it runs from USB sticks) must say so and
        # refuse, not race the first one for queue.json and history.jsonl. A folder
        # that can't be locked at all is not a refusal: acquire warns and starts.
        try:
            import tkinter.messagebox as _mb
            _mb.showinfo(APP_NAME, "Royal Ripper is already running in this folder - close "
                                   "that copy first if you want to start another one.")
        except Exception:
            print("Royal Ripper is already running in this folder.")
        return
    try:
        ripper.paths.sweep_new_temps()  # temps a kill mid-write left behind
    except Exception:
        pass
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
    prune_stale_modules()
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
    app = App(root)
    try:
        if first_run_needed():
            # first start with no settings.json: the 3-step setup wizard (1.4.1 task 13).
            # Started here in main(), never from App itself, so tests and the smoke
            # (which build App directly) never see it; closing the wizard saves
            # settings.json, so it never opens again. An update keeps settings.json.
            root.after(120, app.first_run_wizard)
    except Exception:
        pass
    root.mainloop()
    hard_exit()  # on_close already hard-exits; this covers any other mainloop exit


if __name__ == "__main__":
    main()
