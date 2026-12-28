"""Media and document helpers for the desk: images, PDFs, Office XML, notebooks.

Everything heavy is lazy: Pillow is imported only when an image is actually read, and external tools
(pdftotext/pdftoppm) run only on an explicit document call with time and output caps. No network.

Cleaned images are stored owner-only (0600 in a 0700 folder under the desk cache, capped and pruned);
neutral conversation messages carry only the file reference, and llm.py turns it into provider image
content only while making a request (never in transcript text or tool result strings).
"""

from __future__ import annotations

import io
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_IMAGE_PIXELS = 50_000_000
MAX_IMAGES_KEPT = 200
MAX_IMAGE_AGE_S = 7 * 24 * 3600
IMAGE_QUALITY = 82
DETAIL_SIDES = {"low": 800, "auto": 1400, "high": 2000}
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP", "MPO", "TIFF"}

MAX_DOC_CHARS = 50_000
MAX_PDF_TEXT_PAGES = 20
MAX_PDF_IMAGE_PAGES = 5
PDF_RENDER_DPI = 110
MAX_ZIP_ENTRY_BYTES = 20 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES = 60 * 1024 * 1024
MAX_CELLS = 200
MAX_SHEET_ROWS = 200
MAX_SHEET_COLS = 50
MAX_SLIDES = 50

TOOL_TIMEOUT_S = 20.0
MAX_PDF_BYTES = 300 << 20


class MediaError(ValueError):
    """A safe-to-show media/document failure message."""


def cache_root() -> Path:
    override = os.environ.get("CERYS_CACHE_DIR")
    return Path(override).expanduser() if override else Path.home() / ".cache" / "cerys"


def images_dir() -> Path:
    d = cache_root() / "images"
    if d.is_symlink():
        raise MediaError("image cache directory is a symlink")
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _prune_images() -> None:
    try:
        d = images_dir()
        files = [p for p in d.iterdir() if p.is_file() and not p.is_symlink()]
    except (OSError, MediaError):
        return
    now = time.time()
    keep = []
    for p in files:
        try:
            st = p.stat()
        except OSError:
            continue
        if now - st.st_mtime > MAX_IMAGE_AGE_S:
            try:
                p.unlink()
            except OSError:
                pass
        else:
            keep.append((st.st_mtime, p))
    keep.sort(key=lambda item: item[0], reverse=True)
    for _, old in keep[MAX_IMAGES_KEPT:]:
        try:
            old.unlink()
        except OSError:
            pass


def _require_pillow():
    try:
        from PIL import Image, ImageOps
    except ImportError as e:
        raise MediaError("image reading needs Pillow in the desk venv (pip install pillow)") from e
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    return Image, ImageOps


def clean_image(raw: bytes, *, max_side: int = 1400, quality: int = IMAGE_QUALITY) -> dict:
    """Validate, orient, strip metadata and re-encode an image as a bounded JPEG."""
    if not raw:
        raise MediaError("empty image file")
    if len(raw) > MAX_IMAGE_BYTES:
        raise MediaError(f"image is too large ({len(raw) / (1024 * 1024):.1f} MB > "
                         f"{MAX_IMAGE_BYTES // (1024 * 1024)} MB)")
    Image, ImageOps = _require_pillow()
    import warnings
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as im:
                fmt = str(im.format or "?").upper()
                if fmt not in ALLOWED_FORMATS:
                    raise MediaError(f"unsupported image format {fmt!r} (use JPEG, PNG, WebP, GIF or BMP)")
                w, h = im.size
                if w <= 0 or h <= 0 or w * h > MAX_IMAGE_PIXELS:
                    raise MediaError("image has too many pixels (decompression bomb guard)")
                im.load()
                oriented = ImageOps.exif_transpose(im)
                ow, oh = oriented.size
                if oriented.mode in ("RGBA", "LA", "P", "PA"):
                    rgba = oriented.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, "white")
                    bg.paste(rgba, mask=rgba.getchannel("A"))
                    rgb = bg
                else:
                    rgb = oriented.convert("RGB")
                rgb.thumbnail((max_side, max_side))
                out = io.BytesIO()
                rgb.save(out, "JPEG", quality=quality)     # no exif/icc profile -> metadata dropped
                return {"bytes": out.getvalue(), "format": fmt, "width": ow, "height": oh,
                        "stored_width": rgb.size[0], "stored_height": rgb.size[1]}
    except MediaError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise MediaError("image has too many pixels (decompression bomb guard)")
    except Exception as e:
        raise MediaError(f"that file isn't an image I can read ({type(e).__name__})")


def store_image(raw: bytes, *, max_side: int = 1400, quality: int = IMAGE_QUALITY) -> dict:
    """Clean an image and save the JPEG owner-only in the capped cache; returns metadata + path."""
    cleaned = clean_image(raw, max_side=max_side, quality=quality)
    d = images_dir()
    name = "img_" + secrets.token_hex(16) + ".jpg"
    path = d / name
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(cleaned["bytes"])
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
        raise
    _prune_images()
    cleaned["path"] = str(path)
    return cleaned


def read_image(path: Path, *, detail: str = "auto") -> dict:
    """Read and clean one image file. Returns store_image() metadata."""
    detail = str(detail or "auto").strip().lower()
    if detail not in DETAIL_SIDES:
        raise MediaError("detail must be 'auto', 'low' or 'high'")
    try:
        size = path.stat().st_size
    except OSError as e:
        raise MediaError(f"cannot read image: {e}") from e
    if size > MAX_IMAGE_BYTES:
        raise MediaError(f"image is too large ({size / (1024 * 1024):.1f} MB > "
                         f"{MAX_IMAGE_BYTES // (1024 * 1024)} MB)")
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise MediaError(f"cannot read image: {e}") from e
    return store_image(raw, max_side=DETAIL_SIDES[detail])


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------

def _cap_text(text: str, limit: int | None = None) -> tuple[str, bool]:
    if limit is None:
        limit = MAX_DOC_CHARS
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if len(text) <= limit:
        return text, False
    cut = text[:limit]
    nl = cut.rfind("\n")
    if nl > limit * 0.6:
        cut = cut[:nl]
    return cut, True


def _run_on(document: Path, cmd: list[str], work: Path) -> subprocess.CompletedProcess:
    """A program that reads a document somebody else made. In the sandbox where there is one: without a network, and it can only write in `work`. It gets
    a copy, because attachments lie in a folder the sandbox hides."""
    import confined
    if not confined.active():
        return _run_tool([*cmd[:1], *[str(document) if c == "DOCUMENT" else c for c in cmd[1:]]])
    if document.stat().st_size > MAX_PDF_BYTES:
        raise MediaError(f"the document is larger than {MAX_PDF_BYTES >> 20} MB")
    copy = work / "document"
    shutil.copyfile(document, copy)
    proc = confined.sandbox().Box([work], nobody=True).start([str(copy) if c == "DOCUMENT" else c for c in cmd], work, quick=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                             stderr=subprocess.PIPE, text=True, errors="replace")
    try:
        out, err = proc.communicate(timeout=TOOL_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise MediaError(f"{cmd[0]} timed out after {int(TOOL_TIMEOUT_S)}s") from None
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _run_tool(cmd: list[str], *, timeout: float = TOOL_TIMEOUT_S) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise MediaError(f"{cmd[0]} is not installed")
    except subprocess.TimeoutExpired:
        raise MediaError(f"{cmd[0]} timed out after {int(timeout)}s")


def _pdf(path: Path, display: str, mode: str, start_page: int, end_page: int) -> tuple[str, list[dict]]:
    try:
        start = int(start_page or 0)
        end = int(end_page or 0)
    except (TypeError, ValueError):
        raise MediaError("start_page and end_page must be numbers")
    start = max(1, start)
    if end <= 0 or end < start:
        end = start + (MAX_PDF_TEXT_PAGES - 1 if mode == "text" else MAX_PDF_IMAGE_PAGES - 1)
    max_span = MAX_PDF_TEXT_PAGES if mode == "text" else MAX_PDF_IMAGE_PAGES
    if end - start + 1 > max_span:
        end = start + max_span - 1
    if mode == "text":
        if not shutil.which("pdftotext"):
            raise MediaError("pdftotext is not installed")
        with tempfile.TemporaryDirectory(prefix="cerys-pdf-") as work:
            r = _run_on(path, ["pdftotext", "-layout", "-f", str(start), "-l", str(end), "-enc", "UTF-8", "--", "DOCUMENT", "-"], Path(work))
        out = (r.stdout or "").strip()
        if r.returncode != 0 and not out:
            detail = (r.stderr or "").strip().splitlines()
            hint = detail[-1][:200] if detail else f"exit {r.returncode}"
            raise MediaError(f"PDF text extraction failed (encrypted or damaged?): {hint}")
        if not out:
            raise MediaError("No extractable text in pages "
                             f"{start}-{end} (scanned or encrypted PDF?). Try read_document(path, "
                             "mode='pages') to view page images.")
        text, truncated = _cap_text(out)
        header = f"PDF: {display} (pages {start}-{end})"
        if truncated:
            header += f"\n[text truncated at {MAX_DOC_CHARS} chars; read a narrower page range]"
        return header + "\n" + text, []
    if mode == "pages":
        if not shutil.which("pdftoppm"):
            raise MediaError("pdftoppm is not installed")
        tmpdir = tempfile.mkdtemp(prefix="cerys-pdf-")
        try:
            prefix = str(Path(tmpdir) / "page")
            r = _run_on(path, ["pdftoppm", "-f", str(start), "-l", str(end), "-r", str(PDF_RENDER_DPI),
                               "-jpeg", "-jpegopt", f"quality={IMAGE_QUALITY}", "--", "DOCUMENT", prefix], Path(tmpdir))
            if r.returncode != 0:
                detail = (r.stderr or "").strip().splitlines()
                hint = detail[-1][:200] if detail else f"exit {r.returncode}"
                if not list(Path(tmpdir).glob("page*.jpg")):
                    raise MediaError(f"PDF page rendering failed (encrypted or damaged?): {hint}")
            files = sorted(Path(tmpdir).glob("page*.jpg"),
                           key=lambda p: int(re.sub(r"\D", "", p.stem) or "0"))
            if not files:
                raise MediaError(f"no pages rendered for {start}-{end} (page range past the end?)")
            images, notes = [], []
            for fp in files:
                try:
                    meta = store_image(fp.read_bytes(), max_side=DETAIL_SIDES["auto"])
                except MediaError as e:
                    notes.append(f"page skipped: {e}")
                    continue
                images.append({"path": meta["path"], "mime": "image/jpeg"})
                page_no = start + len(images) - 1
                notes.append(f"page {page_no}: {meta['width']}x{meta['height']} → "
                             f"{meta['stored_width']}x{meta['stored_height']}")
            if not images:
                raise MediaError("could not render any PDF page image")
            header = (f"PDF: {display} (pages {start}-{start + len(images) - 1}) — "
                      f"{len(images)} page image(s) attached for viewing; "
                      + "; ".join(notes))
            return header, images
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
    raise MediaError("mode must be 'text' or 'pages'")


def _read_zip_entry(zf: zipfile.ZipFile, name: str, budget: list[int]) -> bytes:
    try:
        info = zf.getinfo(name)
    except KeyError:
        raise MediaError(f"missing {name} in document")
    if info.file_size > MAX_ZIP_ENTRY_BYTES or info.file_size > budget[0]:
        raise MediaError(f"document part {name} is too large")
    budget[0] -= info.file_size
    try:
        data = zf.read(name)
    except RuntimeError as e:
        raise MediaError(f"document is encrypted or unreadable ({type(e).__name__})") from e
    except (zipfile.BadZipFile, OSError) as e:
        raise MediaError(f"document isn't a valid archive ({type(e).__name__})") from e
    return data


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _docx(path: Path, display: str) -> str:
    try:
        with zipfile.ZipFile(path) as zf:
            budget = [MAX_ZIP_TOTAL_BYTES]
            data = _read_zip_entry(zf, "word/document.xml", budget)
    except zipfile.BadZipFile as e:
        raise MediaError(f"not a valid DOCX ({type(e).__name__})") from e
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise MediaError(f"DOCX XML is damaged ({e})") from e
    paras = []
    for p in root.iter():
        if _local(p.tag) == "p":
            parts = []
            for t in p.iter():
                if _local(t.tag) == "t" and t.text:
                    parts.append(t.text)
            paras.append("".join(parts))
    text, truncated = _cap_text("\n".join(paras).strip())
    header = f"DOCX: {display}" + (" [truncated]" if truncated else "")
    return header + "\n" + (text or "(no text)")


def _xlsx_shared(zf: zipfile.ZipFile, budget: list[int]) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    try:
        root = ET.fromstring(_read_zip_entry(zf, "xl/sharedStrings.xml", budget))
    except ET.ParseError:
        return []
    out = []
    for si in root.iter():
        if _local(si.tag) != "si":
            continue
        out.append("".join(t.text or "" for t in si.iter() if _local(t.tag) == "t"))
    return out


def _xlsx(path: Path, display: str) -> str:
    try:
        with zipfile.ZipFile(path) as zf:
            budget = [MAX_ZIP_TOTAL_BYTES]
            shared = _xlsx_shared(zf, budget)
            names = sorted(n for n in zf.namelist()
                           if re.match(r"^xl/worksheets/sheet\d+\.xml$", n))[:10]
            if not names:
                raise MediaError("no worksheets found in workbook")
            chunks = []
            for name in names:
                try:
                    root = ET.fromstring(_read_zip_entry(zf, name, budget))
                except ET.ParseError:
                    continue
                chunks.append(f"--- {name.rsplit('/', 1)[-1]} ---")
                row_count = 0
                for row in root.iter():
                    if _local(row.tag) != "row":
                        continue
                    row_count += 1
                    if row_count > MAX_SHEET_ROWS:
                        chunks.append("[more rows in this sheet]")
                        break
                    cells = []
                    for c in row:
                        if _local(c.tag) != "c":
                            continue
                        ctype = c.get("t") or ""
                        val = ""
                        if ctype == "inlineStr":
                            val = "".join(t.text or "" for t in c.iter() if _local(t.tag) == "t")
                        else:
                            for child in c:
                                if _local(child.tag) == "v" and child.text is not None:
                                    val = child.text
                                    break
                            if ctype == "s":
                                try:
                                    val = shared[int(val)]
                                except (ValueError, IndexError):
                                    pass
                            elif ctype == "b":
                                val = "TRUE" if val == "1" else "FALSE"
                        cells.append(str(val))
                        if len(cells) >= MAX_SHEET_COLS:
                            break
                    chunks.append("\t".join(cells))
                if len(chunks) > 4000:
                    chunks.append("[workbook output capped]")
                    break
    except zipfile.BadZipFile as e:
        raise MediaError(f"not a valid XLSX ({type(e).__name__})") from e
    text, truncated = _cap_text("\n".join(chunks).strip())
    header = f"XLSX: {display}" + (" [truncated]" if truncated else "")
    return header + "\n" + (text or "(no cells)")


def _pptx(path: Path, display: str) -> str:
    try:
        with zipfile.ZipFile(path) as zf:
            budget = [MAX_ZIP_TOTAL_BYTES]
            names = sorted((n for n in zf.namelist() if re.match(r"^ppt/slides/slide\d+\.xml$", n)),
                           key=lambda n: int(re.sub(r"\D", "", n.rsplit("/", 1)[-1]) or "0"))[:MAX_SLIDES]
            if not names:
                raise MediaError("no slides found in presentation")
            chunks = []
            for name in names:
                try:
                    root = ET.fromstring(_read_zip_entry(zf, name, budget))
                except ET.ParseError:
                    continue
                num = re.sub(r"\D", "", name.rsplit("/", 1)[-1])
                texts = []
                for elem in root.iter():
                    if _local(elem.tag) == "p":
                        line = "".join(t.text or "" for t in elem.iter() if _local(t.tag) == "t")
                        if line.strip():
                            texts.append(line)
                if not texts:
                    # some slides hold text runs directly without a:p wrappers
                    texts = [t.text for t in root.iter() if _local(t.tag) == "t" and t.text]
                chunks.append(f"Slide {num}: " + " / ".join(texts))
    except zipfile.BadZipFile as e:
        raise MediaError(f"not a valid PPTX ({type(e).__name__})") from e
    text, truncated = _cap_text("\n".join(chunks).strip())
    header = f"PPTX: {display}" + (" [truncated]" if truncated else "")
    return header + "\n" + (text or "(no text)")


def _ipynb(path: Path, display: str) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError) as e:
        raise MediaError(f"not a valid notebook JSON ({type(e).__name__})") from e
    if not isinstance(data, dict) or not isinstance(data.get("cells"), list):
        raise MediaError("not a valid notebook (missing cells)")
    chunks = []
    for i, cell in enumerate(data["cells"][:MAX_CELLS]):
        if not isinstance(cell, dict):
            continue
        kind = str(cell.get("cell_type", "cell"))
        src = cell.get("source") or ""
        if isinstance(src, list):
            src = "".join(str(x) for x in src)
        chunks.append(f"[cell {i + 1} {kind}]\n{str(src).strip()}")
        for out in (cell.get("outputs") or [])[:5]:
            if not isinstance(out, dict):
                continue
            otype = out.get("output_type")
            if otype == "stream":
                txt = out.get("text") or ""
                if isinstance(txt, list):
                    txt = "".join(str(x) for x in txt)
                chunks.append("[output]\n" + str(txt)[:2000])
            elif otype in ("execute_result", "display_data"):
                data_map = out.get("data") or {}
                if isinstance(data_map, dict):
                    if "text/plain" in data_map:
                        txt = data_map["text/plain"]
                        if isinstance(txt, list):
                            txt = "".join(str(x) for x in txt)
                        chunks.append("[output]\n" + str(txt)[:2000])
                    elif any(k.startswith("image/") for k in data_map):
                        chunks.append("[image output]")
            elif otype == "error":
                chunks.append(f"[error] {out.get('ename', '')}: {str(out.get('evalue', ''))[:500]}")
    text, truncated = _cap_text("\n\n".join(chunks).strip())
    header = f"Notebook: {display}" + (" [truncated]" if truncated else "")
    return header + "\n" + (text or "(empty notebook)")


def read_pdf_magic(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(5) == b"%PDF-"
    except OSError:
        return False


def pdf_text_from_bytes(raw: bytes, display: str = "URL") -> str:
    """Extract PDF text from fetched bytes through the same capped pdftotext helper.

    Used by web_fetch; writes a temporary 0600 file in a 0700 temp dir and
    removes it immediately. No page images, no network."""
    if not raw or not raw.startswith(b"%PDF-"):
        raise MediaError("not a PDF")
    if len(raw) > MAX_IMAGE_BYTES:
        raise MediaError(f"PDF is too large ({len(raw) / (1024 * 1024):.1f} MB > "
                         f"{MAX_IMAGE_BYTES // (1024 * 1024)} MB)")
    tmpdir = tempfile.mkdtemp(prefix="cerys-web-pdf-")
    try:
        try:
            os.chmod(tmpdir, 0o700)
        except OSError:
            pass
        path = Path(tmpdir) / "fetched.pdf"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        text, _images = _pdf(path, display, "text", 0, 0)
        return text
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def read_document(path: Path, display: str, *, mode: str = "text",
                  start_page: int = 0, end_page: int = 0) -> tuple[str, list[dict]]:
    """Extract text (or rendered page images for PDF) from a document; returns (text, image_refs)."""
    suffix = path.suffix.lower()
    try:
        if path.stat().st_size > 200 * 1024 * 1024:
            raise MediaError("document is too large (> 200 MB)")
    except OSError as e:
        raise MediaError(f"cannot read document: {e}") from e
    mode = str(mode or "text").strip().lower()
    if mode not in ("text", "pages"):
        raise MediaError("mode must be 'text' or 'pages'")
    if suffix in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"):
        raise MediaError("that's an image; use view_image(path) to see it")
    if suffix == ".pdf" or (suffix == "" and read_pdf_magic(path)):
        return _pdf(path, display, mode, start_page, end_page)
    if suffix == ".docx":
        if mode == "pages":
            raise MediaError("mode='pages' is only for PDFs; use mode='text'")
        return _docx(path, display), []
    if suffix == ".xlsx":
        if mode == "pages":
            raise MediaError("mode='pages' is only for PDFs; use mode='text'")
        return _xlsx(path, display), []
    if suffix == ".pptx":
        if mode == "pages":
            raise MediaError("mode='pages' is only for PDFs; use mode='text'")
        return _pptx(path, display), []
    if suffix == ".ipynb":
        if mode == "pages":
            raise MediaError("mode='pages' is only for PDFs; use mode='text'")
        return _ipynb(path, display), []
    # Plain text/docs: reuse read_file (binary files are refused there).
    import tools as _tools
    return _tools.read_file(str(path)), []
