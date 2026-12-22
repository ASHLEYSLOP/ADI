![Ashley's Disk Imager: one button makes a full image of a floppy, CD, DVD, Zip disk or memory card. Free for Mac, Windows and Linux.](assets/social-preview.png)

# ADI (Ashley's Disk Imager)

A tiny app with one button, **Make Image**, that makes a complete copy (an "image") of a floppy disk,
CD, DVD, Zip disk or memory card and saves it in your Downloads folder. It copies every sector, so
deleted files and unused space come along too: that's what preservationists need. Vibe-coded by
Ashley Rojas with Claude. Version 0.1.1, for Mac, Windows and Linux. What's new:
[CHANGELOG.md](CHANGELOG.md).

## Download
From the [Releases page](https://github.com/ASHLEYSLOP/ADI/releases), pick the one for your computer:

- **Mac with Apple Silicon** (M1, M2, M3…): `…-Mac-AppleSilicon.zip`
- **Mac with Intel**: `…-Mac-Intel.zip`. Not sure which Mac you have? Apple menu › About This Mac:
  it says "Chip: Apple M…" or "Processor: … Intel …".
- **Windows**: `…-Windows.zip`
- **Linux**: `…-Linux.tar.gz`

## Opening it the first time
ADI isn't signed by Apple or Microsoft (that costs money each year), so your computer warns you the
first time. This happens once.

**Mac:** double-click the zip to unzip it, then drag *Ashley's Disk Imager* to Applications and
double-click it. When the Mac says it "could not verify" the app, click **Done**. Then open
**System Settings › Privacy & Security**, scroll down to where it mentions Ashley's Disk Imager, click
**Open Anyway** and enter your password. After that it opens like any other app.

**Windows:** right-click the zip, choose **Extract All…**, then open the *Ashley's Disk Imager* folder
it makes and double-click *Ashley's Disk Imager*. Keep everything in that folder together: the app
needs the `_internal` folder beside it. If a blue "Windows protected your PC" box appears, click
**More info**, then **Run anyway**.

**Linux:** unpack it, and run `ashleys-disk-imager` from the folder it makes. Keep the `_internal`
folder beside it.

## Using it
1. Plug in your drive and put the disk in. (Floppies: write-protect them first. On a 3½-inch disk,
   slide the tab so you can see through the hole; on a 5¼-inch disk, cover the notch.)
2. Click **Make Image**.
3. Your computer asks for permission: your password on a Mac or Linux, **Yes** on Windows. ADI
   needs it to read the disk directly. It only reads; nothing on the disk is changed. (A Greaseweazle
   needs no permission, except on Linux.)
4. Wait for "Done!". The window shows how far along it is and about how long is left. The image is
   in your Downloads folder, in a folder named after the disk and the time, for example
   `GAMEDISK1 2026-12-03 14-22`. Take the disk out and put in the next one.

If you have more than one disk in, ADI asks which one. If something's wrong it says so in the window
("Have you plugged in your drive?", "The disk was taken out before I finished", and so on).

**If another app is using the disk,** ADI waits for it to let go. Your computer's own helpers,
like Spotlight or a search indexer, are simply taken over. If a real app is using it, ADI asks:
**Image anyway**, **Try again** or **Cancel**. ADI only reads, so this never changes the disk. On a
Mac or Linux, anything that app was saving to it could be lost. On Windows the app keeps the disk,
and could change it while ADI reads. Otherwise your computer can't open, change or repair the disk
while ADI works. It may have done so already when you put the disk in, so write-protect floppies
first.

**Stopping:** click **Stop** under the progress bar, or close the window. ADI keeps what it has read
so far in a folder whose name ends in **CANCELLED**, and its receipt says what's missing. The same
happens if the disk is taken out, or something goes wrong partway, except with a Greaseweazle: its
own software deletes what it read when a read fails (say the disk is taken out or the Greaseweazle
unplugged), so then nothing is kept.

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

If parts of a disk can't be read, ADI keeps everything it could read, adds **INCOMPLETE** to the
folder name, and says in About this image.txt what's missing. What else you get depends on how it
was read:

- **ADI's copier** (the usual way for floppies in a USB drive, Zip disks and cards) fills the
  unreadable sectors with zeros and lists them in `… unreadable sectors.txt`. ddrescue (Linux) lists
  them in its own map file. dd (Linux) fills them with zeros but can't list them.
- **redumper** counts the CD's bad sectors in the receipt.
- **A Greaseweazle** read that you stop keeps the tracks it had read, and the receipt says which
  are missing. So does one that hangs, which ADI stops after 2 minutes on a Mac or Linux; its
  receipt says only that tracks are missing. On Windows a hung read can't be stopped gently, so
  nothing is kept. A read that fails, such as when the disk is taken out, keeps nothing either.

A CD copied by ADI's copier, hdiutil, ddrescue or dd has only its data track. If the disc also has
audio tracks, more tracks or more sessions, that copy is marked INCOMPLETE too, when ADI can tell (from
redumper's notes or from the computer), and the receipt says what it lacks. That happens only when
redumper (and on Linux, cdrdao), which copy every track, couldn't read the CD.

If nothing works, ADI leaves a **Problem report** folder with notes from every method, which helps
whoever is helping you.

## Floppy disks: USB drive or Greaseweazle?
A normal USB floppy drive can only read PC disks (DOS/Windows, 720 KB and 1.44 MB). Mac 400K/800K,
Apple II, Amiga, Commodore 64, Atari and copy-protected disks need a Greaseweazle, a small board
(about $30) that connects an old floppy drive to USB and reads the disk's magnetic signal directly.
If a Greaseweazle is plugged in, ADI uses it automatically. It tries drive A, then B, 0 and 1, so the
usual cable setups all work. If two drives both have disks in them, ADI reads the first one it finds
in that order without asking, so take out the disk you don't want read.

A Greaseweazle records the disk's raw signal and never needs to know its format, so nothing is lost
to a wrong guess. Afterwards ADI checks how much of it reads as sectors of a common format (PC, Amiga
or Mac) and puts that count in the receipt as a hint: many games lay out their disks their own way,
often to stop copying, so a low count doesn't always mean a bad read.

**40-track disks:** older 5¼-inch disks, such as 360 KB PC disks and most Commodore 64, Apple II and
Atari 8-bit disks, have 40 tracks or fewer, twice as far apart as on a 1.2 MB disk. To read one in a
1.2 MB (80-track) drive, tick the **40-track 5¼-inch disk** box under the button. It's there while a
Greaseweazle is plugged in. ADI expects an 80-track 5¼-inch drive (1.2 MB) or a 3½-inch drive.
Old 40-track drives aren't supported yet.

## How it reads disks
ADI tries the best method first and quietly falls back to the next if one fails. If one method only
partly works and a later one does better, it keeps both.

| | Mac | Windows | Linux |
|---|---|---|---|
| CD/DVD | redumper › ADI's copier › hdiutil | redumper › ADI's copier › ADI's copier through the CdRom device | redumper › cdrdao* › ADI's copier › ddrescue* › dd |
| Floppy, Zip, card | ADI's copier › hdiutil | ADI's copier (whole device) › ADI's copier (drive letter) | ADI's copier › ddrescue* › dd |
| Greaseweazle | drive A › B › 0 › 1 | same | same |

\* if installed. *ADI's copier* works like GNU ddrescue: a fast pass, then a slow pass over the bad
parts one sector at a time, then a few retries. For a CD known to have more than its data track, a
copier that reads only the data track is skipped once there's a copy with every track, or a copy of
the data track with nothing unreadable.

A damaged disk can take a long time. Once ADI has tried every sector, it spends at most 2 hours going
back over the ones that won't read. Then it keeps everything it has read, and the receipt says the
limit was reached.

ADI only ever offers removable disks: CDs, DVDs, floppies, Zip disks and memory cards (and, on
Windows and Linux, most USB sticks; a Mac counts those as external drives). It never touches the
computer's own disk or external hard drives.

## For developers
You need:

- Python 3.12 with Tk (python.org's Mac and Windows installers have it). On Linux, Tk may be a
  separate package: `python3-tk` for the system's own Python on Debian and Ubuntu. CI, which uses
  GitHub's ready-made Python, installs `libtk8.6`.
- git, because Greaseweazle's tools are installed straight from GitHub.

```bash
python -m pip install -r requirements-dev.txt   # exact versions of everything
python -m pytest                          # tests; no drives needed
ruff format --check . && ruff check .     # formatting and lint
python tools/typecheck.py                 # type checks, as Mac, Windows and Linux
zizmor .github/workflows                  # security of the GitHub workflow
python packaging/fetch_tools.py           # downloads redumper into vendor/
python ADI.py                             # runs the app
python -m PyInstaller --noconfirm packaging/adi.spec   # builds it into dist/
```

GitHub Actions runs those checks, then builds and self-tests all four downloads on every push;
pushing a tag like `v0.2` publishes them as a release. The version number lives in
`adi/__init__.py`. The icon, and the picture GitHub shows when the repo's link is shared, are drawn
by `packaging/make_icons.py`.

**Testing without drives:** on a Mac, `ADI_DEV_ALLOW_VIRTUAL=1` offers attached disk images
(`hdiutil attach -nomount floppy.img`) as if they were floppies; Windows and Linux ignore it.
`ADI_DEV_FAIL=rescue,hdiutil` makes those methods fail so you can watch the fallbacks;
`ADI_DEV_RETRY_LIMIT=60` gives up on unreadable parts after 60 seconds instead of 2 hours;
`ADI_DEV_AUTOCLICK=1` presses the button once at startup. `"<app>" --self-test OUT` checks a build.

**More:** [ARCHITECTURE.md](ARCHITECTURE.md) says how ADI works and why its odd parts are odd.
[SMOKE_TEST.md](SMOKE_TEST.md) lists what to try on real drives, which the tests can't.

## Licenses
ADI is free software under the GPL-3.0. It bundles redumper (GPL-3.0) and Greaseweazle's tools
(public domain); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
