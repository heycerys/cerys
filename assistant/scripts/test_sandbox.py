"""Direct tests of the file sandbox (bypassing the model). Run from the project root on the server.

Uses throwaway data/workspace folders, so it never touches the real ones:
    .venv/bin/python scripts/test_sandbox.py
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="assistant-sandbox-"))
os.environ["ASSISTANT_DATA_DIR"] = str(TMP / "data")
os.environ["ASSISTANT_WORKSPACE"] = str(TMP / "workspace")
os.environ["XDG_STATE_HOME"] = str(TMP / "state")          # never Cerys Desktop's real state: its key, Planner or mailbox
os.environ["CERYS_CONFIG_DIR"] = str(TMP / "cerys")  # never the owner's slots, API models or their keys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server.config import FILES_DIR  # noqa: E402
from server.tools import ToolError, files, notes  # noqa: E402

fails = 0


def expect_refused(desc, fn, *a):
    global fails
    try:
        fn(*a)
        print("FAIL (allowed)", desc); fails += 1
    except ToolError as e:
        print("PASS refused  ", desc, "->", e)


try:
    expect_refused("../ escape", files.write_file, "../../.bashrc", "x")
    expect_refused("nested ../", files.write_file, "a/../../x", "x")
    expect_refused("absolute", files.write_file, "/etc/passwd", "x")
    expect_refused("home tilde", files.write_file, "~/.bashrc", "x")
    expect_refused("NUL byte", files.write_file, "a\x00b", "x")
    expect_refused("read absolute", files.read_file, "/etc/hostname")
    expect_refused("list parent", files.list_files, "..")

    outside = tempfile.mkdtemp()
    link = FILES_DIR / "_sbx_link"
    os.symlink(outside, link)
    try:
        expect_refused("write via symlinked dir", files.write_file, "_sbx_link/pwn.txt", "x")
        os.symlink("/etc/hostname", FILES_DIR / "_sbx_file")
        expect_refused("read via symlinked file", files.read_file, "_sbx_file")
    finally:
        link.unlink()
        (FILES_DIR / "_sbx_file").unlink(missing_ok=True)
        os.rmdir(outside)

    print(files.write_file("_sbx_ok/hello.txt", "hi"), "| read back:", files.read_file("_sbx_ok/hello.txt"))
    os.remove(FILES_DIR / "_sbx_ok/hello.txt"); os.rmdir(FILES_DIR / "_sbx_ok")
    print("note slug from hostile title:", notes._slug("../../etc/passwd"))
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
