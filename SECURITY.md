# Security notes

This page describes what Royal Ripper puts on your PC, how it verifies what it
downloads, and what it deliberately leaves alone. It is written for people who
want to check those claims themselves - every file and registry path named below
can be opened and inspected.

## What Royal Ripper touches

- Its own program folder (the app, `bin\` for its helper tools, its logs).
- `%APPDATA%\RoyalRipper` for settings, and the folder you choose for downloads.
- Your Firefox profile, **read-only**, to reuse your site cookies for sign-in
  (never modified, never uploaded anywhere).
- Nothing else: no Windows services, no scheduled tasks, no firewall rules, no
  Defen­der exclusions, and no registry changes (a few keys are only ever *read*).

## Network traffic

- All HTTP(S) requests use Python's default TLS certificate verification. HTTPS
  is never downgraded, and certificate errors are reported to you instead of
  being ignored.
- Royal Ripper talks to the sites it rips from (7plus, 9Now, ABC iView, SBS,
  10, ...) and to the download sources listed below. It sends no telemetry and
  collects no analytics.
- Per-site proxies you configure are your own; proxy logins are masked in logs
  (`scrub()` removes `user:password`, `--username`/`--password` values and email
  addresses before anything is written to a log or shown on screen).

## Downloaded tools and how each is verified

Helper tools are fetched on demand into `bin\` from their official publishers.
Where the publisher publishes a checksum, the download is checked against it
before use; a mismatch stops the install.

| Tool | Downloaded from | Verified against |
| --- | --- | --- |
| yt-dlp | `github.com/yt-dlp/yt-dlp` releases (nightly fallback) | publisher's `SHA2-256SUMS` |
| ffmpeg / ffprobe | BtbN builds on GitHub; gyan.dev as backup | publisher's `checksums.sha256` / `.sha256` sidecar |
| N_m3u8DL-RE | `github.com/nilaoda/N_m3u8DL-RE` releases | HTTPS + GitHub repo (no published checksums) |
| aria2c | `github.com/aria2/aria2` releases | HTTPS + GitHub repo (no published checksums) |
| Streamlink | `github.com/streamlink/windows-builds` releases | HTTPS + GitHub repo (no published checksums) |
| SubtitleEdit | `github.com/SubtitleEdit/subtitleedit` releases | HTTPS + GitHub repo (no published checksums) |
| 7zr.exe | `github.com/ip7z/7zip` release **26.04** | SHA-256 pinned in the source (`SEVENZIP_SHA256`) |
| MKVToolNix | `mkvtoolnix.download` | publisher's `sha256sums.txt` for that release |

The app's own update zip is checked against the `SHA256SUMS.txt` published with
each release when present.

**Why some rows have no checksum:** those publishers simply don't publish one
(any hash we printed would be ours, not theirs). For those the download comes
from the publisher's own HTTPS domain or GitHub repo, over a verified TLS
connection, and the resolved SHA-256 is written to the log so you can compare it
yourself if you wish.

## Python dependencies

Where Royal Ripper builds Python tooling (the PyInstaller build environment and
the pywidevine DRM environment), every package is installed with
`pip --require-hashes` against a pinned requirements list embedded in the source
(`_PYINSTALLER_PINS`, `_PYWIDEVINE_PINS`). A swapped or tampered copy of any
dependency fails the install instead of silently being used. On systems where a
pinned wheel can't be used, the plain (unverified) install is used and logged.

## Keys and credentials

- Site sign-ins (7plus) are read from Firefox's cookie file, read-only.
- DRM keys fetched during a download are written to `widevine-keys.txt` inside
  that download's working folder (`.tasrip-work\<title>\` in your download
  directory) **in plain text** so the download can be resumed with the same
  keys. Delete the file any time; it is only a convenience cache and holds keys
  for that one title only.
- When you sign in to a site from the app, the `--username`/`--password` values
  are passed to yt-dlp through a temporary config file (never on the command
  line, so other local users can't read them from the process list), and that
  file is deleted after use; leftovers older than 48 hours are swept.
- Installing a third-party yt-dlp plugin asks first - plugins run inside
  yt-dlp with your cookies, so they are shown to you with that warning.
  (Updating an already-installed one re-uses your earlier approval.)

## Known limitations

- The four tools marked "no published checksums" above are trusted by transport
  (HTTPS to the publisher's domain) rather than by hash.
- `construct` (a pywidevine dependency) exists only as a source distribution, so
  pip builds it locally. The sdist itself is hash-pinned, but pip's build
  isolation pulls the build-time tools it needs from PyPI without hashes.
- `open_url` reads the Windows `UserChoice` default-browser registration to
  start your browser directly (some PCs have a broken "open with" association
  that otherwise only flashes a chooser). It only *reads* the registry, and
  falls back to Firefox, then to the normal shell behaviour.
- The bundled CDM evidence tools under `docs\` are developer diagnostics. They
  only read and hash files; they write nothing outside their own output folder.

## Reporting a problem

Please open an issue at <https://github.com/cookedagain/Royal-Ripper> - the
"Report a problem" button in the app opens exactly that page with the relevant
log attached (after you've had a chance to look at it).
