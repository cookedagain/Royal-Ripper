# SWEEP-1.4.2 - running findings file (branch `sweep-1.4.2`)

One row per finding: id, phase, severity (crash / data loss / wrong result / slow / cosmetic),
what happens, how to reproduce, status (fixed + commit / owner decision / won't fix + why /
R1 report-only). Phase 0 rows marked "baseline" are observations recorded as the before-picture
for Phase 8; they get a real status when their phase reaches them.

## Findings

| id | phase | severity | what happens | how to reproduce | status |
|----|-------|----------|--------------|------------------|--------|
| F0-1 | 0 | slow | Every saved queue row carries the app's whole options dict (~70 keys, ~3 KB): `jobs.save_queue` writes `"opts": it["opts"]` and the queue panel enqueues `self.opts()` (all settings vars) per row. 8 rolling rows = 24,689 B of queue.json; 200 rows ≈ 0.6 MB on disk, all re-parsed at every start. | Seed a sandbox `queue.json` with N rows whose `opts` is the full settings dict (as real rows are), start the app, measure. | baseline - Phase 7/8 candidate (rows keep their queue-time options by design; slimming is a design change) |
| F0-2 | 0 | slow | `logs/royalripper-YYYY-MM-DD.txt` files are never pruned: one new file per day of use, forever. A simulated month = 30 files; a year of daily use leaves 365 files (~1.3 MB at the measured rate). `checkup.py` only ever *reads* the newest 3. | Simulate a month of log writes in a sandbox (`p0\month.py`), count `logs/*.txt`. | baseline - Phase 7 rotation candidate |
| F0-3 | 0 | cosmetic | `scaling_debug.txt` is written in the app folder on every GUI start (`window.py` `WindowMixin._build`, ~196 B, overwrites itself). A dev diagnostic with no consumer in the shipped app. | Start the app in any sandbox; the file appears. | baseline - Phase 1/8 candidate |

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
