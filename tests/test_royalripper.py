#!/usr/bin/env python3
"""Unit tests for royalripper.py - no network, no window, stdlib only.

The suite is split by theme into tests/suite_*.py modules (the module
split's step 13); this file stays the one entry point the
gates run (python -m unittest tests.test_royalripper) and pulls the whole
suite together through load_tests, so
"python -m unittest discover -s tests -p \"test_*.py\"" collects every
test exactly once. Shared fixtures live in tests/_common.py.
"""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from tests import (    suite_protected,
    suite_sites,
    suite_net,
    suite_tools,
    suite_gui,
    suite_queue,
    suite_updates,
    suite_logins,
    suite_release,
    suite_gaps,
    suite_presets,
    suite_state,
    suite_saves,
    suite_locks,
    suite_phase3,
    suite_phase4,
    suite_phase5,
    suite_phase6,
    suite_phase7,
    suite_phase8,
    suite_phase9,
)


def load_tests(loader, tests, pattern):
    for mod in (suite_protected, suite_sites, suite_net, suite_tools,
                suite_gui, suite_queue, suite_updates, suite_logins, suite_release,
                suite_gaps, suite_presets, suite_state, suite_saves, suite_locks,
                suite_phase3, suite_phase4, suite_phase5, suite_phase6, suite_phase7,
                suite_phase8, suite_phase9):
        tests.addTests(loader.loadTestsFromModule(mod))
    return tests
