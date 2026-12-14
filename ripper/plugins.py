"""Royal Ripper's plugin support: talking to GitHub's API for the plugin
catalogue and the installer's commit pinning. The catalogue GUI and the
installer still live in royalripper.py until the plugins step."""
import json
import os

from ripper.paths import ENGINE_DIR, PLUGIN_DIR

from ripper.net import fetch_text


def gh_json(url):
    return json.loads(fetch_text(url, {"Accept": "application/vnd.github+json"}))


def plugin_args(exe):
    """Load Royal Ripper's plugins (like the SBS fix) whichever yt-dlp is running - it otherwise
    only finds them if it sits in the bin folder. Custom site engines are left as they are."""
    if os.path.isdir(PLUGIN_DIR) and not os.path.abspath(exe).startswith(os.path.abspath(ENGINE_DIR)):
        return ["--plugin-dirs", PLUGIN_DIR]
    return []
