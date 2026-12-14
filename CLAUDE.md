# Royal Ripper — Claude Code project context

Read `AGENTS.md` in this directory first: project map, which tree copy is live, quality gates, conventions.

Quick reference:
- The app is the single file `royalripper.py`. Tests: `python -m unittest tests.test_royalripper` (~200+ tests, ~11 s; pytest is not installed).
- Lint with the system python: `C:/Python314/python.exe -m pyflakes royalripper.py tests/test_royalripper.py` (the venv python has no pip).
- This (`Z:\Royal-Ripper`) is the live git working copy — it may carry uncommitted work-in-progress; check `git status` first. Review/fix HERE, not in the snapshot copies (`Z:\scratch rip`, `D:\Hermes Ripper`), which lag by whole releases.
- Live user state (`settings.json`, `tvnz-*.json`, `logins.dat`, `history.jsonl`) is out of bounds: never move, overwrite or archive it.
- Record substantive work by appending a dated section to `docs/NOTES-tvnz-threenow.md`.
