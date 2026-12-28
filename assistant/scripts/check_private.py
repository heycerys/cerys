#!/usr/bin/env python3
"""Keep secrets and personal data out of git.

Run by the hooks in .githooks (enabled with `git config core.hooksPath .githooks`; deploy.sh does it):
    --staged        pre-commit: staged file names, added lines and the author/committer email
    --message FILE  commit-msg: the commit message
    --push REMOTE   pre-push: every commit about to be pushed (names, added lines, messages, emails)
By hand:
    --tree          every tracked file, in full
    --history [DIR] every commit on every ref (of another clone, even a bare one, if DIR is given;
                    the rules still come from this checkout)

It blocks:
- paths that hold user data or secrets (data/, workspace/, config/secrets.toml, keys, databases, audio, photos...);
- the real secret values on this machine (config/secrets.toml, the VAPID key, desktop Cerys's router_key),
  compared in memory;
- your own private strings: config/private_strings.txt (not in git, 0600; one per line, case-insensitive,
  `re:` for a regex, `#` for comments), the allowed logins in secrets.toml, and your global git email;
- common token formats (private keys, GitHub/Anthropic/OpenAI/AWS/Slack/Google/Tailscale/Hugging Face/Telegram).

It prints only where something was found and which rule matched, never the value. Stdlib only.
A line with `check_private: ok` is skipped (for test fixtures). `git commit --no-verify` skips the hook;
the pre-push hook still checks the commit.
"""
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

BLOCKED_PATHS = [
    (r"^(?:assistant/)?data/", "user data folder"),
    (r"^(?:assistant/)?workspace/", "user notes/files folder"),
    (r"(^|/)config/secrets\.toml$", "secrets file"),
    (r"(^|/)config/private_strings\.txt$", "private strings list"),
    (r"(^|/)LOCAL\.md$", "machine-specific notes"),
    (r"(^|/)\.env(\..*)?$", "environment file"),
    (r"\.(key|pem|p12|pfx|kdbx|keystore|jks|asc|gpg)$", "key file"),
    (r"(^|/)(id_rsa|id_ed25519|id_ecdsa|id_dsa)(\.pub)?$", "SSH key"),
    (r"^(?!contracts/v0/fixtures/)(?:.*/)?(\.netrc|\.npmrc|\.pypirc|\.git-credentials|credentials(\.json)?|.*secret.*)$", "credentials file"),
    (r"(^|/)push_vapid\.json$", "push key"),
    (r"\.(db|db-wal|db-shm|db-journal|sqlite|sqlite3)$", "database"),
    (r"\.(wav|mp3|m4a|aac|ogg|opus|flac|webm|mp4|mov)$", "audio/video"),
    (r"\.(jpe?g|heic|heif|webp|gif|bmp|tiff?)$", "photo"),
    (r"^(?!(?:(?:assistant/)?web/icons|apps/cockpit/src-tauri/icons|docs/images)/[^/]+$).*\.png$", "image outside the folders for them"),
    (r"\.(log)$|(^|/)nohup\.out$", "log file"),
]

SECRET_PATTERNS = [
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "private key"),
    (r"\bAKIA[0-9A-Z]{16}\b", "AWS access key"),
    (r"\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}", "GitHub token"),
    (r"\bsk-(ant-|proj-)?[A-Za-z0-9_-]{20,}", "Anthropic/OpenAI key"),
    (r"\b[a-z]{2,24}-mk-[A-Za-z0-9_-]{20,}", "Cerys model key"),
    (r"\bxox[abposr]-[A-Za-z0-9-]{10,}", "Slack token"),
    (r"\bAIza[0-9A-Za-z_-]{35}\b", "Google API key"),
    (r"\btskey-[A-Za-z0-9-]{10,}", "Tailscale key"),
    (r"\bhf_[A-Za-z0-9]{30,}", "Hugging Face token"),
    (r"\b\d{8,12}:AA[A-Za-z0-9_-]{33}(?![A-Za-z0-9_-])", "Telegram bot token"),
    (r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", "JWT"),
    (r"(?i)\b(token|secret|passw(or)?d|api[_-]?key|router_key|private_key|auth_key)\b[\"']?\s*[:=]\s*[\"'][^\"'\s]{16,}[\"']",
     "secret assignment"),
    (r"(?i)[a-z][a-z0-9+.-]*://(?![^/\s]*example)[^/\s:@]+:[^/\s@]+@", "URL with a password"),
]

OK_MARK = "check_private: ok"


def git_bytes(*args: str, root: Path, check: bool = True) -> bytes:
    # core.quotePath=false: otherwise a name with a letter like é comes back as "caf\\303\\251.md", quotes included, and no rule fits it
    r = subprocess.run(["git", "-C", str(root), "-c", "core.quotePath=false", *args], capture_output=True, check=False)
    if check and r.returncode != 0:
        raise SystemExit(f"check_private: git {args[0]} failed: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout


def git(*args: str, root: Path, check: bool = True) -> str:
    return git_bytes(*args, root=root, check=check).decode(errors="replace")


class Rules:
    def __init__(self, root: Path):
        self.root = root
        self.git_root = root        # where commits are read from (--history DIR)
        self.secrets: list[tuple[str, str]] = []   # (label, exact value)
        self.private: list[tuple[str, re.Pattern]] = []
        self._load()

    def _secret(self, label: str, value) -> None:
        if isinstance(value, str) and len(value.strip()) >= 8:
            self.secrets.append((label, value.strip()))

    def _private(self, label: str, text: str, regex: bool = False) -> None:
        text = text.strip()
        if len(text) < 4:
            return
        try:
            pat = re.compile(text if regex else re.escape(text), re.I)
        except re.error:
            print(f"check_private: ignoring bad regex in {label}", file=sys.stderr)
            return
        self.private.append((label, pat))

    def _load(self) -> None:
        root = self.root / "assistant" if (self.root / "assistant" / "config").is_dir() else self.root
        # 1. assistant secrets: every quoted value (token, allowed logins)
        p = root / "config/secrets.toml"
        if p.exists():
            txt = p.read_text(errors="replace")
            for m in re.finditer(r'^\s*([A-Za-z_]+)\s*=\s*(.*)$', txt, re.M):
                key, rest = m.groups()
                for v in re.findall(r'"([^"]*)"|\'([^\']*)\'', rest):
                    v = v[0] or v[1]
                    if key == "allowed_logins":
                        self._private("an allowed login (config/secrets.toml)", v)
                    else:
                        self._secret(f"config/secrets.toml {key}", v)
        # 2. Web Push key. Cerys keeps it in the brain's data folder (cerys.service's ASSISTANT_DATA_DIR), which
        #    a git hook doesn't see, so look there by name too; data/ is the inherited layout.
        datas = [Path(os.environ["ASSISTANT_DATA_DIR"])] if os.environ.get("ASSISTANT_DATA_DIR") else []
        for data in dict.fromkeys(datas + [Path.home() / ".local/share/cerys/data", root / "data"]):
            try:
                d = json.loads((data / "push_vapid.json").read_text())
                for line in d.get("private_pem", "").splitlines():
                    if line and not line.startswith("-----"):
                        self._secret("the VAPID private key", line)
                self._secret("the VAPID public key", d.get("public_key"))
            except (OSError, ValueError, AttributeError):
                pass
        # 3. desktop Cerys's keys: the desk's config
        for shown in ("~/.config/cerys/desk",):
            for name in ("config.json", "voice.json"):
                try:
                    d = json.loads((Path.home() / shown[2:] / name).read_text())
                except (OSError, ValueError):
                    continue
                if isinstance(d, dict):
                    for k, v in d.items():
                        if re.search(r"key|token|secret|pass|auth", k, re.I):
                            self._secret(f"{shown}/{name} {k}", v)
        # 4. your private strings (owner-only)
        p = root / "config/private_strings.txt"
        if p.exists():
            if stat.S_IMODE(p.stat().st_mode) & 0o077:
                os.chmod(p, 0o600)
            for i, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("re:"):
                    self._private(f"config/private_strings.txt line {i}", line[3:], regex=True)
                else:
                    self._private(f"config/private_strings.txt line {i}", line)
        # 5. your real email (global git config): commits should use a noreply address
        email = git("config", "--global", "--get", "user.email", root=root, check=False).strip()
        if email and not email.endswith("noreply.github.com"):
            self._private("your global git email", email)

    def check_path(self, path: str) -> list[str]:
        return [why for pat, why in BLOCKED_PATHS if re.search(pat, path, re.I)]

    def check_text(self, text: str) -> list[str]:
        if OK_MARK in text:
            return []
        found = [label for label, v in self.secrets if v in text]
        found += [label for label, pat in self.private if pat.search(text)]
        found += [why for pat, why in SECRET_PATTERNS if re.search(pat, text)]
        return found

    def check_bytes(self, blob: bytes) -> list[str]:
        found = [label for label, v in self.secrets if v.encode() in blob]
        text = blob.decode("latin-1")
        found += [label for label, pat in self.private if pat.search(text)]
        return found


class Report:
    def __init__(self):
        self.problems: list[str] = []

    def add(self, where: str, whys: list[str]) -> None:
        for why in dict.fromkeys(whys):
            self.problems.append(f"  {where}: {why}")


def names(*args: str, root: Path) -> list[str]:
    """File names from a git command, whatever is in them (-z: as they are, with a zero byte between)."""
    return [p for p in git(*args, "-z", root=root).split("\0") if p]


def binaries(*args: str, root: Path) -> list[str]:
    """The files that git counts as not text."""
    rows = [row.split("\t", 2) for row in names(*args, "--numstat", "--no-renames", root=root)]
    return [row[2] for row in rows if len(row) == 3 and row[:2] == ["-", "-"]]


def added_lines(diff: str):
    """Yield (path, line number, text) for every added line in a -U0 diff. A hunk's own header says how many lines it has, so a line of the
    file that looks like part of a diff ("++ heading") is still a line of the file. Split at \\n only: a form feed isn't the end of a line."""
    path, n, minus, plus = "", 0, 0, 0
    for line in diff.split("\n"):
        if minus and line.startswith("-"):
            minus -= 1
        elif plus and line.startswith("+"):
            plus -= 1
            yield path, n, line[1:]
            n += 1
        elif m := re.match(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line):
            minus, n, plus = int(m[1] or 1), int(m[2]), int(m[3] or 1)
        elif line.startswith("+++ "):
            path = line[4:].strip('"').removeprefix("b/")


def check_diff(rules: Rules, rep: Report, diff: str, prefix: str = "") -> None:
    for path, n, text in added_lines(diff):
        rep.add(f"{prefix}{path}:{n}", rules.check_text(text))


def check_binaries(rules: Rules, rep: Report, paths: list[str], rev: str, prefix: str = "") -> None:
    for path in paths:
        blob = git_bytes("show", f"{rev}:{path}", root=rules.git_root, check=False)
        rep.add(f"{prefix}{path} (binary)", rules.check_bytes(blob))


NOREPLY = re.compile(r"@users\.noreply\.github\.com$|^noreply@anthropic\.com$", re.I)


def check_identity(rules: Rules, rep: Report, email: str, where: str) -> None:
    if not NOREPLY.search(email) and any(pat.search(email) for _, pat in rules.private):
        rep.add(where, [f"commits would carry a private email; use your GitHub noreply address: "
                        f"git config user.email <id>+<user>@users.noreply.github.com"])


def check_commit(rules: Rules, rep: Report, sha: str) -> None:
    root, short = rules.git_root, sha[:9]
    show = ("show", "--format=", "--diff-filter=ACMR", "--first-parent", sha)
    for path in names(*show, "--name-only", root=root):
        rep.add(f"{short} {path}", rules.check_path(path))
    check_diff(rules, rep, git(*show, "-U0", "--no-color", "--no-ext-diff", "--no-renames", root=root), f"{short} ")
    check_binaries(rules, rep, binaries(*show, root=root), sha, f"{short} ")
    meta = git("show", "-s", "--format=%ae%n%ce%n%B", sha, root=root).split("\n", 2)
    for email in meta[:2]:
        check_identity(rules, rep, email, f"{short} author/committer")
    if len(meta) > 2:
        for i, line in enumerate(meta[2].splitlines(), 1):
            rep.add(f"{short} message line {i}", rules.check_text(line))


def main(argv: list[str]) -> int:
    root = Path(git("rev-parse", "--show-toplevel", root=Path.cwd()).strip())
    rules = Rules(root)
    rep = Report()
    mode = argv[1] if len(argv) > 1 else "--staged"

    if mode == "--staged":
        staged = ("diff", "--cached", "--diff-filter=ACMR")
        for path in names(*staged, "--name-only", root=root):
            rep.add(path, rules.check_path(path))
        check_diff(rules, rep, git(*staged, "-U0", "--no-color", "--no-ext-diff", "--no-renames", root=root))
        check_binaries(rules, rep, binaries(*staged, root=root), "")
        for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
            ident = git("var", var, root=root, check=False)
            m = re.search(r"<([^>]*)>", ident)
            if m:
                check_identity(rules, rep, m.group(1), "commit identity")
    elif mode == "--message":
        text = Path(argv[2]).read_text(errors="replace")
        for i, line in enumerate(text.splitlines(), 1):
            if not line.startswith("#"):
                rep.add(f"commit message line {i}", rules.check_text(line))
    elif mode == "--push":
        remote = argv[2] if len(argv) > 2 else "origin"
        zero = re.compile(r"^0+$")
        for line in sys.stdin.read().splitlines():
            parts = line.split()
            if len(parts) != 4 or zero.match(parts[1]):
                continue                                  # deleting a remote branch
            local, remote_sha = parts[1], parts[3]
            if zero.match(remote_sha):
                revs = git("rev-list", local, "--not", f"--remotes={remote}", root=root)
            else:
                known = subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"{remote_sha}^{{commit}}"],
                                       capture_output=True).returncode == 0
                revs = git("rev-list", f"{remote_sha}..{local}" if known else local, root=root)
            for sha in revs.split():
                check_commit(rules, rep, sha)
    elif mode == "--tree":
        for path in names("ls-files", root=root):
            rep.add(path, rules.check_path(path))
            try:
                blob = (root / path).read_bytes()
            except OSError:
                continue
            if b"\0" in blob[:8000]:
                rep.add(f"{path} (binary)", rules.check_bytes(blob))
                continue
            for n, text in enumerate(blob.decode(errors="replace").splitlines(), 1):
                rep.add(f"{path}:{n}", rules.check_text(text))
    elif mode == "--history":
        if len(argv) > 2:
            rules.git_root = Path(argv[2]).resolve()
        for sha in git("rev-list", "--all", root=rules.git_root).split():
            check_commit(rules, rep, sha)
    else:
        print(__doc__)
        return 2

    if rep.problems:
        print("check_private: blocked. Private data or secrets found (values not shown):", file=sys.stderr)
        for p in dict.fromkeys(rep.problems):
            print(p, file=sys.stderr)
        print("Remove them (or move them to config/secrets.toml / LOCAL.md, which are not in git), then try again.\n"
              "A test fixture line can be marked with `check_private: ok`.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
