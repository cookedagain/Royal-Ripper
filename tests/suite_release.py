"""The release zip: make_release's ship list, the bat hygiene (no BOM, @echo off,
CRLF) and the checksum file - the things the real updaters verify."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from tests._common import (  # noqa: F401
    BASE,
    hashlib,
    mock,
    re,
    ripper,
    rr,
    shutil,
    SimpleNamespace,
    sys,
    tempfile,
    unittest,
    zipfile,
    os,
)
import importlib.util

_SPEC = importlib.util.spec_from_file_location(
    "make_release", os.path.join(BASE, "tools", "make_release.py"))
make_release = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = make_release
_SPEC.loader.exec_module(make_release)

# bats a BOM breaks: cmd reads the first line's \xef\xbb\xbf as part of the command,
# `@echo off` never runs and every line of the launcher echoes onto the console.
LAUNCHER_BATS = ("RoyalRipper.bat", "Update RoyalRipper.bat")


def _clean_bat_bytes(raw, name):
    """The three properties every shipped .bat must have; -> list of problems."""
    bad = []
    if raw.startswith(b"\xef\xbb\xbf"):
        bad.append("%s carries a UTF-8 BOM" % name)
    text = raw.decode("ascii", errors="replace")
    if not text.startswith("@echo off"):
        bad.append("%s doesn't start with @echo off" % name)
    if "\n" in text.replace("\r\n", ""):
        bad.append("%s carries a bare LF (bats need CRLF)" % name)
    return bad


class FixturePrivacyTests(unittest.TestCase):
    """tests/ must carry no real credentials. Deliberate fixtures are allowed their
    obvious placeholders (tok123, SECRET123, a two-claim unsigned JWT, Bearer ET),
    but anything that looks like a captured token - a signed JWT, a long literal
    after token=/Authorization:, a long hex or base64 blob on a credentials line,
    or a signed-manifest query - would mean a real account detail was pasted in.
    (Added with the 1.4.1 privacy sweep of the leaving-soon work.)"""

    TESTS_DIR = os.path.join(BASE, "tests")
    MARKER = re.compile(r"token|licen[cs]e|authoriz|bearer|cookie|password|secret|"
                        r"api[_-]?key|access[_-]?key", re.I)
    RULES = (
        ("signed JWT", re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{16,}")),
        ("token value", re.compile(r'token["\']?\s*[:=]\s*["\']?([A-Za-z0-9+/=_%-]{24,})')),
        ("Authorization value", re.compile(
            r'authoriz\w*["\']?\s*:\s*["\']?(?:\[?\[?Bearer\s+)?["\']?([A-Za-z0-9_./+=-]{32,})', re.I)),
        ("credentials hex/base64", re.compile(r"[0-9a-fA-F]{40,}|[A-Za-z0-9+/=]{48,}")),
        ("signed manifest query", re.compile(r"[?&](?:hdnea|hdnts|sig(?:nature)?)=[A-Za-z0-9~%=_-]{40,}", re.I)),
    )

    def test_test_files_carry_no_token_like_values(self):
        bad = []
        for root, dirs, files in os.walk(self.TESTS_DIR):
            dirs[:] = [d for d in dirs if not d.startswith((".", "__"))]
            for name in files:
                if not name.endswith(".py"):
                    continue
                path = os.path.join(root, name)
                with open(path, encoding="utf-8") as f:
                    for n, line in enumerate(f, 1):
                        line = line.rstrip("\n")
                        marked = bool(self.MARKER.search(line))
                        for tag, rx in self.RULES:
                            m = rx.search(line)
                            if not m:
                                continue
                            if tag == "credentials hex/base64" and not marked:
                                continue
                            bad.append("%s line %d: %s %r" % (
                                os.path.relpath(path, BASE), n, tag, (m.group(0) or "")[:60]))
        self.assertEqual(bad, [], "token-like values in tests: %s" % "; ".join(bad[:8]))


class RepoBatTests(unittest.TestCase):
    """Every .bat the repo ships, exactly as it sits on disk."""

    def test_repo_bats_are_bom_free_echo_off_and_crlf(self):
        bats = [n for n in os.listdir(BASE) if n.lower().endswith(".bat")]
        self.assertEqual(sorted(bats), ["RoyalRipper-AV-fix.bat", "RoyalRipper.bat",
                                        "Update RoyalRipper.bat", "build_exe.bat"])
        bad = []
        for name in bats:
            with open(os.path.join(BASE, name), "rb") as f:
                bad.extend(_clean_bat_bytes(f.read(), name))
        self.assertEqual(bad, [])

    def test_launcher_markers_match_the_version(self):
        for name in LAUNCHER_BATS:
            with open(os.path.join(BASE, name), encoding="utf-8") as f:
                self.assertIn("rem RoyalRipper-bat-version: %s" % rr.VERSION, f.read(), name)


class MakeReleaseTests(unittest.TestCase):
    """The zip the release script builds - file list, bats, checksum."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="rr-rel-")
        cls.zip_path, cls.sums_path = make_release.make_release(cls._tmp.name)
        with zipfile.ZipFile(cls.zip_path) as z:
            cls.members = z.namelist()
            cls.files = [n for n in cls.members if not n.endswith("/")]

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_bundled_plugin_list_matches_the_tree(self):
        actual = set()
        root = os.path.join(BASE, "bin", "yt-dlp-plugins")
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for fn in filenames:
                actual.add(os.path.relpath(os.path.join(dirpath, fn),
                                           BASE).replace("\\", "/"))
        self.assertEqual(set(make_release.BUNDLED_PLUGINS), actual,
                         "BUNDLED_PLUGINS drifted from bin/yt-dlp-plugins - "
                         "a new bundled plugin must be added to make_release.py on purpose")

    def test_zip_file_list_is_exactly_the_expected_list(self):
        expected = {"RoyalRipper/" + f for f in make_release.release_files()}
        self.assertEqual(set(self.files), expected)
        self.assertEqual(len(self.files), len(expected), "the zip carries a duplicate member")
        # the deliberate exclusions, spelled out: a straying tests/docs file bloats the
        # zip and AV-fix's Defender commands tripped an antivirus from inside it
        self.assertNotIn("RoyalRipper/RoyalRipper-AV-fix.bat", self.files)
        forbidden = ("RoyalRipper/tests/", "RoyalRipper/docs/", "RoyalRipper/tools/",
                     "RoyalRipper/AGENTS.md", "RoyalRipper/CLAUDE.md", "RoyalRipper/.github/")
        hit = [m for m in self.members if m.startswith(forbidden)]
        self.assertEqual(hit, [])
        # and everything the app's self-check can demand is really aboard
        from ripper.update import SHIPPED_FILES
        for rel in SHIPPED_FILES:
            self.assertIn("RoyalRipper/" + rel, self.files, "SHIPPED_FILES member missing")

    def test_zip_bats_are_clean_and_stamped(self):
        with zipfile.ZipFile(self.zip_path) as z:
            bad = []
            for name in self.files:
                if not name.endswith(".bat"):
                    continue
                bad.extend(_clean_bat_bytes(z.read(name), name))
                text = z.read(name).decode("ascii")
                if os.path.basename(name) in LAUNCHER_BATS:
                    # after stamping, the zip's launchers carry this version's marker
                    if "rem RoyalRipper-bat-version: %s" % rr.VERSION not in text:
                        bad.append("%s isn't stamped to v%s" % (name, rr.VERSION))
                else:
                    self.assertNotIn("RoyalRipper-bat-version:", text, name)
            self.assertEqual(bad, [])

    def test_sums_file_carries_the_zip_hash(self):
        with open(self.sums_path, encoding="ascii") as f:
            lines = [l for l in f.read().splitlines() if l.strip()]
        self.assertEqual(len(lines), 1)
        digest, _, name = lines[0].partition("  ")
        self.assertEqual(name, os.path.basename(self.zip_path))
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        with open(self.zip_path, "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), digest)

    def test_a_bomd_bat_is_refused(self):
        # the regression: a release-prep edit saved the launchers with a UTF-8 BOM
        # (0987caf) and cmd stopped running their @echo off - the builder must refuse
        fixture = tempfile.TemporaryDirectory(prefix="rr-rel-bad-")
        try:
            shutil.copy2(os.path.join(BASE, "RoyalRipper.bat"),
                         os.path.join(fixture.name, "RoyalRipper.bat"))
            with open(os.path.join(fixture.name, "RoyalRipper.bat"), "rb") as f:
                raw = f.read()
            with open(os.path.join(fixture.name, "RoyalRipper.bat"), "wb") as f:
                f.write(b"\xef\xbb\xbf" + raw)
            real_base = make_release.BASE
            make_release.BASE = fixture.name
            try:
                with self.assertRaises(RuntimeError) as ctx:
                    make_release._stage_and_stamp("RoyalRipper.bat")
                self.assertIn("BOM", str(ctx.exception))
            finally:
                make_release.BASE = real_base
        finally:
            fixture.cleanup()


class HeadlessUpdateTests(unittest.TestCase):
    """headless_update end to end - the code `royalripper.py --update` (Update
    RoyalRipper.bat) runs: install self-check, the tool set, engines, the yt-dlp
    update and the extras, with full=False (top-up) and full=True (reinstall all).
    Every download is mocked; the flow itself runs for real."""

    def _run(self, full):
        import ripper.update as upd
        import ripper.tools
        root = tempfile.mkdtemp(prefix="rr-headless-")
        try:
            base = os.path.join(root, "install")
            bindir = os.path.join(base, "bin")
            os.makedirs(bindir)
            exe_path = os.path.join(bindir, "yt-dlp.exe")

            calls = []
            def installer(label):
                def fn(*a, **k):
                    calls.append(label)
                return fn


            with mock.patch.object(upd, "BASE_DIR", base), \
                 mock.patch.object(upd, "BIN_DIR", bindir), \
                 mock.patch.object(upd, "SETTINGS_FILE", os.path.join(base, "settings.json")), \
                 mock.patch.object(upd, "INSTALL_CHECK_FILE", os.path.join(bindir, ".install-check.json")), \
                 mock.patch.object(upd, "LAST_UPDATE_FILE", os.path.join(bindir, ".last-update")), \
                 mock.patch.object(upd, "APP_UPDATE_DIR", os.path.join(bindir, ".app-update")), \
                 mock.patch.object(upd, "fetch", lambda *a, **k: (_ for _ in ()).throw(OSError("offline"))), \
                 mock.patch.object(upd, "gh_json", lambda *a, **k: (_ for _ in ()).throw(OSError("offline"))), \
                 mock.patch.object(upd, "tool_path",
                                   lambda name: exe_path if name == "yt-dlp" else None), \
                 mock.patch.object(upd, "install_ytdlp", installer("install_ytdlp")), \
                 mock.patch.object(ripper.tools, "install_ffmpeg", installer("install_ffmpeg")), \
                 mock.patch.object(ripper.tools, "install_nm3u8", installer("install_nm3u8")), \
                 mock.patch.object(ripper.tools, "install_aria2c", installer("install_aria2c")), \
                 mock.patch.object(ripper.tools, "install_streamlink", installer("install_streamlink")), \
                 mock.patch.object(upd, "ensure_engines", installer("ensure_engines")), \
                 mock.patch.object(upd, "install_extras", installer("install_extras")), \
                 mock.patch.object(ripper.tools, "install_mkvmerge", installer("install_mkvmerge")), \
                 mock.patch.object(ripper.tools, "install_subtitleedit", installer("install_subtitleedit")), \
                 mock.patch.object(ripper.tools, "install_7zr", installer("install_7zr")), \
                 mock.patch.object(upd.subprocess, "run",
                                   return_value=SimpleNamespace(returncode=0, stdout="", stderr="")):
                upd.headless_update(full=full, log=lambda t: None)
            facts = {"calls": calls,
                     "last_update_stamp": os.path.isfile(os.path.join(bindir, ".last-update")),
                     "install_check": os.path.isfile(os.path.join(bindir, ".install-check.json"))}
            return facts, root
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_full_false_tops_up_and_updates_ytdlp(self):
        facts, _root = self._run(full=False)
        calls = facts["calls"]
        # yt-dlp isn't reinstalled by the loop (it's updated in place instead);
        # every other setup tool is fetched because it's missing ...
        self.assertNotIn("install_ytdlp", calls)
        for name in ("install_ffmpeg", "install_nm3u8", "install_aria2c", "install_streamlink"):
            self.assertIn(name, calls)
        # ... engines are ensured, the extras are installed ...
        self.assertIn("ensure_engines", calls)
        self.assertIn("install_extras", calls)
        # ... yt-dlp got its in-place update ...
        self.assertTrue(facts["last_update_stamp"],
                        "the yt-dlp update didn't write its stamp")
        self.assertTrue(facts["install_check"],
                        "the first-run install self-check didn't record itself")

    def test_full_false_updates_ytdlp_in_place(self):
        # the yt-dlp branch: tool_path("yt-dlp") exists -> an --update-to run, not a download
        import ripper.update as upd
        root = tempfile.mkdtemp(prefix="rr-headless2-")
        try:
            base = os.path.join(root, "install")
            bindir = os.path.join(base, "bin")
            os.makedirs(bindir)
            cmds = []

            def spy_run(cmd, *a, **k):
                cmds.append(cmd)
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with mock.patch.object(upd, "BASE_DIR", base), \
                 mock.patch.object(upd, "BIN_DIR", bindir), \
                 mock.patch.object(upd, "SETTINGS_FILE", os.path.join(base, "settings.json")), \
                 mock.patch.object(upd, "INSTALL_CHECK_FILE", os.path.join(bindir, ".install-check.json")), \
                 mock.patch.object(upd, "LAST_UPDATE_FILE", os.path.join(bindir, ".last-update")), \
                 mock.patch.object(upd, "APP_UPDATE_DIR", os.path.join(bindir, ".app-update")), \
                 mock.patch.object(upd, "fetch", lambda *a, **k: (_ for _ in ()).throw(OSError("offline"))), \
                 mock.patch.object(upd, "gh_json", lambda *a, **k: (_ for _ in ()).throw(OSError("offline"))), \
                 mock.patch.object(upd, "tool_path", lambda name: os.path.join(bindir, "yt-dlp.exe")), \
                 mock.patch.object(ripper.tools, "install_ffmpeg", lambda *a, **k: None), \
                 mock.patch.object(ripper.tools, "install_nm3u8", lambda *a, **k: None), \
                 mock.patch.object(ripper.tools, "install_aria2c", lambda *a, **k: None), \
                 mock.patch.object(ripper.tools, "install_streamlink", lambda *a, **k: None), \
                 mock.patch.object(upd, "ensure_engines", lambda *a, **k: None), \
                 mock.patch.object(upd, "install_extras", lambda *a, **k: None), \
                 mock.patch.object(upd.subprocess, "run", spy_run):
                upd.headless_update(full=False, log=lambda t: None)
            self.assertEqual(len(cmds), 1)
            self.assertIn("--update-to", cmds[0])
            self.assertIn(cmds[0][-1], ("stable", "nightly"),
                          "yt-dlp must be updated in place against a channel, not re-downloaded")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_full_true_reinstalls_every_tool_and_skips_extras(self):
        facts, _root = self._run(full=True)
        calls = facts["calls"]
        self.assertNotIn("install_ytdlp", calls)  # still updated in place, not re-fetched
        for name in ("install_ffmpeg", "install_nm3u8", "install_aria2c", "install_streamlink",
                     "install_mkvmerge", "install_subtitleedit", "install_7zr"):
            self.assertIn(name, calls, "full=True must reinstall %s" % name)
        self.assertNotIn("install_extras", calls)  # the extras thread isn't the full pass's business
        self.assertIn("ensure_engines", calls)


class DocPathHygieneTests(unittest.TestCase):
    """Phase 5h: tracked docs carry no local drive paths; the append-only NOTES
    history is exempt from zero and only bounded so it can't grow."""

    PAT = re.compile(r"(?:Z:|D:)[\\/]")
    NOTES_BOUND = 35

    @staticmethod
    def _doc_files():
        root = [f for f in os.listdir(BASE)
                if f.endswith(".md") and os.path.isfile(os.path.join(BASE, f))]
        docs = [os.path.join("docs", f)
                for f in sorted(os.listdir(os.path.join(BASE, "docs")))
                if f.endswith((".md", ".py"))]
        return sorted(root + docs)

    def test_no_local_drive_paths_in_tracked_docs(self):
        bad = []
        for rel in self._doc_files():
            if rel.replace("\\", "/") == "docs/NOTES-tvnz-threenow.md":
                continue
            with open(os.path.join(BASE, rel), encoding="utf-8-sig") as fh:
                for n, line in enumerate(fh, 1):
                    if self.PAT.search(line):
                        bad.append("%s:%d" % (rel, n))
        self.assertEqual(bad, [], "tracked docs carry local drive paths: %s" % bad)

    def test_the_append_only_notes_history_stays_within_its_recorded_bound(self):
        with open(os.path.join(BASE, "docs", "NOTES-tvnz-threenow.md"), encoding="utf-8-sig") as fh:
            n = sum(1 for line in fh if self.PAT.search(line))
        self.assertLessEqual(n, self.NOTES_BOUND,
                             "NOTES gained local drive paths (%d > %d)" % (n, self.NOTES_BOUND))

