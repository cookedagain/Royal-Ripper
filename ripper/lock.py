"""One Royal Ripper per folder (1.4.2 sweep, Phase 2).

The app runs from USB sticks, and two copies pointed at the same folder would
race each other's queue.json and history.jsonl writes. The lock is an OS
byte-range lock on a .running file in the app folder: the second start sees
the range is taken and refuses, and the OS hands the lock back the moment the
holding process dies - a crash or a power cut leaves nothing to clean up and
nothing to misjudge. (A pid-only file would misfire here: Windows recycles
pids within seconds, so a dead copy's pid can belong to an unrelated live
process and every later start would be refused.) The file just carries the
holder's pid for diagnostics; a non-GUI exit may leave it behind and the next
start reuses it. A byte-range lock - not a delete-on-exit flag - so it also
works from network shares.
"""
import os

from ripper.paths import BASE_DIR, IS_WIN

if IS_WIN:
    import msvcrt
else:
    import fcntl

LOCK_NAME = ".running"
_HELD = {"fd": None, "path": None}


def lock_path(base=None):
    return os.path.join(base or BASE_DIR, LOCK_NAME)


def acquire(base=None):
    """True when this copy now holds the lock; False when another live copy does."""
    path = lock_path(base)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    except OSError:
        return True  # can't lock (read-only stick?): run as before
    try:
        os.lseek(fd, 0, 0)
        if IS_WIN:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            os.close(fd)
        except OSError:
            pass
        return False  # a live copy holds the range
    try:  # diagnostics only: the lock itself is the byte range, not this text
        os.ftruncate(fd, 0)
        os.write(fd, ("%d\n" % os.getpid()).encode("ascii"))
    except OSError:
        pass
    _HELD["fd"] = fd
    _HELD["path"] = path
    return True


def release(base=None):
    """Drop the lock. Only the copy that took it releases it; a hard-killed
    copy leaves nothing - the OS drops its range when the process dies."""
    fd = _HELD.pop("fd", None)
    path = _HELD.pop("path", None)
    if fd is None:
        return
    try:
        os.lseek(fd, 0, 0)
        if IS_WIN:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass
    if path:
        try:
            os.remove(path)
        except OSError:
            pass
