"""A made-up program file for tests: just enough of an ELF file to say which libraries it loads and which functions it uses."""
import struct


def elf(libs: tuple = ("libc.so.6",), uses: tuple = ("printf",), inside: bytes = b"") -> bytes:
    text = b"\0"
    at = {}
    for word in (*libs, *uses):
        at[word] = len(text)
        text += word.encode() + b"\0"
    syms = bytes(24) + b"".join(struct.pack("<IBBHQQ", at[u], 0x12, 0, 0, 0, 0) for u in uses)
    dyn = b"".join(struct.pack("<qQ", 1, at[lib]) for lib in libs) + bytes(16)
    head = 64
    where = (head, head + len(text), head + len(text) + len(syms))
    table = where[2] + len(dyn) + len(inside)
    parts = [(0, 0, 0, 0, 0), (3, where[0], len(text), 0, 0), (11, where[1], len(syms), 1, 24), (6, where[2], len(dyn), 1, 16)]
    return (b"\x7fELF\x02\x01\x01" + bytes(9) + struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, 0, 0, table, 0, 64, 0, 0, 64, len(parts), 0)
            + text + syms + dyn + inside
            + b"".join(struct.pack("<IIQQQQIIQQ", 0, kind, 0, 0, off, size, link, 0, 1, each) for kind, off, size, link, each in parts))
