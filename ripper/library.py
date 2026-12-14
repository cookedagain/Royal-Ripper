"""Royal Ripper's library: the download history. The rest of the history /
watch-list family arrives with the library step; the reader moves first
because ripper.nz needs it and ripper modules must only lazy-import
protected names from royalripper."""
import json
import os

from ripper.paths import HISTORY_FILE


_HIST_CACHE: dict = {"key": None, "out": []}  # (file, mtime) -> parsed lines; the history
                                             # is re-read too often for a full parse each call


def load_history():
    try:
        key = (HISTORY_FILE, os.path.getmtime(HISTORY_FILE))
    except OSError:
        key = (HISTORY_FILE, None)
    if _HIST_CACHE["key"] == key:
        return list(_HIST_CACHE["out"])
    out = []
    try:
        with open(HISTORY_FILE, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                    if isinstance(e, dict):
                        out.append(e)
                except ValueError:
                    pass
    except OSError:
        pass
    _HIST_CACHE["key"] = key
    _HIST_CACHE["out"] = out
    return list(out)
