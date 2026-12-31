"""Root-confined file API for the cockpit's native editor.

One root, text files only, no shell and no network.  The editor PTY keeps its
own rule (registered command, no file API); this module is the editor's
separate, narrow boundary.

Refused: anything outside the root after resolution, symlinks that leave the
root (or any symlink target), sensitive names, VCS internals, dependency and
cache directories.  Reads and writes are capped at 2 MiB; writes are atomic and
preserve an existing file mode.  A write names the version it started from, and a
file that changed on disk since then is not overwritten.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import tempfile
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
MAX_BYTES = 2 * 1024 * 1024
MAX_ENTRIES = 500
MAX_FILES = 2000
MAX_SEARCH_FILES = 2000
MAX_SEARCH_BYTES = 32 * 1024 * 1024
MAX_SEARCH_HITS = 200
MAX_SEARCH_QUERY = 200
MAX_SEARCH_LINE = 240
MAX_ROOTS = 40

DENY_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".tox", "dist", "build", "target",
    "venv", ".venv", "env", ".cache", "coverage",
    # Owner secret stores: never browse or search them, even when the chosen
    # root is $HOME. `validate_root` also refuses these as roots.
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".pki",
    ".password-store", ".mozilla", ".thunderbird", ".config", ".local",
    "Keychains",
}
# Matched against the lower-case name. The owner's rule for every tool: `.env`,
# `*.key`, `*secret*`; the rest are the usual homes of a key or of what was typed.
DENY_NAMES = (
    ".env", ".env.*", "*.env", "*.env.*", "*secret*",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    "*.key", "*.pem", "*.p12", "*.pfx", "*.kdbx", "*.jks", "*.keystore",
    "credentials", "credentials.*", "*credentials.json", "service-account*.json",
    ".git-credentials", ".netrc", ".pgpass", ".npmrc", ".pypirc", ".vault-token",
    ".htpasswd", ".claude.json", "wallet.dat", "known_hosts", "authorized_keys",
    ".*_history", ".*_history-*", ".*_history.*", ".*-hsts",      # bash leaves copies: .bash_history-12345.tmp
    ".lesshst", ".viminfo", ".xauthority",
)
DENY_ROOTS = {
    ".ssh", ".gnupg", ".config", ".local", ".cache", ".password-store",
    ".mozilla", ".thunderbird", ".aws", ".kube", "Keychains",
}

# What a file is, for its colours (ui/src/lib/languages.js): by its whole name, else by its ending, else by a script's first line. The names on the
# left are the ones that file or highlight.js knows; ui/tests/languages.mjs checks each of them.
_ENDINGS = {
    "javascript": "js mjs cjs json5", "typescript": "ts mts cts", "tsx": "tsx", "jsx": "jsx", "python": "py pyi pyw bzl", "shell": "sh bash zsh ksh ebuild", "fish": "fish",
    "json": "json jsonc jsonl ndjson geojson webmanifest ipynb code-workspace", "yaml": "yaml yml", "toml": "toml", "markdown": "md markdown mdx",
    "ini": "ini cfg conf cnf desktop service socket timer mount target path slice nmconnection editorconfig gitconfig rules",
    "properties": "properties", "html": "html htm xhtml svelte vue", "xml": "xml svg xsd xsl xslt plist rss atom xaml csproj iml ui",
    "css": "css", "scss": "scss", "less": "less", "rust": "rs", "c": "c h", "cpp": "cpp cc cxx hpp hh hxx ino cu cuh", "csharp": "cs", "objectivec": "m mm",
    "go": "go", "java": "java", "kotlin": "kt kts", "groovy": "groovy gradle", "scala": "scala sc", "swift": "swift", "dart": "dart", "nim": "nim nims nimble",
    "lua": "lua", "ruby": "rb rake gemspec", "perl": "pl pm", "php": "php", "r": "r", "julia": "jl", "elixir": "ex exs", "erlang": "erl hrl", "haskell": "hs", "ocaml": "ml mli",
    "fsharp": "fs fsx", "clojure": "clj cljs edn", "lisp": "lisp el", "scheme": "scm", "elm": "elm", "crystal": "cr", "solidity": "sol", "x86asm": "asm s", "glsl": "glsl vert frag comp",
    "sql": "sql", "graphql": "graphql gql", "protobuf": "proto", "latex": "tex sty cls", "vim": "vim", "powershell": "ps1 psm1", "dos": "bat cmd", "awk": "awk", "tcl": "tcl",
    "nix": "nix", "cmake": "cmake", "makefile": "mk mak", "diff": "diff patch", "asciidoc": "adoc asciidoc", "csv": "csv", "tsv": "tsv tab", "http": "http", "handlebars": "hbs", "ada": "adb ads", "vhdl": "vhd vhdl",
}
LANGUAGES = {f".{ending}": language for language, endings in _ENDINGS.items() for ending in endings.split()}
_NAMES = {
    "shell": ".bashrc .bash_profile .bash_logout .bash_aliases .profile .zshrc .zprofile .zshenv .xinitrc .xprofile bashrc bash_profile zshrc pkgbuild apkbuild",
    "toml": "cargo.lock uv.lock poetry.lock pdm.lock", "json": "flake.lock composer.lock .babelrc .eslintrc .prettierrc", "yaml": ".clang-format .clang-tidy pubspec.lock",
    "ini": ".editorconfig .gitconfig .gitmodules .gitignore .gitattributes .dockerignore .npmignore .flake8 .pylintrc requirements.txt constraints.txt",
    "makefile": "makefile gnumakefile", "dockerfile": "dockerfile containerfile", "cmake": "cmakelists.txt", "vim": ".vimrc vimrc", "ruby": "gemfile rakefile vagrantfile",
    "groovy": "jenkinsfile", "nginx": "nginx.conf", "apache": ".htaccess httpd.conf apache2.conf", "python": "sconstruct sconscript",
}
NAMES = {name: language for language, names in _NAMES.items() for name in names.split()}
SCRIPT = re.compile(r"#!\s*\S*/(?:env\s+(?:-S\s+)?)?(?:\S*/)?(python|bash|sh|zsh|dash|ksh|fish|node|deno|bun|perl|ruby|lua|php|awk|gawk|Rscript|make)[\d.]*(?:\s|$)")
SCRIPTS = {"python": "python", "fish": "fish", "node": "javascript", "deno": "typescript", "bun": "typescript", "perl": "perl", "ruby": "ruby", "lua": "lua", "php": "php", "awk": "awk",
           "gawk": "awk", "Rscript": "r", "make": "makefile"}


def _language(name: str, text: str = "") -> str:
    lower = name.lower()
    if found := NAMES.get(lower) or LANGUAGES.get("." + lower.rpartition(".")[2] if "." in lower else ""):
        return found
    if lower.startswith(("dockerfile.", "containerfile.")):
        return "dockerfile"
    if "." not in name.lstrip(".") and (script := SCRIPT.match(text[:200])):
        return SCRIPTS.get(script[1], "shell")
    return "text"


def _sensitive(name: str) -> bool:
    lower = name.lower()
    return any(fnmatchcase(lower, pattern) for pattern in DENY_NAMES)


def _rev(data: bytes) -> str:
    """The version of a file's content, for "has it changed since I read it?"."""
    return hashlib.sha256(data).hexdigest()


class EditorConflict(ValueError):
    """The file on disk is not the one this edit started from."""


class EditorData:
    """List, read and write text files under one owner-configured root."""

    def __init__(self, root: str | Path | None = None):
        launch = os.environ.get("CERYS_APP_WORKDIR") or ""
        if launch and not Path(launch).expanduser().is_dir():
            launch = ""
        override = root or os.environ.get("CERYS_APP_EDITOR_ROOT") or launch or ROOT
        self.root = Path(override).expanduser().resolve()
        if not self.root.is_dir():
            raise ValueError(f"editor root is not a directory: {self.root}")

    @classmethod
    def from_default(cls) -> "EditorData":
        return cls()

    # -- paths ----------------------------------------------------------
    def info(self) -> dict:
        return {"root": str(self.root), "name": self.root.name}

    def _resolve(self, rel: Any, *, allow_root: bool = False) -> Path:
        text = "" if rel is None else str(rel).strip()
        if "\x00" in text:
            raise ValueError("invalid path")
        if Path(text).is_absolute() or text.startswith(("/", "~")):
            raise ValueError("a relative path inside the editor root is required")
        target = (self.root / text).resolve() if text not in ("", ".") else self.root
        try:
            relative = target.relative_to(self.root)
        except ValueError as exc:
            raise ValueError("path is outside the editor root") from exc
        if not allow_root and not relative.parts:
            raise ValueError("a file inside the editor root is required")
        for part in relative.parts:
            if part in DENY_DIRS:
                raise ValueError(f"refused directory: {part}")
            if _sensitive(part):
                raise ValueError(f"refused sensitive path: {part}")
        return target

    def _reject_symlinks(self, rel: Any, message: str) -> None:
        """Refuse any symlink component along ``rel`` (including trailing-space or parent symlinks)."""
        text = "" if rel is None else str(rel).strip()
        if not text or text == ".":
            return
        cur = self.root
        for part in Path(text).parts:
            if part in ("", "."):
                continue
            cur = cur / part
            if cur.is_symlink():
                raise ValueError(message)

    def _relative(self, target: Path) -> str:
        return target.relative_to(self.root).as_posix()

    # -- read -----------------------------------------------------------
    def tree(self, rel: Any = "") -> dict:
        target = self._resolve(rel, allow_root=True)
        if not target.is_dir():
            raise ValueError("not a directory")
        entries = []
        try:
            with os.scandir(target) as scan:
                rows = sorted(scan, key=lambda item: (not item.is_dir(),
                                                      item.name.lower()))
        except OSError as exc:
            raise ValueError(f"cannot list directory: {exc}") from exc
        for item in rows:
            if len(entries) >= MAX_ENTRIES:
                break
            name = item.name
            if name in DENY_DIRS or _sensitive(name):
                continue
            path = target / name
            try:
                if path.is_symlink():
                    resolved = path.resolve()
                    rel_parts = resolved.relative_to(self.root).parts
                    if any(part in DENY_DIRS or _sensitive(part) for part in rel_parts):
                        continue
                st = path.stat()
            except (OSError, ValueError):
                continue
            kind = "dir" if path.is_dir() else "file"
            if kind == "file" and not stat.S_ISREG(st.st_mode):
                continue
            if kind == "file" and st.st_size > MAX_BYTES:
                continue
            entries.append({
                "name": name,
                "path": self._relative(path),
                "type": kind,
                "size": int(st.st_size),
                "mtime": float(st.st_mtime),
            })
        return {
            "root": str(self.root),
            "path": self._relative(target) if target != self.root else "",
            "parent": (self._relative(target.parent)
                       if target != self.root else ""),
            "entries": entries,
            "truncated": len(entries) >= MAX_ENTRIES,
        }

    def read(self, rel: Any) -> dict:
        target = self._resolve(rel)
        if target.is_dir():
            raise ValueError("is a directory")
        if not target.is_file():
            raise ValueError("file not found")
        try:
            st = target.stat()
        except OSError as exc:
            raise ValueError(f"cannot stat file: {exc}") from exc
        if st.st_size > MAX_BYTES:
            raise ValueError("file is larger than 2 MiB")
        try:
            raw = target.read_bytes()
        except OSError as exc:
            raise ValueError(f"cannot read file: {exc}") from exc
        if b"\x00" in raw[:8192]:
            raise ValueError("binary file; the editor opens text only")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("file is not UTF-8 text") from exc
        return {
            "path": self._relative(target),
            "text": text,
            "bytes": len(raw),
            "mtime": float(st.st_mtime),
            "rev": _rev(raw),
            "language": _language(target.name, text),
        }

    # -- write ----------------------------------------------------------
    def _unchanged(self, target: Path, base: str) -> None:
        """``base`` is the ``rev`` last read, or "" for a file that must not be there yet."""
        try:
            now = _rev(target.read_bytes()) if target.is_file() else ""
        except OSError as exc:
            raise ValueError(f"cannot read file: {exc}") from exc
        if now == base:
            return
        if not base:
            raise EditorConflict("a file with that name already exists")
        raise EditorConflict("the file was deleted on disk since you opened it" if not now
                             else "the file changed on disk since you opened it")

    def write(self, rel: Any, text: Any, base: Any = None) -> dict:
        """``base``: see ``_unchanged``. ``None`` writes whatever is there."""
        target = self._resolve(rel)
        self._reject_symlinks(rel, "refusing to write through a symlink")
        if target.is_symlink():
            raise ValueError("refusing to write through a symlink")
        if not isinstance(text, str):
            raise ValueError("text is required")
        data = text.encode("utf-8")
        if len(data) > MAX_BYTES:
            raise ValueError("write is larger than 2 MiB")
        parent = target.parent
        if not parent.is_dir():
            raise ValueError("parent directory does not exist")
        if target.is_symlink():
            raise ValueError("refusing to write through a symlink")
        if target.exists() and target.is_dir():
            raise ValueError("is a directory")
        if base is not None:
            if not isinstance(base, str):
                raise ValueError("the version must be text")
            self._unchanged(target, base)
        existing_mode = None
        if target.exists():
            try:
                existing_mode = stat.S_IMODE(target.stat().st_mode)
            except OSError:
                existing_mode = None
        fd, tmp_name = tempfile.mkstemp(prefix=".cerys-desktop-edit-", dir=str(parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_name, existing_mode if existing_mode is not None else 0o644)
            os.replace(tmp_name, target)
        except OSError as exc:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise ValueError(f"cannot write file: {exc}") from exc
        st = target.stat()
        return {
            "path": self._relative(target),
            "bytes": len(data),
            "mtime": float(st.st_mtime),
            "rev": _rev(data),
            "language": _language(target.name, data[:200].decode("utf-8", "replace")),
        }

    def mkdir(self, rel: Any) -> dict:
        target = self._resolve(rel)
        self._reject_symlinks(rel, "refusing to create directory through a symlink")
        if target.exists():
            raise ValueError("path already exists")
        try:
            target.mkdir(mode=0o755)
        except OSError as exc:
            raise ValueError(f"cannot create directory: {exc}") from exc
        return {"path": self._relative(target), "type": "dir"}

    def files(self, limit: int = MAX_FILES) -> dict:
        """Flat text-file index for quick open, never following symlinks."""
        rows: list[dict] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            base = Path(dirpath)
            dirnames[:] = sorted(
                name for name in dirnames
                if name not in DENY_DIRS and not _sensitive(name)
                and not (base / name).is_symlink()
            )
            for name in sorted(filenames):
                if len(rows) >= limit:
                    break
                if _sensitive(name):
                    continue
                path = base / name
                if path.is_symlink():
                    continue
                try:
                    st = path.stat()
                except OSError:
                    continue
                if st.st_size > MAX_BYTES or not stat.S_ISREG(st.st_mode):
                    continue
                rows.append({
                    "name": name,
                    "path": self._relative(path),
                    "size": int(st.st_size),
                    "mtime": float(st.st_mtime),
                })
            if len(rows) >= limit:
                break
        return {"root": str(self.root), "files": rows,
                "truncated": len(rows) >= limit}

    # -- roots ----------------------------------------------------------
    def available_roots(self) -> dict:
        """Known, safe roots for the chooser; never an arbitrary path."""
        home = Path.home().resolve()
        seen: set[str] = set()
        rows: list[dict] = []

        def add(path: Path) -> None:
            try:
                resolved = path.resolve()
            except OSError:
                return
            key = str(resolved)
            if key in seen or not resolved.is_dir():
                return
            seen.add(key)
            rows.append({
                "path": key,
                "name": resolved.name or key,
                "current": resolved == self.root,
            })

        add(self.root)
        add(ROOT)
        add(home)
        try:
            children = sorted(home.iterdir(), key=lambda item: item.name.lower())
        except OSError:
            children = []
        for child in children:
            if len(rows) >= MAX_ROOTS:
                break
            if child.name.startswith(".") or child.name in DENY_DIRS:
                continue
            if _sensitive(child.name):
                continue
            try:
                if child.is_symlink() or not child.is_dir():
                    continue
            except OSError:
                continue
            add(child)
        return {"current": str(self.root), "roots": rows}

    @staticmethod
    def validate_root(value: Any, *, current: Any = None) -> Path:
        """Accept a directory under home/repo/the current root, never a secret tree."""
        text = "" if value is None else str(value).strip()
        if not text or "\x00" in text:
            raise ValueError("a directory path is required")
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            raise ValueError("an absolute directory path is required")
        try:
            resolved = candidate.resolve()
        except OSError as exc:
            raise ValueError(f"cannot resolve the directory: {exc}") from exc
        if not resolved.is_dir():
            raise ValueError("editor root is not a directory")
        if resolved == Path(resolved.anchor):
            raise ValueError("refusing the filesystem root")
        home = Path.home().resolve()
        repo = ROOT.resolve()
        current_root = None
        if current:
            try:
                current_root = Path(current).expanduser().resolve()
            except OSError:
                current_root = None
        bases = [home, repo]
        if current_root is not None:
            bases.append(current_root)
        allowed = any(resolved == base or base in resolved.parents
                      for base in bases)
        if not allowed:
            raise ValueError(
                "editor root must be under the home directory, the repository, "
                "or the current root")
        # Refuse hidden/secret components introduced by the chosen root. The
        # home directory and the repository root themselves stay allowed.
        for base in (home, repo):
            if resolved == base or base not in resolved.parents:
                continue
            for part in resolved.relative_to(base).parts:
                if part.startswith(".") or part in DENY_DIRS or part in DENY_ROOTS:
                    raise ValueError(f"refused editor root: {part}")
                if _sensitive(part):
                    raise ValueError(f"refused sensitive editor root: {part}")
        if current_root is not None and current_root in resolved.parents:
            for part in resolved.relative_to(current_root).parts:
                if part.startswith(".") or part in DENY_DIRS or part in DENY_ROOTS:
                    raise ValueError(f"refused editor root: {part}")
                if _sensitive(part):
                    raise ValueError(f"refused sensitive editor root: {part}")
        return resolved

    # -- search ---------------------------------------------------------
    def search(self, query: Any, limit: int = MAX_SEARCH_HITS) -> dict:
        """Literal, case-insensitive search over bounded text files."""
        if not isinstance(query, str):
            raise ValueError("query is required")
        needle = query.strip()
        if not needle:
            raise ValueError("query is required")
        if len(needle) > MAX_SEARCH_QUERY:
            raise ValueError(f"query is longer than {MAX_SEARCH_QUERY} characters")
        try:
            limit = max(1, min(int(limit), MAX_SEARCH_HITS))
        except (TypeError, ValueError):
            limit = MAX_SEARCH_HITS
        lower = needle.lower()
        hits: list[dict] = []
        scanned_files = 0
        scanned_bytes = 0
        truncated = False
        stop = False
        for dirpath, dirnames, filenames in os.walk(self.root):
            base = Path(dirpath)
            dirnames[:] = sorted(
                name for name in dirnames
                if name not in DENY_DIRS and not _sensitive(name)
                and not (base / name).is_symlink()
            )
            for name in sorted(filenames):
                if stop:
                    break
                if len(hits) >= limit:
                    truncated = True
                    stop = True
                    break
                if scanned_files >= MAX_SEARCH_FILES:
                    truncated = True
                    stop = True
                    break
                if _sensitive(name):
                    continue
                path = base / name
                if path.is_symlink():
                    continue
                try:
                    st = path.stat()
                except OSError:
                    continue
                # Reading a named pipe would wait for ever for someone to write.
                if st.st_size > MAX_BYTES or not stat.S_ISREG(st.st_mode):
                    continue
                if scanned_bytes + st.st_size > MAX_SEARCH_BYTES:
                    truncated = True
                    stop = True
                    break
                try:
                    raw = path.read_bytes()
                except OSError:
                    continue
                scanned_files += 1
                scanned_bytes += len(raw)
                if b"\x00" in raw[:8192]:
                    continue
                text = raw.decode("utf-8", errors="replace")
                for line_no, line in enumerate(text.splitlines(), 1):
                    start = 0
                    lowered = line.lower()
                    while True:
                        index = lowered.find(lower, start)
                        if index < 0:
                            break
                        hits.append({
                            "path": self._relative(path),
                            "line": line_no,
                            "column": index + 1,
                            "text": line.strip()[:MAX_SEARCH_LINE],
                            "language": _language(name),
                        })
                        if len(hits) >= limit:
                            truncated = True
                            stop = True
                            break
                        start = index + len(lower)
                    if stop:
                        break
            if stop:
                break
        return {
            "available": True,
            "root": str(self.root),
            "query": needle,
            "hits": hits,
            "truncated": truncated,
            "scanned_files": scanned_files,
            "scanned_bytes": scanned_bytes,
        }

    def rename(self, rel: Any, to: Any) -> dict:
        source = self._resolve(rel)
        destination = self._resolve(to)
        if source == self.root or destination == self.root:
            raise ValueError("cannot rename the editor root")
        self._reject_symlinks(rel, "refusing to rename a symlink")
        self._reject_symlinks(to, "refusing to rename a symlink")
        if not source.exists():
            raise ValueError("source does not exist")
        if destination.exists():
            raise ValueError("destination already exists")
        if not destination.parent.is_dir():
            raise ValueError("destination parent does not exist")
        try:
            source.rename(destination)
        except OSError as exc:
            raise ValueError(f"cannot rename: {exc}") from exc
        return {"from": self._relative(source), "path": self._relative(destination),
                "type": "dir" if destination.is_dir() else "file"}

    def delete(self, rel: Any, *, recursive: bool = False) -> dict:
        target = self._resolve(rel)
        if target == self.root:
            raise ValueError("cannot delete the editor root")
        self._reject_symlinks(rel, "refusing to delete a symlink")
        if not target.exists():
            raise ValueError("path does not exist")
        kind = "dir" if target.is_dir() else "file"
        if kind == "dir":
            try:
                non_empty = any(target.iterdir())
            except OSError as exc:
                raise ValueError(f"cannot inspect directory: {exc}") from exc
            if non_empty and not recursive:
                raise ValueError("directory is not empty")
            try:
                shutil.rmtree(target)
            except OSError as exc:
                raise ValueError(f"cannot delete directory: {exc}") from exc
        else:
            try:
                target.unlink()
            except OSError as exc:
                raise ValueError(f"cannot delete file: {exc}") from exc
        return {"deleted": self._relative(target), "type": kind}
