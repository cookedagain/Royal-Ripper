"""New Zealand: TVNZ+ and ThreeNow - their APIs, the NZ connection (the per-site
proxy + its connection test), sign-in token harvesting, the episode listings and
the watch list's air-date logic. The protected route's own pieces (tvnz_authorize,
tvnz_resolve, threenow_resolve, nz_resolve, nz_prot_pssh, _tvnz_licence_headers)
stay in royalripper.py beside the DRM code."""
import hashlib
import http.client
import json
import os
import re
import shutil
import tempfile
import time
import urllib.parse
import urllib.request

from ripper.paths import BASE_DIR
from ripper.net import PROXY_SCHEMES, host_matches, open_site, url_host
from ripper.sites import BROWSER_UA, _api_json, chromium_ls_records, firefox_profiles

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
    from ripper.paths import _load_json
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
    from ripper.paths import _save_json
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
    from ripper.paths import _save_json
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
def tvnz_show_episodes(slug, log=lambda t: None, leaving=None):
    """(title, address, season, episode) for a TVNZ+ show - addresses like
    www.tvnz.co.nz/player/tvepisode/<episode>, the form the TVNZ+ recipe reads.
    When a dict is passed as |leaving| it is filled {address: ed_dt} - the date
    the catalogue says each episode leaves (1.4.1 task 12, the Pick episodes
    dialog's Leaves column)."""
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
                    address = "https://www.tvnz.co.nz/player/tvepisode/" + nu
                    if leaving is not None and ep.get("ed_dt"):
                        leaving[address] = str(ep.get("ed_dt"))
                    out.append((label, address, str(sn or ""), str(en or "")))
                if len(eps) < 50:
                    break
        if len(seasons) < 30:
            break
    log("  TVNZ+: %d episodes" % len(out))
    return out


def threenow_show_episodes(show_id, slug="", log=lambda t: None, leaving=None):
    """(title, address, season, episode) for a ThreeNow show, from the site's own catalogue.
    When a dict is passed as |leaving| it is filled {address: expiryDate} - the date
    the catalogue says each episode leaves (1.4.1 task 12, the Pick episodes dialog)."""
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
            address = "https://www.threenow.co.nz/shows/%s%s" % (slug, tail)
            if leaving is not None and ep.get("expiryDate") and not _nz_expired(ep.get("expiryDate"), 0):
                leaving[address] = str(ep.get("expiryDate"))
            out.append((label, address, str(sn or ""), str(en or "")))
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
    from ripper.library import _url_keys
    from ripper.library import load_history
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
