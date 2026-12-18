"""Shared fixtures, helpers and imports for the split test modules.

Every tests/suite_*.py module starts with "from tests._common import *";
this file holds the old tests/test_royalripper.py header (imports, BASE,
_rr_src) plus the module-level helpers that used to sit between the test
classes (playback_object, the MPD builders, page fixtures)."""
"""Unit tests for the pure helpers in royalripper.py - no network, no window, stdlib only.

Run from the repo root:   python tests\\test_royalripper.py
or:                       python -m unittest discover -s tests -p "test_*.py"
"""
import builtins
import contextlib
import hashlib
import http.client
import io
import json
import glob
import os
import platform
import re
import shutil
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
import zipfile
from types import SimpleNamespace

# ---- test isolation by environment (not patching): before any ripper/royalripper
# import, point _base_dir() at a throwaway folder so every derived path (settings,
# archive, plugins, logs ...) lives in temp for the whole process. _holders() stays
# for tests that need a different path mid-test; the folder guard is the backstop.
_TEST_BASE = tempfile.TemporaryDirectory(prefix="rr-test-base-")
os.environ["RR_BASE_DIR"] = _TEST_BASE.name

import royalripper as rr  # noqa: E402
import ripper  # noqa: E402  (patch targets: ripper.<module>.NAME, see SplitGuards)
import ripper.paths  # noqa: E402
__all__ = [
    'BASE',
    'KID',
    'LICENCE',
    'MANIFEST',
    'MPD',
    'MPD_URL',
    'SEASON_PAGE',
    'SHOW_PAGE',
    'SimpleNamespace',
    'UiWatch',
    '_mk_init',
    '_mk_seg',
    '_mk_sub_init',
    '_mkbox',
    '_mkfull',
    '_holders',
    '_patch_owners',
    '_rr_src',
    'builtins',
    'contextlib',
    'glob',
    'hashlib',
    'http',
    'io',
    'json',
    'mock',
    'os',
    'platform',
    'playback_object',
    're',
    'ripper',
    'rr',
    'shutil',
    'ssl',
    'struct',
    'subprocess',
    'sys',
    'tempfile',
    'time',
    'unittest',
    'urllib',
    'zipfile',
    'FOLDER_SNAPSHOT',
    'folder_snapshot',
    'WRITE_TRACK',
]

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def folder_snapshot():
    """The working folder (app folder) as relpath -> (size, mtime_ns), skipping
    .git, __pycache__, tests/ and .pyc - everything the suite may legitimately
    touch. Used to prove no test wrote into the real app folder."""
    snap = {}
    for dirpath, dirnames, filenames in os.walk(BASE):
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", "tests")]
        for fn in filenames:
            if fn.endswith(".pyc"):
                continue
            p = os.path.join(dirpath, fn)
            try:
                st = os.stat(p)
            except OSError:
                continue
            snap[os.path.relpath(p, BASE)] = (st.st_size, st.st_mtime_ns)
    return snap


FOLDER_SNAPSHOT = folder_snapshot()  # taken before any test runs

# ---- write attribution for ZzWorkingFolderUntouchedTests --------------------------
# The old guard compared two folder snapshots (suite start vs suite end), so ANY file
# written inside the working folder mid-run - by an editor saving a doc, the user
# running the app, anything - was reported as "the suite touched the working folder"
# (found live 2026-12-15: docs written while a suite run was in flight failed it).
# A snapshot diff cannot tell WHO wrote; this tracker can: it wraps the writing
# functions (builtins.open, the os file ops) and records what THIS process writes
# inside the working folder but outside tests/. The guard fails only on that record.
WRITE_TRACK = []  # relpaths written by the suite process, in first-write order


def _install_write_tracker():
    def _rel(p):
        try:
            rp = os.path.relpath(os.fspath(p), BASE)
        except (TypeError, ValueError, OSError):
            return None
        rp = rp.replace(os.sep, "/")
        if not rp or rp.startswith("..") or rp == "tests" or rp.startswith("tests/"):
            return None
        return rp

    def _record(p):
        try:
            rp = _rel(p)
            if rp and not rp.endswith(".pyc") and "__pycache__/" not in rp \
                    and rp != "__pycache__":
                if rp not in WRITE_TRACK:
                    WRITE_TRACK.append(rp)
        except Exception:
            pass  # the tracker must never break a passing write

    _open = builtins.open

    def tracked_open(file, mode="r", *a, **k):
        if any(c in (mode or "r") for c in "wax+"):
            _record(file)
        return _open(file, mode, *a, **k)

    builtins.open = tracked_open

    for name, args in (("remove", (0,)), ("unlink", (0,)), ("rename", (0, 1)),
                       ("replace", (0, 1)), ("mkdir", (0,)), ("makedirs", (0,)),
                       ("rmdir", (0,)), ("utime", (0,)), ("chmod", (0,)),
                       ("truncate", (0,))):
        real = getattr(os, name, None)
        if real is None:
            continue

        def tracked(*a, _real=real, _args=args, **k):
            for i in _args:
                if i < len(a):
                    _record(a[i])
            return _real(*a, **k)

        setattr(os, name, tracked)


_install_write_tracker()


def _block_real_network():
    """Any un-mocked network call fails instantly instead of hanging: connects to
    anything but loopback raise. (A test that truly needs the outside world can
    set RR_TEST_ALLOW_NET=1 before importing tests._common.)"""
    import os as _os
    if _os.environ.get("RR_TEST_ALLOW_NET"):
        return
    import socket as _socket
    if getattr(_socket.socket, "_rr_no_net", False):
        return
    _real_connect = _socket.socket.connect

    def _guarded_connect(self, address):
        host = address[0] if isinstance(address, tuple) else ""
        if host in ("127.0.0.1", "::1", "localhost") or (
                isinstance(host, str) and host.startswith("127.")):
            return _real_connect(self, address)
        raise RuntimeError("real network blocked in tests (connect to %r) - "
                           "mock open_site/fetch instead" % (address,))

    _guarded_connect._rr_no_net = True
    _socket.socket._rr_no_net = True
    _socket.socket.connect = _guarded_connect


_block_real_network()


def _holders(name):
    """Every loaded module (royalripper + ripper*) carrying `name` as an attribute -
    the split imports helpers by value, so a bare name may be read from several."""
    import sys as _s
    objs = []
    for modname, m in list(_s.modules.items()):
        if modname in ("royalripper", "ripper") or modname.startswith("ripper."):
            if hasattr(m, name):
                objs.append(m)
    return objs


def _patch_owners(name):
    """Resolve a patch target to (obj, attr) pairs: a dotted name resolves to its
    owner module; a bare name resolves to every module carrying it."""
    parts = name.split(".")
    if len(parts) > 1 and parts[0] in ("ripper", "rr"):
        parts = parts[1:]
    if len(parts) > 1:
        obj = rr if name.startswith("rr.") else ripper
        for p in parts[:-1]:
            obj = getattr(obj, p)
        return [(obj, parts[-1])]
    return [(o, parts[0]) for o in _holders(parts[0])]


def _rr_src():
    """royalripper.py's source with the gui package's sources appended (in loader
    order): the App class lives in ripper/gui/*.py since the split, so wiring
    tests that scan the app's source must see the mixin modules too."""
    parts = []
    with open(os.path.join(BASE, "royalripper.py"), encoding="utf-8") as f:
        parts.append(f.read())
    for name in ("window", "queue", "dialogs", "search", "pick", "plugins",
                 "library", "updates", "__init__"):
        p = os.path.join(BASE, "ripper", "gui", name + ".py")
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                parts.append(f.read())
    return "\n".join(parts)
sys.path.insert(0, BASE)
MANIFEST = "https://manifest.prod.boltdns.net/manifest/vos/v1/abc/manifest.mpd"
LICENCE = "https://manifest.prod.boltdns.net/license/v1/cenc/widevine/abc"
def playback_object(src=MANIFEST, licence=LICENCE, widevine=True):
    systems = {"com.widevine.alpha": {"license_url": licence}} if widevine else {}
    return {"src": src, "key_systems": systems}
def _mkbox(typ, payload):
    return struct.pack(">I", 8 + len(payload)) + typ + payload
def _mkfull(typ, flags, version, payload):
    return _mkbox(typ, bytes([version]) + flags.to_bytes(3, "big") + payload)
KID = bytes(range(16))
def _mk_init(track_id=1, iv_size=8):
    """A minimal encrypted init segment: one encv (avc1) and one enca (mp4a) track."""
    def entry(fourcc, fresh):
        tenc = _mkfull(b"tenc", 0, 1, bytes([1, iv_size]) + KID)
        sinf = _mkbox(b"sinf", _mkbox(b"schi", tenc))
        return _mkbox(fourcc, b"\x00" * 6 + b"\x00\x01" + _mkbox(b"frma", fresh) + sinf)

    def trak(tid, fourcc, fresh):
        tkhd = _mkfull(b"tkhd", 3, 0, b"\x00" * 8 + struct.pack(">I", tid) + b"\x00" * 60)
        stsd = _mkfull(b"stsd", 0, 0, struct.pack(">I", 1) + entry(fourcc, fresh))
        return _mkbox(b"trak", tkhd + _mkbox(b"mdia", _mkbox(b"minf", _mkbox(b"stbl", stsd))))

    return _mkbox(b"moov", trak(track_id, b"encv", b"avc1") + trak(track_id + 1, b"enca", b"mp4a"))
def _mk_seg(track_id, samples, shorten_mdat=0):
    """A minimal media segment: moof(traf(tfhd+trun+senc)) + mdat.

    samples: [(iv8, subs_or_None, payload)] where subs are (clear, protected) pairs.
    |shorten_mdat| trims the mdat payload to break the sizes-sum check on purpose.
    """
    sizes = [len(p) for _iv, _subs, p in samples]
    payload = b"".join(p for _iv, _subs, p in samples)[:sum(sizes) - shorten_mdat]
    tfhd = _mkfull(b"tfhd", 0, 0, struct.pack(">I", track_id))
    trun = _mkfull(b"trun", 0x201, 0, struct.pack(">I", len(samples))
                   + struct.pack(">i", 0) + b"".join(struct.pack(">I", s) for s in sizes))
    senc = _mkfull(b"senc", 2, 0, struct.pack(">I", len(samples)) + b"".join(
        iv + (struct.pack(">H", len(subs))
              + b"".join(struct.pack(">HI", c, p) for c, p in subs) if subs is not None
              else struct.pack(">H", 0))
        for iv, subs, _p in samples))
    traf = _mkbox(b"traf", tfhd + trun + senc)
    moof = _mkbox(b"moof", traf)
    # trun's data_offset points from the moof start to the mdat payload
    doff = len(moof) + 8
    trun = _mkfull(b"trun", 0x201, 0, struct.pack(">I", len(samples)) + struct.pack(">i", doff)
                   + b"".join(struct.pack(">I", s) for s in sizes))
    traf = _mkbox(b"traf", tfhd + trun + senc)
    moof = _mkbox(b"moof", traf)
    return moof + _mkbox(b"mdat", payload)
MPD_URL = "https://manifest.prod.boltdns.net/manifest/vos/v1/abc/manifest.mpd?fastly_token=tok123"
MPD = """<?xml version="1.0" encoding="utf-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" mediaPresentationDuration="PT1M">
 <Period>
  <BaseURL>https://cdn.example.com/media/v1/dash/live/cenc/1/2/</BaseURL>
  <AdaptationSet mimeType="video/mp4">
   <SegmentTemplate timescale="25" duration="50" startNumber="0"
    initialization="$RepresentationID$/init.m4f" media="$RepresentationID$/1x/segment$Number$.m4f"/>
   <Representation id="v720" height="720" bandwidth="2000000"/>
   <Representation id="v1080" height="1080" bandwidth="4000000"/>
  </AdaptationSet>
  <AdaptationSet mimeType="audio/mp4">
   <SegmentTemplate timescale="48000" duration="96000" startNumber="1"
    initialization="$RepresentationID$/init.m4f" media="$RepresentationID$/1x/segment$Number$.m4f"/>
   <Representation id="a128" bandwidth="128000"/>
  </AdaptationSet>
 </Period>
</MPD>
"""
def _mk_sub_init(timescale=600):
    """A minimal wvtt init segment: moov > trak > mdia > mdhd carrying the timescale."""
    mdhd = _mkfull(b"mdhd", 0, 0, b"\x00" * 8 + struct.pack(">I", timescale)
                   + struct.pack(">I", 0) + b"\x00\x00" + b"\x00\x00")
    return _mkbox(b"moov", _mkbox(b"trak", _mkbox(b"mdia", mdhd)))
SEASON_PAGE = (
    r'{\"heroCtas\":[{\"title\":\"Watch Latest\",\"link\":\"/big-brother/sh251001ntbfa/video/tpv261207hralg\",'
    r'\"type\":\"Internal\"}],\"tabs\":[{\"key\":\"episodes\",\"label\":\"Episodes\"}],'
    r'\"items\":[{\"urlCode\":\"tpv261207hralg\",\"title\":\"Ep.37\",\"subTitle\":\"Sun 07 Dec\"},'
    r'{\"urlCode\":\"tpv261202mopye\",\"title\":\"Ep.33\",\"subTitle\":\"Wed 02 Dec\"}]}'
)
class UiWatch:
    """The UI-thread watchdog for tests (plan 1.4.2 phase 7): fail when the Tk
    main thread goes longer than `limit` seconds (default 0.2) without
    processing events. A heartbeat `after` callback keeps re-arming itself on
    the Tk thread; run()/pump() bracket each operation and the heartbeat
    records any gap between two of its own beats that outlasts the limit -
    exactly a stretch in which the window couldn't answer an event (a slow
    callback, a blocking call inside one). __exit__ raises an AssertionError
    naming the slow operations, so a test fails on the stall itself instead of
    some later symptom. Used as a context manager:

        with UiWatch(root) as ui:
            ui.run(app.add_urls, "add 300 links")
    """

    def __init__(self, root, limit=0.2):
        self.root = root
        self.limit = limit
        self.stalls = []          # (label, seconds) - one per stalled stretch
        self._beat_last = 0.0
        self._label = "ui"
        self._watching = False
        self._alive = True

    def _beat(self):
        """The heartbeat: runs on the Tk thread, whenever the window answers
        events. The gap between two beats is what the watchdog judges."""
        if not self._alive:
            return
        now = time.monotonic()
        if self._watching and now - self._beat_last > self.limit:
            self.stalls.append((self._label, now - self._beat_last))
        self._beat_last = now
        try:
            self._after_id = self.root.after(5, self._beat)
        except Exception:
            self._alive = False   # the window died mid-watch

    def __enter__(self):
        self._alive = True
        self._after_id = None
        self._beat()
        return self

    def __exit__(self, et, ev, tb):
        self._alive = False
        self._watching = False
        aid, self._after_id = getattr(self, "_after_id", None), None
        if aid is not None:           # stop the heartbeat before the window dies:
            try:                      # a pending beat would print a Tcl error
                self.root.after_cancel(aid)
            except Exception:
                pass
        if et is None and self.stalls:
            worst = max(g for _l, g in self.stalls)
            shown = "; ".join("%s %.0f ms" % (l, g * 1000) for l, g in self.stalls[:4])
            raise AssertionError("the UI thread stalled past %.0f ms (%.0f ms worst): %s%s"
                                 % (self.limit * 1000, worst * 1000, shown,
                                    " ..." if len(self.stalls) > 4 else ""))

    def _bracket(self, label, work, settle):
        self._label = label
        self._watching = True
        self._beat_last = time.monotonic()
        work()
        end = time.monotonic() + settle
        while time.monotonic() < end:
            self.root.update()    # the first heartbeat here closes (and judges) the gap
        self._watching = False

    def run(self, fn, label=None, settle=0.03):
        """One UI operation on the Tk thread. fn must not pump the window itself
        (no update()/mainloop() inside) or its stall is measured short."""
        self._bracket(label or (getattr(fn, "__name__", "") or "step"), fn, settle)

    def pump(self, seconds, label="pump"):
        """A stretch of pumping the window (queued messages, afters) - watched
        the same way, so one slow callback inside the pump is caught too."""
        self._bracket(label, lambda: None, settle=seconds)


SHOW_PAGE = (
    r'{\"tabSeasons\":{\"episodes\":{\"seasonOptions\":[{\"slug\":\"season-2026\",\"label\":\"Season 2026\",'
    r'\"episodeCount\":37,\"urlCode\":\"ss261006jfxzk\"},{\"slug\":\"season-2025\",\"label\":\"Season 2025\",'
    r'\"episodeCount\":26,\"urlCode\":\"ss250715xqqqa\"}]}}}'
)
if __name__ == "__main__":
    unittest.main(verbosity=2)
