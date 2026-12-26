"""Hashing a password costs 256 MiB and a fifth of a second on purpose. Tests that log in dozens of times pay the least
libsodium allows instead. ``from .cheap_passwords import setUpModule, tearDownModule`` in a test module does it for all of its
tests; what the real cost is, test_hardening.py checks.
"""

from unittest import mock

from shared import state_crypto
from shared.auth import entry_gate

LEAST = {"OPSLIMIT": 1, "MEMLIMIT": 8 * 1024 * 1024}
_patches = [mock.patch.multiple(module, **LEAST) for module in (entry_gate, state_crypto)]


def setUpModule():
    for patch in _patches:
        patch.start()


def tearDownModule():
    for patch in _patches:
        patch.stop()
