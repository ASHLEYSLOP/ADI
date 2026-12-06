![Ashley's Disk Imager: one button makes a full image of a floppy, CD, DVD, Zip disk or memory card. Free for Mac, Windows and Linux.](assets/social-preview.png)

# ADI (Ashley's Disk Imager)

A tiny app with one button, **Make Image**, that makes a complete copy (an "image") of a floppy disk,
CD, DVD, Zip disk or memory card and saves it in your Downloads folder. It copies every sector, so
deleted files and unused space come along too: that's what preservationists need. Vibe-coded by
Ashley Rojas with Claude. Version 0.1.1, for Mac, Windows and Linux.

## Download
From the [Releases page](https://github.com/ASHLEYSLOP/ADI/releases), pick the one for your computer:

- **Mac with Apple Silicon** (M1, M2, M3…): `…-Mac-AppleSilicon.zip`
- **Mac with Intel**: `…-Mac-Intel.zip`. Not sure which Mac you have? Apple menu › About This Mac:
  it says "Chip: Apple M…" or "Processor: … Intel …".
- **Windows**: `…-Windows.exe`
- **Linux**: `…-Linux.tar.gz`

## Opening it the first time
ADI isn't signed by Apple or Microsoft (that costs money each year), so your computer warns you the
first time. This happens once.

**Mac:** double-click the zip to unzip it, then drag *Ashley's Disk Imager* to Applications and
double-click it. When the Mac says it "could not verify" the app, click **Done**. Then open
**System Settings › Privacy & Security**, scroll down to where it mentions Ashley's Disk Imager, click
**Open Anyway** and enter your password. After that it opens like any other app.

**Windows:** double-click the .exe. If a blue "Windows protected your PC" box appears, click
**More info**, then **Run anyway**.

**Linux:** unpack it and run `./ashleys-disk-imager`.

## Using it
1. Plug in your drive and put the disk in. (Floppies: write-protect them first. On a 3½-inch disk,
   slide the tab so you can see through the hole; on a 5¼-inch disk, cover the notch.)
2. Click **Make Image**.
3. Your computer asks for permission: your password on a Mac, **Yes** on Windows. ADI needs it to
   read the disk directly. It only reads; nothing on the disk is changed.
4. Wait for "Done!". The image is in your Downloads folder, in a folder named after the disk and the
   time, for example `GAMEDISK1 2026-12-03 14-22`. Take the disk out and put in the next one.

If you have more than one disk in, ADI asks which one. If something's wrong it says so in the window
("Have you plugged in your drive?", "The disk was taken out before I finished", and so on).

## What you get
Each folder has the image and **About this image.txt**: the disk, the drive, the date, which method
made the image, whether every part of the disk could be read, and checksums (CRC32, MD5, SHA-1 and
SHA-256) for every file.

| Disk | Image |
|---|---|
| CD | BIN/CUE from redumper: every track, including audio, and every session of multisession CD-Rs |
| DVD | ISO from redumper |
| Floppy (USB floppy drive), Zip disk, memory card | `.img`, a raw copy of every sector |
| Floppy through a [Greaseweazle](https://github.com/keirf/greaseweazle) | `.scp`, the raw magnetic flux: 3 revolutions of every track, both sides |

If parts of a disk can't be read, ADI saves everything it could, fills the unreadable parts with
zeros, lists them in a text file, and adds **INCOMPLETE** to the folder name. If nothing works, it
leaves a **Problem report** folder with notes from every method, which helps whoever is helping you.

## Floppy disks: USB drive or Greaseweazle?
A normal USB floppy drive can only read PC disks (DOS/Windows, 720 KB and 1.44 MB). Mac 400K/800K,
Apple II, Amiga, Commodore 64, Atari and copy-protected disks need a Greaseweazle, a small board
(about $30) that connects an old floppy drive to USB and reads the disk's magnetic signal directly.
If a Greaseweazle is plugged in, ADI uses it automatically. It tries drive A, then B, 0 and 1, so the
usual cable setups all work. If two drives both have disks in them, ADI reads the first one it finds
in that order without asking, so take out the disk you don't want read.

## How it reads disks
ADI tries the best method first and quietly falls back to the next if one fails. If one method only
partly works and a later one does better, it keeps both.

| | Mac | Windows | Linux |
|---|---|---|---|
| CD/DVD | redumper › ADI's copier › hdiutil | redumper › ADI's copier › ADI's copier through the CdRom device | redumper › cdrdao* › ADI's copier › ddrescue* › dd |
| Floppy, Zip, card | ADI's copier › hdiutil | ADI's copier (whole device) › ADI's copier (drive letter) | ADI's copier › ddrescue* › dd |
| Greaseweazle | drive A › B › 0 › 1 | same | same |

\* if installed. *ADI's copier* works like GNU ddrescue: a fast pass, then a slow pass over the bad
parts one sector at a time, then a few retries.

ADI only ever offers removable disks: CDs, DVDs, floppies, Zip disks and memory cards (and, on
Windows and Linux, most USB sticks; a Mac counts those as external drives). It never touches the
computer's own disk or external hard drives.

## For developers
You need Python 3.12 with Tk (python.org's installer has it).

```bash
python -m pip install -r requirements-dev.txt   # exact versions of everything
python -m pytest                          # unit tests
python packaging/fetch_tools.py           # downloads redumper into vendor/
python ADI.py                             # runs the app
python -m PyInstaller --noconfirm packaging/adi.spec   # builds it into dist/
```

GitHub Actions builds and self-tests all four downloads on every push; pushing a tag like `v0.2`
publishes them as a release. The version number lives in `adi/__init__.py`. The icon, and the
picture GitHub shows when the repo's link is shared, are drawn by `packaging/make_icons.py`.

**Testing without drives:** `ADI_DEV_ALLOW_VIRTUAL=1` offers attached disk images (on a Mac,
`hdiutil attach -nomount floppy.img`) as if they were floppies; `ADI_DEV_FAIL=rescue,hdiutil` makes
those methods fail so you can watch the fallbacks; `ADI_DEV_AUTOCLICK=1` presses the button once at
startup. `"<app>" --self-test` checks a build.

**How it fits together:** the window (`adi/gui.py`) finds disks (`adi/devices.py`), then starts a
second copy of itself as the imaging process (`adi/worker.py`), with admin rights where reading a
disk needs them (`adi/elevate.py`). That process tries each method (`adi/methods.py`, with ADI's own
copier in `adi/rescue.py`) inside a private temporary folder, writes the receipt (`adi/receipt.py`)
and reports back over a local socket. The window then moves the finished folder into Downloads, so
the part with admin rights never writes anywhere else.

## Licenses
ADI is free software under the GPL-3.0. It bundles redumper (GPL-3.0) and Greaseweazle's tools
(public domain); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
