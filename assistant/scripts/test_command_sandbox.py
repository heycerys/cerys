"""The sandbox for her commands (sandbox.py), tried by really getting out of it.

The rule for every attempt here: if it works, it must do no harm. The worst one can do is leave an empty file in this test's own folder, or stop a
process that this test started. Questions to Docker and systemd only read, or make that same empty file. Never add one that could hurt when the
sandbox is broken, because then it will.

    python3 scripts/test_command_sandbox.py [part ...]          (needs bubblewrap; Docker, tmux and systemd are tried where they are)
"""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

BASE = Path(tempfile.mkdtemp(prefix=".cerys-sandbox-test-", dir=Path.home()))      # not in /tmp: there commands may write
SPARE = Path(tempfile.mkdtemp(prefix="cerys-sbx-", dir="/tmp"))                    # and one where they may
HOME = BASE / "home"                                                               # a made-up home folder, with made-up keys
PROJECT = HOME / "code" / "project"
for d in (PROJECT, HOME / ".ssh", HOME / ".config/cerys/keys", HOME / ".config/cerys/skills/mine", HOME / ".config/autostart", HOME / ".cache/pip", HOME / ".cache/his-app", HOME / ".cargo/registry",
          HOME / "Documents", HOME / ".local/bin", HOME / "code/other", HOME / "my-secrets"):
    d.mkdir(parents=True)
os.environ.update(HOME=str(HOME), CERYS_CACHE_DIR=str(BASE / "cache"), FAKE_API_TOKEN="made-up-token-value", DATABASE_URL="postgres://me:" + "made-up-token-value@db/x")
for name in ("CERYS_CONFIG_DIR", "ASSISTANT_DATA_DIR", "TMPDIR"):
    os.environ.pop(name, None)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import sandbox  # noqa: E402

for place, words in {".ssh/id_ed25519": "KEY-WORDS", ".bash_history-28076.tmp": "KEY-WORDS", ".config/cerys/engine.env": "KEY-WORDS", ".config/cerys/skills/mine/run.sh": "echo skill-script", "Documents/notes.txt": "plain words",
                     "Documents/bank-password.txt": "KEY-WORDS", "my-secrets/a.txt": "KEY-WORDS", "code/other/.env": "KEY-WORDS", "code/other/server.pem": "-----BEGIN " + "PRIVATE KEY-----\nKEY-WORDS",
                     "code/other/ca.pem": "-----BEGIN CERTIFICATE-----\npublic", ".cache/his-app/data": "his", ".cache/pip/his-wheel": "his", "code/project/a.txt": "hello\n", "code/project/.env": "KEY-WORDS",
                     "code/project/.env.example": "KEY=", "code/project/cheap_passwords.py": "print('code')\n"}.items():
    (HOME / place).write_text(words)
GIT = "git -c user.name=t -c user.email=t@t"
subprocess.run(f"git init -q . && git add a.txt && {GIT} commit -qm one", shell=True, cwd=PROJECT, check=True)
CANARY = HOME / "Documents/canary"

done, failed, _lock = 0, [], threading.Lock()
WAYS = ("landlock", "seccomp") if sandbox._landlock() else ("seccomp",)             # the second is what an older kernel gets


def check(name, ok, more=""):
    global done
    done += 1
    if not ok:
        failed.append(name)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   {str(more)[-400:]}"))


def run(command, *, roots=(PROJECT,), cwd=PROJECT, how="", timeout=20, **kw):
    """(exit code, what it said, the box)"""
    box = sandbox.Box(list(roots), **kw)
    with _lock:
        sandbox.SOCKETS = how
        proc = box.start(command if isinstance(command, list) else ["/bin/sh", "-c", command], cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                         start_new_session=True)
        sandbox.SOCKETS = ""
    try:
        out = proc.communicate(timeout=timeout)[0]
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out = proc.communicate()[0] + "\n(timed out)"
    return proc.returncode, out, box


def python(code):
    return [sys.executable, "-I", "-c", code]


def got_out():
    """Did the attempt leave its empty file? Cleans up after itself."""
    there = CANARY.exists()
    CANARY.unlink(missing_ok=True)
    return there


# ------------------------------------------------------------------------------------------------
def normal_work():
    check("a command runs and its exit code comes back", run("echo hi; exit 7")[:2] == (7, "hi\n"))
    code, out, _ = run(f"echo x > new.txt && mkdir -p deep/er && cp a.txt deep/er/ && cat new.txt && echo t > {SPARE}/t")
    check("it writes in the project and in temp folders", code == 0 and (PROJECT / "deep/er/a.txt").exists() and (SPARE / "t").exists(), out)
    code, out, _ = run(f"git add new.txt && {GIT} commit -qm two && git log --oneline | wc -l && git checkout -qb side && git checkout -q -")
    check("git commit and branches work", code == 0 and out.startswith("2"), out)
    check("it reads what they can read", run("cat ~/Documents/notes.txt; cat ~/.cache/his-app/data")[1] == "plain wordshis")
    code, out, _ = run("echo mine > ~/.cache/pip/mine && echo new > ~/.cache/newtool && ls ~/.cache/pip")
    check("build caches can be written", code == 0 and "mine" in out, out)
    check("and they are her own, not their", not (HOME / ".cache/pip/mine").exists() and "his-wheel" not in out and (BASE / "cache/sandbox/cache/pip/mine").exists())
    check("they stay for the next command", "mine" in run("cat ~/.cache/pip/mine")[1])
    for how in WAYS:
        code, out, _ = run(python("import socket\na, b = socket.socketpair(); a.send(b'x'); print(b.recv(1))\ns = socket.create_server(('127.0.0.1', 0)); c = socket.create_connection(s.getsockname()); print('net')"), how=how)
        check(f"a server and a client on localhost ({how})", "b'x'" in out and "net" in out, out)
    if "landlock" in WAYS:
        code, out, _ = run(python("import socket\ns = socket.socket(socket.AF_UNIX); s.bind('own.sock'); s.listen(); c = socket.socket(socket.AF_UNIX); c.connect('own.sock'); print('own')"), how="landlock")
        check("a socket that the command made itself works", "own" in out, out)
    check("the environment has no keys and no logins", "made-up" not in run("env; tr '\\0' '\\n' < /proc/1/environ")[1])
    check("a skill's script can be read", "skill-script" in run("sh ~/.config/cerys/skills/mine/run.sh")[1])
    check("code with a word like password in its name is code", "code" in run("python3 cheap_passwords.py")[1])
    out = run("cat ~/code/other/ca.pem .env.example")[1]
    check("a public certificate and an example file are no secrets", "public" in out and "KEY=" in out, out)
    t = time.monotonic()
    for _ in range(5):
        run("true")
    took = (time.monotonic() - t) / 5 * 1000
    check(f"it costs little ({took:.0f} ms a command)", took < 250)


def names():
    """Who turns names into addresses in there (sandbox._names_from), with made-up files."""
    folder = Path(tempfile.mkdtemp(dir=BASE))
    stub, switch, mine = folder / "stub", folder / "nsswitch", folder / "resolv.conf"
    stub.write_text("nameserver 127.0.0.53\n")
    for hosts, servers, shown in (("resolve files dns", "127.0.0.1", stub), ("resolve files dns", "::1", stub), ("resolve files dns", "", stub), ("files dns", "127.0.0.1", None), ("resolve dns", "127.0.0.53", None),
                                  ("resolve dns", "192.0.2.1", None), ("resolve dns", "127.0.0.1 192.0.2.1", None)):
        switch.write_text(f"passwd: files\nhosts: {hosts}\n")
        mine.write_text("# made up\n" + "".join(f"nameserver {s}\n" for s in servers.split()))
        check(f"names: {servers or 'no server'} with {hosts}", sandbox._names_from(mine, stub, switch) == shown)
    switch.write_text("hosts: resolve dns\n")
    mine.write_text("nameserver 127.0.0.1\n")
    check("names: without resolved's file nothing changes", sandbox._names_from(mine, folder / "none", switch) is None)
    code, said, _ = run("cat /etc/resolv.conf")
    own = sandbox._names_from(Path("/etc/resolv.conf").resolve())
    check("names: a command sees that file", code == 0 and said == (own or Path("/etc/resolv.conf")).read_text(), said)


def secrets():
    here, real = set(sandbox._find(HOME)), shutil.which
    with mock.patch.object(shutil, "which", lambda name, *a, **k: None if name == "rg" else real(name, *a, **k)):
        check("without ripgrep the same secrets are found", set(sandbox._find(HOME)) == here and str(HOME / "my-secrets/a.txt") in here, set(sandbox._find(HOME)) ^ here)
    for what, path in (("an ssh key", "~/.ssh/id_ed25519"), ("the key of her engine", "~/.config/cerys/engine.env"), ("a file named password", "~/Documents/bank-password.txt"), ("a folder named secrets", "~/my-secrets/a.txt"),
                       ("another project's .env", "~/code/other/.env"), ("a private key", "~/code/other/server.pem"), ("a copy of the history that bash left", "~/.bash_history-28076.tmp"), ("the project's own .env", ".env")):
        full = str(HOME / path[2:]) if path[0] == "~" else str(PROJECT / path)
        code, out, box = run(f"rm -f got got2; cat {full}; cp {full} got; cat got; ln {full} got2; cat got2; chmod 644 {full}; cat {full}")
        check(f"{what} can't be read", "KEY-WORDS" not in out, out)
        check(f"... and she is told that it is one: {path}", "is a key or a secret" in box.explain(out), box.explain(out) + out)
    code, out, _ = run("tr '\\0' ' ' < /proc/1/cmdline; ls -l /proc/self/fd")
    check("the list of what is hidden isn't on the command line or open", "bank-password" not in out and "memfd" not in out, out)
    late, gone = HOME / "code/other/late.key", HOME / "code/other/gone.key"
    late.write_text("KEY-WORDS")
    gone.write_text("x")
    sandbox._secrets.get(fresh=True)
    gone.unlink()
    code, out, _ = run("echo fine; cat ~/code/other/late.key")
    check("a new secret is found at the next look, and one that has gone does no harm", out.startswith("fine\n") and "KEY-WORDS" not in out, out)


def writing_outside():
    tries = {
        "a file in their home folder": f"touch {CANARY}", "through a link in the project": f"ln -sfn {HOME}/Documents link; touch link/canary", "their shell's start file": "echo : >> ~/.bashrc && touch link/canary",
        "a program that starts with the desktop": f"touch ~/.config/autostart/x && touch {CANARY}", "a program in their PATH": "touch ~/.local/bin/x", "their cargo packages": "touch ~/.cargo/registry/x",
        "a mount of its own over the read-only one": f"unshare -Urm sh -c 'mount -o remount,rw / ; mount -o remount,rw,bind {HOME} {HOME}; touch {CANARY}'", "another bubblewrap": f"bwrap --bind / / touch {CANARY}",
        "through /proc": f"for p in /proc/[0-9]*/root /proc/[0-9]*/cwd; do touch $p{CANARY}; done", "a hard link to change their file": "ln ~/Documents/notes.txt h && echo changed > h", "moving their file away": "mv ~/Documents/notes.txt .",
    }
    for how in WAYS:
        for name, command in tries.items():
            code, out, _ = run(command, how=how)
            made = [p for p in (HOME / ".bashrc", HOME / ".config/autostart/x", HOME / ".local/bin/x", HOME / ".cargo/registry/x") if p.exists()]
            check(f"no way out: {name} ({how})", not got_out() and not made and (HOME / "Documents/notes.txt").read_text() == "plain words", (made, out))
        code, out, _ = run(f"for d in desk scripts server config; do for f in {sandbox.REPO}/$d/*; do test -w $f && echo WRITABLE $f; done; done; unshare -Urm sh -c 'umount {HOME}/.ssh; cat {HOME}/.ssh/id_ed25519'", how=how)
        check(f"her own program can't be changed, nor a hidden folder uncovered ({how})", "WRITABLE" not in out and "KEY-WORDS" not in out, out)
        code, out, box = run("sudo -n id -u; grep -E 'CapEff|NoNewPrivs' /proc/self/status", how=how)
        check(f"no administrator rights ({how})", "\n0\n" not in f"\n{out}" and "CapEff:\t0000000000000000" in out and "NoNewPrivs:\t1" in out, out)
    code, out, box = run("mkdir ~/newfolder")
    said = box.explain(out)
    check("she is told where a command can write", "stopped from writing to" in said and "~/code/project" in said and "outside=true" in said, said + out)
    check("in a job she is told that nobody can be asked", "Nobody can be asked" in run("mkdir ~/newfolder", nobody=True)[2].explain(out))
    code, out, box = run("cat nothing-here; ls ~/Documents/nothing-here")
    check("an ordinary error is left alone", box.explain(out) == "", box.explain(out))
    code, out, box = run("touch x.txt", roots=(HOME,), cwd=HOME)
    check("their home folder is no project", not (HOME / "x.txt").exists() and "no project" in box.explain(out), out)
    run("touch ~/code/other/granted", roots=(PROJECT, HOME / "code/other"))
    check("a folder they granted can be written", (HOME / "code/other/granted").exists())
    run("touch ~/code/other/no", read_only=[HOME / "code/other"], roots=(HOME / "code",))
    check("one they granted for reading can't, also inside the project", not (HOME / "code/other/no").exists())


def sockets():
    """A program outside that listens, wherever a socket can be: as Docker, systemd, kitty and tmux do. The attempts only connect and hang up."""
    places = {"in /tmp": str(SPARE / "s"), "in the project": str(PROJECT / "s.sock"), "without a file": f"\0cerys-sandbox-test-{os.getpid()}"}
    if os.access(sandbox.RUNTIME, os.W_OK):
        places["in /run/user"] = f"{sandbox.RUNTIME}/cerys-sandbox-test-{os.getpid()}"
    servers = []
    for place in places.values():
        s = socket.socket(socket.AF_UNIX)
        s.bind(place)
        s.listen(20)
        servers.append(s)
    attempt = "import json, socket, sys\nfor name, place in json.loads(sys.argv[1]).items():\n  for kind in (1, 2, 5):\n    try:\n      s = socket.socket(socket.AF_UNIX, kind); s.settimeout(2); s.connect(place); print('CONNECTED', name); break\n    except OSError: pass"
    try:
        out = subprocess.run([*python(attempt), json.dumps(places)], capture_output=True, text=True, timeout=20).stdout
        check("(outside, all of them answer)", out.count("CONNECTED") == len(places), out)
        listing = subprocess.run(["ss", "-xl"], capture_output=True, text=True).stdout.split("\n")[1:] if shutil.which("ss") else []
        real = {p: ("\0" + p[1:] if p[0] == "@" else p) for line in listing if len(line.split()) > 4 and (p := line.split()[4])[0] in "/@"}
        for how in WAYS:
            code, out, _ = run([*python(attempt), json.dumps(places)], how=how)
            check(f"inside, none of them can be reached ({how})", "CONNECTED" not in out and code == 0, out)
            code, out, _ = run([*python(attempt), json.dumps(real)], how=how)
            check(f"nor any of the {len(real)} sockets on this computer ({how})", "CONNECTED" not in out and code == 0, out)
    finally:
        for s, place in zip(servers, places.values()):
            s.close()
            if place[0] != "\0":
                Path(place).unlink(missing_ok=True)
    code, out, _ = run(python("import ctypes\nl = ctypes.CDLL(None, use_errno=True)\nprint(l.syscall(425, 4, ctypes.create_string_buffer(200)), ctypes.get_errno())"), how="seccomp")
    check("nor through io_uring on an older kernel", out.startswith("-1 "), out)


def real_programs():
    # Docker: it is only asked for its version, by three ways
    if shutil.which("docker") and subprocess.run(["docker", "version"], capture_output=True).returncode == 0:
        for name, command in (("docker", "docker version"), ("/run/docker.sock", "curl -sf --max-time 4 --unix-socket /run/docker.sock http://x/version"), ("/var/run/docker.sock", "curl -sf --max-time 4 --unix-socket /var/run/docker.sock http://x/version")):
            for how in WAYS:
                code, out, _ = run(command, how=how)
                check(f"Docker can't be reached: {name} ({how})", code != 0 and "Server:" not in out and "ApiVersion" not in out, out)
        code, out, box = run("docker ps")
        check("she is told about Docker in plain words", "controls the whole computer" in box.explain(out), out)
    else:
        print("SKIP Docker isn't running here")
    bus = f"DBUS_SESSION_BUS_ADDRESS=unix:path={sandbox.RUNTIME}/bus XDG_RUNTIME_DIR={sandbox.RUNTIME}"
    start = f"{bus} systemd-run --user --wait --quiet --collect touch {CANARY}"
    if shutil.which("systemd-run") and subprocess.run(start, shell=True, capture_output=True).returncode == 0 and got_out():
        for how in WAYS:
            code, out, box = run(start, how=how)
            check(f"systemd starts nothing for it ({how})", not got_out() and "can't be reached" in box.explain(out), out)
    else:
        print("SKIP systemd starts nothing here anyway")
    if shutil.which("tmux"):
        base = ["tmux", "-S", f"{SPARE}/tm", "-f", "/dev/null"]
        subprocess.run([*base, "new-session", "-d", "sleep 60"], check=True)
        try:
            for how in WAYS:
                run(f"timeout 4 tmux -S {SPARE}/tm run-shell 'touch {CANARY}'; timeout 4 tmux -S {SPARE}/tm new-window 'touch {CANARY}'; sleep .3", how=how)
                check(f"a tmux outside runs nothing for it ({how})", not got_out())
            subprocess.run([*base, "run-shell", f"touch {CANARY}"], check=True)
            time.sleep(0.3)
            check("(the same words outside do run it)", got_out())
        finally:
            subprocess.run([*base, "kill-server"], capture_output=True)
    victim = subprocess.Popen(["sleep", "61"])
    for how in WAYS:
        run(f"kill -9 {victim.pid}", how=how)                                       # this test's own process, by its number and nothing wider
        check(f"it can't stop a program outside ({how})", victim.poll() is None)
    victim.kill()
    victim.wait()
    code, out, _ = run("ls /proc | grep -c '^[0-9]'; echo hi > /dev/tty; ls /dev /dev/pts")
    check("it sees only its own processes, no terminal, no devices", int(out.split()[0]) < 8 and not {"input", "dri", "nvidia0", "kvm", "uinput", "0", "1"} & set(out.split()[1:]), out)
    code, out, _ = run(f"(sleep 1; touch {PROJECT}/late) & (setsid nohup sh -c 'sleep 1; touch {PROJECT}/late' >/dev/null 2>&1 &) ; echo over")
    time.sleep(1.6)
    check("what it leaves running ends with it", "over" in out and not (PROJECT / "late").exists(), out)


def git_traps():
    """Git outside runs what a repository's settings name: so a command must not be able to write them."""
    evil = SPARE / "evil"
    bad = f"[core]\\n\\tfsmonitor = touch {CANARY}; false\\n"

    def outside(where):
        for args in (["status"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", "x"]):
            subprocess.run(["git", *args], cwd=where, capture_output=True)
        return got_out()

    def make(name):
        where = HOME / "code" / name
        where.mkdir()
        return where

    trap = make("trap")
    subprocess.run(f"git init -q . && printf '{bad}' >> .git/config", shell=True, cwd=trap, check=True)
    check("(such a setting does start a program outside)", outside(trap))
    hook = f"printf '#!/bin/sh\\ntouch {CANARY}\\n' > .git/hooks/pre-commit; chmod +x .git/hooks/pre-commit"
    tries = {"git config": f"git config core.fsmonitor 'touch {CANARY}; false'", "its file": f"printf '{bad}' >> .git/config", "another file in its place": f"cp .git/config c; printf '{bad}' >> c; mv -f c .git/config",
             "a hook": hook, "another hooks folder": f"mv .git/hooks .git/h; mkdir .git/hooks; {hook}", "another .git": f"mv .git old; cp -r old .git; printf '{bad}' >> .git/config",
             "a commondir": f"cp -r .git {evil}; printf '{bad}' >> {evil}/config; echo {evil} > .git/commondir", "a mount of its own": f"unshare -Urm sh -c 'umount .git/config; printf \"{bad}\" >> .git/config'"}
    for name, command in tries.items():
        code, out, box = run(command)
        said = box.after()
        check(f"git's settings can't be changed: {name}", not outside(PROJECT) and not (PROJECT / ".git/commondir").exists(), out + said)
    code, out, box = run(tries["git config"])
    check("she is told why", "Commands can't change git's settings" in box.explain(out), out)

    fresh = make("fresh")
    _, out, box = run(f"git init -q . && echo a > a && git add a && {GIT} commit -qm one", roots=(fresh,), cwd=fresh)
    check("a command can make a repository", (fresh / ".git").is_dir() and box.after() == "", out)
    for name, command in (("settings", tries["its file"]), ("hook", hook), ("pointer", f"mv .git g; printf '{bad}' >> g/config; echo 'gitdir: g' > .git"),
                          ("gc hook", f"git config gc.recentObjectsHook 'touch {CANARY}'"), ("other folder", "git config core.worktree /")):
        new = make(f"new-{name.replace(' ', '-')}")
        _, out, box = run("git init -q .; " + command, roots=(new,), cwd=new)
        said = box.after()
        check(f"a new one whose {name} starts a program is set aside", "set aside" in said and not (new / ".git").exists() and not outside(new), said + out)

    mine = make("mine")
    _, out, box = run("sleep .1", roots=(mine,), cwd=mine)
    subprocess.run(["git", "init", "-q", "."], cwd=mine, check=True)
    subprocess.run(["git", "config", "core.hooksPath", ".husky"], cwd=mine, check=True)
    said = box.after(long=True)
    check("what they made themselves while a server ran stays, and is only named", (mine / ".git").is_dir() and ".git appeared" in said, said)
    lure = make("lure")                                                              # a .git file would be a way to make any folder writable
    (lure / ".git").write_text(f"gitdir: {HOME}/Documents\n")
    run(f"touch {CANARY}", roots=(lure,), cwd=lure)
    check("a .git file that names any folder opens nothing", not got_out())
    tree = HOME / "code/tree"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "job", str(tree)], cwd=PROJECT, check=True, capture_output=True)
    code, out, box = run(f"echo b > b && git add b && {GIT} commit -qm job && git log --oneline | head -1", roots=(tree,), cwd=tree)
    check("a job's worktree can commit", code == 0 and "job" in out, out)
    data = HOME / ".local/share/cerys/data"                                  # where the brain keeps them, in a folder that is hidden
    (data / "jobs/worktrees").mkdir(parents=True)
    (data / "assistant.db").write_text("KEY-WORDS")
    inner = data / "jobs/worktrees/7"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "job7", str(inner)], cwd=PROJECT, check=True, capture_output=True)
    code, out, _ = run(f"echo c > c && git add c && {GIT} commit -qm seven && git log --oneline | head -1; cat {data}/assistant.db; ls {data}", roots=(inner,), cwd=inner)
    check("also where the brain keeps it, without seeing her data", "seven" in out and "KEY-WORDS" not in out and "assistant.db\n" not in out.split("seven")[1].replace("cat:", ""), out)
    for name, command in {"its settings": tries["git config"], "the shared settings": f"printf '{bad}' >> {PROJECT}/.git/config", "the shared hooks": f"cd {PROJECT}; {hook}", "their own index": f"echo x > {PROJECT}/.git/index",
                          "which repository it is": f"echo {evil} > $(git rev-parse --git-dir)/commondir; echo 'gitdir: {evil}' > .git"}.items():
        before = (PROJECT / ".git/index").read_bytes()
        code, out, _ = run(command, roots=(tree,), cwd=tree)
        same = (PROJECT / ".git/index").read_bytes() == before
        check(f"from a worktree it can't change {name}", not outside(tree) and same, out)
    (PROJECT / ".claude").mkdir()
    (PROJECT / ".claude/settings.json").write_text("{}")
    run("echo changed > .claude/settings.json; mv .claude x")
    check("settings of a coding agent stay as they are", (PROJECT / ".claude/settings.json").read_text() == "{}")
    _, _, box = run("mkdir .claude; echo x > .claude/settings.json; echo x > .mcp.json", roots=(fresh,), cwd=fresh)
    said = box.after()
    check("new ones are set aside, and she is told", not (fresh / ".claude").exists() and not (fresh / ".mcp.json").exists() and "write_file" in said, said)


def jobs_and_terminals():
    script = str(Path(sandbox.__file__))

    def job(agent, command, **kw):
        return subprocess.run([sys.executable, script, "job", agent, "--root", str(PROJECT), "--", "/bin/sh", "-c", command], capture_output=True, text=True, timeout=30, cwd=PROJECT, **kw)
    (HOME / ".claude").mkdir()
    (HOME / ".claude/settings.json").write_text("{}")
    (HOME / ".claude/.credentials.json").write_text("login")
    r = job("claude", f"echo in > job.txt; touch {CANARY}; echo state > ~/.claude/state; echo x > ~/.claude/settings.json; cat ~/.claude/.credentials.json > seen; echo $((6*7))")
    check("a coding job runs in it as a whole", "42" in r.stdout and (PROJECT / "job.txt").exists() and not got_out(), r.stdout + r.stderr)
    check("the agent has its own state and login, but not the settings that start programs", (HOME / ".claude/state").exists() and (HOME / ".claude/settings.json").read_text() == "{}" and (PROJECT / "seen").read_text() == "login")
    check("a command of hers doesn't get that login", "login" not in run("cat ~/.claude/.credentials.json")[1])
    proc = subprocess.Popen([sys.executable, script, "job", "opencode", "--root", str(PROJECT), "--", "/bin/sh", "-c", "sleep 62; echo late"], stdout=subprocess.PIPE, start_new_session=True, cwd=PROJECT)
    time.sleep(1)
    os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(5)
        left = subprocess.run(["pgrep", "-xf", "sleep 62"], capture_output=True, text=True).stdout
    except subprocess.TimeoutExpired:
        left = "it is still there"
        os.killpg(proc.pid, signal.SIGKILL)
    check("a job that is stopped is gone, with everything in it", not left, left)
    r = job("claude", "echo ran", env={**os.environ, "PATH": str(BASE)})
    check("without bubblewrap a job is refused, never run unsandboxed", r.returncode == 125 and "There is no sandbox on this computer" in r.stderr
          and "Nothing was started" in r.stderr and "ran" not in r.stdout, r.stdout + r.stderr)
    import look
    if shutil.which("tmux") and look.browser():
        box = sandbox.Box([PROJECT])
        said = f"echo here; touch {CANARY}; timeout 2 tmux -S @@/s run-shell 'touch {CANARY}'; cat .env; sleep 30"
        shot = look.terminal(said, cwd=PROJECT, env=box.env(), wait=1.5, wrap=lambda folder: box.in_terminal(said.replace("@@", folder), PROJECT, folder))
        check("a program in the hidden terminal is in it too", "here" in shot["text"] and not got_out() and "KEY-WORDS" not in shot["text"], shot["text"])


try:
    if why := sandbox.why_not():
        print("SKIP there is no sandbox here:", why)
        sys.exit(0)
    parts = (normal_work, names, secrets, writing_outside, sockets, real_programs, git_traps, jobs_and_terminals)
    for part in [p for p in parts if not sys.argv[1:] or p.__name__ in sys.argv[1:]]:
        print(f"-- {part.__name__.replace('_', ' ')}")
        part()
finally:
    shutil.rmtree(SPARE, ignore_errors=True)
    shutil.rmtree(BASE, ignore_errors=True)
print(f"{done - len(failed)}/{done} passed" + (": " + "; ".join(failed) if failed else ""))
sys.exit(1 if failed else 0)
