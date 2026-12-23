# Royal Ripper 1.4.5 - the SBS robustness update

Planned 2026-12-21 from Martin's reports (RR on a USB thumb drive M:): the final-rename
Access-denied failure (WinError 5 at the `.mrtmp` -> final rename after the download and
mux both succeeded), and his older CBC-padding suggestion. Owner's framing (2026-12-21):
everything beyond Aussie/NZ (Paramount Plus included) is a separate project and is NOT
tracked or backlog-ed here; this branch is the SBS bugs.

## Rules for every phase
- One phase per session: write the failing test first (bugs), fix, run every gate on Python
  3.12.10 and 3.14, report, stop. No fix without a failing test.
- AGENTS.md rules apply: R1 protected code untouched, explicit imports, no test deleted or
  weakened, never push/merge/tag/release without the owner's explicit go, never read real
  browser profiles / logins.dat / settings.json outside tests / logs/ / anything under the
  runtime snapshot folder except RR_TEST_BIN reads.
- Simulations never touch the real network or real services: fakes, temp folders, fake clocks.

## Phase 1 - The final rename can't be blocked into a hard fail - DONE 08a55a8
- Report: Martin (2026-12-21, RR 1.1.8 on USB): SBS Mastermind S08E83 - download and merge
  both succeeded, then `[WinError 5] Access is denied: '...\Episode 83.mrtmp.mkv' ->
  '...\Episode 83.mkv'`, the user line "Can't save there - pick another folder in Settings",
  the item Failed, and a full re-download on retry. His folder is fine; the advice is wrong.
- Today: `_replace_when_free` (jobs.py L403) retries `os.replace` 8 times 1 s apart, then
  re-raises OSError. The mux tail (gui/queue.py L2623-2635) catches only RuntimeError, so
  the OSError bypasses both the mkvmerge->ffmpeg fallback and the graceful Failed path and
  lands in the generic handler (queue.py L1377, the "Couldn't download ..." line). logs.py
  L63 maps "access is denied" to the save-folder advice. Verified live in 1.4.4 too.
- Fix:
  a. `_replace_when_free`: escalate the waits (about a minute total - a multi-GB file on a
     slow USB drive can be scanned far longer than 8 x 1 s). If the destination exists and
     is read-only, clear the attribute and retry. On final failure fall back to copy-into-
     place (reading a held file usually still works), then remove the .mrtmp best-effort -
     a temp that won't delete stays for a later run to tidy.
  b. If even the copy fails, raise a distinctive RuntimeError (lands in the graceful Failed
     path, not the crash path) and skip the mkvmerge->ffmpeg re-mux fallback - a re-mux
     cannot fix a publish problem.
  c. logs.py: give that wording its own friendly line ("the finished file was held by
     another program - Retry"), keeping "Can't save there" for genuine save-time denials.
- Test first (tests/suite_queue.py): rename blocked then freed -> succeeds after waiting;
  destination exists read-only -> cleared and replaced; rename blocked for all tries but
  copy allowed -> file published via copy, temp removed; both blocked -> RuntimeError with
  the new wording; the mux tail returns Failed with the friendly line (not "Can't save
  there") and does not re-mux.

## Phase 2 - CBC padding error: detect, tidy the tail, resume - DONE c5b413d
- Report: Martin (earlier, an external yt-dlp PR-aggregation build): roughly 1 in 4 SBS
  downloads died with "ERROR: Data must be padded to 16 byte boundary in CBC mode" after
  repeated CDN read timeouts; deleting the final incomplete fragment made the next run
  resume where it failed instead of restarting; raising yt-dlp's retries didn't help.
- Today: no repo code mentions the CBC error; no retry classifier matches it; a retry
  restarts (yt-dlp's own fragment resume permitting).
- R&D first: against a fixture work dir, establish how the bundled yt-dlp's native HLS
  stores progress (.part vs per-fragment files, the .ytdl index) and what exactly must be
  dropped so the next run resumes (Martin's recipe). If the mechanics don't allow a clean
  fix, record findings and bring the decision here instead of shipping a guess.
- Fix (test-driven on the fixture): detect the CBC line in the item output, tidy the work
  dir the way Martin found, retry the option once, one plain log line about resuming.
- Done 2026-12-22 (c5b413d). The R&D corrected Martin's recipe before shipping it: the
  .ytdl must STAY (deleting it re-downloads the whole prefix and doubles the file's
  start), and only fragment files whose size isn't a multiple of 16 are provably short.
  Second discovery: _clear_work_video wiped the whole work dir at the top of every
  attempt, so the recipe route never resumed at all - the CBC retry now skips the wipe.
  jobs.py: CBC_TEXT + cbc_hit() + tidy_short_fragments(); gui/queue.py _recipe_run:
  one-shot cbc_healed branch with keep_work. 4 new tests (failing first); the full
  suite also exposed the StartLater midnight-hour test bug, fixed hour-robust. All
  3.14 gates green (996 OK / perf 8 OK / pyflakes / sweep 66 / GUI smoke all good).

## Phase 3 - Say what it is: the browser's own key exchange, not DRM cracking (README-only) - DONE 0d3f109
- Report: Martin (2026-12-21): stay quiet about DRM decryption (the TubeDigger approach) -
  advertising it invites takedown attention. Owner's correction (2026-12-23): "we are NOT
  cracking DRM on this one, we are simply downloading from the key exchange provided."
- Today: the README spells it out ("your browser's own Widevine signs the licence and
  decrypts", "decrypts every sample through the hosted browser CDM").
- Fix: README-only wording pass - feature-facing lines now say protected streams use the
  key exchange the browser already provides (Chrome, Edge, Brave, Opera, Vivaldi or
  Firefox) and never name decryption/Widevine/CDM in prose; History entries stay verbatim
  (they are the changelog). Literal folder/package names (`bin\widevine`, pywidevine) stay
  where the instructions need them. No code, no tests moved. Done 0d3f109 (README only;
  DocPathHygieneTests + the README sign-in wording test green).

## Phase 4 - Release prep + ship - NOT STARTED (needs the owner's go)
- VERSION 1.4.4 -> 1.4.5 in royalripper.py + ripper/paths.py (docstring line included),
  the three launcher bats re-stamped, README "New in 1.4.5" + Contents link + History line,
  test_version_bumped updated.
- Gates on both Pythons; rehearsal in logs/rel145/rehearsal; the VT scan goes through the
  API v3 path documented in docs/RELEASING.md step 4 (needs VT_API_KEY in the environment -
  the first API scan); build from a clean checkout of the tag; publish only on the owner's
  explicit go.
