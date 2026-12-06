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
| `devices.py` | Finds disks (only removable ones, never a computer's own disk or an external hard drive), unmounts them before reading, ejects them after. |
| `methods.py` | The ways to read a disk, and the order they're tried in. |
| `rescue.py` | ADI's own copier: a fast pass in big chunks, then the failed chunks one sector at a time, then a few more tries at each sector still unread. |
| `rawdev.py`, `winapi.py` | Opening a whole drive for raw, read-only reading; the Windows calls, written with ctypes. |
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
   (`worker.make_work_dir`) and unmounts the disk (`devices.prepare`).
5. **It tries the methods** in order (`worker.orchestrate`), each in its own folder
   under `_attempts`, and stops at the first complete copy. A method that copies
   only a CD's data track is skipped once there's a copy with every track.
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
(`worker.best_of`) is the complete one, or else the partial one with every track
over one with only the data track, then the one with the fewest bad bytes.

Outside tools run through `methods.run_tool`: their output goes to a log and is
read for progress. A tool that prints nothing for longer than its quiet limit
counts as stuck and is stopped, with Ctrl-C first, then firmly (`methods.stop`).
The limits are guesses still to be measured (SMOKE_TEST.md).

## When a job ends early

If anything was read, it's kept (`worker.run_job`):

- **Stop**, or closing the window: the method stops its tool, and its `stopped()`
  says what's missing. The folder's name ends in CANCELLED.
- **The disk is taken out**, or the drive stops answering: the same.
- **Something goes wrong late**: `worker.finish_after_error` builds what it can.
  If even that fails, the window is told where the work folder is.

The receipt then says why it ended and what's missing.

## CDs with more than a data track

ADI's copier, hdiutil, ddrescue and dd read a CD through the system, which hands out
only its data track. A copy of that is complete only if the disc has nothing more.
`disc.py` finds out from redumper's .cue or, without one, from the system: `drutil
status` on a Mac, the table-of-contents calls on Linux and Windows. Only evidence of
more counts. If nothing says, the copy is taken as complete.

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
while a Greaseweazle is plugged in, and passes it to the worker in the disk's
`Target.extra`.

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
  Windows, Mac Intel and Mac Apple Silicon and runs each build's `--self-test`.
- What needs real drives is in SMOKE_TEST.md.
- Versions are pinned in `requirements*.txt`, compiled with uv from
  `requirements*.in`. CI checks they still match.
