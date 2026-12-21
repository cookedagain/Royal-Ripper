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

## Needs owner decision

(none yet)
