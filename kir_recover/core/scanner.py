"""Opening a drive or image and running a scan on it."""

from __future__ import annotations

from .carve import deep_scan
from .fat import ExFat, Fat
from .model import ClusterMap, DeletedFile, Health, Progress, ScanResult
from .ntfs import Ntfs
from .volume import Volume, VolumeError


class _Unknown:
    """A drive with no readable file system: everything counts as free space."""

    name = "Unknown"

    def __init__(self, volume: Volume):
        count = volume.size // 512
        self._clusters = ClusterMap(bytes((count + 7) // 8), count, 512)

    def clusters(self) -> ClusterMap:
        return self._clusters

    def scan(self, progress: Progress, sample_contents: bool) -> ScanResult:
        return ScanResult(filesystem=self.name, notes=[
            "This drive has no file index that can be read, so only a deep scan can find files."])


def detect(volume: Volume, root: str):
    boot = volume.read(0, 512)
    if boot[3:11] == b"NTFS    ":
        return Ntfs(volume, root)
    if boot[3:11] == b"EXFAT   ":
        return ExFat(volume, root)
    try:
        return Fat(volume, root)
    except VolumeError:
        return _Unknown(volume)


def scan(volume: Volume, root: str, progress: Progress, deep: bool = False,
         sample_contents: bool = True) -> ScanResult:
    """Scan ``volume``. ``root`` is how paths should start, such as ``C:``."""
    progress.step("Opening the drive", 0)
    try:
        system = detect(volume, root)
        result = system.scan(progress, sample_contents)
        clusters = system.clusters()
    except VolumeError as exc:
        if not deep:
            raise
        system = _Unknown(volume)
        clusters = system.clusters()
        result = ScanResult(filesystem="Damaged", notes=[str(exc)])
    if deep:
        result.files += deep_scan(volume, clusters, progress, _starts(result.files))
    return result


def deepen(volume: Volume, root: str, files: list[DeletedFile], progress: Progress
           ) -> list[DeletedFile]:
    """Deep scan a drive that has already been scanned; returns only the new files."""
    progress.step("Opening the drive", 0)
    try:
        clusters = detect(volume, root).clusters()
    except VolumeError:
        clusters = _Unknown(volume).clusters()
    return deep_scan(volume, clusters, progress, _starts(files))


def _starts(files: list[DeletedFile]) -> set[int]:
    return {f.extents[0][0] for f in files if f.extents and f.health == Health.GOOD}
