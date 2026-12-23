"""Read-only access to raw volumes and disk images, plus drive discovery.

Nothing in this module can write to a drive: volumes are only ever opened for
reading, which matters because any write could destroy the files being recovered.
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
import threading
from ctypes import wintypes
from dataclasses import dataclass
from typing import NoReturn

ALIGN = 4096  # Safe for both 512-byte and 4K-native sectors.

DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3

_IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C
_IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400
_IOCTL_VOLUME_GET_DISK_EXTENTS = 0x00560000
_SEEK_PENALTY_PROPERTY = 7
_GENERIC_READ = 0x80000000
_OPEN_EXISTING = 3
_INVALID_HANDLE = wintypes.HANDLE(-1).value
_MAX_READ = 8 << 20

# Windows error codes. Only true media errors may be skipped over: treating anything
# else as a bad sector would make healthy files look wiped.
_BAD_SECTOR = {23, 25, 27, 30, 1117}
_NOT_SUPPORTED = 50
_DENIED = {5, _NOT_SUPPORTED}
_GONE = {2, 3, 21, 55, 433, 1110, 1112, 1167}


class VolumeError(Exception):
    """A drive or image could not be opened or understood."""


class NeedsAdmin(VolumeError):
    """Windows refused raw access because the app is not elevated."""


def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.DeviceIoControl.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    k.ReadFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    k.SetFilePointerEx.argtypes = [
        wintypes.HANDLE, ctypes.c_longlong, ctypes.c_void_p, wintypes.DWORD,
    ]
    return k


def _ioctl(device: str, access: int, code: int, in_data: bytes, out_size: int) -> bytes | None:
    k = _kernel32()
    handle = k.CreateFileW(device, access, 0x7, None, _OPEN_EXISTING, 0, None)
    if handle in (None, _INVALID_HANDLE):
        return None
    try:
        out = ctypes.create_string_buffer(out_size)
        got = wintypes.DWORD()
        ok = k.DeviceIoControl(handle, code, in_data or None, len(in_data), out, out_size,
                               ctypes.byref(got), None)
        return out.raw[:got.value] if ok else None
    finally:
        k.CloseHandle(handle)


class Volume:
    """Random-access, thread-safe, read-only view of a volume or image file."""

    def __init__(self, path: str, label: str = ""):
        self.path = path
        self.label = label or path
        self.is_device = path.startswith("\\\\.\\")
        self._lock = threading.Lock()
        self._k = _kernel32()
        self._base = 0  # Where this volume starts on the thing that is open.
        self._handle = self._open(path)
        self.size = self._find_size()
        if self.size <= 0:
            self.close()
            raise VolumeError(f"{self.label} is empty or has no disk inserted.")
        if self.is_device:
            self._ensure_readable()

    def _open(self, path: str) -> int:
        handle = self._k.CreateFileW(path, _GENERIC_READ, 0x7, None, _OPEN_EXISTING, 0, None)
        if handle in (None, _INVALID_HANDLE):
            self._fail(ctypes.get_last_error())
        return handle

    def _ensure_readable(self) -> None:
        """Some volumes can't be read as a volume, only as part of their physical disk."""
        buffer, got = ctypes.create_string_buffer(ALIGN), wintypes.DWORD()
        if (self._k.ReadFile(self._handle, buffer, ALIGN, ctypes.byref(got), None)
                or ctypes.get_last_error() != _NOT_SUPPORTED):
            return
        raw = _ioctl(self.path, 0, _IOCTL_VOLUME_GET_DISK_EXTENTS, b"", 32)
        self.close()
        if not raw or len(raw) < 32 or struct.unpack_from("<I", raw)[0] != 1:
            self._fail(_NOT_SUPPORTED)  # Spread over several disks.
        disk, start, _ = struct.unpack_from("<I4xqq", raw, 8)
        self._handle = self._open(f"\\\\.\\PhysicalDrive{disk}")
        self._base = start

    def _fail(self, code: int) -> NoReturn:
        if self.is_device and code in _DENIED and not is_admin():
            raise NeedsAdmin("Windows only lets administrators read this drive directly.")
        if code in _GONE:
            raise VolumeError("The drive was disconnected or isn't ready.")
        raise VolumeError(f"Can't read {self.label}: {ctypes.FormatError(code).strip()}")

    def _find_size(self) -> int:
        if not self.is_device:
            return os.path.getsize(self.path)
        raw = _ioctl(self.path, _GENERIC_READ, _IOCTL_DISK_GET_LENGTH_INFO, b"", 8)
        return struct.unpack("<q", raw)[0] if raw and len(raw) == 8 else 0

    def read(self, offset: int, length: int) -> bytes:
        """Read up to ``length`` bytes. Bad sectors come back as zeros."""
        if offset < 0 or length <= 0 or offset >= self.size:
            return b""
        length = min(length, self.size - offset)
        start = offset - offset % ALIGN
        end = min(offset + length + (-(offset + length) % ALIGN), self.size)
        parts = []
        with self._lock:
            if self._handle is None:
                raise VolumeError("The drive is no longer open.")
            for pos in range(start, end, _MAX_READ):
                parts.append(self._read_block(pos, min(_MAX_READ, end - pos)))
        data = parts[0] if len(parts) == 1 else b"".join(parts)
        skip = offset - start
        return data if skip == 0 and len(data) == length else data[skip:skip + length]

    def _read_block(self, pos: int, length: int) -> bytes:
        """Read an aligned block, halving it on failure so only bad sectors are lost."""
        buffer = ctypes.create_string_buffer(length)
        got = wintypes.DWORD()
        if (self._k.SetFilePointerEx(self._handle, self._base + pos, None, 0)
                and self._k.ReadFile(self._handle, buffer, length, ctypes.byref(got), None)):
            return buffer.raw if got.value == length else buffer.raw[:got.value]
        code = ctypes.get_last_error()
        if code not in _BAD_SECTOR:
            self._fail(code)
        if length <= ALIGN:
            return bytes(length)
        half = max(length // 2 // ALIGN * ALIGN, ALIGN)
        return self._read_block(pos, half) + self._read_block(pos + half, length - half)

    def close(self) -> None:
        with self._lock:
            if self._handle is not None:
                self._k.CloseHandle(self._handle)
                self._handle = None


@dataclass(frozen=True)
class Drive:
    letter: str          # "C:"
    label: str
    filesystem: str      # "" when Windows can't read the drive
    total: int
    free: int
    removable: bool
    ssd: bool | None     # None when Windows doesn't say

    @property
    def device(self) -> str:
        return f"\\\\.\\{self.letter}"

    @property
    def title(self) -> str:
        fallback = "USB drive" if self.removable else "Local disk"
        return f"{self.label or fallback} ({self.letter})"


def is_ssd(letter: str) -> bool | None:
    """True when the drive has no seek penalty. Works without elevation."""
    query = struct.pack("<III", _SEEK_PENALTY_PROPERTY, 0, 0)
    raw = _ioctl(f"\\\\.\\{letter}", 0, _IOCTL_STORAGE_QUERY_PROPERTY, query, 12)
    if not raw or len(raw) < 9:
        return None
    return raw[8] == 0


def list_drives() -> list[Drive]:
    if sys.platform != "win32":
        return []
    k = ctypes.windll.kernel32
    drives = []
    mask = k.GetLogicalDrives()
    old_mode = k.SetErrorMode(1)  # No "insert a disk" pop-ups for empty card readers.
    try:
        for i in range(26):
            if not mask >> i & 1:
                continue
            letter = f"{chr(65 + i)}:"
            root = letter + "\\"
            kind = k.GetDriveTypeW(root)
            if kind not in (DRIVE_REMOVABLE, DRIVE_FIXED):
                continue
            label = ctypes.create_unicode_buffer(261)
            fs = ctypes.create_unicode_buffer(261)
            readable = k.GetVolumeInformationW(root, label, 261, None, None, None, fs, 261)
            total, free = ctypes.c_ulonglong(), ctypes.c_ulonglong()
            k.GetDiskFreeSpaceExW(root, None, ctypes.byref(total), ctypes.byref(free))
            if not readable and kind == DRIVE_REMOVABLE and not total.value:
                if _ioctl(f"\\\\.\\{letter}", 0, 0x002D4800, b"", 0) is None:
                    continue  # Card reader slot with nothing in it.
            drives.append(Drive(letter, label.value, fs.value, total.value, free.value,
                                kind == DRIVE_REMOVABLE, is_ssd(letter)))
    finally:
        k.SetErrorMode(old_mode)
    return drives


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False
