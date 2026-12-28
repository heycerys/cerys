"""Stand-ins for a real switch in tests: a `systemctl` that restarts nothing, a graphics card of 16 GB, and an engine that answers from engine.json.
Never her real engine, config or pin. Used by test_model_switch.py.

    with fake_engine.running() as fake: ...     fake.fail = {"big"}, fake.slow = {"big"}, fake.in_flight = 1, fake.restarts
"""
import contextlib
import http.server
import json
import os
import shutil
import threading
from pathlib import Path

import test_models as tm                   # its fake Strata Terminal; importing it points every setting at a temp folder

# A test that starts the whole app also starts its loops (peer replies, clean-up): they get folders of their own too.
os.environ.update(CERYS_APP_PEER_DIR=str(tm.TMP / "peers"), XDG_STATE_HOME=str(tm.TMP / "state"),
                  XDG_RUNTIME_DIR=str(tm.TMP / "run"))
(tm.TMP / "run").mkdir(mode=0o700)
for _name in ("CERYS_ENGINE_LOG", "CERYS_DESK_CACHE"):
    os.environ.pop(_name, None)

SYSTEMCTL = '''#!/bin/sh
[ "$2" = restart ] || exit 0
name=$(sed -n 's/.*"model_name": "\\([^"]*\\)".*/\\1/p' "{conf}/engine.json" | head -1)
echo "$name" >> "{dir}/restarts"
[ -e "{dir}/slow-$name" ] && sleep 2
[ -e "{dir}/fail-$name" ] && exit 1
exit 0
'''


class Fake:
    def __init__(self, folder: Path):
        self.dir, self.in_flight = folder, 0

    def mark(self, what: str, *names: str) -> None:
        for old in self.dir.glob(f"{what}-*"):
            old.unlink()
        for n in names:
            (self.dir / f"{what}-{n}").touch()

    @property
    def restarts(self) -> list[str]:
        path = self.dir / "restarts"
        return path.read_text().split() if path.exists() else []


@contextlib.contextmanager
def running():
    tm.build_fake_world()
    folder = tm.TMP / "fake-bin"
    folder.mkdir()
    fake = Fake(folder)
    tm.put(folder / "systemctl", SYSTEMCTL.format(conf=tm.CONF, dir=folder), 0o755)
    tm.put(folder / "nvidia-smi", "#!/bin/sh\necho 'Card, 16384, 1024'\n", 0o755)     # what fits must not depend on the computer the test runs on

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self._send({"model": tm.em.engine_model()} if self.path == "/health" else {"activity": {"in_flight": fake.in_flight}})

        def do_POST(self):
            """The two questions of a first use (engine_models.try_model): every model here answers, and calls the tool."""
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            call = {"tool_calls": [{"function": {"name": "get_time", "arguments": '{"city": "Lisbon"}'}}]}
            self._send({"choices": [{"message": call if body.get("tools") else {"content": "ready"}}]})

        def _send(self, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    settings = tm.TMP / "settings.toml"
    settings.write_text(settings.read_text().replace("port = 9\n", f'port = {srv.server_port}\nslots = ["m35", "big", "gone"]\n'))
    tm.em.switch(tm.em.load_settings(), "m35")          # still with CERYS_NO_RESTART
    for name in ("m35", "big"):
        tm.em.save_trial(name, True)
    old = os.environ["PATH"]
    os.environ["PATH"] = f"{folder}:{old}"
    assert shutil.which("systemctl") == str(folder / "systemctl")
    del os.environ["CERYS_NO_RESTART"]
    try:
        yield fake
    finally:
        os.environ["CERYS_NO_RESTART"] = "1"
        os.environ["PATH"] = old
        srv.shutdown()
        shutil.rmtree(tm.TMP, ignore_errors=True)
