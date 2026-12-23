# Royal Ripper

**VirusTotal:** every release zip is scanned before it ships - latest: [RoyalRipper-v1.4.5.zip, 0/65 engines (clean)](https://www.virustotal.com/gui/file/5f469cfffc32f6be66144e3ade653a099c115a3b511a175b8c954885aff980e8).

A Windows GUI for yt-dlp for Australian free-to-air catch-up - ABC iView, 10, SBS On Demand, 7plus and 9Now - plus New Zealand's TVNZ+ and ThreeNow.
Successor to TasRip (formerly MediaRipper, and before that the Tas Rip Pack) - the same app, carried on and renamed.
**TVNZ+ only plays in New Zealand, and Royal Ripper never sets a VPN up - you bring the NZ connection** (the easiest way: connect a system-wide VPN to a New Zealand server and you're done; a proxy address goes into Tools > 'Per-site proxies ...'). ThreeNow plays from anywhere. The whole how-to is at [The NZ connection, step by step](#the-nz-connection-step-by-step-tvnz) below.

## Tutorial: your first download in 5 steps

1. **Download and unzip.** Get the latest zip from [Releases](../../releases) and unzip it into its own folder anywhere (for example `RoyalRipper` on your Desktop). Keep everything inside that folder together.
2. **Start it.** Double-click `RoyalRipper.bat`. The first start opens a short 3-screen setup (save folder and naming, sign-ins, test channels) - fill it in or press **Skip setup** - then wait for "Ready." in the log.
3. **Paste a link.** Copy a show or episode link from one of the supported sites and paste it into the **URLs** box.
4. **Pick what to download.** A single episode link is ready to go. For a whole show, press **Pick episodes ...** and tick the seasons and episodes you want. In **Save to**, choose where the files go.
5. **Queue it, then Start.** Press **Add to queue**, then **Start** on the Downloads tab. Finished episodes show a tick in the Status column - click **Open** beside Save to for the folder, or check the **History** tab later.

That's it. If a row fails, the Status column says why in plain words; right-click the row > Why? shows its log. (Double-clicking a failed row opens Report a problem.) Some sites (SBS On Demand, 10) need you signed in - use Tools > 'Sign in to a site ...' when asked. TVNZ+ needs your own NZ connection; the walkthrough is [below](#the-nz-connection-step-by-step-tvnz).

## Quick start

- **Get it:** download the zip from [Releases](../../releases), unzip anywhere, double-click `RoyalRipper.bat`. The first start downloads every tool it needs (yt-dlp, ffmpeg, N_m3u8DL-RE, aria2c, Streamlink, mkvmerge, SubtitleEdit) - see [First run](#first-run).
- **Update:** Royal Ripper checks this page for a new release once a day and offers to install it (or Tools > Check for a Royal Ripper update). By hand: unzip the new version over your folder, then run `Update RoyalRipper.bat` - see [Updating to a new version](#updating-to-a-new-version).
- **Something not working?** Press "Report a problem" in the app - it makes a report zip and opens a new [issue](../../issues) here for it.
- **Coming from TasRip or MediaRipper?** This is the same app, renamed - unzip it next to the old folder and your settings come across on the first start. See [First run](#first-run) and [New in 1.0.8](#new-in-108).

## Version history

Every release tells its own story in a "New in ..." section below, newest first - start at [New in 1.4.5](#new-in-145). The [History](#history) list at the bottom of this page sums each version up in one line.

**Contents:**
[Tutorial](#tutorial-your-first-download-in-5-steps) ·
[Quick start](#quick-start) ·
[Version history](#version-history) ·
[New in 1.4.5](#new-in-145) ·
[New in 1.4.4](#new-in-144) ·
[New in 1.4.3](#new-in-143) ·
[New in 1.4.2](#new-in-142) ·
[New in 1.4.1](#new-in-141) ·
[New in 1.4.0](#new-in-140) ·
[New in 1.3.2](#new-in-132) ·
[New in 1.3.1](#new-in-131) ·
[New in 1.2.3](#new-in-123) ·
[New in 1.2.2](#new-in-122) ·
[New in 1.2.1](#new-in-121) ·
[New in 1.2.0](#new-in-120) ·
[New in 1.1.8](#new-in-118) ·
[New in 1.1.7](#new-in-117) ·
[New in 1.1.4](#new-in-114) ·
[New in 1.1.3](#new-in-113) ·
[New in 1.1.2](#new-in-112) ·
[New in 1.1.0](#new-in-110) ·
[New in 1.0.8](#new-in-108) ·
[First run](#first-run) ·
[Updating](#updating-to-a-new-version) ·
[Beta updates](#beta-updates) ·
[Search shows](#search-shows) ·
[Downloading](#downloading) ·
[The options](#the-options) ·
[Signing in](#signing-in-sbs-and-10-need-it) ·
[The NZ connection, step by step](#the-nz-connection-step-by-step-tvnz) ·
[Services](#services) ·
[Australian sites](#australian-sites-au-site-recipes-on-by-default) ·
[Record live TV](#record-live-tv) ·
[Watch list](#watch-list) ·
[History tab](#history-tab) ·
[Dark mode](#dark-mode) ·
[Settings](#settings) ·
[Site engines](#site-engines) ·
[Plugins](#plugins-tab) ·
[Test channels](#test-channels) ·
[Problems](#problems) ·
[History](#history)

## New in 1.4.5

The final-rename and SBS-retry update - two problems reported from real downloads, plus
a speed and hardening pass.

- **A finished download can't be lost to a brief file lock.** If antivirus (or another
  program) is still holding the just-written file when the app publishes it, the final
  rename now waits it out with escalating pauses (about a minute in all), clears a
  read-only leftover, and falls back to copying into place when reading the held file
  still works. If it really can't publish, the row says the finished file was held by
  another program - Retry, instead of the old wrong "Can't save there" advice - and the
  app skips the pointless re-mux attempt.
- **Cut-short SBS downloads resume instead of wedging.** A CDN connection that dies
  mid-segment can leave a short protected-stream fragment in the work folder, and a
  plain retry then fails again on it. The one automatic retry now drops only the
  cut-short fragment (fragments are whole AES blocks, so a short one is provably the
  broken one) and keeps the resume state - the `.part` prefix and `.ytdl` index stay -
  so the download picks up where it left off instead of starting the episode over.
- **Faster, tidier under the hood.** Year-sized archive lookups are cached (the gaps
  finder's match went from about 0.8 s to 0.01 s on 100 episodes x 20,000 archive
  lines), history and engine-list reads notice same-moment rewrites instead of serving
  stale state, a burst of 5,000 log lines trims before reaching the window, and the
  N_m3u8DL-RE reader keeps a final log line that has no trailing newline. Restoring a
  missing shipped file now requires a verifiable release checksum, and the daytime
  speed limit handles a zero clock correctly.
- **README wording:** protected downloads are described plainly as using the key
  exchange your browser already provides, with no cracking language.

## New in 1.4.4

Two history fixes, found by the test suite and fixed before they could bite.

- **Clear history clears.** If a download had finished in the last couple of seconds,
  "Clear history" could leave those entries behind: they were still waiting to be written
  to disk, and the next write put them straight back into the fresh file. The waiting
  entries now die with the file, so a clear is a clear.
- **The newest history entries can't show up twice any more.** In a window of a few
  milliseconds while your history was being saved, a read of the file could count the
  just-saved entries twice - it took a heavily loaded PC and a well-timed read to hit,
  so a History tab might have shown the last entries doubled for a session. Nothing was
  ever lost or corrupted, and the file on disk was never wrong; the double-count is now
  fixed and pinned by a test.

## New in 1.4.3

The "explain itself" update: when something goes wrong the app now says why, and when an
update misbehaves you can go back to the version that worked.

- **Roll back to an earlier version.** Tools > "Install a different version ..." lists the
  stable releases from 1.4.0 up (newest first; the version you're running is marked "this
  one", and releases older than 1.4.0 are greyed as "too old to roll back to"). Pick one
  and the usual update takes over: the release zip is checked against its SHA-256 sums,
  staged, and swapped in when the app closes. Your settings, queue, history and downloads
  are untouched, and `settings.json` is backed up to `settings.json.pre-rollback` first.
  Settings from a newer version are kept as-is by the older version (its unknown keys stay
  in the file); when you later update forward again, any keys the older version dropped or
  reset are restored from that backup, and the backup is renamed
  `settings.json.restored`. The app won't reinstall the version already running, won't
  roll back while a download or recording is running, and the launcher's
  interrupted-update rescue now leaves a roll-back alone instead of copying a leftover
  newer staging over it.

- **A failed save tells you once.** If saving your settings, watch list, queue, history or
  log fails (disk full, drive gone), the log says so in one plain line - "Couldn't save
  <what>: <error> - it will try again on the next change." - and the next change retries.
  You never get a stream of repeats, and a later success doesn't re-arm the note.

- **"Why only 720p?" is answered.** When the site's best is below the quality you asked
  for, the row log now says so: "The site's best today is 720p - you asked for 1080p and
  the site doesn't offer it; kept the best available."

- **A 401 says what to do.** "HTTP Error 401" now reads "The site wants you signed in, or
  your sign-in ran out - sign in again, then Retry" instead of a generic failure.

- **A stale site session heals itself once.** When a download fails the way an expired
  cached site session does (an HTTP 401 from the site's saved session), the app clears
  only that site's cached yt-dlp session and tries once more, saying so in one plain line
  - it never touches your logins, browser profiles or cookies. Wrong passwords and plain
  403s are left alone.

- **Subtitles explain themselves.** The two subtitle checkboxes now have a grey caption
  saying exactly what you'll get: embedded, separate .srt files next to the video, both,
  or none. The same sentence appears as a "Subtitles" line in Tools > "App checkup ...".

- **No more empty .srt files.** When ffmpeg produces a 0-byte subtitle file, the app
  removes it and says so in the log ("removed the empty file"), so you never find an empty
  .srt next to a finished download.

- **Blocked DNS, handled quietly.** When a normal lookup fails, the app can ask a public
  DNS service as a fallback. That fallback now stays safe when several lookups run at
  once, notes its first use once per session, and has its own Settings switch: "Work
  around blocked DNS (ask a public DNS service when the normal lookup fails)" (on by
  default).

- **Cleaner problem reports.** Reports no longer include the free-form "extra" yt-dlp
  arguments, and passwords or user names given as `-p`, `-u`, `--password` or any
  `--*password` option are scrubbed from every report text.

- **Smaller fixes.** Heading-sort saves and watch-list leaving-date saves now write in the
  background (the window no longer waits on the disk); a failed recipe page read keeps
  its row log, friendly status and watchdog activity; and TasRip-folder migration and
  `TasRip-vX.zip` update assets match again.

## New in 1.4.2

The reliability update. Nothing new to learn - the same app, much harder to trip over.

- **A crash can't eat your queue any more.** Every list the app saves - the queue, settings,
  history, the watch list, your logins - is now written whole: the new copy is finished first,
  then swapped in in one step. A crash or power cut mid-save leaves the old file standing instead
  of a half-written one, and a file damaged beyond reading is set aside as (for example)
  `settings.json.broken` with a plain note in the log, instead of your settings quietly resetting.

- **Two copies of the app can't fight over one folder.** Starting Royal Ripper while it's already
  running used to let both copies edit the same files. Now the second start says so and leaves,
  and the first copy keeps working.

- **An interrupted update finishes itself.** If a power cut or a locked file interrupts the
  update's file copy, the next start quietly re-runs that same copy before anything else, so the
  app always wakes up as a whole install - and then tells you the update finished.

- **A failed exe rebuild no longer deletes RoyalRipper.exe**, and a leftover update staging
  folder no longer gets in the next update's way.

- **Emoji titles and non-English PCs.** Every file the app reads and writes is UTF-8 now: titles
  with emoji or accents survive, and files written the old way (in the PC's local encoding) are
  converted the first time they're loaded.

- **A hung download tool is caught and killed.** A tool that goes silent for ten minutes with no
  progress (thirty for the quiet muxing step, judged by the file still growing) is killed with its
  whole process tree, the row says so in plain words and the queue carries on - and a PC sleep
  never counts as a hang.

- **Network trouble speaks plainly.** Server 500s, block pages, refused proxies and reset
  connections used to say "Failed - see the log" (or save half a file as complete); each now says
  what happened and what to do.

- **A vanished or swapped save drive pauses the queue** instead of writing somewhere wrong - the
  app remembers the drive's serial number, not just its letter.

- **Nothing hangs forever and nothing pretends to succeed.** Every background program the app
  runs now has a time limit, and a tool that claims success without saving anything is no longer
  reported as Done.

- **The app starts faster** - about 18% on this PC (1.67 s -> 1.37 s median to "Ready.") - and no
  longer drops a scaling_debug.txt file in the app folder at every start.

- **Per-site proxies swap all at once.** A download that started while you saved new per-site
  proxies could slip out without its proxy (the NZ check could briefly say "not available in your
  region"); the new table now takes effect in one step.

## New in 1.4.1

- **Leaving soon.** The Watch tab now lists each watched show's episodes that the service says
  it's about to drop - the ones you haven't downloaded yet, soonest first - with a "Get them
  now" button that queues them the way the show's own watch check would (the selected rows, or
  all of them). How far ahead the list looks is yours to set in Settings > General. TVNZ+ and
  ThreeNow publish each episode's leaving date in the details the app reads anyway, and SBS
  shows get one extra catalogue read per check; services that don't say when episodes leave
  (ABC iView, 7plus, 10, 9Now) simply never appear in the list. Downloads still keep the
  leaving date the site states for the History tab's Leaves column, and a downloaded episode
  stays out of the list even when its date is still ahead.

- **Plain file naming.** The folder-layout naming option is now called "Show / Season folders"
  (the folders themselves are unchanged), and the XML .nfo option is retired - settings that
  used the old names move over by themselves the first time 1.4.1 starts, and the log says so.

- **Find missing episodes.** Tools > "Find missing episodes ..." checks a show against a folder
  on disk: it reads the S01E02 / 1x02 / "Episode 12" numbers out of the file names (and the
  Season folders around them), compares them with the service's own episode list plus your
  history and archive.txt, and lists what's missing to tick and add to the queue. The folder is
  only read - nothing in it is moved, renamed or deleted. When the folder and the site clearly
  number episodes differently the finder says so at the top and leaves everything unticked for
  checking, and a "Show what I have" checkbox lists the episodes you already have with why each
  counted (number, title, history or archive).

- **Queue control.** Right-click a queue row for Move up, Move down and Download next
  (Ctrl+Up / Ctrl+Down move the selected rows too), Pause and Resume. Pausing a running
  download stops it cleanly - yt-dlp's partial files are kept - and the log says whether
  resuming picks up from them or starts from the top. A download that runs inside the app
  itself can't be half-stopped, so its Pause says so ("let it finish or Remove it after it
  stops"); a live recording is stopped, not paused - "Stop recording (what's recorded is
  kept)" asks first. Pausing during the re-encode or the final mux is remembered, and
  resuming deletes that step's half-written output so the step is redone from the kept
  original - a half-written file is never treated as finished. Retry, Remove, Pause and the
  moves work on several selected rows at once (Ctrl/Shift-click), and the queue's order and
  its paused rows are saved with the queue so they come back next start.
- **ABC/SBS sign-ins survive a locked browser.** A user report showed downloads saying the
  browser sign-in couldn't be read while the sign-in status said signed in: the status reads
  cookie names off disk (works while the browser runs), but the download hands the browser's
  cookie store to yt-dlp live, and that copy can fail when the browser is open or has just
  updated. Now a Firefox download that hits that error gets one retry from a private copy of
  the cookie database - main file plus the -wal and -shm side files, so a sign-in made while
  Firefox is still open counts - and the copy is deleted the moment the download ends (its
  temp path never shows in the log). For other browsers, and whenever a sign-in isn't
  picked up, the app, the checkup and the Sign in dialog say the same thing: sign in to the
  sites in your browser, Firefox works most reliably, and if a sign-in isn't picked up
  close the browser completely and try again, or use Firefox - and the checkup's sign-in
  lines say the same instead of a plain green.
- **Start the queue later, and let the PC sleep when it's done.** "Start later" on the
  queue bar opens a time picker (hour and minute on a 5-minute grid, today or tomorrow):
  the queue then starts by itself at that time. The status line shows what's planned and
  the same button cancels it; if the app is closed before the time comes, nothing happens
  - the dialog says so. And "When the queue is done" (Settings > General) can Sleep or
  Shut down the PC once everything finished: a 60-second countdown window with a big
  Cancel button comes first, it's skipped entirely when a recording is running or
  anything failed, and stopping the queue yourself means nothing happens. Windows' own
  commands do the work (shutdown /s /t 0; sleep via SetSuspendState).
- **Option presets.** A Presets dropdown sits beside the options: pick a preset and every
  option above fills in from it (the save folder isn't part of a preset). Two starters
  ship - "Best quality (MKV)" and "Audio only" (keeps the original audio, no re-encode) -
  and "Save current options as ..." turns the options as they stand into a preset of
  your own; Rename and Delete manage them.
  Presets live in settings.json and travel with the setup zip.
- **Keyboard shortcuts.** Ctrl+V pastes the clipboard into the links box (unless you're
  typing in a text box), Ctrl+Enter adds it to the queue, Delete removes the selected
  rows while the queue list has the focus - it asks first when one is still running -
  Ctrl+F jumps to the History search, F5 checks the watch list now, and Ctrl+, opens
  Settings. The Ctrl+Up / Ctrl+Down row moves stay, and Help > Keyboard shortcuts
  lists them all.
- **The layout is remembered.** The window comes back the size and place you left it
  (pulled back on-screen if that monitor is gone), the columns of every list keep
  their widths, clicking a heading sorts History / Watch list / Leaving soon /
  Plugins (click again to flip, and the sort survives a restart and a refill), and
  the app reopens on the tab you last had open. The queue's order is the download
  order, so its headings don't sort it - Move up / Move down still runs that.
- **Offers links you've copied** (Settings > General, off to start with). When the
  window comes to the front and the clipboard holds a link from one of the supported
  services - the AU and NZ sites, Tubi, and podcast pages like ABC Listen and SBS
  Audio - that isn't queued or downloaded yet, a slim bar asks "Add this link?" -
  Add queues it the normal way, Pick episodes opens the picker, x says no for the
  session. Nothing is ever added by itself, and the clipboard is only read, never
  logged or saved.
- **The queue shows sizes.** After a row is queued the app quietly asks yt-dlp what
  the chosen format would weigh and shows it in a new Size column ("?" when the site
  won't say). Pressing Start puts the queue's estimated total next to the save drive's
  free space in the log, and the status line warns when the queue won't fit. Nothing
  is downloaded to find out, and the answers are remembered per link. The lookups
  are polite: one at a time, never two for the same service, and a service that is
  busy downloading is left alone until it finishes. Sites that sign in with a
  password (10) are never looked up - they read "?" - and a watch-list check adds its
  rows without looking anything up until you open the queue tab. "Estimate download
  sizes" in Settings > General turns it off for slow connections or touchy accounts.
- **Watch list details.** The Watch list tab now shows each show's Last new episode
  (when an episode last turned up) and Next check (when its waited-for episode airs,
  or when the daily check is next due), and each show can have its own quality, save
  folder and file naming - select a row and press "Show options ..." (or double-click
  it). Anything left on the main setting follows the Downloads tab, and the leaving-soon
  badge stays on the Last checked column.
- **Small fixes.** The Pick episodes dialog now has a Leaves column showing the day an
  episode leaves the site for the services that say so (SBS, TVNZ+, ThreeNow), and the
  app's background helper programs no longer flash a black console window on Windows.
  When the PC's hibernation is on, the "when the queue is done" choice says Hibernate
  (what the sleep command really does then) instead of Sleep - and when Windows won't
  say clearly (a non-English system, say) it reads "Sleep (or hibernate, if this PC
  uses it)" rather than guessing. Size estimates wait at
  least three seconds between lookups on the same service, so a whole season queued at
  once doesn't fire a burst of requests, and a restored queue row shows its saved title
  in the Title / URL column again instead of the Speed column.
- **First-time setup.** A new install starts with a short 3-step setup: where your
  downloads go and how files are named (Simple names or Show / Season folders), a
  word about signing in with Firefox plus a "Check my sign-ins" button, and
  "Test channels now" (or Skip setup). It only appears on a first start with no
  settings.json - an update keeps its settings, so it never shows there - and Tools >
  "Run setup again" reopens it any time.

## New in 1.4.0

- **The site's weather is timed, and busy patches are waited out.** Before and during a
  download the app asks the site's servers how briskly they're answering, and a rough
  patch is waited out instead of failed: the row says "Waiting for the site to settle
  (try 2)" while it waits, and the download carries on by itself once the site answers
  briskly again. On by default (Settings > General) - untick "Weather-aware retries"
  for the old behaviour.
- **Tools > "Site status ..."** - one cheap probe per service before you queue a night's
  worth of downloads: each site's own servers, asked politely, with TVNZ+ also getting
  its NZ connection asked (the tunnel is the usual culprit there). Complements
  "Test all channels": that one signs in and checks quality, this one just asks whether
  the servers are answering at all.
- **"The site changed this episode."** Re-queue an episode you already have (right-click
  > Retry on a skipped row) and the app compares the site's copy against yours - size,
  length, picture size and sound, plus a hash of the decoded stream when decode-verify
  has run. Identical, and it says so and keeps your copy; changed, and a dialog offers
  keep-both (the site's copy lands next to yours, tagged "(Site)"), replace (your old
  file moves into a `.old` folder beside it) or keep-mine. Stop while it's asking and
  both stay.
- **Audio description as a choice.** Settings > General has an "Audio description" tick
  (off by default). With it on, a download prefers the show's audio-described track when
  the site carries one, and keeps the described mix instead of dropping it; when the
  site has none, the show's own sound is used as always.
- **Decode-verify: the finished file plays all the way through before the app says
  Done.** Tick "Decode-verify every download" in Settings > General and ffmpeg plays
  each finished file through in fast-forward, so a file that looks finished but won't
  play is caught and retried instead of shipped. The row passes "Verifying" and lands
  "Done ✓ (decode-verified)". It adds a minute or two per download, so it starts off.
- **Download receipts.** Tick "Download receipts" in Settings > General and every
  download leaves a plain-text receipt in a `receipts` folder beside the app: the
  address, when it ran, what landed, each file's size and its SHA-256 - the honest
  paper trail for "did last night's batch really come down?".
- **The brute inside: a third way down when both downloaders lose to the weather.**
  When the device route and the hosted route have both lost to the site's weather, the
  app now crawls every segment in small 256 KB slices - short-lived requests that ride
  out a bad connection, with progress that survives a restart. The row says "Both
  downloaders lost to the site's weather - trying the slow steady way", then counts
  the crawl out: "Crawling segments video 12/230 (5%)". It never signs a licence
  itself - it uses the key exchange the other routes already completed - and it has
  already landed episodes nothing else could.
- **Right-click any queue row > "Why is it doing this?"** The house specialty, made
  interactive: a plain-words paragraph for whatever the row is in - what the phase is,
  what usually makes it stick there, what to try - followed by that item's own log
  lines. Works on queued, running and finished rows alike.
- **The watch list waits for the air date.** ThreeNow's catalogue dates every episode,
  so a watch check now holds an episode dated ahead instead of queueing a download the
  site can't serve yet: the watch tab shows "next airs Sun 20 Dec" while it waits, and
  the first check after that date queues it (the daily check stays the engine; a
  premiere evening missed while the app was shut gets one catch-up check on next
  start). It never queues before the site says the episode is available.
- **Tools > "App checkup ..."** - the mechanic's report on the machine, read-only:
  the tools present and actually runnable, the sign-ins per site, the sites' servers,
  the NZ connection, room on the drive against the free-space minimum, the download
  folder taking a write, the settings file still reading, and the app's own update
  state - each line an OK / NOTE / FIX in plain words, with a Copy report button that
  scrubs emails, tokens and your user name first. It only looks; "Check the
  installation" stays the one that mends.
- **A beta channel.** Settings > General > "Get beta updates" (off by default) offers the
  betas too: each one is a GitHub pre-release tagged with the plain next version number,
  and the prompt (titled Beta) shows its release notes. A beta installs through the same
  SHA-256SUMS.txt check as a stable, the app remembers it's running one (App checkup says
  so), and turning the tick off returns you to the normal releases at the next stable
  release.
- **The built-in plugins own up to being built in.** The two plugins that ship with the app
  (the SBS fix and the News24 / NZ On Screen / MAORI+ tack-ons) now say so on the Plugins
  tab - "Royal Ripper (built in)" instead of a pretend repo name - record their author and
  where their code came from in their source.json, and skip the GitHub updater (they update
  when the app does).
- **SBS search finds the show, not its TV channel.** Shows with a 24-hour live channel
  sharing the name (Insight) used to offer the channel's address first, and the real
  series' listing dead-ended on an address shape that doesn't exist. Each kind now
  goes to its own address, the channel is marked "(live channel)" in the search, and
  listing a show that turns out to be the channel falls back to the real series'
  episodes - so queueing a show page can't end up recording whatever the channel
  happens to be airing. Queue the channel on purpose and it still records live, with
  the log saying so up front.
- **RoyalRipper-AV-fix.bat ships with 1.4.0** as a separate download on the
  [GitHub release page](../../releases) - the in-app updater only brings the zip (the bat
  travels beside it, not inside it: one antivirus's own heuristic flags it in an archive).
  If you ran the antivirus fix from an older version, run `RoyalRipper-AV-fix.bat remove`
  once to clear the old folder-wide exclusion, then run it again from the new folder to
  re-add the fix for this version's exe.
- The offline suite stands at 521 green - 148 more tests than 1.3.2 shipped with.

## New in 1.3.2

- **Pick the sign-in browser.** Settings > General has a "Sign-in browser" choice -
  Auto (Firefox first), Firefox, Edge or Chrome. It decides which browser 'Sign in to a
  site' opens and checks first, and which browser's sign-in a download picks up. The
  site-status dialog and "Check all sites" honour it too - they used to probe Firefox
  only, so a sign-in living in Edge or Chrome was reported as "not signed in".
- **"Check all sites"** in the sign-in window: one click that checks every site and
  reports which browser (if any) carries each sign-in. Read-only - it never changes
  your cookies setting.
- **A failed download can retry itself.** Tick "Retry a failed download once, about
  10 minutes later" in Settings > General, and a download that fails for a passing
  reason (a licence server's 502 storm, a CDN hiccup) is quietly re-queued about ten
  minutes later - the row shows "Queued (auto-retry)" while it waits, and it still
  counts as your one retry, not a loop. The re-queued row also keeps its Speed column
  clean now instead of carrying the episode title there.
- **Steady speed and ETA.** Both download tools recompute their speed and ETA from the
  last instant, so the row's numbers jumped around. A rolling 15-second average tames
  them while still following real changes within a few seconds, and the average resets
  whenever the download changes stage (video to audio, a new part) so a fresh stage
  reports its own numbers.
- **A licence-server rough patch says so.** A protected download that died on a 502 or
  503 used to collapse into "This one is protected, so it can't be downloaded" - the
  row now says "The site's licence server is having a rough patch - wait a few minutes,
  then Retry", because the stream was never the problem.
- **Sidecar .srt files when you want them.** Next to "Subtitles (embed)" there's a
  "Sidecar .srt" tick: when it's on, every download also saves its subtitles as
  "Title.en.srt" beside the video, for players that don't read
  embedded tracks. Embedding stays on by default and the sidecar starts off - tick
  it if your player needs the separate file.
- **The CDN's 403 refusal waves are ridden out.** A busy CDN edge refuses segments in
  short bursts - during validation TVNZ+ went through patches that 403'd one segment
  every few seconds for a minute at a time, and each refusal used to throw away the
  whole attempt and restart it from segment 1. A 403 now rides the same retries a cut
  body always did, so a rough patch costs a few seconds instead of the download.
- Under the hood: the sign-in state check is one shared helper (the dialog, the
  per-row check and Check-all-sites all read the same truth), the three zip-safety
  checks are one `zip_member_parts()` predicate, the three hardcoded browser UA
  strings are one `BROWSER_UA`, background work and window-thread call-backs go
  through `App.bg()` / `App.ui()` instead of 24 hand-rolled thread starts and 34
  raw queue posts, the worker loop's six identical retry blocks became one
  `attempt()` closure, and the section markers through the protected-download code
  now say what each stretch actually does.
- The offline suite stands at 373 green - 47 more tests than 1.3.1 shipped with.

## New in 1.3.1

- **The queue row shows what an NZ download is actually doing.** N_m3u8DL-RE draws one
  progress bar per track glued straight onto the next with no newlines, and the audio and
  subtitle bars sit at 0.00% until their turn - the row read every percentage in the chunk
  and let the idle 0.00 win, so TVNZ+ downloads sat on 0 the whole way through. The bars
  are now read per track: the row shows "Downloading video 214/456" with the percent, the
  speed and the ETA, then the audio's turn, then "Merging segments" - and the tool's log
  lines become plain-words phases instead of silence.
- **TVNZ+ and ThreeNow are back, and TVNZ+ says plainly what it needs.** The NZ recipes
  and resolvers return from before the 1.2.1 strip, sign-in goes through Firefox's
  localStorage again, and every NZ-related error tells you the fix in words. TVNZ+ needs
  you to bring your own NZ connection - the whole walkthrough is at
  [The NZ connection, step by step](#the-nz-connection-step-by-step-tvnz). ThreeNow
  plays from anywhere.
- **Protected TVNZ+ downloads at real HD now.** TVNZ+'s video ladder ships as two sets
  (SD rungs and HD rungs in separate groups), and first-set-wins had capped TVNZ+ at
  576p even on Best - the route now takes the set with the tallest rendition. Every
  track's key id is matched against the licence's keys (each set carries its own), and
  manifests that ship without a pssh box get one synthesized from the manifest's own
  key ids. Verified live: 1080p and 720p Taskmaster NZ downloads, frame-complete.
- **The downloader is steered properly.** Proved against N_m3u8DL-RE 20260628 that
  --auto-select ignores -sv/-sa selectors but drop selectors combine with it: a quality
  cap now drops the taller renditions (a 720p ask gets 720p), and TVNZ+'s
  audio-description track is dropped by role so the main programme audio is muxed.
  Retries on the protected route went from 3 to 10, and the Fragments setting now also
  sizes the hosted route's own fetch pool (it was hardcoded to 4 threads).
- **Licence storms can't starve the queue.** Granted stream keys are banked and
  reused until they age out, and the cache follows the app wherever it actually lives.
  The bank is re-granted once a day at startup (each banked stream remembers the exact
  request that produced it, so the refresh is one licence round-trip per stream, and a
  storm later in the day finds a warm cache instead of an aged one). If the licence
  server still won't answer, the device sweep rides it out - round after round a
  minute apart - and as a last resort the keys banked from an earlier grant still
  count past their trust window, because content keys don't rotate for an episode
  that's still up.
  The TVNZ+ play ticket survives tunnel cuts, the protected stream's init data gets the
  whole-download treatment (re-read the episode for a fresh play address, re-fetch the
  manifest), a geo-wall 403 with an NZ connection set is weather to wait out rather
  than a verdict, whole-download attempts sit 30s apart so a fresh one lands after the
  CDN edge has cooled, and OpenSSL's misleading "[Errno 2]" on a cut TLS read counts as
  the same tunnel-cut family instead of a missing file.
- **Two protected downloads at once.** The hosted-browser route's whole-body lock only
  ever guarded its once-per-process init; each download now runs its own browser
  instance, storage dir and work files, so the queue's parallel setting applies to
  protected items too.
- **Closing the window mid-download can't wedge the exit any more.**
- **A tack-on plugin hands News24, NZ On Screen and MAORI+ to yt-dlp**, SBS's episode
  listing reads the show page's ld+json, a protected-only title on a site with no recipe rides
  the protected route, a deprecated yt-dlp call is gone, and every fancy glyph lives as
  a \u escape so no editor can garble them again.
- **TVNZ+ downloads through the hosted route keep their captions.** TVNZ+ serves its
  subtitles as a wvtt text track on the stream's own manifest, which the playback data
  doesn't mention - so a download that rode the hosted route came out picture-and-sound
  perfect but subtitle-less while the same episode via N_m3u8DL-RE carried captions. When
  nothing else produced subtitles, the manifest's text track is now pulled the way the
  video was (init plus every timeline segment through the byte-range medicine), decoded
  straight out of its wvtt samples and muxed in. Verified against a reference download:
  all 885 cues, text and timestamps identical.
- The offline suite stands at 326 green - 141 more tests than 1.2.3 shipped with.

## New in 1.2.3

- **Fixed: 7plus and 9Now downloads failed at once with "Couldn't download ..."**
  The retry-everything safety net that 1.2.1 added around hosted-browser downloads was
  wired to the downloader the wrong way at its one call site, so every protected
  download died with a Python error before fetching a single piece - the log read
  "Couldn't download <url>: hosted_download_retry() got an unexpected keyword
  argument 'extra_headers'". The licence headers now travel the way the wrapper
  expects, and both sites download again. Unprotected downloads (ABC iView, 10, SBS)
  never went through that path, which is why only 7plus and 9Now looked broken.
- A new offline check reads every function call in the app and refuses any call
  that hands a function a keyword it doesn't accept, so this class of slip can't
  ship again.
- **Settings no longer vanish if settings.json carries a BOM.** A settings file
  saved by PowerShell or some editors starts with a UTF-8 BOM, which the app
  couldn't read - it silently started with default settings and then overwrote
  the real ones the next time it saved. Such files now load normally.

## New in 1.2.2

- **The custom yt-dlp engines are retired.** The two 28 MB builds (`yt-dlp-modified.exe`
  for 10, `yt-dlp-iView-beta.exe` for ABC iView) carried extractor patches that have since
  landed in yt-dlp itself and moved on - today's yt-dlp signs in to 10 and reads iView
  just as well, so the exes only added 56 MB to every install and two more things that
  could go stale. Both sites now download with the standard yt-dlp, which updates itself.
  If you had your own engine in `bin\engines`, it still works: the Settings > Tools &
  engines > Site engines mapping is unchanged, and hand-supplied builds stay welcome.
- **The zip carries no exes at all now**, so it stays small and passes every antivirus
  scan clean.

## New in 1.2.1

- **A show's episode list no longer stops at the first season.** The catalogue
  request 7plus answered carried a legacy flag that made it return only season 1
  (*Fat Pizza: Back in Business* listed 4 of its 11 episodes; *Home and Away* 225
  of 453). The listing now asks the same plain request the site itself does, and
  every season comes back.
- **"Season 2 Episode 5" titles get their numbers.** 7plus names many episodes
  that way, which yt-dlp can't read season and episode numbers from - those
  downloads landed in folders as `S01E00`. The app now reads the numbers straight
  out of the title, so the file lands as `S02E05` where it belongs.
- **The zip ships clean of antivirus heuristics.** The antivirus-fix script rode
  inside the zip, and its Windows Defender commands tripped one antivirus's own
  heuristic (1 of 65 vendors flagged the whole zip). The script still lives here in
  the project's file list, but rides in neither the zip nor the release attachments,
  and the launcher drops a pointless "execution policy bypass" flag its download
  commands never needed.
- **One slow moment no longer loses a 7plus download.** Protected downloads
  already retry a cut segment many times over, but one long enough stall still
  killed the whole episode (a full season of *Fat Pizza: Back in Business*
  showed it: half the episodes died at a late segment). The whole hosted-browser
  download now gets three spins before the app gives up on it.
- **TVNZ+ and ThreeNow have been retired.** Their shows only play from inside
  New Zealand, which needed an extra connection set up on the PC - more fuss
  than it was worth for most people. All the Australian channels (ABC iView,
  10, SBS On Demand, 7plus, 9Now) download exactly as before. The "NZ
  connection" setting has gone with them; the per-site proxy table
  (Tools > Per-site proxies ...) stays for any other geo-locked site.

## New in 1.2.0

- **TVNZ+ and ThreeNow now work.** Sign in once from the Services tab and both NZ
  players download like the Australian ones. TVNZ+ blocks non-NZ addresses on some
  shows; if that affects you, set a New Zealand proxy in Settings > Advanced
  (`nz_proxy`).
- **Protected downloads use your browser's own key exchange, no extra tools.** TVNZ+'s
  manifests are SegmentTimeline-addressed (and the play service serves an
  ad-stitched manifest by default), a shape N_m3u8DL-RE never converges on; Royal
  Ripper now asks for the clean single-period manifest, reads it itself, fetches
  the segments using the key exchange your browser already provides - nothing
  leaves the process with the stream keys.
- **Protected downloads shrug off flaky CDNs.** A segment body cut mid-download
  resumes from where it stopped instead of starting over, the licence server's
  502 bursts are ridden out, a segment the browser's key exchange refuses is refetched
  cleanly, a cut that kills the whole fetch gets three more spins, and the log
  announces every retry so a rough patch never looks like a hang.
- **The "dies at a random segment" TVNZ+ failure is fixed.** The browser's key
  exchange refused some perfectly good video samples with a "no key" error - every sample
  whose first NAL is 256-511 bytes starts its clear lead with an Annex-B start
  code (00 00 01), which the browser's parser won't accept - so full TVNZ+ titles always died
  part-way while short downloads sailed through. The clear bytes of a sample now
  stay put and only the protected part is handed to the browser, spliced back afterwards:
  byte-identical output, zero refusals.
- **Queue a whole 10 season in one go - opt-in.** Settings > General > "Queue a whole
  season when a season link is pasted" (off by default). Paste an episode link from a
  10 show and the rest of that season is queued behind it.
- **The site engines are no longer inside the zip.** The two custom yt-dlp builds
  (10 and ABC iView) are downloaded into `bin\engines` on first run and checked against
  a pinned SHA-256; a mismatched file is deleted, not run. If an engine's download isn't
  set up yet you can drop the .exe in that folder yourself - see `bin\engines\README.txt`.
- **The antivirus fix script is narrower and reversible.** `RoyalRipper-AV-fix.bat` now
  exempts only `RoyalRipper.exe` (the file, not your whole folder), works with any
  folder name (apostrophes included), and `RoyalRipper-AV-fix.bat remove` undoes it.
  It also shows the file's SHA-256 fingerprint and links to Microsoft's
  [false-positive submission page](https://www.microsoft.com/wdsi/filesubmission).
- **Plugins are installed more carefully.** A plugin install pins the exact GitHub
  commit it came from (recorded in its `source.json`), the install prompt says who wrote
  it and defaults to **No**, updating shows old and new commits with a
  compare-them link before it asks, and plugin zips get the same safety checks as app
  updates (no `..\` escapes, drive letters, or oversized unpacks).
- **An update with no checksum is not installed.** If a Royal Ripper release ever ships
  without its checksum file, the app refuses and tells you to fetch it by hand instead
  of silently skipping verification.
- **Notifications can't be broken by a show's name.** Balloon-tip text travels through
  environment variables, so a title with quotes, apostrophes or `$()` in it displays
  as-is instead of being run as a command.
- **Problem reports redact more.** Any URL parameter whose *name* looks like a credential
  (token, sig, auth, key, hdn, policy, session, jwt), long hex/base64 values, and
  `Authorization` / `Cookie` / `X-*-Auth` header values are all `[removed]` now, whatever
  site they came from.
- **Sign-ins don't linger in temp.** The private config file that holds a download's
  password is deleted as soon as that download finishes (and anything older than an
  hour is swept at startup and when a queue ends) - it used to wait until the app was
  closed.
- **A saved 10 sign-in from another PC is detected.** Windows encrypts saved passwords
  per machine; if yours was remembered on a different PC the app now says so and asks
  you to sign in again instead of quietly failing.
- **The launcher pins its downloads.** `RoyalRipper.bat` now checks the Python
  installer against a pinned SHA-256 before running it (a mismatched installer is
  deleted), and the portable Python comes from a pinned python-build-standalone release
  instead of "whatever is latest right now".
- **A protected download that dies mid-way now retries itself.** N_m3u8DL-RE - the tool
  that fetches protected streams - can be killed part-way by a file it is writing
  being locked for a moment (usually the antivirus scanning a big file). That now waits
  and resumes (up to three tries) instead of failing the download.
- **Quieter log for protected downloads.** N_m3u8DL-RE's live progress updates no longer
  pour into the log as one huge line; the log keeps its real entries (and the crash
  reason, if there is one) while the progress bar still moves in the app.
- Housekeeping: the offline suite still passes, now 200 tests.

## New in 1.1.8

- **A finished download is now checked before it's called Done.** After every download,
  ffprobe reads the file back; if a file has no readable duration (a download that
  silently truncated), it's downloaded once more automatically instead of shipping a
  broken file, and if the second copy still doesn't check out the row says so plainly.
- **One automatic retry for failures that clear themselves.** A download that failed
  because a file was briefly locked (the "WinError 32" crash, usually the antivirus
  finishing its scan) or a network hiccup (timeout, connection reset, 5xx) now retries
  itself once, with a short wait, instead of marking the row Failed. Resumes where it
  left off; you can still Retry by hand for anything else.
- **SBS: signed-in sessions that expire no longer fail the download.** If SBS answers
  "only available for registered users" even though browser cookies were sent - the saved
  session has expired - the download retries once without them (SBS lets anonymous
  downloads through at standard quality) instead of failing.
- **Half the first-run ffmpeg download.** The first run now fetches gyan.dev's
  "essentials" build (about 114 MB instead of 196 MB). It carries every codec the app
  uses - stream copy, mov_text/srt subtitles, x264 encoding, thumbnails - and BtbN's full
  build remains as the fallback source. Existing installs are untouched.
- **Quieter log.** yt-dlp's "Ignoring subtitle tracks found in the HLS manifest" warning
  no longer prints on every ABC iView download; Royal Ripper fetches subtitles itself.
- Housekeeping: the offline suite still passes, now 82 tests.

## New in 1.1.7

- **MP4 by default, MKV on request.** The Container setting was being ignored by the
  Australian-site recipes: they always saved `.mkv` no matter what the dropdown said.
  Downloads now follow the setting - MP4 unless you pick MKV. Subtitles are kept either
  way, as mov_text tracks in MP4 with their language, titles and forced flags, and the
  file starts playing while it downloads. `webm` on recipe sites still saves MKV, because
  these streams don't fit webm without re-encoding - the plain downloader offers real webm.
- **First-run Python fix.** On Windows PowerShell 5.1 the portable Python download could
  fail with "the Python release lists no checksum for this file": PowerShell hands the
  SHA256SUMS over as a byte array when GitHub serves it as octet-stream, so the checksum
  line was never found. It's now read from a file, with the release's own digest as a
  fallback, and verified either way.
- **If the Python download can't be fetched at all**, the first run now offers a menu
  instead of advice: try the download again, install Python on this PC straight from
  python.org (silent, for the current user, no admin needed), or quit.
- **Quieter log.** yt-dlp's two-line "You have asked for UNPLAYABLE formats" developer
  warning no longer prints on every protected download (the protected route asks for those
  formats on purpose).
- **32 fragments at once.** The Fragments setting - how many pieces of a stream download
  simultaneously - offered 1, 4, 8 and 16; 32 is now on the list for fast connections.
  It applies to every kind of download, the protected route included.
- **The install checks itself.** On the first start of every new version - and any time
  from Tools > Check the installation - Royal Ripper looks the installation over and
  fixes what a botched unzip, an over-eager antivirus or an old launcher leaves behind:
  settings, queue and engine files that no longer parse are kept as `.broken` and started
  fresh, 0-byte tool stubs are downloaded again, the site engines and launchers are
  restored from this version's own release (checksum-verified like an update), and a
  launcher older than the app is replaced from the release tag. Updating by hand runs the
  same check.
- Housekeeping: three unused imports are gone; the offline suite still passes 72 tests.

## New in 1.1.5

- **7plus protected streams with zero setup.** Protected 7plus episodes used to need a device
  file (`.wvd`) dropped into `bin\widevine` - extra tools, extra steps. Now Royal Ripper
  uses the key exchange your own browser already provides (Chrome, Edge, Brave,
  Opera, Vivaldi or Firefox): the browser signs the licence with its own certified
  identity and handles the stream itself. No private keys are ever extracted or stored,
  nothing is bundled, and nothing personal goes into the request beyond what your browser
  already sends when you watch 7plus normally. A `.wvd` device in `bin\widevine` still
  works as the fallback, and N_m3u8DL-RE is only needed when the browser route can't run.
- **Protected downloads follow your quality setting** the same way as everything else
  (the browser route picks the rendition to match, downloads the top audio track, and
  keeps your subtitles through the same mux as every other download).
- Housekeeping: the protected-stream plumbing has its own unit tests - 72 in the offline suite now.

## New in 1.1.4

- **The window now fits every screen.** Royal Ripper opened at a fixed pixel size, so on
  screens with Windows scaling above 100% (125/150/200%) or on high-resolution panels it
  came up too small, with cramped text and clipped rows. It now reads the scaling of the
  monitor the window is actually on - not just the primary - and sizes the window, every
  dialog and all fonts to match, so the interface is the same physical size on anything
  from a small 1080p laptop to a 4K panel. Moving the window between monitors with
  different scaling (a 200% laptop panel next to a 100% desktop) re-fits it live.
  There's no table of known screens: any resolution works - the size follows the
  display's own lines as a smooth ratio, from a 480p window up to an 8K panel - and
  if Windows' scaling can't be read (or a driver reports nonsense) the resolution
  alone drives the size.
- Queue rows no longer get cut in half on scaled displays - and stay right after
  switching between light and dark mode, which resets them.
- On older Windows without the modern DPI APIs, the app now still opts in to DPI
  awareness instead of rendering blurry.
- A one-line `scaling_debug.txt` is written next to the app on each start, recording what
  it detected - include it when reporting "it looks wrong on my screen".
- Housekeeping: a stray duplicated docstring in the licence helper is gone, and
  the scaling maths has its own unit tests.

## New in 1.1.3

- **Every tool it downloads is checksum-verified.** yt-dlp, ffmpeg, MKVToolNix and 7zr are checked
  against their publisher's own checksum lists before use (yt-dlp's SHA2-256SUMS, ffmpeg's
  checksums.sha256, MKVToolNix's sha256sums.txt, 7zr against a pinned hash). Tools with no published
  checksum log their resolved SHA-256, so anything swapped on the way is visible. See
  [SECURITY.md](SECURITY.md) for the full picture: sources, verification, what the app stores and sends.
- **Safer updates and builds.** The build helpers (PyInstaller, pywidevine) install from pinned,
  hash-verified packages (`pip --require-hashes`); zips are unpacked defended against path traversal
  and zip bombs; the app's own update zip is verified against the release's SHA256SUMS.txt when present.
- **Credentials cleaned up.** Sign-in details reach the download engine through a temporary file that
  is deleted straight after use (with a sweeper for leftovers), and the old automatic Defender
  exclusion is gone - Royal Ripper no longer touches your antivirus settings at all.
- **"Report a problem" opens your real browser.** The link buttons read the Windows default-browser
  registration and start that browser directly (a broken "open with" association only flashed a
  chooser), falling back to Firefox, then the shell.
- **9Now sign-in check tells the truth.** 9Now keeps its sign-in inside the browser session, so the
  check now says so instead of claiming you are signed out.
- **Show pages that wouldn't list now do.** 7plus (site CDN), 9Now (tv-series API), SBS (catalogue
  API) and ABC iView (page scrape) expand to episode lists the download engine reads directly. SBS
  playback is broken upstream - SBS retired their player API (yt-dlp issue #16529): listing works,
  downloads wait on yt-dlp.
- **Antivirus flagged RoyalRipper.exe?** Freshly built, unsigned exes are sometimes flagged by
  antivirus heuristics as a false positive. Grab [`RoyalRipper-AV-fix.bat`](RoyalRipper-AV-fix.bat)
  from this project's file list, put it in the app folder, and double-click it to check the file's
  SHA-256 fingerprint and add one narrow Windows Defender exception for that folder. It never turns
  your antivirus off.
- Housekeeping: 51 automated tests (was 34), covering pins, credential scrubbing, zip safety and
  checksums.

## New in 1.1.2

- **Protected streams download: 7plus, 9Now and 10.** Episodes that only offer
  protected streams used to fail. Royal Ripper now spots them, fetches the licence with a
  device file and lets N_m3u8DL-RE use it as it downloads - same quality the browser
  plays, no re-encoding.
  - Put a device file (`something.wvd`) in `bin\widevine` (create the folder if it
    isn't there). The helper it needs (pywidevine) is installed automatically on the first
    protected download.
- **Every subtitle track comes through.** Episodes with several caption languages or a
  forced track used to get only one - now all of them are embedded, and empty tracks aren't
  muxed at all. The SBS fix also stops SBS's empty DAI caption streams from hiding the real
  subtitles.
- **Tools > Per-site proxies ...** - send chosen sites through a proxy, one site per line:
  `sbs.com.au socks5://127.0.0.1:1080`. Downloads, sign-in checks, page reads and licence
  requests for that site all use it (longest host match wins, `#` starts a comment). This is
  how a geo-locked site works from outside its country.
- **10 fix:** show pages that answer bot-checkers with a 404-OK are repaired instead of
  failing.
- Housekeeping: tools older versions left in `bin` (wget, jq, mkvextract, mkvinfo,
  mkvpropedit) are deleted automatically when you update.

## New in 1.1.0

- **.nfo files are now off by default** for new installs. If you already use them, nothing changes - your setting is kept. To turn them on, pick *Scene (text)* next to **.nfo** on the main screen.
- **Less to download, less on disk:** tools Royal Ripper never actually used are gone.
  - **wget** - only there for old Tas Rip Pack .bat scripts, and the site it came from (eternallybored.org) was being flagged by Malwarebytes.
  - **jq** - also only for old Tas Rip Pack .bat scripts.
  - **mkvextract, mkvinfo and mkvpropedit** - came along with mkvmerge but were never used.

  Copies of these left in `bin` by older versions are deleted automatically when you update. If you still run an old Tas Rip Pack .bat that needs wget or jq, put `wget.exe` / `jq.exe` somewhere on your PATH instead.

## New in 1.0.8

- **TasRip is now Royal Ripper.** The files are renamed too: `RoyalRipper.bat`,
  `Update RoyalRipper.bat`, `royalripper.py` and `RoyalRipper.exe`. Coming from TasRip,
  either way works:
  - **Fresh install (cleanest):** unzip Royal Ripper into a new folder next to your TasRip
    folder and double-click `RoyalRipper.bat`. On the first start it copies your settings,
    archive, watch list, history, queue, saved 10 sign-in, site engines and tools across
    from the TasRip folder. Once you're happy, delete the TasRip folder.
  - **Or just overwrite:** close TasRip, unzip over your TasRip folder, then double-click
    `Update RoyalRipper.bat` (not the old `Update TasRip.bat`). It removes `TasRip.bat`,
    `Update TasRip.bat`, `tasrip.py` and `TasRip.exe`, and rebuilds the exe as
    `RoyalRipper.exe` if you used one.

  Either way, point any shortcuts at `RoyalRipper.bat` instead of `TasRip.bat`.
- **Royal Ripper updates itself from GitHub:** once a day it checks the
  [releases](../../releases) for a newer version. When there is one it shows what's new, and
  Update now downloads it, closes Royal Ripper, puts the new files in the folder (settings,
  archive, watch list, history and downloads are kept), runs the updater and starts it again.
  Or open the release page, choose Later, or Skip this version.
  Tools > Check for a Royal Ripper update checks straight away; Settings > General turns the
  daily check off.
- **Reports go to GitHub:** after "Report a problem" (or a failed row's report), Royal Ripper
  offers to open a new [GitHub issue](../../issues) with the version, Windows version and the
  failed link filled in, and opens the folder with the report zip so you can drag it in.
  You need a free GitHub account, and issues are public - the zip has passwords, email and
  your user name removed.
- **At once** (main options row): download 1, 2 or 3 episodes at the same time.
- **The queue is remembered:** close Royal Ripper with downloads waiting or failed and they're back
  next time - press Start to carry on.
- A failed row now says "double-click for a report". Double-click it (or right-click >
  Make a report for this item) for a small zip with everything logged for that one
  download - passwords and your user name removed. Send that instead of the whole log.
- **Tools keep themselves up to date:** yt-dlp daily, the others weekly (ffmpeg monthly). Each
  new version is tested before it replaces the old one; if it doesn't run, the old one is
  put back. Settings > Tools to turn it off; Tools > Update all the other tools now.
- **Antivirus helper** (Tools menu, and pops up by itself when a tool vanishes or Windows says
  a file "contains a virus"): one button re-downloads what was removed, and points you to your
  antivirus's own exceptions page (Royal Ripper never changes antivirus settings by itself).
- **Mac leftovers** (`._` files, `.DS_Store`, `__MACOSX`) are cleaned out on every start, so a zip
  passed through a Mac can't break the engines again.
- **Tools > Sign-in status:** one line per channel showing whether Royal Ripper can see your sign-in
  (and the 7plus login cookie). Double-click a channel to sign in.
- First start shows a window with a progress bar for each tool being downloaded.
- **Subtitle check:** after a download, the subtitles are checked against the episode length.
  If they stop early, have a big gap or are very thin, the row says "subtitles look
  incomplete" and the log says why (it's usually the site's own file).
- **Sidecar .srt:** when "Sidecar .srt" is ticked (main window options row, next to
  "Subtitles (embed)"; off by default), every finished download also gets a plain
  `.srt` file per subtitle track ("Show [id].en.srt" next to the video), because some
  players (Windows Movies & TV, Windows Media Player) don't show embedded subtitles
  even though the file carries them. Players that already handle embedded tracks
  ignore the extra file. Embedded subtitles are always on by default - that's the
  separate "Subtitles (embed)" tick.
- **Leaving soon:** when a site says when an episode expires, the log shows "Available until
  ...". If one fails and leaves within a week, you get a notification and the row shows
  the date. Most sites don't publish this, so you'll only see it sometimes.
- **Speed schedule** (Settings > General): e.g. limit to 2M between 07:00 and 23:00, full
  speed overnight.
- **Tools > Export my setup / Import a setup:** moves settings, watch list, history, archive and
  site engines to another PC in one zip. Your 10 password is never included.

## First run

1. Unzip anywhere (a USB stick is fine).
2. Double-click `RoyalRipper.bat`. That's it - it sets itself up:
   - no usable Python on the PC? it downloads a portable one into `bin\python`
     (nothing is installed on the PC, so it travels with the folder)
   - Royal Ripper then downloads every tool it uses into `bin`: yt-dlp, ffmpeg, N_m3u8DL-RE,
     aria2c and Streamlink, plus the Tas Rip Pack's other tools in the background:
     mkvmerge (MKVToolNix), SubtitleEdit (needs .NET Framework 4.8 - built into
     Windows 10/11) and 7zr (7-Zip's unpacker, used for MKVToolNix)

   The first start takes a few minutes; later starts are instant.

Everything comes from the official sources; nothing large is bundled.

**Coming from TasRip or MediaRipper?** Unzip Royal Ripper next to your old TasRip or MediaRipper
folder and its settings, archive.txt, site engines and tools are copied across on the first
start. Or unzip Royal Ripper over the old folder and run `Update RoyalRipper.bat`.

**Want a single RoyalRipper.exe?** Run `build_exe.bat` once. `RoyalRipper.bat` then opens the exe instead.
After an update, `RoyalRipper.bat` notices the exe is older than `royalripper.py` and rebuilds it by
itself (once, a few minutes) - so nobody gets stuck on an old version.

**Old Tas Rip Pack scripts:** `RoyalRipper.bat` makes an `Extractors` folder that points at `bin`, and
the tools sit where the scripts expect them (yt-dlp.exe, aria2c.exe, ffmpeg.exe,
mkvmerge.exe, N_m3u8DL-RE.exe, `SubEdit\SubtitleEdit.exe`). Drop the old .bat files
into the Royal Ripper folder and they run as before - including the iView and 10 bats that use
yt-dlp-iView-beta.exe and yt-dlp-modified.exe.

## Updating to a new version

Royal Ripper checks GitHub once a day and offers to update itself (see New in 1.0.8). To do it by hand:

1. Close Royal Ripper.
2. Unzip the new version over your Royal Ripper folder (say Yes to replacing files).
3. Double-click `Update RoyalRipper.bat`. It keeps your settings, archive, watch list, history
   and site engines, tidies away old files, gets any missing tools, updates yt-dlp,
   rebuilds RoyalRipper.exe if you use one, then starts Royal Ripper.

`Update RoyalRipper.bat full` also re-downloads ffmpeg, N_m3u8DL-RE, aria2c and Streamlink.

## Beta updates

Settings > General > "Get beta updates" (off by default) offers the betas too: each beta is a
GitHub pre-release tagged with the plain next version number, and the prompt (titled Beta) shows
its release notes. A beta installs exactly like a stable - same zip, same SHA-256SUMS.txt check -
and the app remembers it's running a beta (App checkup says so). Turn the tick off any time:
you'll go back to the normal releases at the next stable release.

## Search shows

*Top of the Downloads tab.*

Type a show name, pick "All 5 channels" or one channel, press Search. The results window
lists matching shows from iView, 10, SBS, 7plus and 9Now. Double-click one (or press Pick
episodes) to choose episodes, or Add whole show to queue, or Add to watch list.
10, SBS, 7plus and 9Now use each channel's own search; iView (which has no public search)
uses a web search for iView show pages, which is also the backup if a channel's search fails.

## Downloading

1. Paste links (one per line) - episodes, seasons, show pages, playlists, podcasts.
2. Pick options, then "Add to queue". Each item keeps the options it was added with.
3. Start. The Status column says what's happening in plain English. When a row says
   "Done ✓", double-click it to see the file. If one fails, it says why and what to do.

Right-click a row: play the file, show it in its folder, retry, remove, copy link.

**Pick episodes ...** - paste a season, show, playlist, podcast or iView channel page and press
this instead of Add to queue: tick just the episodes (or shows) you want.

## The options

*Main screen, as in 0.7.5.*

- **Mode / Quality / Container / Audio format / Browser cookies**
- **Prefer H.264/AAC** - streams that play on everything (never re-encodes)
- **Subtitles** - embedded, plus .srt files
- **Embed metadata / thumbnail, Whole playlist**
- **Save thumbnail (.jpg)** - the episode picture saved next to the video (media players use it)
- **.nfo** (Off by default)
  - *Scene (text):* a scene-style info file - release name, show/episode,
    air date, video/audio/subtitle details, size, runtime, plot.
    Only written for untouched downloads (WEB-DL): files you have
    Royal Ripper re-encode don't get one.
  - *Off:* none.
- **Skip already downloaded** - remembers finished items in archive.txt
- **File naming** - includes "Show / Season folders": `TV Shows\Show\Season 01\Show - S01E01 - Title`,
  `Movies\Title (Year)\Title (Year)`, `Audio\Show\Title`
- **Speed limit, Fragments at once** (4 default; 8-32 faster), **Use aria2c, AU site recipes**
- **Ask if below** (720p default) - before an AU-channel download starts, the log says what
  you'll get ("About to download: ... | 720p | 7plus signed-in stream"). If
  it's below this, a box asks: Download anyway or Skip (tick "same for the
  rest of this run" to stop it asking). Skipped items show why and can be
  retried later. Watch-list checks never wait on the box - they skip.
- **Save to, Extra yt-dlp args**

## Signing in (SBS and 10 need it)

Sign in to the sites in your browser. Firefox works most reliably; Chrome and Edge usually
work too. If a sign-in isn't picked up, close the browser completely and try again, or use
Firefox.

Press "Sign in to a site" and pick the site.

- **10:** 10 can't use a browser sign-in. Type your 10 email and password and press "Sign in to
  10" - it checks them with 10 straight away. Tick "Remember on this PC" so you only do
  it once (the password is encrypted so only your Windows account can read it, and it's
  never put in problem reports). "Forget" removes it.
- **Others:** follow the three steps (open the site in your browser, sign in and close the
  browser, Check my sign-in). Royal Ripper only reads the browser's sign-in; it never sees that
  password. Once you're signed in to 7plus, SBS, 9Now, iView or TVNZ+, Royal Ripper uses that
  sign-in for those sites automatically (unless you picked another browser under Browser
  cookies). TVNZ+ signs you in with a code it emails you; Royal Ripper reads that sign-in out
  of the browser and never sees the password. TVNZ+ also needs your own NZ connection
  (Tools > 'Per-site proxies ...').
  7plus only gives 720p to signed-in accounts (otherwise 504p/540p). It needs 7plus's
  own login cookie - "Check my sign-in" checks for exactly that one. If it says the cookie is
  missing, sign out of 7plus, sign in again, close the browser.

## The NZ connection, step by step (TVNZ+)

TVNZ+ checks your address before it plays anything: its streams only come out to
New Zealand. Royal Ripper never sets a VPN up itself - **you bring the NZ connection**,
and the app sends its whole TVNZ+ chain out that connection (the play ticket, the
manifest, every segment and the licence). ThreeNow needs none of this: it plays from
anywhere.

**The easiest way: a system-wide VPN, and you're done.** Most VPN apps list a
New Zealand server - pick it, connect, and every program on the PC answers from
New Zealand, Royal Ripper included. Nothing to paste, nothing to configure in the
app: sign in to TVNZ+ once (step 3 below), paste a TVNZ+ URL and download. The
trade-off is that the whole PC rides the tunnel while it's on. If you'd rather keep
the NZ exit to TVNZ+ only - or your VPN doesn't tunnel the whole PC - use the app's
own connection row instead:

1. **Get a proxy address that answers from New Zealand.** Any VPN or proxy that
   hands you one (`http://...` or `socks5://...`, usually `127.0.0.1` plus a port)
   which exits in New Zealand.
2. **Paste it into Tools > 'Per-site proxies ...'** - there is an **NZ connection
   (for TVNZ+)** row at the top of that dialog. Press **Test**. The verdict you want:
   `The NZ connection works: <ip> answers from New Zealand. TVNZ+ will play.`
   If it answers from another country, or doesn't answer at all, TVNZ+ will still
   refuse - fix the connection before downloading. This setting routes TVNZ+ only
   (your other sites keep their own settings), and it wins over the per-site table
   for TVNZ+ hosts.
3. **Sign in to TVNZ+ once**, from the Services tab. TVNZ+ emails you a code; the
   sign-in lives in Firefox and Royal Ripper reads it from there - it never sees
   your password.
4. **Paste a TVNZ+ URL and download.** That's everything - the connection is
   remembered, and Test re-checks it any time.

Neither a system-wide VPN nor an app connection? TVNZ+ refuses politely instead of
failing halfway: `TVNZ+ only plays in New Zealand - set up your NZ connection in
Tools > 'Per-site proxies ...'`. Everything else keeps working as normal.

## Services

| Service | Notes |
| --- | --- |
| ABC iView, 10, SBS On Demand, 7plus, 9Now | AU site recipes (below) |
| TVNZ+ | NZ; needs your own NZ connection (see [The NZ connection, step by step](#the-nz-connection-step-by-step-tvnz)) and a one-time Firefox sign-in |
| ThreeNow | NZ site, plays from anywhere - no proxy needed; TV-series episodes download (movies aren't in yet) |
| ABC Kids / ABC Entertains etc. | any show page works; for a channel page use Pick episodes |
| Tubi | movies and whole series |
| ABC Listen, SBS Audio, podcasts | saved as audio from the show's podcast feed - paste the program page; Royal Ripper finds the feed by itself |
| Pluto TV | yt-dlp's Pluto support is currently broken (and Pluto now wants an account) - if a Pluto plugin appears, install it from the Plugins tab |

Plus anything yt-dlp handles (YouTube, Vimeo, news sites ...). Protected titles on
7plus, 9Now and 10 download too (New in 1.1.2) - and from 1.1.5 7plus needs no device
file at all: your browser's own key exchange does the work. Other protected sites still can't.

## Australian sites ("AU site recipes", on by default)

iView, 10, SBS, 7plus and 9Now are handled the way the Tas Rip Pack did it:

- iView and 10 try the 1080p stream first, falling back to the standard one
- subtitles are fetched separately and muxed in, tagged English; SBS forced subtitles
  get their own track, flagged forced; none are switched on by default
- 7plus protected episodes use your browser's own key exchange (New in 1.1.5); N_m3u8DL-RE stays as the fallback
- season / series URLs and 10 show pages are split into one row per episode

These downloads follow the Container setting: MP4 by default (subtitles as mov_text
tracks), MKV if you pick it - built with mkvmerge like the pack did, ffmpeg if mkvmerge
isn't there (switch in Tools & engines). `webm` on recipe sites saves MKV, because these
streams don't fit webm without re-encoding (New in 1.1.7). Subtitles ffmpeg can't convert
(DFXP/TTML) are converted with SubtitleEdit.

## Record live TV

*Record live ... button, or Tools.*

Paste a channel's live page or a stream address (.m3u8), how many minutes, and start now or
at a set time. Royal Ripper finds the stream with yt-dlp, and falls back to Streamlink if yt-dlp
can't. Saved in the Live folder. Keep Royal Ripper open until it's done. Right-click to stop.

## Watch list

*Tab.*

Add a show, season, channel or podcast. Royal Ripper checks it once a day (or press Check all
now) and downloads only episodes that aren't in archive.txt. "Only titles containing"
narrows it down. Tick "Skip the episodes already out" to only get new ones from now on.

## History tab

*Tab.*

Everything downloaded, searchable: play, show in folder, copy link, download again.

## Dark mode

Click "Dark mode" on the menu bar (or Settings > General). It's remembered.

## Settings

*Tools > Settings, or the Settings button.*

- **General** - dark mode, notification + sound when the queue finishes, pause the queue when
  the save drive is low on space (5 GB default), daily watch list check,
  Windows certificate checks
- **Encoding** - re-encode after downloading (off by default): H.264 / H.265 / AV1, quality,
  speed, resize, audio. "Upscale to 1080p" turns 720p into 1080p (Lanczos +
  light sharpening) - cleaner on a big TV, but it can't add real detail and
  files get bigger. CPU unless you tick "Use the graphics card"; "Check my
  hardware and recommend" tests this PC and suggests the best option
- **Tools & engines** - yt-dlp Nightly (the default - newest site fixes) / Stable, daily update on/off, each tool's version with
  Reinstall, site engines, AU recipe on/off per site

## Site engines

*Optional custom yt-dlp builds for specific sites.*

Since 1.2.2 no engine ships with the app: standard yt-dlp handles 10 and ABC iView itself
(it picked up the patches those builds carried). You can still drop your own builds into
`bin\engines` and map them to a site in Settings > Tools & engines > Site engines
(the site-to-engine list lives in `engines.json` next to royalripper.py):

| Engine | Used for | |
| --- | --- | --- |
| yt-dlp-iView-beta.exe | ABC iView | an older build that reads iView's API itself |
| yt-dlp-modified.exe | 10 | an older build; signs in with your 10 email + password |

If an engine won't start (blocked or damaged by antivirus, or a "._" file left by a Mac),
Royal Ripper says so in the log and uses the normal yt-dlp for that download instead.
Everything else uses the normal, always-updated yt-dlp. Settings > Tools & engines >
Site engines shows and changes this (pick "standard yt-dlp" to stop using one). You can drop
other builds into `bin\engines` too - only add ones you trust. Engines don't load plugins.

## Plugins tab

Lists every yt-dlp plugin on GitHub. Install, update and remove from there.
The SBS fix (`bin\yt-dlp-plugins\sbsfix2026`) is included.

## Test channels

*Button bottom right, or Tools > Test all channels.*

Checks all 5 channels in one go without downloading anything: whether you're signed in,
finds a current episode, and shows the best quality you'd get (including whether iView/10
have 1080p and whether 7plus gives you the signed-in 720p stream). "Copy results" puts it
on the clipboard to paste to whoever is helping you.

## Problems

- Press "Report a problem" (bottom right). It saves a zip in the Royal Ripper folder with your
  settings, tool versions and recent logs - email, passwords, tokens and your Windows user
  name are removed. Then it offers to open a new [GitHub issue](../../issues) for it: drag the
  zip into the issue, say what happened, and press Create. Or send the zip to whoever is
  helping you.
- "SSL: CERTIFICATE_VERIFY_FAILED": usually antivirus HTTPS scanning or a filtered network.
  Royal Ripper switches to Windows' own certificate checks by itself and retries. If it says
  "expired" or "not yet valid", fix the PC's clock.
- Downloads suddenly failing: Tools > Update yt-dlp now (Royal Ripper uses yt-dlp's nightly
  builds by default, which get site fixes first).
- 10 "Not available from your location": if it won't play in the browser either, an
  Australian connection is the fix - a VPN server, or Tools > Per-site proxies ...
- TVNZ+ "only plays in New Zealand": the download went out from another country.
  Set up the NZ connection - the easiest way is a system-wide VPN connected to a
  New Zealand server (nothing to configure in the app); otherwise Tools >
  'Per-site proxies ...', the NZ connection row, press Test and expect "answers
  from New Zealand". Full walkthrough:
  [The NZ connection, step by step](#the-nz-connection-step-by-step-tvnz).
  ThreeNow never needs it.
- Tools > Diagnose a URL lists what a site offers (qualities, protection, subtitles).

## History

One line per version, newest first; the "New in ..." sections above tell each one's full story.

- **1.4.5** - the final-rename and SBS-retry update: a held finished file waits, clears or copies into place instead of failing with the wrong advice; a cut-short SBS fragment no longer wedges the retry and the download resumes; cached archive/state reads and faster gaps matching; checksum-required restores; and README wording that protected streams use the browser's own key exchange.
- **1.4.4** - two history fixes: Clear history now takes the entries saved in the last moments with it, and a rare save-time race can't show the newest entries twice any more.
- **1.4.3** - the "explain itself" update: roll back to an earlier version (keeping settings from a newer version), a failed save says so once, the 720p cap explained, a 401 says to sign in again, stale site sessions heal once, the subtitles explainer, empty .srt files removed, the blocked-DNS fallback switch, cleaner problem reports, and background saves that don't stall the window.
- **1.4.2** - the reliability sweep: crash-proof saves, one copy per folder, interrupted updates that finish themselves, UTF-8 everywhere, the hang watchdog, plain network errors, drive-change safety, time limits on every background program, a faster start, and per-site proxy swaps that can't leave a request unproxied.
- **1.4.1** - the leaving-soon list with Get them now, plain file naming, Tools > Find missing episodes, queue control (move / pause / resume), start the queue later and sleep or shut down when it's done, option presets, keyboard shortcuts, the remembered layout, offers links you've copied, estimated sizes in the queue, watch list details with per-show options, small fixes (Leaves in Pick episodes, Hibernate wording, polite size lookups, restored-row titles) and the first-time setup wizard.
- **1.4.0** - weather-aware retries that wait out a rough patch, Tools > "Site status ...", requeue an episode you already have and the app compares it against the site's copy ("The site changed this episode"), the audio-description tick, decode-verify, download receipts, the segment-slice crawl for when both downloaders lose to the weather, "Why is it doing this?" on any queue row, the watch list waits for air dates, Tools > "App checkup ...", an opt-in beta update channel, the built-in plugins labelled "Royal Ripper (built in)", and SBS search that finds the show instead of its 24-hour live channel.
- **1.3.2** - pick the sign-in browser (and "Check all sites" honours it), a failed download can retry itself once, steady speed and ETA, licence-server rough patches worded honestly, the sidecar .srt tick, and the CDN's 403 refusal waves ridden out.
- **1.3.1** - TVNZ+ and ThreeNow back (TVNZ+ needs your own NZ connection), protected TVNZ+ at real HD, the downloader steered properly, licence storms ridden out with banked keys, two protected downloads at once, and captions kept on the hosted route.
- **1.2.3** - fixed 7plus and 9Now downloads dying at once (a mis-wired retry call), the call-keyword sweep so that class of slip can't ship again, and settings.json files that carry a BOM load normally.
- **1.2.2** - the two custom yt-dlp engines retired (standard yt-dlp handles 10 and iView by itself), and the zip ships with no exes at all.
- **1.2.1** - show listings that stopped at season 1 list every season, "Season 2 Episode 5" titles get their numbers, the zip ships antivirus-clean, protected downloads get three whole-download spins, and the NZ sites were retired (they came back).
- **1.2.0** - TVNZ+ and ThreeNow arrived first, protected downloads ran on your browser's own Widevine with no extra tools, a whole 10 season could queue opt-in, engines and downloads got pinned and verified, and plugin installs got careful.
- **1.1.8** - a finished download is checked with ffprobe before it's called Done, failures that clear themselves retry once, expired SBS sessions fall back to anonymous downloads, and the first-run ffmpeg halved.
- **1.1.7** - downloads follow the Container setting (MP4 by default), the first-run Python download fixed three ways, the install checks itself, and 32 fragments at once.
- **1.1.5** - 7plus protected streams with zero setup: your browser's own Widevine signs the licence and decrypts, no device file.
- **1.1.4** - the window fits every screen: per-monitor scaling, queue rows that stay whole, DPI awareness on older Windows, and a scaling_debug.txt for reports.
- **1.1.3** - every downloaded tool checksum-verified, updates and builds pinned and hash-checked, credentials cleaned up, reports open your real browser, and show pages that wouldn't list now do.
- **1.1.2** - protected streams download (7plus, 9Now and 10, via a Widevine device file), every subtitle track comes through, and Tools > Per-site proxies ... arrived.
- **1.1.0** - .nfo files off by default, and wget, jq and the unused mkv tools no longer installed. (Numbered 1.0.9 while in the works.)
- **1.0.8** - TasRip became Royal Ripper: the app updates itself from GitHub, problem reports open GitHub issues, three downloads can run at once, the queue is remembered, and the tools keep themselves up to date.
