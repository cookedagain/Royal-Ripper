"""The ripper package - Royal Ripper's modules (see docs/PROPOSAL-module-split.md).

The modules share one namespace: royalripper.py imports each one, then calls
ripper.share(main), which copies the union of everyone's top-level names into
every module and into the main module - so a function keeps calling helpers
that live in another module with its bare name, exactly like it did when
everything was one file.

Patching: every module (royalripper included) gets the propagating __setattr__
below, so `ripper.net.fetch = fake` and the tests' `rr.fetch = fake` both reach
every module that has the name.

The channel/system-certificate flags are the exception: they are reassigned at
runtime, so they live in one home module each with a setter
(paths.set_use_nightly, net.set_use_system_certs), and every reader outside
the home module reads them as ripper.paths.USE_NIGHTLY /
ripper.net.USE_SYSTEM_CERTS - never as a copied bare name.
"""
import types

MODULES = []  # every ripper content module, in import order
MAIN = None   # the royalripper module, set by share()

# runtime-reassigned globals: one home module each, setters only, never injected
SHARED_GLOBALS = ("USE_NIGHTLY", "USE_SYSTEM_CERTS", "SWITCH_TO_NIGHTLY")


class _SharedModule(types.ModuleType):
    def __setattr__(self, name, value):
        types.ModuleType.__setattr__(self, name, value)
        others = list(MODULES) + ([MAIN] if MAIN is not None else [])
        for m in others:
            if m is not self and name in vars(m):
                types.ModuleType.__setattr__(m, name, value)


def share(main):
    """Copy the union of all top-level names into each module and the main module."""
    global MAIN
    MAIN = main
    names = {}
    for m in MODULES:
        for k, v in vars(m).items():
            if k.startswith("__") or k in SHARED_GLOBALS:
                continue
            if k in names and names[k] is not v:
                raise RuntimeError("ripper: duplicate top-level name %r" % k)
            names[k] = v
    for k, v in vars(main).items():
        if not k.startswith("__") and k != "ripper":
            names.setdefault(k, v)
    for m in MODULES:
        for k, v in names.items():
            if k not in m.__dict__:
                setattr(m, k, v)
    for k, v in names.items():
        if k not in main.__dict__:
            setattr(main, k, v)
    main.__class__ = _SharedModule
    for m in MODULES:
        m.__class__ = _SharedModule
    return names
