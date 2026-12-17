"""Royal Ripper's plugin support: the GitHub catalogue, the installer's
commit pinning and safe zip extraction, the installed-plugin listing and
the --plugin-dirs argument builder. The catalogue GUI still lives in
royalripper.py until the gui step."""
import json
import os
import shutil
import time
import urllib.parse
import zipfile

from ripper.paths import (BUNDLED_PLUGIN_SOURCE, ENGINE_DIR, GITHUB_API, PLUGIN_CACHE,
                          PLUGIN_DIR, PLUGIN_QUERIES, PLUGIN_SKIP, _load_json, write_atomic)
from ripper.net import fetch, fetch_text
from ripper.tools import sha256_of, zip_member_parts

def gh_json(url):
    return json.loads(fetch_text(url, {"Accept": "application/vnd.github+json"}))


def plugin_args(exe):
    """Load Royal Ripper's plugins (like the SBS fix) whichever yt-dlp is running - it otherwise
    only finds them if it sits in the bin folder. Custom site engines are left as they are."""
    if os.path.isdir(PLUGIN_DIR) and not os.path.abspath(exe).startswith(os.path.abspath(ENGINE_DIR)):
        return ["--plugin-dirs", PLUGIN_DIR]
    return []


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
        write_atomic(PLUGIN_CACHE, json.dumps({"fetched": time.time(), "rows": out}))
    except OSError:
        pass
    return out


def load_catalog_cache():
    """Returns (rows, age_seconds) from the last scan, or ([], None)."""
    d = _load_json(PLUGIN_CACHE, None, shape=dict)  # corrupt -> .broken + a plain line
    if not (isinstance(d, dict) and isinstance(d.get("rows"), list)
            and isinstance(d.get("fetched"), (int, float))):
        return [], None
    return d["rows"], time.time() - d["fetched"]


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
    write_atomic(os.path.join(dest, "source.json"),
                 json.dumps({"repo": full_name, "branch": branch, "commit": commit, "zip_sha256": zip_sha,
                             "url": "https://github.com/" + full_name,
                             "installed": time.strftime("%Y-%m-%d")}, indent=2))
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
