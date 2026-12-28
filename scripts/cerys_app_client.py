"""Small client for cerysd plus the human identity it approves with.

Stdlib only. Ed25519 signing is libsodium through ``ctypes``, the library the
kernel and the login use. Nothing here is imported by the Nim kernel; these are
operator tools.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import socket
import stat
import sys
import time
from pathlib import Path

SOCKET_TIMEOUT = 30.0
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ID_PREFIX = "sha256:"


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def default_socket() -> str:
    override = os.environ.get("CERYS_APP_SOCKET")
    if override:
        return override
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return str(Path(runtime) / "cerys-desktop" / "cerysd.sock")
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state else Path.home() / ".local" / "state"
    return str(base / "cerys-desktop" / "run" / "cerysd.sock")


def state_dir() -> Path:
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state else Path.home() / ".local" / "state"
    return base / "cerys-desktop"


def status_path(socket_path: str | None = None) -> str:
    """The daemon's sibling status file."""
    override = os.environ.get("CERYS_APP_STATUS")
    if override:
        return override
    return (socket_path or default_socket()) + ".json"


def _owner_only(path: Path) -> bool:
    try:
        info = path.stat()
    except OSError:
        return False
    return info.st_uid == os.getuid() and (info.st_mode & 0o077) == 0


def read_status(socket_path: str | None = None) -> dict:
    """Read the daemon's status file, refusing anything not owner-only.

    Raises ``FileNotFoundError`` when there is no usable status file, so a
    caller can fall back to the conventional socket path.
    """
    path = Path(status_path(socket_path))
    if not _owner_only(path):
        raise FileNotFoundError(f"no owner-only Cerys Desktop status file at {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("socket"), str):
        raise ValueError(f"malformed Cerys Desktop status file at {path}")
    return data


def discover_socket() -> str:
    """Prefer the socket the running daemon published; fall back to the default."""
    override = os.environ.get("CERYS_APP_SOCKET")
    if override:
        return override
    fallback = default_socket()
    try:
        published = read_status(fallback)["socket"]
    except (OSError, ValueError):
        return fallback
    return published if os.path.exists(published) else fallback


def identity_path() -> Path:
    override = os.environ.get("CERYS_APP_IDENTITY")
    if override:
        return Path(override).expanduser()
    config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config) if config else Path.home() / ".config"
    return base / "cerys-desktop" / "identity.key"


def call(socket_path: str, method: str, params: dict | None = None,
         timeout: float = SOCKET_TIMEOUT):
    """One JSON-RPC call over the Unix socket (connection-per-request)."""
    request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(socket_path)
        client.sendall((json.dumps(request) + "\n").encode("utf-8"))
        chunks = []
        while not chunks or not chunks[-1].endswith(b"\n"):
            chunk = client.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    line = b"".join(chunks).decode("utf-8").strip()
    if not line:
        raise RpcError(-1, "empty response from cerysd")
    response = json.loads(line)
    if "error" in response:
        raise RpcError(int(response["error"].get("code", -1)),
                       str(response["error"].get("message", "rpc error")))
    return response.get("result")


def poll(socket_path: str, to: str, after: int = 0, limit: int = 100,
         wait_ms: int = 0, timeout: float | None = None):
    """Long-poll the bus. Returns ``{"messages", "cursor", "timed_out"}``.

    ``cursor`` is the sequence to resume from; it does not move when the page
    is empty. ``wait_ms`` is capped by the daemon (30 s).
    """
    params = {"to": to, "after": int(after), "limit": int(limit),
              "wait_ms": int(wait_ms)}
    if timeout is None:
        timeout = SOCKET_TIMEOUT + max(0, int(wait_ms)) / 1000.0
    return call(socket_path, "bus.poll", params, timeout=timeout)


def new_ulid() -> str:
    """26-char Crockford base32 ULID, monotonic within a process."""
    millis = int(time.time() * 1000)
    # 48-bit timestamp, then 80 bits of randomness.
    value = millis
    time_part = []
    for _ in range(10):
        time_part.append(ALPHABET[value & 31])
        value >>= 5
    random_part = "".join(ALPHABET[byte & 31] for byte in os.urandom(16))
    return "".join(reversed(time_part)) + random_part


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def artifact_id(content: bytes) -> str:
    import hashlib

    return ID_PREFIX + hashlib.sha256(content).hexdigest()


def _sodium():
    for name in filter(None, (ctypes.util.find_library("sodium"), "libsodium.so.26", "libsodium.so.23", "libsodium.so")):
        try:
            lib = ctypes.CDLL(name)
        except OSError:
            continue
        if lib.sodium_init() < 0:
            break
        return lib
    raise RuntimeError("libsodium is needed to sign approvals")


class HumanIdentity:
    """The owner's Ed25519 key. Read 0600; created 0600 in a 0700 directory."""

    def __init__(self, path: Path, seed: bytes):
        if len(seed) != 32:
            raise ValueError("an Ed25519 seed must be 32 bytes")
        self.path = path
        self.seed = seed
        self._lib = _sodium()
        public, self._secret = ctypes.create_string_buffer(32), ctypes.create_string_buffer(64)
        if self._lib.crypto_sign_seed_keypair(public, self._secret, seed) != 0:
            raise RuntimeError("libsodium could not derive the key pair")
        self.public_hex = public.raw.hex()

    def sign_hex(self, message: str) -> str:
        data, signature = message.encode("utf-8"), ctypes.create_string_buffer(64)
        if self._lib.crypto_sign_detached(signature, None, data, ctypes.c_ulonglong(len(data)), self._secret) != 0:
            raise RuntimeError("libsodium could not sign")
        return signature.raw.hex()

    def receipt(self, request: dict, approved_by: str, decision: str,
                note: str = "") -> dict:
        receipt = {
            "id": new_ulid(),
            "task": request["task"],
            "action": request["action"],
            "resource": request["resource"],
            "requested_by": request["requested_by"],
            "approved_by": approved_by,
            "decision": decision,
            "issued_at": now_rfc3339(),
            "signature": "",
        }
        if request.get("capability"):
            receipt["capability"] = request["capability"]
        if note:
            receipt["note"] = note
        body = {key: value for key, value in receipt.items() if key != "signature"}
        receipt["signature"] = "ed25519:" + self.sign_hex(canonical_json(body))
        return receipt


def now_rfc3339() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def load_identity(path: Path | None = None) -> HumanIdentity:
    path = path or identity_path()
    if not path.is_file():
        raise FileNotFoundError(
            f"no Cerys Desktop identity at {path}; run scripts/cerys-desktop-identity.py init")
    mode = path.stat().st_mode
    if stat.S_IMODE(mode) & 0o077:
        raise ValueError(f"{path} can be read by others; run: chmod 600 {path}")
    seed = bytes.fromhex(path.read_text(encoding="ascii").strip())
    return HumanIdentity(path, seed)


def create_identity(path: Path | None = None) -> HumanIdentity:
    path = path or identity_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    if path.exists():
        raise FileExistsError(f"identity already exists at {path}")
    seed = os.urandom(32)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, 0o600)
    try:
        os.write(fd, seed.hex().encode("ascii") + b"\n")
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(path, 0o600)
    return HumanIdentity(path, seed)


def human_id() -> str:
    explicit = os.environ.get("CERYS_APP_HUMAN")
    if explicit:
        return explicit if explicit.startswith("human:") else "human:" + explicit
    import getpass

    return "human:" + getpass.getuser()


def shell_quote(argv: list[str]) -> str:
    import shlex

    return " ".join(shlex.quote(arg) for arg in argv)


def main(argv: list[str] | None = None) -> int:
    """`python3 -m`-style helper: print the identity and its issuer argument."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in {"show", "init"}:
        print("usage: cerys_app_client.py show|init", file=sys.stderr)
        return 2
    if args[0] == "init":
        identity = create_identity()
        print(f"created {identity.path}")
    else:
        identity = load_identity()
    print(f"path:   {identity.path}")
    print(f"public: {identity.public_hex}")
    print(f"issuer: {human_id()}:{identity.public_hex}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
