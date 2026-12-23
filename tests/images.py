"""Builds small NTFS, FAT32 and exFAT disk images holding known deleted files."""

from __future__ import annotations

import struct

CLUSTER = 4096
ROOT_REF = 5 | 5 << 48


def ft(timestamp: int) -> int:
    return (timestamp + 11_644_473_600) * 10_000_000


def _resident(kind: int, content: bytes, name: str = "") -> bytes:
    raw = name.encode("utf-16-le")
    at = 24 + len(raw) + (-len(raw) % 8)
    total = at + len(content) + (-(at + len(content)) % 8)
    head = struct.pack("<IIBBHHHIHBB", kind, total, 0, len(name), 24, 0, 0, len(content), at, 0, 0)
    return (head + raw).ljust(at, b"\0") + content.ljust(total - at, b"\0")


def _runs(runs) -> bytes:
    out, last = b"", 0
    for lcn, count in runs:
        n = count.to_bytes((count.bit_length() + 8) // 8, "little")
        if lcn is None:
            out += bytes([len(n)]) + n
            continue
        delta = lcn - last
        last = lcn
        width = (delta.bit_length() + 8) // 8
        out += bytes([width << 4 | len(n)]) + n + delta.to_bytes(width, "little", signed=True)
    return out + b"\0"


def nonresident(runs, size, valid=None, name="", first=0, flags=0, unit=0) -> bytes:
    raw = name.encode("utf-16-le")
    base = 72 if flags else 64
    at = base + len(raw) + (-len(raw) % 8)
    body = _runs(runs)
    total = at + len(body) + (-(at + len(body)) % 8)
    count = sum(c for _, c in runs)
    head = struct.pack("<IIBBHHHQQHHIQQQ", 0x80, total, 1, len(name), base, flags, 0, first,
                       first + count - 1, at, unit, 0, count * CLUSTER, size,
                       size if valid is None else valid)
    return ((head.ljust(base, b"\0") + raw).ljust(at, b"\0") + body).ljust(total, b"\0")


def file_name(name: str, parent: int, space: int = 1) -> bytes:
    raw = name.encode("utf-16-le")
    return _resident(0x30, struct.pack("<Q", parent) + bytes(56) + bytes([len(name), space]) + raw)


def std_info(created: int = 1_700_000_000, modified: int = 1_700_000_500) -> bytes:
    return _resident(0x10, struct.pack("<QQQQ", ft(created), ft(modified), 0, 0) + bytes(16))


def record(attrs: list[bytes], seq: int, in_use: bool, is_dir=False, base=0) -> bytes:
    body = b"".join(attrs) + b"\xff\xff\xff\xff\0\0\0\0"
    rec = bytearray(1024)
    struct.pack_into("<4sHHQHHHHIIQ", rec, 0, b"FILE", 48, 3, 0, seq, 1, 56,
                     in_use | is_dir << 1, 56 + len(body), 1024, base)
    rec[56:56 + len(body)] = body
    mark = b"\x07\x00"
    rec[48:50] = mark
    for i in (1, 2):
        rec[48 + i * 2:50 + i * 2] = rec[i * 512 - 2:i * 512]
        rec[i * 512 - 2:i * 512] = mark
    return bytes(rec)


def usn(ref: int, parent: int, when: int, name: str, reason: int = 0x80000200,
        folder: bool = False) -> bytes:
    raw = name.encode("utf-16-le")
    size = 60 + len(raw) + (-(60 + len(raw)) % 8)
    return struct.pack("<IHHQQQQIIIIHH", size, 2, 0, ref, parent, 0, ft(when), reason, 0, 0,
                       0x10 if folder else 0x20,
                       len(raw), 60).ljust(60, b"\0") .__add__(raw).ljust(size, b"\0")


class NtfsImage:
    """1000 clusters: the MFT is split in two pieces to prove fragmentation works."""

    count = 1000
    mft_runs = [(10, 8), (40, 24)]

    def __init__(self):
        self.disk = bytearray(self.count * CLUSTER)
        self.used = {0, *range(10, 18), *range(40, 64), 70}
        self.records: dict[int, bytes] = {}

    def put(self, cluster: int, data: bytes, live=False) -> None:
        self.disk[cluster * CLUSTER:cluster * CLUSTER + len(data)] = data
        if live:
            self.used.update(range(cluster, cluster - (-len(data) // CLUSTER)))

    def deleted(self, number: int, name: str, parent: int, *attrs: bytes, seq=2) -> None:
        self.records[number] = record([std_info(), file_name(name, parent), *attrs], seq, False)

    def folder(self, number: int, name: str, parent: int, seq=1, in_use=True) -> int:
        """Returns the reference its children hold."""
        self.records[number] = record([std_info(), file_name(name, parent)], seq, in_use, True)
        return number | (seq if in_use else seq - 1) << 48

    def build(self) -> bytes:
        boot = bytearray(512)
        boot[3:11] = b"NTFS    "
        struct.pack_into("<HB", boot, 11, 512, 8)
        struct.pack_into("<QQ", boot, 40, self.count * 8, 10)
        boot[64] = 0xF6  # 1024-byte records
        self.disk[:512] = boot
        total = 32 * CLUSTER
        self.records[0] = record([std_info(), file_name("$MFT", ROOT_REF),
                                  nonresident(self.mft_runs, total)], 1, True)
        self.records[5] = record([std_info(), file_name(".", ROOT_REF)], 5, True, True)
        bitmap = bytearray((self.count + 7) // 8)
        for c in self.used:
            bitmap[c >> 3] |= 1 << (c & 7)
        self.records[6] = record([std_info(), file_name("$Bitmap", ROOT_REF),
                                  nonresident([(70, 1)], len(bitmap))], 6, True)
        self.disk[70 * CLUSTER:70 * CLUSTER + len(bitmap)] = bitmap
        places = [start + i for start, n in self.mft_runs for i in range(n)]
        for number, raw in self.records.items():
            at = places[number // 4] * CLUSTER + number % 4 * 1024
            self.disk[at:at + 1024] = raw
        return bytes(self.disk)


def fat_entry(name: bytes, attr: int, cluster: int, size: int, keep_high=True) -> bytes:
    high = cluster >> 16 if keep_high else 0
    return struct.pack("<11sBBBHHHHHHHI", name, attr, 0, 0, 0, 0x5A21, 0, high, 0x6000, 0x5A21,
                       cluster & 0xFFFF, size)


def long_entries(name: str, deleted: bool) -> bytes:
    raw = name.encode("utf-16-le")
    if len(name) % 13:
        raw += b"\0\0"
    raw += b"\xff" * (-len(raw) % 26)
    parts = [raw[i:i + 26] for i in range(0, len(raw), 26)]
    out = b""
    for i in range(len(parts), 0, -1):
        p = parts[i - 1]
        order = 0xE5 if deleted else i | (0x40 if i == len(parts) else 0)
        out += bytes([order]) + p[:10] + b"\x0f\0\x55" + p[10:22] + b"\0\0" + p[22:]
    return out


class Fat32Image:
    """Sparse FAT32 with 512-byte clusters and over 65,536 of them."""

    def __init__(self, count=140_000):
        self.count = count
        self.reserved = 32
        self.fat_sectors = -(-(count + 2) * 4 // 512)
        self.data_start = (self.reserved + self.fat_sectors) * 512
        self.disk = bytearray(self.data_start + count * 512)
        self.fat = {0: 0x0FFFFFF8, 1: 0x0FFFFFFF, 2: 0x0FFFFFFF}

    def put(self, cluster: int, data: bytes, live=False) -> None:
        at = self.data_start + (cluster - 2) * 512
        self.disk[at:at + len(data)] = data
        if live:
            n = -(-len(data) // 512)
            for i in range(n):
                self.fat[cluster + i] = cluster + i + 1 if i < n - 1 else 0x0FFFFFFF

    def build(self) -> bytes:
        boot = bytearray(512)
        struct.pack_into("<HBHBHH", boot, 11, 512, 1, self.reserved, 1, 0, 0)
        struct.pack_into("<II", boot, 32, len(self.disk) // 512, self.fat_sectors)
        struct.pack_into("<I", boot, 44, 2)
        boot[510:] = b"\x55\xaa"
        self.disk[:512] = boot
        for c, value in self.fat.items():
            struct.pack_into("<I", self.disk, self.reserved * 512 + c * 4, value)
        return bytes(self.disk)


def exfat_set(name: str, cluster: int, size: int, one_piece: bool, deleted: bool, is_dir=False):
    parts = [name[i:i + 15] for i in range(0, len(name), 15)]
    live = 0 if deleted else 0x80
    stamp = (2024 - 1980) << 25 | 6 << 21 | 15 << 16 | 12 << 11
    main = struct.pack("<BBHHHIII", 5 | live, len(parts) + 1, 0, 0x10 if is_dir else 0x20, 0,
                       stamp, stamp, stamp) + bytes([0, 0, 0x80, 0x80, 0x80]).ljust(12, b"\0")
    stream = struct.pack("<BBBBHHQII Q".replace(" ", ""), 0x40 | live, 3 if one_piece else 1, 0,
                         len(name), 0, 0, size, 0, cluster, size)
    out = main[:32] + stream
    for p in parts:
        out += bytes([0x41 | live, 0]) + p.encode("utf-16-le").ljust(30, b"\0")
    return out


class ExFatImage:
    def __init__(self, count=2000):
        self.count = count
        self.disk = bytearray((64 + count) * CLUSTER)
        self.fat = {2: 0xFFFFFFFF, 3: 0xFFFFFFFF}
        self.used = {2, 3}

    def put(self, cluster: int, data: bytes) -> None:
        at = (64 + cluster - 2) * CLUSTER
        self.disk[at:at + len(data)] = data

    def build(self, root: bytes) -> bytes:
        boot = bytearray(512)
        boot[3:11] = b"EXFAT   "
        struct.pack_into("<5I", boot, 80, 128, 128, 64 * 8, self.count, 2)
        boot[108], boot[109] = 9, 3
        self.disk[:512] = boot
        for c, value in self.fat.items():
            struct.pack_into("<I", self.disk, 128 * 512 + c * 4, value)
        bits = bytearray((self.count + 7) // 8)
        for c in self.used:
            bits[(c - 2) >> 3] |= 1 << ((c - 2) & 7)
        self.put(3, bytes(bits))
        entry = struct.pack("<BB18xIQ", 0x81, 0, 3, len(bits))
        self.put(2, entry + root)
        return bytes(self.disk)
