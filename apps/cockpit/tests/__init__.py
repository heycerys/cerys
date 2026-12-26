"""Cockpit gateway tests (ADR-0020 scaffold)."""

import os
import tempfile

# Never the owner's real state: once `cerys-app state init` was run there, its key decides whether stores seal or refuse.
os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp(prefix="cerys-app-test-state-")
