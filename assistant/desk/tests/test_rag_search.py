"""P2.14 — incremental RAG index, codebase_search and symbol_search (temp dirs, fake embeddings)."""

import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path

import codesearch
import rag
import safety
import tools


def make_text_pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1", errors="replace")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n".encode() + b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)


class _Vec(list):
    def tolist(self):
        return list(self)


def _embed(text: str) -> _Vec:
    vec = [0.0] * 32
    for word in str(text or "").lower().split():
        idx = int(hashlib.md5(word.encode()).hexdigest(), 16) % 32
        vec[idx] += 1.0
    return _Vec(vec)


class FakeModel:
    def __init__(self):
        self.calls = 0
        self.texts = 0

    def encode(self, texts, show_progress_bar=False):
        self.calls += 1
        self.texts += len(texts)
        return [_embed(t) for t in texts]


class FakeCollection:
    def __init__(self):
        self.docs: dict[str, str] = {}
        self.meta: dict[str, dict] = {}
        self.emb: dict[str, list] = {}

    def upsert(self, ids, embeddings, documents, metadatas):
        for i, e, d, m in zip(ids, embeddings, documents, metadatas):
            self.docs[i] = d
            self.emb[i] = list(e)
            self.meta[i] = dict(m)

    def delete(self, ids):
        for i in ids:
            self.docs.pop(i, None)
            self.emb.pop(i, None)
            self.meta.pop(i, None)

    def count(self):
        return len(self.docs)

    def query(self, query_embeddings, n_results, include):
        q = list(query_embeddings[0])
        qn = math.sqrt(sum(x * x for x in q)) or 1.0

        def sim(idx):
            v = self.emb[idx]
            vn = math.sqrt(sum(x * x for x in v)) or 1.0
            return sum(a * b for a, b in zip(q, v)) / (qn * vn)

        ranked = sorted(self.docs, key=sim, reverse=True)[:n_results]
        return {
            "documents": [[self.docs[i] for i in ranked]],
            "metadatas": [[self.meta[i] for i in ranked]],
            "distances": [[1.0 - sim(i) for i in ranked]],
        }


class RagBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "proj"
        self.root.mkdir()
        self._env = {k: os.environ.get(k) for k in ("CERYS_CACHE_DIR", "CERYS_RAG_DIR")}
        os.environ["CERYS_CACHE_DIR"] = str(self.base / "cache")
        os.environ.pop("CERYS_RAG_DIR", None)
        self._project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(self.root)
        self._rag_state = (rag._client, rag._collection, rag._embed_model)
        self.model = FakeModel()
        self.collection = FakeCollection()
        rag._client = None
        rag._collection = self.collection
        rag._embed_model = self.model

    def tearDown(self):
        rag._client, rag._collection, rag._embed_model = self._rag_state
        tools.PROJECT_DIR = self._project
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def write(self, rel: str, text: str) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def sources(self):
        return {m["source"] for m in self.collection.meta.values()}


class RagIncrementalTest(RagBase):
    def test_incremental_index_ignores_hidden_sensitive_and_tracks_changes(self):
        a = self.write("src/a.py", "def alpha():\n    return 'needle alpha'\n")
        b = self.write("docs/b.md", "beta needle text\n")
        self.write("ignored.py", "needle ignored\n")
        self.write(".gitignore", "ignored.py\n")
        self.write(".env", "SECRET=needle\n")
        self.write("secrets.json", '{"secret": "needle"}\n')
        self.write(".hidden/c.py", "needle hidden dir\n")
        self.write(".hiddenfile.py", "needle hidden file\n")
        self.write("node_modules/pkg/d.js", "needle module\n")
        self.write("src/keep.py", "keep needle\n")
        manifest = rag.manifest_path()
        out = rag.rag_index(str(self.root))
        self.assertIn("Indexed", out)
        self.assertTrue(manifest.is_file())
        self.assertEqual(manifest.stat().st_mode & 0o777, 0o600)
        self.assertEqual(manifest.parent.stat().st_mode & 0o777, 0o700)
        srcs = self.sources()
        self.assertIn(str(a), srcs)
        self.assertIn(str(b), srcs)
        for bad in ("ignored.py", ".env", "secrets.json", ".hidden", ".hiddenfile.py",
                    "node_modules"):
            self.assertFalse(any(bad in s for s in srcs), bad)
        calls, texts = self.model.calls, self.model.texts
        self.assertGreaterEqual(calls, 1)
        # second pass: no reads/embeds
        out = rag.rag_index(str(self.root))
        self.assertIn("Index up to date", out)
        self.assertEqual(self.model.calls, calls)
        self.assertEqual(self.model.texts, texts)

        # modify one file: only that file re-embeds; old chunk ids disappear
        old_ids = set(json.loads(manifest.read_text())["files"][str(a)]["chunk_ids"])
        a.write_text("def alpha():\n    return 'gamma updated'\n")
        out = rag.rag_index(str(self.root))
        self.assertIn("1 new/changed", out)
        self.assertGreaterEqual(self.model.calls, calls + 1)
        self.assertGreater(self.model.texts, texts)
        new_ids = set(json.loads(manifest.read_text())["files"][str(a)]["chunk_ids"])
        self.assertTrue(old_ids)
        self.assertTrue(old_ids & new_ids or not any(i in self.collection.docs for i in old_ids))
        self.assertIn("gamma updated", "\n".join(self.collection.docs.values()))
        self.assertNotIn("needle alpha", "\n".join(self.collection.docs.values()))

        # mtime-only change (same content) does not re-embed
        b.write_text("beta needle text\n")
        os.utime(b, (1_000_000_000, 1_000_000_000))
        calls, texts = self.model.calls, self.model.texts
        out = rag.rag_index(str(self.root))
        self.assertIn("Index up to date", out)
        self.assertEqual(self.model.calls, calls)
        self.assertEqual(self.model.texts, texts)

        # deleting a file removes its chunks and manifest entry
        b.unlink()
        out = rag.rag_index(str(self.root))
        self.assertIn("1 removed", out)
        self.assertNotIn(str(b), self.sources())
        self.assertNotIn(str(b), json.loads(manifest.read_text())["files"])

    def test_document_ingestion_pdf_docx_notebook_and_bad_doc_skip(self):
        docx = self.root / "letter.docx"
        xml = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
               '<w:body><w:p><w:r><w:t>Hello DOCX quasar office</w:t></w:r></w:p></w:body>'
               '</w:document>')
        with zipfile.ZipFile(docx, "w") as zf:
            zf.writestr("word/document.xml", xml)
        (self.root / "paper.pdf").write_bytes(make_text_pdf("Hello PDF quasar"))
        nb = {"cells": [{"cell_type": "markdown", "metadata": {},
                         "source": ["# Notebook quasar header"]}],
              "metadata": {}, "nbformat": 4, "nbformat_minor": 5}
        (self.root / "nb.ipynb").write_text(json.dumps(nb))
        broken = self.root / "broken.docx"
        broken.write_bytes(b"not a zip")
        out = rag.rag_index(str(self.root))
        self.assertIn("Indexed", out)
        self.assertIn("skipped", out)
        all_docs = "\n".join(self.collection.docs.values())
        self.assertIn("Hello DOCX quasar office", all_docs)
        self.assertIn("Hello PDF quasar", all_docs)
        self.assertIn("Notebook quasar header", all_docs)
        self.assertIn(str(docx), self.sources())
        self.assertNotIn(str(broken), self.sources())
        result = rag.rag_search("quasar", 3)
        self.assertIn("letter.docx", result)
        self.assertIn("paper.pdf", result)
        self.assertIn("nb.ipynb", result)

    def test_codebase_search_refreshes_then_searches_and_clear(self):
        self.write("a.py", "def parser():\n    return 'alpha'\n")
        out = tools.codebase_search("parser", path=str(self.root))
        self.assertIn("Index:", out)
        self.assertIn("a.py", out)
        calls, texts = self.model.calls, self.model.texts
        out2 = tools.codebase_search("parser", path=str(self.root))
        self.assertNotIn("Index:", out2)
        self.assertEqual(self.model.calls, calls + 1)   # only the query embed, no re-index
        self.assertEqual(self.model.texts, texts + 1)
        self.write("b.py", "def quasar():\n    return 1\n")
        out3 = tools.codebase_search("quasar", path=str(self.root))
        self.assertIn("Index:", out3)
        self.assertIn("b.py", out3)
        self.assertTrue(tools.codebase_search("").startswith("Error:"))
        self.assertTrue(tools.codebase_search("x", path=str(self.root / "missing")).startswith("Error:"))
        self.assertIn("Index cleared", rag.rag_clear())
        self.assertFalse(rag.manifest_path().exists())

    def test_manifest_bad_json_and_empty_index(self):
        self.write("empty_dir/readme.txt", "   \n")
        self.assertIn("Indexed 0 chunks", rag.rag_index(str(self.root)))
        self.assertIn("Index up to date", rag.rag_index(str(self.root)))
        rag.manifest_path().parent.mkdir(parents=True, exist_ok=True)
        rag.manifest_path().write_text("not json")
        self.write("a.py", "print('hello')\n")
        out = rag.rag_index(str(self.root))
        self.assertIn("Indexed", out)
        self.assertTrue(rag.manifest_path().is_file())

    def test_rag_search_errors_and_empty(self):
        self.assertIn("No documents indexed", rag.rag_search("anything"))
        self.assertTrue(rag.rag_search("").startswith("Error:"))
        self.assertTrue(rag.rag_index(str(self.root / "nope")).startswith("Error:"))


class SymbolSearchTest(RagBase):
    def test_python_ast_and_regex_languages_and_filters(self):
        self.write("src/mod.py",
                   "def parse_value():\n    pass\n\nclass Parser:\n"
                   "    def parse(self):\n        pass\n\ndef other():\n    pass\n")
        self.write("web/app.js",
                   "export function parseThing(x) {\n  return x;\n}\n"
                   "class Widget {}\nconst parseConst = 1;\n")
        self.write("secrets.py", "def parse_secret():\n    pass\n")
        self.write(".gitignore", "ignored.js\n")
        self.write("ignored.js", "function parseIgnored() {}\n")
        out = tools.symbol_search("parse", path=str(self.root))
        self.assertIn("src/mod.py:1: def parse_value", out)
        self.assertIn("src/mod.py:5: def Parser.parse", out)
        self.assertIn("web/app.js:1: function parseThing", out)
        self.assertNotIn("parse_secret", out)
        self.assertNotIn("parseIgnored", out)
        only_py = tools.symbol_search("parse", path=str(self.root), language="python")
        self.assertIn("parse_value", only_py)
        self.assertNotIn("parseThing", only_py)
        self.assertTrue(tools.symbol_search("parse", path=str(self.root),
                                            language="bogus").startswith("Error:"))
        self.assertTrue(tools.symbol_search("").startswith("Error:"))
        self.assertIn("No symbols match", tools.symbol_search("zzzznotthere", path=str(self.root)))
        # exact match ranks first
        exact = tools.symbol_search("other", path=str(self.root))
        self.assertTrue(exact.splitlines()[0].startswith("src/mod.py:8: def other"))

    def test_safety_and_lazy_imports(self):
        self.assertIn("codebase_search", safety.READ_TOOLS)
        self.assertIn("symbol_search", safety.READ_TOOLS)
        s = safety.Safety([self.root], trust=True)
        self.assertEqual(s.check("plan", "codebase_search", {"path": str(self.root)})[0], "allow")
        self.assertEqual(s.check("plan", "symbol_search", {"path": str(self.root)})[0], "allow")
        env = dict(os.environ)
        env.update({"CERYS_ENGINE_CONFIG": str(self.base / "engine.json")})
        script = (
            "import sys; sys.path.insert(0, %r); import cerys, tools; "
            "names = {t['function']['name'] for t in tools.build_ollama_tools()}; "
            "print('chromadb' in sys.modules, 'sentence_transformers' in sys.modules, "
            "'codesearch' in sys.modules, 'codebase_search' in names, 'symbol_search' in names)"
        ) % str(Path(tools.__file__).resolve().parent)
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False False False True True")


class ChromaPrivacyTest(unittest.TestCase):
    def test_collection_creation_disables_chromadb_telemetry(self):
        tmp = tempfile.TemporaryDirectory()
        base = Path(tmp.name)
        old_env = os.environ.get("CERYS_CACHE_DIR")
        os.environ["CERYS_CACHE_DIR"] = str(base / "cache")
        saved = (rag._client, rag._collection)
        saved_mods = {n: sys.modules.get(n) for n in ("chromadb", "chromadb.config")}
        captured = {}

        class FakeSettings:
            def __init__(self, **kwargs):
                captured["settings"] = kwargs

        class FakeClient:
            def __init__(self, path, settings=None):
                captured["path"] = path
                captured["client_settings"] = settings

            def get_or_create_collection(self, name, metadata=None):
                captured["name"] = name
                return object()

        fake_pkg = types.ModuleType("chromadb")
        fake_pkg.PersistentClient = FakeClient
        fake_cfg = types.ModuleType("chromadb.config")
        fake_cfg.Settings = FakeSettings
        try:
            sys.modules["chromadb"] = fake_pkg
            sys.modules["chromadb.config"] = fake_cfg
            rag._client = None
            rag._collection = None
            rag._get_collection()
            self.assertEqual(captured["settings"], {"anonymized_telemetry": False})
            self.assertIsNotNone(captured["client_settings"])
            self.assertEqual(captured["path"], str(base / "cache" / "chromadb"))
            self.assertEqual((base / "cache" / "chromadb").stat().st_mode & 0o777, 0o700)
        finally:
            rag._client, rag._collection = saved
            for n, mod in saved_mods.items():
                if mod is None:
                    sys.modules.pop(n, None)
                else:
                    sys.modules[n] = mod
            if old_env is None:
                os.environ.pop("CERYS_CACHE_DIR", None)
            else:
                os.environ["CERYS_CACHE_DIR"] = old_env
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
