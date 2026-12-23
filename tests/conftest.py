import pytest

from kir_recover.core.model import Progress, read_file
from kir_recover.core.scanner import scan
from kir_recover.core.volume import Volume


class Scanned:
    def __init__(self, volume, result):
        self.volume, self.result = volume, result
        self.files = {f.name: f for f in result.files}

    def data(self, name):
        return b"".join(read_file(self.volume, self.files[name]))


@pytest.fixture
def scan_image(tmp_path):
    opened = []

    def run(raw: bytes, deep=False):
        path = tmp_path / f"disk{len(opened)}.img"
        path.write_bytes(raw)
        volume = Volume(str(path))
        opened.append(volume)
        return Scanned(volume, scan(volume, "X:", Progress(), deep=deep))

    yield run
    for volume in opened:
        volume.close()
