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

## What has never run on real hardware

These were built and tested with stand-ins and disk images only, so start with them:

- **Keeping the computer off the disk while ADI works** (Mac, Linux). GitHub's machines try
  it on disk images. Never on a real drive, a CD, or a disk put in by hand.
- **Naming the app that has a disk open, and locking every partition** (Windows). GitHub's
  machines try both on a disk image with two partitions. Never on a card, a Zip disk or a
  floppy, nor on anyone's own Windows with its usual programs running.
- **Calling a copy of one partition incomplete** (Windows). The sizes were checked on that
  disk image; the whole path, in the app, never.
- **The time limit on damaged disks.** Never with a damaged disk, and never with redumper,
  cdrdao or ddrescue: only with stand-ins for them.
- **What redumper couldn't read, in the receipt.** Worked out from redumper's source code,
  never from a real damaged disc.
- **The Windows and Linux apps as a folder.** They start and pass their self-test on GitHub's
  machines. Never used there to read a disk, nor started by hand.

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

ADI also spends at most 2 hours on the parts of a disk that won't read (`RETRY_LIMIT`,
adi/rescue.py). To try that without the wait, start ADI from a terminal with
`ADI_DEV_RETRY_LIMIT` set to a number of seconds, e.g. `ADI_DEV_RETRY_LIMIT=60`.

- [ ] Read a badly scratched CD with the limit at 60. redumper should stop soon after
      its first pass, the folder should have an image (INCOMPLETE), and the receipt a
      "Time limit:" line. Do it on Windows too: redumper is ended outright there. Then
      read it with the usual limit, and write down how long it took and how much more
      it got back.
- [ ] Read a badly scratched CD. Write down the longest time the percentage stood
      still, and the drive.
- [ ] Read a damaged floppy with the copier (a USB floppy drive) and the same disk
      with a Greaseweazle. Write down the longest pauses.
- [ ] Unplug a Greaseweazle partway through a read. Greaseweazle's software deletes
      what it read when that happens, so ADI should say the read failed, at once,
      and not hang.
- [ ] Make a Greaseweazle read hang (take the power from the drive but leave the
      Greaseweazle plugged in). Write down whether gw fails at once or goes quiet.
      If it goes quiet, ADI should stop it within about 2 minutes and, on a Mac or
      Linux, keep the tracks read. On Windows they're expected to be lost.

## CDs with audio tracks (ADI-001, ADI-006)

ADI's copier, hdiutil, ddrescue and dd copy only a CD's data track. When the disc
has more, ADI finds out from redumper's .cue or, without one, by asking the system:
`drutil status` on a Mac, the CD table-of-contents calls on Linux and Windows. None
of those system calls has been tried on a real drive yet.

Use a game CD that also has CD audio tracks.

- [ ] Read it normally. redumper's copy should be the image, with a .cue. The
      copier should be missing from "Methods tried" or marked "skipped".
- [ ] Read it with `ADI_DEV_FAIL=redumper` (on Linux `ADI_DEV_FAIL=redumper,cdrdao`,
      since cdrdao copies every track too). The folder's name should end in
      INCOMPLETE, and the receipt should say "The disc also has N audio tracks,
      which this copy doesn't have." on Windows and Linux. A Mac can't tell audio
      tracks apart, so there it should say "The disc has N tracks, and this copy
      has only one of them." Check N against the CD's track list.
- [ ] Do the same with a data-only CD, a pressed DVD and a DVD±R burned in more
      than one session. None should say INCOMPLETE. On Linux, note whether
      `udevadm info --query=property --name=/dev/sr0` lists ID_CDROM_MEDIA_DVD
      lines for the DVDs: ADI goes by them.
- [ ] If you have one, read an Enhanced CD (a music CD with a data part) with
      `ADI_DEV_FAIL=redumper`. Its receipt should say "The disc has more than one
      session".
- [ ] On a Mac, read the CD with audio tracks with `ADI_DEV_FAIL=redumper`. If ADI's
      copier made a .bin, compare its size with the disc's sectors × 2352 (from
      `diskutil info`): if it has every track, a data-track-only verdict is wrong
      for it (ARCHITECTURE.md, "CDs with more than a data track").
- [ ] On a Mac with two CD or DVD drives (an external one too), put a disc in each
      and read the CD with audio tracks from the second drive, with
      `ADI_DEV_FAIL=redumper`. The receipt should give that disc's tracks, not the
      other's. Keep the output of `drutil status`: ADI's tests assume its layout.

## redumper's error lines

ADI reads redumper's progress line, like
`[ 45%] LBA: 1234/330000, errors: { SCSIs: 0, C2s: 12 }`, and its summaries:
`media errors:` after the first pass and `correction statistics:` (how much it got
back) after each later one, with lines like `  C2: 4816 samples`. The formats come from
redumper's source, and haven't been checked against a real damaged disc. If they're
different, "Some parts are hard to read" won't show, and the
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
      only the automated tests have tried, and never in the built app.
- [ ] On Windows, in the built app (ADI.exe, which starts a second copy of itself to
      read): stop a Greaseweazle read, check the .scp was kept, then click Make Image
      again at once. The new read should start, so the old one has let go of the COM
      port, and Task Manager shouldn't show an ADI process left over from it.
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
      Unplug it: the box should go within a few seconds. Plug it back in with ADI
      open: the box should come back within a few seconds, before you click.
- [ ] Read a 360 KB PC disk in a 1.2 MB drive with the box ticked. The receipt's Image
      line should say "cylinders 0-39 of a 40-track disk", and Decoded should say
      "All 720 sectors, reading it as a 360 KB PC-style disk". A 1.2 MB drive spins at
      360 rpm, not the 300 of a 360 KB drive, and the check has only been tried on
      images made for 300 rpm, so write down what it says.
- [ ] Read a Commodore 64 or Apple II disk the same way. Decoded should say "None of
      the usual formats fit". Check the .scp opens in a tool that knows the format.
- [ ] Read a 720 KB disk with the box unticked, best one with bad tracks near the
      middle. Decoded should name a 720 KB disk, never a 360 KB one.
- [ ] If you have an old 40-track drive, read a 360 KB disk in it with the box
      unticked, and write down what happens: ADI asks it for 82 cylinders, more than
      it has.

## The time left

- [ ] For a CD, a USB floppy and a Greaseweazle read, write down the time left the
      window gave at about 25%, and how long the rest really took. ADI's copier
      keeps the last tenth of its bar for going over bad parts again, so on a clean
      disk its estimate runs long: about 15% at 25% done, twice the real time near
      the end.

## Getting the disk to itself (Q5)

Before reading, ADI asks the system to let go of the disk (adi/access.py). It waits
quietly (cards 30 s, floppies 60 s, Zip disks 90 s), then takes the disk from the
system's own helpers without asking, and asks only about a real app: "Image anyway",
"Try again" or "Cancel". On Windows it locks the disk rather than unmounting it, and
"Image anyway" reads it as it is. The receipt's "Disk access:" line says what happened.

None of this has been tried on real drives. Try it on as many of these as you can:
macOS 14, 15, 26 and 27; Windows 10 22H2 and Windows 11 24H2 and 25H2; Ubuntu 24.04
(GNOME), Fedora or Kubuntu (KDE), and a Linux with no desktop. For each run, write
down the "Disk access:" line, whether ADI asked, how long it took to get the disk,
and the image's SHA-256.

The main target: **20 insert-and-image runs per drive, with no apps open, and not a
single question.**

- [ ] **No apps open** (20 runs per drive): put the disk in, wait for it to appear,
      click Make Image. Do it at once, and again after 2, 10 and 60 seconds. ADI
      should never ask. Write down any "taken from…" lines (Spotlight, Defender,
      Explorer and thumbnail makers are the usual ones).
- [ ] **A file browser on the disk**: a Finder, Explorer or Files window open at the
      disk's top, then in a folder of pictures, then with a preview open and closed.
      ADI shouldn't ask about Finder browsing, Quick Look, Explorer or Files.
- [ ] **A Finder window while Spotlight indexes** (Mac): put in a disk with lots of
      files, open it in Finder at once, and click Make Image while Spotlight is still
      indexing it. ADI shouldn't ask; the receipt should say "taken from Spotlight".
- [ ] **A terminal in the disk**: `cd` into the disk in Terminal (or a Linux
      terminal). ADI should ask "Terminal is using this disk (a window's current
      folder is on it)." Check Try again works after you `cd` away, and that the
      question goes away by itself within about 2 s if you `cd` away without
      clicking.
- [ ] **A file open in an app** (TextEdit, gedit; on Windows, Word or a music player:
      Notepad doesn't keep its file open): ADI should name the app. Image anyway should
      work, and the receipt should say "when you chose Image anyway".
- [ ] **What the system's helpers hold** (Mac): put in a card or Zip with lots of
      files, wait a minute, then run `sudo lsof -F pcan +f -- /Volumes/<its name>`
      and keep the output. ADI takes over the helpers in it (Spotlight's
      `mds_stores` writing its index, say) without asking; note any it doesn't know.
- [ ] **Something writing to the disk** (a big copy onto it): ADI must ask, never take
      it silently. On Linux and Windows, Image anyway should read it as it is and say
      "kept it in use".
- [ ] **Photo imports and backups**: Photos, Image Capture or Lightroom importing a
      camera card; OneDrive or Dropbox camera upload; an antivirus; a backup app. Write
      down what ADI says each one is. ADI shouldn't ask about a virus scanner: on Windows
      it knows the common ones by name (`HELPERS`, adi/access.py), so note any it doesn't.
- [ ] **A slow app** (Mac): an app that takes a while to agree to an unmount. ADI
      should wait, not ask.
- [ ] **A disk macOS is checking** (Mac): take a FAT floppy or card out without
      ejecting, then put it back and click Make Image straight away. The window should
      say "macOS is checking the disk…" until the check ends. (Up to macOS 15 ADI
      sees an `fsck` process for the disk; from macOS 26 FSKit does the check, and
      ADI asks Disk Arbitration. A small card's check can take under a second, so
      the line may only flash.)
- [ ] **Kept from mounting** (Mac, Linux): while ADI reads a card or Zip disk, try to mount
      it (Disk Utility, or your file browser). It should refuse, other disks should still
      mount, and this one should mount again once ADI is done. On a Mac, note any message
      macOS puts up. Then end ADI's worker partway through (Activity Monitor or `kill -9`)
      and check the disk mounts again.
- [ ] **A FAT disk that needs repair** (Mac): take a floppy or card out without ejecting it,
      put it back, and click Make Image at once. Its SHA-256 should match an image made with
      the disk write-protected, if macOS hadn't started its check yet.
- [ ] **Not busy at all**: a disk that's already unmounted, a partitioned Zip or card,
      and a disk with an odd format (Amiga, Atari, unformatted) that never mounts.
      None should be called busy.
- [ ] **Read errors** (Mac): a damaged floppy or Zip disk. If macOS can't let go
      because of read errors, ADI shouldn't ask, and the receipt should say "macOS
      wouldn't let go, possibly because of read errors; read anyway".
- [ ] **A disk image on the disk, attached** (`hdiutil attach`, `losetup`,
      Mount-DiskImage). Write down what ADI says.
- [ ] **Linux, read-only instead of forced**: with only Files open on the disk, the
      receipt should say "switched to read-only…", the image should match one made
      with the disk write-protected, and afterwards the disk should be writable again.
- [ ] **Linux, a Flatpak app or a service** with the disk open. Write down what ADI
      says.
- [ ] **Windows, the lock**: how often the first try fails (expected), how long
      Explorer holds on in 24H2 and 25H2, and that the receipt says "locked…". With
      `ADI_DEV_FAIL=rescue` set, the drive-letter copy must still read: it reads
      through the lock.
- [ ] **Windows, a card with two partitions**: while ADI reads it, neither drive letter
      should open. With `ADI_DEV_FAIL=rescue` set, the drive-letter copy should be
      INCOMPLETE and say it's only the disk's one partition.
- [ ] **CDs**: on a Mac, an audio CD while Music opens it: redumper should still
      read it, and the receipt should say "taken… (a disc can't be changed)". On
      Linux, check redumper and cdrdao read a disc that stayed mounted. On Windows, a
      disc is never locked.
- [ ] **Write-protected disks** stay mounted: "read while mounted read-only" (or
      "read as it was, not mounted" for one the system can't mount).
- [ ] **Unplug the drive** while ADI is waiting, and while the question is open. ADI
      should end cleanly, with no hang.
- [ ] **ADI on the disk**: copy ADI onto a card, run it from there, and pick that
      card. ADI should say it's running from that disk. On Windows, do it with ADI on the
      card's other partition too.

## Picking the disk

- [ ] Pick a disk, then swap it for another of the same kind before clicking Make
      Image. ADI should say "The disk in the drive isn't the one you picked, so I
      left it alone."
- [ ] With two drives that both have disks in, check ADI reads the one you picked.

## Windows

- [ ] Read a Zip disk, a USB stick and a USB floppy. None should stop with "could
      not tell exactly how big".
- [ ] Read the same Zip disk twice, once with an Explorer window open on it. The
      SHA-256 of the two images (in the receipts) should match.

## Linux, the built app

The built app sets up its own libraries, and programs it starts from the system must
not use them.

- [ ] In the built app, check the drive list appears (it comes from `lsblk`), the
      finished folder opens (`xdg-open`), and a CD reads with redumper.
