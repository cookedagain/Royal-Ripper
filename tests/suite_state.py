"""Data-safety tests (1.4.2 sweep, Phase 2): every state file written atomically
(temp in the same folder, flush + fsync, then os.replace), corrupt files kept as
.broken with a plain-English note instead of a silent reset, non-ASCII titles
round-tripping through every file, old locale-encoded files converted to UTF-8
on first read, and one copy of the app per folder.
"""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import inspect
import threading

from tests._common import (  # noqa: F401
    json,
    mock,
    os,
    ripper,
    rr,
    tempfile,
    time,
    unittest,
)

TITLE = "M\u0101ori Weather \U0001f3ac Pok\u00e9mon S01E01"  # Māori + emoji + Pokémon
CP_TITLE = "Pok\u00e9mon caf\u00e9 \u2013 M\u00e9t\u00e9o"   # cp1252 can hold these


def _global_patch(test, module, attr, value):
    test.addCleanup(setattr, module, attr, getattr(module, attr))
    setattr(module, attr, value)
    return value


def _notes_cleared(test):
    test.addCleanup(ripper.paths.MIGRATION_NOTES.clear)
    del ripper.paths.MIGRATION_NOTES[:]


def _wrote(path, text, encoding="utf-8"):
    with open(path, "wb" if isinstance(text, bytes) else "w", **({} if isinstance(text, bytes) else {"encoding": encoding, "newline": ""})) as f:
        f.write(text)


def _read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


class StateSandbox(unittest.TestCase):
    """A temp folder with the app's state-file globals pointed into it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = self.tmp.name
        # a test that poked a saver leaves a worker writing into this folder;
        # drain and stop the savers BEFORE the folder is removed (LIFO cleanups)
        self.addCleanup(ripper.saver.close_all)
        _global_patch(self, ripper.paths, "SETTINGS_FILE", _os.path.join(self.base, "settings.json"))
        _global_patch(self, ripper.paths, "QUEUE_FILE", _os.path.join(self.base, "queue.json"))
        _global_patch(self, ripper.paths, "HISTORY_FILE", _os.path.join(self.base, "history.jsonl"))
        _global_patch(self, ripper.library, "WATCH_FILE", _os.path.join(self.base, "watchlist.json"))
        _global_patch(self, ripper.library, "HISTORY_FILE", _os.path.join(self.base, "history.jsonl"))
        _global_patch(self, ripper.jobs, "QUEUE_FILE", _os.path.join(self.base, "queue.json"))
        _global_patch(self, ripper.sites, "LOGINS_FILE", _os.path.join(self.base, "logins.dat"))
        _global_patch(self, ripper.tools, "ENGINES_FILE", _os.path.join(self.base, "engines.json"))
        _global_patch(self, ripper.paths, "PLUGIN_CACHE", _os.path.join(self.base, "plugins_cache.json"))
        _global_patch(self, ripper.plugins, "PLUGIN_CACHE", _os.path.join(self.base, "plugins_cache.json"))
        _global_patch(self, ripper.tools, "_ENGINES_CACHE", {"key": None, "val": {}})
        _notes_cleared(self)


class NonAsciiRoundTripTests(StateSandbox):
    """A title with Māori, an emoji and Pokémon survives every file the app writes."""

    def test_queue_rows_round_trip(self):
        row = {"url": "https://www.10.com.au/x", "opts": {"mode": "Video"}, "title": TITLE,
               "status": "Queued", "shown": "", "size": "", "size_bytes": None}
        ripper.jobs.save_queue([row])
        got = ripper.jobs.load_queue()
        self.assertEqual([r["title"] for r in got], [TITLE])

    def test_history_round_trips(self):
        ripper.library.add_history({"url": "https://iview.abc.net.au/x", "title": TITLE})
        ripper.library.add_history({"url": "https://iview.abc.net.au/y", "title": TITLE + " 2"})
        got = ripper.library.load_history()
        self.assertEqual([e["title"] for e in got], [TITLE, TITLE + " 2"])
        ripper.library.flush_history()  # the debounce only delays the disk, not the read
        # and the file on disk really is UTF-8, not escapes or mojibake
        self.assertIn("M\u0101ori Weather \U0001f3ac", _read_bytes(ripper.library.HISTORY_FILE).decode("utf-8"))

    def test_history_cache_notices_a_same_mtime_rewrite(self):
        # a USB stick's mtime granularity is seconds (or worse): a rewrite inside
        # one tick with a different size must still be seen, not served from cache
        p = ripper.library.HISTORY_FILE
        with open(p, "w", encoding="utf-8") as f:
            f.write('{"title": "A"}\n')
        with mock.patch.object(os.path, "getmtime", return_value=1234567890.0):
            self.assertEqual([e["title"] for e in ripper.library.load_history()], ["A"])
            with open(p, "w", encoding="utf-8") as f:
                f.write('{"title": "B - a longer line"}\n')
            self.assertEqual([e["title"] for e in ripper.library.load_history()],
                             ["B - a longer line"])

    def test_a_read_during_the_savers_write_does_not_double_count(self):
        # Found live 2026-12-21 in the The-Royal-Bastard fork (one failure in a
        # full-suite run under load; ported here together with its fix): a read
        # that lands between the history saver's flush (the lines just became
        # visible in the file) and its prune of the pending list counted them
        # twice. The reader now drops whatever prefix of the in-flight lines
        # the file it just read already ends with.
        class _NoSaver:
            def submit(self, *a, **k):
                return True

            def flush(self, *a, **k):
                pass

        with mock.patch.object(ripper.library, "_history_saver", lambda: _NoSaver()):
            hit = threading.Event()
            real_fsync = os.fsync

            def slow_fsync(fd):
                hit.set()  # the read runs exactly inside the flush -> prune window
                time.sleep(0.05)
                return real_fsync(fd)

            ripper.library.add_history({"url": "https://iview.abc.net.au/x", "title": TITLE})
            ripper.library.add_history({"url": "https://iview.abc.net.au/y", "title": TITLE + " 2"})
            with mock.patch.object(os, "fsync", slow_fsync):
                w = threading.Thread(target=ripper.library._write_history_pending)
                w.start()
                self.assertTrue(hit.wait(5), "the write never reached its fsync")
                got = ripper.library.load_history()
                w.join()
            self.assertEqual([e["title"] for e in got], [TITLE, TITLE + " 2"])
            # and once the write is over, the file alone tells the same story
            self.assertEqual([e["title"] for e in ripper.library.load_history()],
                             [TITLE, TITLE + " 2"])

    def test_clear_history_leaves_nothing_for_the_next_flush(self):
        # Found with the 1.4.4 port (the fork's a5dcae6 work): Clear history
        # removed the file but left the saver's pending lines, so the next
        # flush (up to ~2 s later in the real app) wrote the just-cleared
        # entries straight back into the fresh file. Nothing may come back.
        class _NoSaver:
            def submit(self, *a, **k):
                return True

            def flush(self, *a, **k):
                pass

        with mock.patch.object(ripper.library, "_history_saver", lambda: _NoSaver()):
            ripper.library.add_history({"url": "https://iview.abc.net.au/x", "title": TITLE})
            # exactly what the Library tab's Clear button does
            ripper.library.forget_history()
            try:
                os.remove(ripper.library.HISTORY_FILE)
            except OSError:
                pass
            ripper.library._write_history_pending()  # the saver's next flush
            self.assertEqual(ripper.library.load_history(), [])
            self.assertFalse(_os.path.exists(ripper.library.HISTORY_FILE))

    def test_watchlist_round_trips(self):
        ripper.library.save_watch([{"url": "https://www.sbs.com.au/x", "title": TITLE}])
        got = ripper.library.load_watch()
        self.assertEqual([w["title"] for w in got], [TITLE])

    def test_saved_login_round_trips(self):
        ripper.sites.save_login("10", "m\u0101ori@example.com", "p@ss" + TITLE)
        got = ripper.sites.load_logins()
        self.assertEqual(got["10"]["user"], "m\u0101ori@example.com")

    def test_engines_round_trip(self):
        ripper.tools.save_engines({"iview": TITLE})
        self.assertEqual(ripper.tools.load_engines(), {"iview": TITLE})

    def test_settings_round_trip(self):
        ripper.paths._save_json(ripper.paths.SETTINGS_FILE, {"extra": "--prefer " + TITLE})
        s = ripper.paths.load_settings()
        self.assertEqual(s["extra"], "--prefer " + TITLE)

    def test_plugin_cache_round_trips(self):
        ripper.paths.write_atomic(ripper.paths.PLUGIN_CACHE,
                                  json.dumps({"fetched": time.time(), "rows": [{"name": TITLE}]}))
        rows, _age = ripper.plugins.load_catalog_cache()
        self.assertEqual([r["name"] for r in rows], [TITLE])


class LocaleFallbackTests(StateSandbox):
    """A file an older version wrote in the locale encoding still loads - decoded once,
    then rewritten as UTF-8 so the fallback happens at most once per file."""

    def _cp_file(self, path, obj):
        _wrote(path, json.dumps(obj, ensure_ascii=False, indent=2).encode("cp1252"))

    def test_old_locale_history_still_loads_and_becomes_utf8(self):
        line = json.dumps({"url": "https://x/1", "title": CP_TITLE}, ensure_ascii=False)
        _wrote(ripper.paths.HISTORY_FILE, (line + "\n").encode("cp1252"))
        got = ripper.library.load_history()
        self.assertEqual([e["title"] for e in got], [CP_TITLE])
        self.assertEqual(_read_bytes(ripper.paths.HISTORY_FILE).decode("utf-8"), line + "\n")
        self.assertTrue(any("history.jsonl" in n and "UTF-8" in n for n in ripper.paths.MIGRATION_NOTES))
        # second read: converted already, no new note
        before = len(ripper.paths.MIGRATION_NOTES)
        ripper.library.load_history()
        self.assertEqual(len(ripper.paths.MIGRATION_NOTES), before)

    def test_old_locale_queue_still_loads(self):
        self._cp_file(ripper.paths.QUEUE_FILE,
                      [{"url": "https://x/1", "opts": {}, "title": CP_TITLE, "status": "Queued"}])
        got = ripper.jobs.load_queue()
        self.assertEqual([r["title"] for r in got], [CP_TITLE])
        self.assertEqual(_read_bytes(ripper.paths.QUEUE_FILE).decode("utf-8").count(CP_TITLE), 1)

    def test_old_locale_watchlist_still_loads(self):
        self._cp_file(ripper.library.WATCH_FILE, [{"url": "https://x/1", "title": CP_TITLE}])
        got = ripper.library.load_watch()
        self.assertEqual([w["title"] for w in got], [CP_TITLE])

    def test_old_locale_settings_still_load(self):
        self._cp_file(ripper.paths.SETTINGS_FILE, {"extra": CP_TITLE, "cfg_ver": "2"})
        self.assertEqual(ripper.paths.load_settings()["extra"], CP_TITLE)

    def test_a_bom_d_does_not_reset_settings(self):
        _wrote(ripper.paths.SETTINGS_FILE,
               b"\xef\xbb\xbf" + json.dumps({"extra": CP_TITLE, "cfg_ver": "2"}).encode("utf-8"))
        self.assertEqual(ripper.paths.load_settings()["extra"], CP_TITLE)


class AtomicWriteTests(StateSandbox):
    """Every state write is temp-in-the-same-folder, flush + fsync, then os.replace:
    a kill at any point leaves the old file intact."""

    def test_a_kill_mid_write_leaves_the_old_file_intact(self):
        path = _os.path.join(self.base, "state.json")
        _wrote(path, "OLD")
        with mock.patch("os.replace", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                ripper.paths.write_atomic(path, "NEW")
        self.assertEqual(_read_bytes(path), b"OLD")
        self.assertTrue(_os.path.exists(path + ".new"))  # the half-written temp a kill leaves
        ripper.paths.write_atomic(path, "NEW")           # the next save overwrites it and succeeds
        self.assertEqual(_read_bytes(path), b"NEW")
        self.assertFalse(_os.path.exists(path + ".new"))

    def test_a_handled_failure_leaves_the_old_file_and_no_temp(self):
        path = _os.path.join(self.base, "state.json")
        _wrote(path, "OLD")
        with mock.patch("os.replace", side_effect=OSError(13, "locked")):
            ripper.paths._save_json(path, {"a": 1})      # the writer swallows it, like before
        self.assertEqual(_read_bytes(path), b"OLD")
        self.assertFalse(_os.path.exists(path + ".new"))

    def test_a_momentary_reader_cannot_fail_the_write(self):
        # a reader holding the target when the swap fires (the app's own panels
        # read these files while the saver thread replaces them) makes os.replace
        # fail once on Windows - the loaded runs showed such a save being lost
        # silently, the file keeping its old content. The write must ride the
        # lock out instead of losing the save.
        path = _os.path.join(self.base, "state.json")
        _wrote(path, "OLD")
        real = _os.replace
        calls = []

        def reader_holds_it_once(src, dst):
            calls.append(1)
            if len(calls) == 1:
                raise PermissionError(5, "held by a reader")
            return real(src, dst)

        with mock.patch("os.replace", side_effect=reader_holds_it_once):
            ripper.paths.write_atomic(path, "NEW")
        self.assertEqual(len(calls), 2, "the swap must be retried, not given up")
        self.assertEqual(_read_bytes(path), b"NEW")

    def test_a_real_reader_holding_the_file_at_the_swap(self):
        path = _os.path.join(self.base, "state.json")
        _wrote(path, "OLD")
        errors = []

        def writer():
            try:
                ripper.paths.write_atomic(path, "NEW")
            except OSError as e:                       # the old code lost the save here
                errors.append(e)

        with open(path) as reader:                     # holds the target open on Windows
            t = threading.Thread(target=writer)
            t.start()
            time.sleep(0.05)                           # the swap fires while it's held
            reader.close()                             # the reader goes away; a retry lands
        t.join(5)
        self.assertEqual(errors, [],
                         "a concurrent reader must not make a state save fail")
        self.assertEqual(_read_bytes(path), b"NEW")

    def test_fsync_lands_before_the_swap(self):
        order = []
        with mock.patch("os.fsync", side_effect=lambda fd: order.append("fsync")), \
             mock.patch("os.replace", side_effect=lambda a, b: order.append("replace")):
            ripper.paths._save_json(ripper.paths.QUEUE_FILE, [{"url": "x", "opts": {}}])
        self.assertEqual(order, ["fsync", "replace"])

    def test_the_temp_lives_in_the_same_folder(self):
        seen = []
        with mock.patch("os.replace", side_effect=lambda s, d: seen.append((s, d))):
            try:
                ripper.paths._save_json(ripper.paths.QUEUE_FILE, [])
            except OSError:
                pass
        self.assertEqual(seen, [(ripper.paths.QUEUE_FILE + ".new", ripper.paths.QUEUE_FILE)])
        nested = _os.path.join(self.base, "sub", "state.json")
        ripper.paths.write_atomic(nested, "x")
        self.assertEqual(_read_bytes(nested), b"x")      # makedirs came free

    def test_every_writer_uses_the_atomic_swap(self):
        checks = [
            ("queue", lambda: ripper.jobs.save_queue(
                [{"url": "https://x/1", "opts": {}, "title": "t", "status": "Queued"}]),
             ripper.jobs.load_queue),
            ("watch", lambda: ripper.library.save_watch([{"url": "https://x/1", "title": "t"}]),
             ripper.library.load_watch),
            ("engines", lambda: ripper.tools.save_engines({"iview": "x"}),
             ripper.tools.load_engines),
            ("stamp", lambda: ripper.library.write_stamp(
                _os.path.join(self.base, "bin", ".stamp")),
             None),
        ]
        for name, write, read in checks:
            with self.subTest(writer=name):
                target = {"queue": ripper.jobs.QUEUE_FILE, "watch": ripper.library.WATCH_FILE,
                          "engines": ripper.tools.ENGINES_FILE,
                          "stamp": _os.path.join(self.base, "bin", ".stamp")}[name]
                _os.makedirs(_os.path.dirname(target) or ".", exist_ok=True)
                _wrote(target, "OLD")
                with mock.patch("os.replace", side_effect=OSError(13, "locked")):
                    try:
                        write()
                    except OSError:
                        pass
                self.assertEqual(_read_bytes(target), b"OLD", name)
                self.assertFalse(_os.path.exists(target + ".new"), name)


class CorruptionTests(StateSandbox):
    """Empty, truncated, binary garbage, wrong-typed and huge state files: the loader
    keeps a .broken copy, recovers, and logs one plain line - never crashes."""

    def _broken(self, path):
        return _os.path.exists(path + ".broken")

    def _assert_recovered(self, path, load, expect, note_part):
        self.assertEqual(load(), expect)
        self.assertTrue(self._broken(path), "the corrupt file was kept")
        self.assertTrue(any(note_part in n for n in ripper.paths.MIGRATION_NOTES),
                        ripper.paths.MIGRATION_NOTES)
        self.assertFalse(_os.path.exists(path))  # moved aside, not left in place

    def test_json_state_files_survive_every_corruption(self):
        cases = [
            ("settings.json", ripper.paths.SETTINGS_FILE,
             lambda: ripper.paths.load_settings()["extra"], ripper.paths.DEFAULTS["extra"], True),
            ("queue.json", ripper.jobs.QUEUE_FILE, ripper.jobs.load_queue, [], True),
            ("watchlist.json", ripper.library.WATCH_FILE, ripper.library.load_watch, [], True),
            ("logins.dat", ripper.sites.LOGINS_FILE, ripper.sites.load_logins, {}, True),
            ("engines.json", ripper.tools.ENGINES_FILE, ripper.tools.load_engines, {}, True),
            ("plugins_cache.json", ripper.plugins.PLUGIN_CACHE, ripper.plugins.load_catalog_cache, ([], None), False),
        ]
        for fname, path, load, expect, quarantine in cases:
            for label, payload in (("empty", b""), ("truncated", b'{"a": [1, 2'),
                                   ("garbage", b"\xff\xfe\x00binary!"),
                                   ("wrongtype", b"123")):
                with self.subTest(file=fname, case=label):
                    _wrote(path, payload)
                    _notes_cleared(self)
                    if quarantine:
                        self._assert_recovered(path, load, expect, fname)
                    else:
                        self.assertEqual(load(), expect)
                        self.assertTrue(self._broken(path))
                        self.assertTrue(any(fname in n for n in ripper.paths.MIGRATION_NOTES))

    def test_engines_cache_notices_a_same_mtime_rewrite(self):
        path = ripper.tools.ENGINES_FILE
        _wrote(path, b'{"a": "b"}')
        with mock.patch.object(_os.path, "getmtime", return_value=1234567890.0):
            self.assertEqual(ripper.tools.load_engines(), {"a": "b"})
            _wrote(path, b'{"a": [1, 2')   # corrupt, and a different size
            _notes_cleared(self)
            self.assertEqual(ripper.tools.load_engines(), {})
        self.assertTrue(self._broken(path))
        self.assertTrue(any("engines.json" in n for n in ripper.paths.MIGRATION_NOTES))

    def test_a_huge_state_file_is_quarantined_not_parsed(self):
        _wrote(ripper.paths.SETTINGS_FILE, b'{"a":1' + b" " * (64 * 1024 * 1024 + 1) + b"}")
        _notes_cleared(self)
        self.assertEqual(ripper.paths.load_settings()["extra"], ripper.paths.DEFAULTS["extra"])
        self.assertTrue(self._broken(ripper.paths.SETTINGS_FILE))
        self.assertTrue(any("unusually large" in n for n in ripper.paths.MIGRATION_NOTES))

    def test_a_torn_history_line_is_skipped_and_the_rest_kept(self):
        good = json.dumps({"url": "https://x/1", "title": "kept"})
        torn = '{"url": "https://x/2", "tit'
        _wrote(ripper.paths.HISTORY_FILE, good + "\n" + torn)
        got = ripper.library.load_history()
        self.assertEqual([e["url"] for e in got], ["https://x/1"])
        self.assertFalse(self._broken(ripper.paths.HISTORY_FILE))  # line-level, not whole-file


class SelfcheckRestoreAtomicTests(unittest.TestCase):
    """install_selfcheck's default-engine restore writes engines.json through the
    same atomic swap - a blocked swap must leave no half-written file behind."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = self.tmp.name
        for attr in ("INSTALL_CHECK_FILE", "APP_UPDATE_DIR"):
            self.addCleanup(setattr, ripper.update, attr, getattr(ripper.update, attr))
        ripper.update.INSTALL_CHECK_FILE = os.path.join(self.base, "bin", ".install-check.json")
        ripper.update.APP_UPDATE_DIR = os.path.join(self.base, "bin", ".app-update")
        marker = "rem RoyalRipper-bat-version: %s\r\n" % rr.VERSION
        for bat in ("RoyalRipper.bat", "Update RoyalRipper.bat", "RoyalRipper-AV-fix.bat"):
            self.ship(bat, "@echo off\r\n" + marker)
        self.ship("ripper/MANIFEST.txt", "# rehearsal manifest\n")
        self.ship("bin/engines/yt-dlp-iView-beta.exe", "MZ-iView")

    def ship(self, rel, text):
        p = os.path.join(self.base, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def test_the_default_engine_restore_survives_a_blocked_swap(self):
        blocked = mock.patch("os.replace", side_effect=OSError(13, "locked"))
        with blocked:  # a blocked swap: no engines.json at all, no half-written one
            ripper.update.install_selfcheck(lambda t: None, base=self.base)
        self.assertFalse(os.path.exists(os.path.join(self.base, "engines.json")))
        self.assertFalse(os.path.exists(os.path.join(self.base, "engines.json.new")))
        ripper.update.INSTALL_CHECK_FILE = os.path.join(self.base, "bin", ".install-check.json")
        if os.path.exists(ripper.update.INSTALL_CHECK_FILE):
            os.remove(ripper.update.INSTALL_CHECK_FILE)  # run the selfcheck again, swap working
        ripper.update.install_selfcheck(lambda t: None, base=self.base)
        with open(os.path.join(self.base, "engines.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), ripper.tools.DEFAULT_ENGINES)


class SingleInstanceTests(StateSandbox):
    """One copy of the app per folder: a second start says so and refuses; a lock
    left by a crashed copy is taken over, even when Windows recycled its pid."""

    def setUp(self):
        super().setUp()
        _notes_cleared(self)
        self.addCleanup(ripper.lock.release, self.base)  # no open handle at cleanup

    def test_a_second_start_is_refused_and_the_lock_releases(self):
        self.assertTrue(ripper.lock.acquire(self.base))
        self.assertFalse(ripper.lock.acquire(self.base), "a second copy must be refused")
        ripper.lock.release(self.base)
        self.assertTrue(ripper.lock.acquire(self.base))
        ripper.lock.release(self.base)
        self.assertFalse(_os.path.exists(_os.path.join(self.base, ".running")))

    def test_a_lock_left_by_a_crashed_copy_is_taken_over(self):
        # the OS drops a dead process's byte-range lock; the file is reused, not feared
        with open(_os.path.join(self.base, ".running"), "w") as f:
            f.write("1234567\n")   # a dead copy's pid (unreadable while held: byte-range lock)
        self.assertTrue(ripper.lock.acquire(self.base))
        self.assertFalse(ripper.lock.acquire(self.base), "the takeover now holds the lock")

    def test_a_recycled_pid_does_not_block_the_next_start(self):
        # Windows recycles pids within seconds: the crashed copy's pid can belong to
        # an unrelated live process (here: us). The byte-range lock can't be fooled.
        with open(_os.path.join(self.base, ".running"), "w") as f:
            f.write("%d\n" % os.getpid())
        self.assertTrue(ripper.lock.acquire(self.base))

    def test_a_garbage_lock_file_is_taken_over(self):
        with open(_os.path.join(self.base, ".running"), "w") as f:
            f.write("not a pid")
        self.assertTrue(ripper.lock.acquire(self.base))

    def test_main_acquires_before_the_window_and_hard_exit_releases(self):
        src = inspect.getsource(rr.main)
        self.assertLess(src.index("acquire"), src.index("tk.Tk()"))
        hsrc = inspect.getsource(ripper.gui.hard_exit)
        self.assertIn("release", hsrc)
        # and it really does release a held lock (the app's lock lives at its BASE_DIR)
        _global_patch(self, os, "_exit", lambda code: None)
        _global_patch(self, ripper.lock, "BASE_DIR", self.base)
        self.assertTrue(ripper.lock.acquire())
        ripper.gui.hard_exit()
        self.assertFalse(_os.path.exists(_os.path.join(self.base, ".running")))


class NewTempSweepTests(StateSandbox):
    """Leftover <name>.new temps from a kill mid-atomic-write are swept at startup:
    only our own pattern, only in the app's own folders, one plain log line."""

    def setUp(self):
        super().setUp()
        _global_patch(self, ripper.paths, "BASE_DIR", self.base)
        for sub in ("bin", "logs", "receipts"):
            _os.makedirs(_os.path.join(self.base, sub), exist_ok=True)

    def test_a_leftover_temp_with_a_counterpart_is_swept(self):
        _wrote(_os.path.join(self.base, "queue.json"), "[]")
        _wrote(_os.path.join(self.base, "queue.json.new"), '{"url": "half writ')
        self.assertEqual(ripper.paths.sweep_new_temps(), 1)
        self.assertFalse(_os.path.exists(_os.path.join(self.base, "queue.json.new")))
        self.assertEqual(_read_bytes(_os.path.join(self.base, "queue.json")), b"[]")

    def test_a_known_state_file_temp_without_counterpart_is_swept(self):
        # a first-ever write killed before the replace: no old file to compare with
        _wrote(_os.path.join(self.base, "settings.json.new"), "{")
        self.assertEqual(ripper.paths.sweep_new_temps(), 1)
        self.assertFalse(_os.path.exists(_os.path.join(self.base, "settings.json.new")))

    def test_unknown_new_files_stay(self):
        _wrote(_os.path.join(self.base, "holiday.new"), "user's own file")
        self.assertEqual(ripper.paths.sweep_new_temps(), 0)
        self.assertTrue(_os.path.exists(_os.path.join(self.base, "holiday.new")))

    def test_temps_outside_the_app_folders_stay(self):
        downloads = _os.path.join(self.base, "downloads")
        _os.makedirs(downloads, exist_ok=True)
        _wrote(_os.path.join(downloads, "x.json.new"), "not ours")
        self.assertEqual(ripper.paths.sweep_new_temps(), 0)
        self.assertTrue(_os.path.exists(_os.path.join(downloads, "x.json.new")))

    def test_receipt_temps_are_swept(self):
        rec = _os.path.join(self.base, "receipts", "abc.receipt.json")
        _wrote(rec + ".new", '{"ph')
        _wrote(rec, "{}")
        self.assertEqual(ripper.paths.sweep_new_temps(), 1)
        self.assertFalse(_os.path.exists(rec + ".new"))

    def test_the_sweep_logs_one_plain_line_and_survives_a_missing_folder(self):
        _wrote(_os.path.join(self.base, "bin", ".tools-seen.json.new"), "{")
        self.assertEqual(ripper.paths.sweep_new_temps(), 1)
        notes = list(ripper.paths.MIGRATION_NOTES)
        self.assertEqual(len(notes), 1)
        self.assertIn("leftover", notes[0])
        self.assertIn("temp", notes[0])
        _global_patch(self, ripper.paths, "LOG_DIR",
                      _os.path.join(self.base, "gone"))  # a folder that doesn't exist
        self.assertEqual(ripper.paths.sweep_new_temps(), 0, "missing folders are fine")

    def test_main_sweeps_after_taking_the_lock(self):
        src = inspect.getsource(rr.main)
        self.assertLess(src.index("acquire"), src.index("sweep_new_temps"),
                        "the sweep runs once one copy owns the folder")
