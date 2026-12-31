"""Photos sent from the phone ("what is this?").

Every photo is decoded and re-encoded by Pillow before it's stored: the camera's rotation is applied,
then EXIF (including GPS location), comments, colour profiles and any other metadata are dropped,
and the long side is capped at [images] max_side. Only that clean JPEG is kept, owner-only, in
data/images/, under a random name. It's deleted with its conversation (and by retention / forget).
"""
import base64
import binascii
import io
import os
import re
import secrets
import time
import warnings
from pathlib import Path

from PIL import Image, ImageOps

from .config import DATA_DIR, settings

C = {"max_side": 1024, "quality": 85, "max_upload_mb": 12,
     "tool_max_side": 1400, "tool_quality": 82} | settings.get("images", {})
IMAGES_DIR = DATA_DIR / "images"
IMAGES_DIR.mkdir(mode=0o700, exist_ok=True)
os.chmod(IMAGES_DIR, 0o700)
NAME_RE = re.compile(r"^[0-9a-f]{32}\.jpg$")
FORMATS = {"JPEG", "PNG", "WEBP", "MPO"}       # MPO: some phone cameras' multi-picture JPEG
Image.MAX_IMAGE_PIXELS = 50_000_000             # bigger images are refused (decompression bombs)


class BadImage(ValueError):
    """The upload isn't a photo we accept. The message is safe to show to the user."""


def decode(data: str) -> bytes:
    """A base64 string or data: URL → bytes, with a size cap."""
    if data.startswith("data:"):
        head, _, data = data.partition(",")
        if ";base64" not in head:
            raise BadImage("the photo must be base64-encoded")
    if len(data) > C["max_upload_mb"] * 1024 * 1024 * 4 // 3 + 4:
        raise BadImage(f"the photo is too large (max {C['max_upload_mb']} MB)")
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise BadImage("the photo isn't valid base64")


def clean(raw: bytes) -> bytes:
    """Re-encode as a metadata-free JPEG no bigger than max_side. Raises BadImage."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as im:
                if im.format not in FORMATS:
                    raise BadImage("send a JPEG, PNG or WebP photo")
                im = ImageOps.exif_transpose(im)          # apply the camera's rotation before EXIF goes
                if im.mode in ("RGBA", "LA", "P"):
                    im = im.convert("RGBA")
                    bg = Image.new("RGB", im.size, "white")
                    bg.paste(im, mask=im.getchannel("A"))
                    im = bg
                im = im.convert("RGB")
                im.thumbnail((C["max_side"], C["max_side"]))
                out = io.BytesIO()
                im.save(out, "JPEG", quality=C["quality"])  # no exif=/icc_profile= → no metadata written
                return out.getvalue()
    except BadImage:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise BadImage("the photo has too many pixels")
    except Exception:
        raise BadImage("that file isn't a photo I can read")


def clean_tool_image(raw: bytes, max_side: int | None = None, quality: int | None = None) -> bytes:
    """Re-encode a desktop screenshot (PNG/JPEG/WebP) as a metadata-free JPEG for her vision encoder."""
    max_side = max_side or C["tool_max_side"]
    quality = quality or C["tool_quality"]
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as im:
                im = ImageOps.exif_transpose(im)
                if im.mode in ("RGBA", "LA", "P"):
                    im = im.convert("RGBA")
                    bg = Image.new("RGB", im.size, "white")
                    bg.paste(im, mask=im.getchannel("A"))
                    im = bg
                im = im.convert("RGB")
                im.thumbnail((max_side, max_side))
                out = io.BytesIO()
                im.save(out, "JPEG", quality=quality)
                return out.getvalue()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise BadImage("the screenshot has too many pixels")
    except Exception:
        raise BadImage("that screenshot isn't an image I can read")


def save(jpeg: bytes) -> str:
    name = secrets.token_hex(16) + ".jpg"
    fd = os.open(IMAGES_DIR / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(jpeg)
    return name


def path(name: str | None) -> Path | None:
    """The file for a stored name, or None for anything that isn't one of our names."""
    if not name or not NAME_RE.match(name):
        return None
    p = IMAGES_DIR / name
    return p if p.is_file() and not p.is_symlink() else None


def data_url(name: str, side: int | None = None) -> str | None:
    """side: a smaller copy, no longer than that on its long side. Made anew each time, always the same, and kept nowhere."""
    p = path(name)
    if not p:
        return None
    data = p.read_bytes()
    if side:
        try:
            data = clean_tool_image(data, side)
        except BadImage:
            pass
    return "data:image/jpeg;base64," + base64.b64encode(data).decode()


def delete(names) -> int:
    n = 0
    for name in names:
        if name and NAME_RE.match(name):
            try:
                (IMAGES_DIR / name).unlink()
                n += 1
            except FileNotFoundError:
                pass
    return n


def delete_all() -> int:
    return delete(p.name for p in IMAGES_DIR.iterdir())


def sweep(referenced: set[str], min_age_s: float = 3600) -> int:
    """Delete stored photos no message refers to (older than min_age_s, so a photo that is being
    saved right now isn't caught between its file and its message)."""
    now = time.time()
    stale = [p.name for p in IMAGES_DIR.iterdir()
             if p.name not in referenced and now - p.stat().st_mtime > min_age_s]
    return delete(stale)
