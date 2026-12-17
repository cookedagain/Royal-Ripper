# Royal Ripper 1.4.1 plan

## Done
- Task 1 Remove Plex/Jellyfin/Kodi - DONE 3b605a91
- Task 2 Expiring soon - DONE 5f371d1a
- Task 3 Gaps finder - DONE 9c1ecc8a + fee56f69
- Task 4 Queue control - DONE 1406776d + a577a562
- Cookie fallback (user report) - DONE 7de974a9
- Task 5 Start later / when done - DONE 50f5a4bc
- Task 6 Option presets - DONE 1f776e37
- Task 7 Keyboard shortcuts - DONE 94df9996
- Task 8 Remember the layout - DONE f16341ce
- Task 9 Link on the clipboard (opt-in) - DONE b3260b65
- Task 10 Size before downloading - DONE 4a147f73 + 054fb5942
- Task 11 Watch list details - DONE 9313cbd71
- Task 12 Small fixes - DONE b14fc104e + f1e829cf0
- Task 13 First-run wizard - DONE 098245e64 + 41b1b4626
- FINAL release prep - DONE 2c3978309 + 29508ced0

## Rules for every task
- One task per session: commit, run every gate on Python 3.12.10 and 3.14, report, stop.
- AGENTS.md rules apply (R1 protected code untouched, explicit imports, no test deleted or
  weakened, never push/merge/tag, don't change system settings or read my real browser profiles).
- Every new setting: a default in DEFAULTS, included in export_setup/import_setup, survives a
  1.4.0 settings.json without it, covered by a test.
- Every new window/dialog is built in the GUI smoke test (withdrawn, dialogs recorded). Startup
  shows no dialog except the first-run wizard (Task 13), and never during tests.
- Plain-English UI text in the app's tone. No new third-party Python packages.
- Add each finished task to README "New in 1.4.1" (one or two lines) and a dated NOTES section.
- Background work runs off the UI thread and reports through the existing log/status pump.
- 1.4.1 is NOT finished until the FINAL step is done.

## Task 6 - Option presets (DONE 1f776e37)
- "Presets" dropdown beside the options: Save current options as ..., Rename, Delete. Picking a
  preset fills all the options. Ship two starters: "Best quality (MKV)" and "Audio only".
- Stored in settings; included in export/import. Tests.

## Task 7 - Keyboard shortcuts (DONE 94df9996)
- Ctrl+V in the main window pastes the clipboard into the links box (if focus isn't already in a
  text box), Ctrl+Enter = Add to queue, Delete = remove selected rows (asks first if any are
  running), Ctrl+F = search in History, F5 = Check watch list now, Ctrl+, = Settings.
- Keep the existing Ctrl+Up/Ctrl+Down row moves from Task 4.
- Help > Keyboard shortcuts lists them all. Tests for the bindings.

## Task 8 - Remember the layout (DONE f16341ce)
- Save and restore window size/position (clamped back on-screen if a monitor is gone - the app
  runs on many PCs from a USB stick), column widths, sort column/direction per table, and the
  last open tab. Tests, including the off-screen clamp.

## Task 9 - Link on the clipboard (opt-in) (DONE b3260b65)
- Setting "Offer links I've copied" (OFF by default). When on: whenever the window gains focus
  and the clipboard holds a supported link that isn't already queued or in history, show a slim
  bar "Add this link? <short link> [Add] [Pick episodes] [x]". Never auto-add.
- Never log or store clipboard contents - only act on them. Tests.

## Task 10 - Size before downloading (DONE 4a147f73 + 054fb5942)
- After a row is added, work out its estimated size in the background (yt-dlp's
  filesize/filesize_approx for the chosen format; "?" if unknown) and show it in a Size column.
  Show the queue's total next to the free space on the save drive, and warn in the status line
  if it won't fit. Cache per URL+options; never slow down adding. Tests.

## Task 11 - Watch list details (DONE 9313cbd71)
- Columns: last checked, last new episode found, next check.
- Per-show overrides: quality, save folder, file naming (blank = use the main settings). Tests.

## Task 12 - Small fixes (DONE b14fc104e + f1e829cf0)
- Show the "Leaves" date in the Pick episodes dialog for services that provide it (SBS, TVNZ+,
  ThreeNow).
- Add CREATE_NO_WINDOW to every subprocess.run/Popen spawn on Windows so no console window
  flashes up.
- The "Sleep" option uses SetSuspendState, which hibernates if hibernation is on. Detect it
  (powercfg /a) and label it "Sleep" or "Hibernate" to match what will really happen.
- Anything else small noticed in Tasks 6-11: list each with a one-line reason, fix the safe
  ones, and put anything risky in NOTES for later.
- (owner, after Task 11) Size lookups: wait at least 3 seconds between lookups on the same
  site (use the existing site_calm pacing if it fits), so a 40-episode season doesn't fire 40
  back-to-back requests. Test the spacing with a fake clock.
- (owner, after Task 11) Watch list double-click: if it did something before Task 11, restore
  that and keep "Show options ..." on the button and the right-click menu only. If it did
  nothing before, leave it.
- (owner, after Task 11) The restored-queue title landing in the Speed column (noted in
  Task 10).

## Task 13 - First-run wizard (DONE 098245e64 + 41b1b4626)
- Shown once, on the first start with no settings.json (never on updates, never in tests): 3
  short screens - 1) where to save + file naming (Simple names or Show / Season folders),
  2) sign-ins: explains Firefox, with a "Check my sign-ins" button, 3) "Test channels" now, or
  Skip.
- "Skip setup" on every screen. Tools > "Run setup again" reopens it. Tests: shown only when
  there's no settings.json, never when settings exist.

## FINAL - release prep (DONE 2c3978309 + 29508ced0)
- VERSION and the bat stamps to 1.4.1. README "New in 1.4.1" complete. docs/ARCHITECTURE.md
  updated for every new module or file. ripper/MANIFEST.txt complete.
- Full rehearsal: a real v1.4.0 install -> the 1.4.1 zip from tools/make_release.py, using
  v1.4.0's own updater. Checks a-i on both the .py and the exe:
  a) 1.4.0 accepts 1.4.1 as newer  b) user files byte-identical (hashes before/after)
  c) app starts from .py and rebuilt exe  d) stale ripper module pruned  e) zero startup dialogs
  f) plugins and settings work, bundled show "built in"  g) updating twice is harmless
  h) SHA256SUMS verifies and every zip file lands  i) bats stamped 1.4.1, no BOM
  Plus: the Plex-template and Kodi-.nfo migrations on a real 1.4.0 settings.json, and the
  first-run wizard does NOT appear after the update.
- Final checklist with numbers, then stop. No merge, no tag, no push. Owner publishes 1.4.1 as a
  pre-release.
