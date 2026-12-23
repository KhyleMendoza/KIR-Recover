"""Writes a small demo disk image: ``python tests/demo.py demo.img``."""

import io
import sys
import time

from PIL import Image, ImageDraw

from images import (CLUSTER, ROOT_REF, NtfsImage, _resident, file_name, nonresident, record, std_info,
                    usn)


def scene(i: int) -> bytes:
    skies = [("#F6B26B", "#C75B39"), ("#9FD3E6", "#2F6F8F"), ("#F4D6C6", "#A8577E"), ("#BFE3C0", "#3E7A56")]
    top, low = skies[i % 4]
    img = Image.new("RGB", (900, 600), top)
    d = ImageDraw.Draw(img)
    d.ellipse((560 - i * 60, 90 + i * 14, 680 - i * 60, 210 + i * 14), fill="#FFF3D0")
    d.polygon([(0, 430), (220, 250 + i * 12), (430, 420), (640, 280), (900, 440), (900, 600), (0, 600)], fill=low)
    d.rectangle((0, 500, 900, 600), fill="#1D3640")
    out = io.BytesIO()
    img.save(out, "JPEG", quality=88)
    return out.getvalue()


def build() -> bytes:
    img = NtfsImage()
    now = int(time.time())
    log = b""
    at = [100]
    number = [40]

    def add(name, parent, data, ago, broken=""):
        nonlocal log
        n = number[0]
        number[0] += 1
        if len(data) < 500:
            img.deleted(n, name, parent, _resident(0x80, data))
        else:
            count = -(-len(data) // CLUSTER)
            if broken != "wiped":
                img.put(at[0], data)
            if broken == "partial":
                img.used.add(at[0] + count - 1)
            if broken == "lost":
                img.used.update(range(at[0], at[0] + count))
            img.deleted(n, name, parent, nonresident([(at[0], count)], len(data)))
            at[0] += count
        log += usn(n | 1 << 48, parent, now - ago, name)

    users = img.folder(30, "Users", ROOT_REF)
    maria = img.folder(31, "Maria", users)
    pics = img.folder(32, "Pictures", maria)
    trip = img.folder(33, "Palawan trip 2025", pics, 3, False)
    day2 = img.folder(34, "Day 2 - El Nido", trip, 3, False)
    docs = img.folder(35, "Documents", maria)
    temp = img.folder(36, "Temp", img.folder(37, "Windows", ROOT_REF))
    for i in range(4):
        add(f"IMG_20250{i + 412}.jpg", trip, scene(i), 240 + i)
    for i in range(3):
        add(f"island-hopping-{i + 1}.jpg", day2, scene(i + 1), 230 + i, ["", "", "partial"][i])
    add("packing list.txt", trip, b"Sunscreen\r\nSnorkel\r\nPassport copies\r\nPower bank\r\n", 238)
    add("Thesis final v3.docx", docs, b"PK\x03\x04" + bytes(range(1, 250)) * 90, 3000)
    add("Budget 2025.xlsx", docs, b"PK\x03\x04" + bytes(range(1, 250)) * 40, 90000)
    add("Birth certificate scan.pdf", docs, b"%PDF-1.7\n" + bytes(range(1, 250)) * 60, 200000, "lost")
    add("Notes from meeting.txt", docs, ("Things to follow up with the bank:\r\n- ask about the branch "
        "schedule\r\n- bring two valid IDs\r\n" * 12).encode(), 7000)
    for i in range(9):
        add(f"tmp{i}A3F.tmp", temp, b"junk" * 40, 100 + i)
    img.put(900, log, live=True)
    img.records[80] = record([std_info(), file_name("$UsnJrnl", 11 | 11 << 48),
                              nonresident([(None, 16), (900, 1)], 17 * CLUSTER, name="$J")], 1, True)
    assert at[0] < 900 and len(log) <= CLUSTER
    return img.build()


if __name__ == "__main__":
    with open(sys.argv[1], "wb") as out:
        out.write(build())
