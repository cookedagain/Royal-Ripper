# Royal Ripper 1.4.3 - findings ledger

One row per finding: id, phase, what happens, how to reproduce, status.

## Phase 0 - Baseline (2026-12-21)

- Suite `tests.test_royalripper` on main before any change:
  - Python 3.14.6: 906 tests, 255.9 s, 1 failure on the full run; the failfast rerun was
    OK (skipped=28). The failure did not reproduce - treated as a timing flake; watch for
    its name in the gate runs.
  - Python 3.12.10: 906 tests, 256.0 s, 1 failure on the full run (same flake window).
- After Phase 1: 910 tests (+4 new), 3.14.6 OK skipped=28 253.3 s; 3.12.10 OK skipped=28
  252.2 s. No flake reproduced in either gate run.
- pyflakes on royalripper.py, ripper/jobs.py, tests/test_royalripper.py, tests/suite_queue.py:
  clean. Kwarg sweep: OK, 66 module functions. GUI smoke: `== all good`.
- Cold start / lookup timings: not re-measured this phase (no change touches startup or
  lookups; GUI smoke covers the window build).

## Findings

| id | phase | severity | what happens | how to reproduce | status |
|----|-------|----------|--------------|------------------|--------|
| Q1-1 | 1 | cosmetic / user-visible | `jobs.write_srt_sidecars` logs "ffmpeg wrote nothing" when ffmpeg leaves a 0-byte `.srt`, but leaves the empty file on disk - users see an empty subtitle file (BanjoJ, 1.4.2: six of them) | fake ffmpeg creating the 0-byte target, call `write_srt_sidecars` -> file existed afterwards | fixed (Phase 1): the 0-byte target is removed and the line says "; removed the empty file"; non-empty files untouched; no-file case unchanged. Tests: `SidecarZeroByteTests` (4) |
| Q2-1 | 2 | cosmetic / user-visible | When the site's best is under the requested quality (SBS caps at 720p), the log showed "Picture sizes on offer" and "Got 720p" but never said why 1080p wasn't used (Discord Dec 19-20: "why only 720p?") | 1080p setting, row whose `stream_heights` top out at 720 | fixed (Phase 2): `jobs.quality_cap_note(heights, cap)` -> one plain sentence, logged right after "Got Np": "The site's best today is 720p - you asked for 1080p and the site doesn't offer it; kept the best available." Silent when the site offers what was asked, when quality is "Best", or heights unknown. Tests: `QualityCapNoteTests` (3). Gates: 913 tests OK on 3.14.6 (252.9 s) and 3.12.10 (253.3 s), skipped=28; pyflakes clean; kwarg sweep OK (66); GUI smoke all good |

| Q3-1 | 3 | wrong result / support load | A stale cached site sign-in (SBS's playback API now requires a session; a refresh can fail mid-outage - Fred121's "errors on SBS") failed the row until yt-dlp re-authenticated by hand | fake yt-dlp returning `Unable to download JSON metadata: HTTP Error 401: Unauthorized` once, then success | fixed (Phase 3): `jobs.auth_failure` / `cached_session_folder` / `ytdlp_cache_dir` (XDG_CACHE_HOME else ~/.cache/yt-dlp) / `clear_stale_session`; `queue.py _recipe_run` heals once per row - clears only that site's cache folder from the fixed table `{"sbs.com.au": "sbs"}`, one plain line, same option retried once; 403 alone and `invalid username/password` excluded. Tests: `AuthFailureTests` (7) + `StaleSessionHealTests` (3 row sims). Gates: 923 tests OK on 3.14.6 (253.0 s) and 3.12.10 (252.1 s), skipped=28; pyflakes clean; kwarg sweep OK (66); GUI smoke all good |

| Q4-1 | 4 | wrong result / support load | smartpatrol's "no subs unless embed is ticked": the Options panel's two subtitle checkboxes had no words saying what each produces | inspect `_build` + `subs_explainer` for the four states | fixed (Phase 4): `paths.subs_explainer(subs, sidesubs)` returns the plain sentence; `gui/window.py _build` wraps the two checkboxes in a `subs_box` with a grey caption label (`self._subs_note`) under them, traced to both `subs` and `sidesubs` so it follows either toggle; `checkup.checkup_subtitles()` adds a "Subtitles" line with the same sentence to the App checkup (before Updates). Tests: `SubsExplainerTests` (3) + `CheckupTests` updated. Gates: 928 tests OK on 3.14.6 (254.0 s) and 3.12.10 (252.5 s), skipped=28; pyflakes clean; kwarg sweep OK (66); GUI smoke all good |

| Q5-1 | 5 | feature request / wrong result | no plain way back to an earlier release after an update misbehaves; and a roll-back must not lose the settings a newer version had (owner: floor at v1.4.0, restore dropped/reset settings on the next forward update) | fake GitHub release JSON + staged zips + 1.4.3 -> 1.4.0 -> 1.4.3 settings round-trip + dialog smoke | fixed (Phase 5): `ripper/update.py` `ROLLBACK_FLOOR=(1,4,0)`, `rollback_releases` (stable only, newest first, running "this one", older greyed "too old to roll back to", drafts/pre-releases skipped), `prepare_app_update(..., rollback=True)` (same SHA-256 check and refusals for same version / below floor, backs up `settings.json.pre-rollback` + `.version` before staging, writes `rollback.json` marker and a rollback pending marker), `restore_rollback_settings` runs before `load_settings` in `App.__init__` and `headless_update` (backup version >= this one -> restore keys the older version dropped or reset, keep by-hand choices, rename to `.restored`, one plain line). `gui/updates.py`: Tools > "Install a different version ..." dialog, same busy guard and update path; `gui/window.py`: menu entry + restore call. Tests: `RollbackListTests` (4) + `RollbackPrepareTests` (6) + `RollbackRestoreTests` (5) + `RollbackDialogTests` (3) = 18 new; GUI smoke opens the rollback dialog. Gates: 946 tests OK on 3.14.6 (253.8 s) and 3.12.10, skipped=28; pyflakes clean; kwarg sweep OK (66); GUI smoke all good |

| Q5a-1 | 5a | regression / wrong result | the blunt find/replace turned TasRip into "the Rip Pack" inside code: old-install migration no longer found a sibling TasRip folder and TasRip-vX.zip update assets never matched | fake sibling TasRip folder -> migrate_old_install; APP_ASSET.match on TasRip-v1.3.0.zip / RoyalRipper-v1.4.2.zip / the Rip Pack-v1.3.zip; source scan | fixed (Phase 5a): `ripper/update.py` OLD_NAMES back to ("TasRip", "MediaRipper"), APP_ASSET back to matching RoyalRipper/TasRip release zips, migration docstring; every functional "the Rip Pack" back to TasRip in ripper/{jobs,sites,tools,paths,update}.py, gui/{dialogs,queue}.py and the royalripper.py docstring; doubled "the the" comments fixed. Tests: `PredecessorNameTests` (5). Gates: 951 tests OK on 3.14.6 (253.9 s) and 3.12.10 (253.6 s), skipped=28; pyflakes clean; kwarg sweep OK (66); GUI smoke all good |

| Q5b-1 | 5b | wrong result / regression risk | RoyalRipper.bat's interrupted-update rescue robocopied bin\.app-update\new\RoyalRipper over the install whenever it existed, so after a roll-back the leftover newer staging would undo the roll-back on the next start | real RoyalRipper.bat run in a temp install with staged newer/equal/older trees, with/without the roll-back marker, and unreadable VERSION | fixed (Phase 5b): bat rescue moved into :finish_staged_update; reads both VERSION lines; copies when staged >= installed (equal = interrupted forward update where the new root file already landed) or bin\.app-update\rollback.json matches the staged version; strictly older leftover (or marker for another version) has its staging + marker deleted instead; unreadable VERSION still copies as before. Helper :version_at_least compares dotted versions numerically. Tests: `RollbackRescueTests` (6) + existing `MixedInstallTests` / `PrepareKillsTests`. Gates: 957 tests OK on 3.14.6 (256.3 s) and 3.12.10 (256.5 s), skipped=28; pyflakes clean; kwarg sweep OK (66); GUI smoke all good |

## Needs owner decision

(none yet)
