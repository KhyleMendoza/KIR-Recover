import io
import os
import random
import sqlite3
import struct
import wave
import zipfile

import pytest
from PIL import Image

from images import CLUSTER, ROOT_REF, NtfsImage, _resident, nonresident
from kir_recover.core.carve import FOLDER
from kir_recover.core.model import Health, Progress, read_file
from kir_recover.core.recover import recover, safe_name
from kir_recover.core.volume import VolumeError


def picture(fmt, **options):
    rng = random.Random(3)
    img = Image.frombytes("RGB", (160, 120), rng.randbytes(160 * 120 * 3))
    out = io.BytesIO()
    img.save(out, fmt, **options)
    return out.getvalue()


def zipped(*names):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n in names:
            z.writestr(n, random.Random(n).randbytes(6000))
    return out.getvalue()


def streamed_zip():
    class NoSeek(io.RawIOBase):
        def __init__(self): self.data = b""
        def writable(self): return True
        def write(self, b): self.data += bytes(b); return len(b)
    out = NoSeek()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", random.Random(5).randbytes(7000))
    return out.data


def sound():
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", ""))
        w.writeframes(random.Random(4).randbytes(9000))
    return out.getvalue()


def database(tmp_path):
    path = tmp_path / "x.db"
    db = sqlite3.connect(path)
    db.execute("create table t(a)")
    db.executemany("insert into t values(?)", [("row" * 50,)] * 100)
    db.commit()
    db.close()
    return path.read_bytes()


def movie():
    def atom(kind, body):
        return struct.pack(">I4s", len(body) + 8, kind) + body
    return atom(b"ftyp", b"isom" + bytes(12)) + atom(b"mdat", os.urandom(9000)) + atom(b"moov", bytes(500))


def test_deep_scan_finds_exact_files(scan_image, tmp_path):
    samples = {
        "jpg": picture("JPEG"), "png": picture("PNG"), "gif": picture("GIF"),
        "bmp": picture("BMP"), "webp": picture("WEBP"), "pdf": picture("PDF"),
        "docx": zipped("[Content_Types].xml", "word/document.xml"),
        "xlsx": zipped("[Content_Types].xml", "xl/workbook.xml"), "zip": zipped("a.txt", "b.txt"),
        "wav": sound(), "sqlite": database(tmp_path), "mp4": movie(),
    }
    img = NtfsImage()
    noise = random.Random(9)
    at = 100
    for data in [*samples.values(), picture("JPEG", progressive=True), streamed_zip()]:
        img.put(at, data + noise.randbytes(-len(data) % CLUSTER))
        at += -(-len(data) // CLUSTER) + 1
        img.put(at - 1, noise.randbytes(CLUSTER))
    assert at < img.count
    got = scan_image(img.build(), deep=True)
    found = {}
    for f in got.result.files:
        found.setdefault(f.ext, []).append(b"".join(read_file(got.volume, f)))
    for ext, data in samples.items():
        assert found[ext][0] == data, ext
    assert found["jpg"][1] == picture("JPEG", progressive=True)
    assert found["docx"][1] == streamed_zip()
    assert len(got.result.files) == len(samples) + 2


def test_deep_scan_steps_over_live_files_and_skips_known_ones(scan_image):
    jpg = picture("JPEG", quality=95)
    assert len(jpg) > 3 * CLUSTER
    img = NtfsImage()
    img.put(200, jpg[:CLUSTER])
    img.put(201, b"live" * 1024, live=True)
    img.put(202, jpg[CLUSTER:])
    img.put(300, jpg)
    img.put(400, jpg[:CLUSTER * 3])
    img.deleted(40, "known.jpg", ROOT_REF, nonresident([(300, -(-len(jpg) // CLUSTER))], len(jpg)))
    got = scan_image(img.build(), deep=True)
    assert got.data("known.jpg") == jpg
    assert got.data("JPG 00001.jpg") == jpg
    carved = [f for f in got.result.files if f.found_by_content]
    assert [f.health for f in carved] == [Health.GOOD, Health.PARTIAL]


def test_unreadable_drive_still_deep_scans(scan_image):
    jpg = picture("JPEG")
    got = scan_image(os.urandom(5120)[:510] + b"\0\0" + bytes(4608) + jpg + bytes(5000), deep=True)
    assert got.data("JPG 00001.jpg") == jpg
    assert got.result.notes


@pytest.fixture
def small(scan_image):
    img = NtfsImage()
    docs = img.folder(30, "Docs", ROOT_REF)
    img.deleted(40, "same.txt", docs, _resident(0x80, b"one"))
    img.deleted(41, "same.txt", docs, _resident(0x80, b"two"))
    img.deleted(42, "CON.txt", docs, _resident(0x80, b"three"))
    return scan_image(img.build())


def test_recover_keeps_folders_and_never_overwrites(small, tmp_path):
    report = recover(small.volume, small.result.files, str(tmp_path), True, Progress())
    assert len(report.saved) == 3 and not report.failed
    folder = os.path.join(report.folder, "Docs")
    assert sorted(os.listdir(folder)) == ["_CON.txt", "same (2).txt", "same.txt"]
    assert {open(os.path.join(folder, n), "rb").read() for n in os.listdir(folder)} == {
        b"one", b"two", b"three"}
    assert os.path.getmtime(os.path.join(folder, "same.txt")) == 1_700_000_500
    again = recover(small.volume, small.result.files, str(tmp_path), False, Progress())
    assert again.folder != report.folder and len(os.listdir(again.folder)) == 3


def test_recover_stops_when_cancelled_or_out_of_room(small, tmp_path, monkeypatch):
    progress = Progress()
    progress.cancel()
    assert recover(small.volume, small.result.files, str(tmp_path), True, progress).stopped
    monkeypatch.setattr("kir_recover.core.recover.free_space", lambda _: 1)
    with pytest.raises(VolumeError, match="room"):
        recover(small.volume, small.result.files, str(tmp_path), True, Progress())


def test_safe_names():
    assert safe_name('a:b?.txt. ') == "a_b_.txt"
    assert safe_name("..") == "_"
