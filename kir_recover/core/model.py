"""Shared types: deleted files, cluster maps, and reading a file's old contents."""

from __future__ import annotations

import ctypes
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import IntEnum
from typing import Callable, Iterator

from .volume import Volume

CHUNK = 4 << 20
HOLE = -1  # Extent offset meaning "this part of the file is all zeros".


class Health(IntEnum):
    GOOD = 0
    PARTIAL = 1
    LOST = 2


class Cancelled(Exception):
    """The user stopped the operation."""


@dataclass(slots=True)
class DeletedFile:
    name: str
    folder: str                      # "C:\\Users\\Ana\\Documents"
    size: int
    extents: list[tuple[int, int]] = field(default_factory=list)  # (byte offset, byte length)
    resident: bytes | None = None    # Tiny files live inside the NTFS record itself.
    valid_size: int = -1             # Bytes past this were never written and read as zeros.
    compression_unit: int = 0        # Bytes per NTFS compression unit; 0 = not compressed.
    modified: float | None = None    # Unix timestamps.
    created: float | None = None
    deleted: float | None = None
    health: Health = Health.GOOD
    reason: str = ""
    found_by_content: bool = False   # Deep-scan result: original name is unknown.

    @property
    def path(self) -> str:
        return f"{self.folder.rstrip(chr(92))}\\{self.name}"

    @property
    def ext(self) -> str:
        dot = self.name.rfind(".")
        return self.name[dot + 1:].lower() if dot > 0 else ""


@dataclass
class ScanResult:
    files: list[DeletedFile] = field(default_factory=list)
    filesystem: str = ""
    notes: list[str] = field(default_factory=list)
    deleted_folders: set[str] = field(default_factory=set)  # Paths of folders that are gone too.


class Progress:
    """Carries progress out of, and cancellation into, a long-running scan."""

    def __init__(self, report: Callable[[str, float, int], None] | None = None):
        self._report = report
        self._stop = threading.Event()
        self.found = 0

    def cancel(self) -> None:
        self._stop.set()

    @property
    def cancelled(self) -> bool:
        return self._stop.is_set()

    def step(self, text: str, fraction: float) -> None:
        """Report progress; ``fraction`` below 0 means "unknown"."""
        if self._stop.is_set():
            raise Cancelled
        if self._report:
            self._report(text, min(fraction, 1.0), self.found)


class ClusterMap:
    """Which clusters are in use right now. Bit set = in use."""

    def __init__(self, bits: bytes, count: int, cluster: int, base: int = 0):
        self.count = count
        self.cluster = cluster
        self.base = base  # Byte offset of cluster index 0 on the volume.
        need = (count + 7) // 8
        self.bits = bits[:need].ljust(need, b"\xff")

    def used_in(self, start: int, length: int) -> int:
        """How many of ``length`` clusters from ``start`` are in use."""
        end = min(start + length, self.count)
        outside = length - max(end - start, 0)  # Past the end counts as unusable.
        if start < 0 or end <= start:
            return length
        first, last = start >> 3, (end + 7) >> 3
        value = int.from_bytes(self.bits[first:last], "little") >> (start & 7)
        return (value & ((1 << (end - start)) - 1)).bit_count() + outside

    def is_used(self, index: int) -> bool:
        return not 0 <= index < self.count or bool(self.bits[index >> 3] >> (index & 7) & 1)

    def free_runs(self) -> Iterator[tuple[int, int]]:
        """Yield (byte offset, byte length) of each stretch of free space."""
        run_start, run_end = -1, -1
        for start, end in self._free_index_runs():
            if start == run_end:
                run_end = end
                continue
            if run_end > run_start:
                yield self._to_bytes(run_start, run_end)
            run_start, run_end = start, end
        if run_end > run_start:
            yield self._to_bytes(run_start, run_end)

    def _to_bytes(self, start: int, end: int) -> tuple[int, int]:
        return self.base + start * self.cluster, (end - start) * self.cluster

    def _free_index_runs(self) -> Iterator[tuple[int, int]]:
        for match in re.finditer(rb"\x00+|[^\x00\xff]", self.bits):
            at = match.start() * 8
            value = self.bits[match.start()]
            if value == 0:
                end = min(match.end() * 8, self.count)
                if end > at:
                    yield at, end
                continue
            bit = 0
            while bit < 8:
                if value >> bit & 1:
                    bit += 1
                    continue
                first = bit
                while bit < 8 and not value >> bit & 1:
                    bit += 1
                end = min(at + bit, self.count)
                if end > at + first:
                    yield at + first, end


def filetime(value: int) -> float | None:
    """Windows FILETIME to a Unix timestamp; None when it isn't a plausible date."""
    seconds = value / 10_000_000 - 11_644_473_600
    return seconds if 0 < seconds < 7_258_118_400 else None


def format_time(timestamp: float | None) -> str:
    if timestamp is None:
        return ""
    moment = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=timestamp)
    return moment.astimezone().strftime("%Y-%m-%d %H:%M")


def format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if value >= 100 else f"{value:.1f} {unit}"
    return ""


# --- Reading a deleted file's contents -------------------------------------------------

def read_file(volume: Volume, file: DeletedFile, limit: int | None = None) -> Iterator[bytes]:
    """Yield the file's old contents in chunks, up to ``limit`` bytes."""
    want = file.size if limit is None else min(file.size, limit)
    if want <= 0:
        return
    if file.resident is not None:
        yield file.resident[:want]
        return
    raw = _decompressed(volume, file) if file.compression_unit else _raw(volume, file, want)
    valid = file.size if file.valid_size < 0 else file.valid_size
    done = 0
    for chunk in raw:
        chunk = chunk[:want - done]
        if done + len(chunk) > valid:
            keep = max(valid - done, 0)
            chunk = chunk[:keep] + bytes(len(chunk) - keep)
        if chunk:
            yield chunk
            done += len(chunk)
        if done >= want:
            return


def _raw(volume: Volume, file: DeletedFile, want: int) -> Iterator[bytes]:
    done = 0
    for offset, length in file.extents:
        at = 0
        while at < length and done < want:
            size = min(CHUNK, length - at, want - done)
            if offset == HOLE:
                chunk = bytes(size)
            else:
                chunk = volume.read(offset + at, size)
                if not chunk:
                    return
            yield chunk
            at += len(chunk)
            done += len(chunk)


def _decompressed(volume: Volume, file: DeletedFile) -> Iterator[bytes]:
    """Undo NTFS (LZNT1) compression one compression unit at a time."""
    unit = file.compression_unit
    pending: list[tuple[int, int]] = []
    filled = 0
    for offset, length in file.extents:
        while length > 0:
            take = min(length, unit - filled)
            pending.append((offset, take))
            filled += take
            length -= take
            if offset != HOLE:
                offset += take
            if filled == unit:
                yield _read_unit(volume, pending, unit)
                pending, filled = [], 0
    if pending:
        yield _read_unit(volume, pending, unit)


def _read_unit(volume: Volume, pieces: list[tuple[int, int]], unit: int) -> bytes:
    stored = b"".join(volume.read(o, n) for o, n in pieces if o != HOLE)
    if not stored:
        return bytes(unit)
    if len(stored) >= unit:
        return stored  # This unit didn't shrink, so NTFS stored it as is.
    return lznt1(stored, unit)


def lznt1(data: bytes, unit: int) -> bytes:
    out = ctypes.create_string_buffer(unit)
    got = ctypes.c_ulong()
    status = ctypes.windll.ntdll.RtlDecompressBuffer(
        2, out, unit, data, len(data), ctypes.byref(got))
    return out.raw if status == 0 else bytes(unit)
