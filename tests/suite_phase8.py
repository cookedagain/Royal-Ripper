"""Phase 8 (optimisation, plan L91-95): pins for the two changes that cleared
the 10% bar. The startup architecture check reads the environment instead of
platform.machine()'s ~170 ms walk (the exact expression platform.py itself
uses on Windows), and the dark title bar only flushes the widget layout for a
window that is actually shown - at startup the flush forced the whole tree's
geometry pass (~270 ms) while the title bar takes the attribute at its first
paint anyway. The before/after numbers live in docs/SWEEP-1.4.2.md."""

import os
import tkinter as tk

import ripper.jobs

from tests._common import mock, ripper, unittest


@unittest.skipUnless(ripper.paths.IS_WIN, "the env-read branch is the Windows one")
class ArchTests(unittest.TestCase):
    """_arm_arch answers what platform.uname answers on Windows, from one env
    read - including the 32-bit-on-64-bit WOW64 case platform handles."""

    def test_arm_arch_reads_the_same_env_platform_does(self):
        arch = ripper.paths._arm_arch
        with mock.patch.dict(os.environ, {"PROCESSOR_ARCHITECTURE": "AMD64"}, clear=False):
            self.assertEqual(arch(), "amd64")
        with mock.patch.dict(os.environ, {"PROCESSOR_ARCHITECTURE": "ARM64"}, clear=False):
            self.assertEqual(arch(), "arm64")
        with mock.patch.dict(os.environ, {"PROCESSOR_ARCHITEW6432": "AMD64",
                                          "PROCESSOR_ARCHITECTURE": "x86"}, clear=False):
            self.assertEqual(arch(), "amd64")
        saved = {k: os.environ.get(k) for k in ("PROCESSOR_ARCHITECTURE", "PROCESSOR_ARCHITEW6432")}
        try:
            os.environ.pop("PROCESSOR_ARCHITECTURE", None)
            os.environ.pop("PROCESSOR_ARCHITEW6432", None)
            self.assertEqual(arch(), "")
        finally:
            os.environ.update({k: v for k, v in saved.items() if v is not None})
        self.assertIsInstance(ripper.paths.ARM, bool)


class TitlebarTests(unittest.TestCase):
    """The dark title bar's layout flush belongs to a shown window only."""

    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()

    def tearDown(self):
        self.root.destroy()

    def test_a_hidden_window_skips_the_layout_flush(self):
        flush = mock.MagicMock()
        self.root.update_idletasks = flush
        ripper.jobs.set_titlebar_dark(self.root, True)
        flush.assert_not_called()

    def test_a_shown_window_keeps_the_layout_flush(self):
        flush = mock.MagicMock()
        self.root.update_idletasks = flush
        self.root.deiconify()
        self.root.update()
        self.assertTrue(self.root.winfo_viewable(), "the window didn't map")
        ripper.jobs.set_titlebar_dark(self.root, True)
        flush.assert_called_once_with()
