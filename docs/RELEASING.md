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

   The scan goes through the VirusTotal API v3, using the key in the `VT_API_KEY`
   environment variable (set it in the environment before starting; never commit or
   paste it anywhere, and keep it out of logs — it is a secret). No browser
   automation, no reCAPTCHA workarounds, no temp branches — the in-browser method
   used through the 1.4.4 release is retired (anonymous browser uploads started
   demanding a reCAPTCHA).

   The flow is upload, then poll the analysis:

   ```python
   import hashlib, json, os, time, urllib.error, urllib.request, uuid

   ZIP = r"logs\rel144\RoyalRipper-v1.4.4.zip"   # the exact file that ships
   KEY = os.environ["VT_API_KEY"]

   def call(method, url, data=None, ctype=None):
       req = urllib.request.Request(url, data=data, method=method,
                                    headers={"x-apikey": KEY})
       if ctype:
           req.add_header("Content-Type", ctype)
       with urllib.request.urlopen(req, timeout=60) as resp:
           return json.loads(resp.read())

   sha = hashlib.sha256(open(ZIP, "rb").read()).hexdigest()
   boundary = uuid.uuid4().hex
   with open(ZIP, "rb") as f:
       body = (("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
                "Content-Type: application/zip\r\n\r\n" % (boundary, os.path.basename(ZIP)))
               .encode() + f.read() + ("\r\n--%s--\r\n" % boundary).encode())
   print("upload:", call("POST", "https://www.virustotal.com/api/v3/files", body,
                         "multipart/form-data; boundary=" + boundary)["data"]["id"])

   while True:  # a file VT already has answers at once; a new one 404s until done
       try:
           info = call("GET", "https://www.virustotal.com/api/v3/files/" + sha)
           if info["data"]["attributes"]["status"] == "completed":
               break
       except urllib.error.HTTPError as e:
           if e.code != 404:
               raise
       time.sleep(15)

   stats = info["data"]["attributes"]["last_analysis_stats"]
   assert stats["malicious"] == 0 and stats["suspicious"] == 0, stats
   print("0 of %d security vendors flagged this file" % sum(stats.values()))
   print("https://www.virustotal.com/gui/file/" + sha)
   ```

   - A file VT has already seen (same SHA-256) needs no upload at all — the poll
     answers immediately with the stored analysis.
   - The free key's quotas (4 requests/min, 500/day, 32 MB per file) are far above
     what one release zip needs; 15 s between polls is well inside them.
   - Record the "0 of N security vendors flagged this file" line and the
     `gui/file/<sha256>` permalink in NOTES, then point README line 3 at it.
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
