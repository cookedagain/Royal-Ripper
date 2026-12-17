# SWEEP-1.4.2 - running findings file (branch `sweep-1.4.2`)

One row per finding: id, phase, severity (crash / data loss / wrong result / slow / cosmetic),
what happens, how to reproduce, status (fixed + commit / owner decision / won't fix + why /
R1 report-only). Phase 0 rows marked "baseline" are observations recorded as the before-picture
for Phase 8; they get a real status when their phase reaches them.

## Findings

| id | phase | severity | what happens | how to reproduce | status |
|----|-------|----------|--------------|------------------|--------|
| F0-1 | 0 | slow | Every saved queue row carries the app's whole options dict (~70 keys, ~3 KB): `jobs.save_queue` writes `"opts": it["opts"]` and the queue panel enqueues `self.opts()` (all settings vars) per row. 8 rolling rows = 24,689 B of queue.json; 200 rows ≈ 0.6 MB on disk, all re-parsed at every start. | Seed a sandbox `queue.json` with N rows whose `opts` is the full settings dict (as real rows are), start the app, measure. | won't fix (owner): per-row option snapshots are deliberate - a row keeps the options it was added with; 0.6 MB per 200 rows is negligible and slimming risks rows changing meaning. |
| F0-2 | 0 | slow | `logs/royalripper-YYYY-MM-DD.txt` files are never pruned: one new file per day of use, forever. A simulated month = 30 files; a year of daily use leaves 365 files (~1.3 MB at the measured rate). `checkup.py` only ever *reads* the newest 3. | Simulate a month of log writes in a sandbox (`p0\month.py`), count `logs/*.txt`. | fix planned Phase 7 (owner): prune daily logs older than 90 days at startup, after "Ready." - never the newest ones a problem report would include. |
| F0-3 | 0 | cosmetic | `scaling_debug.txt` is written in the app folder on every GUI start (`window.py` `WindowMixin._build`, ~196 B, overwrites itself). A dev diagnostic with no consumer in the shipped app. | Start the app in any sandbox; the file appears. | **fixed 6261c8f51 (Phase 1, owner-approved)**: the write moved to `window.write_scaling_debug()` and is only called when the `RR_SCALING_DEBUG` env var is set; 2 new tests pin both sides (env off = no file, env on = the same lines as before). |
| F1-1 | 1 | cosmetic | ruff (0.17.7, rules E4/E7/E9/F + bugbear) over `royalripper.py` + `ripper/`: 189 hits - E402 late imports 60 (deliberate circular-import ordering, e.g. `checkup.py`), E741 `l` 36, E702 semicolons 29, B023 closure-over-loop-var 19 (verified: every closure is consumed inside its loop iteration or holds a per-iteration fresh list, e.g. `queue.py` `on_pct`'s `last=[0.0]`; `hosted_download`'s `refetch(n=n)` binds explicitly), B904 12, B007 15, E731 11, B905 3, B008 2 (deliberate early binding `lambda n=len(got)` / `n=os.path.basename(exe)`), B026 2. | `ruff check --select E4,E7,E9,F,B royalripper.py ripper` (dev venv). | won't fix: style only, no behaviour behind any hit; churning 189 sites would blur the blame history for zero user-visible gain. |
| F1-2 | 1 | cosmetic | bandit (1.9.4) over the same: 132 hits - B110 try/except-pass 56 (deliberate best-effort writes), B603/B607 subprocess with fixed list args 49+7, B404 12, B105 hardcoded password 2 (TVNZ's public OAuth `client_secret` and the shipped TVNZ API password - constants by design), B112 2, B606 1, B310 1 (urlopen scheme audit), B101 assert 1 (`dialogs.py:500`, dev-only effect), B406 1 (XML escape on TVNZ's own responses). | `bandit -r ripper royalripper.py` (dev venv). | won't fix: all by design; no bare `except:` and no mutable default arguments (bugbear B006: zero hits) anywhere. |
| F1-3 | 1 | cosmetic | 9 `open()` calls without `encoding=` (Windows would use cp1252): all write/read pure-ASCII content (VERSION writes, time-stamps, the "x" write probe, `/proc/cpuinfo`, the ASCII-only update .bat), so cp1252 == utf-8 for them. | AST scan (`p1\targeted.py`): every `open(` without `encoding=`/binary mode. | won't fix: no non-ASCII can flow through any of them; adding `encoding=` would be hygiene-only churn. |
| F1-4 | 1 | cosmetic | 7 `open()` calls outside a `with`: all are immediate read-then-discard (`open(p).read()`, `.read(4)`) closed by refcount; the two `royalripper.py` ones are R1 (the CDM FileIO keeps its handle on purpose; `open(dst, "wb").close()` closes instantly). | AST scan as above. | won't fix (the 2 `royalripper.py` sites R1 report-only; the rest are single-expression reads). |
| F1-5 | 1 | slow | 11 `subprocess.run()` calls without `timeout=` (ffmpeg mux/convert ×5, mkvmerge ×1, 7zr ×1, build-probe `py -c` ×2, `taskkill` ×1, `yt-dlp --update-to` ×2, vtt→srt ×1 - that last one R1). A hung tool blocks its worker thread until Stop; nothing times out on its own. | AST scan as above. | report-only → Phase 5 owns hang handling (hang detection/kills are simulated there); adding timeouts now would change behaviour (killing a legitimate long mux). |
| F1-6 | 1 | crash | Threads touching tkinter directly: none found. All worker→UI traffic goes through the pump queue (`ui()`, `bg()`, `_bg()`, `self.q.put(("item", ...))`, `("call", fn)`); verified the recipe `status()`, size-lookup workers and library scans post instead of touching widgets. | Read every cross-thread entry point (`ripper/gui/window.py` bg/ui/_bg, `queue.py` closures). | harmless (architecture holds). |
| F1-7 | 1 | wrong result | Shared state from two threads: `net._PROXY_MAP` is mutated by `.clear()+.update()` (settings save on the UI thread) while worker threads iterate it in `proxy_for()` - a request can land mid-update and go out proxy-less, self-healing on the next call. `_OPENERS` get-or-build can build the same opener twice (harmless). `_doh_cache`/`_FF_CACHE`/`_LOGIN_CONFIGS`/`_NZ_STREAM_HOSTS` use only atomic ops (get/set/pop/append/list-snapshot). | Read every mutation site of the module-level dicts (`p1\peek_sub_state.py`). | won't fix: the `_PROXY_MAP` tear window is microseconds and self-heals; a lock on the request path isn't worth it (owner can ask for the swap-in-a-new-dict fix if they disagree). |
| F1-8 | 1 | cosmetic | vulture (2.16, min-confidence 60): 53 hits - 2 real dead-store candidates only, both settled: `_gaps_tv/_gaps_warn/_gaps_have/_gaps_fill` are the GUI smoke gate's inspection handles (`docs/_gui_smoke121.py` reads them), NOT dead (a first removal broke the smoke gate - restored); `WIDEVINE_KEYS_CACHE_FILE` (royalripper.py:299) is a genuinely unused constant inside R1. Everything else is a false positive: the `_key_*` handlers and `install_*` functions are resolved from name strings (KEYBINDS / SETUP_TOOLS / EXTRA_TOOLS), `_when_done_word` is read at queue.py:729, the rest are ctypes struct fields/callbacks called from C, plus `s1`/`dirnames` unpack slots. | `vulture royalripper.py ripper --min-confidence 60` (dev venv); grep-proved each candidate incl. `docs\*.py`. | won't fix: nothing removable outside R1 (lesson recorded: dead-code grep must include the `docs/` dev scripts); the R1 constant stays report-only. |

## Phase 0 - Baseline (2026-12-17)

Everything below was measured on this machine (the dev PC) in throwaway sandboxes under
`C:\Users\oopsc\AppData\Local\Temp\opencode\p0\` (scripts kept there: `make_sandbox.py`,
`baseline.py`, `month.py`, `longfuncs.py`). A sandbox is a real install shape (royalripper.py +
`ripper/`, bin tools copied read-only from the RR_TEST_BIN folder `Z:\scratch rip\bin`,
streamlink/mkvmerge/SubtitleEdit as placeholders - nothing at startup runs them), with the app
launched as `pythonw royalripper.py` (Python 3.14.6) and `RR_BASE_DIR` pointed at the sandbox so
every file the app writes lands inside it. The real install, its files and the network are never
touched: fresh `.last-watch-check`/`.last-ytdlp-update`/`.last-app-check`/`.extras-tried`/
`.install-check.json`/`.keys-refresh-day` stamps, `autoupdate`/`tools_autoupdate`/
`size_estimates` off, empty watch list. Runs used 3 cold starts each (median), window killed via
`taskkill /T /F` after sampling.

### Suite (both Pythons, RR_TEST_BIN='Z:\scratch rip\bin')

| gate | 3.14.6 | 3.12.10 |
|------|--------|---------|
| `unittest tests.test_royalripper` | **722 tests OK**, 217.5 s | **722 tests OK**, 217.0 s |
| pyflakes (royalripper.py + tests/) | clean | clean |
| kwarg sweep (`logs/rel120/_kwarg_sweep.py`) | OK: 65 module functions | OK: 65 module functions |
| GUI smoke (`docs/_gui_smoke121.py`) | `== all good` (37 PASS) | `== all good` |

(The suite includes the R1 protected-block hash test and the working-folder guard `ZzWorkingFolderUntouchedTests`.)

### Cold start to "Ready." (median of 3, window open)

- **1.90 s** median (1.88 / 1.94 / 1.90). The log's "started" header and "Ready." land at the
  same 15 ms poll tick - "Ready." is logged as soon as the tool check finds everything.
- One-off first launch on a cold file cache: 3.72 s (disk cache warm-up, not app work).
- This is the Phase 8 "before" number. Method note: no network paths at start (see above), so
  the number is the app's own work on this machine.

### Memory (after "Ready." + 2 s settle; median of 3)

| scenario | working set | private bytes |
|----------|-------------|---------------|
| empty queue | 56.1 MB | 36.4 MB |
| 200-row fake queue (rows carry the full 70-key opts dict, as real rows do) | 57.1 MB | 37.4 MB |

A 200-row queue costs ~1.0 MB - the rows are cheap in memory; the Tk tree rows and the JSON
parse happen once. After the 60 s idle window: 55.9 MB WS (no leak drift within a minute).

### Idle CPU (60 s, window open, nothing running)

- **0.06 s CPU over 60 s = 0.10% of one core.** Already event-driven (`after` loops, no busy
  polling); little to win here - Phase 8 should not bother.

### Files the app writes after a simulated month of use

Simulated with the app's own writers (`ripper.library.add_history`, `ripper.jobs.save_queue`,
`QueueMixin._write_log_file` with a fake clock for the daily log file, `save_watch`, settings
rewrites, stamps): 30 days × 12 downloads/day (a heavy catch-up user), 2 app runs/day, 5 watched
shows checked daily, Plugins tab opened once (catalogue cache), logins saved weekly.

| group | file | bytes after 30 days |
|-------|------|---------------------|
| state | settings.json | 2,588 |
| state | queue.json | 24,689 (8 rolling rows × full opts dict) |
| state | history.jsonl | 107,226 (360 entries, 298 B/entry) |
| state | watchlist.json | 1,155 (5 shows) |
| state | archive.txt | 6,483 (18 B/line) |
| state | logins.dat | 954 |
| caches | plugins_cache.json | 8,041 |
| caches | scaling_debug.txt | ~196 (rewritten every start) |
| logs | logs/royalripper-*.txt (30 files) | 107,902 (3,597 B/day) |
| bin stamps | .last-watch-check / .last-ytdlp-update / .last-app-check / .extras-tried / .install-check.json / .tools-seen.json | ~18 B each, constant |
| root stamps | .keys-refresh-day | 18, constant |

Extrapolated to a year of that use: history ~1.2 MB, logs ~1.3 MB spread over 365 never-pruned
files (F0-2), archive ~0.1 MB. Growth is modest - the structural issues are the unbounded file
count in `logs/` and the per-row opts duplication (F0-1), not the bytes.

### The 10 longest functions (line count, `royalripper.py` + `ripper/**`)

859 functions over 17,884 lines total. R1 = inside the protected (Widevine) block
(banner "Protected (Widevine) streams" → "already-downloaded archive"), which must stay verbatim.

| # | file | function | lines | range |
|---|------|----------|-------|-------|
| 1 | royalripper.py | `hosted_download` | 391 | L1728-L2118 (R1) |
| 2 | ripper/gui/queue.py | `QueueMixin._recipe_run` | 300 | L1929-L2228 |
| 3 | ripper/gui/dialogs.py | `DialogsMixin.settings_dialog` | 213 | L585-L797 |
| 4 | ripper/gui/dialogs.py | `DialogsMixin.signin_dialog` | 205 | L915-L1119 |
| 5 | ripper/gui/window.py | `WindowMixin._build` | 193 | L218-L410 |
| 6 | royalripper.py | `_slice_crawl` | 160 | L2256-L2415 (R1) |
| 7 | ripper/gui/queue.py | `QueueMixin._recipe_prepare` | 154 | L1775-L1928 |
| 8 | ripper/gui/queue.py | `QueueMixin._worker_loop` | 149 | L1132-L1280 |
| 9 | ripper/gui/queue.py | `QueueMixin._run_item` | 120 | L1383-L1502 |
| 10 | ripper/gui/gaps.py | `GapsMixin._gaps_result` | 113 | L90-L202 |

(next tie at 113: `royalripper.py _mpd_tracks` L1027-L1139, R1.)

These five mega-functions (`hosted_download`, `_recipe_run`, `settings_dialog`, `signin_dialog`,
`_build`) are the natural hot spots for Phase 1's targeted checks - all outside R1 except
`hosted_download`/`_slice_crawl`, which can only be reported, never restructured.

## Phase 1 - Static sweep (2026-12-17)

Tools installed into a throwaway dev venv (`%TEMP%\opencode\p1-venv`, Python 3.14.6) and pinned
in the new `requirements-dev.txt` (dev-only, never shipped, never imported by the app):
ruff 0.17.7, bandit 1.9.4, vulture 2.16. Scope per the plan: `royalripper.py` + `ripper/`
(the protected R1 block inside royalripper.py is L76–L2636; hits inside it are report-only).

- ruff: `check --select E4,E7,E9,F,B` (default error/pyflakes rules + bugbear) → **189 hits**,
  all triaged (F1-1). No F-level (pyflakes) hits beyond the file already being pyflakes-clean.
- bandit: 132 issue rows over 10 rules, all by design (F1-2).
- vulture: 53 hits, nothing provably dead outside R1 (F1-8).
- Plan's targeted list: bare `except:` **none**; mutable default arguments **none** (B006);
  `open()` without `encoding=` 9 / without `with` 7 (F1-3/F1-4, all harmless);
  `subprocess.run` without timeout 11 (F1-5, report-only → Phase 5); threads touching tkinter
  **none** (F1-6); shared-state races: one theoretical, rest atomic (F1-7); paths via string
  joins: URL joins only (`royalripper.py` L1054/L1123/L1161 in R1, `plugins.py:87`,
  `sites.py:77/169`) - every file path in the codebase goes through `os.path.join`.

### Fix shipped in Phase 1

- **F0-3** (`6261c8f51`): `scaling_debug.txt` is no longer written at start. The write moved to
  `window.write_scaling_debug()` and only runs when the `RR_SCALING_DEBUG` env var is set. Two new
  tests (`tests/suite_gui.py ScalingDebugTests`, written failing first): env off → no file;
  env on → byte-for-byte the same diagnostic lines as before; plus a source-pin that the start
  path still gates the call. App behaviour change: users' app folders stop gaining a
  `scaling_debug.txt` each start (existing files are left alone, not deleted).

### Gate results (both Pythons, RR_TEST_BIN='Z:\scratch rip\bin')

| gate | 3.14.6 | 3.12.10 |
|------|--------|---------|
| `unittest tests.test_royalripper` | **724 tests OK**, 217.4 s | **724 tests OK**, 217.2 s |
| pyflakes (`royalripper.py tests ripper` - `ripper/` added this phase) | clean | clean |
| kwarg sweep | OK: 65 module functions | OK: 65 module functions |
| GUI smoke (`docs/_gui_smoke121.py`) | `== all good` | `== all good` |

(724 = the Phase 0 722 + the 2 new ScalingDebugTests; no test deleted or weakened. The GUI smoke
earned its keep this phase: it was the only consumer of the `_gaps_*` attributes a vulture-driven
removal had just deleted - caught on both Pythons, reverted, re-verified green.)
