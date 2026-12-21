"""The network layer: per-site proxies, resilient DNS, certificate handling,
fetching and downloads. Everything here runs through open_site, which honours
the per-site proxy table (and the NZ connection once ripper.nz exists)."""
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from ripper.paths import APP_ID, VERSION, IS_WIN, NO_WINDOW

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
    """Replace the proxy table from Settings text. -> (entries kept, problem lines).
    The new table is built aside and assigned in one step (F1-7): a request that
    lands mid-swap reads the old table complete or the new one, never an empty half."""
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
    global _PROXY_MAP
    _PROXY_MAP = m  # swapped whole in one step: a request mid-swap sees the old
    return len(m), problems  # table complete or the new one, never an empty half


def proxy_for(url):
    """The proxy to use for this URL's site, or None. Longest host suffix wins.
    Your NZ connection (one proxy for the whole TVNZ+ chain) wins over the table."""
    from ripper.nz import nz_proxy_for  # the NZ connection lives in ripper.nz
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

# ---------------------------------------------------------------- resilient DNS
# Some networks (and some VPN tunnels) filter or break ordinary DNS lookups. When the
# system resolver refuses a name, the app asks two public DoH resolvers over HTTPS
# instead - their own addresses are IP literals, so that lookup can never recurse.
_DOH_RESOLVERS = ["https://1.1.1.1/dns-query?name=%s&type=A",
                  "https://8.8.8.8/resolve?name=%s&type=A"]
_doh_cache = {}          # host -> (expires, [ip, ...])
_doh_state = {"on": False, "orig": None, "noted": False, "log": None}
_doh_local = threading.local()  # per-thread recursion guard: one thread's lookup never blocks another
DOH_NOTE = "The usual name lookup didn't work, so Royal Ripper asked a public DNS service instead."


def set_doh_log(log):
    """Where the once-per-session 'fallback was used' line goes (the app log)."""
    _doh_state["log"] = log


def _note_doh_used():
    if _doh_state["noted"]:
        return
    _doh_state["noted"] = True
    log = _doh_state.get("log")
    if log:
        try:
            log(DOH_NOTE)
        except Exception:
            pass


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
    if not host or getattr(_doh_local, "busy", False):
        return []
    hit = _doh_cache.get(host)
    if hit and hit[0] > time.time():
        return list(hit[1])
    _doh_local.busy = True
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
        _doh_local.busy = False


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
            _note_doh_used()
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                     (ip, port if isinstance(port, int) else 0)) for ip in ips]

    socket.getaddrinfo = getaddrinfo
    _doh_state["on"] = True


def _uninstall_doh_fallback():
    if not _doh_state["on"]:
        return
    orig = _doh_state.get("orig")
    if orig is not None:
        socket.getaddrinfo = orig
    _doh_state["on"] = False


def set_doh_fallback(on):
    """Switch the public-DoH fallback at runtime (Settings > Work around blocked DNS)."""
    if on:
        _install_doh_fallback()
    else:
        _uninstall_doh_fallback()


_install_doh_fallback()


# Some PCs have their secure connections inspected by antivirus "HTTPS scanning" or a network
# filter. Windows trusts the inspector's certificate, but Python's and yt-dlp's own certificate
# lists don't, so downloads fail with CERTIFICATE_VERIFY_FAILED. When that happens Royal Ripper
# downloads with Windows' own curl.exe instead, and tells yt-dlp to use Windows' certificates.
USE_SYSTEM_CERTS = False


def set_use_system_certs(v):
    """The one way to change the certificate fallback at runtime
    (read back as ripper.net.USE_SYSTEM_CERTS, never a copied bare name)."""
    global USE_SYSTEM_CERTS
    USE_SYSTEM_CERTS = bool(v)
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
        if total > 0 and got != total:  # the line stopped before the whole body arrived
            raise RuntimeError("the download stopped partway (%d of %d bytes) - try again"
                               % (got, total))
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


