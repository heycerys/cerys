"""Pinned, hash-verified speech and embedding models.

Every runtime model file is named by a Hugging Face commit and its SHA-256. Loading checks the cached or
installed files; a download (only when explicitly allowed) fetches that exact revision over HTTPS,
verifies each file before an atomic rename, and never trusts whatever the repository serves today.
"""
from __future__ import annotations

import hashlib
import os
import urllib.request
from pathlib import Path

WHISPER = {
    "key": "whisper_small_en",
    "repo": "Systran/faster-whisper-small.en",
    "revision": "d1d751a5f8271d482d14ca55d9e2deeebbae577f",
    "dir": "faster-whisper-small.en",
    "files": {
        "config.json": "666a9605530ac1f61fa8177f3702b4dacec9966749e42610839fcc32661d5fae",
        "model.bin": "62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a",
        "tokenizer.json": "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df",
        "vocabulary.txt": "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf",
    },
}

MINILM = {
    "key": "all_minilm_l6_v2",
    "repo": "sentence-transformers/all-MiniLM-L6-v2",
    "revision": "1110a243fdf4706b3f48f1d95db1a4f5529b4d41",
    "dir": "all-MiniLM-L6-v2",
    "files": {
        "1_Pooling/config.json": "4be450dde3b0273bb9787637cfbd28fe04a7ba6ab9d36ac48e92b11e350ffc23",
        "config.json": "953f9c0d463486b10a6871cc2fd59f223b2c70184f49815e7efbcab5d8908b41",
        "config_sentence_transformers.json": "061ca9d39661d6c6d6de5ba27f79a1cd5770ea247f8d46412a68a498dc5ac9f3",
        "model.safetensors": "53aa51172d142c89d9012cce15ae4d6cc0ca6895895114379cacb4fab128d9db",
        "modules.json": "84e40c8e006c9b1d6c122e02cba9b02458120b5fb0c87b746c41e0207cf642cf",
        "sentence_bert_config.json": "fc1993fde0a95c24ec6c022539d41cf6e2f7c9721e5415d6fb6897472a9cd4b7",
        "special_tokens_map.json": "303df45a03609e4ead04bc3dc1536d0ab19b5358db685b6f3da123d05ec200e3",
        "tokenizer.json": "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037",
        "tokenizer_config.json": "acb92769e8195aabd29b7b2137a9e6d6e25c476a4f15aa4355c233426c61576b",
        "vocab.txt": "07eced375cec144d27c900241f3e339478dec958f92fddbc551f295c992038a3",
    },
}


class ModelPinError(RuntimeError):
    """A pinned model is missing or does not match its hash."""


def models_base() -> Path:
    given = os.environ.get("CERYS_MODELS_DIR") or os.environ.get("ASSISTANT_MODELS")
    if given:
        return Path(given).expanduser()
    return Path(__file__).resolve().parent.parent / "data" / "models"


def hf_hub_dir() -> Path:
    base = os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE")
    if base:
        return Path(base).expanduser()
    home = os.environ.get("HF_HOME")
    root = Path(home).expanduser() if home else Path.home() / ".cache" / "huggingface"
    return root / "hub"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def verified_dir(pin: dict, folder: Path, *, allow_symlink: bool = False) -> bool:
    """True only when every pinned file exists with the exact SHA-256. Symlinks are refused in our own
    install folder; a Hugging Face snapshot's links to its content-addressed blobs are followed and hashed."""
    for rel, want in pin["files"].items():
        p = folder / rel
        try:
            if p.is_symlink() and not allow_symlink:
                return False
            if p.is_symlink():
                real = p.resolve()
                hub = hf_hub_dir().resolve()
                if hub != real and hub not in real.parents:
                    return False
            if not p.is_file():
                return False
        except OSError:
            return False
        if _sha256(p) != want:
            return False
    return True


def cached(pin: dict) -> Path | None:
    """A verified local install or pinned HF snapshot, or None."""
    local = models_base() / pin["dir"]
    if verified_dir(pin, local):
        return local
    snapshot = hf_hub_dir() / ("models--" + pin["repo"].replace("/", "--")) / "snapshots" / pin["revision"]
    if verified_dir(pin, snapshot, allow_symlink=True):
        return snapshot
    return None


def fetch(pin: dict, dest: Path | None = None) -> Path:
    """Download this pin's exact revision over HTTPS into `dest`, verifying each file before use."""
    dest = Path(dest or (models_base() / pin["dir"]))
    if dest.is_symlink():
        raise ModelPinError(f"refusing symlinked model folder: {dest}")
    if verified_dir(pin, dest):
        return dest
    base = f"https://huggingface.co/{pin['repo']}/resolve/{pin['revision']}/"
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    for rel, want in pin["files"].items():
        target = dest / rel
        if target.is_symlink():
            raise ModelPinError(f"refusing symlinked model file: {target}")
        if target.is_file() and _sha256(target) == want:
            continue
        if target.parent.is_symlink():
            raise ModelPinError(f"refusing symlinked model folder: {target.parent}")
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = target.with_name(target.name + ".part")
        try:
            req = urllib.request.Request(base + rel, headers={"User-Agent": "cerys-pinned-model"})
            h = hashlib.sha256()
            got = 0
            with urllib.request.urlopen(req, timeout=120) as r, tmp.open("wb") as out:
                if r.geturl().split(":", 1)[0].lower() != "https":
                    raise ModelPinError("model download was redirected away from HTTPS")
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    got += len(chunk)
                    if got > 1_500_000_000:
                        raise ModelPinError("model file is unexpectedly large")
                    h.update(chunk)
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            if h.hexdigest() != want:
                raise ModelPinError(f"{rel} is not what it should be (checksum mismatch); it was not used")
            os.chmod(tmp, 0o600)
            tmp.replace(target)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    if not verified_dir(pin, dest):
        raise ModelPinError("model files did not verify after download")
    return dest
