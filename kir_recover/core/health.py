"""Estimating whether a deleted file's contents are still on the drive."""

from __future__ import annotations

from .model import HOLE, ClusterMap, DeletedFile, Health, read_file
from .volume import Volume

_MP4_ATOMS = {b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"}

# What a file with this extension should start with. Only formats with a dependable
# header are listed: a mismatch here means the contents really were replaced.
_EXPECTED = {
    "jpg": {"jpg"}, "jpeg": {"jpg"}, "png": {"png"}, "gif": {"gif"}, "pdf": {"pdf"},
    "docx": {"zip", "ole"}, "xlsx": {"zip", "ole"}, "pptx": {"zip", "ole"},  # OLE = has a password
    "zip": {"zip"}, "7z": {"7z"}, "rar": {"rar"}, "psd": {"psd"}, "heic": {"mp4"},
    "mp4": {"mp4"}, "mov": {"mp4"}, "m4a": {"mp4"}, "m4v": {"mp4"},
    "exe": {"exe"}, "dll": {"exe"}, "msi": {"ole"},
    "mkv": {"mkv"}, "webm": {"mkv"}, "webp": {"riff"}, "avi": {"riff"}, "wav": {"riff"},
}
_LABEL = {"jpg": "JPG picture", "png": "PNG picture", "gif": "GIF picture", "pdf": "PDF",
          "zip": "ZIP or Office file", "ole": "older Office file", "mp4": "MP4 or MOV video",
          "riff": "WAV, AVI or WebP file", "7z": "7-Zip archive", "rar": "RAR archive",
          "psd": "Photoshop file", "mkv": "MKV video", "sqlite": "database", "asf": "WMV video",
          "ogg": "OGG audio", "mp3": "MP3 audio", "exe": "program"}


def expected_kinds(name: str) -> set[str] | None:
    """What :func:`sniff` should say for a file with this name, if that's dependable."""
    if name.startswith("~$"):
        return None  # Office's temporary owner files borrow the document's extension.
    return _EXPECTED.get(name.rpartition(".")[2].lower())


def sniff(head: bytes) -> str | None:
    """Name the kind of file that starts with ``head``."""
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "ole"
    if head[4:8] in _MP4_ATOMS:
        return "mp4"
    if head.startswith(b"RIFF"):
        return "riff"
    if head.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7z"
    if head.startswith(b"Rar!\x1a\x07"):
        return "rar"
    if head.startswith(b"8BPS"):
        return "psd"
    if head.startswith(b"\x1aE\xdf\xa3"):
        return "mkv"
    if head.startswith(b"SQLite format 3\0"):
        return "sqlite"
    if head.startswith(b"\x30\x26\xb2\x75\x8e\x66\xcf\x11"):
        return "asf"
    if head.startswith(b"OggS"):
        return "ogg"
    if head.startswith(b"ID3"):
        return "mp3"
    if head.startswith(b"MZ"):
        return "exe"
    return None


def check_space(file: DeletedFile, clusters: ClusterMap) -> None:
    """Grade the file by how much of its old space is used by other files now."""
    if file.resident is not None:
        file.health, file.reason = Health.GOOD, "The whole file is still stored in the drive's index."
        return
    stored = sum(length for _, length in file.extents)
    if not stored:
        file.health = Health.LOST
        file.reason = "Windows erased the record of where this file was stored. A deep scan may find it."
        return
    total = used = 0
    first_used = False
    for offset, length in file.extents:
        if offset == HOLE:
            continue
        index = (offset - clusters.base) // clusters.cluster
        count = (length + clusters.cluster - 1) // clusters.cluster
        if total == 0:
            first_used = clusters.is_used(index)
        total += count
        used += clusters.used_in(index, count)
    if used == 0 and stored >= file.size:
        file.health, file.reason = Health.GOOD, "No other file is using its space."
    elif used == 0:
        file.health = Health.PARTIAL
        file.reason = "Only part of the record of where this file was stored is left."
    elif used >= total:
        file.health, file.reason = Health.LOST, "Other files now use all of its space."
    else:
        share = max(1, round(100 * used / total))
        file.health = Health.LOST if first_used and share > 50 else Health.PARTIAL
        file.reason = f"Other files now use about {share}% of its space."


def check_contents(volume: Volume, file: DeletedFile) -> None:
    """Read a few samples and downgrade files whose contents are wiped or replaced."""
    if file.resident is not None or file.health == Health.LOST or not file.extents:
        return
    head = next(read_file(volume, file, 4096), b"")
    if not any(head) and _blank(volume, file):
        file.health = Health.LOST
        file.reason = "The drive has wiped its contents. SSDs do this shortly after a file is deleted."
        return
    expected = expected_kinds(file.name)
    if not expected:
        if file.health == Health.GOOD and ends_right(volume, file) is False:
            file.health = Health.PARTIAL
            file.reason = "Its contents may have been replaced. Check it after recovering."
        return
    kind = sniff(head)
    if kind in expected:
        return
    if kind:
        file.health = max(file.health, Health.PARTIAL)
        file.reason = f"The contents look like a different type of file ({_LABEL[kind]})."
    else:
        file.health = Health.LOST
        file.reason = "Its contents have been replaced by other data."


def ends_right(volume: Volume, file: DeletedFile) -> bool | None:
    """Whether zeros follow the file's last byte, as Windows always leaves them.

    Other data there means the space was reused. None when it can't be told.
    """
    tail = file.size % 512
    if (not tail or file.compression_unit or file.resident is not None
            or 0 <= file.valid_size < file.size):
        return None
    left = file.size - tail
    for offset, length in file.extents:
        if left < length:
            if offset == HOLE:
                return None
            return not any(volume.read(offset + left, 512)[tail:])
        left -= length
    return None


def _blank(volume: Volume, file: DeletedFile) -> bool:
    if file.compression_unit:
        return False  # Holes are normal in compressed files; let recovery decide.
    stored = [(o, n) for o, n in file.extents if o != HOLE]
    if not stored:
        return False
    samples = [stored[0][0], stored[len(stored) // 2][0] + stored[len(stored) // 2][1] // 2]
    samples.append(stored[-1][0] + max(stored[-1][1] - 4096, 0))
    return not any(any(volume.read(at, 4096)) for at in samples)
