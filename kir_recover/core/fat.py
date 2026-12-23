"""Finding deleted files on FAT12/16/32 and exFAT (USB sticks and memory cards).

These formats only mark the folder entry as deleted, so names and sizes survive.
FAT also erases the list of clusters a file used, so files are assumed to have been
stored in one piece, stepping over space that belongs to files that still exist.
"""

from __future__ import annotations

import re
import struct
from array import array
from datetime import datetime, timedelta, timezone

from .health import check_contents, check_space, ends_right, expected_kinds, sniff
from .model import ClusterMap, DeletedFile, Health, Progress, ScanResult
from .volume import Volume, VolumeError

_TEXT = {"txt", "csv", "log", "md", "html", "htm", "xml", "json", "js", "css", "py", "ini",
         "bat", "cmd", "ps1", "cfg", "conf", "php", "java", "c", "cpp", "h", "sql", "srt"}
_MAX_FOLDER = 8 << 20
_BAD_NAME = re.compile(r'[\x00-\x1f"*/:<>?\\|]')


def _dos_time(date: int, time: int, utc_offset: int | None = None) -> float | None:
    try:
        moment = datetime(1980 + (date >> 9), date >> 5 & 15, date & 31,
                          time >> 11, time >> 5 & 63, min((time & 31) * 2, 59))
        if utc_offset is not None:
            moment = moment.replace(tzinfo=timezone(timedelta(minutes=15 * utc_offset)))
        return moment.timestamp()
    except (ValueError, OSError, OverflowError):
        return None


class _FatBase:
    """What FAT and exFAT share: cluster maths and walking the folder tree."""

    volume: Volume
    root: str
    cluster: int
    count: int       # Number of data clusters; they are numbered from 2.
    data_start: int
    fat: array
    end_mark: int
    _clusters: ClusterMap

    def clusters(self) -> ClusterMap:
        return self._clusters

    def _valid(self, cluster: int) -> bool:
        return 2 <= cluster < self.count + 2

    def _offset(self, cluster: int) -> int:
        return self.data_start + (cluster - 2) * self.cluster

    def _used(self, cluster: int) -> bool:
        return self._clusters.is_used(cluster - 2)

    def _chain(self, first: int, limit: int) -> list[int]:
        """Follow the FAT for at most ``limit`` clusters."""
        out, seen, at = [], set(), first
        while self._valid(at) and at not in seen and len(out) < limit:
            out.append(at)
            seen.add(at)
            at = self.fat[at] if at < len(self.fat) else 0
        return out

    def _extents(self, clusters) -> list[tuple[int, int]]:
        out: list[tuple[int, int]] = []
        start = previous = None
        for c in clusters:
            if previous is not None and c == previous + 1:
                previous = c
                continue
            if start is not None:
                out.append((self._offset(start), (previous - start + 1) * self.cluster))
            start = previous = c
        if start is not None:
            out.append((self._offset(start), (previous - start + 1) * self.cluster))
        return out

    def _guess(self, first: int, size: int) -> list[tuple[int, int]]:
        """Assume one piece, skipping clusters that belong to existing files."""
        need = -(-size // self.cluster)
        if self._used(first):
            last = min(first + need, self.count + 2)
            return self._extents(range(first, last))
        got, at = [], first
        while len(got) < need and self._valid(at):
            if not self._used(at):
                got.append(at)
            at += 1
        return self._extents(got)

    def _read_live_folder(self, first: int) -> bytes:
        chain = self._chain(first, _MAX_FOLDER // self.cluster + 1)
        return b"".join(self.volume.read(o, n) for o, n in self._extents(chain))

    def _read_deleted_folder(self, first: int, is_folder) -> bytes:
        """Read clusters after ``first`` for as long as they still look like a folder."""
        parts = []
        for c in range(first, min(first + _MAX_FOLDER // self.cluster + 1, self.count + 2)):
            if self._used(c):
                break
            data = self.volume.read(self._offset(c), self.cluster)
            if not is_folder(data, c == first):
                break
            parts.append(data)
            if not data[-32]:  # Entry type 0 marks the end of a folder.
                break
        return b"".join(parts)

    def scan(self, progress: Progress, sample_contents: bool = True) -> ScanResult:
        result = ScanResult(filesystem=self.name)
        todo = [(self.root, self._root_data(), False, self._root_cluster())]
        seen = {self._root_cluster()}
        walked = 0
        while todo:
            path, data, dead, cluster = todo.pop()
            walked += 1
            if walked % 20 == 1:
                progress.step(f"Looking through folders ({walked:,} so far)", -1)
            for entry in self._entries(data, dead, cluster):
                name, is_dir, first, deleted, file = entry
                if is_dir:
                    if first in seen or not self._valid(first):
                        continue
                    if deleted:
                        inner = self._read_deleted_folder(first, self._looks_like_folder)
                    else:
                        inner = self._read_live_folder(first)
                    if inner:
                        seen.add(first)
                        if deleted:
                            result.deleted_folders.add(f"{path}\\{name}")
                        todo.append((f"{path}\\{name}", inner, deleted, first))
                elif deleted and file:
                    file.folder = path
                    result.files.append(file)
                    progress.found += 1
        for i, file in enumerate(result.files):
            if i % 50 == 0:
                progress.step("Checking which files are still intact", i / len(result.files))
            guessed = file.reason
            check_space(file, self._clusters)
            check_contents(self.volume, file)
            if not file.extents:
                file.reason = guessed or file.reason
            elif guessed and file.health == Health.GOOD:
                file.health, file.reason = Health.PARTIAL, guessed
        return result


class Fat(_FatBase):
    def __init__(self, volume: Volume, root: str):
        self.volume, self.root = volume, root
        boot = volume.read(0, 512)
        sector, per_cluster, reserved, copies, root_entries, total16 = struct.unpack_from(
            "<HBHBHH", boot, 11)
        fat16 = struct.unpack_from("<H", boot, 22)[0]
        total32, fat32 = struct.unpack_from("<II", boot, 32)
        if (boot[510:] != b"\x55\xaa" or sector not in (512, 1024, 2048, 4096)
                or per_cluster not in (1, 2, 4, 8, 16, 32, 64, 128)
                or not reserved or copies not in (1, 2) or not (fat16 or fat32)):
            raise VolumeError("This isn't a FAT drive.")
        fat_sectors = fat16 or fat32
        self.cluster = sector * per_cluster
        self._root_at = (reserved + copies * fat_sectors) * sector
        self._root_size = root_entries * 32
        root_sectors = -(-self._root_size // sector)
        self.data_start = self._root_at + root_sectors * sector
        self.count = ((total16 or total32) - self.data_start // sector) // per_cluster
        self.is32 = not fat16
        self._first_root = struct.unpack_from("<I", boot, 44)[0] if self.is32 else 0
        bits = 32 if self.is32 else 12 if self.count < 4085 else 16
        self.name = f"FAT{bits}"
        raw = volume.read(reserved * sector, fat_sectors * sector)
        self.fat = self._decode(raw, bits)
        used = bytes(1 if x else 0 for x in self.fat[2:self.count + 2])
        self._clusters = ClusterMap(_pack(used), self.count, self.cluster, self.data_start)

    def _decode(self, raw: bytes, bits: int) -> array:
        entries = self.count + 2
        if bits == 12:
            out = array("I")
            for i in range(min(entries, len(raw) * 2 // 3 - 1)):
                pair = raw[i * 3 // 2] | raw[i * 3 // 2 + 1] << 8
                out.append(pair >> 4 if i & 1 else pair & 0xFFF)
            return out
        width = bits // 8
        raw = raw[:min(entries * width, len(raw) - len(raw) % width)]
        if bits == 16:
            return array("H", raw)
        return array("I", (x & 0x0FFFFFFF for x in array("I", raw)))

    def _root_cluster(self) -> int:
        return self._first_root

    def _root_data(self) -> bytes:
        if self.is32:
            return self._read_live_folder(self._first_root)
        return self.volume.read(self._root_at, self._root_size)

    @staticmethod
    def _looks_like_folder(data: bytes, is_first: bool) -> bool:
        if is_first:
            return data[:11] == b".          " and data[32:43] == b"..         "
        # Later clusters have no marker, so check that the first entries are sane.
        return all(_plausible(data[i:i + 32]) or not data[i] for i in range(0, 128, 32))

    def _entries(self, data: bytes, dead: bool, parent: int):
        long_parts: list[bytes] = []
        checksum = -1
        for at in range(0, len(data) - 31, 32):
            e = data[at:at + 32]
            if e[0] == 0:
                break
            if e[11] == 0x0F:
                if long_parts and e[13] != checksum:
                    long_parts = []
                checksum = e[13]
                long_parts.append(e[1:11] + e[14:26] + e[28:32])
                continue
            parts, long_parts = long_parts, []
            if e[11] & 0x08 or e[0] == 0x2E or not _plausible(e):
                continue
            deleted = e[0] == 0xE5 or dead
            is_dir = bool(e[11] & 0x10)
            high, low = struct.unpack_from("<H", e, 20)[0], struct.unpack_from("<H", e, 26)[0]
            size = struct.unpack_from("<I", e, 28)[0]
            name = _long_name(parts) or _short_name(e)
            first = low | (high << 16 if self.is32 else 0)
            doubt = ""
            if deleted and self.is32 and not high and self.count > 65536 and (size or is_dir):
                if is_dir:
                    first = self._find_folder(low, parent)
                else:
                    first, doubt = self._find_file(low, name, size, parent)
            if is_dir:
                yield name, True, first, deleted, None
            elif deleted and size and size <= self.count * self.cluster:
                extents = self._guess(first, size) if self._valid(first) else []
                file = DeletedFile(name, "", size, extents, reason=doubt)
                file.modified = _dos_time(*struct.unpack_from("<H", e, 24),
                                          *struct.unpack_from("<H", e, 22))
                file.created = _dos_time(*struct.unpack_from("<H", e, 16),
                                         *struct.unpack_from("<H", e, 14))
                yield name, False, first, True, file

    # Windows erases the top half of a deleted item's position on FAT32, which leaves one
    # candidate per 65,536 clusters. The contents show which candidate is the real one.

    def _candidates(self, low: int, parent: int) -> list[int]:
        options = [high << 16 | low for high in range((self.count + 1 >> 16) + 1)]
        options = [c for c in options if self._valid(c) and not self._used(c)]
        return sorted(options, key=lambda c: abs((c >> 16) - (parent >> 16)))

    def _find_folder(self, low: int, parent: int) -> int:
        for c in self._candidates(low, parent):
            if _self_cluster(self.volume.read(self._offset(c), 64)) == c:
                return c
        return 0

    def _find_file(self, low: int, name: str, size: int, parent: int) -> tuple[int, str]:
        """Return the best position, 0 if none fits, and a warning when it isn't certain."""
        expected = expected_kinds(name)
        is_text = name.rpartition(".")[2].lower() in _TEXT
        fits: list[int] = []
        certain: list[int] = []
        for c in self._candidates(low, parent):
            head = self.volume.read(self._offset(c), 4096)[:size]
            if not any(head) or (expected and sniff(head) not in expected) or (
                    is_text and not _is_text(head)):
                continue
            ending = ends_right(self.volume, DeletedFile(name, "", size, self._guess(c, size)))
            if ending is False and size <= self.cluster:
                continue  # It can't be in pieces, so this really is something else.
            fits.append(c)
            if ending:
                certain.append(c)
        best = certain or fits
        if not best:
            return 0, "Its contents have been replaced by other data."
        if len(best) == 1 and (certain or expected):
            return best[0], ""
        return best[0], ("Its exact position was erased, so this is a best guess. "
                         "Check it after recovering.")


def _self_cluster(head: bytes) -> int:
    """The cluster number a FAT folder records for itself in its "." entry."""
    if head[:11] != b".          ":
        return -1
    return struct.unpack_from("<H", head, 20)[0] << 16 | struct.unpack_from("<H", head, 26)[0]


def _is_text(head: bytes) -> bool:
    body = head.rstrip(b"\0")
    return bool(body) and not re.search(rb"[\x00-\x08\x0e-\x1f]", body)


def _plausible(e: bytes) -> bool:
    if e[11] == 0x0F:
        return True
    return not e[11] & 0xC0 and all(b >= 0x20 for b in e[1:11])


def _long_name(parts: list[bytes]) -> str:
    if not parts:
        return ""
    text = b"".join(reversed(parts)).decode("utf-16-le", "replace").split("\0")[0]
    return text.rstrip("\uffff") if text and not _BAD_NAME.search(text) else ""


def _short_name(e: bytes) -> str:
    first = b"_" if e[0] == 0xE5 else b"\xe5" if e[0] == 5 else e[:1]
    base = (first + e[1:8]).decode("cp437").rstrip()
    ext = e[8:11].decode("cp437").rstrip()
    base = base.lower() if e[12] & 0x08 else base
    ext = ext.lower() if e[12] & 0x10 else ext
    return f"{base}.{ext}" if ext else base


def _pack(used: bytes) -> bytes:
    """Pack a 0/1 byte per cluster into bits, lowest bit first."""
    if not used:
        return b""
    text = used[::-1].translate(bytes([48, 49]) + bytes(254)).decode()
    return int(text, 2).to_bytes((len(used) + 7) // 8, "little")


class ExFat(_FatBase):
    name = "exFAT"

    def __init__(self, volume: Volume, root: str):
        self.volume, self.root = volume, root
        boot = volume.read(0, 512)
        if boot[3:11] != b"EXFAT   ":
            raise VolumeError("This isn't an exFAT drive.")
        fat_at, fat_len, heap, self.count, self._first_root = struct.unpack_from("<5I", boot, 80)
        if not 9 <= boot[108] <= 12 or boot[109] > 25 - boot[108]:
            raise VolumeError("The drive's exFAT header is damaged. Try a deep scan.")
        sector = 1 << boot[108]
        self.cluster = sector << boot[109]
        self.data_start = heap * sector
        raw = volume.read(fat_at * sector, min(fat_len * sector, (self.count + 2) * 4))
        self.fat = array("I", raw[:len(raw) - len(raw) % 4])
        self._clusters = ClusterMap(self._load_bitmap(), self.count, self.cluster, self.data_start)

    def _root_cluster(self) -> int:
        return self._first_root

    def _root_data(self) -> bytes:
        return self._read_live_folder(self._first_root)

    def _load_bitmap(self) -> bytes:
        data = self._root_data()
        for at in range(0, len(data), 32):
            if data[at] == 0x81 and not data[at + 1] & 1:
                first, size = struct.unpack_from("<IQ", data, at + 20)
                chain = self._chain(first, -(-size // self.cluster))
                return b"".join(self.volume.read(o, n) for o, n in self._extents(chain))[:size]
        raise VolumeError("The drive's free-space map is damaged.")

    @staticmethod
    def _looks_like_folder(data: bytes, is_first: bool) -> bool:
        if is_first:
            return data[0] & 0x7F == 0x05 and data[32] & 0x7F == 0x40
        return all(data[i] & 0x7F in (0, 0x05, 0x40, 0x41) for i in range(0, 128, 32))

    def _entries(self, data: bytes, dead: bool, parent: int):
        at, end = 0, len(data)
        while at + 96 <= end and data[at]:
            e = data[at:at + 32]
            extra = e[1]
            if e[0] & 0x7F != 0x05 or not 2 <= extra <= 18 or at + 32 * (extra + 1) > end:
                at += 32
                continue
            stream = data[at + 32:at + 64]
            if stream[0] & 0x7F != 0x40:
                at += 32
                continue
            names = b""
            for i in range(2, extra + 1):
                part = data[at + i * 32:at + i * 32 + 32]
                if part[0] & 0x7F == 0x41:
                    names += part[2:32]
            name = names[:stream[3] * 2].decode("utf-16-le", "replace")
            at += 32 * (extra + 1)
            if not name or _BAD_NAME.search(name):
                continue
            deleted = not e[0] & 0x80 or dead
            is_dir = bool(e[4] & 0x10)
            valid = struct.unpack_from("<Q", stream, 8)[0]
            first, size = struct.unpack_from("<IQ", stream, 20)
            if is_dir or not deleted:
                yield name, is_dir, first, deleted, None
            elif size and self._valid(first) and size <= self.count * self.cluster:
                file = DeletedFile(name, "", size, self._locate(first, size, stream[1]))
                file.valid_size = min(valid, size)
                created, modified = struct.unpack_from("<II", e, 8)
                file.created = _dos_time(created >> 16, created & 0xFFFF, _utc(e[22]))
                file.modified = _dos_time(modified >> 16, modified & 0xFFFF, _utc(e[23]))
                yield name, False, first, True, file

    def _locate(self, first: int, size: int, flags: int) -> list[tuple[int, int]]:
        need = -(-size // self.cluster)
        if flags & 2:  # Stored in one piece, by definition.
            return self._extents(range(first, min(first + need, self.count + 2)))
        chain = self._chain(first, need)
        if len(chain) == need:
            return self._extents(chain)  # exFAT often leaves the old chain in place.
        return self._guess(first, size)


def _utc(value: int) -> int | None:
    if not value & 0x80:
        return None
    value &= 0x7F
    return value - 128 if value & 0x40 else value
