# Royal Ripper 1.4.2 - bug sweep, simulation and optimisation

## Rules for every phase
- One phase per session: commit, run every gate on Python 3.12.10 and 3.14, report, stop.
- AGENTS.md rules apply: R1 protected code untouched, explicit imports, no test deleted or
  weakened, never push/merge/tag, don't change system settings, never read my real browser
  profiles, logins.dat, settings.json outside tests, logs/ or anything under the runtime snapshot folder
  except RR_TEST_BIN reads.
- No new features. This release only fixes bugs and makes things faster or lighter.
- Every bug follows the same order: write a test that reproduces it and FAILS, commit nothing yet,
  fix it, the test passes, keep the test. No fix without a failing test first.
- Bugs inside the protected code (R1): report them in the findings file only, never fix.
- A fix that changes behaviour users would notice, or is risky: don't fix - list it in the
  findings file under "Needs owner decision" with the trade-off in plain words.
- Every optimisation needs numbers: measure before and after, on the same machine, 3 runs each,
  report the median. Skip any change that gains under 10% or makes the code harder to read.
- Simulations never touch the real network, real accounts or real services: use fakes, a local
  http.server stand-in, temp folders and fake clocks. Dev-only tools (ruff, bandit, vulture,
  pytest-timeout, etc.) may be installed into a dev venv but are never shipped or imported by the
  app; list them in a requirements-dev.txt.
- Keep a running findings file docs/SWEEP-1.4.2.md: one row per finding - id, phase, severity
  (crash / data loss / wrong result / slow / cosmetic), what happens, how to reproduce, status
  (fixed + commit / owner decision / won't fix + why / R1 report-only).

## Phase 0 - Baseline - DONE 99464165d
- Record in SWEEP-1.4.2.md: suite count and time on both Pythons; app cold start time to "Ready."
  (median of 3); memory after start and after a 200-row fake queue; idle CPU over 60 s with the
  window open; size of every file the app writes after a simulated month of use (history, logs,
  archive, queue, caches); the 10 longest functions by line count.

## Phase 1 - Static sweep - DONE 4301001d6
- Run ruff (default rules + bugbear), bandit, and vulture (dead code) over ripper/ and
  royalripper.py outside the protected block. Triage every hit: real bug / harmless / false
  positive. Fix real bugs (test first). Dead code: list it; remove only when you can prove it's
  unreachable (grep + test), never anything the protected block uses.
- Look specifically for: bare except that swallows errors silently, mutable default arguments,
  files opened without encoding= or without a with-block, subprocess calls without timeouts,
  threads touching tkinter widgets directly, shared state changed from two threads without a lock,
  paths built with string joins instead of os.path/pathlib.

## Phase 2 - Data safety - DONE c1a7993cd
- Every file the app writes (settings, queue, history, watch list, archive, caches, logins.dat,
  stamps) must be written atomically: temp file in the same folder, flush + fsync, then
  os.replace. Simulate the app being killed halfway through each write and prove the old file
  survives intact.
- Corrupt each file in turn (empty, truncated mid-JSON, binary garbage, wrong types, huge file):
  the app must start, keep a .bad copy, recover what it can, and log one plain line. Never crash,
  never silently wipe user data.
- Two copies of the app started on the same folder (it runs from USB sticks on many PCs): the
  second must say so and stay read-only or refuse, not corrupt the queue/history.

## Phase 3 - Disk and file simulations - DONE 8e66827dc
- Disk full during: a download, a mux, a queue save, an update. Read-only save folder. Save folder
  deleted or USB stick unplugged mid-download (path vanishes). Antivirus holding a file locked
  (PermissionError on rename/replace - retry briefly, then a clear message). Paths over 260
  characters. Titles with emoji, accents, Chinese/Arabic text, trailing dots/spaces, reserved
  names (CON, NUL, COM1), and every illegal filename character. Network drive save folder going
  offline.
- Expected: no crash, a plain-English row status, partial files cleaned or resumable, nothing
  else in the queue affected.

## Phase 4 - Network simulations (local fake server only) - DONE 0d3a1cb61
- Timeouts, connection resets, DNS failure, HTTP 403/404/429/500/503, 429 with Retry-After,
  responses that stop halfway, empty bodies, HTML block pages where JSON or video was expected,
  very slow trickle responses, TLS errors, proxy refusing, and going offline mid-queue then back.
- Check: every network call has a timeout; retries back off and give up; a whole-site outage
  doesn't burn through every row's retries in seconds; the status text says what happened and
  what to do.

## Phase 5 - Tools and processes - DONE e5ad6fc78
- yt-dlp / ffmpeg / ffprobe / mkvmerge / N_m3u8DL-RE / aria2c each: missing, not executable,
  crashing immediately, hanging forever, printing unexpected or non-UTF-8 output, exiting 0 with
  no output file, producing a 0-byte file. Antivirus deleting a tool mid-run.
- Check: hangs are detected and killed (no zombie processes left after Stop, Pause, Remove or
  closing the app - verify by process list), outputs are validated before a row says Done.

## Phase 6 - Time and scheduling - DONE 5973c475c
- Fake clocks for: DST start/end in Australia/Sydney during a scheduled "Start at", midnight
  rollover, the PC clock jumping forward/back, sleep/resume in the middle of a download and of the
  60-second countdown, watch-list daily check after a week offline, leaving-soon dates across time
  zones, expired items. Nothing fires twice, nothing fires never, countdowns can't be skipped.

## Phase 7 - Scale and responsiveness - DONE caaa9c3e1
- Add a UI-thread watchdog for tests: fail if the Tk main thread is blocked for more than 200 ms.
  Run it against: a 1,000-row queue, a 50,000-entry history (search, sort, scroll), 200 watched
  shows, a 5,000-line log, adding 300 links at once, and the plugin catalogue.
- Fix every blocking call found (file I/O, subprocess, network, big sorts on the UI thread). Check
  that history, logs and caches can't grow forever - add rotation or compaction where needed, with
  a test that a year of simulated use stays under a stated size.

## Phase 8 - Optimisation - DONE 5acdc369b
- Using Phase 0's baseline: speed up cold start (lazy imports, defer non-essential work until
  after "Ready."), cut idle CPU (polling loops -> events or longer intervals), reduce memory with
  large queues/history, avoid re-reading files that haven't changed, compile hot regexes once.
  Before/after numbers for each change, in SWEEP-1.4.2.md.

## Phase 9 - Update path robustness - DONE f5ebd4bf4
- Simulate with the real 1.4.1 updater: the power cut / app killed at each step of an update
  (download, verify, unzip, copy, Update RoyalRipper.bat, exe rebuild), a corrupt or truncated
  zip, a SHA mismatch, disk full mid-copy, a locked file during copy. After each, the install must
  either be fully old or fully new and still start; the next update attempt must succeed. Fix
  anything that leaves a broken install.

## Phase 10 - Owner review - DONE 5b5cd133b
- Summarise SWEEP-1.4.2.md: counts by severity and status, the top 10 fixes in plain words, every
  "Needs owner decision" item with options, every R1 report-only item. Stop and wait for the
  owner's decisions before FINAL.

## FINAL - release prep (only after the owner's go) - DONE 873b30a1d + 32286aa63 + 0b44c1550
- VERSION and bat stamps to 1.4.2. README "New in 1.4.2" in plain words (what users will notice:
  fewer crashes, faster start, etc. - no internal jargon). ARCHITECTURE.md and MANIFEST.txt
  updated. Build with tools/make_release.py. Full rehearsal from a real v1.4.1 install with its
  own updater: checks a-i on both the .py and the exe (a: 1.4.1 accepts 1.4.2; b: user files
  byte-identical; c: starts from .py and rebuilt exe; d: stale module pruned; e: zero startup
  dialogs; f: plugins and settings work; g: updating twice is harmless; h: SHA256SUMS verifies and
  every file lands; i: bats stamped 1.4.2, no BOM). Final checklist with numbers. Stop - no merge,
  no tag, no push.
