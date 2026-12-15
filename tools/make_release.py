"""Build the release zip and its SHA256SUMS.txt.

    python tools/make_release.py [output-folder]

The zip's contents are an EXPLICIT list, not a tree sweep, so nothing rides along by
accident (the v1.3.2 zip that real users' updaters verify is the shape this mirrors):

  - royalripper.py, the two launchers, build_exe.bat, README.md, SECURITY.md,
    .gitignore, bin/engines/README.txt          (CORE_FILES, below)
  - ripper/ - every module named in ripper/MANIFEST.txt (the prune list IS the
    ship list: anything the MANIFEST forgot would be deleted on the user's PC)
  - the bundled yt-dlp plugins                  (BUNDLED_PLUGINS, below)
  - ripper/update.SHIPPED_FILES must all be aboard (checked, not added - keep the
    two lists in step on purpose so the self-check can never demand a stray file)

Deliberately NOT in the zip: tests/, docs/, AGENTS.md, CLAUDE.md, .github, this
tools/ folder - and RoyalRipper-AV-fix.bat, which ships BESIDE the zip as a
release asset (its Defender commands tripped one antivirus's own heuristic when
it rode inside the archive).

The launcher bats are stamped to this version's `rem RoyalRipper-bat-version:`
marker in the staged copy if the repo copy is behind, so the zip always carries
current launchers. Everything is written BOM-free with CRLF endings: a bat saved
with a UTF-8 BOM stops cmd from running its `@echo off` (the release-prep edit
that introduced one in 0987caf is why this check exists).
"""
import hashlib
import os
import re
import sys
import zipfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PREFIX = "RoyalRipper"

CORE_FILES = (
    "royalripper.py",
    "RoyalRipper.bat",
    "Update RoyalRipper.bat",
    "build_exe.bat",
    "README.md",
    "SECURITY.md",
    ".gitignore",
    "bin/engines/README.txt",
)

# The plugins the app ships and updates as its own (the store installs others
# beside them). Explicit, so a new bundled plugin is a deliberate edit here.
BUNDLED_PLUGINS = (
    "bin/yt-dlp-plugins/sbsfix2026/source.json",
    "bin/yt-dlp-plugins/sbsfix2026/yt_dlp_plugins/extractor/sbsfix.py",
    "bin/yt-dlp-plugins/tackons2026/source.json",
    "bin/yt-dlp-plugins/tackons2026/yt_dlp_plugins/extractor/maoriplus.py",
    "bin/yt-dlp-plugins/tackons2026/yt_dlp_plugins/extractor/news24.py",
    "bin/yt-dlp-plugins/tackons2026/yt_dlp_plugins/extractor/nzonscreen.py",
)

BAT_MARKER_RE = re.compile(r"^(rem RoyalRipper-bat-version: ).*$", re.M)


def version_of(src_text):
    m = re.search(r'^VERSION = "([\d.]+)"', src_text, re.M)
    if not m:
        raise RuntimeError("royalripper.py carries no VERSION line")
    return m.group(1)


def manifest_modules():
    """Every ripper module the MANIFEST ships, as repo-relative paths (ripper/...)."""
    with open(os.path.join(BASE, "ripper", "MANIFEST.txt"), encoding="utf-8") as f:
        listed = [l.strip().replace("\\", "/") for l in f
                  if l.strip() and not l.strip().startswith("#")]
    return ["ripper/" + rel for rel in listed]


def release_files():
    """The full, explicit ship list as repo-relative paths (no prefix)."""
    files = list(CORE_FILES) + manifest_modules() + list(BUNDLED_PLUGINS)
    missing = [f for f in files if not os.path.isfile(os.path.join(BASE, f.replace("/", os.sep)))]
    if missing:
        raise RuntimeError("the ship list names files the tree doesn't have: %s" % missing)
    if BASE not in sys.path:
        sys.path.insert(0, BASE)
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "ripper_update_for_release", os.path.join(BASE, "ripper", "update.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
        strays = [f for f in mod.SHIPPED_FILES if f not in files]
        if strays:
            raise RuntimeError("SHIPPED_FILES names files the release zip won't carry: %s" % strays)
    finally:
        sys.modules.pop(spec.name, None)
    return files


def _zip_dirs_for(files):
    """Directory entries for every folder a git-archive-shaped zip carries."""
    dirs = set()
    for f in files:
        parts = f.split("/")
        for i in range(1, len(parts)):
            dirs.add("/".join(parts[:i]))
    return sorted(dirs)


def _stage_and_stamp(src_rel):
    """The staged bytes of one ship file, with launcher bats stamped to VERSION."""
    with open(os.path.join(BASE, src_rel.replace("/", os.sep)), "rb") as f:
        raw = f.read()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise RuntimeError("%s ships with a UTF-8 BOM - cmd can't run its @echo off" % src_rel)
    if src_rel.endswith(".bat"):
        text = raw.decode("ascii")  # the launchers are ASCII; anything else fails loudly here
        if "\n" in text.replace("\r\n", ""):
            raise RuntimeError("%s carries a bare LF - bats need CRLF" % src_rel)
        if not text.startswith("@echo off"):
            raise RuntimeError("%s doesn't start with @echo off" % src_rel)
        if src_rel in ("RoyalRipper.bat", "Update RoyalRipper.bat"):  # the launchers carry markers
            with open(os.path.join(BASE, "royalripper.py"), "rb") as f:
                version = version_of(f.read().decode("ascii"))
            marker = "rem RoyalRipper-bat-version: %s" % version
            if marker not in text:
                if "RoyalRipper-bat-version:" in text:  # stale marker: stamp it current
                    text = BAT_MARKER_RE.sub(lambda m: m.group(1) + version, text, count=1)
                else:
                    raise RuntimeError("%s carries no bat-version marker to stamp" % src_rel)
                raw = text.encode("ascii")
    return raw


def make_release(outdir=None, log=lambda t: None):
    """Build RoyalRipper-v<VERSION>.zip + SHA256SUMS.txt into outdir (default logs/rel/)
    -> (zip_path, sums_path)."""
    files = release_files()
    with open(os.path.join(BASE, "royalripper.py"), encoding="utf-8-sig") as f:
        version = version_of(f.read())
    outdir = outdir or os.path.join(BASE, "logs", "rel" + version.replace(".", ""))
    os.makedirs(outdir, exist_ok=True)
    zip_path = os.path.join(outdir, "%s-v%s.zip" % (PREFIX, version))
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("%s/" % PREFIX, b"")  # the root entry a git-archive zip carries
        for d in _zip_dirs_for(files):
            z.writestr("%s/%s/" % (PREFIX, d), b"")
        for rel in files:
            z.writestr("%s/%s" % (PREFIX, rel), _stage_and_stamp(rel))
    log("wrote %s (%d files)" % (zip_path, len(files)))
    with open(zip_path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    sums_path = os.path.join(outdir, "SHA256SUMS.txt")
    with open(sums_path, "w", encoding="ascii", newline="\n") as f:
        f.write("%s  %s\n" % (digest, os.path.basename(zip_path)))
    log("wrote %s" % sums_path)
    return zip_path, sums_path


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else None
    zp, sp = make_release(out, print)
    with open(zp, "rb") as f:
        print("sha256:", hashlib.sha256(f.read()).hexdigest())
