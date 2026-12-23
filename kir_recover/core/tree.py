"""The folder tree people browse: what is in each folder, and what is ticked."""

from __future__ import annotations

from typing import Iterable, Iterator

from .model import DeletedFile, Health

KINDS: dict[str, frozenset[str]] = {
    "Pictures": frozenset("jpg jpeg png gif bmp webp heic avif tif tiff psd ai svg raw cr2 cr3 nef "
                          "arw dng ico".split()),
    "Documents": frozenset("doc docx xls xlsx xlsm ppt pptx pdf txt rtf odt ods odp csv md epub msg "
                           "eml pub one".split()),
    "Videos": frozenset("mp4 mov avi mkv wmv webm m4v 3gp mpg mpeg flv ts mts".split()),
    "Music": frozenset("mp3 wav m4a flac ogg wma aac opus mid".split()),
    "Archives": frozenset("zip rar 7z tar gz iso cab".split()),
}
_SYSTEM_TOP = {"windows", "programdata", "program files", "program files (x86)", "$extend", "recovery",
               "system volume information", "$winreagent", "$windows.~bt", "$windows.~ws", "msocache",
               "perflogs"}
_SYSTEM_ANY = {"appdata", "temp", "tmp", "cache", "__pycache__", ".git", "node_modules"}
_SYSTEM_EXT = {"tmp", "temp", "etl", "pf", "crdownload", "partial", "dmp", "lock", "pyc", "cache",
               "log1", "log2", "blf", "regtrans-ms", "mum", "cat", "manifest"}


def kind_of(ext: str) -> str:
    for kind, exts in KINDS.items():
        if ext in exts:
            return kind
    return "Other"


def is_system(file: DeletedFile) -> bool:
    """Files Windows and apps create and delete by themselves all day."""
    if file.found_by_content:
        return False
    if file.ext in _SYSTEM_EXT or file.name.startswith("~"):
        return True
    parts = file.folder.lower().split("\\")[1:]
    return bool(parts) and (parts[0] in _SYSTEM_TOP or not _SYSTEM_ANY.isdisjoint(parts))


class Folder:
    __slots__ = ("name", "path", "parent", "children", "files", "gone", "count", "savable",
                 "ticked", "size", "deleted", "modified", "_sorted")

    def __init__(self, name: str, path: str, parent: "Folder | None", gone: bool):
        self.name = name
        self.path = path
        self.parent = parent
        self.children: dict[str, Folder] = {}
        self.files: list[DeletedFile] = []
        self.gone = gone      # The folder itself was deleted, not just files in it.
        self.count = 0        # These totals include everything inside subfolders.
        self.savable = 0
        self.ticked = 0
        self.size = 0
        self.deleted: float | None = None
        self.modified: float | None = None
        self._sorted: list[Folder] | None = None

    def subfolders(self) -> list["Folder"]:
        if self._sorted is None:
            self._sorted = sorted(self.children.values(), key=lambda f: f.name.lower())
        return self._sorted

    def walk(self) -> Iterator["Folder"]:
        stack = [self]
        while stack:
            folder = stack.pop()
            yield folder
            stack.extend(folder.children.values())

    def all_files(self) -> Iterator[DeletedFile]:
        for folder in self.walk():
            yield from folder.files

    def ancestors(self) -> list["Folder"]:
        """From the top of the tree down to this folder."""
        out, at = [], self
        while at is not None:
            out.append(at)
            at = at.parent
        return out[::-1]


class FileTree:
    """All files that pass the current filters, arranged in their original folders.

    ``ticked`` holds the ids of the chosen files and outlives any one tree, so changing
    a filter never loses a choice.
    """

    def __init__(self, files: Iterable[DeletedFile], gone: set[str], ticked: dict[int, DeletedFile]):
        self.top = Folder("", "", None, False)
        self.ticked = ticked
        self.home: dict[int, Folder] = {}
        self.by_path: dict[str, Folder] = {}
        for file in files:
            folder = self.by_path.get(file.folder) or self._make(file.folder, gone)
            folder.files.append(file)
            self.home[id(file)] = folder
        order = list(self.top.walk())
        for folder in reversed(order):  # Children come before their parents.
            for file in folder.files:
                folder.count += 1
                folder.savable += file.health != Health.LOST
                folder.ticked += id(file) in ticked
                folder.size += file.size
                folder.deleted = _later(folder.deleted, file.deleted)
                folder.modified = _later(folder.modified, file.modified)
            up = folder.parent
            if up is not None:
                up.count += folder.count
                up.savable += folder.savable
                up.ticked += folder.ticked
                up.size += folder.size
                up.deleted = _later(up.deleted, folder.deleted)
                up.modified = _later(up.modified, folder.modified)

    def _make(self, path: str, gone: set[str]) -> Folder:
        at, so_far = self.top, ""
        for part in path.split("\\"):
            so_far = f"{so_far}\\{part}" if so_far else part
            child = at.children.get(part)
            if child is None:
                child = Folder(part, so_far, at, at.gone or so_far in gone)
                at.children[part] = child
                self.by_path[so_far] = child
            at = child
        return at

    # --- Ticking --------------------------------------------------------------------

    def tick_file(self, file: DeletedFile, on: bool) -> None:
        if (id(file) in self.ticked) == on:
            return
        if on:
            self.ticked[id(file)] = file
        else:
            del self.ticked[id(file)]
        at = self.home.get(id(file))
        while at is not None:
            at.ticked += 1 if on else -1
            at = at.parent

    def tick_folder(self, folder: Folder, on: bool) -> None:
        """Tick everything recoverable inside, or untick everything."""
        for file in list(folder.all_files()):
            if not on or file.health != Health.LOST:
                self.tick_file(file, on)

    @staticmethod
    def state(folder: Folder) -> int:
        """0 = nothing ticked, 1 = some, 2 = everything recoverable."""
        if not folder.ticked:
            return 0
        return 2 if folder.savable and folder.ticked >= folder.savable else 1

    # --- Views ----------------------------------------------------------------------

    def recent(self) -> list[Folder | DeletedFile]:
        """Deleted folders as single items, plus files deleted from folders that remain."""
        out: list[Folder | DeletedFile] = []
        stack = [self.top]
        while stack:
            folder = stack.pop()
            if folder.gone:
                out.append(folder)
            else:
                out.extend(folder.files)
                stack.extend(folder.children.values())
        return out

    def of_kind(self, kind: str) -> list[DeletedFile]:
        exts = KINDS[kind]
        return [f for f in self.top.all_files() if f.ext in exts]

    def search(self, text: str, within: Folder | None = None) -> list[Folder | DeletedFile]:
        words = text.lower().split()
        out: list[Folder | DeletedFile] = []
        for folder in (within or self.top).walk():
            if folder.name and all(w in folder.name.lower() for w in words):
                out.append(folder)
            for file in folder.files:
                name = file.name.lower()
                if all(w in name for w in words):
                    out.append(file)
        return out


def _later(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return b if a is None else a
    return max(a, b)
