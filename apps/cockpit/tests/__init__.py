"""Cockpit gateway tests."""

import os
import tempfile

# Never the owner's real state: once `cerys-desktop state init` was run there, its key decides whether stores seal or refuse.
os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp(prefix="cerys-desktop-test-state-")
