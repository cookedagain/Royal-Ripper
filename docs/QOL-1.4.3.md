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

## Needs owner decision

(none yet)
