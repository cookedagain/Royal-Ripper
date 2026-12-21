# Royal Ripper — Claude Code project context

Read `AGENTS.md` in this directory first: project map, which tree copy is live, quality gates, conventions.

Quick reference:
- Layout: `royalripper.py` holds the app entry, the protected (Widevine) block and shared helpers; the `ripper/` package carries the modules (`paths`, `jobs`, `library`, `sites`, `net`, `tools`, `logs`, `saver`, `checkup`, `plugins`, `update`) and the tkinter mixins under `ripper/gui/` that together form `App`. Tests are split by theme under `tests/suite_*.py`.
- Tests: `python -m unittest tests.test_royalripper` (~981 tests, ~4.5 min; pytest is not installed). The wall-clock budgets in `tests.suite_perf` run alone on an idle machine.
- Lint with the system python: `C:/Python314/python.exe -m pyflakes royalripper.py tests/test_royalripper.py tests/suite_*.py` (the venv python has no pip).
- Gates on BOTH Python 3.14 (`C:/Python314/python.exe`) and Python 3.12.10 (`C:/Python312/python.exe`): the full suite, kwarg sweep (`python logs/rel120/_kwarg_sweep.py royalripper.py`, expect 66 module functions), and GUI smoke (`python docs/_gui_smoke121.py`, verdict `== all good`).
- The live git working copy (the folder holding `.git`) may carry uncommitted work-in-progress; check `git status` first. Review/fix there, not in the snapshot copies, which lag by whole releases.
- Live user state (`settings.json`, `tvnz-*.json`, `logins.dat`, `history.jsonl`) is out of bounds: never move, overwrite or archive it.
- Record substantive work by appending a dated section to `docs/NOTES-tvnz-threenow.md`.
