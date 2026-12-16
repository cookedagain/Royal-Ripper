"""option preset tests (1.4.1 QoL task 6): the two shipped starters, the stored
JSON surviving a 1.4.0 settings file and a corrupted one, presets travelling in
the setup zip, and the dropdown's apply / save-as / rename / delete behaviour on
a fake app (no Tk, nothing real is written)."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from tests._common import (  # noqa: F401
    SimpleNamespace,
    _patch_owners,
    json,
    os,
    ripper,
    rr,
    shutil,
    tempfile,
    unittest,
)


def _var(initial):
    """A settings-shaped var: .get() reads, .set() writes - no Tk anywhere."""
    box = {"v": initial}
    return SimpleNamespace(get=lambda b=box: b["v"], set=lambda nv, b=box: b.update(v=nv))


def _starter_names():
    return sorted(json.loads(ripper.paths.DEFAULTS["presets"]))


class PresetStoreTests(unittest.TestCase):
    """The storage half: what ships, what survives, what travels."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="presets-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _patch(self, name, value):
        targets = _patch_owners(name)
        saved = [(o, a, getattr(o, a)) for o, a in targets]
        self.addCleanup(lambda: [setattr(o, a, v) for o, a, v in saved])
        for o, a in targets:
            setattr(o, a, value)

    def test_the_two_starters_ship_and_cover_every_option(self):
        got = json.loads(ripper.paths.DEFAULTS["presets"])
        self.assertEqual(_starter_names(), ["Audio only", "Best quality (MKV)"])
        best, audio = got["Best quality (MKV)"], got["Audio only"]
        for preset in (best, audio):
            self.assertEqual(sorted(preset), sorted(ripper.paths.PRESET_KEYS))
        self.assertEqual(best["quality"], "Best")
        self.assertEqual(best["container"], "mkv")
        self.assertIs(best["compat"], False)
        self.assertEqual(best["mode"], "Video")
        self.assertEqual(audio["mode"], "Audio")
        self.assertEqual(audio["audio_fmt"], "m4a")   # the original audio is kept, not converted
        self.assertIs(audio["subs"], False)

    def test_a_140_settings_file_and_a_broken_one_both_fall_back_to_the_starters(self):
        p = os.path.join(self.tmp, "settings.json")
        saved = ripper.paths.SETTINGS_FILE
        self.addCleanup(setattr, ripper.paths, "SETTINGS_FILE", saved)
        ripper.paths.SETTINGS_FILE = p
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"mode": "Video", "cfg_ver": "2"}, f)   # a 1.4.0 file: no presets key
        self.assertEqual(_starter_names(),
                         sorted(json.loads(ripper.paths.load_settings()["presets"])))
        for broken in ("{not json", {"Mine": "not a dict of options"},
                       json.dumps({"Mine": {"quality": ["a list"]}})):
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"presets": broken}, f)
            self.assertEqual(ripper.paths.load_settings()["presets"],
                             ripper.paths.DEFAULTS["presets"])

    def test_a_saved_preset_round_trips_and_travels_in_the_setup_zip(self):
        p = os.path.join(self.tmp, "settings.json")
        mine = json.dumps({"Mine": {"quality": "720p", "extra": "--write-subs"}})
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"presets": mine}, f)
        self._patch("SETTINGS_FILE", p)
        self.assertEqual(json.loads(ripper.paths.load_settings()["presets"])["Mine"],
                         {"quality": "720p", "extra": "--write-subs"})
        self._patch("BASE_DIR", self.tmp)
        z = os.path.join(self.tmp, "setup.zip")
        self.assertGreaterEqual(ripper.update.export_setup(z), 1)
        os.remove(p)
        ripper.update.import_setup(z)
        self.assertEqual(json.loads(ripper.paths.load_settings()["presets"]).get("Mine"),
                         {"quality": "720p", "extra": "--write-subs"})


class PresetGuiTests(unittest.TestCase):
    """The dropdown half on a fake app: a preset fills the vars (never the save
    folder), the actions do their thing, and every change lands in the presets
    var as JSON through the same store the dropdown reads back."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="presetsgui-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _app(self):
        starters = json.loads(ripper.paths.DEFAULTS["presets"])
        v = {k: _var(val) for k, val in starters["Audio only"].items()}
        v["presets"] = _var(ripper.paths.DEFAULTS["presets"])
        v["outdir"] = _var(os.path.join(self.tmp, "downloads"))
        logs, saved, modes, configed = [], [], [], []
        app = SimpleNamespace(v=v, root=None, _preset_sel=_var(""), _preset_current="", logs=logs,
                              log=logs.append, save_settings=lambda: saved.append(1),
                              _mode_changed=lambda: modes.append(1),
                              cb_presets=SimpleNamespace(configure=lambda **k: configed.append(k)))
        app.saved, app.modes, app.configed = saved, modes, configed
        for m in ("_presets", "_preset_values", "_presets_store", "_presets_picked",
                  "_preset_apply", "_preset_save_as", "_preset_rename", "_preset_delete"):
            setattr(app, m, getattr(rr.App, m).__get__(app))
        return app

    def _dialogs(self, askstring=None, askyesno=True):
        saved_mb = ripper.gui.window.messagebox
        saved_sd = ripper.gui.window.simpledialog
        self.addCleanup(setattr, ripper.gui.window, "messagebox", saved_mb)
        self.addCleanup(setattr, ripper.gui.window, "simpledialog", saved_sd)
        shown, asked = [], []
        ripper.gui.window.messagebox = SimpleNamespace(
            showinfo=lambda *a, **k: shown.append(a),
            askyesno=lambda *a, **k: askyesno)
        ripper.gui.window.simpledialog = SimpleNamespace(
            askstring=lambda *a, **k: asked.append(a) or askstring)
        return shown, asked

    def test_picking_a_name_applies_it_and_keeps_it_shown(self):
        app = self._app()
        app._preset_sel.set("Audio only")
        app._presets_picked()
        self.assertEqual(app.v["mode"].get(), "Audio")
        self.assertEqual(app.v["audio_fmt"].get(), "m4a")
        self.assertEqual(app._preset_sel.get(), "Audio only")
        self.assertEqual(app._preset_current, "Audio only")
        self.assertEqual(app.modes, [1])   # the dependent rows were refreshed
        self.assertEqual(app.saved, [1])   # and the options persisted
        self.assertTrue(any("filled from the preset" in l for l in app.logs))

    def test_applying_fills_every_option_but_never_the_save_folder(self):
        app = self._app()
        before_outdir = app.v["outdir"].get()
        app._preset_apply("Best quality (MKV)")
        self.assertEqual(app.v["container"].get(), "mkv")
        self.assertIs(app.v["compat"].get(), False)
        self.assertEqual(app.v["quality"].get(), "Best")
        self.assertEqual(app.v["mode"].get(), "Video")
        self.assertEqual(app.v["outdir"].get(), before_outdir)
        app._preset_apply("No such preset")     # an unknown name changes nothing
        self.assertEqual(app.v["container"].get(), "mkv")
        self.assertEqual(app.modes, [1])

    def test_a_garbage_presets_var_reads_as_no_presets(self):
        app = self._app()
        app.v["presets"].set("{broken")
        self.assertEqual(app._presets(), {})
        self.assertEqual(app._preset_values(), list(ripper.gui.window.PRESET_ACTIONS))

    def test_save_as_captures_the_options_and_respects_taken_names(self):
        app = self._app()
        app.v["quality"].set("720p")
        _shown, asked = self._dialogs(askstring="Mine")
        app._preset_sel.set("Save current options as ...")
        app._presets_picked()
        self.assertEqual(len(asked), 1)
        mine = json.loads(app.v["presets"].get())["Mine"]
        self.assertEqual(mine["quality"], "720p")
        self.assertNotIn("outdir", mine)        # the save folder is not part of a preset
        self.assertIn("Mine", app.configed[-1]["values"])  # the dropdown's list was refreshed
        self.assertEqual(app._preset_current, "Mine")
        self.assertEqual(app._preset_sel.get(), "Mine")    # the action isn't left showing
        self.assertEqual(app.saved, [1])
        # the same name again, answered no: the old preset survives untouched
        app.v["quality"].set("1080p")
        self._dialogs(askstring="Mine", askyesno=False)
        app._preset_sel.set("Save current options as ...")
        app._presets_picked()
        self.assertEqual(json.loads(app.v["presets"].get())["Mine"]["quality"], "720p")
        # and an action word is refused as a name
        self._dialogs(askstring="Delete")
        app._preset_sel.set("Save current options as ...")
        app._presets_picked()
        self.assertNotIn("Delete", json.loads(app.v["presets"].get()))

    def test_rename_needs_a_picked_preset_and_moves_it(self):
        app = self._app()
        shown, _asked = self._dialogs()
        app._preset_sel.set("Rename")
        app._presets_picked()
        self.assertEqual(len(shown), 1)          # "pick a preset first" - none was
        self.assertEqual(app._preset_current, "")
        app._preset_apply("Audio only")
        self._dialogs(askstring="Sound only")
        app._preset_sel.set("Rename")
        app._presets_picked()
        presets = json.loads(app.v["presets"].get())
        self.assertNotIn("Audio only", presets)
        self.assertEqual(presets["Sound only"]["mode"], "Audio")
        self.assertEqual(app._preset_current, "Sound only")
        self.assertEqual(app._preset_sel.get(), "Sound only")
        self._dialogs(askstring="Best quality (MKV)")   # a taken name: refused, no change
        app._preset_sel.set("Rename")
        app._presets_picked()
        self.assertIn("Sound only", json.loads(app.v["presets"].get()))

    def test_delete_asks_first_and_then_forgets_the_preset(self):
        app = self._app()
        app._preset_apply("Audio only")
        self._dialogs(askyesno=False)
        app._preset_sel.set("Delete")
        app._presets_picked()
        self.assertIn("Audio only", json.loads(app.v["presets"].get()))   # the answer was no
        self._dialogs(askyesno=True)
        app._preset_sel.set("Delete")
        app._presets_picked()
        self.assertNotIn("Audio only", json.loads(app.v["presets"].get()))
        self.assertEqual(app._preset_current, "")
        self.assertEqual(app._preset_sel.get(), "")
        self.assertIn("Deleted the preset", app.logs[-1])
