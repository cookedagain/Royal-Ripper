# Royal Ripper 1.4.3 - the "explain itself" update

Planned 2026-12-21 from the post-1.4.2 Discord reports (SBS 720p, zero-byte srts, stale
sign-ins) and the owner's picks: the report trio, the subtitles explainer, and a way to roll
back to a previous version. Everything here is small and user-visible; no new download paths,
no changes to R1 protected code.

## Rules for every phase
- One phase per session: write the failing test first (bugs), fix, run every gate on Python
  3.12.10 and 3.14, report, stop. No fix without a failing test.
- AGENTS.md rules apply: R1 protected code untouched, explicit imports, no test deleted or
  weakened, never push/merge/tag without the owner's explicit go, never read real browser
  profiles / logins.dat / settings.json outside tests / logs/ / anything under the runtime snapshot folder
  except RR_TEST_BIN reads.
- Simulations never touch the real network or real services: fakes, temp folders, fake clocks.
- Anything that changes behaviour users would notice beyond the item's own wording, or is
  risky: list it in the findings file under "Needs owner decision" - don't ship it silently.
- Keep a running findings file docs/QOL-1.4.3.md: one row per finding - id, phase, what
  happens, how to reproduce, status (fixed + commit / owner decision / won't fix + why).

## Phase 0 - Baseline - DONE 406c2202d
- Record in QOL-1.4.3.md: suite count and time on both Pythons; app cold start to "Ready."
  (median of 3); time of one size-estimate lookup; time of one simulated download row
  through the new paths.

## Phase 1 - Zero-byte sidecar hygiene - DONE 406c2202d
- Report: BanjoJ's six 0-byte .srt files (S07E07, 1.4.2).
- Today: jobs.write_srt_sidecars (ripper/jobs.py L2097-2103) logs "ffmpeg wrote nothing" but
  leaves the empty file on disk - users see a 0-byte .srt and assume the app is broken.
- Fix: in the else branch, if the target exists with size 0, remove it (best-effort, in
  try/except) and say so in the same line: "Couldn't write subs.en.srt - ffmpeg wrote nothing;
  removed the empty file". Partial/non-empty files are never touched. A non-zero file that
  ffmpeg failed to finish (r.returncode != 0 but bytes written) keeps the existing message.
- Test first: fake ffmpeg that writes a 0-byte file -> file gone after the call, one plain
  log line, return count unchanged. Second test: fake ffmpeg writes bytes but exits 1 -> file
  kept, message unchanged.
- The mux path already skips blank tracks (jobs.pick_subs srt_cues check, L333) - untouched.

## Phase 2 - "The site's best today" note - DONE 98e835d97
- Report: three users asking "why only 720p on SBS?" (Dec 19-20). SBS's own cap; the app
  never said so.
- Today: ripper/gui/queue.py L2466-2470 already logs "Got 720p" and, when the finished height
  is below the best on offer, "(best on offer: Np)". The missing case: the best on offer is
  below what the user asked for - no explanation at all.
- Fix: at the same spot, when cap (the requested quality) is set and st.heights[0] < cap,
  append one plain sentence: "The site's best today is 720p - you asked for 1080p and the
  site doesn't offer it; kept the best available." Wording goes through the row log only
  (no popup). Applies to every site, not just SBS.
- Test first: simulated row with st.heights = [720] and cap 1080 -> log contains the
  sentence; st.heights = [1080] -> no sentence; no heights known -> no sentence.

## Phase 3 - Auto-heal a stale site session - DONE aa19d90ac
- Finding (2026-12-21 probes): SBS's playback API now hard-requires a session; unsigned
  POSTs 401 even with Origin/Referer. The sbsfix2026 plugin rides a cached session at
  ~/.cache/yt-dlp/sbs/sbs_data.json; a user whose refresh failed mid-outage (Fred121) sees
  "errors on SBS" until yt-dlp re-authenticates.
- Today: the download retry loop (queue.py around L2439-2493) retries file locks and CDN
  refusals, but an auth-shaped failure just fails the row.
- Fix: classify a yt-dlp failure as auth-shaped when its text matches the site-auth set
  (HTTP 401, "unauthorized", "login required", "sign in", "unable to download JSON metadata"
  with a 401/403, "cookie" auth errors) - keep it narrow and document each pattern in
  QOL-1.4.3.md. On the first auth-shaped failure for a row: clear ONLY that site's cache
  subfolder under ~/.cache/yt-dlp/<key> (key from the URL host: sbs, tvnz, threenow, ...;
  never the whole cache - other sites' sessions stay), log one plain line ("The site's saved
  sign-in had gone stale - cleared it and trying again"), and retry once. A second
  auth-shaped failure fails the row as today, with the existing plain-words error.
- Never touches logins.dat, browser profiles, or cookies: only the yt-dlp cache subfolder.
- Test first: fake run that fails auth-shaped once, then succeeds -> exactly one retry, the
  cache subfolder cleared, the plain line logged, other cache subfolders untouched; fails
  auth-shaped twice -> no third attempt; fails with a non-auth error -> no cache clear, no
  extra retry.
- Notes (owner, 2026-12-21): keep "invalid username/password" OUT of the auth-shaped set (a
  wrong password is the user's mistake, not a stale session); 403 alone is NOT auth-shaped;
  resolve the cache dir the way yt-dlp does (XDG_CACHE_HOME if set, else ~/.cache/yt-dlp);
  map site -> cache folder from a fixed table, never from the raw host.

## Phase 4 - The subtitles explainer - DONE 58435919e
- Report: smartpatrol "no subs unless embed is ticked" - a settings-discovery problem.
- Today: the main window shows "Subtitles (embed)" and "Sidecar .srt" checkboxes
  (ripper/gui/window.py L317-320) with no words about what each produces.
- Fix: one small grey caption under the two checkboxes, in plain words, updated when either
  toggles: both on -> "Subs go inside the video and as separate .srt files next to it";
  embed only -> "Subs go inside the video only - some players (Windows Movies & TV) need the
  separate .srt files instead"; sidecar only -> "Separate .srt files next to the video only";
  both off -> "No subtitles". The same sentence appears as a line in the App checkup.
- Test first: label text for each of the four states; checkup line present.

## Phase 5 - Install a different version (rollback) - DONE 75b0d251f
- Owner-requested feature: go back to an earlier release without downloading by hand.
- Design: Tools > "Install a different version ...". Reuses the update machinery
  (ripper/update.py): list stable releases from the GitHub API (newest first, current
  version marked "this one", pre-releases and drafts skipped), let the owner pick one, then
  the existing prepare_app_update path: download the zip, verify it against the release's
  SHA256SUMS.txt (refuse on mismatch or missing sumfile), stage, and let the existing
  install script swap it in on close. No new install mechanism - the 1.4.2 atomic/staging
  behaviour carries it.
- Safety: back up settings.json to settings.json.pre-rollback before the install runs (a
  downgrade may not know newer keys - the app keeps unknown keys, but the backup is the
  promise); the dialog says in plain words that settings, queue, history and downloads are
  untouched and that the older version will offer the update again on next check (it may
  re-offer the new version - say so).
- Guardrails: no re-install of the version already running (disabled row), no downgrade
  while a download or recording is running (plain message), and the rollback target must be
  at or above the oldest release that reads the current settings format (cfg_ver) - if the
  list has older ones, they are shown greyed with "too old for your settings".
- Notes (owner, 2026-12-21):
  - Only offer releases from v1.4.0 up; older ones are greyed with "too old to roll back to"
    (before the module split and the update safety). Test the floor (v1.4.0 selectable,
    v1.3.2 too old).
  - On the next forward update after a rollback: if settings.json.pre-rollback exists and
    is from a version >= the one being installed, restore the keys the older version
    dropped or reset (compare against the backup), then rename the backup to .restored.
    Log one plain line. Test: 1.4.3 with "Show / Season folders" -> roll back to 1.4.0
    (resets naming) -> update to 1.4.3 -> naming is "Show / Season folders" again.
- Test first: fake GitHub JSON (mixed stable/pre-release/draft) -> list shape, current
  marked, drafts absent, floor; hash mismatch -> refused with plain words; settings backup
  written before staging; same-version row disabled; dialog smoke.
- README + release notes must explain the rollback in plain words, including that settings
  from a newer version are kept as-is.

## Phase 5a - restore the predecessor names e66b5da's find/replace broke - DONE ca6b9ed0d
- OLD_NAMES back to ("TasRip", "MediaRipper") and APP_ASSET back to
  r"^(RoyalRipper|TasRip)-v[\d.]+\.zip$" (ripper/update.py L67, L251): the blunt find/replace
  turned every "TasRip" into "the Rip Pack" inside code, so old-install migration no longer
  finds a sibling TasRip folder and a TasRip-vX.zip asset never matches.
- Fix every functional "the Rip Pack" in code: gui/dialogs.py L756 (mkvmerge checkbox text),
  gui/queue.py L2529 (comment), jobs.py L114/L441/L1262/L1314, paths.py L82, sites.py
  L23/L35, tools.py L34/L259, update.py L255 docstring, royalripper.py L2 docstring; and the
  doubled "the the" comments (jobs.py L114, sites.py L35). Public README text and NOTES
  history stay as they are - only code, docstrings and comments.
- Test first: fake old install folder named "TasRip ..." in a temp root -> migrate_old_install
  copies settings into the new folder; APP_ASSET matches "TasRip-v1.3.0.zip" and
  "RoyalRipper-v1.4.2.zip" but not "the Rip Pack-v1.3.zip"; OLD_NAMES exact tuple.

## Phase 5b - RoyalRipper.bat rescue guard - DONE f824251ea
- Today RoyalRipper.bat's "finish an update a power cut interrupted" block re-runs robocopy
  from bin\.app-update\new\RoyalRipper\ whenever that folder exists. After a rollback (Phase
  5) the older install would be overwritten by the leftover staging of the newer version on
  the next start - the rollback would undo itself.
- Fix: re-copy the staging only when its VERSION (the staged royalripper.py VERSION line) is
  newer than the installed royalripper.py's, or the rollback marker written by the Phase 5
  install says the staged version is the chosen target; otherwise delete the staging (and
  its marker) instead of copying it.
- Test with the real bat: temp install dir + staged newer tree -> copied; staged older tree,
  no marker -> deleted, install untouched; staged older tree + rollback marker for that
  version -> copied; staged tree with VERSION unreadable -> left alone (today's behaviour).

## Phase 5c - DoH per-thread recursion guard and a setting - DONE b8ab24c1d
- Today ripper/net.py doh_resolve (L135-157) uses one global _doh_state["busy"] flag: a
  lookup made from inside the DoH hook re-enters and gets [], and one thread's lookup makes
  the other threads get [] too. Fix: per-thread recursion guard (threading.local()) so the
  hook only skips the thread it re-entered; three threads resolving at once all succeed.
  Log once per session when the fallback is first used; new setting "Work around blocked
  DNS" (default on) gates _install_doh_fallback.
- Test first: 3 threads calling doh_resolve against a fake resolver all get answers;
  re-entry in the same thread returns [] without touching the network; the once-per-session
  log line appears once; setting off -> not installed.

## Phase 5d - Silent save failures - DONE 607b343b3
- Today save_settings (gui/window.py L1158), save_watch (ripper/library.py L633) and the
  Saver (ripper/saver.py) can fail (disk full, drive gone) with nothing said to the user.
  Fix: report a failure once per session as a plain status/log line, and retry on the next
  change (no retry storm; a later success re-arms nothing extra, the once flag holds).
- Test first: fake failing write -> one plain line; second failure same session -> silent;
  next change succeeds -> saved.
- Note (owner, 2026-12-21): also add a friendly row in ripper/logs.py FRIENDLY_ERRORS for
  "HTTP Error 401": "The site wants you signed in, or your sign-in ran out - sign in again,
  then Retry".

## Phase 5e - UI-thread fsync - DONE 747d132c0
- Heading-sort saves and the per-episode _watch_leaving save (gui/library.py L235) fsync on
  the Tk thread and can stall the window on a slow disk. Fix: route both through the
  debounced Saver off the Tk thread.
- Test (UiWatch): slow fake disk -> the Tk thread is not blocked while the save lands; the
  Saver keeps last-write-wins ordering.

## Phase 5f - _capture / run_capture pump threads inherit the calling row's state - DONE f43216540
- Today the pump threads in _capture (gui/queue.py L1978) and run_capture (ripper/jobs.py
  L484) don't carry the thread-local row state (row, item_lines, item_log, cert_failed), so
  a failed recipe page read loses its friendly status, misses the row's "Why?" log and does
  not count as watchdog activity. Fix: copy the calling row's thread-local state into the
  pump threads.
- Test first: simulated recipe page read failing with an error -> the row's log gets the
  friendly line and the watchdog sees activity.

## Phase 5g - Problem reports and .gitignore - DONE 3503d763b
- checkup.py L358: drop "extra" from the system.txt settings block; scrub -p, -u and any
  --*password option together with its value from anything a report includes.
- .gitignore: add logins.dat*, plugins_cache.json*, .running, *.new, *.broken.
- Test first: report text with -p secret / -u user:pass / --password=x -> scrubbed;
  system.txt has no extra key; .gitignore lines present.

## Phase 5h - CLAUDE.md and no local drive paths in tracked docs - DONE 3555d2670
- CLAUDE.md rewritten to match AGENTS.md: package layout (royalripper.py + the ripper/
  modules), the gates, the current test count (981 at time of writing), no local drive
  paths; and no local drive paths in tracked docs - AGENTS.md, the plans and SWEEP
  report, docs/_gui_smoke121.py swept to neutral words keeping their meaning. NOTES
  history left untouched (append-only; 35 historical hits, not 4 - see QOL Q5h-1).
- Test first: a suite check that no tracked doc under docs/ or root *.md (except the
  append-only NOTES history, checked by a count bound only) contains a local drive path.

## Phase 6 - Release prep - DONE 19d082f
- README "New in 1.4.3" from the phase results; version bump; suite on 3.12 and 3.14;
  kwarg sweep; GUI smoke; zip build; VirusTotal scan; SHA256SUMS; tag and release ONLY on
  the owner's explicit go. NOTES entry for the whole arc.

## Out of scope (parked, owner to pick later)
- Phase-5 watchdog joins -> suite_perf treatment.
- Real-network soak of a spare 1.4.x install through the genuine GitHub update flow.
- Drag-and-drop links, History CSV export, auto-retry failed rows at queue end.
- Reproducible zips (.gitattributes LF pinning + SOURCE_DATE_EPOCH) - small, but a separate
  decision because it changes how releases are cut.
