"""Royal Ripper's tkinter GUI. The App class is assembled from the mixins in
this package; every mixin area lives in its own module and the methods keep
their original bodies (imports only)."""
import os
import sys

from ripper.jobs import kill_tree, save_queue
import ripper.saver

from ripper.gui.window import WindowMixin
from ripper.gui.queue import QueueMixin
from ripper.gui.dialogs import DialogsMixin
from ripper.gui.search import SearchMixin
from ripper.gui.pick import PickMixin
from ripper.gui.gaps import GapsMixin
from ripper.gui.plugins import PluginsMixin
from ripper.gui.library import LibraryMixin
from ripper.gui.updates import UpdatesMixin


class App(WindowMixin, QueueMixin, DialogsMixin, SearchMixin, PickMixin, GapsMixin,
          PluginsMixin, LibraryMixin, UpdatesMixin):
    pass


def hard_exit():
    """End the process the blunt way. A close in the middle of the browser-CDM
    route leaves the browser's Widevine threads running, and letting Python wind
    down normally over them can wedge the exit - the window is gone but the
    process hangs around, keeps the work files locked, and the next run's queue
    freezes on those locks. So don't wind down: flush what's pending, release the
    one-copy-per-folder lock, and end the process outright."""
    try:
        from ripper.lock import release  # the per-folder lock dies with the process
        release()
    except Exception:
        pass
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(0)


def close_app(app):
    """Everything the window's close does, with the queue saved FIRST and every
    step guarded on its own: a close that raised halfway used to skip the queue
    save and the destroy, leaving a dead window on screen; and the hard exit at
    the end (see hard_exit) is what keeps a mid-CDM close from wedging the
    process. The queue is saved before anything is killed, so even a kill that
    never returns leaves the queue intact - a Working item saves as Queued
    (save_queue does that mapping), ready for the next run. The background
    savers drain and stop before the final saves, so a stale in-flight write
    (an older layout snapshot) can't land after them."""
    try:
        ripper.saver.close_all()
    except Exception:
        pass
    try:
        app.save_settings()
    except Exception:
        pass
    try:
        save_queue(list(app.items.values()))
    except Exception:
        pass
    try:
        app.stop_flag = True
    except Exception:
        pass
    try:
        app._kill_all()
    except Exception:
        pass
    for p in list(getattr(app, "live_procs", {}).values()):
        try:
            kill_tree(p)
        except Exception:
            pass
    try:
        app.root.destroy()
    except Exception:
        pass
    import royalripper  # call through the front module so a patched rr.hard_exit lands
    royalripper.hard_exit()
