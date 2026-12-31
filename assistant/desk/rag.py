"""
RAG (Retrieval-Augmented Generation) system — incremental index.

Indexes local documents into ChromaDB with sentence-transformer embeddings for semantic search
over code, notes and documents (text/code + PDF/DOCX/XLSX/PPTX/notebooks through the lazy media
helpers). Everything heavy stays lazy: chromadb/sentence-transformers are imported only on first
index/search, and unchanged files (hash+mtime manifest) are never re-read or re-embedded.

Storage is owner-only under the desk cache (CERYS_RAG_DIR or $CERYS_CACHE_DIR/chromadb, default
~/.cache/cerys/chromadb): 0700 directory, 0600 manifest; ignore rules, hidden dirs and
sensitive file names/locations are skipped. No network, no background indexing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

from rich.console import Console

console = Console()

# Lazy-loaded globals
_client = None
_collection = None
_embed_model = None

COLLECTION_NAME = "local_docs"

# File types to index by default (text/code + document formats extracted by media.py)
DEFAULT_EXTENSIONS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".go", ".rs", ".c", ".cpp", ".h",
    ".java", ".kt", ".swift", ".rb", ".php", ".sh", ".bash", ".fish",
    ".md", ".txt", ".rst", ".org", ".adoc",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".html", ".css", ".scss",
    ".sql", ".r", ".R", ".jl", ".lua", ".zig", ".nim",
    ".dockerfile", ".makefile",
}
DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".pptx", ".ipynb"}

# Skip these directories
SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "env", ".env", "dist", "build", ".next", ".cache", "target",
    ".idea", ".vscode", "vendor", "chromadb", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".tox", ".coverage", "nimcache",
}

CHUNK_SIZE = 1000  # characters per chunk
CHUNK_OVERLAP = 200
MAX_INDEX_FILES = 5000
MAX_FILE_BYTES = 10_000_000
MAX_TEXT_CHARS = 200_000
MAX_CHUNKS_PER_FILE = 400
MAX_MANIFEST_ENTRIES = 20000
MAX_SEARCH_CHARS = 12000

_SENSITIVE_WORDS = re.compile(
    r"(secret|credential|passw|api[_-]?key|apikey|private[_-]?key|token\.txt|tokens\.txt|"
    r"id_rsa|id_ed25519|\.pem$|\.key$|^\.env)", re.IGNORECASE)


class RagError(ValueError):
    """A safe-to-show RAG error."""


NOT_INSTALLED = "searching by meaning isn't installed here (desk/requirements-docs.txt, about 5 GB). Use grep_files instead."


def _cache_root() -> Path:
    override = os.environ.get("CERYS_CACHE_DIR")
    return Path(override).expanduser() if override else Path.home() / ".cache" / "cerys"


def chroma_dir() -> Path:
    override = os.environ.get("CERYS_RAG_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return _cache_root() / "chromadb"


def manifest_path() -> Path:
    return chroma_dir() / "index_manifest.json"


def _owner_dir(path: Path) -> Path:
    if path.is_symlink():
        raise RagError(f"refusing symlinked index directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _pins():
    import importlib.util
    spec = importlib.util.spec_from_file_location("cerys_model_pins", Path(__file__).resolve().parent.parent / "scripts" / "model_pins.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _get_embed_model():
    """Lazy-load the pinned embedding model; downloads are explicit and hash-verified."""
    global _embed_model
    if _embed_model is None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as e:
            raise RagError(NOT_INSTALLED) from e
        console.print("[dim]Loading embedding model (first time only)...[/dim]")
        pins = _pins()
        pin = pins.MINILM
        path = pins.cached(pin)
        if path is not None:
            _embed_model = SentenceTransformer(str(path), local_files_only=True)
        else:
            import config
            allowed = os.environ.get("CERYS_ALLOW_MODEL_DOWNLOADS", "").strip().lower() in ("1", "true", "yes", "on") or bool(config.load().get("rag_allow_download", False))
            if not allowed:
                raise RagError("the pinned embedding model isn't installed. Put its verified files in "
                               "data/models/all-MiniLM-L6-v2, or set rag_allow_download=true in the desk config "
                               "to fetch the pinned revision explicitly.")
            else:
                import net_ledger
                console.print("[dim]Fetching the pinned embedding model (first time only)...[/dim]")
                ok = False
                try:
                    local = pins.fetch(pin)
                    ok = True
                    _embed_model = SentenceTransformer(str(local), local_files_only=True)
                finally:
                    net_ledger.record_url("https://huggingface.co", "cerys.model_download", "internal", outcome="ok" if ok else "error")
        console.print("[dim]Embedding model ready.[/dim]")
    return _embed_model


def _get_collection():
    """Lazy-load ChromaDB client and collection."""
    global _client, _collection
    if _collection is None:
        try:
            import chromadb
            from chromadb.config import Settings
        except ImportError as e:
            raise RagError(NOT_INSTALLED) from e
        d = _owner_dir(chroma_dir())
        # Privacy first: Chroma's anonymized telemetry is opt-out; never send it.
        settings = Settings(anonymized_telemetry=False)
        _client = chromadb.PersistentClient(path=str(d), settings=settings)
        _collection = _client.get_or_create_collection(
            name=COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )
    return _collection


# ---------------------------------------------------------------------------
# Ignore / sensitive file rules
# ---------------------------------------------------------------------------

class _GitIgnore:
    """Minimal .gitignore support (root file only): comments, ! negation, **, *, ?, dirs."""

    def __init__(self, root: Path):
        self.rules: list[tuple[bool, bool, re.Pattern]] = []
        path = root / ".gitignore"
        try:
            text = path.read_text(encoding="utf-8", errors="replace")[:65536]
        except OSError:
            return
        for line in text.splitlines():
            raw = line.strip()
            if not raw or raw.startswith("#"):
                continue
            neg = raw.startswith("!")
            if neg:
                raw = raw[1:].strip()
            if not raw:
                continue
            dir_only = raw.endswith("/")
            raw = raw.rstrip("/")
            anchored = raw.startswith("/")
            raw = raw.lstrip("/")
            pat = self._to_regex(raw, anchored, dir_only)
            self.rules.append((neg, dir_only, pat))

    @staticmethod
    def _to_regex(pattern: str, anchored: bool, dir_only: bool) -> re.Pattern:
        out = []
        i = 0
        while i < len(pattern):
            ch = pattern[i]
            if ch == "*":
                if i + 1 < len(pattern) and pattern[i + 1] == "*":
                    i += 2
                    if i < len(pattern) and pattern[i] == "/":
                        i += 1
                        out.append("(?:.*/)?")
                    else:
                        out.append(".*")
                    continue
                out.append("[^/]*")
            elif ch == "?":
                out.append("[^/]")
            elif ch == "[":
                j = pattern.find("]", i + 1)
                if j == -1:
                    out.append(re.escape(ch))
                else:
                    cls = pattern[i + 1:j]
                    if cls.startswith("!"):
                        cls = "^" + cls[1:]
                    out.append("[" + cls.replace("\\", "\\\\") + "]")
                    i = j
            else:
                out.append(re.escape(ch))
            i += 1
        body = "".join(out)
        prefix = "" if anchored else "(?:.*/)?"
        suffix = "(?:/.*)?$" if not dir_only else "(?:/.*)?$"
        # A pattern matching a directory also matches everything under it.
        return re.compile("^" + prefix + body + suffix)

    def ignored(self, rel: str, is_dir: bool = False) -> bool:
        rel = rel.replace(os.sep, "/").strip("/")
        ignored = False
        for neg, dir_only, pat in self.rules:
            if dir_only and not is_dir:
                # still applies to files inside that dir via suffix rule
                pass
            if pat.match(rel):
                ignored = not neg
        return ignored


def _sensitive_path(p: Path, root: Path | None = None) -> bool:
    try:
        import safety
        if safety.is_sensitive(p):
            return True
        if safety.Safety.shared_rule("sensitive").reason(p):
            return True
    except Exception:
        pass
    name = p.name
    if _SENSITIVE_WORDS.search(name):
        return True
    for part in p.parts:
        if part in (".ssh", ".gnupg", ".aws", ".kube", ".docker", ".password-store", ".pki",
                    ".mozilla", ".thunderbird", "keyrings", ".git-credentials"):
            return True
    if root is not None:
        try:
            rel = p.relative_to(root)
        except ValueError:
            rel = p
    else:
        rel = p
    for part in rel.parts[:-1]:
        if part.startswith(".") and part not in (".well-known",):
            return True
    return False


def collect_files(path: Path, extensions: set[str], max_files: int = MAX_INDEX_FILES) -> list[Path]:
    """Deterministic list of indexable files under `path` (file or directory), applying ignore
    rules, hidden/skip dirs, size caps and sensitive-name exclusion. Bounded by max_files."""
    asked = Path(path).expanduser()
    if asked.is_symlink():
        raise RagError(f"refusing symlinked path: {asked}")
    p = asked.resolve()
    if not p.exists():
        raise RagError(f"Path not found: {p}")
    if _sensitive_path(p):
        raise RagError(f"refusing to index a sensitive location: {p}")
    if p.is_file():
        if p.is_symlink() or not p.is_file():
            return []
        return [p]
    gi = _GitIgnore(p)
    files: list[Path] = []
    for root, dirs, filenames in os.walk(p):
        rootp = Path(root)
        rel_root = rootp.relative_to(p)
        dirs[:] = sorted(
            d for d in dirs
            if d not in SKIP_DIRS and not d.startswith(".")
            and not gi.ignored(str(rel_root / d) if str(rel_root) != "." else d, is_dir=True)
            and not _sensitive_path(rootp / d, p))
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            fp = rootp / fname
            if fp.is_symlink():
                continue
            if fname.startswith(".") and _sensitive_path(fp, p):
                continue
            if fp.suffix.lower() not in extensions and fname.lower() not in (".makefile",):
                # allow known no-extension names such as Makefile/Dockerfile
                if fname.lower() not in ("makefile", "dockerfile"):
                    continue
            if fp.is_symlink():
                continue
            rel = str(fp.relative_to(p))
            if gi.ignored(rel, is_dir=False):
                continue
            if _sensitive_path(fp, p):
                continue
            try:
                st = fp.stat()
            except OSError:
                continue
            if not fp.is_file() or st.st_size > MAX_FILE_BYTES:
                continue
            files.append(fp)
            if len(files) >= max_files:
                return files
    return files


# ---------------------------------------------------------------------------
# Chunking + extraction + manifest
# ---------------------------------------------------------------------------

def _chunk_text(text: str, source: str) -> list[dict]:
    """Split text into overlapping chunks with metadata."""
    chunks = []
    if source.endswith((".py", ".js", ".ts", ".go", ".rs", ".java")):
        lines = text.split("\n")
        current_chunk = []
        current_len = 0

        for line in lines:
            current_chunk.append(line)
            current_len += len(line) + 1

            if current_len >= CHUNK_SIZE:
                chunk_text = "\n".join(current_chunk)
                chunks.append({
                    "text": chunk_text,
                    "source": source,
                    "chunk_id": f"{source}::{len(chunks)}",
                })
                overlap_lines = []
                overlap_len = 0
                for row in reversed(current_chunk):
                    if overlap_len + len(row) > CHUNK_OVERLAP:
                        break
                    overlap_lines.insert(0, row)
                    overlap_len += len(row) + 1
                current_chunk = overlap_lines
                current_len = overlap_len
                if len(chunks) >= MAX_CHUNKS_PER_FILE:
                    break

        if current_chunk and len(chunks) < MAX_CHUNKS_PER_FILE:
            chunks.append({
                "text": "\n".join(current_chunk),
                "source": source,
                "chunk_id": f"{source}::{len(chunks)}",
            })
    else:
        step = max(1, CHUNK_SIZE - CHUNK_OVERLAP)
        for i in range(0, len(text), step):
            chunk = text[i:i + CHUNK_SIZE]
            if chunk.strip():
                chunks.append({
                    "text": chunk,
                    "source": source,
                    "chunk_id": f"{source}::{i}",
                })
            if len(chunks) >= MAX_CHUNKS_PER_FILE:
                break
    return chunks


def _extract_text(fp: Path) -> str:
    """Text for one indexable file; documents go through the lazy media helpers."""
    suffix = fp.suffix.lower()
    if suffix in DOCUMENT_EXTENSIONS:
        import media
        try:
            text, _images = media.read_document(fp, str(fp), mode="text")
        except media.MediaError as e:
            raise RagError(str(e))
        return str(text or "")[:MAX_TEXT_CHARS]
    raw = fp.read_bytes()
    if b"\x00" in raw[:4096]:
        return ""
    return raw.decode("utf-8", errors="replace")[:MAX_TEXT_CHARS]


def _load_manifest() -> dict:
    path = manifest_path()
    data = {"files": {}}
    try:
        if path.is_symlink():
            return data
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("files"), dict):
            clean = {}
            for key, entry in raw["files"].items():
                if not isinstance(entry, dict) or not isinstance(key, str):
                    continue
                try:
                    ids = [str(i) for i in entry.get("chunk_ids") or [] if isinstance(i, str)]
                except Exception:
                    ids = []
                clean[key] = {
                    "mtime_ns": int(entry.get("mtime_ns") or 0),
                    "size": int(entry.get("size") or 0),
                    "sha256": str(entry.get("sha256") or ""),
                    "chunk_ids": ids,
                }
            data["files"] = clean
    except (OSError, ValueError, TypeError):
        pass
    return data


def _save_manifest(data: dict) -> None:
    path = manifest_path()
    parent = _owner_dir(path.parent)
    entries = data.get("files") or {}
    if len(entries) > MAX_MANIFEST_ENTRIES:
        # Keep the most recently updated entries.
        keep = sorted(entries.items(), key=lambda kv: kv[1].get("mtime_ns", 0), reverse=True)
        entries = dict(keep[:MAX_MANIFEST_ENTRIES])
        data["files"] = entries
    tmp = parent / (path.name + ".tmp")
    payload = json.dumps(data, indent=2)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(payload)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _chunk_ids(chunks: list[dict]) -> list[str]:
    return [hashlib.md5(c["chunk_id"].encode("utf-8")).hexdigest() for c in chunks]


def _delete_ids(collection, ids: list[str]) -> None:
    if not ids:
        return
    try:
        for i in range(0, len(ids), 256):
            collection.delete(ids=ids[i:i + 256])
    except Exception:
        pass


def _as_lists(encoded) -> list:
    if hasattr(encoded, "tolist"):
        return encoded.tolist()
    return [list(row) for row in encoded]


def _embed_and_upsert(collection, model, chunks: list[dict], ids: list[str]) -> None:
    batch_size = 64
    for i in range(0, len(chunks), batch_size):
        batch_chunks = chunks[i:i + batch_size]
        batch_ids = ids[i:i + batch_size]
        texts = [c["text"] for c in batch_chunks]
        metadatas = [{"source": c["source"], "chunk_id": c["chunk_id"]} for c in batch_chunks]
        embeddings = _as_lists(model.encode(texts, show_progress_bar=False))
        collection.upsert(ids=batch_ids, embeddings=embeddings, documents=texts,
                          metadatas=metadatas)


def _index_path(path: Path, file_types: str = "", force: bool = False) -> tuple[str, dict]:
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise RagError(f"Path not found: {p}")
    if file_types:
        extensions = {"." + ext.strip().lstrip(".").lower()
                      for ext in str(file_types).split(",") if ext.strip()}
    else:
        extensions = DEFAULT_EXTENSIONS | DOCUMENT_EXTENSIONS
    files = collect_files(p, extensions)
    if not files:
        if p.is_file():
            return f"File {p} is not indexable (unsupported type, hidden or sensitive).", {
                "files": 0, "changed": 0, "unchanged": 0, "removed": 0, "skipped": 0,
                "chunks": 0}
        return f"No indexable files found in {p}", {
            "files": 0, "changed": 0, "unchanged": 0, "removed": 0, "skipped": 0, "chunks": 0}

    manifest = _load_manifest()
    entries = manifest["files"]
    scope_root = p
    current_keys = {str(fp) for fp in files}
    # Entries belonging to this path/scope that disappeared are removed below.
    if p.is_file():
        scope_keys = [k for k in entries if k == str(p)]
    else:
        prefix = str(p).rstrip(os.sep) + os.sep
        scope_keys = [k for k in entries if k.startswith(prefix)]

    removed_entries: list[tuple[str, dict]] = [(k, entries[k]) for k in scope_keys
                                               if k not in current_keys]

    pending_chunks: list[dict] = []
    pending_ids: list[str] = []
    pending_files: dict[str, dict] = {}
    obsolete_ids: list[str] = []
    changed_files = 0
    unchanged = 0
    skipped = 0
    seen_files = 0
    mtime_dirty = False

    for fp in files:
        key = str(fp)
        seen_files += 1
        try:
            st = fp.stat()
        except OSError:
            skipped += 1
            continue
        old = entries.get(key)
        if (not force and old and old.get("mtime_ns") == st.st_mtime_ns
                and old.get("size") == st.st_size):
            unchanged += 1
            continue
        try:
            raw = fp.read_bytes()
        except OSError:
            skipped += 1
            continue
        digest = hashlib.sha256(raw).hexdigest()
        if not force and old and old.get("sha256") == digest:
            if old.get("mtime_ns") != st.st_mtime_ns or old.get("size") != st.st_size:
                entries[key] = {**old, "mtime_ns": st.st_mtime_ns, "size": st.st_size}
                mtime_dirty = True
            unchanged += 1
            continue
        try:
            text = _extract_text(fp)
        except (RagError, OSError) as e:
            skipped += 1
            if old:
                obsolete_ids.extend(old.get("chunk_ids") or [])
                entries.pop(key, None)
            continue
        chunks = _chunk_text(text, key) if text.strip() else []
        ids = _chunk_ids(chunks)
        old_ids = list((old or {}).get("chunk_ids") or [])
        if old_ids:
            obsolete_ids.extend(i for i in old_ids if i not in set(ids))
        pending_chunks.extend(chunks)
        pending_ids.extend(ids)
        pending_files[key] = {"mtime_ns": st.st_mtime_ns, "size": st.st_size,
                              "sha256": digest, "chunk_ids": ids}
        changed_files += 1

    for key, old in removed_entries:
        obsolete_ids.extend(old.get("chunk_ids") or [])
        entries.pop(key, None)
    removed_files = len(removed_entries)

    if pending_chunks or pending_ids or obsolete_ids:
        collection = _get_collection()
        if obsolete_ids:
            _delete_ids(collection, obsolete_ids)
        if pending_chunks:
            model = _get_embed_model()
            _embed_and_upsert(collection, model, pending_chunks, pending_ids)
        for key, entry in pending_files.items():
            entries[key] = entry
        _save_manifest(manifest)
    elif pending_files or removed_entries or mtime_dirty:
        for key, entry in pending_files.items():
            entries[key] = entry
        _save_manifest(manifest)

    stats = {
        "files": seen_files,
        "changed": changed_files,
        "unchanged": unchanged,
        "removed": removed_files,
        "skipped": skipped,
        "chunks": len(pending_chunks),
    }
    if changed_files == 0 and removed_files == 0:
        if skipped:
            return (f"Index up to date ({unchanged} files unchanged, {skipped} skipped in {p}).",
                    stats)
        return f"Index up to date ({unchanged} files unchanged in {p}).", stats
    detail = f", {unchanged} unchanged" if unchanged else ""
    detail += f", {removed_files} removed" if removed_files else ""
    detail += f", {skipped} skipped" if skipped else ""
    return (f"Indexed {len(pending_chunks)} chunks from {changed_files} new/changed files in {p}"
            f"{detail}.", stats)


def rag_index(path: str, file_types: str = "") -> str:
    """Index a directory (incrementally) for semantic search."""
    try:
        text, _stats = _index_path(Path(str(path)), file_types)
        return text
    except RagError as e:
        return f"Error: {e}"


def rag_search(query: str, n_results: int = 5) -> str:
    """Search indexed documents semantically."""
    q = str(query or "").strip()
    if not q:
        return "Error: a search query is required."
    try:
        collection = _get_collection()
        count = int(collection.count())
    except Exception as e:
        return f"Error: RAG index unavailable ({type(e).__name__}: {e})"
    if count == 0:
        return "No documents indexed yet. Use rag_index or codebase_search to index a directory first."
    try:
        n = max(1, min(int(n_results or 5), 20))
    except (TypeError, ValueError):
        n = 5
    try:
        model = _get_embed_model()
        query_embedding = _as_lists(model.encode([q], show_progress_bar=False))
        results = collection.query(
            query_embeddings=query_embedding,
            n_results=min(n, count),
            include=["documents", "metadatas", "distances"],
        )
    except Exception as e:
        return f"Error: RAG search failed ({type(e).__name__}: {e})"
    docs = (results or {}).get("documents") or [[]]
    metas = (results or {}).get("metadatas") or [[]]
    dists = (results or {}).get("distances") or [[]]
    if not docs or not docs[0]:
        return "No relevant results found."
    out = []
    total = 0
    for doc, meta, dist in zip(docs[0], metas[0], dists[0]):
        similarity = 1 - dist
        source = (meta or {}).get("source", "unknown")
        block = f"--- [{source}] (relevance: {similarity:.2f}) ---\n{doc}"
        if out and total + len(block) > MAX_SEARCH_CHARS:
            break
        out.append(block)
        total += len(block) + 2
    return "\n\n".join(out)[:MAX_SEARCH_CHARS]


def codebase_search(query: str, path: str = ".", n_results: int = 5) -> str:
    """Incrementally refresh the index for `path`, then semantically search it."""
    q = str(query or "").strip()
    if not q:
        return "Error: a search query is required."
    try:
        index_text, stats = _index_path(Path(str(path or ".")))
    except RagError as e:
        return f"Error: {e}"
    result = rag_search(q, n_results)
    if result.startswith("Error:") or result.startswith("No documents"):
        return result
    if stats.get("changed") or stats.get("removed"):
        return f"Index: {index_text}\n\n{result}"
    return result


def rag_clear() -> str:
    """Clear all indexed documents and the incremental manifest."""
    global _collection
    try:
        if _collection is not None and _client is not None:
            _client.delete_collection(COLLECTION_NAME)
            _collection = None
    except Exception:
        _collection = None
    try:
        mp = manifest_path()
        if mp.is_file() and not mp.is_symlink():
            mp.unlink()
    except OSError:
        pass
    return "Index cleared."
