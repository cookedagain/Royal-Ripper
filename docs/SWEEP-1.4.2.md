# SWEEP-1.4.2 - running findings file (branch `sweep-1.4.2`)

One row per finding: id, phase, severity (crash / data loss / wrong result / slow / cosmetic),
what happens, how to reproduce, status (fixed + commit / owner decision / won't fix + why /
R1 report-only). Phase 0 rows marked "baseline" are observations recorded as the before-picture
for Phase 8; they get a real status when their phase reaches them.

## Findings

| id | phase | severity | what happens | how to reproduce | status |
|----|-------|----------|--------------|------------------|--------|
| F0-1 | 0 | slow | Every saved queue row carries the app's whole options dict (~70 keys, ~3 KB): `jobs.save_queue` writes `"opts": it["opts"]` and the queue panel enqueues `self.opts()` (all settings vars) per row. 8 rolling rows = 24,689 B of queue.json; 200 rows ≈ 0.6 MB on disk, all re-parsed at every start. | Seed a sandbox `queue.json` with N rows whose `opts` is the full settings dict (as real rows are), start the app, measure. | won't fix (owner): per-row option snapshots are deliberate - a row keeps the options it was added with; 0.6 MB per 200 rows is negligible and slimming risks rows changing meaning. |
| F0-2 | 0 | slow | `logs/royalripper-YYYY-MM-DD.txt` files are never pruned: one new file per day of use, forever. A simulated month = 30 files; a year of daily use leaves 365 files (~1.3 MB at the measured rate). `checkup.py` only ever *reads* the newest 3. | Simulate a month of log writes in a sandbox (`p0\month.py`), count `logs/*.txt`. | **fixed** (Phase 7, caaa9c3e1): pruned once a session, on the saver thread; the owner then set the window to 90 days with the 3 report logs never taken (a0daa391c). |
| F0-3 | 0 | cosmetic | `scaling_debug.txt` is written in the app folder on every GUI start (`window.py` `WindowMixin._build`, ~196 B, overwrites itself). A dev diagnostic with no consumer in the shipped app. | Start the app in any sandbox; the file appears. | **fixed 6261c8f51 (Phase 1, owner-approved)**: the write moved to `window.write_scaling_debug()` and is only called when the `RR_SCALING_DEBUG` env var is set; 2 new tests pin both sides (env off = no file, env on = the same lines as before). |
| F1-1 | 1 | cosmetic | ruff (0.17.7, rules E4/E7/E9/F + bugbear) over `royalripper.py` + `ripper/`: 189 hits - E402 late imports 60 (deliberate circular-import ordering, e.g. `checkup.py`), E741 `l` 36, E702 semicolons 29, B023 closure-over-loop-var 19 (verified: every closure is consumed inside its loop iteration or holds a per-iteration fresh list, e.g. `queue.py` `on_pct`'s `last=[0.0]`; `hosted_download`'s `refetch(n=n)` binds explicitly), B904 12, B007 15, E731 11, B905 3, B008 2 (deliberate early binding `lambda n=len(got)` / `n=os.path.basename(exe)`), B026 2. | `ruff check --select E4,E7,E9,F,B royalripper.py ripper` (dev venv). | won't fix: style only, no behaviour behind any hit; churning 189 sites would blur the blame history for zero user-visible gain. |
| F1-2 | 1 | cosmetic | bandit (1.9.4) over the same: 132 hits - B110 try/except-pass 56 (deliberate best-effort writes), B603/B607 subprocess with fixed list args 49+7, B404 12, B105 hardcoded password 2 (TVNZ's public OAuth `client_secret` and the shipped TVNZ API password - constants by design), B112 2, B606 1, B310 1 (urlopen scheme audit), B101 assert 1 (`dialogs.py:500`, dev-only effect), B406 1 (XML escape on TVNZ's own responses). | `bandit -r ripper royalripper.py` (dev venv). | won't fix: all by design; no bare `except:` and no mutable default arguments (bugbear B006: zero hits) anywhere. |
| F1-3 | 1 | data loss | 9 `open()` calls without `encoding=` (Windows falls back to the locale encoding, cp1252 on English PCs): the sites are ASCII-only today, but any non-ASCII flowing through them ("Māori", an emoji, "Pokémon") garbles or crashes the write/read, and behaviour differs on non-English PCs. | AST scan (`p1\targeted.py`): every `open(` without `encoding=`/binary mode. | **overturned + fixed bd37d6c82 (owner verdict, Phase 2)**: every text `open()` is now explicit `encoding="utf-8"`, and readers fall back to the locale encoding once for files older versions wrote, then rewrite them as UTF-8 (see F2-4). |
| F1-4 | 1 | cosmetic | 7 `open()` calls outside a `with`: all are immediate read-then-discard (`open(p).read()`, `.read(4)`) closed by refcount; the two `royalripper.py` ones are R1 (the CDM FileIO keeps its handle on purpose; `open(dst, "wb").close()` closes instantly). | AST scan as above. | won't fix (the 2 `royalripper.py` sites R1 report-only; the rest are single-expression reads). |
| F1-5 | 1 | slow | 11 `subprocess.run()` calls without `timeout=` (ffmpeg mux/convert ×5, mkvmerge ×1, 7zr ×1, build-probe `py -c` ×2, `taskkill` ×1, `yt-dlp --update-to` ×2, vtt→srt ×1 - that last one R1). A hung tool blocks its worker thread until Stop; nothing times out on its own. | AST scan as above. | **fixed e5ad6fc78 (Phase 5, owner follow-up)**: every call now names a timeout (or is a row muxer, whose timing the new hang watchdog owns) except the R1 vtt→srt call - all pinned by the `SubprocessTimeouts` AST test; hang detection itself is the per-row watchdog (Phase 5 section). |
| F1-6 | 1 | crash | Threads touching tkinter directly: none found. All worker→UI traffic goes through the pump queue (`ui()`, `bg()`, `_bg()`, `self.q.put(("item", ...))`, `("call", fn)`); verified the recipe `status()`, size-lookup workers and library scans post instead of touching widgets. | Read every cross-thread entry point (`ripper/gui/window.py` bg/ui/_bg, `queue.py` closures). | harmless (architecture holds). |
| F1-7 | 1 | wrong result | Shared state from two threads: `net._PROXY_MAP` is mutated by `.clear()+.update()` (settings save on the UI thread) while worker threads iterate it in `proxy_for()` - a request can land mid-update and go out proxy-less, self-healing on the next call. `_OPENERS` get-or-build can build the same opener twice (harmless). `_doh_cache`/`_FF_CACHE`/`_LOGIN_CONFIGS`/`_NZ_STREAM_HOSTS` use only atomic ops (get/set/pop/append/list-snapshot). | Read every mutation site of the module-level dicts (`p1\peek_sub_state.py`). | won't fix: the `_PROXY_MAP` tear window is microseconds and self-heals; a lock on the request path isn't worth it (owner can ask for the swap-in-a-new-dict fix if they disagree). |
| F1-8 | 1 | cosmetic | vulture (2.16, min-confidence 60): 53 hits - 2 real dead-store candidates only, both settled: `_gaps_tv/_gaps_warn/_gaps_have/_gaps_fill` are the GUI smoke gate's inspection handles (`docs/_gui_smoke121.py` reads them), NOT dead (a first removal broke the smoke gate - restored); `WIDEVINE_KEYS_CACHE_FILE` (royalripper.py:299) is a genuinely unused constant inside R1. Everything else is a false positive: the `_key_*` handlers and `install_*` functions are resolved from name strings (KEYBINDS / SETUP_TOOLS / EXTRA_TOOLS), `_when_done_word` is read at queue.py:729, the rest are ctypes struct fields/callbacks called from C, plus `s1`/`dirnames` unpack slots. | `vulture royalripper.py ripper --min-confidence 60` (dev venv); grep-proved each candidate incl. `docs\*.py`. | won't fix: nothing removable outside R1 (lesson recorded: dead-code grep must include the `docs/` dev scripts); the R1 constant stays report-only. |
| F2-1 | 2 | data loss | Every state-file write (settings, queue, watch list, logins.dat, engines, TVNZ tokens/device file, tool caches, install-check, receipts, plugin cache, stamps) was a plain `open(path, "w")` + write: a kill or power cut mid-write leaves a truncated or empty file, and the next start silently resets to defaults - the user's queue/watch list/logins are simply gone. | Kill `pythonw royalripper.py` (`taskkill /F`) during a settings or queue save; a truncated JSON results. | **fixed bd37d6c82**: one `paths.write_atomic()` helper - temp `<name>.new` in the same folder, flush + fsync, `os.replace`; every writer routed through it. The deterministic temp name means the next save overwrites the one a kill left behind; a handled failure (e.g. a locked file) removes the temp so nothing litters. Tests: kill-mid-write leaves the old file intact (`tests/suite_state.py`). |
| F2-2 | 2 | data loss | Corrupt state files (empty, truncated mid-JSON, binary garbage, wrong types) were silently reset: `_load_json` swallowed the ValueError and returned defaults, no copy was kept, nothing was logged - the user never learns their queue existed. | Write garbage into settings.json / queue.json / watchlist.json, start the app: the file vanishes, defaults load, no note anywhere. | **fixed bd37d6c82**: loaders quarantine the corrupt file as `<name>.broken` - the install self-check's existing convention (the plan said `.bad`; `.broken` won for one vocabulary, no existing test weakened) - and log one plain line through MIGRATION_NOTES; plus a 64 MB size cap (a bigger file is a broken save, not data). history.jsonl stays line-tolerant: a torn last line is skipped, the rest kept. Tests: corruption matrix over 6 files × 4 corruptions + huge-file + torn-line. |
| F2-3 | 2 | data loss | `load_settings` read settings.json with plain `encoding="utf-8"` while everything else read `utf-8-sig`: a BOM from an outside editor or PowerShell threw UnicodeDecodeError, the app started with default settings and then overwrote the user's real ones on the next save. | Save settings.json with a BOM, start the app, change one setting: everything else resets. | **fixed bd37d6c82**: load_settings goes through the same recovering reader as every other file (utf-8-sig + `.broken` quarantine). Test: a BOM'd settings.json loads instead of resetting. |
| F2-4 | 2 | wrong result | Non-ASCII titles could never round-trip: writes used the locale encoding (cp1252 on English PCs) at the 9 bare `open()` sites (F1-3), reads had no fallback, and `load_history` read with `errors="replace"` - silent mojibake. On a non-English PC a "Māori"/emoji/accents title garbles or the write crashes. | On a cp1252 machine, queue a show called "Pokémon café": the history/queue file holds mojibake, or the save raises. | **fixed bd37d6c82 (owner directive)**: every text `open()` is explicit `encoding="utf-8"`; readers take UTF-8 (BOM allowed), fall back to the locale encoding exactly once for files older versions wrote, and rewrite them as UTF-8 with a plain note. Tests: "Māori Weather 🎬 Pokémon" round-trips through every writer; a cp1252-written history/queue/watchlist/settings still loads, converts once, and no note repeats on the second read. |
| F2-5 | 2 | data loss | No single-instance guard: two copies of the app started on the same folder (it runs from USB sticks) race each other's queue.json/history.jsonl writes - last writer wins, rows vanish. | Start the app twice on the same folder, queue episodes in both, close both. | **fixed bd37d6c82**: new `ripper/lock.py` - an OS byte-range lock (`msvcrt.locking` / `fcntl.flock`) on `<folder>/.running`, taken in `main()` before the window opens; a second start says so and refuses; the OS hands the lock back the moment the holder dies, so a crashed copy leaves nothing to clean up; `hard_exit()` releases on close. A pid-only lock was tried first and discarded during real-app validation: Windows recycles pids within seconds, so a dead copy's pid can belong to an unrelated live process and every later start would be refused (regression test added). Tests: refuse/release, stale + recycled-pid + garbage takeover, `main()` ordering pin, `hard_exit` release. |
| F2-6 | 2 | cosmetic | The stamp writers (`library.write_stamp`, the `.exe-version` write, gui/updates' direct LAST_UPDATE_FILE write and encoding-less read) had no atomicity and no explicit encoding - a torn stamp only costs a harmless re-check, but a torn write could still leave a 0-byte or half-numbered file. | Kill the app mid-stamp-write; the stamp reads as "never" or garbage. | **fixed bd37d6c82**: stamps go through `write_atomic` (UTF-8); the direct LAST_UPDATE_FILE write became `write_stamp`, its read got `encoding="utf-8"`. |

## Phase 0 - Baseline (2026-12-17)

Everything below was measured on this machine (the dev PC) in throwaway sandboxes under
`C:\Users\oopsc\AppData\Local\Temp\opencode\p0\` (scripts kept there: `make_sandbox.py`,
`baseline.py`, `month.py`, `longfuncs.py`). A sandbox is a real install shape (royalripper.py +
`ripper/`, bin tools copied read-only from the RR_TEST_BIN folder (the runtime snapshot's `bin`),
streamlink/mkvmerge/SubtitleEdit as placeholders - nothing at startup runs them), with the app
launched as `pythonw royalripper.py` (Python 3.14.6) and `RR_BASE_DIR` pointed at the sandbox so
every file the app writes lands inside it. The real install, its files and the network are never
touched: fresh `.last-watch-check`/`.last-ytdlp-update`/`.last-app-check`/`.extras-tried`/
`.install-check.json`/`.keys-refresh-day` stamps, `autoupdate`/`tools_autoupdate`/
`size_estimates` off, empty watch list. Runs used 3 cold starts each (median), window killed via
`taskkill /T /F` after sampling.

### Suite (both Pythons, RR_TEST_BIN=the runtime snapshot's bin)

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

### Gate results (both Pythons, RR_TEST_BIN=the runtime snapshot's bin)

| gate | 3.14.6 | 3.12.10 |
|------|--------|---------|
| `unittest tests.test_royalripper` | **724 tests OK**, 217.4 s | **724 tests OK**, 217.2 s |
| pyflakes (`royalripper.py tests ripper` - `ripper/` added this phase) | clean | clean |
| kwarg sweep | OK: 65 module functions | OK: 65 module functions |
| GUI smoke (`docs/_gui_smoke121.py`) | `== all good` | `== all good` |

(724 = the Phase 0 722 + the 2 new ScalingDebugTests; no test deleted or weakened. The GUI smoke
earned its keep this phase: it was the only consumer of the `_gaps_*` attributes a vulture-driven
removal had just deleted - caught on both Pythons, reverted, re-verified green.)

## Phase 2 - Data safety (2026-12-17)

All state files now survive a kill, a corrupt file, and a second copy of the app. One commit:
`bd37d6c82` (code + tests; findings F2-1..F2-6 above, plus the F1-3 overturn).

- **Atomic writes** (`paths.write_atomic`): temp `<name>.new` in the same folder, flush + fsync,
  `os.replace`; a deterministic temp name means the next save reuses (not litters) the temp a kill
  left behind, and a handled failure removes it. Routed through it: `_save_json` (which covers
  queue, TVNZ tokens/device file, tool caches, install-check, receipts and the R1 keys-cache call
  sites without touching R1), settings (window.save_settings), watch list, logins.dat, engines,
  plugin cache, source.json, the selfcheck's default-engines restore, all stamps, `.exe-version`,
  the update .bat script. R1's text is untouched - the suite's protected-block hash test is green.
- **Corruption recovery**: `_load_json(path, default, shape=None)` reads UTF-8 (BOM allowed),
  falls back to the locale encoding once (rewriting the file as UTF-8, one plain note), quarantines
  empty/truncated/garbage/wrong-shaped/oversized (64 MB cap) files as `<name>.broken` with one
  plain line, and hands back the default - never a silent reset, never a crash. `load_settings`
  uses it too (the BOM hole F2-3). `load_history` stays line-tolerant but now converts
  locale-encoded files instead of `errors="replace"` mojibake. The plan's `.bad` became the
  existing `.broken` (install_selfcheck's convention; its test pins it - not weakened).
- **Encoding (owner directive, overturns Phase 1's F1-3 "harmless")**: all 9 bare `open()` sites
  are explicit `encoding="utf-8"` (royalripper.py --version write, checkup probe, /proc/cpuinfo
  read, stamp_age/write_stamp, .exe-version, the update .bat, gui/updates' LAST_UPDATE_FILE
  read+write). New `tests/suite_state.py`: "Māori Weather 🎬 Pokémon" round-trips through every
  writer; a cp1252-written history/queue/watchlist/settings loads and is rewritten as UTF-8 once,
  no repeated note; a BOM'd settings.json no longer resets settings.
- **One copy per folder** (`ripper/lock.py`, added to ripper/MANIFEST.txt so updates keep it):
  OS byte-range lock (`msvcrt.locking`, `fcntl.flock` elsewhere) on `<folder>/.running`, taken in
  `main()` after the tkinter check and before `root = tk.Tk()`; a second start shows a plain
  message and refuses; `hard_exit()` releases it. The OS drops the range when the holder dies, so
  there is no staleness logic to get wrong - a first pid-liveness design was thrown out when the
  real-app run below showed Windows recycling the dead copy's pid to an unrelated live process,
  which would have refused every later start (the unit tests had mocked liveness and masked it;
  the regression is now pinned by `test_a_recycled_pid_does_not_block_the_next_start`).
- **Tests**: `tests/suite_state.py`, 26 tests, all written against the un-fixed tree first
  (37 subTest failures + 8 errors on the red run), registered in the test_royalripper aggregator.

### Real-app validation (`%TEMP%\opencode\p2\validate.py`, sandboxes via p0\make_sandbox.py)

Fresh sandbox installs (dev tree, bin tools read-only from RR_TEST_BIN, RR_BASE_DIR isolation,
network off, pythonw 3.14.6): 18/18 checks passed -

- lock lifecycle: held while running; after `taskkill /T /F` the file remains with the dead
  copy's pid and no lock; the next start takes it over and reaches "Ready."; a second live copy
  waits on the refusal dialog, takes no lock and leaves queue.json byte-identical; a graceful
  close (WM_CLOSE) exits and removes the lock file; no `.new` temps left after a normal run.
- corrupt settings.json (truncated mid-JSON): start reaches "Ready.", the original 5 bytes are
  kept as settings.json.broken, and the log carries the one plain line.
- cp1252-written history.jsonl: start reaches "Ready.", the file is rewritten as UTF-8
  (byte-exact), and the log says so.

### Gate results (final code, both Pythons, RR_TEST_BIN=the runtime snapshot's bin)

| gate | 3.14.6 | 3.12.10 |
|------|--------|---------|
| `unittest tests.test_royalripper` | **750 tests OK**, 218.3 s | **750 tests OK**, 219.1 s |
| pyflakes (`royalripper.py tests ripper`) | clean | clean |
| kwarg sweep | OK: 65 module functions | OK: 65 module functions |
| GUI smoke (`docs/_gui_smoke121.py`) | `== all good` | `== all good` |

(750 = 724 + 26 new; no test deleted or weakened. The suite includes the R1 hash test and the
working-folder guard. App-behaviour changes users will notice: state files survive kills with
their old content, corrupt files are kept as .broken with a note in the log, a second copy of the
app now says so instead of racing, and old cp1252-encoded files are silently upgraded to UTF-8.)

---

## Pre-Phase-3 owner items 1-4 (2026-12-17, commit 5b0aeb0fa)

Owner-assigned follow-ups from Phase 2, each done failing-first with its own tests
(`tests/suite_saves.py`, `tests/suite_locks.py`, item 4's tests in `tests/suite_state.py`;
29 new tests, suite 750 -> 779):

- **Item 1 - the Update bat takes the same lock.** The bat's tasklist check only sees
  RoyalRipper.exe, so a copy started from the .py was invisible to it. New
  `royalripper.run_update(full=False, log=print)`: takes `ripper.lock.acquire(BASE_DIR)`; on a
  held lock prints exactly "Close Royal Ripper first, then run the update again." and changes
  nothing; on success clean_mac_junk -> prune_stale_modules -> headless_update, and `finally`
  releases the lock even when the update raises. `main()`'s `--update` branch routes through it.
- **Item 2 - a folder that can't be locked never stops the app.** Phase 2's acquire returned
  True (silently) when the lock file couldn't be created and False (refusing to start!) when the
  lock CALL failed - a lock-unsupported file system would have locked the user out. Now
  busy-vs-broken is distinguished: Windows probes by reading the lock file (a live copy's
  byte-range lock makes byte 0 unreadable; readable = nobody holds it = locking is broken here);
  POSIX classifies errno (EAGAIN/EWOULDBLOCK/EACCES = busy, else broken). Both broken cases log
  one plain MIGRATION_NOTES line ("... starting anyway ...") and start; a busy lock still
  refuses and stays quiet (the refusal dialog's job). The Phase 2 refuse/takeover/release tests
  stayed green unchanged.
- **Item 3 - debounced, off-thread state saves (new `ripper/saver.py`).** One coalescing
  background writer class (`Saver`: submit latest-wins, ~1 write per 2.0 s ceiling, final/
  flush/close write at once, inline fallback when the worker is dead, workers named
  `royalripper-<name>`, daemon) plus `close_all()`. queue.json: the text is built on the Tk
  thread (no I/O) and written by the queue saver; the `_save_queue_soon` Tk batch stays;
  history lines and log blocks accumulate in pending lists and append in one open each; the
  finished branch and close flush; `export_clicked` flushes before its sync save; `close_app`
  drains every saver (saver.close_all) BEFORE the final sync queue save so no stale in-flight
  write lands after it. Pending lines only leave the list once on disk (write-then-clear), and
  `load_history` merges still-pending lines, so a read never loses an in-flight entry.
- **Item 4 - startup sweeps leftover .new temps.** `ripper.paths.sweep_new_temps()` deletes
  `<name>.new` only when it is ours (the counterpart exists beside it, the name is one of the
  app's known state-file targets, or it is a `*.receipt.json` receipt) and only in the app's own
  folders (BASE_DIR, logs, bin, receipts, the plugin folders); user files elsewhere are never
  touched; one plain MIGRATION_NOTES line with the count; called in `main()` after the lock is
  taken.

### Item 3 measurement (before -> after, harness drives the real app through real per-tick
methods, 20-row queue, 35 s window; Z: is the real USB stick, FAT32)

| metric | before (Z:) | after (Z:) | after (C:) |
|--------|-------------|------------|------------|
| queue.json writes | on the Tk thread, max 854.9 ms | n=16, max 129.0 ms, all on royalripper-queue-saves | n=16, max 12.3 ms |
| history (Tk-thread cost) | max 286.3 ms | max 0.7 ms (line build only) | max 0.5 ms |
| history disk appends | on the Tk thread | n=17, max 109.4 ms, on royalripper-history-saves | n=17, max 7.8 ms |
| log appends (Tk thread) | ~1.7 s total, spikes 206.1 ms | n=82, total 10.1 ms (batch build only) | n=82, total 10.5 ms |
| log disk appends | on the Tk thread | n=17, max 94.3 ms, on royalripper-log-saves | n=17, max 2.8 ms |
| in-run Tk gap max / p95 | >200 ms breaches | **70.2 ms / 16.4 ms** | 18.7 ms / 16.4 ms |

(Windows-build App() construction still costs ~0.5 s once at +0.0 s - root-caused in the
baseline, excluded from the in-run numbers; not a save stall. The one disk write left on the
Tk thread in-run is the once-per-run .tools-seen.json stamp, ~50 ms on USB, out of the item's
scope.)

### Real-app validation (`%TEMP%\opencode\p3\validate_items.py`, subprocess + sandbox, 15/15)

Startup sweep in a live install (4 of-ours temps swept, user's own .new files and outside
folders untouched, one plain log line); idle app does not rewrite queue.json; `--update` as a
real second process while the GUI runs prints only the owner's exact refusal and changes
nothing (stamps/settings mtimes unchanged), the GUI keeps running; queue.json still valid JSON
after a hard kill; a read-only `.running` starts fine with exactly one plain warning naming the
lock, and the read-only file is left untouched.

### Gate results (items 1-4)

unittest 779 OK on 3.14.6 (220.4 s) and 3.12.10 (221.2 s); pyflakes clean both; kwarg sweep
OK: 66 module functions; GUI smoke `== all good`.

---

## Phase 3 - disk and file simulations (2026-12-17, commit 8e66827dc)

Eleven scenarios probed against the real code on real disks (`%TEMP%\opencode\p3\
probe_phase3.py`, sandboxes + temp folders + a local http.server for the update download;
rerun against a sandbox copy of the app to confirm the shipped layout behaves the same).
Most of what the plan worried about already behaves: the worker wraps every row in
`except Exception` (queue.py:1274's comment literally names the unplugged-drive case), so one
bad row fails plainly and the rest of the queue carries on.

| id | severity | what | repro | status |
|----|----------|------|-------|--------|
| F3-1 | minor | Rows failing with a vanished save folder (WinError 3 / "No such file or directory"), an antivirus-held file (WinError 32 / "unable to rename") or a too-long path ([Error 206]) showed only "Failed - see the log" | friendly_error over the probe's error lines returned None for all three | **fixed**: three plain FRIENDLY_ERRORS rows (the 206 one anchored to "[error 206]" so yt-dlp's "HTTP Error 206: Partial content" can't hit it); 4 failing-first tests |
| F3-2 | minor | `safe_name` (the work-folder name, queue.py:1957) left bare Windows device names: makedirs("...\\CON") fails on older Windows 10 (works on this Win11 PC, LongPathsEnabled=1) | probe P10: safe_name("CON") == "CON" | **fixed**: safe_name prefixes "_" for bare CON/PRN/AUX/NUL/COM1-9/LPT1-9, same vocabulary nice_name already uses; 2 failing-first tests |
| F3-3 | info | 300-char paths work on this PC (LongPathsEnabled=1); the app has no `\\?\` handling of its own, so saves into deep folders depend on the Windows long-path opt-in | probe P6 | **no fix** - OS-opt-in dependent; the new too-long mapping now says what to do if it bites |

Observed-good, pinned as regression tests where cheap:

- **Disk full during a download**: yt-dlp's stderr wording maps to "The save drive is full"
  (rows 53-54 already); a full-disk row is not auto-retried into a wall (the single autoretry
  is harmless if it fires).
- **Disk full during a mux**: mkvmerge's failure text carries the same no-space wording ->
  same mapping; the row fails with the raw line in the log.
- **Disk full during a queue save**: `_write_queue_file` swallows the OSError - no crash, the
  old queue.json is intact, and a half-written .new temp is swept at the next startup (item 4).
- **Disk full during an update** (net.fetch, local http.server): plain raise, temp cleaned,
  the old file untouched.
- **Save folder deleted mid-download**: `move_finished` RECREATES the save folder and the
  completed file lands there (the completed file is never lost); if the whole drive is gone the
  row fails through the catch-all with the reason logged, other rows unaffected.
- **Read-only save folder**: "Can't save there - pick another folder in Settings" (already).
- **Antivirus holding a file**: `_replace_when_free` (8 x 1 s retry) already guards the encode/
  thumbnail outputs; row-level the FILELOCK auto-retry covers it, and the new mapping gives the
  clear message the plan asked for.
- **Filename zoo** (macrons, emoji, accents, Chinese, Arabic, trailing dots/spaces, CON/NUL/
  COM1/LPT9, every illegal char, control chars, 200-char titles): nice_name handles them all
  (ASCII colon -> full-width, illegal chars -> space, trailing dots/spaces stripped, reserved
  prefixed, 120 cap) and a torture title creates real show/season folders on disk.
- **Network drive going offline**: same mechanics as the vanished folder (above);
  disk_free_gb walks to the existing parent and returns None on a vanished drive (caught) -
  the low-space gate degrades gracefully.

Needs owner decision: none. Both fixes are additive (new mapping rows; a prefix on a hidden
work folder name only).

### Gate results (final code, both Pythons, RR_TEST_BIN=the runtime snapshot's bin)

| gate | 3.14.6 | 3.12.10 |
|------|--------|---------|
| `unittest tests.test_royalripper` | **790 tests OK**, 219.0 s | **790 tests OK**, 219.9 s |
| pyflakes (`royalripper.py tests ripper`) | clean | clean |
| kwarg sweep | OK: 66 module functions | OK: 66 module functions |
| GUI smoke (`docs/_gui_smoke121.py`) | `== all good` | (same binary logic, run on 3.14) |

(790 = 750 baseline + 29 items-tests + 11 Phase-3 tests; no test deleted or weakened.
One transient error appeared on a single 3.12 full run and never again in two further
full runs - the leaked http.server socket in UpdateDownloadFullDisk's cleanup was
closed and the per-module census confirms 790.)

---

## Owner checks 1+2 on Phase 3 (2026-12-17, commit 146195980)

### Check 1 - the 11 Phase 3 scenarios, outcome and test names

| # | scenario (probe) | outcome | test(s) |
|---|------------------|---------|---------|
| P1 | disk full during a state-file save (write_atomic) | old file intact; the half-written `.new` temp is left and swept at the next startup | `test_a_full_disk_write_leaves_a_temp_the_startup_sweep_takes` (+ P1b sweep count) |
| P2 | antivirus holds the replace (WinError 5) | old file intact, temp cleaned, plain raise (callers swallow) | `test_an_antivirus_held_replace_leaves_the_old_file_and_no_temp` (new pin) |
| P3 | disk full through `save_queue` (the app's real call) | quiet, no crash, old queue.json intact, no temp litter | `test_a_full_disk_never_damages_the_queue_file` |
| P4 | save folder deleted mid-download (`move_finished`) | the folder is recreated and the file lands - now only when the drive root exists and the volume matches (check 2 below), else the queue pauses | `test_a_vanished_save_folder_is_recreated_and_the_file_lands` + the new SaveVolumeGuard / SaveFolderPause / GoneFolderRowFlow tests |
| P5 | antivirus holds the finished file's destination | logs `Couldn't move <file> into the save folder: ...`, moves 0, the file stays in the work folder (the row-level FILELOCK auto-retry covers the real run) | `test_a_held_destination_leaves_the_file_in_work_and_says_so` (new pin) |
| P6 | paths over 260 characters | saves fine on this PC (LongPathsEnabled=1; F3-3 stands - the app has no `\\?\` handling of its own) | `test_a_path_over_260_characters_still_saves` (new pin) |
| P7 | filename zoo: emoji, accents, Chinese, Arabic, trailing dots/spaces, reserved names, every illegal char, 200-char titles | `nice_name` sanitises all of them; the torture title creates real show/season folders | `test_every_title_makes_a_real_windows_safe_folder` (new) + existing `suite_tools.NiceNameTests` (illegal chars, full-width colon, CON) |
| P8 | free-space lookup on a partly-deleted path | `disk_free_gb` walks up to the live drive and reports it | `test_the_free_space_check_walks_up_to_the_live_drive` (new pin) |
| P9 | friendly mapping for disk full / access denied | already mapped (the save-drive-full and can't-save-there rows) | `test_disk_full_and_read_only_keep_their_plain_words` |
| P10 | reserved-name work folder (CON, NUL, COM1) | created fine on this Win11 PC; F3-2 fixed the older-Win10 `makedirs` failure | `test_reserved_names_get_the_underscore_prefix`, `test_ordinary_names_are_untouched` |
| P11 | disk full during the update download (`net.fetch`, local http.server) | plain raise, temp cleaned, the old file untouched | `test_a_full_disk_keeps_the_old_download_and_cleans_the_temp` |

The owner's named confirmations, specifically:

- **Disk full during a download**: yt-dlp's no-space stderr maps to "The save drive is full"
  (`test_disk_full_and_read_only_keep_their_plain_words`); the row fails through the worker's
  catch-all and the rest of the queue is unaffected (existing catch-all characterisation tests).
- **Disk full during a mux**: pinned end to end through `_recipe_finish` - mkvmerge fails, the
  ffmpeg fallback fails with "ffmpeg couldn't mux the file: ... No space left on device", that
  line survives the log filter (`keeps_item_line` keeps the "ffmpeg " prefix) and maps to
  "The save drive is full". `test_a_disk_full_mux_reports_the_drive_being_full` (new). No fix
  was needed - the fallback already carried the words; the test now guarantees it stays so.
- **Disk full during a queue save (old file intact)**: `test_a_full_disk_never_damages_the_queue_file`
  and the write_atomic pins above.
- **Network-drive save folder going offline**: the same mechanics as a unplugged stick - an
  offline/unreachable root is `os.path.exists == False` and `volume_serial == None`, so the new
  pause guard covers it (gone-drive tests; the SaveVolumeGuard tests exercise the exact
  root-gone path). A row that fails mid-download on the offline drive says the plain mapping.
- **Titles with emoji / Chinese / Arabic / trailing dots and spaces / every illegal character**:
  `test_every_title_makes_a_real_windows_safe_folder` (new, real makedirs + listdir round trip)
  and `suite_tools.NiceNameTests`.

### Check 2 - the vanished save folder pauses instead of writing anywhere (commit 146195980)

Design, as the owner specified:

- `jobs.volume_serial(path)` measures the volume serial number (Windows
  `GetVolumeInformationW`; POSIX `st_dev`) - the number `dir` shows for a volume. It survives
  the drive letter moving and dies with the stick, so it tells a swapped stick from the one
  the folder was last used on. None when unmeasurable (drive gone).
- The serial is **recorded while the folder was last fine** (`_record_save_volume`, called at
  every queue pickup before a row starts) and persisted in two hidden, non-widget settings keys
  (`outdir_serial` / `outdir_serial_path`) so a stick swapped while the app was closed is caught
  on the next start. The recorded serial is only trusted for the folder it was measured for.
- **Recreate only when the drive root still exists AND the volume matches**: `move_finished`
  now takes the recorded serial and raises `SaveFolderGone` (message: the owner's wording -
  "Your save folder on E:\ isn't there - plug the drive back in or pick another folder")
  otherwise. An unmeasurable volume falls back to the root check, never a spurious pause.
- **The queue pauses at every write-into-save-folder moment**, all through one helper
  (`_pause_for_save_folder`): the pickup gate before a row starts (mirrors the
  "Waiting - drive low on space" pause: log + one warning + one notification + stop), the audio
  row's `move_finished` (returns Stopped with the status "Waiting - save folder missing"; the
  completed files stay in the work folder and a later Start picks them up), the recipe route
  before it muxes into the save folder, and the worker catch-all when a row hits the gone drive
  mid-download (that row fails with the plain mapping; the rest of the queue waits for Start).
  Nothing is written anywhere while paused, and a second tripping row adds no second dialog.
- Both cases tested: drive gone (real missing drive letter on this PC) and a different volume
  on the same letter (patched serial) - at the `move_finished`, `save_folder_problem`, pickup,
  mid-download and recipe levels. 18 new tests.

Real-volume sanity on this machine: C:, Z: (the USB stick) and D: report distinct stable
serials; a missing letter reports None; a subfolder reports its root's serial.

Gate results (commit 146195980): 808 tests OK on 3.14.6 (220.1 s) and 3.12.10 (219.9 s);
pyflakes clean both; kwarg sweep OK: 66 module functions; GUI smoke `== all good`.

---

## Phase 4 - Network simulations (2026-12-17, commit 0d3a1cb61)

Local fake server only: an http.server whose handler plays every failure mode (plus raw
sockets for the RST and the trickle), pointed at the app's own paths - `net.fetch_text`,
`net.fetch`, `sites._api_json`, the per-site proxy table, the DoH fallback - and the real
worker loop for the outage arithmetic. Probe evidence: `opencode\p4\probe_phase4.py`
(findings below are the probe's, then made failing-first tests).

| scenario | finding | test(s) in tests/suite_phase4.py |
|----------|---------|----------------------------------|
| HTTP 403/404/503 | words already plain (refused / expired / rough patch) | `StatusWords.test_403/404/503_*` |
| HTTP 429 (+ Retry-After) | words plain; the site's own Retry-After header survives to the caller | `test_429_says_to_wait_a_while_and_keeps_retry_after` |
| HTTP 500 | GAP: no words - the row said "Failed - see the log" | FIXED: new FRIENDLY row -> `test_500_says_something_plain_too` |
| body stops halfway (300 of 1000) | GAP: `net.fetch` saved the truncated body as a complete file | FIXED: length check -> `FetchIntegrity.test_a_body_that_stops_halfway_is_not_saved_as_complete` |
| empty body (204) | lands as an empty file (pin) | `test_an_empty_body_still_lands_as_an_empty_file` |
| HTML block page where JSON was expected | GAP: the row showed the cryptic "Expecting value: line 1 column 1" | FIXED: `_api_json` plain raise + FRIENDLY row -> `BlockPageJson` (both tests) |
| HTML block page where video was expected | yt-dlp's own error, already mapped (unsupported url / not found rows) | existing `suite_sites`/`suite_queue` wording tests |
| very slow trickle | the timeout guards each read, not the whole download - a 20-byte dribble completes (pin) | `test_a_slow_trickle_is_not_cut_off_by_the_timeout` |
| stalled server (timeout) | TimeoutError at the set timeout; plain words; the quick-retry pattern matches (pin) | `Refusals.test_a_timeout_says_the_network_words` |
| connection reset (real RST) | GAP: Python's "[WinError 10054] ... forcibly closed" matched no friendly row (yt-dlp's "Connection reset by peer" already did) | FIXED: pattern extended -> `test_a_reset_connection_is_a_network_problem_not_see_the_log` |
| DNS failure | "getaddrinfo failed" words already plain (pin) | `test_a_dead_name_says_the_network_words` |
| DNS failure rescued by DoH | the global getaddrinfo wrapper + DoH works end to end (fake resolver, local server) (pin) | `CertAndDoh.test_doh_rescues_a_name_the_system_resolver_refused` |
| DoH knows nothing either | the original getaddrinfo failure surfaces with the plain words (pin) | `test_doh_without_an_answer_still_says_the_network_words` |
| TLS error | fetch_text falls back to the system downloader and the temp is cleaned (pin) | `test_a_certificate_error_falls_back_to_the_system_downloader` |
| proxy refusing | GAP: no plain words. (Also noted: Windows bypasses per-site proxies for loopback URL hosts - `proxy_bypass`; the test uses a real site host as the app does.) | FIXED: pattern extended -> `test_a_refused_proxy_is_a_network_problem_not_see_the_log` |
| offline mid-queue then back | rows fail individually, the queue keeps going, Start picks them up when the internet returns | `OutagePacing.test_the_queue_rides_out_an_outage_when_the_internet_returns` |

The plan's four checks:

1. **Every network call has a timeout** - pinned structurally (`TimeoutEverywhere`):
   `net.open_site` *requires* a timeout argument, the only `urllib.request.urlopen` in the
   tree is the one inside `open_site`, and every `open_site(` call site (ripper/, gui/,
   royalripper.py) passes one. The trickle test pins the useful half of the semantics:
   the timeout is per read, so a slow but alive download is never cut off.
2. **Retries back off and give up** - a network-text failure waits the full backoff
   (24 x 0.5 s sleeps, counted not slept) then tries once more; the row then fails with
   plain words and arms its ONE auto-retry about ten minutes later. That auto-retry
   brings its own quick retry, so a persisting outage costs a row exactly 4 attempts,
   then `item["retried"]` stops any further arming - it stays Failed until a human Retry.
3. **A whole-site outage doesn't burn through every row's retries in seconds** - three
   rows during an outage: each gets exactly its 2 attempts (initial + the waited-out
   quick retry), all rows still processed, stop_flag never set, and the spare auto-retry
   is spaced ~10 minutes later rather than burned immediately.
4. **Status text says what happened and what to do** - the four wording fixes above
   (500, truncated download, block page, refused proxy/reset) and the six plain-word
   pins that were already right (403/404/429/503, timeout, DNS).

Gates (commit 0d3a1cb61): 831 tests OK on 3.14.6 (226.7 s) and 3.12.10 (227.3 s);
pyflakes clean both; kwarg sweep OK: 66 module functions; GUI smoke `== all good`.

---

## Phase 5 - Tools and processes (2026-12-18, commit 52840b7fc)

The tool under test is always a local fake: a python script standing in for the exe,
launched through the app's own `popen` path (the queue's interceptor swaps args[0]),
so the real worker loop - `_worker_loop -> _run_item -> _run_item_with -> _run_ytdlp
-> _run_ytdlp_once` - runs unmodified. The only real tools touched are the local
ones under RR_TEST_BIN (ffprobe for the 0-byte gate, ffmpeg for a real mux),
skipped when absent. Probe evidence: `opencode\p5\probe_phase5.py`.

| scenario | finding | test(s) in tests/suite_phase5.py |
|----------|---------|----------------------------------|
| yt-dlp missing at spawn (Start checked it, antivirus deleted it in between - WinError 2) | GAP: the row said "Failed - see the log" (the "Could not run" line wasn't in the kept error lines) | FIXED: line kept + FRIENDLY row -> `ToolWontStart.test_a_missing_ytdlp_row_says_what_happened` |
| yt-dlp not executable / AV-damaged (WinError 193) | same GAP, same fix | `test_a_corrupt_ytdlp_row_says_what_happened` |
| yt-dlp missing at Start | the tools window opens before the worker starts (pin, structural) | queue.py start() L1099-1101, verified while probing |
| crashing immediately, no output | Failed, generic "Failed - see the log" (pin: a wordless crash has nothing to translate) | `OddOutput.test_a_tool_that_crashes_with_no_word_fails_plainly` |
| hanging forever + Stop | worker returns, the tool AND its spawned child are dead - verified in the process list via tasklist (pin) | `HungTool.test_stop_kills_a_hung_tool_and_its_children` |
| hanging forever + Pause | the tool is killed and the row lands Paused (pin) | `test_pause_kills_a_hung_tool_and_the_row_pauses` |
| Stop pressed while a tool is starting | the _set_proc race kills it at once (pin) | `test_a_tool_that_starts_while_stop_was_pressed_is_killed` |
| closing the app | close_app saves the queue first, then kill_all and live procs (pin, existing) | suite_gui close-order tests L702-757 |
| printing non-UTF-8 output | popen's errors='replace' rides it through; the run survives (pin; and no file saved -> not Done) | `test_non_utf8_output_does_not_break_the_run` |
| printing unexpected output (non-progress lines) | logged, never crashes the run - every fake-tool run exercises the parse_progress->None path (pin, incidental) | across the suite |
| exiting 0 with no output file | GAP: the row said "Done" with zero files | FIXED: fails with plain words -> `ExitZeroNoFiles.test_exit_zero_with_nothing_saved_is_not_done` |
| exiting 0 because already archived | stays Done - yt-dlp's own "has already been recorded in the archive" is the legitimate no-file exit (pin protecting the fix) | `test_the_download_archive_skip_stays_done` |
| producing a 0-byte file | the real-ffprobe Done gate catches it: one more download, then Failed "doesn't check out" (pin) | `ZeroByteAndMux.test_a_zero_byte_file_is_not_done` |
| ffmpeg missing at the mux | plain words + the existing FRIENDLY row (pin) | `test_mux_without_ffmpeg_says_where_to_get_it` |
| mkvmerge missing at the mux | falls back to a real ffmpeg mux and the file lands (pin) | `test_mux_falls_back_to_ffmpeg_when_mkvmerge_is_missing` |
| ffprobe missing | verify_media is silent (Done unchecked) - accepted, the setup window ensures the tools (pin, existing) | suite_queue L142 |
| N_m3u8DL-RE / aria2c missing | nm: pinned structurally in suite_protected (the captured runner registers its proc for Stop); aria2c: Start offers to install it (pin, existing) | suite_protected L809-814; queue.py start() L1102-1110 |

The plan's two checks:

1. **Hangs are detected and killed; no zombies after Stop, Pause, Remove or close** -
   Stop kills all tracked processes (`_kill_all` over `_running_procs`), Pause kills the
   row's processes, close runs both (order pinned in suite_gui). Remove never removes a
   Working row, so it has nothing to orphan. Verified by process list: `Popen.poll()` is
   not None after the kill, and the hung tool's grandchild is gone from `tasklist`
   output - the taskkill /T tree-kill is what keeps children from outliving Stop.
2. **Outputs are validated before a row says Done** - two gates: the new
   exit-0-but-nothing-saved guard (a silently misbehaving tool can no longer read as
   Done), and verify_media's real-ffprobe duration check on every finished file (a
   0-byte or truncated file gets one more download, then "doesn't check out").

Gates (commit 52840b7fc): 849 tests OK on 3.14.6 (225.0 s) and 3.12.10 (227.1 s);
pyflakes clean both; kwarg sweep OK: 66 module functions; GUI smoke `== all good`.
(A first full-suite run on 3.14 had one failure that vanished in every grouped and
repeated run - first treated as a flake; the owner asked for the cause and it was
found and FIXED, not waved off - see follow-up item 3 below.)

The owner reopened Phase 5 with three items - all closed the same day (code+tests
in commit e5ad6fc78, this doc in the next):

**1. Automatic hang detection - the per-row watchdog.** A download tool that prints
nothing new AND grows no file for 10 minutes (`WATCHDOG_DOWN = 600`) is hung: its
process tree is killed (`kill_tree`, children included) and the row fails with plain
words - "yt-dlp stopped responding - it was stopped after 10 minutes with no
progress; Retry to try again." - and the queue carries on to the next row. The
silent mux/encode steps get the longer 30-minute limit (`WATCHDOG_MUX = 1800`),
judged by file growth alone (they legitimately go quiet; their output file keeps
growing while they work - the growth signal was proven with a silent 1 KB/50 ms
grower). Live recordings are exempt - a live stream's quiet spells aren't a hang.
What counts as progress: new tool output (one shared log hook per app, keyed by the
worker thread's row id, so 2-3 rows at once never refresh each other's clocks) or
any file in the save folder newer than the row's start that has grown or changed
(yt-dlp's .part, the mux's .mrtmp, the encoder's .mrenc). After a kill the stall
clock restarts, so the next tool (ffmpeg falling in for a hung mkvmerge) gets its
own full window. To make the muxers watchable AND stoppable, `mux_pack` /
`mux_mkvmerge` moved onto `jobs.run_row_tool` (Popen + communicate) with an
`on_start` hook that registers the process like every other tool - which also means
Stop and Pause can now cancel a running mux (before, a mux ran to completion even
after Stop, untracked). Tests: the `Watchdog` class in suite_phase5 (5 tests, fake
hung tool + a 40x-scaled `watch_clock`): hang -> the row fails with the plain words,
the queue finishes, the when-done action still fires; a silent grower and a chatty
tool stay alive; a live row gets no watchdog; a hung real-mux run is killed after
the longer limit and the row lands Failed. The limits are plain module constants
(not Settings) and the whole mechanism is overridable per app (`watchdog_down` /
`watchdog_mux` / `watchdog_tick` / `watch_clock`) so tests run in seconds.

**2. The Phase-1 subprocess.run census, redone fresh** (the tree moved since F1-5):
every remaining no-timeout call now has one, or a documented reason.
- `jobs.mux_pack` / `jobs.mux_mkvmerge` - no fixed timeout ON PURPOSE: the row
  watchdog owns their timing (a fixed timeout would kill a legitimate long encode
  or a slow-disk mux); pinned by the structural test's allowlist.
- `jobs` live-recording .ts -> MKV tidy - timeout=1800, caught into the existing
  "kept it as .ts" fallback (a TimeoutExpired there used to crash uncaught and lose
  the recording's tidy-up).
- `tools` 7zr unpack - timeout=600 + a plain RuntimeError.
- `tools` build-probe tkinter - timeout=120 + the existing plain RuntimeError path.
- `tools` build-probe pywidevine - timeout=120 -> falls into the pip-install
  fallback (which also fixes a latent crash: after a probe exception the old code
  read `check.returncode` on None).
- `tools.kill_tree` taskkill - timeout=30 + swallow: the kill is best effort and
  Stop/Pause must never go down with a hung taskkill.
- `update` --update-to (both attempts) - timeout=600; the outer handler already
  says "Couldn't update yt-dlp: ...".
- `royalripper.py` vtt->srt (L2456) - report-only, inside the R1 block.
A structural test (`SubprocessTimeouts`) walks the AST of royalripper.py and every
ripper module and asserts `timeout=` or the documented allowlist, so a new call
site can't land silent.

**3. Yesterday's "transient" named - with a cause, so not a flake.** It was
`tests.suite_saves.QueueSaveAsyncTests.test_a_final_save_skips_the_pacing_window`.
Yesterday's run lost the evidence because its output was filtered through
`Select-Object -Last 4`; today the full suite was rerun under the same foreground
load (pyflakes + kwarg-sweep loops while the suite ran) with the output tee'd
(`logs/p5_repro1.log`): failures=1, same test, same assertion. Cause: the test
waited 3.0 s for the final (window-cutting) queue save while the saver's pacing
window was 5.0 s - only 2 s of slack for a loaded machine; the write itself lands
within tens of milliseconds. Fix: window 30 s, bound 8 s (a regression only shows
up after a full window, so prompt < 8 s vs windowed > 30 s keeps the teeth while
swallowing the load), plus the missing addCleanup for the patched interval.
Verified 3x green under the same load that killed the old bound.

Gates after the follow-ups: 855 tests OK on 3.14.6 (237.0 s) and 3.12.10 (235.7 s);
pyflakes clean both (royalripper.py + tests + the whole ripper/ tree, 28 files);
kwarg sweep OK: 66 module functions; GUI smoke `== all good`.

## Phase 6 - Time and scheduling (2026-12-18, commit 62d2ce889)

The plan's scenario list, pinned with fake clocks in the new `tests/suite_phase6.py`
(14 tests, ~1 s): a DST change in Australia/Sydney during a scheduled "Start at",
midnight rollover, the PC clock jumping, sleep/resume mid-download and mid-60-second
countdown, the watch-list daily check after a week offline, leaving-soon dates
across time zones, expired items - nothing fires twice, nothing fires never,
countdowns can't be skipped. Everything runs on fakes: a `_FakeZone` (AEST/AEDT
rules in miniature, offset decided by the UTC instant, CRT-style standard-time
resolution for ambiguous and skipped hours) is patched in as the queue's `time`
module, so the arming tests don't depend on the machine's zone at all; the
countdown tests drive `_FakeRoot` timers directly; the watchdog tests run the real
watchdog thread against a controllable fake clock and a short python child
(15 tests after the owner's sleep follow-up, ~2 s).

**One production bug came out of it, failing-first** (`_watch_progress` in
queue.py): the growth sampler's recency floor was `item["started"] - 5` on the
wall clock. If the PC's clock steps BACKWARDS mid-row (an NTP correction or a
manual change), every file written after the step carries an mtime behind the
row's start - permanently invisible to the sampler, so a silently working mux or
encoder (no output lines, growth its only progress signal) would be read as hung
and killed at the first look past the limit. Fix: the floor is now
`min(started, time.time()) - 5` - it can never sit in the future, so post-step
files are seen, while pre-row junk in the save folder still doesn't count as
progress on the first look. Red first (`test_a_clock_step_backwards_cannot_blind_
the_growth_check` killed the grower at clock+35), green after; suite_phase5's 18
watchdog pins stayed green.

Everything else passed as-is - the pins are characterisation proof:
- Timed start (`TimedStartClockTests`): arming across the Sydney spring change
  (Sat 23:30 AEST -> Sun 03:30) arms 3 h, not 4 (the skipped hour is not waited
  through); across the fall change (Sat 23:30 AEDT -> Sun 02:30) it arms 4 h, not
  3 (the repeated hour is lived twice); both come from the code already resolving
  the target through `time.mktime` with isdst left to the CRT - the pin is that
  wall time, not a seconds-per-clock-hour delta, is what gets armed. "Tomorrow
  00:05" from 23:58 arms 7 minutes (mday+1 normalisation), and the label says
  "00:05 tomorrow". A clock jump after arming can't make the start fire twice or
  never: the armed delay is a promise, firing pops the timer state, and nothing
  is left to fire again.
- When-done countdown (`WhenDoneResumeTests`): the 60-second countdown is a
  number counted down by 1-second ticks, not a wall-clock deadline - a sleep in
  the middle (no ticks for half an hour) just extends the wait, the Cancel
  window survives, the power command fires exactly once at the end, and a fresh
  countdown after a post-gap cancel still runs its full length once.
- Watchdog under sleep (`WatchdogResumeTests`): a sleep SHORTER than the limit
  never kills a healthy row (the stall clock is under the limit when the ticks
  resume); a sleep PAST the limit with no output and no file growth kills the
  tool's tree and says so in plain words - which is the honest reading, since
  the row genuinely made no progress for longer than a full window.
- Watch list (`WatchListCatchUpTests`): a stamp a week old (the PC off, or the
  app closed) checks exactly once, never twice the same day, and the hourly
  loop re-arms either way; an episode whose air day arrived while offline is
  picked up on the next hourly pass even with a fresh stamp and the daily
  engine off; an empty watch list, a busy tools moment, or a missing yt-dlp all
  stay quiet but keep the loop alive (nothing fires never).
- Leaving soon (`LeavingSoonClockTests`): seven real days across either Sydney
  change still read "in 7 days" - calendar-day counting in the viewer's zone,
  never blocks of 24 hours (a naive seconds-floor would say "in 6 days" across
  the spring change on this machine); the label's day part is always the same
  conversion the Leaves column shows. An entry whose leaving date has passed is
  out of the leaving-soon panel whatever the window says, the window's far edge
  is inclusive, and its label reads "gone". ("Across time zones" is pinned as
  the zone-consistent day arithmetic: both timestamps go through the same local
  conversion, so a site's UTC instant and the viewer's clock never disagree
  about what day it is.)

**Owner follow-up (same day, commit 5973c475c): a sleep or hibernate must never count
as a hang.**
The first cut of the watchdog would kill a healthy row that "went quiet" only
because the PC slept through its whole window. Now the watchdog watches its own
pulse: a gap between two of its own ticks far longer than the tick interval
(`WATCHDOG_SLEEP = 120` seconds - the tick itself is 5) is the PC having slept,
not a tool hanging. The loop that notices resets EVERY running row's no-progress
clock to "now" and logs one plain line - "The PC was asleep - downloads carry
on." - exactly once no matter how many rows were running (the shared tick stamp
makes the first loop to notice the waker and silences the rest; a fresh row
re-anchors the stamp, so a long quiet spell between runs can't be misread as a
sleep). A wall-clock step on its own - no tick gap - still resets and kills
nothing, and the row is killed only if it then shows no progress for the FULL
limit after waking. The 60-second countdown already extends through a sleep
(its ticks are counted, not wall-clock - kept as was), and the watch-list hourly
timer carries on across a sleep the same way (a missed `after` fires once on
resume; the week-offline catch-up test pins exactly that), so neither needed a
change - only the pins that say so. Test changes: the Phase 6 sleep test was
rewritten to the owner's contract (survive the sleep, one wake line, then die
only after a full silent window post-wake - the fake clock "flows" after the
wake, the way a real monotonic does, since a standing-still fake clock makes
every later jump look like another sleep); a new two-row test pins the
app-wide reset and the once-only line; the short-sleep and backwards-step tests
now also assert no wake line was logged.

Gates after the follow-up: 870 tests OK on 3.14.6 (243.6 s) and 3.12.10 (238.5 s);
pyflakes clean both Pythons; kwarg sweep OK: 66 module functions; GUI smoke
`== all good`.

## Phase 7 - Scale and responsiveness (2026-12-18, commit caaa9c3e1)

The UI-thread watchdog (`UiWatch` in tests/_common.py): a heartbeat `after`
callback re-arms itself on the Tk thread; `run()`/`pump()` bracket each
operation and the heartbeat records any gap between two of its own beats that
outlasts the 200 ms limit - exactly a stretch in which the window couldn't
answer an event (a slow callback, a blocking call inside one). `__exit__`
raises naming the slow operations, so a test fails on the stall itself, not on
some later symptom; no monitor thread is needed because the test thread IS the
Tk thread here. Its own pins: a healthy window passes, a 300 ms operation is
caught by name, a stall inside the pump (a slow scheduled callback) is caught,
and the limit keeps headroom.

Ran against the real App, constructed the smoke's way (withdrawn root, recorded
dialogs, stubbed size probe, the auto-checkers parked so the watchdog measures
the scenario itself and nothing else):

- a 1,000-row queue built, sorted, summarised, 400 row updates flushed - no
  stall (the per-row move sort is fast enough at this size);
- a 50,000-entry history: fill (the 2,000-row display cap holds), three
  searches, clear, sort of the shown rows, scroll - no stall (the search
  rescans all 50,000 entries per keystroke and still stays under the limit);
- 200 watched shows listed over a 20,000-line archive - no stall on a warm
  cache, but the leaving-soon fill read the archive once per row (1,201 opens
  for one fill). Found and fixed failing-first with a structural pin (count
  the opens, <= 2 per fill): `_fill_leaving` now takes the archive set its
  caller already read - one read per fill, not one per row;
- a 5,000-line log flushed into the log box (appends already off-thread; the
  box trims at 3,000 lines) - no stall;
- 300 links added at once (validate, enqueue, settings write, summary) - no
  stall;
- the plugin catalogue filtered per keystroke over 400 rows - no stall.

Blocking-call audit around the window: log appends and the history/queue saves
already run on their saver threads; the plugins' GitHub fetch already runs in
the background; `save_settings` writes the small settings file on the UI path
(an atomic replace, milliseconds); Stop/Pause's `kill_tree` taskkill stays
synchronous on purpose (Stop must be sure the tree is dead before the row
retries; bounded at 30 s, normally tens of ms). Nothing else blocking was
found by the scenarios.

Growth bounds, both red first (the pieces didn't exist), then green:

- `history.jsonl` was append-only forever. Now `HISTORY_CAP = 10000` /
  `HISTORY_SLACK = 1000`: once the file holds more than 11,000 entries, the
  history saver's thread rewrites it atomically (a kill mid-rewrite leaves the
  old file) down to the newest 10,000 lines - raw bytes moved, nothing
  re-parsed. A year of 40-downloads-a-day use ends at 11,045 lines and under
  5 MB, newest entry intact;
- the daily logs `royalripper-YYYY-MM-DD.txt` piled up forever. Now the log
  saver's thread prunes them once a session to the last `LOG_KEEP_DAYS = 30`
  days - today's file and anything not a dated royalripper log untouched. A
  year of daily files prunes to 31;
- the plugin cache and the scaling diagnostic are whole-file rewrites - bounded
  by nature, nothing to add.

Gates: 883 tests OK on 3.14.6 (244.8 s) and 3.12.10 (243.9 s); pyflakes clean both
Pythons (the changed gui modules included); kwarg sweep OK: 66 module
functions; GUI smoke `== all good`.

## Owner changes after Phase 7 (2026-12-18, commit a0daa391c)

The owner approved Phase 7 with three changes before Phase 8:

1. Sleep-is-not-a-hang confirmed in place - commit `5973c475c`, with the
   rewritten Phase 6 sleep tests (suite_phase6 `test_a_sleep_is_never_a_hang_
   until_the_row_wastes_its_window` L321 and `test_two_rows_wake_together_and_
   the_line_is_logged_once` L357). No new work.
2. Log prune keeps **90 days** (the owner's Phase 0 decision), not 30 - and it
   can never take a log a problem report would include:
   `checkup.make_problem_report` zips the 3 newest daily logs by mtime
   (checkup.py L349), so `_prune_old_logs` now always keeps the 3 newest dated
   logs (`REPORT_LOGS = 3`) whatever the keep window - a report's third slot
   is often today's own log, so a tight window leaves today's + the 2 newest
   old logs. Tests: the year-of-use test asserts a 60-day-old log survives;
   a new pin prunes with `keep_days=0` and expects exactly the report's 3;
   the once-per-session wiring test uses six stale logs with true mtimes.
3. History compaction **removed** (owner: deleting old history is a
   user-visible behaviour change and wasn't asked for; history grows ~1.2 MB
   a year and 50,000 entries already ran without stalls).
   `HISTORY_CAP`/`HISTORY_SLACK`/`_hist_compact` are gone, nothing re-parses
   or deletes. In its place the owner's load budget: a 100,000-entry history
   (19.8 MB on disk) must load at startup in under 1 second - measured
   **0.62 s** - and the History tab at 100,000 entries stays under the
   200 ms watchdog (fill, three searches, clear, sort, scroll). The scale
   scenario now runs at 100,000 entries and passes.

Gates: 884 tests OK on 3.14.6 (245.5 s) and 3.12.10 (244.3 s); pyflakes clean both
Pythons; kwarg sweep OK: 66; GUI smoke `== all good`.

## Phase 8 - Optimisation (2026-12-18, commit 5acdc369b)

Method: the Phase 0 sandbox and runner, unchanged (`make_sandbox.py` +
`baseline.py`, pythonw, `RR_BASE_DIR` in the sandbox, 3 cold starts, median) -
a fresh **before** on today's code, since Phases 1-7 already moved the
baseline: **1.67 s** median to "Ready." (56.4 MB WS / 36.7 MB private).

Attribution of the 1.67 s: warm imports 0.525 s (of which `ripper.paths`
module body 169 ms - `platform.machine()` measured 178 ms standalone: on
Windows `platform.uname` walks WMI), `tk.Tk()` 0.168 s, construction 0.436 s
profiled - of which `apply_theme` -> `set_titlebar_dark` ->
`update_idletasks` **0.268 s** (a forced synchronous geometry pass over the
159 widgets just built) and `_build` 0.134 s - plus interpreter boot and the
`after(300)` window the tool check waits for before logging "Ready.".

Two changes cleared the 10% bar; both in `ripper/` (R1 untouched):

- `ripper.paths`: the startup ARM check reads
  `PROCESSOR_ARCHITEW6432`/`PROCESSOR_ARCHITECTURE` - the exact expression
  CPython's own `platform.uname` uses on Windows (verified in
  C:\Python314\Lib\platform.py L877-878) - instead of calling
  `platform.machine()` (~178 ms). Other systems keep `platform.machine()`.
  ~10.7% of the before number.
- `ripper.jobs.set_titlebar_dark`: the `update_idletasks()` layout flush now
  runs only for a **viewable** window. At startup the root isn't mapped yet,
  so the flush forced the whole pending widget-tree geometry pass
  synchronously (~268 ms) before "Ready." - the title bar takes the DWM
  attribute at its first paint anyway. Theme toggles on shown windows keep
  the old flush exactly. ~16% attributed.

**After: 1.371 s median** (1.365 / 1.371 / 1.512) = **17.9% faster** cold
start (0.30 s saved); memory also 54.0 MB WS / 36.3 MB private (from
56.4 / 36.7). Suite 884 -> 887 with the two behaviour pins
(`tests/suite_phase8.py`: `_arm_arch` answers the WOW64-precedence env
cases; the flush runs only for a viewable window).

Measured and skipped (the plan's rule: under 10% or harder to read = skip):

- idle CPU: Phase 0 measured 0.10% of one core, already event-driven - no
  polling loop to convert. Not touched.
- memory with a large history: a sandbox seeded with a 100,000-entry
  history (20.9 MB file) starts to "Ready." in 2.12 s and holds **147.6 MB
  WS / 129.9 MB private** (~94 MB over the empty install, ~1 KB per parsed
  entry). The only real lever is a lighter in-memory form or a shared-keys
  parse - both slow the parse the owner just budgeted at 1 s for 100k
  (measured 0.62 s), for a gain that's marginal and a readability cost.
  Skipped with the number recorded.
- re-reading unchanged files: history is already cached behind an
  (path, mtime) key; the archive is read once per fill (Phase 7); settings
  and stamps are read once at start. Nothing hot re-reads a file per row or
  per tick.
- hot regexes: the hot per-line scrub table in `ripper/logs.py` is compiled
  once at module level, as are the other steady-state patterns; the
  remaining literal `re.` calls sit in cold paths and ride `re`'s own
  pattern cache - a compile-once sweep measured as a no-op, skipped.
- lazy imports of the urllib chain (http.client/email/ssl, ~56 ms, 3.4%)
  and lazy tab builds (~60 ms, 3.6%): both under the bar.

Gates: 887 tests OK on 3.14.6 (241.8 s) and 3.12.10 (242.0 s); pyflakes clean
both Pythons; kwarg sweep OK: 66; GUI smoke `== all good`.

## Phase 9 - Update path robustness (2026-12-18, commit f5ebd4bf4)

Method: `tests/suite_phase9.py` drives the real 1.4.1 updater (`ripper/update.py`) with a
faked network (fetch writes a real release-shaped zip into the staging folder locally), and
runs the generated `install-update.bat` for real - robocopy ships with Windows - against a
fake install folder whose `Update RoyalRipper.bat` is a stub that leaves a sentinel file
when the chain reaches it. The kill points are simulated the way the failures actually
happen: the download stops halfway, the zip arrives truncated, the checksum lies, a previous
attempt's staging couldn't be removed, a file in the install folder is held open while
robocopy runs. After every one of them: the install's own files are byte-identical (or the
new files are all there and the chain reached the update bat), and the next update attempt
succeeds.

Three fixes, each failing-first:

- **F9-1 (crash): a leftover staging folder broke the next update attempt.**
  `prepare_app_update` starts with `shutil.rmtree(APP_UPDATE_DIR, ignore_errors=True)` and
  then `os.makedirs(APP_UPDATE_DIR)`. On Windows a directory that is a process's current
  directory (the failed copy's console sitting at its `pause`) or that holds a read-only
  file can't be fully removed - `ignore_errors` swallows it and `makedirs` then raises
  FileExistsError, so the GUI shows "Couldn't get the update" and no further in-app update
  works until the folder is deleted by hand. Reproduce: seed `bin/.app-update` with a
  read-only file, run `prepare_app_update`. **Fixed**: `os.makedirs(APP_UPDATE_DIR,
  exist_ok=True)` - the next attempt proceeds over the leftover (which rides along
  harmlessly; the startup sweep in `window.py` removes it once an update installs).
- **F9-2 (data loss): a power cut mid-copy left an install no update could ever fix.**
  The copy stage (`install-update.bat`'s robocopy) runs after the app exits; a kill there
  leaves a mixed install (some new files, some old). That is recoverable by re-running the
  update while the local VERSION is still old (robocopy is re-runnable) - but the moment the
  new `ripper/paths.py` (where the app's VERSION lives) had been copied, the local version
  equalled the remote one and
  `check_app_update` offered nothing: stuck half-updated. **Fixed with a pending marker**:
  `prepare_app_update` now writes `bin/.update-pending.json` naming the target version right
  after the install script is written, and the next start resolves it
  (`finish_pending_update`, wired into the window construction beside the existing staging
  sweep): this version == target -> the copy finished, marker and staging go with one plain
  line ("The update to v9.9.9 finished."); this version < target -> the copy was cut short,
  the marker stays so the same update is offered again, one plain line says so ("The last
  update to v9.9.9 didn't finish installing - Royal Ripper will offer it again."); a marker
  older than this install is stale and goes without a word. The marker logic is pinned at all
  three corners, and the wiring is pinned against the real App (Phase 7's construction
  harness). (The copy order this section first assumed - `ripper/` before the root files -
  turned out to be backwards: robocopy copies a folder's own files before its subfolders, so
  the release zip's root files land first. The follow-up section below measures the real
  order and makes a whole install enforced rather than assumed.)
- **F9-3 (data loss): a failed exe rebuild lost the exe for good.** `Update
  RoyalRipper.bat` deleted `RoyalRipper.exe` and then rebuilt it; a power cut (or a failed
  PyInstaller) in between left NO exe - and because the bat decides whether to rebuild with
  `if exist "RoyalRipper.exe"`, every later run skipped the rebuild, so the exe never came
  back without a manual rebuild. The build itself (`build_exe`) copies the fresh exe over
  the old one (shutil.copy2 overwrites), so the delete was purely harmful. **Fixed**: the
  delete line is gone; a failed build leaves the old working exe in place under the bat's
  `:failed` message.

Held the line - simulated and pinned, no fix needed (the design already survives them):

- kill during download (partial zip in staging), kill after unzip (complete staging), kill
  during the script write: the install is untouched in every case (everything happens inside
  `bin/.app-update`), and the next attempt starts from a clean staging;
- corrupt/truncated zip: refuses with a plain message, install untouched, next attempt OK;
- SHA mismatch: refuses ("doesn't match the published checksum"), install untouched, next
  attempt OK;
- disk full mid-copy: robocopy exits 8+ and the bat's `:failed` branch fires - pinned by
  the same branch the locked-file test exercises (plain words, "Your settings and downloads
  are untouched");
- a locked file during copy (the antivirus case): the REAL generated bat, run against an
  exclusively locked file - robocopy retries 5x2 s, fails with errorlevel 8, the bat prints
  the failed message and exits 1, the locked file is untouched and the chain never reaches
  Update RoyalRipper.bat; release the lock, run again -> the copy completes and the chain
  reaches the update bat (the next attempt succeeds, robocopy being re-runnable).

The install script's wait loop and its pid list (including the frozen exe's parent) moved
into `_install_script(src, version, pids)` so the tests can run the REAL bat with an empty
pid list; `prepare_app_update` passes the real pids. No behaviour change.

Suite 887 -> 900 with the phase's 13 pins. Gates: 900 tests OK on 3.14.6
(255.3 s - the first 3.14 run failed one timing-sensitive save-pacing test
under ambient load; it passes in isolation and on the full rerun) and
3.12.10 (255.4 s); pyflakes clean both Pythons; kwarg sweep OK: 66; GUI
smoke `== all good`.

## Phase 9 follow-up - the mixed install, proven and rescued (2026-12-18, commit 6a2077517)

The owner asked for proof that every half-copied combination reaches the recovery without
crashing on import - and, if any combination can crash before the window opens, for the
resume step to move into the launcher bat.

The copy order, measured (robocopy /L over a release-shaped tree): robocopy copies a
folder's OWN files first (alphabetically), then its subfolders. The release zip's root
files - .gitignore, README.md, RoyalRipper.bat, SECURITY.md, Update RoyalRipper.bat,
build_exe.bat, royalripper.py - all land BEFORE bin/ and ripper/ do. Two consequences:

- every state with a partial ripper/ necessarily has the NEW launcher bat on disk, so a
  rescue living in that bat covers exactly the states that need it;
- a state with an OLD launcher bat has ripper/ untouched (fully old, self-consistent), and
  since the app module copies after the bat, an old bat means an old app module too - the
  VERSION stays old and the update is simply offered again.

The matrix (`tests/suite_phase9.py MixedInstallTests`, a miniature of the real startup
order: the entry imports ripper.update, prunes stale modules per ripper/MANIFEST.txt, then
imports the GUI; the new tree adds ripper/saver.py the way 1.4.2 really did, and the new
MANIFEST no longer lists the old helper). Each combination, the entry run directly first
(no rescue), then through the REAL launcher bat:

| combination | before the fix (direct run) | after (real launcher bat) |
|---|---|---|
| new entry + old modules | started on the OLD modules (paths=1.4.1) | the launcher finishes the copy; starts new (paths=9.9.9) |
| old entry + new modules | started (paths=9.9.9) | unchanged - starts (paths=9.9.9) |
| half-copied ripper/ (new gui/window.py, ripper/saver.py not yet) | **crash**: ModuleNotFoundError: No module named 'ripper.saver' | rescued; starts new |
| new MANIFEST + old modules | **crash**: ModuleNotFoundError: No module named 'ripper.legacy' - the startup prune deleted the old helper the still-old GUI imports | rescued before the prune; starts new |
| no marker, no staging (a plain start) | started on its own modules | the rescue is skipped entirely (paths=1.4.1) |

Two of the owner's named combinations crashed before the window ever opened, so the
prescribed fix went in: `RoyalRipper.bat`, right after the bat-version stamp, re-runs the
same robocopy from `bin\.app-update` over the install (while `bin\.update-pending.json`
AND `bin\.app-update` both exist) BEFORE Python starts, then continues - on failure, one
plain line. The bat never touches the marker or the staging: the app itself still resolves
the marker and says finished or offer-again (pinned in the Phase 9 wiring tests). A
completed update's next launcher start just re-skips identical files, near free. In the
tests the real bat gets a real pythonw via a `bin\python` junction to the running
interpreter, and the started app module reports which tree it imported through a sentinel
file - so every row above is the real launcher, real robocopy, real import.

## Phase 10 - Owner review (2026-12-18)

The whole sweep at a glance, for the owner's decisions before FINAL.

### Counts by severity and status

36 recorded findings across the phases (the table above plus each phase's inline
findings; the two crashing combinations of the mixed-install matrix each counted
as one crash finding):

| severity | fixed | won't fix / no fix | harmless |
|----------|-------|--------------------|----------|
| crash | 3 (F9-1 leftover staging; the half-copied ripper/ and the new-MANIFEST prune, both via the launcher rescue) | - | 1 (F1-6 - no thread ever touches tkinter) |
| data loss | 7 (F1-3 encoding, F2-1 atomic writes, F2-2 corruption quarantine, F2-3 BOM settings, F2-5 single instance, F9-2 pending marker, F9-3 exe rebuild) | - | - |
| wrong result | 12 (F2-4 mojibake; F3-1/F3-2 row words + device names; Phase 4's 500 / truncated body / block page / reset / refused proxy; Phase 5's missing tool / corrupt tool / exit-0-no-files; Phase 6's backwards clock) | 1 (F1-7 - a microsecond-wide, self-healing proxy-map tear) | - |
| slow | 4 (F0-2 log pile-up, F1-5 timeouts, Phase 7's per-row archive reads, Phase 8's 17.9% start) | 1 (F0-1 per-row opts - owner's call, kept) | - |
| cosmetic | 2 (F0-3 scaling_debug, F2-6 stamps) | 4 (F1-1 ruff, F1-2 bandit, F1-4 open-without-with, F1-8 vulture) + 1 info (F3-3 long paths - OS opt-in) | - |

28 of 36 fixed, 6 consciously kept with reasons, 1 proven harmless, 1 informational. Two
owner changes reversed or retuned earlier work (history compaction removed in favour of
the 1-second/100,000-entry load budget; the log window set to 90 days with the 3 report
logs protected). Phase 8 also measured-and-skipped with numbers (idle CPU, large-history
memory, lazy imports) - recorded, not open.

### The top 10 fixes, in plain words

1. **A crash can't eat your queue any more.** Every state file is written atomically (a
   kill mid-write leaves the old file intact), and a corrupt file is kept as
   `<name>.broken` with one plain log line instead of silently resetting to defaults.
2. **Two copies of the app can't fight over one folder.** The second start says so and
   refuses; the lock is the OS's own, so a crashed copy leaves nothing to clean up.
3. **A power cut mid-update can no longer leave a half-updated install.** The update
   leaves a pending marker; the launcher finishes the copy before Python starts, and the
   app says plainly whether the update finished or will be offered again.
4. **A failed exe rebuild no longer deletes your exe**, and a leftover update-staging
   folder no longer blocks every later update attempt.
5. **Emoji titles and non-English PCs**: every file read and write is UTF-8; old
   cp1252-encoded files upgrade themselves exactly once, and "Māori Weather 🎬 Pokémon"
   round-trips through every writer.
6. **A hung download tool is caught and killed** after 10 minutes with no progress (30
   for silent muxes, judged by file growth), its whole process tree with it, in plain
   words - and a PC sleep never counts as a hang.
7. **Network trouble speaks plainly**: server 500s, block pages, refused proxies, reset
   connections and downloads cut in half used to say "Failed - see the log" (or save half
   a file as complete); each now says what happened and what to do.
8. **A vanished or swapped save drive pauses the queue** instead of writing somewhere
   wrong - the app remembers the drive's serial number, not just its letter.
9. **Nothing hangs forever and nothing pretends to succeed**: every subprocess call has a
   timeout (the muxes deliberately owned by the watchdog instead), and a tool that exits 0
   without saving anything is no longer reported as Done.
10. **The app starts ~18% faster** (1.67 s -> 1.37 s median to "Ready." on this PC) and
    no longer litters scaling_debug.txt into the app folder at every start.

### Every "Needs owner decision" item

None open. Phase 3 recorded "Needs owner decision: none", and every owner-tagged status in
the table was decided at its own phase (F0-1 kept; F1-3 overturned into a fix; the log
window 90 days; compaction removed). The decisions left are FINAL's: approve the release,
the VERSION bump and the README wording.

### Every R1 report-only item

R1 = `royalripper.py` L76-L2636, the Widevine block - reported, never edited; the suite's
hash test pins it byte-for-byte:

- F1-4: two `open()` calls outside a `with` - the CDM FileIO keeps its handle on purpose;
  `open(dst, "wb").close()` closes at once. Harmless by design.
- F1-5: the vtt->srt `subprocess.run` without a timeout (L2456) - the only remaining
  no-timeout call in the whole tree.
- F1-8: `WIDEVINE_KEYS_CACHE_FILE` (L299) is a genuinely unused constant.
- (F1-1/F1-2 style hits also sit inside R1 - counted, never touched.)
- Standing offer from F1-7 if the owner ever disagrees with "won't fix": the proxy map can
  be swapped whole instead of mutated in place - one line, on request.

### Suite and gates across the sweep

722 tests at Phase 0 -> 907 today (suite_phase9's mixed-install matrix added 5, the
write_atomic reader tests 2); every phase's gates were green on both Pythons at its own
commit, each documented in its section above. The load experiment the owner ordered
(full suite 3x per Python with one heavy process running) plus a 32-way stress run per
Python: the six owner-spec runs are all green - 3.14 OK/OK/OK, 3.12 OK/OK/OK, 907 tests
in 263-266 s per run - and the two 32-way stress runs failed 7 of 907 on 3.14 and 5 on
3.12. The loaded runs caught two real bugs on the way - a
frozen-clock trap in the new pacing tests themselves, and write_atomic losing a save
when a concurrent reader held the target (both fixed, both told in the Phase 9
follow-up section above). Under 32-way saturation the remaining drops were the suite's
wall-clock budget tests (the 100k-entry history budget, the 200-show and 5000-line-log
responsiveness pins and the phase 5 watchdog trio), which assert real elapsed time by
design; they are load-weather, not pacing regressions - and the owner's decision 1 moved
them to tests/suite_perf (run alone), after which the 32-way stress passes the main suite
clean; see FINAL below.

## FINAL - release prep and the full rehearsal (2026-12-18/19, commits 873b30a1d + 32286aa63)

Version 1.4.2 stamped everywhere it is pinned: `royalripper.py`, `ripper/paths.py` (+ its
docstring), the three launcher bats (binary marker replace, BOM-free/CRLF/`@echo off` kept),
suite_net's and the GUI smoke's VERSION checks, README ("New in 1.4.2" in plain words + the
History line), ARCHITECTURE.md (the VERSION literal, the new saver.py/lock.py module-table
rows, the perf gate in the Tests section). Release zip built with `tools/make_release.py`:
`logs/rel142/RoyalRipper-v1.4.2.zip` - 39 files (saver.py and lock.py new aboard), 339,030
bytes, SHA-256 `ff2e6060537fe2fedc5e9289002153cdfc5270c8dad6774bde5373c265c953e5`,
SHA256SUMS.txt written and verified byte-for-byte; verify_zip checked sums, versions,
modules, MANIFEST, bat stamps, the rescue line, no empty files, no strays, no secrets.
VirusTotal: **0 of 64 vendors flagged** -
https://www.virustotal.com/gui/file/ff2e6060537fe2fedc5e9289002153cdfc5270c8dad6774bde5373c265c953e5
(the README's VT line still points at 1.4.1's zip; the owner re-points it after publishing -
a zip cannot carry its own scan link). AV-fix.bat copied alongside.

### The rehearsal, and the bug it earned its keep with

Three faithful legs built from the SHIPPED v1.4.1 zip (`63a3c8fc...`, fetched back from
GitHub Releases after the rehearsal draft zip was archived): install-py (python),
install-exe (with its own v1.4.1 RoyalRipper.exe built by the leg's own build_exe.bat),
install-int (the interruption leg) - each with the real 70-key settings fixture, the stale
`old_module.py`, no saver.py, and a local http.server stand-in for GitHub so the rehearsal
never touches the real network.

The recon for the interrupted-update rehearsal found a real gap the whole Phase 9 matrix
could not see: the matrix's setUp writes the pending marker, but a REAL 1.4.1 install's
prepare_app_update predates the marker - so an interrupted 1.4.1 -> 1.4.2 copy (the exact
transition this release ships to) would have left staging without a marker, the launcher's
rescue skipped, and the mixed install (new root files + old ripper/) dead on import. Fixed
failing-first in 32286aa63: the rescue fires on the staged tree alone (its existence IS the
interruption sign), finish_pending_update resolves a markerless copy ("finished" + staging
tidied), and window.py resolves BEFORE the leftover sweep that used to delete the staging
first. Four new pins; suite_phase9 19 -> 23. The same commit fixes the write-tracker probe
(pid-unique names) that running the two suite legs in parallel exposed.

### Rehearsal results (checks a-i, all three legs green)

- a + h: the v1.4.1 driver accepted 1.4.2, downloaded the zip from the stand-in, verified it
  against SHA256SUMS.txt byte-for-byte, prepared the staging and install-update.bat.
- The real install-update.bat waited for the app to close, robocopied 39/39 zip files (none
  missing, none differing), and the updater window it starts then updated the tools and
  started the app - the real end-to-end flow, on both legs.
- b: user files - all 70 fixture settings values preserved (the app itself adds 1.4.2's two
  new default keys, outdir_serial/outdir_serial_path, and saves GUI state on its first run;
  archive, history, watchlist, logins, engines byte-identical); yt-dlp.exe and the 5 bundled
  plugin files changed by the updater as always.
- c: starts from .py everywhere; and the exe leg's launcher rebuilt RoyalRipper.exe 1.4.1 ->
  1.4.2 exactly once ("Royal Ripper was updated to v1.4.2 - rebuilding RoyalRipper.exe to
  match" -> "Self-check passed: RoyalRipper.exe reports v1.4.2", bin/.exe-version follows).
- d: ripper/old_module.py and its __pycache__ entry pruned on every updated leg.
- e: recorded starts on both legs: zero dialogs, zero Toplevels (no wizard), first_run
  False, migration notes empty, "started" and "Ready." in the logs, template/nfo preserved.
- f: plugins and settings through the updated install's own code - storeplug2026's repo row,
  both bundled labels, watchlist/history/archive intact.
- g: the repeat Update RoyalRipper.bat on both legs: exit 0, tools verified, the exe leg
  rebuilds the exe again (by design), and the only changed files are the allowed ones
  (yt-dlp.exe refresh, RoyalRipper.exe rebuild, runtime stamps).
- i: both bats stamped 1.4.2, BOM-free, CRLF, @echo off.
- The interrupted leg: the copy killed mid-flight (new root files in, ripper/ half-copied -
  25 py files, old_module.py still there, NO marker - the real 1.4.1 shape), then the rescue
  start through the real launcher re-ran the copy and the app logged "The update to v1.4.2
  finished." and "Ready."; check_after found 39/39 files, the stale module gone and
  staging+marker tidied. The py and exe legs' own real updater-driven runs logged the same
  "finished" line - the first thing 1.4.2 says to an install it just updated.

### What the rehearsal cost in harness, not in the app

Two rehearsal-script lessons (the app was never wrong): running a bat through
`cmd /c "bat < nul" | Tee-Object` hangs - the app the bat starts inherits the piped stdout
handle, so PowerShell waits for pipe EOF for as long as the app lives (the real flow starts
these bats in their own console, which is why users never see this); and Start-Process
-ArgumentList quoting must stay off the command line when the bat's name has a space. The
tail harness now runs each bat in its own console through a wrapper bat with an inner
redirect, waited on as a process with a watchdog.

### Final checklist (numbers)

- VERSION: royalripper.py / ripper/paths.py / 3 bats / README / ARCHITECTURE all 1.4.2;
  verify_zip re-checked the built zip end to end.
- Full suite: 906 tests OK on 3.14.6 and 3.12.10 run in parallel (257.4 s / 258.2 s);
  suite_phase9 23/23 on both Pythons; pyflakes clean on both; kwarg sweep OK: 66; GUI smoke
  "== all good" on both Pythons.
- Wall-clock budget suite (tests/suite_perf, alone on the idle machine): 8/8 OK on 3.14
  (2.5 s) and 3.12 (2.8 s).
- 32-spinner stress (one spinner per logical core, full suite per Python): 3.14 906 OK
  (405.0 s); 3.12 dropped one test both times - suite_phase5's HungTool
  test_stop_kills_a_hung_tool_and_its_children (387.2 s / 415.1 s) - and suite_phase5 ALONE
  under the same 32 spinners fails it too (40.3 s): the stop path's join(20) elapsed-time
  budget is under water at 32x saturation on the slower interpreter. Weather, not a
  regression: 3.14 passes the identical load, both Pythons pass with no load (906 OK x2
  today), the same trio was the 32x load-weather in the original Phase 9 experiment
  (FAILED(5) on 3.12 back then), and the stop path is untouched by the FINAL commits.
  Logs: logs/fstress_314.log, logs/fstress_312.log, logs/fstress2_312.log,
  logs/phase5_loaded_312.log. Owner option if the flake annoys: give the trio's joins the
  suite_perf treatment like decision 1 did for the pacing budgets.
- Zip: 39 files, 339,030 bytes, ff2e6060..., SHA256SUMS verified, VT 0 of 64.
- Rehearsal: 3/3 legs ALL CHECKS PASS; the interrupted-update rescue proven from a real
  v1.4.1 install (no marker, half-copied ripper/, rescue -> whole -> "finished").
- Stop: no merge, no tag, no push. The owner approves the release, then re-points the
  README's VT line at the shipped zip's permalink.
