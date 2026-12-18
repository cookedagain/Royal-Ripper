# Architecture — how the code is laid out (since the module split, v1.4.0)

Royal Ripper used to be one file. Since the split it is a loader (`royalripper.py`)
plus a package (`ripper/`), but the loader still boots the same way and the zip still
looks the same to a released install. This page describes what stands now.

## The loader: royalripper.py

`royalripper.py` is small on purpose. It carries four things and nothing else:

1. **The front-door import.** At the very top,
   `sys.modules.setdefault("royalripper", sys.modules[__name__])`, so any module that
   does `from royalripper import ...` reuses the *running* module instead of loading
   the file a second time (a second copy would mean second locks and caches).
2. **The literal `VERSION = "1.4.2"` line.** Released 1.3.2 installs read it from the
   zip's `royalripper.py` with a `^VERSION = "` regex, and `RoyalRipper.bat` findstr's
   it. `ripper/paths.py` carries the same value; a test (`SplitGuards`) fails if the
   two ever drift apart.
3. **The protected-stream block, verbatim.** The Widevine route's code — the R1 names
   `nz_prot_pssh`, `_tvnz_licence_headers`, `tvnz_authorize`, `tvnz_resolve`,
   `threenow_resolve`, `nz_resolve`, `_PYWIDEVINE_PINS`, `clean_cdm_temp` — stays in
   the main file untouched, byte-identical to the pre-split text
   (`SplitGuards.test_r1_names_live_in_royalripper_with_pre_split_text` checks each
   name's source against `git show fc58dfd:royalripper.py`). Importers reach these
   names lazily, inside the function that needs them.
4. **`main()`** — startup, folder guard, and the GUI boot.

Between (2) and (3) the loader imports every ripper module explicitly
(`from ripper.net import open_site, ...`) so pyflakes checks every name it uses; there
is no shared namespace and no magic re-export.

## The package: ripper/

One module per job, in import order (this is also `ripper.MODULES`, which the loader
appends to as it imports):

| module | contents |
|---|---|
| `ripper/paths.py` | APP_NAME/APP_ID/VERSION, platform flags, paths, DEFAULTS, TEMPLATES, QUALITIES..., load_settings, USE_NIGHTLY + `set_use_nightly`, ytdlp_url, SWITCH_TO_NIGHTLY |
| `ripper/lock.py` | one copy per folder: the OS byte-range lock on `.running` (acquire/release/lock_path); the second start is refused with a plain message |
| `ripper/logs.py` | scrub/mask_args (account details out of the log), NOISY_WARNINGS/is_noisy_warning, FRIENDLY_ERRORS/friendly_error, install_thread_hooks (a crash in any thread reaches the log) |
| `ripper/net.py` | PROXY_SCHEMES/_PROXY_MAP/set_proxies/proxy_for/_OPENERS/open_site, url_host/host_matches/SITE_ALIASES/canonical_site, DoH fallback, USE_SYSTEM_CERTS + setter, cert-error helpers, tls_args, system_curl/system_download, fetch_text/fetch |
| `ripper/tools.py` | tool_path/make_executable/open_path/open_url, engines (load/save/engine_for/ensure/ENGINE_DOWNLOADS/BAD_ENGINES), zip-safe extract, tool installs/updates/checksums, extras, AV/Mac junk, build_exe/venv, kill_tree/popen, stale_exe_note |
| `ripper/sites.py` | RECIPES + repairs, login-config sweep, sign-ins (Firefox/Chromium/saved logins/verdicts), search (7plus/9now/10/SBS/web/channels), audio pages, episode listings |
| `ripper/nz.py` | TVNZ+/ThreeNow (tokens, sign-in, authorize, episodes, air dates, hop, resolve), NZ proxy + connection test |
| `ripper/jobs.py` | the download pipeline: build_args/aria2_args, manifests/swap helpers, runners + progress/phases, subs, verify/mux, encode, mkvmerge/SubtitleEdit, queue file, scheduled_rate/weather, receipts/fingerprints, live, disk/notify |
| `ripper/saver.py` | debounced background state saves: the Saver worker takes a ready snapshot so the Tk thread never waits on the disk; submits inside a pacing window coalesce into one write (SAVE_INTERVAL), close_all drains |
| `ripper/library.py` | history/watch, archive, NFO/thumbnails, show/season folder naming, expiry_of |
| `ripper/plugins.py` | gh_json, catalog, install/extract/update, installed_plugins, BUNDLED_PLUGIN_SOURCE |
| `ripper/update.py` | app update + beta channel, checkup, self-check, migration, problem report, diagnose, export/import, headless_update, SHIPPED_FILES |
| `ripper/checkup.py` | the scheduled check-up pass |
| `ripper/gui/` | the App class by mixin: window, queue (`_run_recipe` inside), dialogs, search, pick, gaps (missing-episode finder), plugins, library tabs, updates |

`ripper/MANIFEST.txt` lists every shipped `ripper/*.py` (+ itself). On first start the
app **deletes any ripper module the MANIFEST doesn't list** — that is how a release
retires modules an old install still carries (a leftover module would otherwise shadow
the new code or crash the import). `SplitGuards.test_the_manifest_lists_every_ripper_module`
fails if the MANIFEST drifts from the tree, so a forgotten line can't delete real code.

## Import graph and the lazy upward imports

Designed edges (all import-time, one direction):

```
royalripper.py = loader + protected block + main
paths  <- stdlib only
logs   <- paths
net    <- paths, logs
tools  <- paths, logs, net
sites  <- paths, logs, net, tools
nz     <- paths, net, sites
jobs   <- paths, logs, net, tools, sites, nz
library<- paths, net, tools, sites
plugins<- paths, net, tools
update <- paths, logs, net, tools, sites, nz, jobs, library, plugins
gui/*  <- everything
```

Six edges point *upward* (a lower module needs something from a higher one). Making
them import-time would create a cycle, so each is a lazy import **inside the function
that needs it** — one line each, and a `SplitGuards` test walks the tree with `ast`
and fails if any function-level `from ripper.X import N` doesn't resolve (found live
in the rehearsal: `install_extras` still imported `stamp_age` from `ripper.paths`
after step 14 moved it to `ripper.library`, and the import only fired in a background
thread on a real machine):

- `net -> nz` (`ripper/net.py`, in `proxy_for`): the NZ connection — one proxy for the
  whole TVNZ+ chain — wins over the proxy table, but `nz` imports `net` at import time,
  so `net` can't import `nz` back at module level.
- `tools -> sites` (`ripper/tools.py`, in `open_path`'s browser launch and
  `clean_mac_junk`): the first opens the site's chosen browser (`firefox_exe`), the
  second needs `WORK_DIR`; `sites` imports `tools` (tool_path/popen) at import time.
- `tools -> plugins` (`ripper/tools.py`, in `_gh_asset_ref` and `_github_asset`): both
  ask GitHub which release asset to fetch; `plugins` imports `tools`
  (sha256_of/zip_member_parts) at import time for the installer's checksum work.
- `tools -> library` (`ripper/tools.py`, in `install_extras`): the extras retry stamp
  uses `stamp_age`/`write_stamp`; `library` imports `tools` at import time.
- `sites -> nz` (`ripper/sites.py`, in the shared sign-in checker): TVNZ+'s sign-in is
  tokens harvested from the browsers, so the verdict falls back to the harvest; `nz`
  imports `sites` (BROWSER_UA/_api_json) at import time.
- `nz -> library` (`ripper/nz.py`, in the episode resolvers): picking the next episode
  reads `load_history`/`_url_keys` so history is never doubled; `library` imports `nz`
  (TVNZ_SHOW/THREENOW_SHOW, episode listings) at import time.

One downward lazy import by design (R1): `tools -> royalripper` in `build_exe`
(`_PYWIDEVINE_PINS` lives in the main file with the protected route). The GUI imports
its protected-route names from `royalripper` the same way.

## Runtime-reassigned globals: one home + a setter

Exactly three module-level variables are reassigned at runtime, each with one home
module and a setter; every reader outside the home reads it module-qualified, never
as a copied bare name:

- `ripper.paths.USE_NIGHTLY` (`paths.set_use_nightly`)
- `ripper.net.USE_SYSTEM_CERTS` (`net.set_use_system_certs`)
- `ripper.paths.SWITCH_TO_NIGHTLY`

Everything else that looks global (the caches — `_PROXY_MAP`, `_OPENERS`, `_doh_cache`,
`_cdm_dlls`, `_FF_CACHE`, `_LOGIN_CONFIGS`, `_NZ_PROXY`, `BAD_ENGINES`, ...) mutates in
place only. `SplitGuards` fails a test that patches a name through the wrong home.

## Tests

`tests/test_royalripper.py` is the loader; the suites are `tests/suite_*.py` (gui, queue,
net, logins, tools, sites, updates, release, gaps, presets, protected, ...), discovered through its `load_tests`.
`tests/suite_perf.py` is NOT part of that load: it is the perf gate, run alone on an idle
machine (`python -m unittest tests.suite_perf`) - the wall-clock budgets (the 100k-history
startup load, the 200 ms UI-watchdog scale scenarios) measure the app, not the machine, so
a loaded machine starves them by design; the main suite instead stays green under load.
`tests/_common.py` sets the path, loads `royalripper.py` as a module named `royalripper`
(the same trick the loader's `sys.modules.setdefault` protects), and exports the names
the suites use. The ffmpeg-dependent tests need `RR_TEST_BIN` pointed at a folder with
ffmpeg/ffprobe (read-only to the suite); without it they skip with instructions.

## The zip and the release

`tools/make_release.py` builds the release zip from an explicit ship list (core files +
every ripper module per MANIFEST + the bundled plugins) and writes `SHA256SUMS.txt`;
the app's own updater verifies the zip against that file before installing. The steps
from merge to publish live in [RELEASING.md](RELEASING.md).
