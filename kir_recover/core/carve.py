"""Deep scan: find files by their contents in free space, without any file index.

Each format is measured by following its own structure, so a result is only reported
when it really parses, and it ends at the right byte.
"""

from __future__ import annotations

import re
import struct
from typing import Callable

from .health import sniff
from .model import Cancelled, ClusterMap, DeletedFile, Health, Progress
from .volume import Volume

FOLDER = "Found by deep scan"
_BLOCK = 4 << 20
_FIRST_BYTES = frozenset(b"\xff\x89G%P\xd0R78\x1aS\x30OIB")
_CACHE = 1 << 18


class _Free:
    """The free space after some point, read as if it were one continuous file."""

    def __init__(self, volume: Volume, runs: list[tuple[int, int]], run: int, skip: int):
        self._volume = volume
        self._runs = runs
        self._next = run + 1
        self._map = [(0, runs[run][0] + skip, runs[run][1] - skip)]  # (logical, disk, length)
        self._cache_at, self._cache = 0, b""

    def _reach(self, offset: int) -> bool:
        while offset >= self._map[-1][0] + self._map[-1][2]:
            if self._next >= len(self._runs):
                return False
            start, length = self._runs[self._next]
            self._map.append((self._map[-1][0] + self._map[-1][2], start, length))
            self._next += 1
        return True

    def read(self, offset: int, length: int) -> bytes:
        at = offset - self._cache_at
        if 0 <= at and at + length <= len(self._cache):
            return self._cache[at:at + length]
        data = self._fetch(offset, max(length, _CACHE))
        self._cache_at, self._cache = offset, data
        return data[:length]

    def _fetch(self, offset: int, length: int) -> bytes:
        self._reach(offset + length - 1)
        parts = []
        for logical, disk, size in reversed(self._map):
            if logical + size <= offset:
                break
            if logical < offset + length:
                skip = max(offset - logical, 0)
                take = min(size - skip, offset + length - logical - skip)
                parts.append(self._volume.read(disk + skip, take))
        return b"".join(reversed(parts))

    def find(self, pattern: re.Pattern, offset: int, limit: int) -> int:
        """Position of the next match before ``limit``, or -1."""
        while offset < limit:
            data = self.read(offset, _CACHE)
            if len(data) < 2:
                return -1
            hit = pattern.search(data)
            if hit:
                return offset + hit.start() if offset + hit.start() < limit else -1
            if len(data) < _CACHE:
                return -1
            offset += len(data) - 32  # Overlap, in case a match straddles two blocks.
        return -1

    def extents(self, size: int) -> list[tuple[int, int]]:
        self._reach(size - 1)
        return [(disk, min(length, size - logical))
                for logical, disk, length in self._map if logical < size]


Found = tuple[str, int, bool] | None  # (extension, size, complete)


def _u16(src: _Free, at: int, order: str = "<") -> int:
    data = src.read(at, 2)
    return struct.unpack(order + "H", data)[0] if len(data) == 2 else -1


def _jpg(src: _Free) -> Found:
    at, limit = 2, 200 << 20
    scanned = False
    while at < limit:
        head = src.read(at, 4)
        if len(head) < 2 or head[0] != 0xFF:
            break
        marker = head[1]
        if marker == 0xFF:
            at += 1
        elif marker == 0xD9:
            return ("jpg", at + 2, True) if scanned else None
        elif len(head) < 4:
            break
        elif marker in (0xC0, 0xC1, 0xC2, 0xC4, 0xDA, 0xDB, 0xDD, 0xFE) or 0xE0 <= marker <= 0xEF:
            at += 2 + (head[2] << 8 | head[3])
            if marker == 0xDA:
                scanned = True
                # Picture data never holds long blank stretches, so one means it was cut off.
                end = src.find(re.compile(rb"\xff[^\x00\xd0-\xd7\xff]|\x00{2048}", re.S), at, limit)
                if end < 0:
                    break
                at = end
        else:
            break
    return ("jpg", at, False) if scanned and at > 4096 else None


def _png(src: _Free) -> Found:
    at = 8
    while at < 500 << 20:
        head = src.read(at, 8)
        if len(head) < 8 or not head[4:].isalpha():
            return None
        length = struct.unpack(">I", head[:4])[0]
        at += length + 12
        if head[4:] == b"IEND":
            return "png", at, True
    return None


def _gif(src: _Free) -> Found:
    head = src.read(0, 13)
    at = 13 + (3 << (head[10] & 7) + 1 if head[10] & 0x80 else 0)
    frames = 0
    while at < 200 << 20:
        kind = src.read(at, 1)
        if kind == b";":
            return ("gif", at + 1, True) if frames else None
        if kind == b"!":
            at += 2
        elif kind == b",":
            info = src.read(at, 10)
            if len(info) < 10:
                return None
            at += 11 + (3 << (info[9] & 7) + 1 if info[9] & 0x80 else 0)
            frames += 1
        else:
            return None
        while True:
            size = src.read(at, 1)
            if not size:
                return None
            at += size[0] + 1
            if not size[0]:
                break
    return None


def _pdf(src: _Free) -> Found:
    head = src.read(0, 1024)
    if not head.startswith(b"%PDF-"):
        return None
    limit = 500 << 20
    exact = re.search(rb"/Linearized.{0,200}?/L\s+(\d+)", head, re.S)
    if exact and 1024 < int(exact[1]) < limit:
        size = int(exact[1])
        if b"%%EOF" in src.read(size - 32, 32):
            return "pdf", size, True
    at = 0
    while True:
        at = src.find(re.compile(rb"%%EOF"), at, limit)
        if at < 0:
            return None
        tail = src.read(at + 5, 64)
        ending = re.match(rb"\r?\n?", tail).end()
        at += 5 + ending
        # A saved-again PDF continues with more objects after its first ending.
        if not re.match(rb"\s*(\d+ \d+ obj|xref)", tail[ending:]):
            return "pdf", at, True


def _zip(src: _Free) -> Found:
    at, limit = 0, 4 << 30
    names = []
    kind = "zip"
    while at < limit:
        head = src.read(at, 46)
        if head[:4] == b"PK\x03\x04" and len(head) >= 30:
            flags, method = struct.unpack_from("<HH", head, 6)
            packed, _, name_len, extra_len = struct.unpack_from("<IIHH", head, 18)
            name = src.read(at + 30, name_len)
            names.append(name)
            if name == b"mimetype" and not method:
                text = src.read(at + 30 + name_len + extra_len, 80)
                kind = ("epub" if b"epub" in text else "odt" if b"opendocument.text" in text
                        else "ods" if b"opendocument.spreadsheet" in text
                        else "odp" if b"opendocument.presentation" in text else "zip")
            body = at + 30 + name_len + extra_len
            if packed == 0xFFFFFFFF or (flags & 8 and not packed):
                at = src.find(re.compile(rb"PK(?:\x03\x04|\x01\x02)"), body,
                              min(body + (1 << 30), limit))
                if at < 0:
                    return None
            else:
                at = body + packed
                if flags & 8 and src.read(at, 4) == b"PK\x07\x08":
                    at += 16
                elif flags & 8:
                    at += 12
        elif head[:4] == b"PK\x01\x02" and len(head) == 46:
            at += 46 + sum(struct.unpack_from("<HHH", head, 28))
        elif head[:4] == b"PK\x06\x06" and len(head) >= 12:
            at += 12 + struct.unpack_from("<Q", head, 4)[0]
        elif head[:4] == b"PK\x06\x07":
            at += 20
        elif head[:4] == b"PK\x05\x06" and len(head) >= 22:
            return _office_type(names, kind), at + 22 + struct.unpack_from("<H", head, 20)[0], True
        else:
            return None
    return None


def _office_type(names: list[bytes], kind: str) -> str:
    for prefix, ext in ((b"word/", "docx"), (b"xl/", "xlsx"), (b"ppt/", "pptx"),
                        (b"AndroidManifest.xml", "apk"), (b"META-INF/MANIFEST.MF", "jar")):
        if any(n.startswith(prefix) for n in names):
            return ext
    return kind


_BRANDS = {b"qt  ": "mov", b"M4A ": "m4a", b"M4V ": "m4v", b"heic": "heic", b"heix": "heic",
           b"mif1": "heic", b"avif": "avif", b"crx ": "cr3", b"3gp4": "3gp", b"3gp5": "3gp"}
_ATOMS = {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"uuid", b"moof", b"mfra",
          b"sidx", b"styp", b"meta", b"udta", b"pnot", b"emsg", b"prft"}


def _mp4(src: _Free) -> Found:
    head = src.read(0, 12)
    if head[4:8] != b"ftyp":
        return None
    ext = _BRANDS.get(head[8:12], "mp4")
    at, seen = 0, set()
    while True:
        head = src.read(at, 16)
        if len(head) < 8 or head[4:8] not in _ATOMS:
            break
        size = struct.unpack(">I", head[:4])[0]
        if size == 1 and len(head) == 16:
            size = struct.unpack(">Q", head[8:])[0]
        if size < 8 or at + size > 1 << 40:
            break
        seen.add(head[4:8])
        at += size
    index = b"meta" if ext in ("heic", "avif") else b"moov"
    return (ext, at, True) if index in seen and seen & {b"mdat", b"moof"} else None


def _riff(src: _Free) -> Found:
    head = src.read(0, 12)
    ext = {b"WAVE": "wav", b"AVI ": "avi", b"WEBP": "webp"}.get(head[8:12])
    size = struct.unpack_from("<I", head, 4)[0]
    if not ext or size < 32:
        return None
    return ext, size + 8 + (size & 1), True


def _7z(src: _Free) -> Found:
    head = src.read(0, 32)
    offset, size = struct.unpack_from("<QQ", head, 12)
    total = 32 + offset + size
    return ("7z", total, True) if size and total < 1 << 40 else None


def _rar(src: _Free) -> Found:
    if src.read(6, 2) == b"\x01\x00":
        return _rar5(src)
    at = 7
    for _ in range(1_000_000):
        head = src.read(at, 11)
        if len(head) < 7:
            return None
        kind, flags, size = struct.unpack_from("<BHH", head, 2)
        if not 0x72 <= kind <= 0x7B or size < 7:
            return None
        at += size
        if kind == 0x7B:
            return "rar", at, True
        if (flags & 0x8000 or kind == 0x74) and len(head) == 11:
            at += struct.unpack_from("<I", head, 7)[0]
    return None


def _rar5(src: _Free) -> Found:
    at = 8
    for _ in range(1_000_000):
        head = src.read(at + 4, 64)
        pos = 0

        def number() -> int:
            nonlocal pos
            value = shift = 0
            while pos < len(head) and shift < 70:
                byte = head[pos]
                pos += 1
                value |= (byte & 127) << shift
                shift += 7
                if not byte & 128:
                    return value
            return -1

        size = number()
        start = pos
        kind, flags = number(), number()
        if not 0 < size < 1 << 21 or not 1 <= kind <= 5 or flags < 0:
            return None
        if flags & 1:
            number()
        data = number() if flags & 2 else 0
        at += 4 + start + size + max(data, 0)
        if kind == 5:
            return "rar", at, True
    return None


def _ole(src: _Free) -> Found:
    """Word, Excel and PowerPoint files from before 2007."""
    head = src.read(0, 512)
    if len(head) < 512:
        return None
    shift = struct.unpack_from("<H", head, 30)[0]
    if shift not in (9, 12):
        return None
    sector = 1 << shift
    fat_count, dir_at = struct.unpack_from("<II", head, 44)
    difat_at, difat_count = struct.unpack_from("<II", head, 68)
    fats = [x for x in struct.unpack_from("<109I", head, 76) if x < 0xFFFFFFFA]
    for _ in range(min(difat_count, 1000)):
        block = src.read((difat_at + 1) * sector, sector)
        if len(block) < sector:
            return None
        values = struct.unpack(f"<{sector // 4}I", block)
        fats += [x for x in values[:-1] if x < 0xFFFFFFFA]
        difat_at = values[-1]
    if not fats or len(fats) != fat_count:
        return None
    last = -1
    for i in range(len(fats) - 1, -1, -1):
        block = src.read((fats[i] + 1) * sector, sector)
        if len(block) < sector:
            return None
        values = struct.unpack(f"<{sector // 4}I", block)
        used = [j for j, x in enumerate(values) if x != 0xFFFFFFFF]
        if used:
            last = i * (sector // 4) + used[-1]
            break
    if last < 0:
        return None
    folder = src.read((dir_at + 1) * sector, sector * 4)
    ext = "ole"
    for name, kind in (("WordDocument", "doc"), ("Workbook", "xls"), ("Book", "xls"),
                       ("PowerPoint Document", "ppt"), ("__properties_version1.0", "msg")):
        if name.encode("utf-16-le") in folder:
            ext = kind
            break
    return ext, (last + 2) * sector, True


def _psd(src: _Free) -> Found:
    head = src.read(0, 26)
    if len(head) < 26 or head[4:6] not in (b"\0\1", b"\0\2"):
        return None
    big = head[5] == 2
    channels, height, width, depth = struct.unpack_from(">HIIH", head, 12)
    at = 26
    for section in range(3):
        wide = big and section == 2
        raw = src.read(at, 8 if wide else 4)
        if len(raw) < (8 if wide else 4):
            return None
        at += len(raw) + int.from_bytes(raw, "big")
    packing = _u16(src, at, ">")
    at += 2
    rows = height * channels
    if packing == 0:
        return "psd", at + rows * ((width * depth + 7) // 8), True
    if packing != 1 or rows > 10_000_000:
        return None
    entry = 4 if big else 2
    table = src.read(at, rows * entry)
    if len(table) < rows * entry:
        return None
    total = sum(struct.unpack(f">{rows}{'I' if big else 'H'}", table))
    return "psd", at + len(table) + total, True


def _mkv(src: _Free) -> Found:
    def number(at: int, keep: bool) -> tuple[int, int]:
        raw = src.read(at, 8)
        if not raw or not raw[0]:
            return -1, 0
        length = 9 - raw[0].bit_length()
        value = int.from_bytes(raw[:length], "big")
        return (value if keep else value & ~(1 << 7 * length)), length

    size, used = number(4, False)
    if not 0 < size < 4096:
        return None
    ext = "webm" if b"webm" in src.read(4 + used, size) else "mkv"
    at = 4 + used + size
    tag, used = number(at, True)
    if tag != 0x18538067:
        return None
    at += used
    size, used = number(at, False)
    if size <= 0 or size >= (1 << 7 * used) - 1:
        return None  # A live recording that never stored its length.
    return ext, at + used + size, True


def _asf(src: _Free) -> Found:
    head = src.read(0, 8192)
    at = head.find(bytes.fromhex("a1dcab8c47a9cf118ee400c00c205365"))
    if at < 0 or at + 48 > len(head):
        return None
    size = struct.unpack_from("<Q", head, at + 40)[0]
    video = bytes.fromhex("c0ef19bc4d5bcf11a8fd00805f5c442b") in head
    return ("wmv" if video else "wma", size, True) if 1024 < size < 1 << 40 else None


def _ogg(src: _Free) -> Found:
    at = 0
    while True:
        head = src.read(at, 282)
        if head[:4] != b"OggS" or len(head) < 27:
            return None
        at += 27 + head[26] + sum(head[27:27 + head[26]])
        if head[5] & 4:
            return "ogg", at, True


_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}
_BITS_V1 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
_BITS_V2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)


def _mp3(src: _Free) -> Found:
    tag = src.read(0, 10)
    if len(tag) < 10 or any(b & 128 for b in tag[6:10]):
        return None
    at = 10 + (tag[6] << 21 | tag[7] << 14 | tag[8] << 7 | tag[9])
    pad = src.find(re.compile(rb"[^\x00]"), at, at + 65536)
    at = pad if pad > 0 else at
    frames = 0
    while True:
        head = src.read(at, 4)
        if len(head) < 4 or head[0] != 0xFF or head[1] & 0xE6 != 0xE2:
            break
        version, rate, bits = head[1] >> 3 & 3, head[2] >> 2 & 3, head[2] >> 4
        if version == 1 or rate == 3 or not 0 < bits < 15:
            break
        speed = (_BITS_V1 if version == 3 else _BITS_V2)[bits] * 1000
        at += (144 if version == 3 else 72) * speed // _RATES[version][rate] + (head[2] >> 1 & 1)
        frames += 1
    if frames < 20:
        return None
    if src.read(at, 3) == b"TAG":
        at += 128
    return "mp3", at, True


def _bmp(src: _Free) -> Found:
    head = src.read(0, 30)
    if len(head) < 30:
        return None
    size, reserved, pixels, info, width, height, planes, depth = struct.unpack_from(
        "<IIIIiiHH", head, 2)
    if (reserved or info not in (40, 52, 56, 108, 124) or planes != 1 or not width
            or depth not in (1, 4, 8, 16, 24, 32) or not 14 + info <= pixels < size):
        return None
    return ("bmp", size, True) if size < 1 << 30 else None


def _sqlite(src: _Free) -> Found:
    head = src.read(0, 100)
    page = struct.unpack_from(">H", head, 16)[0]
    page = 65536 if page == 1 else page
    pages = struct.unpack_from(">I", head, 28)[0]
    if page < 512 or page & page - 1 or not pages:
        return None
    return "sqlite", page * pages, True


_MEASURE: dict[str, Callable[[_Free], Found]] = {
    "jpg": _jpg, "png": _png, "gif": _gif, "pdf": _pdf, "zip": _zip, "mp4": _mp4, "riff": _riff,
    "7z": _7z, "rar": _rar, "ole": _ole, "psd": _psd, "mkv": _mkv, "asf": _asf, "ogg": _ogg,
    "mp3": _mp3, "bmp": _bmp, "sqlite": _sqlite,
}


def deep_scan(volume: Volume, clusters: ClusterMap, progress: Progress,
              known: set[int]) -> list[DeletedFile]:
    """Search free space for files, skipping those that start at a ``known`` offset.

    Stopping early keeps whatever was found so far, since this can take hours.
    """
    found: list[DeletedFile] = []
    try:
        _search(volume, clusters, progress, known, found)
    except Cancelled:
        pass
    return found


def _search(volume: Volume, clusters: ClusterMap, progress: Progress, known: set[int],
            found: list[DeletedFile]) -> None:
    runs = list(clusters.free_runs())
    total = sum(length for _, length in runs) or 1
    step = clusters.cluster
    counts: dict[str, int] = {}
    passed = 0
    resume = 0  # Disk offset where the last complete file ended.
    for index, (start, length) in enumerate(runs):
        for block_at in range(0, length, _BLOCK):
            progress.step("Searching free space for files", (passed + block_at) / total)
            block = volume.read(start + block_at, min(_BLOCK, length - block_at))
            for at in range(0, len(block), step):
                if block[at] not in _FIRST_BYTES and block[at + 4:at + 8] != b"ftyp":
                    continue
                disk = start + block_at + at
                if disk < resume or disk in known:
                    continue
                kind = _kind(block[at:at + 64])
                if not kind:
                    continue
                src = _Free(volume, runs, index, block_at + at)
                try:
                    result = _MEASURE[kind](src)
                except (struct.error, IndexError):
                    result = None
                if not result:
                    continue
                ext, size, complete = result
                extents = src.extents(size)
                if sum(n for _, n in extents) < size:
                    continue  # It would run past the end of the drive's free space.
                counts[ext] = counts.get(ext, 0) + 1
                found.append(DeletedFile(
                    f"{ext.upper()} {counts[ext]:05}.{ext}", f"{FOLDER}\\{ext.upper()}", size,
                    extents, found_by_content=True,
                    health=Health.GOOD if complete else Health.PARTIAL,
                    reason=("Found by its contents. The original name and folder are gone."
                            if complete else "The end of this file is missing or damaged.")))
                progress.found += 1
                if complete:
                    # Runs are in disk order, so this also skips the file's later pieces.
                    resume = extents[-1][0] + extents[-1][1]
        passed += length


def _kind(head: bytes) -> str | None:
    kind = sniff(head)
    if kind == "pdf" and not head.startswith(b"%PDF-"):
        return None
    if kind is None and head[:2] == b"BM":
        return "bmp"
    return kind if kind in _MEASURE else None
