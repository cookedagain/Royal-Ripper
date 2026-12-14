"""Royal Ripper's plugin support: talking to GitHub's API for the plugin
catalogue and the installer's commit pinning. The catalogue GUI and the
installer still live in royalripper.py until the plugins step."""
import json

from ripper.net import fetch_text


def gh_json(url):
    return json.loads(fetch_text(url, {"Accept": "application/vnd.github+json"}))
