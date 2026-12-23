import ctypes
import os
import random
import struct

import pytest

from images import (CLUSTER, ROOT_REF, ExFatImage, Fat32Image, NtfsImage, _resident, exfat_set,
                    fat_entry, file_name, ft, long_entries, nonresident, record, std_info, usn)
from kir_recover.core.model import Health

JPG = b"\xff\xd8\xff\xe0" + random.Random(1).randbytes(9000)
TEXT = b"Dear Ana, here is the plan. " * 400


def test_ntfs_names_folders_contents_and_delete_time(scan_image):
    img = NtfsImage()
    users = img.folder(30, "Users", ROOT_REF)
    gone = img.folder(31, "Holiday", users, seq=4, in_use=False)  # Folder deleted as well.
    img.put(200, JPG[:CLUSTER])
    img.put(300, JPG[CLUSTER:])
    img.deleted(40, "beach.jpg", gone, nonresident([(200, 1), (300, 2)], len(JPG)))
    img.deleted(41, "note.txt", users, _resident(0x80, b"tiny note"))
    img.deleted(42, "empty.txt", users, _resident(0x80, b""))
    img.deleted(43, "stray.txt", 31 | 9 << 48, _resident(0x80, b"whose folder is this"))
    log = usn(40 | 1 << 48, gone, 1_750_000_000, "beach.jpg")
    img.put(400, log, live=True)
    img.records[50] = record([std_info(), file_name("$UsnJrnl", 11 | 11 << 48),
                              nonresident([(None, 16), (400, 1)], 17 * CLUSTER, name="$J")], 1, True)
    got = scan_image(img.build())

    assert set(got.files) == {"beach.jpg", "note.txt", "stray.txt"}
    beach = got.files["beach.jpg"]
    assert beach.path == "X:\\Users\\Holiday\\beach.jpg"
    assert got.result.deleted_folders == {"X:\\Users\\Holiday"}
    assert got.data("beach.jpg") == JPG
    assert beach.health == Health.GOOD
    assert beach.deleted == 1_750_000_000
    assert beach.modified == 1_700_000_500
    assert got.data("note.txt") == b"tiny note"
    assert got.files["stray.txt"].folder == "X:\\Unknown folder"


def test_ntfs_folder_whose_record_was_reused(scan_image):
    """Seen on a real C: drive: a deleted folder's record is reused within minutes."""
    img = NtfsImage()
    trip = 31 | 4 << 48
    inner = 32 | 7 << 48
    img.records[31] = record([std_info(), file_name("other.log", ROOT_REF),
                              _resident(0x80, b"new")], 6, True)
    img.folder(32, "Different folder", ROOT_REF, seq=9)
    img.deleted(40, "me.txt", inner, _resident(0x80, b"hello"))
    log = usn(trip, ROOT_REF, 1_750_000_000, "Trip", folder=True) + usn(
        inner, trip, 1_750_000_000, "Day 1", folder=True)
    img.put(400, log, live=True)
    img.records[50] = record([std_info(), file_name("$UsnJrnl", 11 | 11 << 48),
                              nonresident([(400, 1)], CLUSTER, name="$J")], 1, True)
    got = scan_image(img.build())
    assert got.files["me.txt"].folder == "X:\\Trip\\Day 1"
    assert got.result.deleted_folders == {"X:\\Trip", "X:\\Trip\\Day 1"}


def test_ntfs_names_files_whose_record_was_reused(scan_image):
    img = NtfsImage()
    docs = img.folder(30, "Docs", ROOT_REF)
    img.records[41] = record([std_info(), file_name("newer.txt", docs), _resident(0x80, b"x")], 9, True)
    log = usn(41 | 3 << 48, docs, 1_750_000_000, "thesis.docx") + usn(
        42 | 3 << 48, docs, 1_750_000_000, "junk.tmp")
    img.put(400, log, live=True)
    img.records[50] = record([std_info(), file_name("$UsnJrnl", 11 | 11 << 48),
                              nonresident([(400, 1)], CLUSTER, name="$J")], 1, True)
    got = scan_image(img.build())
    assert list(got.files) == ["thesis.docx"]
    assert got.files["thesis.docx"].path == "X:\\Docs\\thesis.docx"
    assert got.files["thesis.docx"].health == Health.LOST


def test_ntfs_health(scan_image):
    img = NtfsImage()
    img.put(200, JPG)
    img.used.update({202})
    img.deleted(40, "partly.jpg", ROOT_REF, nonresident([(200, 3)], len(JPG)))
    img.put(210, JPG, live=True)
    img.deleted(41, "taken.jpg", ROOT_REF, nonresident([(210, 3)], len(JPG)))
    img.deleted(42, "wiped.jpg", ROOT_REF, nonresident([(220, 3)], len(JPG)))
    img.put(230, os.urandom(9004))
    img.deleted(43, "replaced.jpg", ROOT_REF, nonresident([(230, 3)], len(JPG)))
    img.put(240, b"x" * CLUSTER)
    img.deleted(44, "padded.txt", ROOT_REF, nonresident([(240, 1)], 1000))
    files = scan_image(img.build()).files
    assert files["partly.jpg"].health == Health.PARTIAL
    assert "33%" in files["partly.jpg"].reason
    assert files["taken.jpg"].health == Health.LOST
    assert files["wiped.jpg"].health == Health.LOST and "wiped" in files["wiped.jpg"].reason
    assert files["replaced.jpg"].health == Health.LOST
    assert files["padded.txt"].health == Health.PARTIAL


def test_ntfs_file_described_by_two_records(scan_image):
    img = NtfsImage()
    img.put(200, TEXT[:CLUSTER])
    img.put(300, TEXT[CLUSTER:])
    img.records[40] = record([std_info(), _resident(0x20, bytes(32)), file_name("big.txt", ROOT_REF),
                              nonresident([(200, 1)], len(TEXT))], 2, False)
    img.records[41] = record([nonresident([(300, 2)], 0, first=1)], 2, False, base=40 | 1 << 48)
    got = scan_image(img.build())
    assert list(got.files) == ["big.txt"]
    assert got.data("big.txt") == TEXT


def test_ntfs_compressed_and_unwritten_tail(scan_image):
    unit = 16 * CLUSTER
    text = (b"All work and no play. " * 4000)[:unit]
    ntdll = ctypes.windll.ntdll
    size, _ = ctypes.c_ulong(), ctypes.c_ulong()
    ntdll.RtlGetCompressionWorkSpaceSize(2, ctypes.byref(size), ctypes.byref(_))
    out, final = ctypes.create_string_buffer(unit), ctypes.c_ulong()
    assert ntdll.RtlCompressBuffer(2, text, unit, out, unit, 4096, ctypes.byref(final),
                                   ctypes.create_string_buffer(size.value)) == 0
    packed = out.raw[:final.value]
    n = -(-len(packed) // CLUSTER)
    noise = random.Random(2).randbytes(unit)
    img = NtfsImage()
    img.put(200, packed)
    img.put(300, noise)
    img.deleted(40, "c.txt", ROOT_REF, nonresident(
        [(200, n), (None, 16 - n), (300, 16)], 2 * unit - 5, flags=1, unit=4))
    img.put(400, b"A" * CLUSTER)
    img.deleted(41, "tail.bin", ROOT_REF, nonresident([(400, 1)], CLUSTER, valid=100))
    got = scan_image(img.build())
    assert got.data("c.txt") == (text + noise)[:-5]
    assert got.data("tail.bin") == b"A" * 100 + bytes(CLUSTER - 100)


def test_ntfs_emptied_recycle_bin_gets_original_names(scan_image):
    img = NtfsImage()
    bin_ = img.folder(30, "$Recycle.Bin", ROOT_REF)
    sid = img.folder(31, "S-1-5-21", bin_)
    moved = img.folder(32, "$RQQQQQQ", sid, seq=3, in_use=False)

    def note(path):
        return struct.pack("<QQQI", 2, 9, ft(1_760_000_000), len(path) + 1) + \
            path.encode("utf-16-le") + b"\0\0"

    img.deleted(40, "$RABCDEF.txt", sid, _resident(0x80, b"my thesis"))
    img.deleted(41, "$IABCDEF.txt", sid, _resident(0x80, note("X:\\Work\\thesis.txt")))
    img.deleted(42, "$IQQQQQQ", sid, _resident(0x80, note("X:\\Photos")))
    img.deleted(43, "me.txt", moved, _resident(0x80, b"inside a folder"))
    got = scan_image(img.build())
    assert {f.path for f in got.result.files} == {"X:\\Work\\thesis.txt", "X:\\Photos\\me.txt"}
    assert got.files["thesis.txt"].deleted == 1_760_000_000
    assert "X:\\Photos" in got.result.deleted_folders


def test_fat32_with_erased_high_half(scan_image):
    img = Fat32Image()
    folder, photo, text = 0x10000 + 500, 0x10000 + 600, 0x20000 + 700
    img.put(2, long_entries("Family Pictures 2024", True)
            + fat_entry(b"\xe5AMILY~1   ", 0x10, folder, 0, keep_high=False)
            + long_entries("shopping list.txt", True)
            + fat_entry(b"\xe5HOPPI~1TXT", 0x20, text, len(TEXT), keep_high=False)
            + fat_entry(b"\xe5EPORT  DOC", 0x20, 900, 5000)
            + fat_entry(b"KEEP    TXT", 0x20, 1000, 5), live=True)
    img.put(1000, b"alive", live=True)
    img.put(folder, fat_entry(b".          ", 0x10, folder, 0) + fat_entry(b"..         ", 0x10, 0, 0)
            + long_entries("birthday.jpg", True)
            + fat_entry(b"\xe5IRTHDAYJPG", 0x20, photo, len(JPG), keep_high=False))
    img.put(600, b"decoy " * 90)  # Same low half as the photo, but not a picture.
    img.put(photo, JPG[:1024])
    img.fat[photo + 2] = 0x0FFFFFFF  # A file that was already there when the photo was saved.
    img.put(photo + 3, JPG[1024:])
    img.put(text, TEXT)
    got = scan_image(img.build())
    assert "KEEP.TXT" not in got.files
    assert got.files["birthday.jpg"].path == "X:\\Family Pictures 2024\\birthday.jpg"
    assert got.result.deleted_folders == {"X:\\Family Pictures 2024"}
    assert got.data("birthday.jpg") == JPG
    assert got.data("shopping list.txt") == TEXT
    assert got.files["shopping list.txt"].health == Health.GOOD
    assert "_EPORT.DOC" in got.files


@pytest.mark.parametrize("one_piece", [True, False])
def test_exfat(scan_image, one_piece):
    img = ExFatImage()
    if one_piece:
        img.put(100, JPG)
    else:
        for i, c in enumerate((100, 150, 120)):
            img.put(c, JPG[i * CLUSTER:(i + 1) * CLUSTER])
        img.fat.update({100: 150, 150: 120, 120: 0xFFFFFFFF})
    img.put(50, exfat_set("a long picture name.jpg", 100, len(JPG), one_piece, True))
    got = scan_image(img.build(exfat_set("DCIM", 50, CLUSTER, True, True, is_dir=True)))
    assert got.files["a long picture name.jpg"].path == "X:\\DCIM\\a long picture name.jpg"
    assert got.data("a long picture name.jpg") == JPG
    assert got.files["a long picture name.jpg"].health == Health.GOOD
    assert got.files["a long picture name.jpg"].modified == 1_718_452_800
