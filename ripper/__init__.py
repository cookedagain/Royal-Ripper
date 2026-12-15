"""The ripper package - Royal Ripper's modules (see docs/PROPOSAL-module-split.md).

Since step 14 there is no shared namespace: every module imports what it uses
explicitly, and the main royalripper module imports what its own code uses
from the ripper modules at the top of the file - so pyflakes checks every
name. MODULES lists the content modules in import order; the loader in
royalripper.py appends each one as it imports it.

The runtime-reassigned flags live in one home module each with a setter
(paths.set_use_nightly, net.set_use_system_certs) and every reader outside
the home module reads them as ripper.paths.USE_NIGHTLY /
ripper.net.USE_SYSTEM_CERTS - never as a copied bare name.
"""
MODULES = []  # every ripper content module, in import order
