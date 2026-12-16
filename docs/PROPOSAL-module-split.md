# Module split — CORRECTED, APPROVED plan (v1.4.0 edition)

Owner corrections of 14 Dec 2026, applied before the (re-done) step 1:

1. **VERSION stays a literal line in royalripper.py** (`VERSION = "1.4.0"`):
   released 1.3.2 installs read it from the zip's royalripper.py with a
   `^VERSION = "` regex, and RoyalRipper.bat reads it with findstr. The
   package's paths module defines the same value; `SplitGuards` fails if the
   two ever differ.
2. **The proxy/open-site family moves into `net`, not `sites`**: PROXY_SCHEMES,
   _PROXY_MAP, set_proxies, proxy_for, _OPENERS, open_site, url_host,
   host_matches, SITE_ALIASES, canonical_site - fetch/fetch_text/
   system_download call open_site, so sites and net would import each other.
3. `sys.modules.setdefault("royalripper", sys.modules[__name__])` at the very
   top of royalripper.py, so `from royalripper import ...` inside package
   functions reuses the running module (not a second copy of every lock and
   cache). A test imports royalripper twice and asserts one object.
4. **The package is named `ripper`** (the tests already do
   `import royalripper as rr`; a package called rr would collide).
5. **Patch targets follow the code**: after each move, the tests that rebind
   that function patch `ripper.<module>.NAME` instead of `rr.NAME` (the list
   of changed patches goes in each step's report), and `SplitGuards` fails if
   any test patches a royalripper attribute that no longer exists or only
   exists there as a re-export.
6. **Runtime-reassigned globals get one home + a setter; every reader outside
   the home module reads them module-qualified** (`ripper.paths.USE_NIGHTLY`,
   `ripper.net.USE_SYSTEM_CERTS`, `ripper.paths.SWITCH_TO_NIGHTLY`), never via
   a copied bare name. The full-codebase audit found exactly these three -
   no other module-level variable is reassigned at runtime (the caches -
   _PROXY_MAP, _OPENERS, _doh_cache, _doh_state, _cdm_dlls, _FF_CACHE,
   _LOGIN_CONFIGS, _NZ_PROXY, _NZ_STREAM_HOSTS, _SEG_TLS, BAD_ENGINES -
   mutate in place only).
7. These stay in royalripper.py with the protected block, untouched:
   **nz_prot_pssh, _tvnz_licence_headers, _PYWIDEVINE_PINS, clean_cdm_temp**;
   importers reach them lazily (`from royalripper import ...` inside the
   function). Every such import is listed in the final report.

Nothing about the DRM/protected-stream removal: the protected code stays,
verbatim, in royalripper.py.

## Mechanism

`ripper/*.py` are real files with the code verbatim. `royalripper.py` imports
each module, and at the bottom calls `ripper.share(sys.modules[__name__])`:

- share copies the union of all top-level names into every module and into
  main, so bare cross-module calls keep working verbatim (call-time lookup);
  it refuses duplicate names and skips the three SHARED_GLOBALS;
- every module (main included) gets a propagating module `__setattr__`, so a
  patch through any of them rebinds the name everywhere it exists.

## Modules and contents

| module | contents |
|---|---|
| `ripper/paths.py` | APP_NAME/APP_ID/VERSION(+literal in main), platform flags, paths, DEFAULTS, TEMPLATES, QUALITIES..., load_settings, USE_NIGHTLY+set_use_nightly, ytdlp_url, SWITCH_TO_NIGHTLY | 
| `ripper/logs.py` | scrub/mask_args/_SCRUB, NOISY_WARNINGS/is_noisy_warning, FRIENDLY_ERRORS/friendly_error |
| `ripper/net.py` | PROXY_SCHEMES/_PROXY_MAP/set_proxies/proxy_for/_OPENERS/open_site, url_host/host_matches/SITE_ALIASES/canonical_site, DoH fallback (_DOH_RESOLVERS/_doh_cache/_doh_state/_doh_query/doh_resolve/_install_doh_fallback), USE_SYSTEM_CERTS+setter, CERT_CLOCK_WORDS/is_cert_error/cert_hint, tls_args, system_curl/system_download, fetch_text/fetch |
| `ripper/tools.py` | tool_path/make_executable/open_path/open_url, engines (load/save/engine_for/auto_assign/ensure/DEFAULT_ENGINES/ENGINE_DOWNLOADS/BAD_ENGINES), zip-safe extract, tool installs+updates+checksums, extras, AV/Mac junk, build_exe/venv, kill_tree/popen, stale_exe_note |
| `ripper/sites.py` | RECIPES + repairs, login-config sweep, sign-ins (Firefox/Chromium/saved logins/verdicts), search (7plus/9now/10/SBS/web/channels), audio pages, episode listings |
| `ripper/nz.py` | TVNZ+/ThreeNow (tokens, sign-in, authorize, episodes, air dates, hop, resolve), NZ proxy + connection test. nz_prot_pssh and _tvnz_licence_headers stay in main (correction 7) |
| `ripper/jobs.py` | the pipeline: build_args/aria2_args, manifests/swap helpers, runners (run_capture/run_nm3u8*) + progress/phases, subs, verify/mux, encode, mkvmerge/SubtitleEdit, queue file, scheduled_rate/weather, receipts/fingerprints, live, disk/notify |
| `ripper/library.py` | history/watch, archive, NFO/thumbnails, show/season folder naming, expiry_of |
| `ripper/plugins.py` | gh_json, catalog, install/extract/update, installed_plugins, BUNDLED_PLUGIN_SOURCE (re-homed here from paths when this module lands) |
| `ripper/update.py` | app update + beta channel, checkup, self-check, migration, problem report, diagnose, export/import, headless_update |
| `ripper/gui/` | App by mixin: window, queue (_run_recipe inside), dialogs, search, pick, plugins, library tabs, updates |
| `royalripper.py` | loader + the protected-stream block verbatim (incl. _PYWIDEVINE_PINS, clean_cdm_temp, nz_prot_pssh, _tvnz_licence_headers) + main() |

## Import graph (designed edges; the shared namespace carries the bare calls)

```
royalripper.py = loader + protected block + main
paths  <- stdlib only
logs   <- paths
net    <- paths, logs
tools  <- paths, logs, net
sites  <- paths, logs, net, tools
nz     <- paths, net, sites        (+ lazy from royalripper: protected names)
jobs   <- paths, logs, net, tools, sites, nz
library<- paths, net, tools, sites
plugins<- paths, net, tools
update <- paths, logs, net, tools, sites, nz, jobs, library, plugins
gui/*  <- everything               (+ lazy from royalripper: protected names)
```

## Order of work

1. paths · 2. logs · 3. net (with the proxy family) · 4. tools · 5. sites ·
6. nz · 7. jobs · 8. library · 9. plugins · 10. update · 11. gui/* ·
12. `_run_recipe` prepare/run/verify/finish split (before/after fixture test),
test-file split (count printed before/after), SHIPPED_FILES +
`ripper/MANIFEST.txt` + startup stale-module deletion, PyInstaller `--build`
check, zip rehearsal. Branch `split`; one module per commit, full gates
between each; the owner merges.
