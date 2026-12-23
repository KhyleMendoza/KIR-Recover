# KIR Recover

Finds files and folders that were permanently deleted in Windows (Shift+Delete, or an emptied
Recycle Bin) and saves them to another drive.

![A deleted folder ticked for recovery, with its size, deletion time and original path](docs/results.png)

- **Recovers whole folders.** Tick a deleted folder to get back everything recoverable inside it, with
  names and subfolders kept.
- **Works like File Explorer.** Browse, search, filter by deletion time, and preview pictures and text.
- **Tells you what to expect.** Every file is marked Recoverable, Partly damaged or Lost.
- **Deep scan** finds files by their contents when Windows no longer knows where they were.
- **Never writes to the drive it scans,** and warns you before you save to it.

## Screenshots

| Pick a drive | Thumbnails, in dark mode |
| --- | --- |
| ![Drive picker](docs/drives.png) | ![Photo thumbnails inside a deleted folder](docs/thumbnails-dark.png) |

Saving to the drive you're recovering from is blocked until you confirm it:

<img src="docs/recover.png" width="440" alt="Warning shown when saving to the same drive">

The screenshots use sample files.

## Using it

1. **Stop using the drive the files were on.** Anything new saved there can overwrite them.
2. Open KIR Recover and allow administrator access. Windows requires it to read a drive directly.
3. Pick the drive and choose **Find deleted files**.
4. Tick files, or tick a whole folder to get everything recoverable inside it, subfolders included.
5. Choose **Recover** and save to a *different* drive or a USB stick.

If something is missing, try **Deep scan**. It reads all the free space and recognises files by their
contents. It is slower, and the original names and folders are lost.

## Getting the app

Build it on any Windows PC with Python 3.10 or newer:

```
pip install -r requirements.txt pyinstaller
python build.py
```

That makes two versions in `dist/`:

| Version | Use it when |
| --- | --- |
| `KIR Recover USB/` (folder) | The files were on `C:`. Copy the folder to a USB stick and run it from there. |
| `KIR Recover.exe` (one file) | The files were on any other drive. It unpacks itself onto `C:` each time it starts. |

Neither needs Python. They run on 64-bit Windows 10 and 11.

## What to expect

- **Hard drives, USB sticks, memory cards:** good chances until the space is reused.
- **SSDs (most laptops):** Windows tells the SSD to wipe deleted files, often within minutes. Very small
  files can survive because they are stored in the drive's index.
- **A busy `C:` drive:** Windows can reuse a deleted file's record within a minute. The app then lists the
  file as *Lost* (turn on **Show > Files that can't be recovered**), and only a deep scan might find it.
- **Status** is an estimate. *Recoverable* means nothing else is using the space, *Partly damaged* means
  some of it was reused, and *Lost* means the contents are gone.
- **USB sticks using FAT32:** Windows erases part of each deleted file's position, so the app works it
  out from the contents. It says so when that was a guess.

Works with NTFS, exFAT and FAT12/16/32. Other formats, and damaged drives, can only be deep scanned.
Files encrypted by Windows (EFS) can't be recovered.

## Development

```
pip install -r requirements.txt
python -m kir_recover                # add a path to scan a disk image instead
python -m pytest                     # needs pytest, pytest-qt and pillow
python build.py                      # needs pyinstaller; writes to dist/
python tests/demo.py demo.img        # makes a small image to try the app on, no admin needed
python tests/screenshots.py          # redraws the pictures in docs/
```

`kir_recover/core` finds and saves files and has no interface code. `kir_recover/ui` is the PySide6 app.
Drives are only ever opened for reading (`core/volume.py`).
