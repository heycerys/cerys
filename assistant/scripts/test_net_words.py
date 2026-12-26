"""Which programs in a command go online (scripts/net_words.py). Runs nothing and sends nothing.

    .venv/bin/python scripts/test_net_words.py
"""
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import net_words as net  # noqa: E402

results: list[bool] = []
TMP = Path(tempfile.mkdtemp(prefix="cerys-net-words-"))


def check(ok: bool, what: str, detail: object = "") -> None:
    results.append(bool(ok))
    if not ok:
        print(f"FAIL {what}  ({detail})")


FILES = {
    "fetch.py": "import json\nimport requests\nprint(requests.get('https://a.example').text)\n",
    "sum.py": "import json, socket\nprint(socket.gethostname())  # requests is not used\n",
    "here.py": "import httpx\nhttpx.get('http://127.0.0.1:8190/api')\n",
    "get.sh": "#!/bin/sh\n# don't stop at an apostrophe\nset -e\nwget https://a.example/x.tar.gz\n",
    "quiet.sh": "#!/bin/sh\necho curl\n",
    "outer.sh": "./get.sh\n",
    "loop.sh": "bash loop.sh\n" * 500 + "curl https://a.example\n",
    "sub/deep.py": "from urllib import request\n",
}
CASES = {
    # plain
    "curl https://a.example/x": "curl", "wget -qO- a.example": "wget", "/usr/bin/curl a.example": "curl", "ssh box uptime": "ssh", "scp a me@box:": "scp",
    "rsync -a a/ box:b/": "rsync", "rsync -a a/ b/": "", "ping -c1 a.example": "ping", "dig a.example": "dig", "gh pr create": "gh", "yt-dlp https://a.example/v": "yt-dlp",
    # only words
    "grep curl x.txt": "", "echo 'curl https://a.example'": "", "git commit -m 'fix: curl; wget x'": "", "which curl": "", "command -v wget": "", "curl --version": "", "man ssh": "",
    # this computer
    "curl -s http://localhost:8190/x": "", "curl localhost:8080": "", "curl http://[::1]:80/": "", "curl -d @x.json http://127.0.0.1:1/": "", "curl http://localhost.a.example/": "curl",
    "curl http://localhost@a.example/": "curl", "curl -x a.example:80 http://localhost/": "curl", "curl http://localhost/ https://a.example/": "curl", "nc -l 9000": "", "nc a.example 80": "nc",
    # git
    "git push": "git", "git -C ~/a push": "git", "git pull --rebase": "git", "git clone https://a.example/x": "git", "git clone /tmp/x y": "", "git fetch ../other": "", "git status": "", "git remote -v": "",
    "git remote update": "git", "git submodule update --init": "git", "git lfs pull": "git", "git log origin/main": "",
    # packages
    "pip install x": "pip", "pip3 install x": "pip", "python -m pip install x": "pip", "pip list": "", "uv pip install x": "uv", "uv pip list": "", "uv sync": "uv", "uv run x.py": "", "npm ci": "npm", "npm run build": "",
    "npm test": "", "yarn": "yarn", "cargo build": "", "cargo add x": "cargo", "go mod tidy": "go", "go build": "", "sudo pacman -Syu": "pacman", "pacman -Qi x": "", "pacman -Ss x": "", "yay -Ss x": "yay",
    "apt-get update": "apt-get", "docker pull x": "docker", "docker compose up -d": "", "docker ps": "", "npx x": "npx",
    # wrapped
    "timeout 5 curl a.example": "curl", "env A=b curl a.example": "curl", "sudo -u me curl a.example": "curl", "bash -lc 'wget a.example'": "wget", "sh -c \"echo; ssh box\"": "ssh", "eval \"curl a.example\"": "curl",
    "ls | xargs -n 1 wget": "wget", "find . -name x -exec curl -T {} a.example \\;": "curl", "for u in a b; do curl $u; done": "curl", "if curl -sf a.example; then echo; fi": "curl", "! curl a.example": "curl",
    "X=$(curl -s a.example) && echo $X": "curl", 'echo "now $(dig a.example)"': "dig", "echo `whois a.example`": "whois", "curl \\\n  -s \\\n  a.example": "curl", "cat x > /dev/tcp/a.example/80": "bash", "cat </dev/tcp/127.0.0.1/80": "",
    # more than one, each once
    "git pull && npm install && git push": "git npm", "curl a.example; curl b.example": "curl",
    # code
    "python3 -c 'import json, requests; requests.get(1)'": "python", "python -c 'print(1)'": "", "python3 - <<'EOF'\nimport httpx\nEOF": "python", "python3 <<EOF\nprint(1)\nEOF": "", "bash <<'EOF'\ncurl a.example\nEOF": "curl",
    "cat > a.sh <<'EOF'\ncurl a.example\nEOF": "", "cat > a.sh <<'EOF'\ncurl a.example\nEOF\nssh box": "ssh", "node -e 'fetch(\"https://a.example\")'": "node", "node -e 'fetch(\"http://localhost:1\")'": "", "node build.js": "",
    "python -m http.server": "",
    # scripts it names
    "python fetch.py": "python", "python3 -u fetch.py x": "python", "python sum.py": "", "python here.py": "", "./get.sh": "wget", "bash get.sh": "wget", "sh quiet.sh": "", "./outer.sh": "wget", "source get.sh": "wget",
    "cd sub && python deep.py": "python", "python deep.py": "", "./missing.sh": "", "bash loop.sh": "curl",
    # pages and films
    "firefox": "", "xdg-open https://a.example": "xdg-open", "xdg-open notes.pdf": "", "xdg-open http://localhost:3000": "", "mpv film.mkv": "", "ffmpeg -i https://a.example/v.m3u8 x.mp4": "ffmpeg",
    # can't be read
    "": "", "   ": "", "broken 'quote curl": "", "&&": "", "curl": "curl", "$X a.example": "",
}

if __name__ == "__main__":
    try:
        for name, text in FILES.items():
            (TMP / name).parent.mkdir(exist_ok=True)
            (TMP / name).write_text(text)
        for command, want in CASES.items():
            got = net.programs(command, TMP)
            check(got == want.split(), repr(command), f"{got}, wanted {want.split()}")
        check(net.file(TMP / "fetch.py") == ["python"] and net.file(TMP / "get.sh") == ["wget"] and net.file(TMP / "nothing.sh") == [], "a script file that is run")
        check(net.code("import httpx\n") == ["python"] and net.code("x = 'import requests'\n") == [], "Python source")

        # Never a word of the owner's: only names from the lists come out.
        secret = net.programs("curl https://SECRETWORD.example/SECRETWORD; ./SECRETWORD.sh; SECRETWORD; ssh SECRETWORD; bash -c 'SECRETWORD | nc SECRETWORD 1'", TMP)
        check(secret == ["curl", "ssh", "nc"], "only names it knows", secret)
        known = net._ONLINE | set(net._VERBS) | net._OPENS | net._SCRIPTED | {"rsync", "pacman", "yay", "paru", "bash", "python"}
        check(all(re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", n) for n in known), "every name fits in a row")

        # It must not hold up a command, whatever is in it.
        for what, text in {"a long line": "curl a.example; " * 40_000, "open quotes": "'\n" * 50_000, "here-documents": "<<a\n" * 30_000, "brackets": "$(" * 50_000, "nested": "$(a " * 3000 + ")" * 3000,
                           "backticks": "`" * 50_001, "imports": "import " * 15_000, "dots": "a." * 50_000, "a script that calls itself": "bash loop.sh; " * 3000}.items():
            t = time.monotonic()
            net.programs(text, TMP)
            net.code(text)
            took = time.monotonic() - t
            check(took < 10, f"{what}: quick", f"{took:.1f} s")
            print(f"  {what}: {took * 1000:.0f} ms")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{results.count(True)}/{len(results)} passed")
    sys.exit(1 if results.count(False) else 0)
