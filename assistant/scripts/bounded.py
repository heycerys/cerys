"""Read a subprocess's stdout/stderr with a hard byte/char cap before buffering.

Standard library only. If either stream goes over `cap`, `on_exceed(proc)` is called once (usually to stop
the process) and the rest is drained and dropped, so `yes` or `cat /dev/zero` cannot exhaust parent memory.
"""
from __future__ import annotations

import io
import subprocess
import threading


def collect(proc: subprocess.Popen, timeout: float | None, cap: int = 512_000, on_exceed=None):
    """(stdout, stderr, returncode or None on timeout, truncated). Streams must be text OR bytes consistently."""
    out: list = []
    err: list = []
    total = [0]
    truncated = [False]
    lock = threading.Lock()
    exceeded = [False]

    def reader(stream, bucket):
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    break
                with lock:
                    room = cap - total[0]
                    if room > 0:
                        piece = chunk[:room]
                        bucket.append(piece)
                        total[0] += len(piece)
                    if len(chunk) > max(room, 0):
                        truncated[0] = True
                        if not exceeded[0]:
                            exceeded[0] = True
                            if on_exceed is not None:
                                try:
                                    on_exceed(proc)
                                except Exception:
                                    pass
        except Exception:
            pass

    threads = [threading.Thread(target=reader, args=(proc.stdout, out), daemon=True),
               threading.Thread(target=reader, args=(proc.stderr, err), daemon=True)]
    for t in threads:
        t.start()
    timed_out = False
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        code = None
        if on_exceed is not None:
            try:
                on_exceed(proc)
            except Exception:
                pass
        else:
            proc.kill()
    for t in threads:
        t.join(timeout=2.0)
    if timed_out:
        code = None
    text_mode = isinstance(getattr(proc, "stdout", None), io.TextIOBase) or isinstance(getattr(proc, "stderr", None), io.TextIOBase)
    if text_mode:
        joined_out, joined_err = "".join(out), "".join(err)
    else:
        joined_out, joined_err = b"".join(out), b"".join(err)
    return joined_out, joined_err, code, truncated[0]
