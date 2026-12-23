"""Royal Ripper's self-update and install care: the release check (with the
beta channel), the download/verify/prepare step and the restart script, the
old-install migration, the headless Update.bat path, the install self-check,
and the setup export/import."""
import os
import re
import shutil
import subprocess
import glob
import json
import sys
import time
import zipfile

import ripper.net
import ripper.paths
import ripper.saver
from ripper.paths import (APP_NAME, BASE_DIR, BIN_DIR, DEFAULTS, EXE, GITHUB_API, IS_WIN,
                          LAST_UPDATE_FILE, MIGRATION_NOTES, NO_WINDOW, SETTINGS_FILE, VERSION,
                          _load_json, _save_json, load_settings, write_atomic)
from ripper.net import fetch, tls_args
from ripper.plugins import gh_json
from ripper.library import write_stamp
from ripper.tools import (DEFAULT_ENGINES, EXTRA_TOOLS, SETUP_TOOLS, _sha_check,
                          checksum_from_sumfile, ensure_engines, install_extras,
                          install_ytdlp, remove_retired_tools, sha256_of,
                          tool_path, zip_member_parts)


# ------------------------------------------------------------ 1.0.8: export / import setup
EXPORT_FILES = ("settings.json", "watchlist.json", "history.jsonl", "engines.json", "archive.txt", "queue.json")


def export_setup(dest):
    """Settings, watch list, history, engines and archive in one zip. Passwords (logins.dat) never."""
    n = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for f in EXPORT_FILES:
            src = os.path.join(BASE_DIR, f)
            if os.path.isfile(src):
                z.write(src, f)
                n += 1
        z.writestr("royalripper-setup.txt", "%s v%s setup export - %s\n" % (APP_NAME, VERSION, time.strftime("%Y-%m-%d %H:%M")))
    return n


def import_setup(src):
    """Restore an export_setup() zip (only the known files; the current ones are kept as .bak). -> names"""
    done = []
    with zipfile.ZipFile(src) as z:
        names = {os.path.basename(n): n for n in z.namelist()}
        if not any(f in names for f in EXPORT_FILES):
            raise RuntimeError("that isn't a %s setup file" % APP_NAME)
        for f in EXPORT_FILES:
            if f in names:
                target = os.path.join(BASE_DIR, f)
                if os.path.exists(target):
                    shutil.copy2(target, target + ".bak")
                with z.open(names[f]) as r, open(target, "wb") as w:
                    shutil.copyfileobj(r, w)
                done.append(f)
    return done


# ------------------------------------------------------------ 1.0.8: Royal Ripper updates and bug reports on GitHub
APP_REPO = "cookedagain/Royal-Ripper"
APP_REPO_URL = "https://github.com/" + APP_REPO
APP_ASSET = r"^(RoyalRipper|TasRip)-v[\d.]+\.zip$"  # the zip attached to each release
LAST_APP_CHECK_FILE = os.path.join(BIN_DIR, ".last-app-check")
APP_UPDATE_DIR = os.path.join(BIN_DIR, ".app-update")
PENDING_UPDATE_FILE = os.path.join(BIN_DIR, ".update-pending.json")
ROLLBACK_FLOOR = (1, 4, 0)  # oldest release "Install a different version" offers (module split + safe updates)
ROLLBACK_MARKER_NAME = "rollback.json"  # in APP_UPDATE_DIR: a staged OLDER tree that is the chosen target
ROLLBACK_BACKUP_SUFFIX = ".pre-rollback"  # settings.json.pre-rollback + ".version" beside it


def version_tuple(v):
    """'v1.0.10' -> (1, 0, 10); anything that isn't a version -> ()."""
    m = re.match(r"^\s*[vV]?(\d+(?:\.\d+)*)", v or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


# A checksum that ships with the same release only catches CORRUPTION (a broken upload,
# a bad mirror): whoever can replace the release zip on GitHub could replace the checksum
# file too. It is still worth checking - a silent bit-flip would otherwise install broken
# code - but it isn't proof of authenticity.
# TODO: sign releases with minisign (ship a public key constant in the app, check a
# .minisig file next to the zip). Not implemented yet.
def check_app_update():
    """Ask GitHub for the newest Royal Ripper release. With 'Get beta updates' on, betas
    (GitHub pre-releases, tagged with the plain next version number - no -beta suffix) count
    too and the highest one wins; drafts never do. OFF, only /releases/latest is asked.
    -> {"version", "zip", "page", "notes", "prerelease"} if it's newer than this one, else None."""
    want_beta = bool((load_settings() or {}).get("beta_updates"))
    if want_beta:
        rel, best = None, ()
        for r in gh_json(GITHUB_API + "/repos/" + APP_REPO + "/releases?per_page=20") or []:
            if r.get("draft"):
                continue  # a draft is the owner's staging copy; nobody else can download it
            t = version_tuple(r.get("tag_name") or "")
            if not t:
                continue
            if t > best or (t == best and rel is not None and rel.get("prerelease")
                            and not r.get("prerelease")):  # equal version: the stable wins
                rel, best = r, t
        if rel is None:
            return None
    else:
        rel = gh_json(GITHUB_API + "/repos/" + APP_REPO + "/releases/latest")
        if rel.get("draft") or rel.get("prerelease"):  # a proper stable is the only thing OFF offers
            return None
    tag = rel.get("tag_name") or ""
    if not version_tuple(tag) or version_tuple(tag) <= version_tuple(VERSION):
        return None
    asset = next((a for a in rel.get("assets") or [] if re.match(APP_ASSET, a.get("name") or "", re.I)), None)
    return {"version": tag.lstrip("vV"), "zip": asset.get("browser_download_url") if asset else None,
            "page": rel.get("html_url") or APP_REPO_URL + "/releases/latest", "notes": rel.get("body") or "",
            "prerelease": bool(rel.get("prerelease"))}


def _bat_path(p):
    return p.replace("%", "%%")  # a % in a folder name would otherwise be read as a variable


def rollback_releases(releases=None, current=None):
    """The list for Tools > 'Install a different version ...': stable releases only,
    newest first, the running version marked 'this one', and releases older than
    the v1.4.0 floor greyed 'too old to roll back to'. -> list of dicts:
    {"version", "zip", "page", "notes", "current", "too_old", "selectable", "why"}."""
    if releases is None:
        releases = gh_json(GITHUB_API + "/repos/" + APP_REPO + "/releases?per_page=100") or []
    now = version_tuple(current or VERSION)
    out = []
    for r in releases:
        if r.get("draft") or r.get("prerelease"):
            continue
        tag = r.get("tag_name") or ""
        v = version_tuple(tag)
        if not v:
            continue
        asset = next((a for a in r.get("assets") or [] if re.match(APP_ASSET, a.get("name") or "", re.I)), None)
        is_current = v == now
        too_old = v < ROLLBACK_FLOOR
        zip_url = asset.get("browser_download_url") if asset else None
        if is_current:
            why = "this one"
        elif too_old:
            why = "too old to roll back to"
        elif not zip_url:
            why = "no download in this release"
        else:
            why = ""
        out.append({"version": tag.lstrip("vV"), "zip": zip_url,
                    "page": r.get("html_url") or APP_REPO_URL + "/releases",
                    "notes": r.get("body") or "", "current": is_current,
                    "too_old": too_old, "selectable": not why, "why": why})
    out.sort(key=lambda r: version_tuple(r["version"]), reverse=True)
    return out


def prepare_app_update(info, log=print, rollback=False):
    """Download and unpack a release, then write the script that installs it once this window
    has closed: it waits for Royal Ripper to exit, copies the new files over the app folder
    (settings, archive, downloads and tools aren't in the zip, so they're kept) and runs
    "Update RoyalRipper.bat", which tidies old files, rebuilds the exe if used and restarts.
    rollback=True stages an older (or different) release instead: verified the same way,
    refusing anything below v1.4.0 or the running version, with settings.json backed up to
    settings.json.pre-rollback before the tree is staged. Windows only. -> path of the script."""
    if not info.get("zip"):
        raise RuntimeError("this release has no Royal Ripper zip attached")
    target = version_tuple(info.get("version") or "")
    if rollback:
        if target and target == version_tuple(VERSION):
            raise RuntimeError("v%s is the version you're running already - pick a different one."
                               % info.get("version"))
        if target and target < ROLLBACK_FLOOR:
            raise RuntimeError("v%s is too old to roll back to - roll-backs only go back to v%s."
                               % (info.get("version"), ".".join(str(x) for x in ROLLBACK_FLOOR)))
    shutil.rmtree(APP_UPDATE_DIR, ignore_errors=True)
    os.makedirs(APP_UPDATE_DIR, exist_ok=True)  # a leftover the sweep couldn't finish (the
    # failed copy's console was still open there) must not break the next attempt
    zpath = os.path.join(APP_UPDATE_DIR, "release.zip")
    log("Downloading Royal Ripper v%s ..." % info["version"])
    fetch(info["zip"], zpath, log)
    want = checksum_from_sumfile(info["zip"].rsplit("/", 1)[0] + "/SHA256SUMS.txt",
                                 os.path.basename(info["zip"]))
    if not want:
        raise RuntimeError("This release has no checksum, so it wasn't installed. Download it "
                           "by hand from %s if you trust it." % (APP_REPO_URL + "/releases/latest"))
    _sha_check(sha256_of(zpath), want, "the update zip")
    log("  The update zip is SHA-256 verified against the release's checksum file.")
    unpacked = os.path.join(APP_UPDATE_DIR, "new")
    with zipfile.ZipFile(zpath) as z:
        names = z.namelist()
        for n in names:
            if zip_member_parts(n) is None:  # never write outside the folder
                raise RuntimeError("the release zip has an unsafe path in it: %s" % n)
        entry = next((n for n in names if n == "royalripper.py"
                      or n.replace("\\", "/").endswith("/royalripper.py")), None)
        zver = ()
        if entry:
            m = re.search(r'^VERSION = "([\d.]+)"', z.read(entry).decode("utf-8", "replace"), re.M)
            zver = version_tuple(m.group(1)) if m else ()
        if rollback:
            if not zver:
                raise RuntimeError("the downloaded zip has no readable version")
            if zver == version_tuple(VERSION):
                raise RuntimeError("v%s is the version you're running already - pick a different one."
                                   % ".".join(str(x) for x in zver))
            if zver < ROLLBACK_FLOOR:
                raise RuntimeError("v%s is too old to roll back to - roll-backs only go back to v%s."
                                   % (".".join(str(x) for x in zver),
                                      ".".join(str(x) for x in ROLLBACK_FLOOR)))
            if target and zver != target:
                raise RuntimeError("the downloaded zip is v%s, not the v%s that was picked."
                                   % (".".join(str(x) for x in zver), info.get("version")))
            # the promise: a copy of the settings this newer version wrote, taken before
            # the older tree is staged - and its version recorded so the next forward
            # update can tell whether the backup is at least as new as it is
            if os.path.isfile(SETTINGS_FILE):
                backup = SETTINGS_FILE + ROLLBACK_BACKUP_SUFFIX
                shutil.copy2(SETTINGS_FILE, backup)
                with open(backup + ".version", "w", encoding="utf-8") as f:
                    f.write(VERSION)
                log("  Saved a copy of your settings to %s." % os.path.basename(backup))
        elif not zver or zver <= version_tuple(VERSION):
            raise RuntimeError("the downloaded zip isn't newer than this version")
        z.extractall(unpacked)
    found = glob.glob(os.path.join(unpacked, "royalripper.py")) + glob.glob(os.path.join(unpacked, "*", "royalripper.py"))
    if not found:
        raise RuntimeError("royalripper.py isn't in the release zip")
    src = os.path.dirname(found[0])
    pids = {os.getpid()}
    if getattr(sys, "frozen", False):
        pids.add(os.getppid())  # a one-file exe runs as two processes; the outer one holds the exe open
    script = os.path.join(APP_UPDATE_DIR, "install-update.bat")
    with open(script, "w", encoding="utf-8", newline="") as f:
        f.write(_install_script(src, info["version"], pids))
    # from here the update is "pending": if the copy is cut short (a power cut
    # mid-robocopy), the next start can tell an unfinished install from a
    # finished one and offer the same version again
    pending = {"version": info["version"]}
    if rollback:
        pending["rollback"] = True
        # the launcher's interrupted-copy rescue reads this: a staged OLDER tree is
        # only copied when this marker names it as the chosen target
        _save_json(os.path.join(APP_UPDATE_DIR, ROLLBACK_MARKER_NAME),
                   {"version": info["version"], "from": VERSION})
    _save_json(PENDING_UPDATE_FILE, pending)
    return script


def restore_rollback_settings(log=print, current=None):
    """The next forward update after a roll-back: if settings.json.pre-rollback is from a
    version at or above this one, put back the keys the older version dropped or reset
    (compared against the backup; a setting changed by hand on the older version is kept),
    then rename the backup to settings.json.pre-rollback.restored. -> True when a backup
    was resolved (and one plain line logged)."""
    backup = SETTINGS_FILE + ROLLBACK_BACKUP_SUFFIX
    version_path = backup + ".version"
    if not os.path.isfile(backup):
        return False
    try:
        with open(version_path, encoding="utf-8-sig") as f:
            from_version = f.read().strip()
    except OSError:
        return False
    if not version_tuple(from_version) or version_tuple(from_version) < version_tuple(current or VERSION):
        return False
    saved = _load_json(backup, None, shape=dict)
    if not isinstance(saved, dict):
        return False
    cur = _load_json(SETTINGS_FILE, {}, shape=dict)
    if not isinstance(cur, dict):
        cur = {}
    restored = []
    for k, bval in saved.items():
        if k not in DEFAULTS:
            continue  # a key this version doesn't know either
        if isinstance(DEFAULTS[k], bool):
            if not isinstance(bval, bool):
                continue
        elif isinstance(bval, bool) or not isinstance(bval, (str, int, float)):
            continue
        else:
            bval = str(bval)
        if k not in cur:
            cur[k] = bval
            restored.append(k)
        elif cur[k] == DEFAULTS[k] and bval != DEFAULTS[k] and cur[k] != bval:
            cur[k] = bval  # the older version reset it to the default: put the user's choice back
            restored.append(k)
    if restored:
        try:
            write_atomic(SETTINGS_FILE, json.dumps(cur, indent=2))
        except OSError:
            pass
    restored_path = backup + ".restored"
    try:
        if os.path.exists(restored_path):
            os.remove(restored_path)
        os.replace(backup, restored_path)
        if os.path.isfile(version_path):
            if os.path.exists(restored_path + ".version"):
                os.remove(restored_path + ".version")
            os.replace(version_path, restored_path + ".version")
    except OSError:
        pass
    if restored:
        log("Your settings from v%s are back - restored %d that the older version had reset or dropped."
            % (from_version, len(restored)))
    else:
        log("Your settings from v%s are in step with this version - the roll-back backup is kept as %s."
            % (from_version, os.path.basename(restored_path)))
    return True


def _install_script(src, version, pids=()):
    """The bat that installs a prepared update once the app has closed: wait
    for the given pids to exit, robocopy the new files over the install
    folder, then start "Update RoyalRipper.bat". A copy that can't finish (a
    file locked, the disk full) says so in plain words and leaves the old
    install alone - robocopy is re-runnable, so the next attempt finishes it.
    Tests pass no pids to run it at once."""
    wait = "".join(':wait%d\r\ntasklist /fi "PID eq %d" 2>nul | find " %d " >nul\r\n'
                   'if not errorlevel 1 (timeout /t 1 /nobreak >nul & goto wait%d)\r\n' % (p, p, p, p) for p in pids)
    return ("@echo off\r\ntitle %s update to v%s\r\necho Installing %s v%s - waiting for %s to close ...\r\n"
            % (APP_NAME, version, APP_NAME, version, APP_NAME) + wait +
            'robocopy "%s" "%s" /E /R:5 /W:2 /NFL /NDL /NJH /NJS /NP >nul\r\n'
            "if errorlevel 8 goto failed\r\n"
            'cd /d "%s"\r\n'
            'start "" cmd /c call "%s"\r\n'
            "exit /b 0\r\n"
            ":failed\r\n"
            "echo.\r\necho Couldn't copy the new files into the %s folder (is a file open somewhere?).\r\n"
            "echo Your settings and downloads are untouched. Get the zip from the releases page instead:\r\n"
            "echo %s/releases/latest\r\npause\r\nexit /b 1\r\n"
            % (_bat_path(src), _bat_path(BASE_DIR), _bat_path(BASE_DIR),
               _bat_path(os.path.join(BASE_DIR, "Update RoyalRipper.bat")), APP_NAME, APP_REPO_URL))


def _staged_version():
    """The VERSION literal in the staged tree's entry module (the same two
    shapes prepare globs), or None when there is no readable one."""
    unpacked = os.path.join(APP_UPDATE_DIR, "new")
    for cand in [os.path.join(unpacked, "royalripper.py")] + \
            glob.glob(os.path.join(unpacked, "*", "royalripper.py")):
        if os.path.isfile(cand):
            try:
                with open(cand, encoding="utf-8") as f:
                    m = re.search(r'^VERSION = "([\d.]+)"', f.read(), re.M)
            except OSError:
                return None
            return m.group(1) if m else None
    return None


def finish_pending_update(log=print):
    """Resolve the marker prepare_app_update leaves, at the next start. If
    this version is the marker's target, the copy finished: marker and
    staging go, one plain line. If the install is older, the copy was cut
    short (a power cut mid-robocopy): the marker stays so the update is
    offered again, and one plain line says so. A marker older than this
    install is stale and goes without a word. An install updated FROM 1.4.1
    leaves no marker at all (that prepare predates it): its staged tree
    alone says the copy just finished when the staged VERSION is this one."""
    info = _load_json(PENDING_UPDATE_FILE, {}) or {}
    target = version_tuple(info.get("version") or "")
    if not target:
        if os.path.isfile(PENDING_UPDATE_FILE):
            try:
                os.remove(PENDING_UPDATE_FILE)   # unreadable: don't nag about it forever
            except OSError:
                pass
            return
        staged = _staged_version()
        if staged and version_tuple(staged) == version_tuple(VERSION):
            shutil.rmtree(APP_UPDATE_DIR, ignore_errors=True)  # the copy made it here whole
            log("The update to v%s finished." % VERSION)
        return
    if version_tuple(VERSION) > target:
        try:
            os.remove(PENDING_UPDATE_FILE)
        except OSError:
            pass
        return   # stale: this install is already newer than the pending update
    if version_tuple(VERSION) < target:
        log("The last update to v%s didn't finish installing - Royal Ripper will offer it "
            "again." % info["version"])
        return
    try:
        os.remove(PENDING_UPDATE_FILE)
    except OSError:
        pass
    shutil.rmtree(APP_UPDATE_DIR, ignore_errors=True)  # the staging is no longer needed
    if info.get("rollback"):
        log("The roll-back to v%s finished." % info["version"])
    else:
        log("The update to v%s finished." % info["version"])


# ------------------------------------------------------------ app updates and migration
OLD_NAMES = ("TasRip", "MediaRipper")


def migrate_old_install(log=print):
    """First start: copy settings, archive, engines and tools from an old TasRip or MediaRipper folder
    next to this one, so nothing has to be set up or downloaded again. -> list of what was copied"""
    if os.path.isfile(SETTINGS_FILE):
        return []
    parent = os.path.dirname(BASE_DIR)
    try:
        candidates = [os.path.join(parent, d) for d in os.listdir(parent)
                      if d.lower().startswith(tuple(n.lower() for n in OLD_NAMES))]
    except OSError:
        return []
    candidates = [c for c in candidates if os.path.isfile(os.path.join(c, "settings.json"))
                  and os.path.abspath(c) != os.path.abspath(BASE_DIR)]
    if not candidates:
        return []
    old = max(candidates, key=lambda c: os.path.getmtime(os.path.join(c, "settings.json")))
    copied = []
    for name in ("settings.json", "archive.txt", "engines.json", "history.jsonl", "watchlist.json",
                 "queue.json", "logins.dat"):
        src = os.path.join(old, name)
        if os.path.isfile(src) and not os.path.exists(os.path.join(BASE_DIR, name)):
            shutil.copy2(src, os.path.join(BASE_DIR, name))
            copied.append(name)
    os.makedirs(BIN_DIR, exist_ok=True)
    for tool in ("yt-dlp", "ffmpeg", "ffprobe", "N_m3u8DL-RE", "aria2c"):
        src = os.path.join(old, "bin", tool + EXE)
        if os.path.isfile(src) and not os.path.exists(os.path.join(BIN_DIR, tool + EXE)):
            shutil.copy2(src, os.path.join(BIN_DIR, tool + EXE))
            copied.append(tool)
    for folder in ("engines", "streamlink"):
        src = os.path.join(old, "bin", folder)
        if os.path.isdir(src) and not os.path.exists(os.path.join(BIN_DIR, folder)):
            shutil.copytree(src, os.path.join(BIN_DIR, folder))
            copied.append(folder)
    if copied:
        log("Brought across from %s: %s" % (os.path.basename(old), ", ".join(copied)))
    return copied


def headless_update(full=False, log=print):
    """Update.bat: fetch missing tools, update yt-dlp, and (full) reinstall every helper tool."""
    os.makedirs(BIN_DIR, exist_ok=True)
    remove_retired_tools(log)
    migrate_old_install(log)
    if _install_check_due():
        log("Checking the installation (first run of v%s) ..." % VERSION)
        try:
            install_selfcheck(log)
        except Exception as e:
            log("The install check couldn't finish: %s" % e)
    restore_rollback_settings(MIGRATION_NOTES.append)  # after a roll-back: bring newer settings back
    s = load_settings()
    while MIGRATION_NOTES:  # one-time settings migrations this version applied on first start
        log(MIGRATION_NOTES.pop(0))
    ripper.paths.set_use_nightly(s.get("nightly"))
    ripper.net.set_use_system_certs(s.get("syscerts"))
    ripper.net.set_doh_fallback(s.get("doh_fallback", True))  # Work around blocked DNS
    ripper.net.set_doh_log(log)
    ripper.saver.set_save_log(log)
    for label, name, fn in SETUP_TOOLS:
        if name == "yt-dlp" or (tool_path(name) and not full):
            continue
        try:
            getattr(ripper.tools, fn)(log)
        except Exception as e:
            log("Couldn't get %s: %s" % (label, e))
    try:
        ensure_engines(log)
    except Exception as e:
        log("Couldn't get the site engines: %s" % e)
    exe = tool_path("yt-dlp")
    try:
        if not exe:
            install_ytdlp(log)
        else:
            log("Updating yt-dlp (%s) ..." % ("nightly" if ripper.paths.USE_NIGHTLY else "stable"))
            cmd = [exe, "--update-to", "nightly" if ripper.paths.USE_NIGHTLY else "stable"]
            r = subprocess.run(cmd + tls_args(), capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=600, creationflags=NO_WINDOW)
            text = (r.stdout + r.stderr).strip()
            if r.returncode != 0 and "CERTIFICATE_VERIFY_FAILED" in text and not ripper.net.USE_SYSTEM_CERTS:
                log("Security check blocked (antivirus HTTPS scanning?) - retrying with Windows' certificate checks ...")
                ripper.net.set_use_system_certs(True)
                r = subprocess.run(cmd + tls_args(), capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   timeout=600, creationflags=NO_WINDOW)
                text = (r.stdout + r.stderr).strip()
            for line in text.splitlines()[-3:]:
                log("  " + line)
        write_stamp(LAST_UPDATE_FILE)
    except Exception as e:
        log("Couldn't update yt-dlp: %s" % e)
    install_extras(log, force=True) if not full else None
    if full and IS_WIN:
        for label, name, fn in EXTRA_TOOLS:
            try:
                getattr(ripper.tools, fn)(log)
            except Exception as e:
                log("Couldn't get %s: %s" % (label, e))
    for label, name, _ in SETUP_TOOLS + EXTRA_TOOLS:
        log("  %-12s %s" % (label, "ok" if tool_path(name) else "MISSING"))


# ------------------------------------------------------------ 1.4.0: stale-module pruning (the MANIFEST)
def prune_stale_modules(log=lambda t: None):
    """Delete ripper/*.py files (and their __pycache__ entries) that this version
    doesn't ship, per ripper/MANIFEST.txt - what an update over an older layout
    leaves behind. Never touches anything outside ripper/. -> what was removed."""
    pkg = os.path.dirname(os.path.abspath(__file__))
    manifest = os.path.join(pkg, "MANIFEST.txt")
    if not os.path.isfile(manifest):
        return []  # no manifest (a hand-copied ripper/): prune nothing rather than guess
    with open(manifest, encoding="utf-8") as f:
        keep = set()
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                keep.add(line.replace("\\", "/"))
    removed = []

    def rel_of(p):
        return os.path.relpath(p, pkg).replace("\\", "/")

    for dirpath, dirnames, filenames in os.walk(pkg):
        for fn in filenames:
            rel = rel_of(os.path.join(dirpath, fn))
            if rel == "MANIFEST.txt" or not fn.endswith(".py"):
                continue
            if rel not in keep:
                try:
                    os.remove(os.path.join(dirpath, fn))
                    removed.append(rel)
                except OSError as e:
                    log("Couldn't remove the stale module %s (%s)" % (rel, e))
        # __pycache__ entries whose .py is gone (a stale module's cached bytecode)
        cache = os.path.join(dirpath, "__pycache__")
        if os.path.isdir(cache):
            for fn in os.listdir(cache):
                stem = fn.split(".", 1)[0] + ".py"
                if not os.path.isfile(os.path.join(dirpath, stem)):
                    try:
                        os.remove(os.path.join(cache, fn))
                        removed.append(rel_of(os.path.join(cache, fn)))
                    except OSError:
                        pass
            try:
                if not os.listdir(cache):
                    os.rmdir(cache)
            except OSError:
                pass
    if removed:
        log("Removed stale modules left by an older version: %s" % ", ".join(sorted(removed)))
    return removed


# ------------------------------------------------------------ 1.1.7: install self-check
# A botched unzip, an over-eager antivirus or a launcher left over from an older version can
# leave an install that starts but misbehaves. On the first start of every new version (and
# any time from Tools > Check the installation) the app looks the install over and repairs
# what it can, so an update that went sideways fixes itself instead of misbehaving.

INSTALL_CHECK_FILE = os.path.join(BIN_DIR, ".install-check.json")
BAT_MARKER_RE = re.compile(r"RoyalRipper-bat-version:\s*([\d.]+)")
APP_BATS = ("RoyalRipper.bat", "Update RoyalRipper.bat")
# Files the release zip puts on disk; a missing or empty one means the install is broken.
# (The AV-fix script ships beside the zip as a release asset: its Defender commands tripped
# one antivirus's own heuristic when it rode inside the archive.)
SHIPPED_FILES = ("RoyalRipper.bat", "Update RoyalRipper.bat",
                 "ripper/MANIFEST.txt",
                 "bin/yt-dlp-plugins/sbsfix2026/source.json",
                 "bin/yt-dlp-plugins/sbsfix2026/yt_dlp_plugins/extractor/sbsfix.py")
def _install_check_due():
    return _load_json(INSTALL_CHECK_FILE, {}).get("last") != VERSION


def _restore_bat(name, log, base):
    """Replace a launcher that's older than the app (or gone) with this version's own,
    downloaded from this release's tag. -> True if the launcher is now current."""
    url = "https://raw.githubusercontent.com/%s/v%s/%s" % (APP_REPO, VERSION,
                                                           name.replace(" ", "%20"))
    tmp = os.path.join(base, name + ".new")
    try:
        fetch(url, tmp, log)
        with open(tmp, encoding="utf-8", errors="replace") as f:
            m = BAT_MARKER_RE.search(f.read())
        if not m or version_tuple(m.group(1)) != version_tuple(VERSION):
            raise RuntimeError("it isn't the v%s launcher" % VERSION)
        try:
            os.replace(os.path.join(base, name), os.path.join(base, name + ".bak"))
            log("  %s was from an older version - replaced it (the old one is %s)."
                % (name, name + ".bak"))
        except OSError:
            log("  %s was missing - restored it from the release." % name)
        os.replace(tmp, os.path.join(base, name))
        return True
    except Exception as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        log("  couldn't replace %s: %s" % (name, e))
        return False


def _restore_shipped(missing, log, base):
    """Re-fetch files that ship in the release zip (the SBS plugin, launchers)
    from this version's own release, SHA-verified the same way an update is."""
    try:
        rel = gh_json(GITHUB_API + "/repos/" + APP_REPO + "/releases/tags/v" + VERSION)
        assets = {a.get("name") or "": a.get("browser_download_url") or ""
                  for a in rel.get("assets") or []}
        zip_url = next((u for n, u in assets.items() if re.match(APP_ASSET, n, re.I)), "")
    except Exception as e:
        log("  couldn't reach the v%s release to restore them: %s" % (VERSION, e))
        return
    if not zip_url:
        log("  the v%s release has no zip attached, so they can't be restored automatically."
            % VERSION)
        return
    work = os.path.join(APP_UPDATE_DIR, "selfcheck")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    zpath = os.path.join(work, "release.zip")
    try:
        log("  fetching the v%s release zip to restore them ..." % VERSION)
        fetch(zip_url, zpath, log)
        want = checksum_from_sumfile(assets.get("SHA256SUMS.txt", ""), os.path.basename(zip_url))
        if not want:
            log("  couldn't verify the missing files: the release has no readable SHA256SUMS.txt "
                "checksum - not restored.")
            return
        _sha_check(sha256_of(zpath), want, "the release zip")
        with zipfile.ZipFile(zpath) as z:
            names = z.namelist()
            for rel_path in missing:
                member = "RoyalRipper/" + rel_path
                if member not in names:
                    cand = [n for n in names if n.replace("\\", "/").endswith("/" + rel_path)]
                    if not cand:
                        log("  %s isn't in the release zip - skipping it." % rel_path)
                        continue
                    member = cand[0]
                dest = os.path.join(base, *rel_path.split("/"))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with z.open(member) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                log("  restored %s from the release zip." % rel_path)
    except Exception as e:
        log("  couldn't restore the missing files: %s" % e)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def install_selfcheck(log=lambda t: None, base=None):
    """Look the installation over and fix what a botched unzip, an antivirus or an old
    launcher leaves behind. -> the list of things it found and did."""
    base = base or BASE_DIR
    found = []

    def note(t):
        found.append(t)
        log(t)

    if not IS_WIN:
        return found

    # state files a half-finished save left unparseable: keep the old bytes, start fresh
    for fname, label in (("settings.json", "Settings"), ("queue.json", "The queue"),
                         ("engines.json", "The engine list")):
        path = os.path.join(base, fname)
        try:
            # utf-8-sig like _load_json: a BOM from an outside editor or PowerShell
            # must not make a perfectly good file look broken
            with open(path, encoding="utf-8-sig") as f:
                json.load(f)
            continue
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            pass
        try:
            os.replace(path, path + ".broken")
            note("%s didn't parse any more - kept it as %s and starting a fresh one."
                 % (label, fname + ".broken"))
        except OSError:
            note("%s didn't parse any more, but the file couldn't be moved aside." % label)

    # 0-byte tool stubs: an empty file makes every later check believe the tool is there
    for _label, name, _fn in SETUP_TOOLS + EXTRA_TOOLS:
        stub = os.path.join(base, "bin", name + EXE)
        try:
            if os.path.isfile(stub) and os.path.getsize(stub) == 0:
                os.remove(stub)
                note("%s was a 0-byte stub - deleted, so it gets downloaded again." % name)
        except OSError:
            pass

    def shipped_ok(rel):
        p = os.path.join(base, *rel.split("/"))
        try:
            return os.path.isfile(p) and os.path.getsize(p) > 0
        except OSError:
            return False

    stale, missing = [], []
    for bat in APP_BATS:
        if not shipped_ok(bat):
            missing.append(bat)
            continue
        with open(os.path.join(base, bat), encoding="utf-8", errors="replace") as f:
            m = BAT_MARKER_RE.search(f.read())
        v = m.group(1) if m else ""
        if not v or version_tuple(v) < version_tuple(VERSION):
            stale.append(bat)
    missing += [f for f in SHIPPED_FILES if f not in APP_BATS and not shipped_ok(f)]

    if stale or missing:
        note("The installation needed attention:")
        for bat in sorted(set(stale) | {b for b in missing if b in APP_BATS}):
            if _restore_bat(bat, log, base):
                missing = [f for f in missing if f != bat]
        if missing:
            _restore_shipped(missing, log, base)
        still = [f for f in SHIPPED_FILES if not shipped_ok(f)]
        if still:
            note("  still missing: %s - unzip the release zip over the folder to replace them."
                 % ", ".join(still))
    if not found:
        log("The installation looks complete (v%s)." % VERSION)

    # the engine list is gone (fresh install or just reset): put the default site->engine
    # mapping back. The map is just names - whether each engine file actually exists is
    # checked when it's used, so this must happen even when nothing is downloaded yet
    # (a later download or a hand-supplied exe then gets picked up).
    if not os.path.isfile(os.path.join(base, "engines.json")):
        try:
            write_atomic(os.path.join(base, "engines.json"),
                         json.dumps(DEFAULT_ENGINES, indent=2, sort_keys=True))
            if DEFAULT_ENGINES:
                log("Restored the default engine list (%s)." % ", ".join(sorted(DEFAULT_ENGINES.values())))
        except OSError:
            pass

    try:
        ensure_engines(log, engines_dir=os.path.join(base, "bin", "engines"))
    except Exception as e:
        note("  the site engines couldn't be set up: %s" % e)

    _save_json(INSTALL_CHECK_FILE, {"last": VERSION})
    return found
