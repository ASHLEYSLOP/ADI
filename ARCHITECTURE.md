# How ADI works

For whoever changes ADI next. What each part does, how a job goes from the click to
a folder in Downloads, and the parts that look odd on purpose. Where the reason for
something isn't recorded, this says so rather than guess.

## One program, four roles

The built app is one program. Run again with a first argument, it plays another part
(`adi/main.py`; `common.self_command()` gives the command line for it):

| Argument | Role |
| --- | --- |
| (none) | the window (`adi/gui.py`) |
| `--worker …` | the imaging process, started by the window, with admin rights where needed (`adi/worker.py`) |
| `--gw LOG …` | Greaseweazle's own `gw` tool, with its output going to the file LOG |
| `--self-test OUT` | checks the build has everything it needs; CI runs it on every build (`adi/selftest.py`) |

## The parts

| Module | What it does |
| --- | --- |
| `gui.py` | The window: one button and a line of plain words. Finds disks, starts the worker, shows its progress, and moves the finished folder into Downloads. |
| `elevate.py` | Starts the worker with admin rights: the Mac password dialog (osascript), the Windows "Do you want to allow…" prompt (UAC), or Linux's pkexec. |
| `worker.py` | Runs a job: checks the disk, tries the methods, builds the folder, ejects the disk. |
| `devices.py` | Finds disks (only removable ones, never a computer's own disk or an external hard drive), and ejects them after. |
| `access.py` | Gets the disk to ADI alone before reading it, without a false "busy": waits, sorts what holds it, asks only about real apps. |
| `methods.py` | The ways to read a disk, and the order they're tried in. |
| `rescue.py` | ADI's own copier: a fast pass in big chunks, then the failed chunks one sector at a time, then a few more tries at each sector still unread. |
| `rawdev.py`, `winapi.py`, `macapi.py` | Opening a whole drive for raw, read-only reading; the Windows and Mac system calls, written with ctypes. |
| `disc.py` | Whether a CD has more than its data track (audio tracks, more tracks, more sessions). |
| `floppy.py` | How much of a floppy's flux image decodes to sectors. |
| `receipt.py` | The "About this image.txt" saved with every image: what, when, how, what's missing, checksums. |
| `common.py` | What every part shares: the platform flags, the `Target` record for a disk, `Status`, names and paths. |
| `logs.py` | Where log files go. |

## A job, from the click to the folder

1. **The window finds disks** (`devices.scan`) and the person picks one.
2. **It starts the worker** (`gui.start`, `elevate.launch_worker`). It makes a
   one-time token and passes the worker the disk, the port it listens on, the
   token and, on Mac and Linux, the person's user and group ids. A Greaseweazle
   needs no admin rights, except on Linux.
3. **The worker connects back** to the window on 127.0.0.1 and says the token
   (`worker.Link`). The window lets in one connection per token, once
   (`gui.Channel`). From then on the worker sends progress and the result as JSON
   lines, and the window can say "cancel".
4. **The worker checks the disk** in the drive is still the one picked
   (`devices.revalidate`), makes a private work folder `ADI-xxxx`
   (`worker.make_work_dir`) and gets the disk to itself (`devices.prepare`, which
   is `access.get`): see "Getting the disk" below.
5. **It tries the methods** in order (`worker.orchestrate`), each in its own folder
   under `_attempts`, and stops at the first complete copy. On a CD known to have
   more than its data track, a method that copies only the data track is skipped
   once there's a copy with every track, or a data-track copy with nothing
   unreadable (`worker.cant_do_better`).
6. **It builds the folder** (`worker.finalize`). The best copy's files go in the
   folder; other partial copies go in "Other attempts"; the receipt is written.
   If nothing could be read, it's a problem report with the logs instead.
7. **It ejects the disk** (unless the job was stopped), gives the folder to the
   person who's signed in (`worker.hand_over`: the worker may be root), and sends
   "done" with the folder's name.
8. **The window moves the folder** into Downloads, or `~/Disk Images` if it isn't
   allowed there (`gui.place`). It first checks the name is a plain folder name and
   the folder is one its worker could have made (on Mac and Linux, that it belongs
   to the person). It renames the folder into place. If that's on another drive,
   it copies it under a hidden `.<name>.partial` name first and renames that at the
   end, so the folder appears whole or not at all.

The worker never writes anywhere but its work folder. Only the window, running as
the person, puts anything in their folders.

## The methods

`methods.chain_for` gives the order for each kind of disk:

| Disk | Methods, best first |
| --- | --- |
| CD or DVD | redumper; cdrdao (Linux); ADI's copier, then on Windows again through a second device path; hdiutil (Mac); ddrescue and dd (Linux) |
| Floppy, Zip, memory card… | ADI's copier, with Windows' second path as above; hdiutil (Mac); ddrescue and dd (Linux) |
| Floppy through a Greaseweazle | Greaseweazle, drive A, B, 0 and 1 (the usual cable setups) |

Each method returns an `Outcome` whose `Status` is complete, partial (some parts
unreadable, filled with zeros or missing) or failed. The best copy
(`worker.best_of`) is the complete one, or else a partial one not known to lack
tracks (`Outcome.lacks_tracks`) over one that is, then the one with the fewest bad
bytes. A data-track copy, stopped or not, is judged before it's ranked.

Outside tools run through `methods.run_tool`: their output goes to a log and is
read for progress. A tool that prints nothing for longer than its quiet limit
counts as stuck and is stopped, with Ctrl-C first, then firmly (`methods.stop`).
The limits are guesses still to be measured (SMOKE_TEST.md).

A drive can take many seconds to give up on each bad sector, so a job spends at most
2 hours on them (`rescue.RETRY_LIMIT`, ADI-006). One `RetryClock` per job adds up the time
its methods spend going over the unread parts (redumper's REFINE step, the retries of ADI's
copier and ddrescue), and all of any later method once there's a copy with parts missing.
With no copy yet, a first pass isn't limited, however long it takes, nor is trying each
sector in the parts it skipped once: that's what gets the most back, and the good sectors
next to a bad one would be lost without it. At the limit the method stops as it does
for Stop, what it read is kept, the methods left are skipped, and the receipt has a "Time
limit:" line. redumper's image is then made with a forced split, and is never called
complete.

## When a job ends early

If anything was read, it's kept (`worker.run_job`):

- **Stop**, or closing the window: the method stops its tool, and its `stopped()`
  says what's missing. The folder's name ends in CANCELLED.
- **The disk is taken out**, or the drive stops answering: the same, except for a
  Greaseweazle read. gw (v1.23, `Image.__exit__`) keeps its .scp only on success or
  Ctrl-C and deletes it on any other error, so a disk taken out ("No Index") or a
  Greaseweazle unplugged leaves nothing to keep. A read that hangs is stopped with
  Ctrl-C after `quiet_limit` and keeps its tracks on a Mac or Linux. On Windows the
  stop (`main.stop_on_input`) lands only when gw's Python runs again, and gw waits
  on its serial port with no timeout, so a hung read is ended outright 5 s later
  and nothing is kept.
- **Something goes wrong late**: `worker.finish_after_error` builds what it can.
  If even that fails, the window is told where the work folder is.

The receipt then says why it ended and what's missing.

## Getting the disk

Another program using the disk could change it while it's read, so ADI asks the
system to let go of it first. ADI only reads, so taking a disk over can't harm the
disk, but it can lose what another app was saving to it. Ashley's design (audit Q5),
in `access.py`:

- A disk that can't be written (a CD or DVD, a write-protected disk) is read where
  it is. On a Mac a disc is let go of or taken at once, because redumper needs it to
  itself there; on Linux it's unmounted once if it can be, as before.
- Otherwise the system is asked again and again, quietly, for 30 s (cards), 60 s
  (floppies) or 90 s (Zip disks), with "Waiting for … to let go of the disk…" in the
  window. On a Mac each try may take 15-30 s (an app gets 10 s to agree), and while
  macOS checks the disk ADI waits: up to macOS 15 that's an `fsck` process for it,
  and from macOS 26 FSKit does it inside its own process, so ADI asks Disk
  Arbitration whether it's repairing any of the disk's volumes (`mac_repairing`).
- Then what still holds it is sorted (`judge`): nobody, the system or a read error,
  and the system's helpers (Spotlight, Quick Look, file browsers, indexers) are
  taken over without asking, even while they write their own files (Spotlight's
  index). A real app, or a file manager that's writing (someone copying files
  onto the disk), gets one question
  (`Job.ask_busy`, shown by `gui.show_question`): Image anyway, Try again or
  Cancel. The worker tries again every 2 s while it's open, and takes it away
  (`busy_over`) if the app lets go.
- "Busy" never stops ADI. The receipt's "Disk access:" line says what happened, and
  `Access.finish` puts things back afterwards.
- Until then the system can't mount the disk again, so it can't check it, repair it or
  otherwise write to it (`guard`). Only the picked disk is kept, and only by the worker
  process itself, so nothing is left behind however it ends. If that fails, ADI reads the
  disk as before and the "Disk access:" line says so.

Each system does it its own way:

- **Mac** (`MacDisk`): `diskutil unmountDisk`, read for "dissented by PID n (path)"
  and the parent (a shell's terminal app). "Already unmounted" counts as done.
  diskutil names only one holder, so before taking over ADI lists all of them
  (`volume_users`, libproc's `proc_listpidspath`, the check Disk Arbitration makes),
  which leaves out a Finder window open on the disk: it only watches, and doesn't
  hold the disk. `lsof` adds which of them are writing.
  Taking over is `diskutil unmountDisk force`. From before the first try, for a CD or
  DVD too, `macapi.MountBlock` answers no when Disk Arbitration asks whether something
  on the picked drive may be mounted, which comes before macOS checks or repairs it. The
  drive is told by its device path, which its partitions and APFS volumes share. The
  disk is mounted again afterwards only if it's still in, and it was mounted before ADI
  asked for it or macOS was checking it to mount it (an Amiga or unformatted floppy never
  is).
- **Windows** (`WinDisk`): a lock on every volume on the disk (`DiskLock`,
  `winapi.VolumeLock`), with a drive letter or not, as the whole device may be read. It's
  tried every 0.1 s and held until the image is made. Windows refuses the first try on
  purpose. If the lock doesn't come, `winapi.volume_users` says what has the disk
  open, by going through every open file on the computer as Rufus does: Windows has no
  simpler way that's right. A blocked pipe never says what it is, so those are left out
  by the access they have, and anything else that doesn't answer is skipped, by later
  searches too (`STUCK`), as each leaves a thread waiting. ADI never forces here: after Image anyway, the disk is read as it is, still in use. A locked
  volume can't be opened again even by ADI, so the drive-letter copy reads through a copy
  of the lock's handle (`winapi.copy_of_lock`).
- **Linux** (`LinuxDisk`): every mount of the disk and its partitions (from
  `/proc/self/mountinfo`), unmounted with `umount2`, never lazily. What holds it
  comes from `/proc`. Taking over means switching it to read-only, which works while
  only readers have it open, and is undone afterwards. Once it's unmounted, ADI holds it
  open with `O_EXCL` (`hold_disk`), and Linux then refuses to mount it or a partition on
  it. A udev rule would do that too, but it's a file that would outlive a worker that's
  killed. A disc isn't held: cdrdao asks for it to itself.

ADI won't image the disk it's running from (`access.runs_from`), whichever of its partitions
ADI is on.

Not done yet, each a separate change:

- A Mac still checks, and may repair, a disk when it's put in, before you click Make
  Image: ADI keeps the system off a disk only while it's working on it.
- If the window has to end a worker that's gone quiet while closing
  (`gui.close_if_stuck`), the disk isn't put back: a Linux disk stays read-only and
  a Mac disk unmounted until it's taken out. Cancel and Stop do put it back.

## CDs with more than a data track

ADI's copier, hdiutil, ddrescue and dd read a CD through the system, which hands out
only its data track. A copy of that is complete only if the disc has nothing more.
`disc.py` finds out from redumper's .cue or, without one, from the system: `drutil
status` on a Mac, the table-of-contents calls on Linux and Windows. Only evidence of
more counts. If nothing says, the copy is taken as complete. Only a CD's layout is
read: a DVD or BD (drutil's Type, udev's `ID_CDROM_MEDIA_*`, the drive's MMC
profile on Windows) is taken as whole.

On a Mac, ADI's copier reads the whole disc (`/dev/rdiskN`), and if the drive hands
out 2352-byte sectors it saves a .bin, which may hold the audio tracks too. It's
still judged as a data-track copy: being wrong that way calls a full copy
INCOMPLETE, which is safer than calling a copy without its audio complete, and a
.bin without a .cue has lost where the tracks begin anyway. SMOKE_TEST.md checks
it.

## Floppies through a Greaseweazle

Greaseweazle reads raw magnetic flux, every bit in any format: 82 cylinders, both
sides, 3 revolutions a track, saved as .scp. ADI never tells it a format, so a
wrong guess can't lose anything. It runs as the `--gw` role in its own process, so
it can be stopped on its own, and its output goes to a log file because the built
app has no console. Stopped with Ctrl-C, gw saves the tracks it has read and turns
the drive off. Windows has no Ctrl-C for a program without a window, so the worker
starts the role with a pipe on its input and, on Windows, writes a line to it; the
role takes that as Ctrl-C (`main.stop_on_input`). The pipe closing, when the worker
ends, does the same, so gw isn't left reading on its own.

The "40-track 5¼-inch disk" box adds `step=2` to the tracks gw reads, for a 40-track
disk in an 80-track drive, and reads only cylinders 0-39. The window shows it only
while a Greaseweazle is plugged in (it looks every 2 s while idle, and on Make
Image), and passes it to the worker in the disk's `Target.extra`.

Afterwards `floppy.check` decodes the saved image with the usual formats to count
readable sectors, for the receipt.

## The parts that look odd on purpose

- **One program, run again in other roles.** The built app is a single program,
  so the worker and gw are that program run again.
- **A socket on 127.0.0.1, with a token.** The worker runs as a different user
  (the administrator), started through the system's own admin prompt. How the
  window and worker were to talk isn't recorded. What's known: UAC's way of
  starting a program as administrator can't connect it to the window's pipes,
  and both ends can reach a local socket. The token is on the worker's command
  line, where other programs can read it, so a token lets in one connection,
  once, and the window moves only a folder its worker could have made.
- **A copy of redumper on a Mac.** macOS stops redumper reaching the drive when it
  runs from a privacy-protected folder such as Downloads, where the app may well
  be, so on a Mac ADI runs a copy from the work folder (`methods.prepare_redumper`).
- **Asking a Linux CD drive whether it's empty.** lsblk gives an empty CD drive a
  made-up size (often 1 GB), so ADI asks the drive itself (`devices._no_disc`).
- **Work folders in `/private/tmp` (Mac) and `/var/tmp` (Linux).** Why these were
  chosen isn't recorded. Both the worker and the window can reach them, which isn't
  true of the administrator's own temporary folder. Neither keeps things for long:
  macOS deletes anything left untouched there for 3 days. On Windows the worker
  uses the window's own temporary folder.
- **System tools from the built Linux app get the system's libraries.** The built
  app points `LD_LIBRARY_PATH` at its own libraries, which can break `lsblk` or
  `xdg-open` (`common.tool_env`).

## Logs

The window keeps a log in the usual place: `~/Library/Logs/ADI` on a Mac,
`%LOCALAPPDATA%\ADI\Logs` on Windows, `~/.local/state/adi` on Linux. The worker
keeps its own in its work folder, so it never writes anywhere else. A problem
report includes it; otherwise it's deleted with the work folder.

## Checks

- `pytest`: the tests run without drives. Tools, drives and the window's
  surroundings are stood in for. `tests/test_outcomes.py` records how every
  method's exit codes, logs and files become an outcome, and the receipt's text.
  Tests never ask a real drive about a CD's layout unless marked `real_layout`
  (`tests/conftest.py`).
- `ruff format --check .`, `ruff check .`, and `python tools/typecheck.py`, which
  type-checks as Mac, Windows and Linux. Code for one system needs a guard like
  `if not IS_LINUX: return` for the other systems' checks to pass.
- CI (`.github/workflows/build.yml`) runs those, then builds the app on Linux,
  Windows, Mac Intel and Mac Apple Silicon and runs each build's `--self-test`. It also
  opens the Linux app on a newer Fedora, and runs `tools/try_disk_images.py` on each
  system: that makes disk images and checks that locking a disk, naming what has it open
  and keeping it from mounting work for real, not only with the tests' stand-ins.
- What needs real drives is in SMOKE_TEST.md.
- Versions are pinned in `requirements*.txt`, compiled with uv from
  `requirements*.in`. CI checks they still match.
