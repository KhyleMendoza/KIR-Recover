"""Saving recovered files."""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime

from .model import DeletedFile, Progress, format_size, read_file
from .volume import Volume, VolumeError

_FORBIDDEN = re.compile(r'[\x00-\x1f<>:"/\\|?*]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10))}


@dataclass
class RecoveryReport:
    folder: str
    saved: list[DeletedFile] = field(default_factory=list)
    failed: list[tuple[DeletedFile, str]] = field(default_factory=list)
    stopped: bool = False


def safe_name(name: str) -> str:
    name = _FORBIDDEN.sub("_", name).rstrip(" .") or "_"
    return f"_{name}" if name.split(".")[0].upper() in _RESERVED else name


def _long(path: str) -> str:
    """Allow paths over 260 characters."""
    path = os.path.abspath(path)
    if path.startswith("\\\\"):
        return path if path.startswith("\\\\?\\") else "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def free_space(folder: str) -> int:
    return shutil.disk_usage(folder).free


def recover(volume: Volume, files: list[DeletedFile], destination: str, keep_folders: bool,
            progress: Progress) -> RecoveryReport:
    """Write ``files`` into a new dated folder inside ``destination``."""
    need = sum(f.size for f in files)
    if need > free_space(destination):
        raise VolumeError(f"There isn't enough room there. These files need {format_size(need)}.")
    target = _new_folder(destination)
    report = RecoveryReport(target)
    done = 0
    taken: set[str] = set()
    for file in files:
        if progress.cancelled:
            report.stopped = True
            break
        folder = target
        if keep_folders:
            parts = [safe_name(p) for p in file.folder.split("\\")[1:] if p]
            if file.found_by_content:
                parts = [safe_name(p) for p in file.folder.split("\\")]
            folder = os.path.join(target, *parts)
        path = ""
        try:
            os.makedirs(_long(folder), exist_ok=True)
            path = _free_path(folder, safe_name(file.name), taken)
            written = 0
            with open(_long(path), "xb") as out:
                for chunk in read_file(volume, file):
                    out.write(chunk)
                    written += len(chunk)
                    if progress.cancelled:
                        break
                    progress.step(f"Recovering {file.name}", (done + written) / max(need, 1))
            if progress.cancelled:
                _discard(path)
                report.stopped = True
                break
            if written == 0:
                _discard(path)
                report.failed.append((file, "None of its contents could be read."))
            else:
                if file.modified:
                    os.utime(_long(path), (file.modified, file.modified))
                if written < file.size:
                    report.failed.append((file, f"Only the first {format_size(written)} of "
                                                f"{format_size(file.size)} could be saved."))
                else:
                    report.saved.append(file)
                    progress.found += 1
        except OSError as exc:
            _discard(path)
            report.failed.append((file, exc.strerror or str(exc)))
            if getattr(exc, "winerror", None) == 112 or exc.errno == 28:
                raise VolumeError("The destination drive is full.") from exc
        done += file.size
    return report


def _new_folder(destination: str) -> str:
    base = os.path.join(destination, f"Recovered files {datetime.now():%Y-%m-%d %H.%M}")
    path, n = base, 2
    while os.path.exists(path):
        path = f"{base} ({n})"
        n += 1
    os.makedirs(_long(path))
    return path


def _free_path(folder: str, name: str, taken: set[str]) -> str:
    stem, ext = os.path.splitext(name)
    stem = stem[:200]
    n = 1
    while True:
        path = os.path.join(folder, f"{stem} ({n}){ext}" if n > 1 else stem + ext)
        if path.lower() not in taken and not os.path.exists(_long(path)):
            taken.add(path.lower())
            return path
        n += 1


def _discard(path: str) -> None:
    if path:
        try:
            os.remove(_long(path))
        except OSError:
            pass
