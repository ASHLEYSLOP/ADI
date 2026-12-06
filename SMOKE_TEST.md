# Smoke test: what to try on real drives

The automated tests run without drives. Some of what ADI does can only be checked
with real drives and real disks, some of them damaged. This list says what to try,
what should happen, and what to write down.

When something turns out differently, keep the folder ADI made and the window's
log, and open an issue saying which drive, disk and computer it was.

- The window's log: `~/Library/Logs/ADI` on a Mac, `%LOCALAPPDATA%\ADI\Logs` on
  Windows, `~/.local/state/adi` on Linux.
- The imaging process keeps its own log only in a problem report. After a
  successful read it's deleted, so these checks go by what the window and the
  receipt say.
- To make a method fail so the next one runs, start ADI from a terminal with
  `ADI_DEV_FAIL` set to its name, e.g. `ADI_DEV_FAIL=redumper`. Names: `redumper`,
  `rescue` (ADI's copier), `hdiutil`, `cdrdao`, `ddrescue`, `dd`.

## Limits that are guesses

A tool that prints nothing for this long counts as stuck and is stopped. A drive
going over a bad spot again and again can be silent for minutes, so a limit that's
too short gives up on disks that would have read. One that's too long leaves you
waiting on a drive that has hung.

| What | Limit now | Set in |
| --- | --- | --- |
| Any tool | 10 minutes | `QUIET_LIMIT`, adi/methods.py |
| redumper | 20 minutes | `Redumper.quiet_limit`, adi/methods.py |
| Greaseweazle | 2 minutes | `GreaseweazleRead.quiet_limit`, adi/methods.py |
| The window, after Stop | 60 seconds | `QUIET_WHILE_STOPPING`, adi/gui.py |

- [ ] Read a badly scratched CD. Write down the longest time the percentage stood
      still, and the drive.
- [ ] Read a damaged floppy with the copier (a USB floppy drive) and the same disk
      with a Greaseweazle. Write down the longest pauses.
- [ ] Unplug a Greaseweazle partway through a read. ADI should give up within about
      2 minutes and keep what was read.

## CDs with audio tracks (ADI-001, ADI-006)

ADI's copier, hdiutil, ddrescue and dd copy only a CD's data track. When the disc
has more, ADI finds out from redumper's .cue or, without one, by asking the system:
`drutil status` on a Mac, the CD table-of-contents calls on Linux and Windows. None
of those system calls has been tried on a real drive yet.

Use a game CD that also has CD audio tracks.

- [ ] Read it normally. redumper's copy should be the image, with a .cue. The
      copier should be missing from "Methods tried" or marked "skipped".
- [ ] Read it with `ADI_DEV_FAIL=redumper`. The folder's name should end in
      INCOMPLETE, and the receipt should say "The disc also has N audio tracks,
      which this copy doesn't have." on Windows and Linux. A Mac can't tell audio
      tracks apart, so there it should say "The disc has N tracks, and this copy
      has only the first." Check N against the CD's track list.
- [ ] Do the same with a data-only CD and with a DVD. Neither should say
      INCOMPLETE.
- [ ] If you have one, read an Enhanced CD (a music CD with a data part) with
      `ADI_DEV_FAIL=redumper`. Its receipt should say "The disc has more than one
      session".

## redumper's error lines

ADI reads redumper's progress line, like
`[ 45%] LBA: 1234/330000, errors: { SCSI: 0, C2: 12 }`, and its summary, with lines
like `  C2: 4816 samples`. Neither format has been checked against a real damaged
disc. If they're different, "Some parts are hard to read" won't show, and the
receipt's count of bad sectors will be wrong.

- [ ] Read a damaged CD. ADI keeps what redumper prints only in a problem report, so
      look in the folder for a .log file of redumper's own. If there isn't one, run
      redumper on the same disc from a terminal. Check its lines look like those,
      and if they don't, attach them to an issue.

## Stopping, and taking the disk out (ADI-002)

- [ ] Click Stop (under the progress bar) partway through a CD, a USB floppy or Zip
      disk, and a Greaseweazle read. Each time the window should say "Stopping… I'll
      save what I've read so far." and then "Stopped. I saved what I'd read so far…",
      and the folder's name should end in CANCELLED. Its receipt should say what's
      missing.
- [ ] Do it once more by closing the window instead. It should ask first, then close
      once what was read is saved.
- [ ] On every system, the Greaseweazle's CANCELLED folder should have an .scp with
      the tracks read so far, and the receipt should say "Every track after cylinder
      X, side Y." The drive's motor should stop. Windows has no Ctrl-C for a program
      without a window, so there ADI tells Greaseweazle to stop another way, which
      only the automated tests have tried.
- [ ] Take a disk out of a USB floppy drive partway through. The window should say
      "The disk was taken out before I finished", and the folder should keep what
      was read.
- [ ] Write down how long each took from Stop to the message. Stopping the tool
      takes up to about 10 seconds; after that, saving takes about as long as
      working out the checksums of what was read.

## The floppy check

After a Greaseweazle read, ADI decodes the saved .scp to count readable sectors,
trying the usual formats. It has only been tried on disks made by Greaseweazle's
own software.

- [ ] Read a good 1.44 MB PC disk. The receipt should say "Decoded: All 2,880
      sectors, reading it as a 1.44 MB PC-style disk".
- [ ] Do the same with a 720 KB PC disk, an Amiga disk and an 800 KB Mac disk, if
      you have them. Each should name the right kind of disk.
- [ ] Read a copy-protected game disk. Write down what Decoded says and whether it
      reads as alarming.
- [ ] Write down how long "Checking what was read…" took, and on which computer.

## 40-track disks

The "40-track 5¼-inch disk" box makes the drive step twice per track, reading
cylinders 0-39 of a 40-track disk in an 80-track (1.2 MB) drive.

- [ ] With a Greaseweazle plugged in, the box should be under the button, unticked.
      Unplug it and click Make Image: the box should go.
- [ ] Read a 360 KB PC disk in a 1.2 MB drive with the box ticked. The receipt's Image
      line should say "cylinders 0-39 of a 40-track disk", and Decoded should say
      "All 720 sectors, reading it as a 360 KB PC-style disk". A 1.2 MB drive spins at
      360 rpm, not the 300 of a 360 KB drive, and the check has only been tried on
      images made for 300 rpm, so write down what it says.
- [ ] Read a Commodore 64 or Apple II disk the same way. Decoded should say "None of
      the usual formats fit". Check the .scp opens in a tool that knows the format.
- [ ] If you have an old 40-track drive, read a 360 KB disk in it with the box
      unticked, and write down what happens: ADI asks it for 82 cylinders, more than
      it has.

## The time left

- [ ] For a CD, a USB floppy and a Greaseweazle read, write down the time left the
      window gave at about 25%, and how long the rest really took. ADI's copier
      keeps the last tenth of its bar for going over bad parts again, so on a clean
      disk its estimate runs about 10% long.

## Picking the disk

- [ ] Pick a disk, then swap it for another of the same kind before clicking Make
      Image. ADI should say "The disk in the drive isn't the one you picked, so I
      left it alone."
- [ ] With two drives that both have disks in, check ADI reads the one you picked.

## Windows

- [ ] Read a Zip disk, a USB stick and a USB floppy. None should stop with "could
      not tell exactly how big".
- [ ] ADI doesn't lock a disk on Windows while reading it. Read the same Zip disk
      twice, once with an Explorer window open on it. The SHA-256 of the two images
      (in the receipts) should match.

## Linux, the built app

The built app sets up its own libraries, and programs it starts from the system must
not use them.

- [ ] In the built app, check the drive list appears (it comes from `lsblk`), the
      finished folder opens (`xdg-open`), and a CD reads with redumper.
