# Releasing — from green `split` to a published GitHub release

No release publishes without the owner's explicit approval. The short version:
merge, tag, build from the tag, scan, upload, publish.

1. **Merge `split` into `main`** after the owner approves the step report
   (suite/pyflakes/kwarg/GUI-smoke/imports green on 3.14 and 3.12, tree clean).
2. **Tag** the merge commit `v1.4.0` (matching the `VERSION = "1.4.0"` literal in
   `royalripper.py` — the updater regex-reads that line from the zip).
3. **Build the release zip from the tagged commit**: `python tools/make_release.py`
   run in a clean checkout of the tag. It:
   - builds the zip from the **explicit ship list** — core files (royalripper.py, both
     launchers, build_exe.bat, README.md, SECURITY.md, .gitignore, bin/engines/README.txt),
     every `ripper/*.py` listed in `ripper/MANIFEST.txt`, and the bundled plugins —
     refusing BOM'd / bare-LF / no-`@echo off` launchers and stamping the two launcher
     bats' `rem RoyalRipper-bat-version: <VERSION>` markers;
   - writes `SHA256SUMS.txt` (`<sha256>  RoyalRipper-v<VERSION>.zip`).
   RoyalRipper-AV-fix.bat ships **beside** the zip, not inside it (its Defender commands
   tripped an antivirus heuristic from inside an archive), so it is not in the ship list.
4. **VirusTotal-scan the exact zip** that will ship; the README's VT line must point at
   that exact file (re-run the scan if you rebuild for any reason — a rebuild changes
   the hash). Put the zip's real SHA-256 into `SHA256SUMS.txt` (make_release already
   wrote it — verify it matches the file you upload, byte-for-byte).
5. **Upload to the GitHub release** for the tag: the zip, `SHA256SUMS.txt`, and
   `RoyalRipper-AV-fix.bat` as three separate assets. The in-app updater only
   downloads the zip (and checks it against SHA256SUMS.txt), so all three must be on
   the same release page.
6. **Publish.** Then verify from a released 1.3.x install: the in-app updater offers
   the new version, downloads, verifies the SHA-256, installs, prunes retired modules
   via the MANIFEST, and stamps the launcher bats (the rehearsal checks a–i in
   docs/NOTES-tvnz-threenow.md are the checklist for this).

## What must already be true before step 1

- `VERSION = "..."` in `royalripper.py` says the new version; `ripper/paths.py` agrees
  (a test enforces this).
- README.md has a "New in <version>" section (newest first) and the History line.
- The launcher bats are BOM-free, `@echo off`, CRLF (tests/suite_release.py enforces
  this on the repo files, the zip, and after stamping).
- `ripper/MANIFEST.txt` matches the tree (drift guard in SplitGuards).
