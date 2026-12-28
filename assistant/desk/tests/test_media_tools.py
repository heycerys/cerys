"""P0.3 — image / PDF / document reading and LLM image plumbing (temp dirs only)."""

import importlib.util
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import compact
import llm
import media
import tools
from safety import Safety

PIL_OK = importlib.util.find_spec("PIL") is not None
DESK = Path(__file__).resolve().parent.parent


def make_image(path: Path, size=(64, 48), color=(200, 30, 30), mode="RGB", **save_kwargs):
    from PIL import Image
    im = Image.new(mode, size, color)
    im.save(path, **save_kwargs)
    return path


def make_text_pdf(text: str) -> bytes:
    """A minimal valid single-page PDF with one line of text."""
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


def make_office_zip(path: Path, entries: dict[str, str]):
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in entries.items():
            zf.writestr(name, text)
    return path


class MediaBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name).resolve() / "proj"
        cls.root.mkdir()
        cls._old_project = tools.PROJECT_DIR
        cls._old_cache = os.environ.get("CERYS_CACHE_DIR")
        os.environ["CERYS_CACHE_DIR"] = str(Path(cls.tmp.name) / "cache")
        tools.PROJECT_DIR = str(cls.root)

    @classmethod
    def tearDownClass(cls):
        tools.PROJECT_DIR = cls._old_project
        if cls._old_cache is None:
            os.environ.pop("CERYS_CACHE_DIR", None)
        else:
            os.environ["CERYS_CACHE_DIR"] = cls._old_cache
        cls.tmp.cleanup()

    def file(self, name: str) -> Path:
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        return p


@unittest.skipUnless(PIL_OK, "Pillow not installed in desk-venv")
class ViewImageTest(MediaBase):
    def test_view_image_attaches_clean_jpeg_without_base64(self):
        p = self.file("photo.png")
        make_image(p, (320, 240))
        res = tools.execute_tool("view_image", {"path": "photo.png"})
        self.assertIsInstance(res, str)
        text = str(res)
        self.assertIn("Image:", text)
        self.assertIn("320x240", text)
        self.assertIn("PNG", text)
        self.assertNotIn("base64", text)
        self.assertLess(len(text), 400)
        refs = getattr(res, "images", [])
        self.assertEqual(len(refs), 1)
        out_path = Path(refs[0]["path"])
        self.assertTrue(out_path.is_file())
        self.assertEqual(stat.S_IMODE(out_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(out_path.parent.stat().st_mode), 0o700)
        from PIL import Image
        with Image.open(out_path) as im:
            self.assertEqual(im.format, "JPEG")
            self.assertEqual(im.size, (320, 240))

    def test_exif_stripped(self):
        p = self.file("exif.jpg")
        from PIL import Image
        im = Image.new("RGB", (120, 80), "blue")
        exif = Image.Exif()
        exif[0x010E] = "secret-description-marker"
        exif[0x013B] = "secret-artist-marker"
        im.save(p, "JPEG", exif=exif)
        self.assertIn(b"secret-description-marker", p.read_bytes())
        res = tools.view_image("exif.jpg")
        out = Path(res.images[0]["path"])
        data = out.read_bytes()
        self.assertNotIn(b"secret-description-marker", data)
        self.assertNotIn(b"secret-artist-marker", data)
        self.assertNotIn(b"Exif", data)

    def test_detail_and_resize_caps(self):
        p = self.file("big.png")
        make_image(p, (2400, 1200))
        auto = tools.view_image("big.png", detail="auto")
        self.assertEqual(Path(auto.images[0]["path"]).is_file(), True)
        self.assertIn("2400x1200", auto)
        from PIL import Image
        with Image.open(auto.images[0]["path"]) as im:
            self.assertEqual(im.size, (1400, 700))
        low = tools.view_image("big.png", detail="low")
        with Image.open(low.images[0]["path"]) as im:
            self.assertEqual(im.size, (800, 400))
        self.assertIn("detail", tools.view_image("big.png", detail="huge"))

    def test_alpha_composited(self):
        p = self.file("alpha.png")
        from PIL import Image
        im = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
        im.putpixel((20, 20), (255, 0, 0, 255))
        im.save(p, "PNG")
        res = tools.view_image("alpha.png")
        with Image.open(res.images[0]["path"]) as out:
            self.assertEqual(out.mode, "RGB")
            self.assertEqual(out.getpixel((0, 0)), (255, 255, 255))

    def test_rejects_corrupt_non_image_and_oversize_and_bomb(self):
        bad = self.file("notimg.png")
        bad.write_bytes(b"not an image at all")
        self.assertIn("Error:", tools.view_image("notimg.png"))
        self.assertIn("File not found", tools.view_image("missing.png"))
        good = self.file("small.png")
        make_image(good, (10, 10))
        old_bytes = media.MAX_IMAGE_BYTES
        media.MAX_IMAGE_BYTES = 10
        try:
            self.assertIn("too large", tools.view_image("small.png"))
        finally:
            media.MAX_IMAGE_BYTES = old_bytes
        old_pixels = media.MAX_IMAGE_PIXELS
        media.MAX_IMAGE_PIXELS = 10
        try:
            self.assertIn("too many pixels", tools.view_image("small.png"))
        finally:
            media.MAX_IMAGE_PIXELS = old_pixels
        # a valid image still works afterwards
        self.assertFalse(str(tools.view_image("small.png")).startswith("Error"))

    def test_cache_pruning(self):
        d = media.images_dir()
        old = d / "img_old.jpg"
        old.write_bytes(b"old")
        os.utime(old, (1, 1))
        with mock.patch.object(media, "MAX_IMAGES_KEPT", 2):
            for i in range(4):
                p = self.file(f"prune{i}.png")
                make_image(p, (8, 8))
                tools.view_image(p.name)
        self.assertFalse(old.exists())
        kept = [f for f in d.iterdir() if f.is_file()]
        self.assertLessEqual(len(kept), 2)

    def test_execute_tool_returns_string_with_images(self):
        p = self.file("via_exec.png")
        make_image(p, (20, 20))
        res = tools.execute_tool("view_image", {"path": "via_exec.png"})
        self.assertIsInstance(res, str)
        self.assertEqual(len(res.images), 1)
        # redact() flattens to a plain string without losing the visible metadata
        from safety import redact
        flat = redact(res)
        self.assertIs(type(flat), str)
        self.assertIn("Image:", flat)


class LlmImagePlumbingTest(MediaBase):
    def _cache(self, name="ref.png"):
        p = self.file(name)
        make_image(p, (32, 32))
        res = tools.view_image(name)
        return res.images[0]["path"]

    def test_openai_tool_and_user_image_content(self):
        path = self._cache()
        raw = Path(path).read_bytes()
        msgs = [
            {"role": "user", "content": "look at this", "images": [{"path": path, "mime": "image/jpeg"}]},
            {"role": "assistant", "content": "", "tool_calls": [{"name": "view_image",
                                                                 "arguments": {"path": "ref.png"},
                                                                 "id": "call_1"}]},
            {"role": "tool", "content": "Image: ref.png — 32x32", "tool_name": "view_image",
             "tool_call_id": "call_1", "images": [{"path": path, "mime": "image/jpeg"}]},
        ]
        out = llm._to_openai(msgs, "sys")
        user = out[1]
        self.assertIsInstance(user["content"], list)
        self.assertEqual(user["content"][0]["type"], "image_url")
        self.assertTrue(user["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(user["content"][1], {"type": "text", "text": "look at this"})
        tool = out[3]
        self.assertIsInstance(tool["content"], list)
        self.assertEqual(tool["content"][0], {"type": "text", "text": "Image: ref.png — 32x32"})
        self.assertEqual(tool["content"][1]["type"], "image_url")
        import base64
        b64 = tool["content"][1]["image_url"]["url"].split(",", 1)[1]
        self.assertEqual(base64.b64decode(b64), raw)

    def test_ollama_images_field_raw_base64(self):
        path = self._cache()
        msgs = [
            {"role": "user", "content": "photo", "images": [{"path": path, "mime": "image/jpeg"}]},
            {"role": "tool", "content": "result", "tool_name": "view_image",
             "tool_call_id": "c1", "images": [{"path": path, "mime": "image/jpeg"}]},
        ]
        out = llm._to_ollama(msgs, "sys")
        self.assertNotIn("images", out[0])
        self.assertEqual(len(out[1]["images"]), 1)
        self.assertFalse(out[1]["images"][0].startswith("data:"))
        self.assertEqual(len(out[2]["images"]), 1)
        self.assertFalse(out[2]["images"][0].startswith("data:"))

    def test_text_only_path_unchanged(self):
        msgs = [{"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
                {"role": "tool", "content": "out", "tool_name": "read_file", "tool_call_id": "c1"}]
        self.assertEqual(llm._to_openai(msgs, "S"), [
            {"role": "system", "content": "S"},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
            {"role": "tool", "tool_call_id": "c1", "content": "out"},
        ])
        self.assertEqual(llm._to_ollama(msgs, "S"), [
            {"role": "system", "content": "S"},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
            {"role": "tool", "content": "out", "tool_name": "read_file"},
        ])

    def test_missing_image_skipped_without_error(self):
        msgs = [{"role": "tool", "content": "x", "tool_name": "view_image",
                 "tool_call_id": "c1", "images": [{"path": "/no/such/img.jpg", "mime": "image/jpeg"}]}]
        out = llm._to_openai(msgs, "S")
        self.assertEqual(out[1]["content"], "x")
        oo = llm._to_ollama(msgs, "S")
        self.assertNotIn("images", oo[1])

    def test_token_estimate_counts_images(self):
        plain = [{"role": "tool", "content": "short"}]
        withimg = [{"role": "tool", "content": "short", "images": [{"path": "/x.jpg"}]}]
        self.assertEqual(compact.estimate_tokens(withimg) - compact.estimate_tokens(plain),
                         compact.IMAGE_TOKEN_CHARS // 4)


class DocumentTest(MediaBase):
    def test_pdf_text_and_range(self):
        p = self.file("doc.pdf")
        p.write_bytes(make_text_pdf("Hello PDF 123"))
        out = tools.read_document("doc.pdf")
        self.assertIn("PDF:", out)
        self.assertIn("Hello PDF 123", out)
        one = tools.read_document("doc.pdf", start_page=1, end_page=1)
        self.assertIn("pages 1-1", one)
        self.assertIn("Hello PDF 123", one)

    def test_pdf_scanned_gives_hint_and_pages_render_images(self):
        p = self.file("scan.pdf")
        from PIL import Image
        Image.new("RGB", (200, 120), "white").save(p, "PDF")
        out = tools.read_document("scan.pdf")
        self.assertIn("Error:", out)
        self.assertIn("pages", out.lower())
        res = tools.read_document("scan.pdf", mode="pages", start_page=1, end_page=1)
        self.assertIn("page image", res)
        self.assertNotIn("base64", str(res))
        refs = getattr(res, "images", [])
        self.assertGreaterEqual(len(refs), 1)
        for ref in refs:
            fp = Path(ref["path"])
            self.assertTrue(fp.is_file())
            self.assertEqual(stat.S_IMODE(fp.stat().st_mode), 0o600)

    def test_pdf_damaged_and_missing_tool(self):
        p = self.file("broken.pdf")
        p.write_bytes(b"%PDF-1.4\nnot really a pdf")
        out = tools.read_document("broken.pdf")
        self.assertIn("Error:", out)
        q = self.file("doc2.pdf")
        q.write_bytes(make_text_pdf("x"))
        with mock.patch.object(media.shutil, "which", return_value=None):
            self.assertIn("not installed", tools.read_document("doc2.pdf"))
        with mock.patch.object(media.shutil, "which", return_value="/usr/bin/pdftotext"):
            with mock.patch.object(media, "_run_on",
                                   return_value=subprocess.CompletedProcess(["pdftotext"], 0, "TEXT", "")) as run:
                out = tools.read_document("doc2.pdf", start_page=5, end_page=99)
            argv = run.call_args.args[1]
            self.assertIn("-f", argv)
            self.assertEqual(argv[argv.index("-f") + 1], "5")
            self.assertEqual(argv[argv.index("-l") + 1], "24")   # capped to 20 pages
            self.assertIn("TEXT", out)
        with mock.patch.object(media, "MAX_DOC_CHARS", 50):
            big = self.file("long.pdf")
            big.write_bytes(make_text_pdf("x"))
            with mock.patch.object(media.shutil, "which", return_value="/usr/bin/pdftotext"), \
                 mock.patch.object(media, "_run_on",
                                   return_value=subprocess.CompletedProcess(["pdftotext"], 0,
                                                                            "word " * 100, "")):
                out = tools.read_document("long.pdf")
            self.assertIn("truncated", out)
            self.assertLess(len(out), 500)

    def test_a_document_is_read_in_the_sandbox(self):
        """The program that reads it gets a copy, no network, and no other place to write."""
        import confined
        if confined.sandbox().why_not():
            self.skipTest(confined.sandbox().why_not())
        doc = self.file("outside.pdf")
        doc.write_bytes(b"what is in it")
        with mock.patch.object(confined, "_switch", True), tempfile.TemporaryDirectory() as work, tempfile.TemporaryDirectory(dir=Path.home() / ".cache") as elsewhere:
            r = media._run_on(doc, ["/bin/bash", "-c", f"cat $0; touch {elsewhere}/x 2>/dev/null", "DOCUMENT"], Path(work))
            self.assertIn("what is in it", r.stdout)
            self.assertFalse(Path(elsewhere, "x").exists())
        with mock.patch.object(confined, "_switch", True), tempfile.TemporaryDirectory() as work:
            r = media._run_on(doc, ["/bin/bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/22 || echo no network"], Path(work))
        self.assertIn("no network", r.stdout)

    def test_docx_text(self):
        p = self.file("letter.docx")
        xml = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
               '<w:body><w:p><w:r><w:t>Hello DOCX</w:t></w:r></w:p>'
               '<w:p><w:r><w:t>Second line</w:t></w:r></w:p></w:body></w:document>')
        make_office_zip(p, {"word/document.xml": xml})
        out = tools.read_document("letter.docx")
        self.assertIn("DOCX:", out)
        self.assertIn("Hello DOCX", out)
        self.assertIn("Second line", out)
        bad = self.file("bad.docx")
        bad.write_bytes(b"not a zip")
        self.assertIn("Error:", tools.read_document("bad.docx"))

    def test_xlsx_values_shared_strings(self):
        p = self.file("book.xlsx")
        shared = ('<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                  '<si><t>Name</t></si><si><t>Score</t></si><si><t>Ada</t></si></sst>')
        sheet = ('<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                 '<sheetData>'
                 '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                 '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>42</v></c></row>'
                 '</sheetData></worksheet>')
        make_office_zip(p, {"xl/sharedStrings.xml": shared, "xl/worksheets/sheet1.xml": sheet})
        out = tools.read_document("book.xlsx")
        self.assertIn("XLSX:", out)
        self.assertIn("Name\tScore", out)
        self.assertIn("Ada\t42", out)

    def test_pptx_slides(self):
        p = self.file("deck.pptx")
        slide = ('<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                 '<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Slide Title</a:t></a:r></a:p>'
                 '<a:p><a:r><a:t>Bullet text</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>')
        make_office_zip(p, {"ppt/slides/slide1.xml": slide})
        out = tools.read_document("deck.pptx")
        self.assertIn("PPTX:", out)
        self.assertIn("Slide 1: Slide Title / Bullet text", out)

    def test_notebook_cells_outputs(self):
        p = self.file("nb.ipynb")
        p.write_text(json.dumps({"cells": [
            {"cell_type": "markdown", "source": ["# Title\n", "text"]},
            {"cell_type": "code", "source": "print('hi')",
             "outputs": [{"output_type": "stream", "text": "hi\n"},
                         {"output_type": "display_data", "data": {"image/png": "AAAA"}}]},
        ]}))
        out = tools.read_document("nb.ipynb")
        self.assertIn("Notebook:", out)
        self.assertIn("[cell 1 markdown]", out)
        self.assertIn("print('hi')", out)
        self.assertIn("[output]\nhi", out)
        self.assertIn("[image output]", out)
        self.assertNotIn("AAAA", out)
        bad = self.file("bad.ipynb")
        bad.write_text("{not json")
        self.assertIn("Error:", tools.read_document("bad.ipynb"))

    def test_plain_text_and_image_redirect(self):
        p = self.file("notes.txt")
        p.write_text("hello notes\nsecond\n")
        self.assertIn("hello notes", tools.read_document("notes.txt"))
        img = self.file("redirect.png")
        img.write_bytes(b"not really an image")
        self.assertIn("view_image", tools.read_document("redirect.png"))


class MediaSafetyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "proj"
        self.root.mkdir()
        self.attach = Path(self.tmp.name).resolve() / "attachments"
        self.attach.mkdir()
        self.ask = Safety([self.root], trust=False)
        self.ask.read_roots.append(self.attach)

    def tearDown(self):
        self.tmp.cleanup()

    def test_attachment_reads_allowed_writes_refused(self):
        from safety import READ_TOOLS
        self.assertIn("view_image", READ_TOOLS)
        self.assertIn("read_document", READ_TOOLS)
        staged = self.attach / "scan.pdf"
        staged.write_bytes(b"%PDF-1.4")
        self.assertEqual(self.ask.check("plan", "view_image", {"path": str(staged)})[0], "allow")
        self.assertEqual(self.ask.check("plan", "read_document", {"path": str(staged)})[0], "allow")
        w = self.ask.check("chat", "write_file", {"path": str(staged)})
        self.assertEqual(w[0], "blocked")
        self.assertIn("read-only", w[1])

    def test_sensitive_image_still_asks(self):
        p = Path.home() / ".ssh" / "id_rsa"
        verdict, reason = self.ask.check("chat", "view_image", {"path": str(p)})
        self.assertEqual(verdict, "confirm")

    def test_schema(self):
        by_name = {t["function"]["name"]: t["function"]["parameters"] for t in tools.build_ollama_tools()}
        self.assertIn("view_image", by_name)
        self.assertIn("read_document", by_name)
        self.assertEqual(by_name["view_image"]["properties"]["detail"]["enum"], ["auto", "low", "high"])
        self.assertEqual(by_name["read_document"]["properties"]["start_page"]["type"], "integer")
        self.assertEqual(by_name["read_document"]["properties"]["mode"]["enum"], ["text", "pages"])
        self.assertEqual(by_name["view_image"]["required"], ["path"])
        self.assertEqual(by_name["read_document"]["required"], ["path"])


@unittest.skipUnless(PIL_OK, "Pillow not installed in desk-venv")
class AgentLoopImageIntegrationTest(MediaBase):
    def test_tool_result_image_reaches_next_request_but_not_events(self):
        p = self.file("shot.png")
        make_image(p, (48, 32))
        tmp = tempfile.TemporaryDirectory()
        try:
            env = dict(os.environ)
            env.update({
                "CERYS_DESK_CONFIG_DIR": str(Path(tmp.name) / "cfg"),
                "CERYS_USER_MEMORY": str(Path(tmp.name) / "mem.md"),
                "CERYS_APP_PEER_DIR": str(Path(tmp.name) / "peers"),
                "CERYS_VOICE_FILE": str(Path(tmp.name) / "voice.json"),
                "CERYS_ACTIVITY": "0",
                "CERYS_CACHE_DIR": str(Path(tmp.name) / "cache"),
                "CERYS_BRAIN_URL": "http://127.0.0.1:9",
                "CERYS_ENGINE_CONFIG": str(Path(tmp.name) / "engine.json"),
                "CERYS_NO_ECHO_CANCEL": "1",
                "DESK": str(DESK),
                "IMG": str(p),
            })
            script = r'''
import os, sys, json, base64
sys.path.insert(0, os.environ["DESK"])
import cerys, llm, session as session_mod

calls = []
def fake(messages, system, **kwargs):
    calls.append(messages)
    if len(calls) == 1:
        return {"content": "let me see",
                "tool_calls": [{"tool": "view_image", "args": {"path": os.environ["IMG"]}}],
                "raw_tool_calls": [{"name": "view_image", "arguments": {"path": os.environ["IMG"]}, "id": "call_1"}],
                "usage": {"prompt": 10, "eval": 2, "llm_calls": 1}}
    return {"content": "I see a red square.", "tool_calls": [], "raw_tool_calls": [],
            "usage": {"prompt": 20, "eval": 4, "llm_calls": 1}}
llm.chat_with_fallback = fake
events = []
s = session_mod.CerysSession(capture_console=True)
s.subscribe(events.append)
reply = s.send("what is in the image?")
tool_msgs = [m for m in calls[1] if m.get("role") == "tool"]
img_msg = tool_msgs[-1]
tool_event_texts = [e.get("text", "") for e in events if e.get("type") in ("tool_result", "tool_call")]
payload = llm._to_openai(calls[1], "sys")
tool_payload = [m for m in payload if m.get("role") == "tool"][-1]
has_data_url = isinstance(tool_payload["content"], list) and any(
    p.get("type") == "image_url" and p["image_url"]["url"].startswith("data:image/jpeg;base64,")
    for p in tool_payload["content"] if isinstance(p, dict))
result = {
    "reply": reply,
    "images_refs": len(img_msg.get("images") or []),
    "ref_path": (img_msg.get("images") or [{}])[0].get("path"),
    "event_has_base64": any("base64" in (t or "") or "iVBOR" in (t or "") for t in tool_event_texts),
    "content_has_base64": "base64" in str(img_msg.get("content") or ""),
    "has_data_url": has_data_url,
    "payload_bytes": len(json.dumps(payload)),
}
s.close()
print("RESULT " + json.dumps(result))
'''
            r = subprocess.run([sys.executable, "-c", script], env=env, cwd=str(self.root),
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            line = [l for l in r.stdout.splitlines() if l.startswith("RESULT ")][-1]
            data = json.loads(line[len("RESULT "):])
            self.assertEqual(data["reply"], "I see a red square.")
            self.assertEqual(data["images_refs"], 1)
            self.assertTrue(Path(data["ref_path"]).is_file())
            self.assertFalse(data["event_has_base64"])
            self.assertFalse(data["content_has_base64"])
            self.assertTrue(data["has_data_url"])
            self.assertGreater(data["payload_bytes"], 1000)
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
