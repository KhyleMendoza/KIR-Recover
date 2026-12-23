"""Finding deleted files on NTFS, the format of almost every internal Windows drive.

NTFS keeps one record per file in the Master File Table (MFT). Shift+Delete only
clears the record's "in use" flag, so name, folder, size and location all stay
readable until Windows reuses the record.
"""

from __future__ import annotations

import os
import re
import struct
from typing import Iterator

from .health import check_contents, check_space
from .model import (HOLE, ClusterMap, DeletedFile, Health, Progress, ScanResult, filetime,
                    read_file)
from .tree import is_system
from .volume import Volume, VolumeError

_STANDARD_INFO, _ATTRIBUTE_LIST, _FILE_NAME, _DATA = 0x10, 0x20, 0x30, 0x80
_ROOT, _BITMAP, _EXTEND = 5, 6, 11
_COMPRESSED, _ENCRYPTED = 0x00FF, 0x4000
_USN_DELETE = 0x00000200
_REF_MASK = (1 << 48) - 1
_JOURNAL_NAME = "$UsnJrnl".encode("utf-16-le")
UNKNOWN_FOLDER = "Unknown folder"


class _Stream:
    """One $DATA stream, possibly described across several MFT records."""

    __slots__ = ("size", "valid", "flags", "unit", "resident", "parts")

    def __init__(self) -> None:
        self.size = 0
        self.valid = 0
        self.flags = 0
        self.unit = 0
        self.resident: bytes | None = None
        self.parts: list[tuple[int, list[tuple[int, int]]]] = []  # (first VCN, runs)


class _Record:
    __slots__ = ("seq", "in_use", "is_dir", "base", "name", "parent", "times", "streams",
                 "attribute_list", "namespace")

    def __init__(self) -> None:
        self.name = ""
        self.namespace = 2
        self.parent = 0
        self.times: tuple[int, int] = (0, 0)
        self.streams: dict[str, _Stream] = {}
        self.attribute_list: bytes | None = None


class Ntfs:
    name = "NTFS"

    def __init__(self, volume: Volume, root: str):
        self.volume = volume
        self.root = root
        boot = volume.read(0, 512)
        if boot[3:11] != b"NTFS    ":
            raise VolumeError("This isn't an NTFS drive.")
        sector, per_cluster = struct.unpack_from("<HB", boot, 11)
        self.sector = sector
        self.cluster = sector * (per_cluster if per_cluster <= 128 else 1 << (256 - per_cluster))
        total_sectors, mft = struct.unpack_from("<QQ", boot, 40)
        size_code = struct.unpack_from("<b", boot, 64)[0]
        self.record_size = size_code * self.cluster if size_code > 0 else 1 << -size_code
        if not (sector and self.cluster and 256 <= self.record_size <= 65536):
            raise VolumeError("The drive's NTFS header is damaged. Try a deep scan.")
        self.cluster_count = total_sectors * sector // self.cluster
        self._mft = [(mft * self.cluster, self.record_size * 16)]
        self._mft_size = self.record_size * 16
        stream = self._load(0)
        data = stream.streams.get("") if stream else None
        if data is None or not data.parts:
            raise VolumeError("The drive's file index is damaged. Try a deep scan.")
        self._mft, self._mft_size = self._extents(data), data.size
        self._clusters: ClusterMap | None = None
        self._gone: set[str] = set()
        # Folders named in the change journal: (record, sequence) to (name, parent).
        self._past_folders: dict[tuple[int, int], tuple[str, int]] = {}

    # --- MFT records ---------------------------------------------------------------

    def _read_mft(self, offset: int, length: int) -> bytes:
        parts, at = [], 0
        for start, size in self._mft:
            if length <= 0:
                break
            if offset < at + size:
                skip = offset - at
                take = min(size - skip, length)
                parts.append(self.volume.read(start + skip, take) if start != HOLE else bytes(take))
                offset += take
                length -= take
            at += size
        return b"".join(parts)

    def _parse(self, raw: bytes) -> _Record | None:
        """Decode one MFT record, or None when it is blank or damaged."""
        if raw[:4] != b"FILE" or len(raw) < self.record_size:
            return None
        rec = bytearray(raw)
        fix_at, fix_count = struct.unpack_from("<HH", rec, 4)
        if fix_count < 2 or fix_at + fix_count * 2 > len(rec):
            return None
        mark = rec[fix_at:fix_at + 2]
        for i in range(1, fix_count):
            end = i * 512
            if end > len(rec):
                break
            if rec[end - 2:end] != mark:
                return None  # Half-written record.
            rec[end - 2:end] = rec[fix_at + i * 2:fix_at + i * 2 + 2]
        out = _Record()
        out.seq, _, at, flags, used = struct.unpack_from("<HHHHI", rec, 16)
        out.in_use, out.is_dir = bool(flags & 1), bool(flags & 2)
        out.base = struct.unpack_from("<Q", rec, 32)[0]
        end = min(used, len(rec))
        try:
            while at + 8 <= end:
                kind, length = struct.unpack_from("<II", rec, at)
                if kind == 0xFFFFFFFF or length < 16 or at + length > len(rec):
                    break
                self._attribute(out, kind, rec[at:at + length])
                at += length
        except (struct.error, IndexError):
            pass  # Keep whatever was readable before the damage.
        return out

    def _attribute(self, out: _Record, kind: int, attr: bytearray) -> None:
        nonresident, name_len, name_at, flags = struct.unpack_from("<BBHH", attr, 8)
        content = b""
        if not nonresident:
            size, at = struct.unpack_from("<IH", attr, 16)
            content = bytes(attr[at:at + size])
        if kind == _STANDARD_INFO and len(content) >= 16:
            out.times = struct.unpack_from("<QQ", content, 0)
        elif kind == _FILE_NAME and len(content) >= 66:
            chars, space = content[64], content[65]
            # Prefer the long name; space 2 is the old "PROGRA~1" style.
            if not out.name or (out.namespace == 2 and space != 2):
                out.name = content[66:66 + chars * 2].decode("utf-16-le", "replace")
                out.namespace = space
                out.parent = struct.unpack_from("<Q", content, 0)[0]
        elif kind == _ATTRIBUTE_LIST:
            if nonresident:
                stream = self._nonresident(_Stream(), attr)
                fake = DeletedFile("", "", stream.size, self._extents(stream))
                content = b"".join(read_file(self.volume, fake, 1 << 20))
            out.attribute_list = content
        elif kind == _DATA:
            name = attr[name_at:name_at + name_len * 2].decode("utf-16-le", "replace")
            stream = out.streams.setdefault(name, _Stream())
            if nonresident:
                stream.flags |= flags
                self._nonresident(stream, attr)
            else:
                stream.flags |= flags
                stream.resident, stream.size = content, len(content)

    @staticmethod
    def _nonresident(stream: _Stream, attr: bytearray) -> _Stream:
        first, _, runs_at, unit = struct.unpack_from("<QQHH", attr, 16)
        if first == 0:  # Only the first piece carries the sizes.
            stream.size, stream.valid = struct.unpack_from("<QQ", attr, 48)
            stream.unit = unit
        runs, lcn, at = [], 0, runs_at
        while at < len(attr) and attr[at]:
            len_bytes, off_bytes = attr[at] & 15, attr[at] >> 4
            at += 1
            if not 0 < len_bytes <= 8 or off_bytes > 8 or at + len_bytes + off_bytes > len(attr):
                break
            count = int.from_bytes(attr[at:at + len_bytes], "little")
            at += len_bytes
            if off_bytes:
                lcn += int.from_bytes(attr[at:at + off_bytes], "little", signed=True)
                at += off_bytes
                if lcn < 0:
                    break
                runs.append((lcn, count))
            else:
                runs.append((HOLE, count))
        stream.parts.append((first, runs))
        return stream

    def _extents(self, stream: _Stream) -> list[tuple[int, int]]:
        """Turn cluster runs into byte extents, stopping at the first missing piece."""
        out: list[tuple[int, int]] = []
        vcn = 0
        for first, runs in sorted(stream.parts, key=lambda p: p[0]):
            if first != vcn:
                break
            for lcn, count in runs:
                vcn += count
                out.append((HOLE if lcn == HOLE else lcn * self.cluster, count * self.cluster))
        return out

    def _load(self, number: int) -> _Record | None:
        """Load a live record together with any records it spills into."""
        rec = self._parse(self._read_mft(number * self.record_size, self.record_size))
        if rec is None or not rec.attribute_list:
            return rec
        at, seen, data = 0, {number}, rec.attribute_list
        while at + 24 <= len(data):
            kind, length = struct.unpack_from("<IH", data, at)
            ref = struct.unpack_from("<Q", data, at + 16)[0] & _REF_MASK
            if length < 24:
                break
            if kind == _DATA and ref not in seen:
                seen.add(ref)
                extra = self._parse(self._read_mft(ref * self.record_size, self.record_size))
                if extra:
                    self._merge(rec, extra)
                    if number == 0:  # Later pieces of the MFT may sit in earlier ones.
                        self._mft = self._extents(rec.streams[""])
            at += length
        return rec

    @staticmethod
    def _merge(rec: _Record, extra: _Record) -> None:
        for name, stream in extra.streams.items():
            mine = rec.streams.setdefault(name, _Stream())
            mine.parts += stream.parts
            mine.flags |= stream.flags
            if stream.size:
                mine.size, mine.valid, mine.unit = stream.size, stream.valid, stream.unit
            if stream.resident is not None:
                mine.resident = stream.resident

    def clusters(self) -> ClusterMap:
        if self._clusters is None:
            rec = self._load(_BITMAP)
            stream = rec.streams.get("") if rec else None
            if stream is None:
                raise VolumeError("The drive's free-space map is damaged.")
            fake = DeletedFile("", "", stream.size, self._extents(stream), stream.resident)
            bits = b"".join(read_file(self.volume, fake))
            self._clusters = ClusterMap(bits, self.cluster_count, self.cluster)
        return self._clusters

    # --- Scanning ------------------------------------------------------------------

    def scan(self, progress: Progress, sample_contents: bool) -> ScanResult:
        folders: dict[int, tuple[str, int, int, bool]] = {}
        deleted: list[tuple[int, _Record]] = []
        extensions: dict[int, list[_Record]] = {}
        journal_records: list[int] = []
        size = self.record_size
        total = max(self._mft_size // size, 1)
        batch = max((4 << 20) // size, 1)
        for first in range(0, total, batch):
            progress.step("Reading the drive's file index", 0.6 * first / total)
            block = self._read_mft(first * size, batch * size)
            if _JOURNAL_NAME in block:
                for hit in re.finditer(re.escape(_JOURNAL_NAME), block):
                    journal_records.append(first + hit.start() // size)
            for at in range(0, len(block) - size + 1, size):
                if block[at:at + 4] != b"FILE":
                    continue
                flags = block[at + 22]
                if flags & 3 == 1:
                    continue  # A live file: nothing to recover.
                rec = self._parse(block[at:at + size])
                if rec is None:
                    continue
                number = first + at // size
                if rec.is_dir:
                    if rec.name:
                        folders[number] = (rec.name, rec.parent, rec.seq, rec.in_use)
                elif rec.base:
                    extensions.setdefault(rec.base & _REF_MASK, []).append(rec)
                elif rec.name and number >= 24:
                    deleted.append((number, rec))
                    progress.found += 1

        progress.step("Checking when files were deleted", 0.62)
        journal = self._journal(journal_records, progress)
        clusters = self.clusters()

        result = ScanResult(filesystem="NTFS")
        paths: dict[int, str] = {}
        self._gone = result.deleted_folders
        for i, (number, rec) in enumerate(deleted):
            if i % 5000 == 0:
                progress.step("Rebuilding folders", 0.7 + 0.1 * i / len(deleted))
            for extra in extensions.get(number, ()):
                if (extra.base >> 48) in (rec.seq, rec.seq - 1):
                    self._merge(rec, extra)
            event = journal.pop((number, (rec.seq - 1) & 0xFFFF), None)
            file = self._to_file(rec, event, folders, paths, clusters)
            if file:
                result.files.append(file)
        self._restore_recycled_names(result.files)
        result.files += self._names_only(journal, result.files, folders, paths)
        progress.found = len(result.files)

        if sample_contents:
            for i, file in enumerate(result.files):
                if i % 200 == 0:
                    progress.step("Checking which files are still intact",
                                  0.8 + 0.2 * i / len(result.files))
                if file.health != Health.LOST:
                    check_contents(self.volume, file)
        return result

    def _to_file(self, rec: _Record, event, folders, paths, clusters) -> DeletedFile | None:
        stream = rec.streams.get("")
        if stream is None:
            if not rec.attribute_list:
                return None
            stream = _Stream()  # The part that held the location has been reused.
        elif stream.size == 0:
            return None  # An empty file: there is nothing to bring back.
        name, parent = rec.name, rec.parent
        if event and folders.get(parent & _REF_MASK, ("",))[0] == "$Deleted":
            name, parent = event[1], event[2]  # Windows renames files it deletes while open.
        file = DeletedFile(name, self._folder(parent, folders, paths), stream.size)
        file.created, file.modified = filetime(rec.times[0]), filetime(rec.times[1])
        file.deleted = event[0] if event else None
        if stream.resident is not None:
            file.resident = stream.resident
        else:
            file.extents = self._extents(stream)
            file.valid_size = stream.valid
            if stream.flags & _COMPRESSED and stream.unit:
                file.compression_unit = self.cluster << stream.unit
        check_space(file, clusters)
        if stream.flags & _ENCRYPTED:
            file.health = Health.LOST
            file.reason = "This file was encrypted by Windows and can't be read without its key."
        elif "WofCompressedData" in rec.streams:
            file.health = Health.LOST
            file.reason = "This is a compressed Windows system file, which isn't supported."
        return file

    def _names_only(self, journal: dict, files: list[DeletedFile], folders, paths
                    ) -> list[DeletedFile]:
        """Files the journal saw deleted, but whose record Windows has already reused.

        On a busy drive that takes only seconds. Their location is gone, so these can't be
        recovered by name, but saying so beats leaving people to wonder.
        """
        known = {f.path.lower() for f in files if f.deleted}
        out: dict[str, DeletedFile] = {}
        for ref, (when, name, parent) in journal.items():
            if ref in self._past_folders or name.startswith("$"):
                continue
            file = DeletedFile(name, self._folder(parent, folders, paths), 0, deleted=when)
            key = file.path.lower()
            if key in known or UNKNOWN_FOLDER in file.folder or is_system(file):
                continue
            # Many apps save by deleting the old copy, so the file may well still exist.
            if self.volume.is_device and os.path.exists(file.path):
                continue
            file.health = Health.LOST
            file.reason = ("Windows has already reused the record of where this file was stored. A deep "
                           "scan may still find its contents, but without the name.")
            if key not in out or (when or 0) > (out[key].deleted or 0):
                out[key] = file
        return list(out.values())

    def _folder(self, ref: int, folders, paths: dict[int, str]) -> str:
        chain: list[tuple[int, str, bool]] = []
        base = self.root
        seen = set()
        while True:
            number, seq = ref & _REF_MASK, ref >> 48
            if number == _ROOT:
                break
            if ref in paths:
                base = paths[ref]
                break
            entry = folders.get(number)
            # A deleted folder's sequence number is one higher than its files remember.
            if entry is not None and entry[2] != (seq if entry[3] else (seq + 1) & 0xFFFF):
                entry = None
            if entry is None and (number, seq) in self._past_folders:
                # Windows soon reuses a deleted folder's record, but the journal remembers it.
                name, parent = self._past_folders[number, seq]
                entry = (name, parent, seq, False)
            if entry is None or ref in seen:
                base = f"{self.root}\\{UNKNOWN_FOLDER}"
                break
            seen.add(ref)
            chain.append((ref, entry[0], entry[3]))
            ref = entry[1]
        for ref, name, exists in reversed(chain):
            base = f"{base}\\{name}"
            if not exists:
                self._gone.add(base)
            paths[ref] = base
        return base

    def _journal(self, records: list[int], progress: Progress) -> dict:
        """Map (record, sequence) to (time, name, parent) from the change journal."""
        events: dict[tuple[int, int], tuple[float | None, str, int]] = {}
        for number in dict.fromkeys(records):
            rec = self._load(number)
            if (rec is None or not rec.in_use or rec.name != "$UsnJrnl"
                    or rec.parent & _REF_MASK != _EXTEND or "$J" not in rec.streams):
                continue
            for block in self._stored_blocks(self._extents(rec.streams["$J"])):
                progress.step("Checking when files were deleted", 0.65)
                self._journal_block(block, events)
            break
        return events

    def _stored_blocks(self, extents: list[tuple[int, int]]) -> Iterator[bytes]:
        for offset, length in extents:
            if offset == HOLE:
                continue
            for at in range(0, length, 1 << 20):
                yield self.volume.read(offset + at, min(1 << 20, length - at))

    def _journal_block(self, block: bytes, events: dict) -> None:
        at, end = 0, len(block)
        while at + 60 <= end:
            length, major = struct.unpack_from("<IH", block, at)
            if length < 60 or length & 7 or at + length > end or major != 2:
                at = (at | 4095) + 1  # Records never cross a 4 KB page; go to the next one.
                continue
            reason = struct.unpack_from("<I", block, at + 40)[0]
            is_folder = block[at + 52] & 0x10
            if is_folder or reason & _USN_DELETE:
                ref, parent, _, when = struct.unpack_from("<QQQQ", block, at + 8)
                name_len, name_at = struct.unpack_from("<HH", block, at + 56)
                name = block[at + name_at:at + name_at + name_len].decode("utf-16-le", "replace")
                key = ref & _REF_MASK, ref >> 48
                if is_folder:
                    self._past_folders[key] = (name, parent)
                if reason & _USN_DELETE:
                    events[key] = (filetime(when), name, parent)
            at += length

    def _restore_recycled_names(self, files: list[DeletedFile]) -> None:
        r"""Give files emptied from the Recycle Bin their original names back.

        The bin stores ``photo.jpg`` as ``$RABC123.jpg`` next to ``$IABC123.jpg``,
        a small note holding the original path and deletion time.
        """
        bin_root = f"{self.root}\\$Recycle.Bin\\".lower()
        originals: dict[str, tuple[str, float | None]] = {}
        notes = set()
        for i, file in enumerate(files):
            if not file.name.startswith("$I") or not file.path.lower().startswith(bin_root):
                continue
            data = b"".join(read_file(self.volume, file, 4096))
            if len(data) < 28 or data[:8] not in (b"\1" + bytes(7), b"\2" + bytes(7)):
                continue
            text = data[28:] if data[0] == 2 else data[24:]
            original = text.decode("utf-16-le", "ignore").split("\0")[0]
            if "\\" in original:
                when = filetime(struct.unpack_from("<Q", data, 16)[0])
                originals[f"{file.folder}\\$R{file.name[2:]}".lower()] = (original, when)
                notes.add(i)
        if not originals:
            return
        for file in files:
            if not file.path.lower().startswith(bin_root):
                continue
            parts = file.path.split("\\")
            found = originals.get("\\".join(parts[:4]).lower())
            if found:
                original, when = found
                full = "\\".join([self.root + original[2:], *parts[4:]])
                file.folder, _, file.name = full.rpartition("\\")
                file.deleted = file.deleted or when
        for path in [p for p in self._gone if p.lower().startswith(bin_root)]:
            parts = path.split("\\")
            found = originals.get("\\".join(parts[:4]).lower())
            if found:
                self._gone.add("\\".join([self.root + found[0][2:], *parts[4:]]))
        files[:] = [f for i, f in enumerate(files) if i not in notes]
