# Royal Ripper — agent context

Any agent (Hermes subagent, cron job, coding CLI) working on this project should read this first.

## What this is
Royal Ripper: a Windows GUI wrapper (single-file Python, `royalripper.py`) for yt-dlp that downloads Australian free-to-air catch-up (ABC iView, 10, SBS On Demand, 7plus, 9Now) plus NZ (TVNZ+, ThreeNow, BYO NZ connection). Shipped via GitHub Releases (`github.com/cookedagain/Royal-Ripper`) as a zip; VirusTotal-scanned before shipping.

## How to work in this repo
For current work, read the docs/PLAN-*.md for the active branch first. Do the first phase not marked DONE, then mark it DONE with its commit hash.

## Step report format
Every report starts with "Follow-ups from the last message": each follow-up the
owner asked for, done or not, with its commit hash (or exactly what blocked it).
Then the rest of the report.

## FOUR copies of the tree — check which you are in
- `Z:\Royal-Ripper` — **THE live git working copy. Development happens here.** Has `.git`; remote = `cookedagain/Royal-Ripper`. May carry uncommitted work-in-progress — check `git status`/`git log` before assuming anything. `git -C` needs the `D:/Royal-Ripper`-style native path (MSYS `/z/...` paths fail).
- `Z:\scratch rip` — runtime/install snapshot (the copy the user actually runs; `settings.json` points here). Its `royalripper.py` can LAG the git copy by whole releases.
- `D:\Hermes Ripper` — mirror/staging snapshot; also lags.
- `D:\Royal-Ripper` — an older checkout (mid-1.3.x).
- The version constant (`grep -m1 "^VERSION" royalripper.py`) and `git log` tell copies apart. NEVER review or "fix" code in a snapshot and call it current — check `Z:\Royal-Ripper` first. Several "missing fix" false alarms have come from exactly this.
- None of the snapshot copies is a git repo. Never delete anything there — archive instead.

## Canonical state files
- `docs/NOTES-tvnz-threenow.md` — THE append-only running log (in each tree; the git copy is canonical). Read its last sections for current state; append a dated section for any new work session. If your work isn't recorded there, it didn't happen.
- `royalripper.py` — the whole app. `VERSION = "..."` near the top.
- `README.md` — release-facing changelog; newest "New in X" section = last shipped release.
- `settings.json`, `tvnz-*.json`, `logins.dat`, `history.jsonl` — live user state. Never archive, move or overwrite these.
- `logs/` — app logs, `nzproxy.log`, release staging (`rel120/`).

## Quality gates (run before claiming anything works)
From the tree you actually changed (dev = `Z:\Royal-Ripper`), on BOTH Python 3.14
(`C:/Python314/python.exe`) and Python 3.12.10 (`C:/Python312/python.exe`):
1. `python -m unittest tests.test_royalripper` — ~900 tests, ~4.5 min. (pytest is NOT installed.)
2. `python -m unittest tests.suite_perf` — the perf gate, run ALONE (idle machine): the
   wall-clock budget tests (100k-history load under a second, the 200 ms UI-watchdog scale
   scenarios, the UiWatch headroom check) live there since the owner's 2026-12-18 call, NOT
   inside the main suite — they measure the app, not the machine, so a loaded machine
   starves them by design. The main suite itself must stay green under load (verified at
   one spinner per logical core, both Pythons).
3. `python -m pyflakes royalripper.py tests/test_royalripper.py` (plus every `tests/suite_*.py`).
4. Kwarg sweep: `python logs/rel120/_kwarg_sweep.py royalripper.py` — expect "OK: 66 module functions".
5. GUI smoke: `python docs/_gui_smoke121.py` - verdict `== all good`; window withdrawn, dialogs recorded.
6. Protected block: `SplitGuards.test_protected_block_hash_matches_the_pre_split_text` (SHA256 `d7cd4ce4...`) green.
7. Working-folder guard: `ZzWorkingFolderUntouchedTests` (last test in the suite) green.

**RR_TEST_BIN** — the ffmpeg-dependent tests (decode-verify, sidecars) run against the
folder named by `RR_TEST_BIN` (e.g. the runtime copy's `bin`, with `ffmpeg.exe`/`ffprobe.exe`);
the folder is READ-ONLY to the suite (a test that opens anything there for writing fails).
With `RR_TEST_BIN` unset those tests skip with
"set RR_TEST_BIN to a folder with ffmpeg/ffprobe to run this".

## Conventions
- Cleanup = archive, never delete: `logs/archive-YYYY-MM-DD/`, and `docs/archive/` on snapshots. Keep anything NOTES references as evidence.
- No release publishes without the owner's explicit approval. Release zips must be VT-scanned; README's VT line must point at the exact shipped zip; `SHA256SUMS.txt` carries the shipped zip's real hash.
- Some logs are UTF-16 (PowerShell-written) — convert before parsing.
- Parallel validation campaigns: one subagent per service leg; parent aggregates verdicts and appends NOTES.
- After edits, sync the snapshot copies only if the owner asks — they lag by design.
