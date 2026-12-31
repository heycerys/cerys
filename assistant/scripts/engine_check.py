"""Can an engine's ELF programs and libraries use the network? Her engine must not be able to send what she reads anywhere.

findings(folder) checks every ELF program and library in one engine component folder: which libraries each of them loads, which
functions it takes from outside, and whether there is an address in it. This check is ELF-only: it deliberately does not scan
Python source (the Terminal's serve/server.py and its Python runtime live outside these folders), and an empty list means only
that no scanned ELF file shows network code or an address. A file that can't be read is a finding too.

This runs each time an engine component is copied for her (scripts/engine_models.py), on the copy itself. It isn't the only guard:
the primary one is systemd's PrivateNetwork=yes in systemd/cerys-engine.service: the whole engine and Python server run in a network
namespace with only loopback and no route anywhere. NVIDIA's three CUDA libraries are left out: they are the same in every engine,
and they do have sockets, to talk to the driver on this computer. Standard library only.
"""
from __future__ import annotations

import mmap
import re
import struct
from pathlib import Path

NET_LIBS = ("libcurl", "libssl", "libcrypto", "libgnutls", "libnghttp", "libresolv", "libzmq", "libwebsockets", "libsoup", "libnss_dns")
NET_SYMS = {"socket", "connect", "bind", "listen", "accept", "accept4", "getaddrinfo", "gethostbyname", "gethostbyname_r", "getnameinfo",
            "sendto", "recvfrom", "sendmsg", "recvmsg", "inet_pton", "inet_aton", "res_query", "res_search"}
URL = re.compile(rb"\b(?:https?|wss?|ftp)://[\x21-\x7e]{3,}")
NVIDIA = re.compile(r"lib(cudart|cublas|cublasLt)\.so(\.\d+)*$")
_DYNAMIC, _DYNSYM, _NEEDED = 6, 11, 1


def is_program(p: Path) -> bool:
    if not p.is_file() or p.is_symlink():
        return False
    with open(p, "rb") as f:
        return f.read(4) == b"\x7fELF"


def outside(data) -> tuple[list[str], set[str]]:
    """(the libraries it loads, the functions it takes from them) of one 64-bit ELF file. ValueError when it can't be read."""
    if data[:6] != b"\x7fELF\x02\x01":
        raise ValueError("not a 64-bit program")
    try:
        start = struct.unpack_from("<Q", data, 0x28)[0]
        size, count = struct.unpack_from("<HH", data, 0x3A)
        if not start or not count or size < 64:
            raise ValueError("it has no table of contents")
        parts = [struct.unpack_from("<IIQQQQIIQQ", data, start + i * size) for i in range(count)]
        libs, names, seen = [], set(), False
        for _name, kind, _flags, _addr, at, length, link, _info, _align, each in parts:
            if kind not in (_DYNAMIC, _DYNSYM):
                continue
            seen = True
            table = parts[link][4]

            def text(offset: int) -> str:
                end = data.find(b"\0", table + offset)
                return data[table + offset:end].decode("ascii", "replace")
            for pos in range(at, at + length, each or (16 if kind == _DYNAMIC else 24)):
                if kind == _DYNAMIC:
                    tag, value = struct.unpack_from("<qQ", data, pos)
                    if tag == 0:
                        break
                    if tag == _NEEDED:
                        libs.append(text(value))
                else:
                    name, _i, _o, section = struct.unpack_from("<IBBH", data, pos)
                    if section == 0 and name:                    # not defined here: it comes from a library
                        names.add(text(name))
    except (struct.error, IndexError):
        raise ValueError("it is damaged") from None
    if not seen:
        raise ValueError("it doesn't say what it loads")
    return libs, names


def findings(folder: Path) -> list[str]:
    """Network-related findings in the ELF programs and libraries under `folder`, one line each; [] when none of those files shows any."""
    out, programs = [], sorted(p for p in folder.rglob("*") if not NVIDIA.match(p.name) and is_program(p))
    if not programs:
        return ["there is no program in it"]
    for p in programs:
        with open(p, "rb") as f, mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ) as data:
            try:
                libs, names = outside(data)
            except ValueError as err:
                out.append(f"{p.name} can't be checked: {err}")
                continue
            out += [f"{p.name} loads {lib}" for lib in libs if lib.startswith(NET_LIBS)]
            out += [f"{p.name} uses {name}()" for name in sorted(names & NET_SYMS)]
            out += [f"{p.name} contains the address {url}" for url in sorted({m.group(0).decode("ascii", "replace")[:80] for m in URL.finditer(data)})[:5]]
    return out
