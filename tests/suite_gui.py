"""gui tests (split out of tests/test_royalripper.py, step 13)."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from tests._common import (  # noqa: F401
    BASE,
    glob,
    SimpleNamespace,
    _patch_owners,
    _rr_src,
    builtins,
    json,
    mock,
    os,
    re,
    ripper,
    rr,
    shutil,
    sys,
    tempfile,
    time,
    unittest,
)

_NO_WINDOW = ripper.paths.NO_WINDOW  # task 12: test spawns mustn't flash a console either


def _holders(name):
    """Every loaded module (royalripper + ripper*) carrying `name` as an attribute."""
    import sys as _s
    objs = []
    for modname, m in list(_s.modules.items()):
        if modname == "royalripper" or modname == "ripper" or modname.startswith("ripper."):
            if hasattr(m, name):
                objs.append(m)
    return objs


class SplitGuards(unittest.TestCase):
    """Invariants of the module split (docs/ARCHITECTURE.md describes it now)."""

    def test_version_literal_matches_paths(self):
        # 1.3.2's updater reads ^VERSION = " out of the zip's royalripper.py and
        # RoyalRipper.bat findstr's it, so the literal must stay in royalripper.py
        # and must match the copy the package's paths module carries.
        src = open(os.path.join(BASE, "royalripper.py"), encoding="utf-8").read()
        m = re.search(r'^VERSION = "([\d.]+)"', src, re.M)
        self.assertIsNotNone(m, "the literal VERSION line must stay in royalripper.py")
        import ripper.paths
        self.assertEqual(ripper.paths.VERSION, m.group(1))
        self.assertEqual(rr.VERSION, ripper.paths.VERSION)

    def test_importing_twice_gives_one_module(self):
        # ripper modules do "from royalripper import ..." for the protected-stream
        # helpers: that must reuse the running module, not load the file a second
        # time (two copies of every lock and cache).
        import royalripper as again
        self.assertIs(again, rr)

    def test_every_ripper_module_imports_alone(self):
        # each module must import in a fresh interpreter with royalripper NOT loaded:
        # no ImportError, and no NameError from relying on an injected name
        import subprocess
        import sys as _sys
        pkg = os.path.join(BASE, "ripper")
        mods = sorted(f[:-3] for f in os.listdir(pkg)
                      if f.endswith(".py") and f != "__init__.py")
        self.assertTrue(mods, "no ripper modules found")
        for m in mods:
            code = ("import sys; sys.path.insert(0, %r); "
                    "assert 'royalripper' not in sys.modules; import ripper.%s" % (BASE, m))
            p = subprocess.run([_sys.executable, "-c", code], capture_output=True,
                               text=True, timeout=120, creationflags=_NO_WINDOW)
            self.assertEqual(p.returncode, 0, "ripper.%s: %s" % (m, p.stderr))

    def test_importing_royalripper_installs_the_doh_fallback(self):
        # _install_doh_fallback runs at ripper.net's import (so at royalripper's
        # import, before anything can fetch) - the same moment it always ran
        import socket
        self.assertTrue(ripper.net._doh_state["on"])
        self.assertEqual(getattr(socket.getaddrinfo, "__module__", ""), "ripper.net")
        self.assertIsNotNone(ripper.net._doh_state["orig"])

    def test_protected_block_is_verbatim(self):
        # The protected (Widevine) block must stay byte-for-byte the pre-split
        # text: from its start banner to the next section banner, hashed and
        # compared against the constant recorded from pre-split main.
        import hashlib
        PROTECTED_BLOCK_SHA256 = "d7cd4ce4b85435c11a3a3844fb05b397abfffd7777dc5ca7f7453ea6f1ac4a67"
        src = open(os.path.join(BASE, "royalripper.py"), encoding="utf-8").read()
        lines = src.splitlines(keepends=True)
        a = next(n for n, l in enumerate(lines) if "Protected (Widevine) streams" in l)
        z = next(n for n in range(a + 1, len(lines)) if "already-downloaded archive" in lines[n])
        block = "".join(lines[a:z])
        self.assertEqual(hashlib.sha256(block.encode("utf-8")).hexdigest(),
                         PROTECTED_BLOCK_SHA256,
                         "the protected (Widevine) block changed - it must stay verbatim")

    def test_protected_block_hash_matches_the_pre_split_text(self):
        # Self-check for the constant above: extract the same banner-to-banner
        # block straight out of the pre-split commit and hash it. Skipped when
        # git (or the commit) isn't available, e.g. in a shipped zip.
        import hashlib
        import subprocess
        PROTECTED_BLOCK_SHA256 = "d7cd4ce4b85435c11a3a3844fb05b397abfffd7777dc5ca7f7453ea6f1ac4a67"
        try:
            p = subprocess.run(["git", "show", "fc58dfd:royalripper.py"],
                               capture_output=True, cwd=BASE, timeout=30, creationflags=_NO_WINDOW)
        except OSError:
            self.skipTest("git not available")
        if p.returncode != 0:
            self.skipTest("pre-split commit fc58dfd not available: %s"
                          % p.stderr.decode("utf-8", "replace").strip())
        lines = p.stdout.decode("utf-8").splitlines(keepends=True)
        a = next(n for n, l in enumerate(lines) if "Protected (Widevine) streams" in l)
        z = next(n for n in range(a + 1, len(lines)) if "already-downloaded archive" in lines[n])
        block = "".join(lines[a:z])
        self.assertEqual(hashlib.sha256(block.encode("utf-8")).hexdigest(),
                         PROTECTED_BLOCK_SHA256,
                         "the recorded constant no longer matches the pre-split text")

    def test_no_module_resurrects_the_shared_namespace(self):
        # step 14 removed share()'s injection and the propagating __setattr__;
        # no module may quietly bring them back: a module-level __setattr__, a
        # __class__ swap, or a write into another module's globals().
        import ast
        import glob as _glob
        files = ([os.path.join(BASE, "royalripper.py")]
                 + sorted(_glob.glob(os.path.join(BASE, "ripper", "*.py")))
                 + sorted(_glob.glob(os.path.join(BASE, "ripper", "gui", "*.py"))))
        for f in files:
            tree = ast.parse(open(f, encoding="utf-8-sig").read())
            short = os.path.relpath(f, BASE)
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name == "__setattr__":
                    self.fail("%s defines a module-level __setattr__ again" % short)
                if isinstance(node, ast.Assign):
                    for tgt in node.targets:
                        for n in ast.walk(tgt):
                            if isinstance(n, ast.Attribute) and n.attr == "__class__":
                                self.fail("%s swaps a module's __class__ at module level" % short)
                            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) \
                                    and n.value.id in ("ripper", "sys"):
                                self.fail("%s writes into another module's namespace at "
                                          "module level: %s" % (short, ast.unparse(n)))
                # writes through ripper.<mod>.<name> = ... inside functions are fine
                # (setters own their one flag); only module-level execution counts.

    def test_path_constants_match_the_pre_split_values(self):
        # The split moved the path constants into ripper/paths.py (and a few
        # into jobs/sites): every file/folder constant must still resolve to
        # exactly the same path it had on pre-split main (fc58dfd) - i.e. off
        # the folder that contains royalripper.py, not the ripper package
        # folder. Also checks the frozen-exe shape (_base_dir's frozen branch
        # is byte-identical to the pre-split one).
        import ast
        import inspect
        import subprocess
        try:
            p = subprocess.run(["git", "show", "fc58dfd:royalripper.py"],
                               capture_output=True, cwd=BASE, timeout=30, creationflags=_NO_WINDOW)
        except OSError:
            self.skipTest("git not available")
        if p.returncode != 0:
            self.skipTest("pre-split commit fc58dfd not available: %s"
                          % p.stderr.decode("utf-8", "replace").strip())
        old = ast.parse(p.stdout.decode("utf-8-sig"))

        def join_roots(node):
            # "os.path.join(BASE_DIR|BIN_DIR, 'lit', ...)" -> ("BASE_DIR", ("bin", ...)) or None
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "join" and isinstance(node.func.value, ast.Attribute)
                    and node.func.value.attr == "path"):
                return None
            root, rest = node.args[0], node.args[1:]
            if isinstance(root, ast.Name) and root.id in ("BASE_DIR", "BIN_DIR") \
                    and all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in rest):
                return root.id, tuple(a.value for a in rest)
            return None

        old_paths = {}
        for node in old.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name):
                got = join_roots(node.value)
                if got:
                    old_paths[node.targets[0].id] = got
        self.assertTrue(len(old_paths) >= 12, "the pre-split scan found too few constants")

        # where does the current tree define each name? (any ripper module,
        # the gui package, or the main module)
        import ripper.jobs
        import ripper.sites
        homes = {}
        import glob as _glob
        for f in (sorted(_glob.glob(os.path.join(BASE, "ripper", "*.py")))
                  + sorted(_glob.glob(os.path.join(BASE, "ripper", "gui", "*.py")))
                  + [os.path.join(BASE, "royalripper.py")]):
            if not f.endswith("__init__.py"):
                homes[f] = ast.parse(open(f, encoding="utf-8").read())
        for name, (root, parts) in sorted(old_paths.items()):
            hit = None
            for hname, htree in homes.items():
                for node in htree.body:
                    if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                            and isinstance(node.targets[0], ast.Name) \
                            and node.targets[0].id == name:
                        hit = join_roots(node.value)
                        if hit:
                            break
                if hit:
                    break
            self.assertIsNotNone(hit, "%s disappeared from the split modules" % name)
            self.assertEqual(hit[0], root, "%s now roots off %s, pre-split was %s" % (name, hit[0], root))
            self.assertEqual(hit[1], parts, "%s's path parts changed" % name)
            val = None
            for modname in ("royalripper", "ripper", "ripper.paths", "ripper.logs",
                            "ripper.net", "ripper.tools", "ripper.sites", "ripper.nz",
                            "ripper.jobs", "ripper.library", "ripper.plugins",
                            "ripper.update", "ripper.checkup"):
                m = sys.modules.get(modname)
                if m is not None and hasattr(m, name):
                    val = getattr(m, name)
                    break
            self.assertEqual(val,
                             os.path.join(ripper.paths.BASE_DIR if root == "BASE_DIR"
                                          else ripper.paths.BIN_DIR, *parts),
                             "%s resolves to a different path than pre-split main" % name)
        # BASE_DIR itself: RR_BASE_DIR when the test bootstrap set it, else the
        # folder that contains royalripper.py
        self.assertEqual(ripper.paths.BASE_DIR,
                         os.environ.get("RR_BASE_DIR")
                         or os.path.dirname(os.path.abspath(sys.modules["royalripper"].__file__)),
                         "BASE_DIR must follow RR_BASE_DIR, else be the folder with royalripper.py")
        # the frozen branch is untouched: byte-identical to the pre-split code
        def frozen_branch(src):
            # only the frozen-exe branch: from the exe-dir line to the return
            lines = src.splitlines()
            a = next(n for n, l in enumerate(lines) if "sys.frozen" in l or '"frozen"' in l)
            a = next(n for n in range(a, len(lines)) if "sys.executable" in lines[n])
            z = next(n for n in range(a, len(lines)) if "return d" in lines[n])
            return [l.strip() for l in lines[a:z + 1] if l.strip() and not l.strip().startswith("#")]
        old_src = ast.get_source_segment(p.stdout.decode("utf-8"), next(
            n for n in old.body if isinstance(n, ast.FunctionDef) and n.name == "_base_dir")) or ""
        new_src = inspect.getsource(ripper.paths._base_dir)
        self.assertEqual(frozen_branch(old_src), frozen_branch(new_src),
                         "the frozen-exe branch of _base_dir changed")

    def test_every_lazy_import_resolves(self):
        # Every function-level (lazy) `from ripper.X import N` must have N defined at
        # module level of ripper.X. Found live in rehearsal (2026-12-15): install_extras
        # imported stamp_age/write_stamp from ripper.paths after step 14 moved them to
        # ripper.library - the import only fired in a background thread on a real
        # machine, invisible to the fresh-import gate, and killed the extras install.
        import ast
        def top_names(tree):
            names = set()
            for n in tree.body:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.add(n.name)
                elif isinstance(n, ast.Assign):
                    for t in n.targets:
                        for x in ast.walk(t):
                            if isinstance(x, ast.Name):
                                names.add(x.id)
                elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                    names.add(n.target.id)
                elif isinstance(n, (ast.Import, ast.ImportFrom)):
                    for a in n.names:
                        names.add((a.asname or a.name).split(".")[0])
                elif isinstance(n, (ast.If, ast.Try)):
                    for sub in ast.walk(n):
                        if isinstance(sub, (ast.Import, ast.ImportFrom)):
                            for a in sub.names:
                                names.add((a.asname or a.name).split(".")[0])
            return names
        mods = {}
        pkg = os.path.join(BASE, "ripper")
        for dirpath, dirnames, filenames in os.walk(pkg):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for fn in filenames:
                if fn.endswith(".py"):
                    rel = os.path.relpath(os.path.join(dirpath, fn), pkg).replace("\\", "/")
                    with open(os.path.join(dirpath, fn), encoding="utf-8") as f:
                        mods[rel] = top_names(ast.parse(f.read()))
        bad = []
        for rel, _names in sorted(mods.items()):
            with open(os.path.join(pkg, rel), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            top_imports = [n for n in tree.body if isinstance(n, ast.ImportFrom)]
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("ripper"):
                    if node in top_imports:
                        continue
                    target = node.module[len("ripper."):].replace(".", "/") + ".py"
                    if not target.endswith("/__init__.py") and target not in mods:
                        # a package import (from ripper.gui import ...) reads its __init__
                        target = target[:-3] + "/__init__.py"
                    if target == rel:  # the package's own __init__ (from ripper.gui import ...)
                        continue
                    self.assertIn(target, mods, "lazy import names an unknown module: %s -> %s" % (rel, target))
                    for a in node.names:
                        if a.name != "*" and a.name not in mods[target]:
                            bad.append("%s: from %s import %s" % (rel, node.module, a.name))
        # the same for lazy `from royalripper import N` inside the package: N must be a
        # top-level name of royalripper.py (found live in rehearsal: build_exe imported
        # _PYWIDEVINE_PINS from royalripper after the split moved it to ripper.jobs)
        with open(os.path.join(BASE, "royalripper.py"), encoding="utf-8") as f:
            rr_names = top_names(ast.parse(f.read()))
        for rel, _names in sorted(mods.items()):
            with open(os.path.join(pkg, rel), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "royalripper":
                    if node in [n for n in tree.body if isinstance(n, ast.ImportFrom)]:
                        continue
                    for a in node.names:
                        if a.name != "*" and a.name not in rr_names:
                            bad.append("%s: from royalripper import %s" % (rel, a.name))
        self.assertEqual(bad, [], "lazy imports that don't resolve: %s" % bad)

    def test_r1_names_live_in_royalripper_with_pre_split_text(self):
        # R1 (the split rule): the protected route's shared pieces stay defined in
        # royalripper.py and in NO ripper module, and each one's source text must be
        # byte-identical to the pre-split main (fc58dfd). Found live in the rehearsal
        # (2026-12-15): step 14 had moved _PYWIDEVINE_PINS into ripper.jobs, which
        # broke build_exe's lazy import and left every exe rebuild failed.
        import ast
        import subprocess
        R1_NAMES = ("nz_prot_pssh", "_tvnz_licence_headers", "tvnz_authorize",
                    "tvnz_resolve", "threenow_resolve", "nz_resolve",
                    "_PYWIDEVINE_PINS", "clean_cdm_temp")
        try:
            p = subprocess.run(["git", "show", "fc58dfd:royalripper.py"],
                               capture_output=True, cwd=BASE, timeout=30, creationflags=_NO_WINDOW)
        except OSError:
            self.skipTest("git not available")
        if p.returncode != 0:
            self.skipTest("pre-split commit fc58dfd not available: %s"
                          % p.stderr.decode("utf-8", "replace").strip())

        def named_defs(tree, src):
            # top-level def / single-target assignment -> normalized source segment
            out = {}
            lines = src.splitlines()
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    name = node.name
                    span = (node.lineno - 1, node.end_lineno)
                elif isinstance(node, ast.Assign) and len(node.targets) == 1 \
                        and isinstance(node.targets[0], ast.Name):
                    name = node.targets[0].id
                    span = (node.lineno - 1, node.end_lineno)
                else:
                    continue
                if name in R1_NAMES:
                    seg = "\n".join(l.rstrip() for l in lines[span[0]:span[1]])
                    out[name] = seg
            return out

        old_src = p.stdout.decode("utf-8-sig")
        old_defs = named_defs(ast.parse(old_src), old_src)
        with open(os.path.join(BASE, "royalripper.py"), encoding="utf-8") as f:
            new_src = f.read()
        new_defs = named_defs(ast.parse(new_src), new_src)
        for name in R1_NAMES:
            self.assertIn(name, new_defs,
                          "R1 name %s is no longer defined in royalripper.py" % name)
            self.assertIn(name, old_defs,
                          "R1 name %s isn't defined at top level of pre-split fc58dfd" % name)
            self.assertEqual(new_defs[name], old_defs[name],
                             "R1 name %s's source text drifted from pre-split fc58dfd" % name)
        # and no ripper module may define any of them (an import from royalripper is fine)
        import glob as _glob
        for f in (sorted(_glob.glob(os.path.join(BASE, "ripper", "*.py")))
                  + sorted(_glob.glob(os.path.join(BASE, "ripper", "gui", "*.py")))):
            with open(f, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                        and node.name in R1_NAMES:
                    self.fail("R1 name %s defined again in %s" % (node.name, f))
                if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                        and isinstance(node.targets[0], ast.Name) \
                        and node.targets[0].id in R1_NAMES:
                    self.fail("R1 name %s defined again in %s" % (node.targets[0].id, f))

    def test_the_manifest_lists_every_ripper_module(self):
        # ripper/MANIFEST.txt must name exactly the ripper/*.py files in the tree
        # (plus itself): a new module without a MANIFEST line would be deleted by
        # the startup prune on the user's PC the moment this version installs.
        manifest = os.path.join(BASE, "ripper", "MANIFEST.txt")
        with open(manifest, encoding="utf-8") as f:
            listed = {l.strip().replace("\\", "/") for l in f
                      if l.strip() and not l.strip().startswith("#")}
        actual = set()
        pkg = os.path.join(BASE, "ripper")
        for dirpath, dirnames, filenames in os.walk(pkg):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]  # runtime artifacts, not shipped
            for fn in filenames:
                actual.add(os.path.relpath(os.path.join(dirpath, fn), pkg).replace("\\", "/"))
        self.assertEqual(listed, actual, "ripper/MANIFEST.txt drifted from the tree")

    def test_rr_patch_targets_exist(self):
        # Every rr.NAME the tests rebind must exist on the royalripper module and
        # still be owned by it - a name that only sits there as a re-export of a
        # ripper module has to be patched as ripper.<module>.NAME instead.
        # (step 13: the tests live in tests/suite_*.py now - scan all of them)
        src = ""
        for path in sorted(glob.glob(os.path.join(BASE, "tests", "suite_*.py"))):
            with open(path, encoding="utf-8") as f:
                src += f.read()
        names = set(re.findall(r"\brr\.(\w+)\s*=", src))
        names |= set(re.findall(r'setattr\(rr, "(\w+)"', src))
        names |= set(re.findall(r'\._patch\("(\w+)"', src))
        for tup in re.findall(r"zip\(\((.*?)\)", src, re.S):
            names |= set(re.findall(r'"(\w+)"', tup))
        self.assertTrue(names, "the scan found no patch targets")
        for name in sorted(names):
            mod, _, attr = name.rpartition(".")
            if mod:
                obj = getattr(ripper, mod)
                self.assertTrue(hasattr(obj, attr), "patch target missing: rr.%s" % name)
                val = getattr(obj, attr)
            else:
                # a bare name is patched on every module that carries it (_holders
                # style) - it only has to exist somewhere in the split tree
                holders = [m for mn, m in sys.modules.items()
                           if (mn == "royalripper" or mn == "ripper"
                               or mn.startswith("ripper.")) and hasattr(m, attr)]
                self.assertTrue(holders, "patch target missing: rr.%s" % name)
                val = getattr(holders[0], attr)
            if callable(val) and not isinstance(val, type) and hasattr(rr, attr):
                homes = ("royalripper", "__main__") + tuple(
                    "ripper." + m for m in ("paths", "logs", "net", "tools", "sites", "nz",
                                            "jobs", "library", "plugins",
                                            "update", "checkup"))
                self.assertIn(getattr(val, "__module__", ""), homes,
                              "rr.%s is a re-export now - patch ripper.<module>.%s" % (name, name))

class OpenUrlTests(unittest.TestCase):
    """The Windows default-browser reader behind every clickable link in the GUI."""

    class _FakeWinreg:
        HKEY_CURRENT_USER, HKEY_CLASSES_ROOT = "hkcu", "hkcr"
        ERROR = OSError(2, "not found")

        def __init__(self, progid="FirefoxURL-TEST", command='"C:\\brw.exe" -osint -url "%1"'):
            self.progid, self.command = progid, command

        class _Key:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def OpenKey(self, root, path):
            if root == self.HKEY_CURRENT_USER and path.endswith("UserChoice") and self.progid:
                return self._Key()
            raise self.ERROR

        def QueryValueEx(self, key, name):
            if name == "ProgId":
                return (self.progid, 1)
            raise self.ERROR

        def QueryValue(self, root, path):
            if root == self.HKEY_CLASSES_ROOT and path == self.progid + r"\shell\open\command":
                return self.command
            raise self.ERROR

    def run_open(self, winreg=None, firefox=None, popen=None, url="https://example.com/bug", is_win=True):
        """Drive ripper.tools.open_url with a fake registry, Firefox and process spawner."""
        popen_calls = []

        def default_popen(*a, **k):
            popen_calls.append(a)
            return True

        class FakeSubprocess:
            DEVNULL = -3
            Popen = staticmethod(popen or default_popen)

        class FakeWebbrowser:
            open = staticmethod(lambda u: popen_calls.append(("webbrowser", u)) or True)

        saved = (ripper.sites.firefox_exe, ripper.tools.subprocess, ripper.tools.webbrowser, ripper.tools.IS_WIN)
        self.addCleanup(setattr, ripper.sites, "firefox_exe", saved[0])
        self.addCleanup(setattr, ripper.tools, "subprocess", saved[1])
        self.addCleanup(setattr, ripper.tools, "webbrowser", saved[2])
        self.addCleanup(setattr, ripper.tools, "IS_WIN", saved[3])
        ripper.sites.firefox_exe = lambda: firefox
        ripper.tools.subprocess = FakeSubprocess()
        ripper.tools.webbrowser = FakeWebbrowser()
        ripper.tools.IS_WIN = is_win
        if winreg is not None:
            sys.modules["_rr_fake_winreg"] = winreg
            self.addCleanup(sys.modules.pop, "_rr_fake_winreg", None)
            real_import = builtins.__import__

            def fake_import(name, *a, **k):
                if name == "winreg":
                    return winreg
                return real_import(name, *a, **k)
            builtins.__import__ = fake_import
            self.addCleanup(setattr, builtins, "__import__", real_import)
        return ripper.tools.open_url(url), popen_calls

    def test_uses_the_registered_default_browser_with_the_url(self):
        ok, calls = self.run_open(winreg=self._FakeWinreg())
        self.assertTrue(ok)
        self.assertEqual(calls[0][0], '"C:\\brw.exe" -osint -url "https://example.com/bug"')

    def test_command_without_placeholder_gets_the_url_appended(self):
        ok, calls = self.run_open(winreg=self._FakeWinreg(command="C:\\brw.exe"))
        self.assertTrue(ok)
        self.assertEqual(calls[0][0], 'C:\\brw.exe "https://example.com/bug"')

    def test_falls_back_to_firefox_when_the_registry_is_empty(self):
        ok, calls = self.run_open(winreg=self._FakeWinreg(progid=""), firefox="C:\\ff.exe")
        self.assertTrue(ok)
        self.assertEqual(calls[0][0], ["C:\\ff.exe", "https://example.com/bug"])

    def test_falls_back_to_firefox_when_the_registered_command_fails_to_start(self):
        calls = []

        def failing_popen(*a, **k):
            calls.append(a)
            raise OSError("broken association")

        ok, _ = self.run_open(winreg=self._FakeWinreg(), firefox="C:\\ff.exe", popen=failing_popen)
        self.assertTrue(ok)
        self.assertEqual(calls[0][0], '"C:\\brw.exe" -osint -url "https://example.com/bug"')
        self.assertEqual(calls[1][0], ["C:\\ff.exe", "https://example.com/bug"])

    def test_webbrowser_is_the_last_resort(self):
        ok, calls = self.run_open(winreg=None, firefox=None, is_win=False)
        self.assertTrue(ok)
        self.assertEqual(calls, [("webbrowser", "https://example.com/bug")])

class ScaleMathTests(unittest.TestCase):
    """The display-scaling maths (no window needed): design pixels x Windows' DPI scale
    x the display's resolution, clamped to [0.75, 2.0] for the UI and 94%/90% for windows."""

    def test_reference_points(self):
        # 1080p at 100%: design pixels are already right
        self.assertEqual(ripper.gui.window._scale_for(1.0, 1080), 1.0)
        # a 3200x2000 laptop panel at 200%: capped at 2x
        self.assertEqual(ripper.gui.window._scale_for(2.0, 2000), 2.0)
        # a 1440p desktop at 125%: both factors apply
        self.assertAlmostEqual(ripper.gui.window._scale_for(1.25, 1440), 1.25 * 1440 / 1080)
        # a 4K panel at 100%: the resolution factor alone, capped at 1.5
        self.assertEqual(ripper.gui.window._scale_for(1.0, 2160), 1.5)

    def test_clamped_both_ends(self):
        self.assertEqual(ripper.gui.window._scale_for(0.25, 720), 0.75)   # tiny screen, tiny scale
        self.assertEqual(ripper.gui.window._scale_for(4.0, 4320), 2.0)    # never insane
        self.assertEqual(ripper.gui.window._scale_for(1.0, None), 1.0)    # unknown height: DPI only

    def test_any_resolution_lands_sensibly(self):
        # there is no table of known screens - the mapping is a smooth ratio, so odd
        # and extreme resolutions all land where the maths puts them
        for h, expect in ((480, 0.75), (576, 0.75), (600, 0.75), (720, 0.75), (768, 0.75),
                          (800, 0.75), (900, 0.83), (1024, 0.95), (1050, 0.97),
                          (1080, 1.0), (1200, 1.11), (1366, 1.26), (1440, 1.33),
                          (1600, 1.48), (2160, 1.5), (2880, 1.5), (4320, 1.5)):
            self.assertAlmostEqual(ripper.gui.window._scale_for(1.0, h), expect, places=2, msg=h)

    def test_monotonic_and_bounded_everywhere(self):
        # every DPI x every height: inside the clamps, and never shrinking as the
        # screen grows - the property any real resolution has to satisfy
        heights = sorted(set(range(240, 5001, 37))
                         | {480, 576, 600, 720, 768, 800, 900, 1024, 1050, 1080, 1200,
                            1366, 1440, 1600, 2160, 2880, 4320})
        for dpi in (0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 4.0):
            prev = None
            for h in heights:
                s = ripper.gui.window._scale_for(dpi, h)
                self.assertGreaterEqual(s, ripper.gui.window._SCALE_MIN, (dpi, h))
                self.assertLessEqual(s, ripper.gui.window._SCALE_MAX, (dpi, h))
                if prev is not None:
                    self.assertGreaterEqual(s, prev, (dpi, h))
                prev = s

    def test_nonsense_dpi_is_rejected(self):
        # remote-desktop / virtual display drivers can return 0 or garbage
        for bad in (0, 0.0, 0.3, 0.49, 4.01, 9.0, -1.5):
            self.assertFalse(ripper.gui.window._sane_dpi(bad), bad)
        for good in (1.0, 1.25, 1.5, 2.0, 2.5, 4.0):
            self.assertTrue(ripper.gui.window._sane_dpi(good), good)

    def test_total_detection_failure_still_scales_by_resolution(self):
        # every DPI source failed: dpi 1.0, and the screen's own resolution
        # still sizes the interface - the generic fallback
        self.assertEqual(ripper.gui.window.ui_scale(None, 2160, dpi=1.0), 1.5)   # 4K: readable
        self.assertEqual(ripper.gui.window.ui_scale(None, 720, dpi=1.0), 0.75)   # 720p: compact
        self.assertEqual(ripper.gui.window.ui_scale(None, 1080, dpi=1.0), 1.0)   # design screen

    def test_window_size_reference_points(self):
        # design size on a 1080p screen at 100%
        self.assertEqual(ripper.gui.window._window_size(1.0, 1920, 1080), (1100, 820))
        # the 3200x2000 @ 200% laptop: 2x, still inside the screen
        self.assertEqual(ripper.gui.window._window_size(2.0, 3200, 2000), (2200, 1640))

    def test_window_size_never_oversizes_or_inverts(self):
        for sw, sh in ((640, 480), (800, 600), (1280, 720), (1366, 768), (1920, 1080),
                       (2560, 1080), (2560, 1440), (3440, 1440), (3200, 2000),
                       (3840, 2160), (5120, 2880), (7680, 4320)):
            for scale in (0.75, 1.0, 1.25, 1.5, 2.0):
                w, h = ripper.gui.window._window_size(scale, sw, sh)
                self.assertLessEqual(w, int(sw * 0.94), (sw, sh, scale))
                self.assertLessEqual(h, int(sh * 0.90), (sw, sh, scale))
                self.assertGreater(w, 0)
                self.assertGreater(h, 0)

    def test_ui_scale_without_a_display(self):
        # dpi passed in, no root: pure maths, no Tk needed
        self.assertEqual(ripper.gui.window.ui_scale(None, 1080, dpi=1.0), 1.0)
        self.assertEqual(ripper.gui.window.ui_scale(None, 2000, dpi=2.0), 2.0)

    @unittest.skipUnless(rr.IS_WIN, "Windows registry")
    def test_registry_dpi_scale_reads_applied_dpi(self):
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop\WindowMetrics") as k:
                applied, _ = winreg.QueryValueEx(k, "AppliedDPI")
        except OSError:
            self.skipTest("no AppliedDPI value in the registry")
        self.assertAlmostEqual(ripper.gui.window._registry_dpi_scale(), applied / 96.0)


class ScalingDebugTests(unittest.TestCase):
    """The scaling diagnostic (F0-3, 1.4.2 sweep): a dev diagnostic that used to be
    written on every start - now only when the RR_SCALING_DEBUG env var is on."""

    def test_scaling_debug_only_when_the_env_var_is_on(self):
        w = SimpleNamespace(winfo_screenwidth=lambda: 1920, winfo_screenheight=lambda: 1080)
        d = tempfile.mkdtemp(prefix="scaling-")
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        self.addCleanup(os.environ.pop, "RR_SCALING_DEBUG", None)
        os.environ.pop("RR_SCALING_DEBUG", None)   # a normal start: no file at all
        ripper.gui.window.write_scaling_debug(d, w, 1920, 1080, 1.5, 2.0, 1100, 820)
        self.assertFalse(os.path.exists(os.path.join(d, "scaling_debug.txt")))
        os.environ["RR_SCALING_DEBUG"] = "1"       # debugging: the same lines as before
        ripper.gui.window.write_scaling_debug(d, w, 1920, 1080, 1.5, 2.0, 1100, 820)
        with open(os.path.join(d, "scaling_debug.txt"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("Royal Ripper scaling diagnostic", text)
        self.assertIn("python: %s" % sys.version.split()[0], text)
        self.assertIn("primary screen (winfo): 1920x1080", text)
        self.assertIn("window's monitor: 1920x1080", text)
        self.assertIn("window's monitor dpi scale: 1.500", text)
        self.assertIn("ui scale: 2.000", text)
        self.assertIn("window: 1100x820", text)

    def test_the_start_write_is_gated_not_unconditional(self):
        # the window's __init__ asks for the diagnostic only behind the env var; the
        # file name and the writing live in write_scaling_debug, not in the init path
        import inspect
        init = inspect.getsource(rr.App.__init__)
        self.assertIn('os.environ.get("RR_SCALING_DEBUG")', init)
        self.assertIn("write_scaling_debug(", init)
        self.assertLess(init.index('os.environ.get("RR_SCALING_DEBUG")'),
                        init.index("write_scaling_debug("))
        self.assertIn("scaling_debug.txt", inspect.getsource(ripper.gui.window.write_scaling_debug))

class LogNoiseTests(unittest.TestCase):
    def test_iview_hls_subtitle_warning_is_dropped(self):
        warning = ("WARNING: [abc.net.au:iview] Ignoring subtitle tracks found in the HLS manifest; "
                   "if any subtitle tracks are missing, please report this issue")
        self.assertTrue(ripper.logs.is_noisy_warning(warning))
        for kept in ("WARNING: Ignoring something else entirely", "ERROR: [iview] geo-blocked",
                     "Note: the site thinks this connection is outside Australia.",
                     "Ignoring subtitle tracks found in the DASH manifest"):
            self.assertFalse(ripper.logs.is_noisy_warning(kept))

    def test_the_firefox_cookies_version_warning_is_dropped(self):
        """Owner report: yt-dlp prints 'Possibly unsupported firefox cookies database
        version: 17' for Firefox's newer schema and loads the cookies anyway - it read
        as a fault. A real missing-database error must stay visible."""
        warning = ("WARNING: [firefox] Possibly unsupported firefox cookies database "
                   "version: 17")
        self.assertTrue(ripper.logs.is_noisy_warning(warning))
        for kept in ("ERROR: [firefox] could not find firefox cookies database in 'C:\\Users\\x'",
                     "WARNING: [chrome] failed to load cookies",
                     "ERROR: Unable to download webpage: <urlopen error timed out>"):
            self.assertFalse(ripper.logs.is_noisy_warning(kept))

class HardExitTests(unittest.TestCase):
    """hard_exit ends the process outright instead of winding Python down over
    the browser's live Widevine threads (a mid-CDM close wedged the normal
    shutdown, leaving a zombie that locked the work files and froze the queue)."""

    def test_hard_exit_ends_the_process_with_zero(self):
        seen = []
        with mock.patch.object(rr.os, "_exit", lambda code: seen.append(code)):
            rr.hard_exit()
        self.assertEqual(seen, [0])

class CloseAppTests(unittest.TestCase):
    """close_app = the window's close, with the queue saved first and every
    step guarded, so a close in the middle of a CDM download can't skip the
    queue save, hang on a kill, or leave a dead window behind."""

    @staticmethod
    def _app(calls, **over):
        app = SimpleNamespace(
            running=True,
            live_procs={"iid": SimpleNamespace(pid=1)},
            items={"iid": {"url": "https://x/v", "opts": {}, "status": "Working"}},
            stop_flag=False,
            save_settings=lambda: calls.append("settings"),
            _kill_all=lambda: calls.append("kill_all"),
            root=SimpleNamespace(destroy=lambda: calls.append("destroy")),
        )
        for k, v in over.items():
            setattr(app, k, v)
        return app

    def test_close_saves_first_then_kills_then_exits(self):
        calls = []
        app = self._app(calls)
        with mock.patch.object(ripper.gui, "save_queue", lambda items: calls.append("queue")), \
                mock.patch.object(ripper.gui, "kill_tree", lambda p: calls.append("kill_tree")), \
                mock.patch.object(rr, "hard_exit", lambda: calls.append("exit")):
            ripper.gui.close_app(app)
        self.assertEqual(calls[:4], ["settings", "queue", "kill_all", "kill_tree"])
        self.assertEqual(calls[-2:], ["destroy", "exit"])  # the hard exit is the last thing
        self.assertTrue(app.stop_flag)

    def test_a_raising_step_skips_nothing(self):
        calls = []

        def boom():
            raise RuntimeError("broken")

        app = self._app(calls, save_settings=boom, _kill_all=boom,
                        root=SimpleNamespace(destroy=lambda: calls.append("destroy")))
        with mock.patch.object(ripper.gui, "save_queue", lambda items: calls.append("queue")), \
                mock.patch.object(ripper.gui, "kill_tree", lambda p: calls.append("kill_tree")), \
                mock.patch.object(rr, "hard_exit", lambda: calls.append("exit")):
            ripper.gui.close_app(app)  # must not raise
        for step in ("queue", "kill_tree", "destroy", "exit"):
            self.assertIn(step, calls)

    def test_close_without_recordings_or_the_item_map_still_works(self):
        calls = []
        app = SimpleNamespace(running=False, stop_flag=False, items={},
                              save_settings=lambda: calls.append("settings"),
                              _kill_all=lambda: calls.append("kill_all"),
                              root=SimpleNamespace(destroy=lambda: calls.append("destroy")))
        # no live_procs attribute at all: the close must still save and hard-exit
        with mock.patch.object(ripper.gui, "save_queue", lambda items: calls.append("queue")), \
                mock.patch.object(ripper.gui, "kill_tree", lambda p: calls.append("kill_tree")), \
                mock.patch.object(rr, "hard_exit", lambda: calls.append("exit")):
            ripper.gui.close_app(app)
        self.assertEqual(calls[:2], ["settings", "queue"])
        self.assertEqual(calls[-1], "exit")

    def test_save_queue_turns_a_working_item_back_into_queued(self):
        d = tempfile.mkdtemp()
        try:
            qfile = os.path.join(d, "queue.json")
            with mock.patch.object(ripper.jobs, "QUEUE_FILE", qfile):
                ripper.jobs.save_queue([{"url": "https://x/v", "opts": {"quality": "Best"},
                                "status": "Working", "title": "T", "shown": "s"},
                               {"url": "https://x/2", "opts": {}, "status": "Done",
                                "title": "", "shown": ""}])
                with open(qfile, encoding="utf-8") as f:
                    saved = json.load(f)
            self.assertEqual([s["status"] for s in saved], ["Queued"])
        finally:
            shutil.rmtree(d, ignore_errors=True)

class NudgesTests(unittest.TestCase):
    """The small words that surface before something bites: how long the TVNZ+
    sign-in still has, and the save-drive heads-up before a queue starts."""

    def setUp(self):
        self._tokens = ripper.nz._tvnz_tokens

    def tearDown(self):
        ripper.nz._tvnz_tokens = self._tokens

    def test_the_signin_expiry_reads_in_plain_words(self):
        ripper.nz._tvnz_tokens = lambda: {"expiresAt": time.time() + 3 * 86400}
        self.assertEqual(ripper.nz.tvnz_signin_expires_text(), "about 3 days")
        ripper.nz._tvnz_tokens = lambda: {"expiresAt": time.time() + 3700}
        self.assertEqual(ripper.nz.tvnz_signin_expires_text(), "about 1 h")
        ripper.nz._tvnz_tokens = lambda: {"expiresAt": time.time() + 300}
        self.assertEqual(ripper.nz.tvnz_signin_expires_text(), "under 5 min")
        ripper.nz._tvnz_tokens = lambda: {}
        self.assertEqual(ripper.nz.tvnz_signin_expires_text(), "")
        ripper.nz._tvnz_tokens = lambda: {"expiresAt": time.time() - 10}
        self.assertEqual(ripper.nz.tvnz_signin_expires_text(), "")

    def test_the_checkup_tells_you_to_refresh_when_its_soon(self):
        real_sites, real_state = (ripper.checkup.SIGNIN_SITES, ripper.checkup.signin_state)
        ripper.checkup.SIGNIN_SITES = (("TVNZ+", "https://www.tvnz.co.nz/", "tvnz.co.nz"),)
        ripper.checkup.signin_state = lambda domain, pref, *a, **k: ("tvnz", "ready")
        ripper.checkup.tvnz_signin_expires_text = lambda: "about 1 h - sign in again to refresh it"
        try:
            states = ripper.checkup.checkup_signins()
        finally:
            ripper.checkup.SIGNIN_SITES, ripper.checkup.signin_state = real_sites, real_state
        self.assertTrue(any("runs out in about 1 h - sign in again to refresh it" in s
                            for s in states), states)

    def test_the_drive_note_appears_only_under_the_limit(self):
        self.assertIsNone(ripper.jobs.start_disk_note(400.0, 5.0))
        self.assertIsNone(ripper.jobs.start_disk_note(None, 5.0))
        self.assertIsNone(ripper.jobs.start_disk_note(2.0, 0))     # no minimum set
        note = ripper.jobs.start_disk_note(2.4, 5)
        self.assertIn("Only 2.4 GB free", note)
        self.assertIn("Start anyway?", note)

    def test_the_minimum_parses_loosely(self):
        self.assertEqual(ripper.jobs.disk_minimum_gb("5"), 5.0)
        self.assertEqual(ripper.jobs.disk_minimum_gb(""), 0)
        self.assertEqual(ripper.jobs.disk_minimum_gb("nonsense"), 0)
        self.assertEqual(ripper.jobs.disk_minimum_gb(None), 0)

class SubsExplainerTests(unittest.TestCase):
    """Phase 4: one plain-words caption under the subtitles checkboxes, updated when
    either toggles, and the same sentence as a line in the App checkup."""

    BOTH = "Subs go inside the video and as separate .srt files next to it"
    EMBED = ("Subs go inside the video only - some players (Windows Movies & TV) need the "
             "separate .srt files instead")
    SIDECAR = "Separate .srt files next to the video only"
    NONE = "No subtitles"

    def test_the_four_states_read_plainly(self):
        e = ripper.paths.subs_explainer
        self.assertEqual(e(True, True), self.BOTH)
        self.assertEqual(e(True, False), self.EMBED)
        self.assertEqual(e(False, True), self.SIDECAR)
        self.assertEqual(e(False, False), self.NONE)

    def test_the_grey_caption_follows_both_checkboxes(self):
        import inspect
        src = inspect.getsource(rr.App._build)
        self.assertIn("subs_explainer(self.v[\"subs\"].get(), self.v[\"sidesubs\"].get())", src)
        self.assertIn("self._subs_note = tk.StringVar", src)
        self.assertIn("ttk.Label(subs_box, textvariable=self._subs_note, foreground=\"#888\")", src)
        for key in ("subs", "sidesubs"):
            self.assertIn('self.v["%s"].trace_add("write"' % key, src)

    def test_the_checkup_carries_the_same_sentence(self):
        with mock.patch.object(ripper.checkup, "load_settings",
                               lambda: {"subs": False, "sidesubs": True}):
            self.assertEqual(ripper.checkup.checkup_subtitles(), ("OK", self.SIDECAR))
        with mock.patch.object(ripper.checkup, "load_settings", lambda: {}):
            self.assertEqual(ripper.checkup.checkup_subtitles(), ("OK", self.EMBED))
        titles = [t for t, _ in ripper.checkup.default_checkup_checks()]
        self.assertIn("Subtitles", titles)
        self.assertLess(titles.index("Subtitles"), titles.index("Updates"))


class CheckupTests(unittest.TestCase):
    """The app checkup: a read-only mechanic's report. Every check answers in
    plain words with an OK/NOTE/FIX verdict, one bad probe can't sink the
    report, and the copied text is scrubbed like a problem report."""

    TITLES = ("The download tools", "The optional tools", "The sign-ins", "The sites",
              "The NZ connection", "Room on the drive", "The download folder",
              "The settings file", "Subtitles", "Updates")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="checkup-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _patch(self, name, value):
        # dotted names patch the owner; bare names patch every module that
        # carries them, since the split imports helpers by value and any of
        # them may be the reader.
        targets = _patch_owners(name)
        saved = [(o, a, getattr(o, a)) for o, a in targets]
        self.addCleanup(lambda: [setattr(o, a, v) for o, a, v in saved])
        for o, a in targets:
            setattr(o, a, value)

    def test_a_report_composes_and_a_bad_check_cant_sink_it(self):
        def boom():
            raise RuntimeError("socket exploded")
        checks = (("Good", lambda: ("OK", "all fine")),
                  ("Sad", lambda: ("FIX", "it broke")),
                  ("Boom", boom))
        rows = ripper.checkup.app_checkup(checks)
        self.assertEqual([r[1] for r in rows], ["Good", "Sad", "Boom"])
        self.assertEqual(rows[0], ("OK", "Good", "all fine"))
        self.assertEqual(rows[1], ("FIX", "Sad", "it broke"))
        self.assertEqual(rows[2], ("FIX", "Boom", "the check itself didn't run (socket exploded)"))
        self.assertTrue(all(r[0] in ("OK", "NOTE", "FIX") for r in rows))

    def test_the_default_list_runs_end_to_end_with_fakes(self):
        self._patch("tool_path", lambda name: "X:\\bin\\%s.exe" % name)
        self._patch("subprocess", SimpleNamespace(run=lambda a, **kw: SimpleNamespace(
            returncode=0, stdout="1.2.3 (2026-12-01)", stderr="")))
        self._patch("tool_version", lambda name: "%s 1.2.3   (X:\\bin\\%s.exe)" % (name, name))
        self._patch("signin_state", lambda domain, pref=None, log=None: ("chrome", "ready"))
        self._patch("saved_login_usable", lambda site, log=None: True)
        self._patch("site_status", lambda target: ("fine", "answers quick"))
        self._patch("nz_connection_test",
                    lambda proxy=None: "The NZ connection works: 1.2.3.4 answers from New Zealand. "
                                       "TVNZ+ will play.")
        self._patch("load_settings", lambda: {"outdir": self.tmp, "min_free_gb": "5",
                                              "signin_browser": ""})
        self._patch("disk_free_gb", lambda path: 100.0)
        self._patch("check_app_update", lambda: None)
        self._patch("stamp_age", lambda path: 100.0)
        sfile = os.path.join(self.tmp, "settings.json")
        self._patch("SETTINGS_FILE", sfile)
        with open(sfile, "w", encoding="utf-8") as f:
            json.dump({"outdir": self.tmp}, f)
        rows = ripper.checkup.app_checkup()
        self.assertEqual([r[1] for r in rows], list(self.TITLES))
        self.assertTrue(all(r[0] in ("OK", "NOTE", "FIX") for r in rows))
        self.assertEqual(rows[0][0], "OK")            # the tools run
        self.assertIn("all four run", rows[0][2])
        self.assertEqual(rows[1][0], "OK")            # the optional tools are here
        self.assertEqual(rows[2][0], "OK")            # 6 of 6 signed in
        self.assertIn("6 of 6 signed in", rows[2][2])
        self.assertEqual(rows[3][0], "OK")            # the sites answer
        self.assertIn("all 7 answering fine", rows[3][2])
        self.assertEqual(rows[4][0], "OK")            # the NZ connection
        self.assertEqual(rows[6], ("OK", "The download folder", "takes writes"))
        self.assertEqual(rows[7], ("OK", "The settings file", "it reads"))
        self.assertEqual(rows[8][0:2], ("OK", "Subtitles"))
        self.assertIn("Subs go inside the video only", rows[8][2])
        self.assertEqual(os.listdir(self.tmp), ["settings.json"])  # the write probe tidied itself

    def test_every_probe_failing_still_produces_the_full_report(self):
        def dead(*a, **kw):
            raise RuntimeError("no machine")
        for name in ("tool_path", "tool_version", "signin_state", "saved_login_usable",
                     "site_status", "nz_connection_test", "load_settings", "check_app_update"):
            self._patch(name, dead)
        self._patch("disk_free_gb", dead)
        self._patch("SETTINGS_FILE", os.path.join(self.tmp, "gone.json"))
        rows = ripper.checkup.app_checkup()
        self.assertEqual([r[1] for r in rows], list(self.TITLES))  # every check still reports
        self.assertTrue(all(r[2] for r in rows))                   # each in plain words
        self.assertTrue(all(r[0] in ("OK", "NOTE", "FIX") for r in rows))
        self.assertTrue(any("the check itself didn't run" in r[2] for r in rows))
        self.assertEqual(rows[7], ("OK", "The settings file",
                                   "no settings file yet - the defaults are in use"))

    def test_the_copied_report_is_scrubbed(self):
        lines = [("OK", "The download tools", "ready for me@example.com at C:\\Users\\demo\\bin"),
                 ("NOTE", "The sites", "TVNZ+: rough (HTTP 403 at https://edge.x/i.mpd?token=%s)"
                  % ("T" * 40))]
        text = ripper.checkup.checkup_report_text(lines)
        self.assertNotIn("@example.com", text)
        self.assertIn("[email]", text)
        self.assertNotIn("demo", text)          # the Windows user name never rides along
        self.assertIn("[user]", text)
        self.assertNotIn("T" * 40, text)         # nor a query token
        self.assertIn("token=[removed]", text)
        for line in text.splitlines():
            self.assertTrue(line.startswith(("OK  ", "NOTE", "FIX ")), line)

    def test_the_writable_probe_takes_a_write_and_tidies_it(self):
        self._patch("load_settings", lambda: {"outdir": self.tmp, "min_free_gb": "5"})
        self.assertEqual(ripper.checkup.checkup_writable(), ("OK", "takes writes"))
        self.assertEqual(os.listdir(self.tmp), [])  # nothing written, the probe is spent
        gone = os.path.join(self.tmp, "nope")
        self._patch("load_settings", lambda: {"outdir": gone, "min_free_gb": "5"})
        self.assertEqual(ripper.checkup.checkup_writable(),
                         ("FIX", "%s doesn't exist (Settings > General)" % gone))

    def test_the_drive_check_says_room_plainly(self):
        self._patch("load_settings", lambda: {"outdir": self.tmp, "min_free_gb": "999999"})
        self.assertEqual(ripper.checkup.checkup_disk()[0], "FIX")
        self.assertIn("minimum", ripper.checkup.checkup_disk()[1])
        self._patch("load_settings", lambda: {"outdir": self.tmp, "min_free_gb": ""})
        self.assertEqual(ripper.checkup.checkup_disk()[0], "OK")
        self._patch("disk_free_gb", lambda path: None)
        self.assertEqual(ripper.checkup.checkup_disk(),
                         ("NOTE", "couldn't measure the drive under %s" % self.tmp))

    def test_the_settings_file_and_nz_checks_say_it_plainly(self):
        sfile = os.path.join(self.tmp, "settings.json")
        self._patch("SETTINGS_FILE", sfile)
        with open(sfile, "w", encoding="utf-8") as f:
            json.dump({"outdir": self.tmp}, f)
        self.assertEqual(ripper.checkup.checkup_settings_file(), ("OK", "it reads"))
        with open(sfile, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(ripper.checkup.checkup_settings_file()[0], "FIX")
        self.assertIn("running on its defaults", ripper.checkup.checkup_settings_file()[1])
        os.remove(sfile)
        self.assertEqual(ripper.checkup.checkup_settings_file(),
                         ("OK", "no settings file yet - the defaults are in use"))
        self._patch("nz_connection_test", lambda proxy=None: "The NZ connection works: 1.2.3.4 "
                                                             "answers from New Zealand. TVNZ+ will play.")
        self.assertEqual(ripper.checkup.checkup_nz()[0], "OK")
        self._patch("nz_connection_test", lambda proxy=None: "The NZ connection answers from AU "
                                                             "(1.2.3.4), not New Zealand - TVNZ+ will still refuse.")
        self.assertEqual(ripper.checkup.checkup_nz()[0], "NOTE")
        self._patch("nz_connection_test", lambda proxy=None: "The NZ connection didn't work "
                                                             "(timed out). Check the proxy address.")
        self.assertEqual(ripper.checkup.checkup_nz()[0], "FIX")

    def test_the_menu_offers_it_and_the_report_stays_read_only(self):
        src = _rr_src()
        self.assertIn('label="App checkup ..."', src)
        self.assertLess(src.index('label="App checkup ..."'), src.index('label="Check the installation"'))
        self.assertIn("rows = app_checkup()", src)  # the dialog runs the read-only checks
        self.assertIn("self.root.clipboard_append(checkup_report_text(lines))", src)
        self.assertIn("command=self.install_check", src)  # the repair door stays its own item

class ExplainRowTests(unittest.TestCase):
    """'Why is it doing this?': every phase the queue rows show has plain words,
    an unknown phrase falls back honestly, and the item's own log lines ride
    along - the worker's live log while it runs, the final one when it's done."""

    KNOWN = ("Queued", "Starting", "Working", "Reading page", "Reading protected stream",
             "Choosing streams", "Reading the stream list", "Starting the download",
             "Downloading", "Downloading (browser DRM)", "Signing the licence",
             "Waiting for the licence server", "Getting keys", "Keys granted",
             "Decrypting", "Retrying", "Waiting for the CDN", "Getting subs",
             "Muxing", "Verifying", "Finding the stream", "Recording", "Scheduled",
             "Merging segments", "Finishing", "Waiting - drive low on space",
             "Waiting - save folder missing",
             "Finding the season", "Finding seasons", "Finding episodes",
             "Downloading video 3/230", "Downloading audio 12/457",
             "Crawling segments video 3/230", "Crawling segments audio 12/457",
             "Waiting for the site to settle (try 2)", "Recording 5/30 min",
             "Encoding 40% (2/3)",
             "Done \u2713", "Done \u2713 (decode-verified)",
             "Done \u2713 - the site's copy is identical; kept the copy you had",
             "Failed", "Stopped", "Skipped (archive)", "Skipped (filter)")

    def test_every_phase_the_rows_show_maps(self):
        for text in self.KNOWN:
            words = ripper.jobs.phase_explain(text)
            self.assertTrue(words, "no plain words for %r" % text)
            self.assertNotIn("None", words)  # honest paragraphs, not placeholders

    def test_an_unknown_phrase_falls_back_honestly(self):
        self.assertIsNone(ripper.jobs.phase_explain("Mystery phase"))
        self.assertIsNone(ripper.jobs.phase_explain(""))
        para, _lines = ripper.jobs.explain_row_text("Mystery", "Mystery phase", [])
        self.assertIn("Mystery phase", para)  # the raw text, named as-is
        self.assertIn("log", para.lower())
        # an unknown row text with a known state word still gets real words
        para, _lines = ripper.jobs.explain_row_text("Working", "Mystery phase", [])
        self.assertIn("running", para)

    def test_a_failed_row_explains_via_its_state_word(self):
        """Failed rows show free-text reasons ('HTTP Error 404 - ...'), which no
        table entry matches - the item's own state word carries the answer."""
        para, _lines = ripper.jobs.explain_row_text("Failed", "HTTP Error 404 - double-click "
                                           "for a report", [])
        self.assertIn("Retry", para)
        self.assertNotIn("404", para)

    def test_the_log_tail_is_the_items_own_lines(self):
        para, lines = ripper.jobs.explain_row_text("Working", "Downloading video 3/230",
                                          ["old line", "12:00:01  segment 3 done"])
        self.assertIn("segments are coming down", para)
        self.assertEqual(lines, ["old line", "12:00:01  segment 3 done"])
        big = ["line %d" % n for n in range(50)]
        _para, tail = ripper.jobs.explain_row_text("Working", "Downloading", big)
        self.assertEqual(tail, big[-30:])  # the freshest 30, not the first
        self.assertEqual(ripper.jobs.explain_row_text("Queued", "Queued", None)[1], [])

    def test_the_menu_offers_it_always_enabled(self):
        src = _rr_src()
        self.assertIn('label="Why is it doing this?"', src)
        menu_at = src.index('label="Why is it doing this?"')
        self.assertNotIn("state=", src[menu_at:menu_at + 120])  # never greyed out
        self.assertIn('item["log"] = self.item_log  # live: the row menu reads it '
                      "while it runs", src)  # running rows read the worker's live log

class SiteStatusTests(unittest.TestCase):
    """The site status panel: each service asked politely (one cheap probe, the
    same kinds the weather-aware retries use), with TVNZ+'s NZ connection asked
    too - the tunnel is the usual culprit there."""

    def setUp(self):
        saved = ripper.nz._NZ_PROXY[0]
        self.addCleanup(ripper.nz._NZ_PROXY.__setitem__, 0, saved)

    def _probe(self, results):
        calls = []

        def probe(url, kind="site", timeout=20):
            calls.append((url, kind))
            return results.pop(0)
        self.addCleanup(setattr, ripper.jobs, "weather_probe", ripper.jobs.weather_probe)
        ripper.jobs.weather_probe = probe  # jobs reads its own binding - restore it, not rr's
        return calls

    def test_plain_verdicts_in_plain_words(self):
        ripper.nz._NZ_PROXY[0] = ""
        self._probe([(True, "HTTP 200"), (False, "HTTP 502"), (False, "timed out")])
        self.assertEqual(ripper.jobs.site_status(("9Now", "https://www.9now.com.au", "site")),
                         ("fine", "HTTP 200"))
        self.assertEqual(ripper.jobs.site_status(("SBS On Demand", "https://www.sbs.com.au", "site")),
                         ("rough right now", "HTTP 502"))
        self.assertEqual(ripper.jobs.site_status(("10", "https://10.com.au", "site")),
                         ("no answer", "timed out"))

    def test_tvnz_without_an_nz_connection_says_so(self):
        ripper.nz._NZ_PROXY[0] = ""
        self._probe([(True, "HTTP 200")])
        verdict, detail = ripper.jobs.site_status(("TVNZ+", ripper.nz.TVNZ_EV, "licence"))
        self.assertEqual(verdict, "fine")
        self.assertIn("no NZ connection set", detail)

    def test_tvnz_with_a_working_connection_reports_both(self):
        ripper.nz._NZ_PROXY[0] = "socks5://10.2.0.2:1"
        self._probe([(True, "HTTP 200")])
        self.addCleanup(setattr, ripper.jobs, "nz_connection_test", ripper.jobs.nz_connection_test)
        ripper.jobs.nz_connection_test = lambda: "The NZ connection works: 1.2.3.4 answers from New Zealand."
        self.assertEqual(ripper.jobs.site_status(("TVNZ+", ripper.nz.TVNZ_EV, "licence")),
                         ("fine", "HTTP 200 - the NZ connection checks out"))

    def test_tvnz_through_a_tunnel_in_the_wrong_country(self):
        ripper.nz._NZ_PROXY[0] = "socks5://10.2.0.2:1"
        self._probe([(True, "HTTP 200")])
        self.addCleanup(setattr, ripper.jobs, "nz_connection_test", ripper.jobs.nz_connection_test)
        ripper.jobs.nz_connection_test = lambda: "The NZ connection answers from AU (1.2.3.4), not New Zealand - TVNZ+ will still refuse."
        self.assertEqual(ripper.jobs.site_status(("TVNZ+", ripper.nz.TVNZ_EV, "licence"))[0], "rough right now")

    def test_tvnz_through_a_dead_tunnel(self):
        ripper.nz._NZ_PROXY[0] = "socks5://10.2.0.2:1"
        self._probe([(False, "timed out")])
        self.addCleanup(setattr, ripper.jobs, "nz_connection_test", ripper.jobs.nz_connection_test)
        ripper.jobs.nz_connection_test = lambda: "The NZ connection didn't work (timed out). Check the proxy address..."
        verdict, detail = ripper.jobs.site_status(("TVNZ+", ripper.nz.TVNZ_EV, "licence"))
        self.assertEqual((verdict, detail), ("no answer", ripper.jobs.nz_connection_test()))

    def test_every_supported_service_has_a_row(self):
        names = [t[0] for t in ripper.jobs.STATUS_TARGETS]
        for label, _, _ in ripper.sites.SIGNIN_SITES:
            self.assertIn(label, names)
        self.assertIn("ThreeNow", names)
        self.assertEqual(len(names), len(set(names)))

class SigninStateTests(unittest.TestCase):
    """One shared checker answers the sign-in dialog's Check and Check-all buttons and
    the Sign-in status dialog alike, browser preference included."""

    def test_tvnz_reports_harvested_tokens(self):
        saved = (ripper.nz.tvnz_signin_state, ripper.nz.tvnz_harvest_firefox, ripper.nz.tvnz_harvest_chromium)
        self.addCleanup(setattr, ripper.nz, "tvnz_signin_state", saved[0])
        self.addCleanup(setattr, ripper.nz, "tvnz_harvest_firefox", saved[1])
        self.addCleanup(setattr, ripper.nz, "tvnz_harvest_chromium", saved[2])
        asked = []
        ripper.nz.tvnz_signin_state = lambda: asked.append("state") or "idle"
        ripper.nz.tvnz_harvest_firefox = lambda log: asked.append("firefox") or {"token": "t"}
        ripper.nz.tvnz_harvest_chromium = lambda log: asked.append("chrome")
        self.assertEqual(ripper.sites.signin_state("tvnz.co.nz"), ("tvnz", "ready"))
        self.assertEqual(asked, ["state", "firefox"])  # firefox's tokens win, chrome never asked

    def test_tvnz_without_tokens_anywhere(self):
        saved = (ripper.nz.tvnz_signin_state, ripper.nz.tvnz_harvest_firefox, ripper.nz.tvnz_harvest_chromium)
        self.addCleanup(setattr, ripper.nz, "tvnz_signin_state", saved[0])
        self.addCleanup(setattr, ripper.nz, "tvnz_harvest_firefox", saved[1])
        self.addCleanup(setattr, ripper.nz, "tvnz_harvest_chromium", saved[2])
        ripper.nz.tvnz_signin_state = lambda: "idle"
        ripper.nz.tvnz_harvest_firefox = lambda log: None
        ripper.nz.tvnz_harvest_chromium = lambda log: None
        self.assertEqual(ripper.sites.signin_state("tvnz.co.nz"), ("tvnz", "no"))
        ripper.nz.tvnz_signin_state = lambda: "ready"  # tokens saved by an earlier harvest still count
        self.assertEqual(ripper.sites.signin_state("tvnz.co.nz"), ("tvnz", "ready"))

    def test_other_sites_go_through_the_browser_order(self):
        saved = ripper.sites.signin_browser
        self.addCleanup(setattr, ripper.sites, "signin_browser", saved)
        ripper.sites._FF_CACHE["sbs.com.au"] = (time.time(), "stale")
        seen = []
        ripper.sites.signin_browser = lambda domain, pref=None: seen.append((domain, pref)) or ("edge", "ready")
        self.assertEqual(ripper.sites.signin_state("sbs.com.au", "Edge"), ("edge", "ready"))
        self.assertEqual(seen, [("sbs.com.au", "Edge")])
        self.assertNotIn("sbs.com.au", ripper.sites._FF_CACHE)  # a stale cached verdict is dropped first

class ThreadHookTests(unittest.TestCase):
    """A crash in any worker thread reaches the log (scrubbed) and the status line -
    never silently lost (the startup extras thread died quietly once, 1.4.0 rehearsal)."""

    def test_worker_thread_crash_reaches_the_log(self):
        import threading as _threading
        import ripper.logs
        logged, status = [], []
        old_hook = _threading.excepthook
        self.addCleanup(setattr, _threading, "excepthook", old_hook)
        ripper.logs.install_thread_hooks(logged.append, status.append)
        def boom():
            raise RuntimeError("mail bob@example.com about it")
        t = _threading.Thread(target=boom, name="rr-test-worker")
        t.start()
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(logged), 1, "the worker's crash never reached the log")
        self.assertIn("rr-test-worker", logged[0])
        self.assertIn("RuntimeError", logged[0])
        self.assertIn("[email]", logged[0])          # the log path scrubs
        self.assertNotIn("bob@example.com", logged[0])
        self.assertEqual(status, ["A background step failed - see the log"])

    def test_frozen_exe_also_catches_the_main_thread(self):
        import sys as _sys
        import ripper.logs
        logged = []
        old_hook, old_frozen = _sys.excepthook, getattr(_sys, "frozen", False)
        self.addCleanup(setattr, _sys, "excepthook", old_hook)
        self.addCleanup(setattr, _sys, "frozen", old_frozen, )
        mock.patch.object(_sys, "frozen", True, create=True).start()
        self.addCleanup(mock.patch.stopall)
        ripper.logs.install_thread_hooks(logged.append)
        try:
            raise ValueError("main thread blew up")
        except ValueError:
            _sys.excepthook(*sys.exc_info())
        self.assertEqual(len(logged), 1)
        self.assertIn("[main]", logged[0])
        self.assertIn("main thread blew up", logged[0])


class CheckupSigninCookieTests(unittest.TestCase):
    """1.4.1: the checkup's sign-in lines own the cookie truth. Firefox gets a real copy
    test (the private copy deleted at once, its temp path never shown), Chromium browsers
    carry the same advice the download gives instead of a plain green - and only when the
    cookies setting actually points at that browser."""

    def _run(self, browser, cookie_browser, copy_result=None, made=None):
        saved = (ripper.checkup.SIGNIN_SITES, ripper.checkup.signin_state,
                 ripper.checkup.load_settings, ripper.checkup.firefox_cookie_copy)
        ripper.checkup.SIGNIN_SITES = (("ABC iView", "https://iview.abc.net.au", "abc.net.au"),)
        ripper.checkup.signin_state = lambda domain, pref, *a, **k: (browser, "ready")
        ripper.checkup.load_settings = lambda: {"cookies": cookie_browser}
        if copy_result is not None or made is not None:
            ripper.checkup.firefox_cookie_copy = lambda url: made.append(url) or copy_result
        else:
            ripper.checkup.firefox_cookie_copy = lambda url: (_ for _ in ()).throw(
                AssertionError("no copy test expected"))
        try:
            return ripper.checkup.checkup_signins()
        finally:
            (ripper.checkup.SIGNIN_SITES, ripper.checkup.signin_state,
             ripper.checkup.load_settings, ripper.checkup.firefox_cookie_copy) = saved

    def test_a_chromium_signin_carries_the_cookie_advice(self):
        states = self._run("chrome", "chrome")
        self.assertTrue(any("couldn't read Chrome's cookies" in s and ripper.paths.SIGNIN_HINT in s
                            for s in states), states)

    def test_firefox_is_copy_tested_and_the_copy_is_deleted_at_once(self):
        tmp = tempfile.mkdtemp(prefix="chkcopy-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        made = []
        states = self._run("firefox", "firefox", copy_result=tmp, made=made)
        self.assertEqual(made, ["https://iview.abc.net.au"])
        self.assertFalse(os.path.exists(tmp))    # the checkup's copy test deletes it at once
        self.assertTrue(any(": signed in (Firefox)" in s for s in states), states)

    def test_a_firefox_signin_whose_cookies_cant_be_copied_says_so(self):
        states = self._run("firefox", "firefox", copy_result=None, made=[])
        self.assertTrue(any("couldn't be copied just now" in s and ripper.paths.SIGNIN_HINT in s
                            for s in states), states)

    def test_plain_green_when_the_cookies_setting_points_elsewhere(self):
        self.assertTrue(any(s.endswith(": signed in (Chrome)") for s in self._run("chrome", "None")))
        self.assertTrue(any(s.endswith(": signed in (Firefox)") for s in self._run("firefox", "chrome")))


class _KeyRoot:
    """A root that records bind calls instead of binding anything."""

    def __init__(self):
        self.bound = []

    def bind(self, seq, fn):
        self.bound.append((seq, fn))


class KeyBindingsTests(unittest.TestCase):
    """Keyboard shortcuts (1.4.1 task 7): the six keys bind on the top window;
    Ctrl+V only pastes into the links box when no text box has the focus (an
    Entry or Text widget anywhere - links box, search boxes, dialog entries -
    keeps its own paste); Delete only removes queue rows while the queue list
    itself has the focus, and asks first when a selected row is still running
    (that row stays until it finishes, like the row menu's Remove); Ctrl+F
    jumps to History's search box; F5 checks the watch list; Ctrl+, opens
    Settings; and the help table lists the same keys plus the queue tree's
    own Ctrl+Up / Ctrl+Down moves."""

    def _app(self):
        logs = []
        tree = SimpleNamespace(selection=lambda: ["r1", "r2"])
        app = SimpleNamespace(
            logs=logs, log=logs.append,
            paste=lambda: logs.append("paste"),
            add_urls=lambda: logs.append("add"),
            watch_check=lambda: logs.append("watch"),
            settings_dialog=lambda: logs.append("settings"),
            remove_selected=lambda: logs.append("remove"),
            tree=tree,
            items={"r1": {"status": "Working"}, "r2": {"status": "Done"}},
            tabs=SimpleNamespace(select=lambda p: logs.append("tab")),
            history_page="history page",
            h_entry=SimpleNamespace(focus_set=lambda: logs.append("focus")),
            root=SimpleNamespace(focus_get=lambda: tree))  # the queue list, by default
        for m in ("install_keys", "_focused_text", "_key_paste", "_key_add", "_key_delete",
                  "_key_history_search", "_key_watch_check", "_key_settings"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        return app

    def _ask(self, yes=True):
        saved = ripper.gui.window.messagebox
        asked = []
        self.addCleanup(setattr, ripper.gui.window, "messagebox", saved)
        ripper.gui.window.messagebox = SimpleNamespace(
            askyesno=lambda *a, **k: asked.append(a) or yes)
        return asked

    def test_the_six_shortcuts_bind_on_the_window(self):
        app = self._app()
        root = _KeyRoot()
        app.install_keys(root)
        self.assertEqual([s for s, _f in root.bound],
                         ["<Control-v>", "<Control-Return>", "<Delete>",
                          "<Control-f>", "<F5>", "<Control-comma>"])
        self.assertEqual([f for _s, f in root.bound],
                         [app._key_paste, app._key_add, app._key_delete,
                          app._key_history_search, app._key_watch_check,
                          app._key_settings])
        app2 = self._app()
        app2.root = _KeyRoot()
        app2.install_keys()
        self.assertEqual(len(app2.root.bound), 6)  # no argument: the app's own window

    def test_ctrl_v_pastes_only_when_no_text_box_has_the_focus(self):
        app = self._app()
        app._key_paste()
        self.assertEqual(app.logs, ["paste"])
        app.logs.clear()
        # any text-entry kind keeps its own paste - the links box (Text), the
        # search boxes and every dialog's entries (TEntry/Entry), spinners,
        # comboboxes; the handler must not paste a second time on top of theirs
        for cls in ("Text", "TEntry", "Entry", "Spinbox", "TSpinbox", "TCombobox"):
            app.root.focus_get = lambda c=cls: SimpleNamespace(winfo_class=lambda: c)
            app._key_paste()
            self.assertEqual(app.logs, [], cls)
        app.root.focus_get = lambda: SimpleNamespace(winfo_class=lambda: "Treeview")
        app._key_paste()
        self.assertEqual(app.logs, ["paste"])      # a list is not a text box
        app.logs.clear()
        app.root.focus_get = lambda: SimpleNamespace(winfo_class=lambda: "Tk")
        app._key_paste()
        self.assertEqual(app.logs, ["paste"])      # nowhere in particular: the links box

    def test_delete_asks_first_when_a_selected_row_is_running(self):
        app = self._app()                          # focus on the queue list by default
        asked = self._ask(yes=False)
        app._key_delete()
        self.assertEqual(len(asked), 1)            # r1 is Working: it asks
        self.assertEqual(app.logs, [])             # the answer was no: nothing went
        self._ask(yes=True)
        app._key_delete()
        self.assertEqual(app.logs, ["remove"])
        app.logs.clear()
        app.items["r1"]["status"] = "Done"         # nothing running any more
        asked2 = self._ask(yes=False)
        app._key_delete()
        self.assertEqual(asked2, [])               # nothing running: no ask
        self.assertEqual(app.logs, ["remove"])

    def test_delete_only_acts_when_the_queue_list_itself_has_the_focus(self):
        app = self._app()
        asked = self._ask(yes=True)
        for cls in ("Text", "TEntry", "Entry", "TCombobox"):
            # a text box has the focus (links box, a search box, a dialog entry):
            # Delete keeps its normal text behaviour and the queue is never touched
            app.root.focus_get = lambda c=cls: SimpleNamespace(winfo_class=lambda: c)
            app._key_delete()
            self.assertEqual(app.logs, [], cls)
            self.assertEqual(asked, [], cls)
        app.root.focus_get = lambda: SimpleNamespace(winfo_class=lambda: "Treeview")
        app._key_delete()                          # another list (History, watch...)
        self.assertEqual(app.logs, [])
        self.assertEqual(asked, [])                # it never asked either
        app.root.focus_get = lambda: app.tree      # the queue list itself
        app._key_delete()
        self.assertEqual(app.logs, ["remove"])
        self.assertEqual(len(asked), 1)            # r1 is Working: asked once

    def test_ctrl_f_jumps_to_history_and_focuses_the_search_box(self):
        app = self._app()
        app._key_history_search()
        self.assertEqual(app.logs, ["tab", "focus"])
        app.logs.clear()
        app.history_page = None
        app._key_history_search()
        self.assertEqual(app.logs, [])             # nothing to jump to: harmless

    def test_f5_checks_the_watch_list_and_ctrl_comma_opens_settings(self):
        app = self._app()
        app._key_watch_check()
        app._key_settings()
        self.assertEqual(app.logs, ["watch", "settings"])

    def test_the_help_table_matches_the_keys_and_the_row_moves_stay(self):
        import inspect
        self.assertEqual([k for k, _d in ripper.gui.window.KEYHELP],
                         ["Ctrl+V", "Ctrl+Enter", "Delete", "Ctrl+F", "F5",
                          "Ctrl+,", "Ctrl+Up / Ctrl+Down"])
        self.assertEqual([k for _s, _n, k, _d in ripper.gui.window.KEYBINDS],
                         [k for k, _d in ripper.gui.window.KEYHELP][:6])
        for _seq, name, _k, _d in ripper.gui.window.KEYBINDS:
            self.assertTrue(callable(getattr(rr.App, name, None)), name)
        src = inspect.getsource(rr.App._build)
        self.assertIn("self.install_keys()", src)
        self.assertIn('add_cascade(label="Help"', src)
        self.assertIn("<Control-Up>", src)         # task 4's row moves stay on the tree
        self.assertIn("<Control-Down>", src)
        self.assertNotIn('self.tree.bind("<Delete>"', src)  # Delete asks first now


class _FakeTree:
    """A main-window table: columns, widths, headings, sort commands and movable rows."""

    def __init__(self, cols, rows=()):
        self._cols = list(cols)
        self.widths = {c: 100 for c in self._cols}
        self.heads = {c: c for c in self._cols}
        self.commands = {}
        self.rows = list(rows)
        self.cells = {}

    def __getitem__(self, key):
        return self._cols

    def column(self, cid, option=None, width=None):
        if width is not None:
            self.widths[cid] = width
            return ""
        return self.widths.get(cid)

    def heading(self, cid, option=None, text=None, command=None):
        if command is not None:
            self.commands[cid] = command
            return ""
        if text is not None:
            self.heads[cid] = text
            return ""
        return self.heads.get(cid, "")   # heading(cid, "text") reads the current text

    def get_children(self):
        return list(self.rows)

    def set(self, iid, col):
        return self.cells.get((iid, col), "")

    def move(self, iid, parent, index):
        self.rows.remove(iid)
        self.rows.insert(index, iid)


class _FakeRoot:
    """A window that records geometry() and answers the screen questions."""

    def __init__(self, sw=1920, sh=1080, mapped=True):
        self.geoms = []
        self.sw, self.sh, self.mapped = sw, sh, mapped

    def geometry(self, g=None):
        if g is not None:
            self.geoms.append(g)
            return ""
        return "1200x800+10+10"

    def winfo_width(self):
        return 1200 if self.mapped else 1

    def winfo_height(self):
        return 800 if self.mapped else 1

    def winfo_x(self):
        return 10

    def winfo_y(self):
        return 10

    def winfo_screenwidth(self):
        return self.sw

    def winfo_screenheight(self):
        return self.sh


class _FakeTabs:
    """A notebook that remembers what was picked and what is open."""

    def __init__(self, n=3):
        self.n = n
        self.current = 0
        self.picked = []

    def select(self, i=None):
        if i is None:
            return "tab%d" % self.current
        self.picked.append(i)
        self.current = i
        return i

    def index(self, tab_id):
        return int(str(tab_id)[3:])

    def tabs(self):
        return ["tab%d" % i for i in range(self.n)]


def _lvar(initial):
    box = {"v": initial}
    return SimpleNamespace(get=lambda b=box: b["v"], set=lambda nv, b=box: b.update(v=nv))


class LayoutTests(unittest.TestCase):
    """Remember the layout (1.4.1 task 8): the window's size and position come back
    (pulled on-screen when the monitor they were saved on is gone), every main-window
    table gets its column widths back, the tables that are not the queue sort by
    clicking a heading and come back sorted (and re-sort after a refill), the last
    open tab is remembered, and the layout setting survives a 1.4.0 file and a
    stray value."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="layout-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _app(self, screen=(1920, 1080), clamp=True):
        app = SimpleNamespace(
            root=_FakeRoot(*screen), tabs=_FakeTabs(),
            v={"layout": _lvar("{}")}, _sort_state={}, _sort_labels={},
            tree=_FakeTree(["title", "site"]),
            h_tree=_FakeTree(["when", "title", "site"], rows=("h1", "h2", "h3")))
        app.h_tree.cells = {("h1", "title"): "B", ("h2", "title"): "A", ("h3", "title"): "C",
                            ("h1", "when"): "2", ("h2", "when"): "1", ("h3", "when"): "3"}
        for m in ("_install_layout", "_install_sort", "_sort_tree", "_resort",
                  "_layout_screen", "_remember_layout", "_restore_layout"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        app._sort_key = rr.App._sort_key   # a staticmethod: carried as a plain function
        app._layout_screen = lambda px, py: (screen[0], screen[1], clamp)
        return app

    def test_the_clamp_pulls_a_window_back_where_it_can_be_seen(self):
        c = ripper.gui.window.clamped_geometry
        self.assertEqual(c(1200, 800, 300, 200, 1920, 1080), (1200, 800, 300, 200))
        self.assertEqual(c(1200, 800, 3000, 400, 1920, 1080), (1200, 800, 1820, 400))
        self.assertEqual(c(1200, 800, -800, 0, 1920, 1080), (1200, 800, -800, 0))
        self.assertEqual(c(1200, 800, -1500, 0, 1920, 1080), (1200, 800, -1100, 0))
        self.assertEqual(c(1200, 800, 0, 1500, 1920, 1080), (1200, 800, 0, 980))
        self.assertEqual(c(3400, 1200, 0, 0, 1920, 1080), (1920, 1080, 0, 0))
        self.assertEqual(c(1200, 800, 5000, 5000, 800, 600), (800, 600, 700, 500))

    def test_a_gone_monitor_is_clamped_and_a_real_one_is_trusted(self):
        app = self._app(clamp=True)   # no monitor over the saved spot: its monitor is gone
        app.v["layout"].set('{"win": "1200x800+3000+400"}')
        app._restore_layout()
        self.assertEqual(app.root.geoms, ["1200x800+1820+400"])
        app2 = self._app(clamp=False)  # a real monitor holds the spot: trusted as it is
        app2.v["layout"].set('{"win": "1200x800+3000+400"}')
        app2._restore_layout()
        self.assertEqual(app2.root.geoms, ["1200x800+3000+400"])

    def test_remember_gathers_the_window_the_tables_the_sort_and_the_tab(self):
        app = self._app()
        app._sort_state["history"] = ("title", True)
        app._remember_layout()
        got = json.loads(app.v["layout"].get())
        self.assertEqual(got["win"], "1200x800+10+10")
        self.assertEqual(set(got["cols"]), {"queue", "history"})
        self.assertEqual(got["cols"]["queue"], {"title": 100, "site": 100})
        self.assertEqual(got["sort"], {"history": ["title", True]})
        self.assertEqual(got["tab"], 0)
        # a save before the window is laid out (still 1px) keeps what the setting had
        app2 = self._app()
        app2.v["layout"].set('{"sort": {"history": ["when", false]}}')
        app2.root.mapped = False
        app2._remember_layout()
        got2 = json.loads(app2.v["layout"].get())
        self.assertNotIn("win", got2)
        self.assertEqual(got2["sort"], {"history": ["when", False]})
        self.assertEqual(set(got2["cols"]), {"queue", "history"})

    def test_restore_applies_widths_sort_and_tab_and_ignores_garbage(self):
        app = self._app()
        app._install_sort(app.h_tree, "history")
        app.v["layout"].set(json.dumps({
            "win": "1100x760+22+33",
            "cols": {"history": {"title": 250, "when": 90}, "queue": {"title": 300},
                     "junk": {"x": 5}},
            "sort": {"history": ["title", False], "junk": ["x", True]},
            "tab": 2}))
        app._restore_layout()
        self.assertEqual(app.root.geoms, ["1100x760+22+33"])   # a real monitor: trusted
        self.assertEqual(app.h_tree.widths["title"], 250)
        self.assertEqual(app.h_tree.widths["when"], 90)
        self.assertEqual(app.tree.widths["title"], 300)
        self.assertEqual(app.h_tree.rows, ["h2", "h1", "h3"])  # titles A, B, C ascending
        self.assertIn("\u25b4", app.h_tree.heads["title"])
        self.assertEqual(app.tabs.picked, [2])
        # every malformed piece is skipped, and a non-object layout does nothing
        app2 = self._app()
        app2.v["layout"].set(json.dumps({
            "win": "nonsense", "cols": {"history": "nope"},
            "sort": {"history": [1, 2, 3]}, "tab": "nine"}))
        app2._restore_layout()
        self.assertEqual(app2.root.geoms, [])
        self.assertEqual(app2.h_tree.rows, ["h1", "h2", "h3"])
        self.assertEqual(app2.tabs.picked, [])
        app2.v["layout"].set("[1,2]")
        app2._restore_layout()
        self.assertEqual(app2.root.geoms, [])

    def test_a_sort_click_sorts_then_flips_and_saves(self):
        app = self._app()
        saves = []
        app.save_settings_async = lambda: saves.append(1)  # heading clicks save off the Tk thread
        app._install_sort(app.h_tree, "history")
        app.h_tree.commands["title"]()               # first click: A to Z
        self.assertEqual(app.h_tree.rows, ["h2", "h1", "h3"])
        self.assertIn("\u25b4", app.h_tree.heads["title"])
        app.h_tree.commands["title"]()               # again: Z to A
        self.assertEqual(app.h_tree.rows, ["h3", "h1", "h2"])
        self.assertIn("\u25be", app.h_tree.heads["title"])
        app.h_tree.commands["when"]()                # another column: ascending again
        self.assertEqual(app.h_tree.rows, ["h2", "h1", "h3"])   # 1, 2, 3
        self.assertIn("\u25b4", app.h_tree.heads["when"])
        self.assertEqual(app.h_tree.heads["title"], "title")    # the other mark cleared
        self.assertEqual(app._sort_state["history"], ("when", False))
        self.assertEqual(saves, [1, 1, 1])           # every click is saved

    def test_the_sort_key_reads_numbers_as_numbers(self):
        self.assertEqual(rr.App._sort_key("1,234"), (0, 1234.0, ""))
        self.assertEqual(rr.App._sort_key(" 42 "), (0, 42.0, ""))
        self.assertEqual(rr.App._sort_key("Beta"), (1, 0.0, "beta"))
        self.assertEqual(rr.App._sort_key(""), (1, 0.0, ""))

    def test_refills_reapply_the_saved_sort(self):
        app = self._app()
        app._install_sort(app.h_tree, "history")
        app._sort_state["history"] = ("title", False)
        app._sort_tree(app.h_tree, "history", "title", False)
        self.assertEqual(app.h_tree.rows, ["h2", "h1", "h3"])
        app.h_tree.rows = ["h1", "h2", "h3"]         # a refill put the store order back
        app._resort("history")
        self.assertEqual(app.h_tree.rows, ["h2", "h1", "h3"])   # and the sort came back
        app._sort_state.pop("history")
        app.h_tree.rows = ["h1", "h2", "h3"]
        app._resort("history")
        self.assertEqual(app.h_tree.rows, ["h1", "h2", "h3"])   # nothing remembered: no-op

    def test_the_queue_keeps_its_widths_but_is_never_sorted(self):
        self.assertIn(("queue", "tree"), ripper.gui.window.LAYOUT_TABLES)
        self.assertEqual({name for name, _a in ripper.gui.window.SORT_TABLES},
                         {"history", "watch", "leaving", "plugins", "installed"})

    def test_restore_tells_the_display_recheck_where_the_window_now_sits(self):
        # the restore's own placement must not look like a move to _recheck_display,
        # or it re-fits the window over the size that was just put back
        app = self._app()
        app._display_state = ("old", 1.0)
        saved_at = ripper.gui.window._monitor_at
        saved_dpi = ripper.gui.window._monitor_dpi_scale
        self.addCleanup(setattr, ripper.gui.window, "_monitor_at", saved_at)
        self.addCleanup(setattr, ripper.gui.window, "_monitor_dpi_scale", saved_dpi)
        ripper.gui.window._monitor_at = lambda px, py: "MON2"
        ripper.gui.window._monitor_dpi_scale = lambda mon: 1.25
        app.v["layout"].set('{"win": "1200x800+3000+400"}')
        app._restore_layout()
        self.assertEqual(app._display_state, ("MON2", 1.25))
        app2 = self._app()                         # nothing remembered: no re-arm either
        app2._display_state = ("old", 1.0)
        app2._restore_layout()
        self.assertEqual(app2._display_state, ("old", 1.0))

    def test_the_layout_setting_survives_a_140_file_and_a_stray_value(self):
        p = os.path.join(self.tmp, "settings.json")
        saved = ripper.paths.SETTINGS_FILE
        self.addCleanup(setattr, ripper.paths, "SETTINGS_FILE", saved)
        ripper.paths.SETTINGS_FILE = p
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"mode": "Video", "cfg_ver": "2"}, f)      # a 1.4.0 file: no layout key
        self.assertEqual(ripper.paths.load_settings()["layout"], "{}")
        for stray in ("[1,2]", "{not json", 12, None):
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"layout": stray}, f)
            self.assertEqual(ripper.paths.load_settings()["layout"], "{}")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"layout": '{"tab": 1}'}, f)               # a good layout travels
        self.assertEqual(ripper.paths.load_settings()["layout"], '{"tab": 1}')


class _FakeBar:
    """The offer bar: records pack / pack_forget, so tests can see whether it shows."""

    def __init__(self):
        self.managed = None

    def pack(self, **kw):
        self.managed = "pack"

    def pack_forget(self):
        self.managed = None


class ClipboardOfferTests(unittest.TestCase):
    """Link on the clipboard (1.4.1 task 9), opt-in: with "Offer links I've copied"
    on, the window coming to the front offers a supported link that isn't queued or
    in the history in a slim bar - Add queues it the normal way, Pick episodes opens
    the picker, x says no for the rest of the session. The clipboard is only read:
    never logged, never stored, and nothing is added by itself."""

    def _app(self, clip="", offer=True, history=()):
        logs, stats, queued = [], [], []
        app = SimpleNamespace(
            logs=logs, log=logs.append, stats=stats,
            v={"clipboard_offer": _lvar(offer)},
            root=SimpleNamespace(clipboard_get=lambda: clip),
            clip_bar=_FakeBar(), _clip_offer_label=_lvar(""),
            _clip_bar_showing=None, _clip_declined=None,
            items={}, history=list(history),
            queued=queued,
            opts=lambda: {"outdir": "x", "quality": "1080p"},
            pick_clicked=lambda url: logs.append("pick %s" % url),
            _summary=lambda: stats.append("summary"))

        def _enqueue(url, o):               # the real one registers the row too
            queued.append((url, o))
            app.items["q%d" % len(queued)] = {"url": url, "status": "Queued"}

        app._enqueue = _enqueue
        for m in ("_on_focus_clip", "_clip_text", "_clip_link", "_link_known",
                  "_offer_clip", "_hide_clip_bar", "_clip_add", "_clip_pick", "_clip_dismiss"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        app._short_link = rr.App._short_link   # a staticmethod: carried as a plain function
        return app

    def test_off_by_default_and_off_means_nothing_happens(self):
        self.assertIs(ripper.paths.DEFAULTS["clipboard_offer"], False)
        app = self._app(offer=False, clip="https://www.sbs.com.au/show/x")
        app._on_focus_clip()
        self.assertEqual((app.clip_bar.managed, app._clip_offer_label.get()), (None, ""))
        self.assertEqual((app._clip_bar_showing, app._clip_declined), (None, None))
        self.assertEqual(app.logs, [])          # the clipboard was read, never logged

    def test_a_supported_link_is_offered_when_the_window_gains_focus(self):
        app = self._app(clip="https://www.sbs.com.au/show/x")
        app._on_focus_clip()
        self.assertEqual(app.clip_bar.managed, "pack")
        self.assertEqual(app._clip_offer_label.get(), "Add this link?  sbs.com.au/show/x")
        self.assertEqual(app._clip_bar_showing, "https://www.sbs.com.au/show/x")
        app._on_focus_clip()                    # the window loses and regains focus
        self.assertEqual(app.clip_bar.managed, "pack")   # still up, still the same link
        self.assertEqual(app._clip_bar_showing, "https://www.sbs.com.au/show/x")

    def test_the_matcher_takes_the_services_link_and_leaves_the_rest(self):
        f = rr.App._clip_link
        # a link inside copied prose comes out clean, punctuation and all
        self.assertEqual(f(None, 'Read this: https://www.sbs.com.au/show/x, it is good.'),
                         "https://www.sbs.com.au/show/x")
        # a bare host is taken like the links box takes it (https:// added)
        self.assertEqual(f(None, "www.sbs.com.au/show/x"), "https://www.sbs.com.au/show/x")
        self.assertEqual(f(None, "sbs.com.au"), "https://sbs.com.au")
        self.assertEqual(f(None, "https://www.sbs.com.au/show/x"), "https://www.sbs.com.au/show/x")
        self.assertEqual(f(None, "https://tubitv.com/movies/x"), "https://tubitv.com/movies/x")
        self.assertEqual(f(None, "tubitv.com/movies/x"), "https://tubitv.com/movies/x")
        # anything else stays alone
        self.assertEqual(f(None, "https://youtube.com/watch?v=1"), None)
        self.assertEqual(f(None, "https://vimeo.com/12345"), None)
        self.assertEqual(f(None, "just some words"), None)
        self.assertEqual(f(None, ""), None)

    def test_every_service_in_the_readme_table_is_supported(self):
        s = ripper.sites.supported_link
        for url in ("https://iview.abc.net.au/show/x",          # ABC iView
                    "https://10.com.au/show/x",                 # 10
                    "https://www.sbs.com.au/show/x",            # SBS On Demand
                    "https://7plus.com.au/x",                   # 7plus
                    "https://www.9now.com.au/x",                # 9Now
                    "https://www.tvnz.co.nz/shows/x",           # TVNZ+
                    "https://www.threenow.co.nz/shows/x"):      # ThreeNow
            self.assertTrue(s(url), url)
        for url in ("https://tubitv.com/movies/12345-x",        # Tubi, the README table's own forms
                    "https://tubitv.com/series/12345-x/season-1",
                    "https://www.tubitv.com/tv-shows/6789-y",
                    "https://tubitv.com/"):
            self.assertTrue(s(url), url)
        for url in ("https://www.abc.net.au/listen/programs/x",   # ABC Listen
                    "https://www.abc.net.au/kidslisten/shows/x",  # ABC Kids Listen
                    "https://iview.abc.net.au/channel/abckids",   # ABC Kids on iView
                    "https://iview.abc.net.au/category/entertains",  # ABC Entertains
                    "https://www.sbs.com.au/audio/podcast/x",     # SBS Audio
                    "https://www.sbs.com.au/language/other/en/podcast/y",
                    "https://feeds.megaphone.fm/show",            # podcast pages find_feed handles
                    "https://example.com/show/podcast.xml",
                    "https://example.com/episodes.rss",
                    "https://example.com/show/feed/",
                    "https://example.com/feed"):
            self.assertTrue(s(url), url)
        for url in ("https://www.youtube.com/watch?v=1",        # no nagging for ordinary sites
                    "https://www.youtube.com/feeds/videos.xml?channel_id=x",
                    "https://youtu.be/abc123",
                    "https://vimeo.com/12345",
                    "https://www.theguardian.com/australia-news/2026/dec/16/x",
                    "https://www.plutotv.example/live/x",
                    "not a url at all", ""):
            self.assertFalse(s(url), url)

    def test_the_bar_shows_a_short_link_not_the_whole_url(self):
        s = rr.App._short_link
        self.assertEqual(s("https://www.sbs.com.au/show/x"), "sbs.com.au/show/x")
        self.assertEqual(s("https://iview.abc.net.au/x"), "iview.abc.net.au/x")
        long_one = "https://www.sbs.com.au/show/" + "a" * 80
        self.assertEqual(s(long_one), "sbs.com.au/show/" + "a" * 41 + "...")
        self.assertLessEqual(len(s(long_one)), 60)

    def test_a_link_already_queued_or_in_history_is_not_offered(self):
        url = "https://www.sbs.com.au/show/x"
        app = self._app(clip=url)
        app.items = {"r1": {"url": url, "status": "Queued"}}
        app._on_focus_clip()
        self.assertEqual(app.clip_bar.managed, None)
        app.items = {"r1": {"url": url, "status": "Done"}}   # a finished row counts too
        app._on_focus_clip()
        self.assertEqual(app.clip_bar.managed, None)
        app.items = {}
        app.history = [{"url": url}]
        app._on_focus_clip()
        self.assertEqual(app.clip_bar.managed, None)
        app.root.clipboard_get = lambda: "https://www.sbs.com.au/show/other"
        app._on_focus_clip()                    # a different link is still offered
        self.assertEqual(app.clip_bar.managed, "pack")

    def test_x_says_no_for_this_session_and_a_new_copy_offers_again(self):
        app = self._app(clip="https://www.sbs.com.au/show/x")
        app._on_focus_clip()
        app._clip_dismiss()
        self.assertEqual((app.clip_bar.managed, app._clip_declined), (None, "https://www.sbs.com.au/show/x"))
        app._on_focus_clip()                    # same link: stays down
        self.assertEqual(app.clip_bar.managed, None)
        app.root.clipboard_get = lambda: "https://www.sbs.com.au/show/other"
        app._on_focus_clip()                    # a new copy: offered again
        self.assertEqual(app.clip_bar.managed, "pack")

    def test_add_queues_the_normal_way_and_never_logs_or_saves(self):
        app = self._app(clip="https://www.sbs.com.au/show/x")
        app._on_focus_clip()
        app._clip_add()
        self.assertEqual(app.queued, [("https://www.sbs.com.au/show/x",
                                       {"outdir": "x", "quality": "1080p"})])
        self.assertEqual(app.clip_bar.managed, None)
        self.assertEqual(app.logs, [])          # no log line carries the link
        self.assertEqual(app.stats, ["summary"])
        # the same dedupe the links box applies: a row already queued isn't doubled
        app._on_focus_clip()                    # it is in the queue now: no offer
        self.assertEqual(app.clip_bar.managed, None)
        app._clip_bar_showing = "https://www.sbs.com.au/show/x"
        app._clip_add()
        self.assertEqual(len(app.queued), 1)
        app._clip_bar_showing = None
        app._clip_add()                         # nothing on offer: nothing added
        self.assertEqual(len(app.queued), 1)

    def test_pick_episodes_uses_the_picker_and_wont_reoffer(self):
        app = self._app(clip="https://www.sbs.com.au/show/x")
        app._on_focus_clip()
        app._clip_pick()
        self.assertEqual(app.logs, ["pick https://www.sbs.com.au/show/x"])
        self.assertEqual(app.clip_bar.managed, None)
        self.assertEqual(app._clip_declined, "https://www.sbs.com.au/show/x")
        app._on_focus_clip()
        self.assertEqual(app.clip_bar.managed, None)     # not offered again this session

    def test_a_broken_or_absent_clipboard_is_quiet(self):
        import tkinter as tk
        app = self._app()
        app.root.clipboard_get = lambda: (_ for _ in ()).throw(tk.TclError("clipboard empty"))
        app._on_focus_clip()                    # nothing offered, nothing raised
        self.assertEqual(app.clip_bar.managed, None)
        app2 = self._app()
        app2.v = {}                             # the setting isn't there yet
        app2._on_focus_clip()
        self.assertEqual(app2.clip_bar.managed, None)

    def test_the_setting_survives_a_140_file_and_a_stray_value(self):
        p = os.path.join(tempfile.mkdtemp(prefix="cliplink-"), "settings.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(p), ignore_errors=True)
        saved = ripper.paths.SETTINGS_FILE
        self.addCleanup(setattr, ripper.paths, "SETTINGS_FILE", saved)
        ripper.paths.SETTINGS_FILE = p
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"mode": "Video", "cfg_ver": "2"}, f)      # a 1.4.0 file: no key
        self.assertIs(ripper.paths.load_settings()["clipboard_offer"], False)
        for stray in ("yes", 1, "true", None, []):
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"clipboard_offer": stray}, f)
            self.assertIs(ripper.paths.load_settings()["clipboard_offer"], False)
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"clipboard_offer": True}, f)              # a real yes survives
        self.assertIs(ripper.paths.load_settings()["clipboard_offer"], True)

    def test_the_bar_is_built_hidden_and_the_dialog_carries_the_checkbox(self):
        import inspect
        src = inspect.getsource(rr.App._build)
        self.assertIn("self.clip_bar = ttk.Frame", src)
        self.assertIn("<FocusIn>", src)                          # the focus hook
        self.assertIn('text="Add"', src)
        self.assertIn('text="Pick episodes"', src)
        self.assertIn('text="x"', src)
        dlg = inspect.getsource(ripper.gui.dialogs.DialogsMixin.settings_dialog)
        self.assertIn("Offer links I've copied", dlg)
        self.assertIn('self.v["clipboard_offer"]', dlg)


class FirstRunWizardTests(unittest.TestCase):
    """1.4.1 task 13: the 3-step first-run wizard. Shown only on a first start with no
    settings.json - main() asks first_run_needed() and schedules App.first_run_wizard;
    App's own construction never starts it, so tests and the smoke never see it at
    startup. An update keeps settings.json, so it never appears after one. Tools >
    Run setup again reopens it. The wizard window itself is built by the GUI smoke."""

    def test_first_run_needed_needs_no_settings_and_no_other_sign_of_use(self):
        d = tempfile.mkdtemp(prefix="wizard-")
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        names = ("SETTINGS_FILE", "ARCHIVE_FILE", "HISTORY_FILE", "WATCH_FILE", "QUEUE_FILE")
        saved = {k: getattr(ripper.paths, k) for k in names}
        for k in names:
            self.addCleanup(setattr, ripper.paths, k, saved[k])
            setattr(ripper.paths, k, os.path.join(d, k.lower() + ".dat"))
        self.assertTrue(ripper.paths.first_run_needed())        # nothing there: a first start
        for k in names:                                         # any one of them: an existing user
            p = getattr(ripper.paths, k)
            with open(p, "w", encoding="utf-8") as f:
                f.write("x")
            self.assertFalse(ripper.paths.first_run_needed(), k)
            os.remove(p)
        # an existing user who never saved settings (an archive or a watch list but no
        # settings.json) must not get the wizard after updating
        with open(ripper.paths.WATCH_FILE, "w", encoding="utf-8") as f:
            json.dump([{"url": "https://iview.abc.net.au/show/x", "name": "X"}], f)
        self.assertFalse(os.path.exists(ripper.paths.SETTINGS_FILE))
        self.assertFalse(ripper.paths.first_run_needed())
        with open(ripper.paths.ARCHIVE_FILE, "w", encoding="utf-8") as f:
            f.write("abc 123\n")
        os.remove(ripper.paths.WATCH_FILE)
        self.assertFalse(ripper.paths.first_run_needed())       # no settings, but an archive: existing

    def test_main_starts_the_wizard_only_on_a_first_run_and_never_from_app_init(self):
        import inspect
        src = inspect.getsource(rr.main)
        self.assertIn("app = App(root)", src)
        self.assertIn("if first_run_needed():", src)
        self.assertIn("root.after(120, app.first_run_wizard)", src)
        self.assertLess(src.index("if first_run_needed():"), src.index("root.mainloop()"))
        # App's construction and _build never start it: the smoke builds App directly
        for m in (rr.App.__init__, rr.App._build):
            self.assertNotIn("first_run_wizard(", inspect.getsource(m))
        # ... but _build wires Tools > Run setup again to it
        self.assertIn('label="Run setup again", command=self.first_run_wizard',
                      inspect.getsource(rr.App._build))
        self.assertIn("self.wizard_win = None", inspect.getsource(rr.App.__init__))

    def test_the_three_screens_have_the_promised_choices(self):
        import inspect
        d = ripper.gui.dialogs.DialogsMixin
        first = inspect.getsource(d.first_run_wizard)
        show = inspect.getsource(d._wizard_show)
        close = inspect.getsource(d._wizard_close)
        self.assertIn('text="Skip setup"', first)               # always in the wizard bar
        self.assertIn("self._wizard_show(0)", first)
        self.assertIn('text="Next >"', show)
        self.assertIn('text="< Back"', show)
        self.assertIn('text="Done"', show)
        self.assertIn('text="Test channels now"', show)
        self.assertIn("_wizard_close(\"test\")", show)
        self.assertIn("save_settings()", close)                 # closing writes settings.json
        self.assertIn("selftest_dialog", close)                 # Test channels now
        s1 = inspect.getsource(d._wizard_screen_save)
        self.assertIn('text="Simple names"', s1)
        self.assertIn('text="Show / Season folders"', s1)
        self.assertIn('value="Title"', s1)
        self.assertIn("variable=self.v[\"template\"]", s1)
        self.assertIn("SHOW_SEASON", s1)
        self.assertIn('textvariable=self.v["outdir"]', s1)
        self.assertIn('text="Browse ..."', s1)
        s2 = inspect.getsource(d._wizard_screen_signin)
        self.assertIn("SIGNIN_HINT", s2)                        # the one consistent sign-in message
        self.assertIn('text="Check my sign-ins"', s2)
        self.assertIn("signin_status_dialog", s2)
        self.assertIn("TVNZ+ signs you in with a code it emails you", s2)
        self.assertIn("10 needs your email and password instead", s2)
        s3 = inspect.getsource(d._wizard_screen_test)
        self.assertIn("Test channels now", show)               # the screen's action lives in the nav bar
        self.assertIn("testing the channels", s3 + close)

    def test_closing_saves_settings_and_test_channels_opens_the_channel_test(self):
        logs, made, tested = [], [], []

        class W:
            def destroy(self):
                made.append("destroyed")
        app = SimpleNamespace(wizard_win=W(), log=logs.append,
                              selftest_dialog=lambda: tested.append(1),
                              save_settings=lambda: made.append("saved"),
                              _wizard_body=object(), _wizard_nav=object(), _wizard_step=2)
        app._wizard_close = getattr(rr.App, "_wizard_close").__get__(app)
        app._wizard_close("skipped")
        self.assertEqual(made, ["saved", "destroyed"])          # settings.json is written: shown once
        self.assertIsNone(app.wizard_win)
        self.assertNotIn("_wizard_body", app.__dict__)
        self.assertIn("Setup skipped", logs[-1])
        self.assertEqual(tested, [])
        app.wizard_win = W()
        app._wizard_close("test")
        self.assertEqual(tested, [1])                           # Test channels now opens the channel test
        self.assertIn("testing the channels now", logs[-1])
        app.wizard_win = W()
        app._wizard_close("done")
        self.assertIn("Setup finished", logs[-1])
        app.wizard_win = W()
        app._wizard_close("closed")
        self.assertIn("Setup closed", logs[-1])


class SigninWordingTests(unittest.TestCase):
    """1.4.1 task 13 follow-up: one consistent sign-in message - the wizard's screen 2,
    the Sign in dialog, README's Signing in section and the cookie-fallback error /
    checkup text all say the same words, the old Chrome/Edge/Brave refusal claim is
    gone, and the TVNZ+ code and 10 email/password lines stay."""

    def test_the_message_text_is_the_agreed_one(self):
        self.assertEqual(ripper.paths.SIGNIN_HINT, (
            "Sign in to the sites in your browser. Firefox works most reliably; Chrome and Edge "
            "usually work too. If a sign-in isn't picked up, close the browser completely and try "
            "again, or use Firefox."))

    def test_wizard_and_signin_dialog_show_the_same_message(self):
        import inspect
        d = ripper.gui.dialogs.DialogsMixin
        for fn in (d._wizard_screen_signin, d.signin_dialog):
            src = inspect.getsource(fn)
            self.assertIn("SIGNIN_HINT", src)
            self.assertIn("TVNZ+ signs you in with a code it emails you", src)
            self.assertIn("10 needs your email and password", src)

    def test_error_checkup_and_queue_advice_use_the_same_message(self):
        h = ripper.paths.SIGNIN_HINT
        for err in ("ERROR: could not copy chrome cookie database",
                    "ERROR: failed to decrypt with dpapi",
                    "ERROR: Unable to open the cookies database",
                    "ERROR: failed to load cookies"):
            self.assertEqual(ripper.logs.friendly_error([err]), h)
        ck = ripper.checkup
        saved = (ck.SIGNIN_SITES, ck.signin_state, ck.load_settings,
                 ck.firefox_cookie_copy, ck.tvnz_signin_state)
        self.addCleanup(lambda: (setattr(ck, "SIGNIN_SITES", saved[0]), setattr(ck, "signin_state", saved[1]),
                                 setattr(ck, "load_settings", saved[2]),
                                 setattr(ck, "firefox_cookie_copy", saved[3]),
                                 setattr(ck, "tvnz_signin_state", saved[4])))
        ck.load_settings = lambda: {"cookies": "chrome"}
        ck.SIGNIN_SITES = (("ABC iView", "https://iview.abc.net.au", "abc.net.au"),)
        ck.signin_state = lambda domain, pref, *a, **k: ("chrome", "ready")
        _verdict, detail = ck.checkup_signins()
        self.assertIn(h, detail)
        ck.load_settings = lambda: {"cookies": "firefox"}
        ck.signin_state = lambda domain, pref, *a, **k: ("firefox", "ready")
        ck.firefox_cookie_copy = lambda url: None
        _verdict, detail = ck.checkup_signins()
        self.assertIn("couldn't be copied just now", detail)
        self.assertIn(h, detail)
        o = {"cookies": "None"}
        self.assertIn(h, ck.needs_account_hint("https://www.sbs.com.au/ondemand/video/1", o, None))
        ck.tvnz_signin_state = lambda: "no"
        tvnz = ck.needs_account_hint("https://www.tvnz.co.nz/player/tvepisode/x", o, None)
        self.assertIn(h, tvnz)
        self.assertIn("code TVNZ emails you", tvnz)
        # the queue's cookie-failure log carries the same message
        import inspect
        self.assertIn("SIGNIN_HINT", inspect.getsource(rr.App._run_ytdlp))

    def test_readme_signing_in_section_says_the_same_and_drops_the_old_claim(self):
        with open(os.path.join(BASE, "README.md"), encoding="utf-8") as f:
            text = f.read()
        flat = " ".join(text.split())
        self.assertIn(ripper.paths.SIGNIN_HINT, flat)
        self.assertNotIn("mostly refuse", flat)
        self.assertNotIn("Brave mostly", flat)
        self.assertNotIn("reads Firefox reliably", flat)
        self.assertIn("TVNZ+ signs you in with a code", flat)
        self.assertIn("10 can't use a browser sign-in", flat)
