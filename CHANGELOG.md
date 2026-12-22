# What's changed in ADI

## 0.2.0 (2026-12-21)

### What you'll notice
- **A Stop button**, small, under the progress bar.
- **What was read is kept.** If you click Stop, close the window, take the disk
  out, or something goes wrong partway, everything ADI had read is saved in a folder
  whose name ends in CANCELLED. Its receipt says what's missing. A Greaseweazle read
  is kept when you stop it (now on Windows too), and when it hangs on a Mac or Linux;
  when it fails, Greaseweazle's own software deletes what it read.
- **CDs with music tracks.** A copy of only a CD's data track is no longer called
  complete when the disc also has audio tracks, more tracks or more sessions. The
  copy with every track is kept as the main image, and the receipt says what the
  other lacks. Copies that couldn't do better are skipped, which saves time. A DVD
  is never judged this way.
- **A time limit on damaged disks.** Once it has tried every sector, ADI spends at most
  2 hours going back over the ones that won't read, where a badly scratched CD could have
  taken days. What it had read is kept, and the receipt says the limit was reached.
- **Time left.** The progress line says about how long the read has left.
- **Floppies through a Greaseweazle** are checked afterwards: the receipt says how
  many sectors decode, for the usual PC, Amiga and Mac formats.
- **40-track 5¼-inch disks**: a box under the button, there while a Greaseweazle is
  plugged in, reads them in an 80-track drive.
- **SHA-256** is in every file's checksums.
- **A disk another app is using.** ADI waits quietly for the computer to let go of
  the disk, takes it over from the system's own helpers (Spotlight, Quick Look,
  indexers) without asking, and asks only when a real app is using it: Image anyway,
  Try again or Cancel. Before, a Mac took the disk without a word. Windows now locks
  the whole disk while it's read, and Linux switches it to read-only rather than force it.
  A Mac checking a disk that was taken out without ejecting is waited for. The
  receipt says how ADI got the disk.
- **Your computer keeps off the disk while ADI works.** It can't open, check or repair
  the disk you picked until ADI is done. Other disks aren't affected.
- **The Windows download is a zip**, and the Linux one holds a folder: unpack it and keep
  the folder together. ADI no longer unpacks itself to a temporary folder at every start.
- ADI won't image the disk it's running from.
- **Clearer messages** when a failure isn't the disk's fault (Greaseweazle
  firmware, no free space, no permission), when there's no way to read a kind of
  disk, and when the disk in the drive isn't the one you picked. An empty USB floppy
  drive on Linux is called a floppy drive.
- **The receipt** says what a flux read does and doesn't tell you, records which
  Greaseweazle software and hardware did the reading, and calls ADI's copier by one
  name.

### Fixes
- The finished folder is moved into Downloads so that it appears whole or not at
  all, and the window doesn't freeze while it's moved.
- The window lets in only its own worker, once, and moves only a folder that worker
  could have made.
- A tool that hangs is stopped, gently first.
- Images are saved to the disk before their checksums are worked out.
- What redumper left unread is counted, not what its first pass started with, or
  what its second pass got back.
- A Mac disk that isn't ejected is mounted again, if it was mounted before.
- On Windows, a disk's size is never guessed.
- On Windows, a copy of only one of a disk's partitions is no longer called complete,
  and every partition is locked while the disk is read, not only the one with the
  drive letter you picked.
- A different disk put in the drive after you picked one isn't imaged.
- System tools started from the Linux app work.
- ADI keeps a log, so failures can be looked into.

### Behind the scenes
- Every dependency and GitHub Action is pinned to an exact version.
- From 21 tests to 372, plus formatting, lint and type checks in CI. Each build
  checks it can decode a floppy.
- New: ARCHITECTURE.md (how ADI works) and SMOKE_TEST.md (what to try on real
  drives).

## 0.1.1 (2026-12-05)
- **Macs:** redumper could fail to start, and ADI then quietly made a data-only
  copy that lost a CD's audio tracks. Fixed.
- **Windows:** the "Windows will ask… click Yes" message now comes before the
  prompt, not after it's answered.
- A drive that takes a couple of seconds to spin up is no longer taken for a disk
  that was taken out.
- Linux: an empty CD drive is recognised as empty.
- ADI's copier names a raw CD copy `.bin`, not `.iso`.
- A worker connecting right after a second click is no longer turned away.

## 0.1 (2026-12-02)
- One button that makes a full image of a disk, for Mac, Windows and Linux: CDs
  and DVDs, floppies, Zip disks, memory cards, and floppies through a Greaseweazle.
  The image goes in Downloads with a receipt and checksums. If one way of reading
  fails, ADI tries the next, and a partial read is kept and marked INCOMPLETE.
