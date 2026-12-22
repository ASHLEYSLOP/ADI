"""Getting the disk to ADI alone before it's read, without a false "busy" (audit Q5).

ADI only reads, so taking a disk from something else can't harm the disk. What's at
stake is anything another app was saving to it. As Ashley decided:

- A disk that can't be written (a CD or DVD, a write-protected floppy or card) is read
  where it is. A disc on a Mac is the exception: redumper needs it to itself there,
  and taking a disc can't change it.
- Otherwise ADI asks the system to let go of the disk, again and again, quietly, for
  as long as that kind of disk can take (BUDGET). A Mac that's checking the disk is
  waited for.
- If something still holds the disk then, ADI looks at what:
  - nobody, the system itself, or a read error: that isn't busy, so ADI takes it;
  - only the system's helpers (Spotlight, Quick Look, file browsers, indexers): ADI
    takes it without asking;
  - a real app: ADI asks once, naming it (Image anyway, Try again or Cancel), and
    keeps trying every 2 seconds while it waits.
- "Busy" never stops ADI. How it got the disk goes in the receipt's "Disk access:"
  line.
- From before it first asks until it's done, ADI keeps the system from mounting the disk
  again, which could check, repair and so change it: guard(). Only this disk, and never
  past the end of the worker, however it ends. If that can't be done, ADI carries on and
  the receipt says so.

Each system's part is a class with the same few methods: MacDisk (diskutil),
WinDisk (a lock on its volumes; it never forces) and LinuxDisk (every mount; read-only
rather than forced). take_disk() is the part they share, and judge() sorts what holds a
disk.
"""

import errno
import logging
import os
import plistlib
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any
from xml.parsers.expat import ExpatError

from adi.common import (
    CARD,
    FLOPPY,
    IS_LINUX,
    IS_MAC,
    IS_WIN,
    JAZ,
    SUPERDISK,
    ZIP,
    Cancelled,
    UserError,
    disk_type,
    run_quiet,
)
from adi.macapi import MountBlock, mac_repairing, volume_users

log = logging.getLogger(__name__)

# How long each kind of disk gets to be let go of before ADI looks at what holds it.
# Floppies and Zip disks spin up first, and a bad one can take a minute to give up.
BUDGET = {FLOPPY: 60, SUPERDISK: 60, ZIP: 90, JAZ: 90, CARD: 30}
DEFAULT_BUDGET = 30
TRY_AT_LEAST = 15  # a Mac gives each app 10 s to agree to an unmount: slow isn't busy
TRY_AT_MOST = 30  # so a Stop is heard within the window's patience (gui.QUIET_WHILE_STOPPING)
ASK_RETRY = 2  # while the question is open, how often to try again

# The receipt's "Disk access:" line for a disk that can't be written, mounted or not
# (an Amiga or unformatted floppy never is).
AS_IS = "read while mounted read-only (the disk can't be written)"
NOT_MOUNTED = "read as it was, not mounted (the disk can't be written)"
# Added to that line when the disk was let go of, but couldn't be kept from mounting again.
NOT_GUARDED = "; ADI couldn't keep the computer from opening it again during the read"

# What a disk's holder is, by program name: the system's own helpers, which are
# taken over without asking, even while they write (Spotlight keeps its index on the
# disk open for writing). Anything else is a real app, and so is a file manager
# that's writing (FILE_MANAGERS): that's someone copying files onto the disk.
HELPERS = {
    # macOS
    "mds": "Spotlight",
    "mds_stores": "Spotlight",
    "mdworker": "Spotlight",
    "mdworker_shared": "Spotlight",
    "QuickLookUIService": "Quick Look",
    "quicklookd": "Quick Look",
    "QuickLookSatellite": "Quick Look",
    "com.apple.quicklook.ThumbnailsAgent": "Quick Look",
    "fseventsd": "macOS",
    "revisiond": "macOS",  # document versions
    "photolibraryd": "Photos (in the background)",
    "photoanalysisd": "Photos (in the background)",
    "mediaanalysisd": "Photos (in the background)",
    "cloudphotod": "Photos (in the background)",
    # Linux
    "nautilus": "Files",
    "nemo": "Nemo",
    "caja": "Caja",
    "thunar": "Thunar",
    "Thunar": "Thunar",
    "dolphin": "Dolphin",
    "pcmanfm": "PCManFM",
    "pcmanfm-qt": "PCManFM",
    "kioworker": "the desktop's file service",
    "kiod6": "the desktop's file service",
    "kiod5": "the desktop's file service",
    "udisksd": "the desktop's disk service",
    "gvfsd": "the desktop's disk service",
    "gvfsd-fuse": "the desktop's disk service",
    "gvfsd-trash": "the desktop's disk service",
    "gvfs-udisks2-volume-monitor": "the desktop's disk service",
    "tracker-miner-fs-3": "the desktop's search",
    "tracker-extract-3": "the desktop's search",
    "localsearch-3": "the desktop's search",
    "baloo_file": "the desktop's search",
    "baloo_file_extractor": "the desktop's search",
    "clamonacc": "the virus scanner",
    # Windows (names ending in .exe are compared in lower case)
    "explorer.exe": "File Explorer",
    "dllhost.exe": "File Explorer",  # makes its thumbnails
    "prevhost.exe": "File Explorer",  # its preview pane
    "searchindexer.exe": "Windows Search",
    "searchprotocolhost.exe": "Windows Search",
    "searchfilterhost.exe": "Windows Search",
    "msmpeng.exe": "Microsoft Defender",
    "avastsvc.exe": "Avast",
    "avgsvc.exe": "AVG",
    "avp.exe": "Kaspersky",
    "bdservicehost.exe": "Bitdefender",
    "vsserv.exe": "Bitdefender",  # older versions
    "coreserviceshell.exe": "Trend Micro",
    "ntrtscan.exe": "Trend Micro",  # for businesses
    "ekrn.exe": "ESET",
    "mbamservice.exe": "Malwarebytes",
    "mcshield.exe": "McAfee",
    "nortonsvc.exe": "Norton",
    "sophosfilescanner.exe": "Sophos",
    "sophosfs.exe": "Sophos",
    "svchost.exe": "Windows",
}
FILE_MANAGERS = {
    "nautilus",
    "nemo",
    "caja",
    "thunar",
    "Thunar",
    "dolphin",
    "pcmanfm",
    "pcmanfm-qt",
    "kioworker",  # does Dolphin's copying
    "explorer.exe",
}
NOBODY = {"kernel_task", "launchd", "diskarbitrationd"}  # the system itself
# A shell, and what to call the window it's in when nothing says.
SHELLS = {
    **dict.fromkeys(("sh", "bash", "zsh", "fish", "dash", "ksh", "tcsh", "csh"), "Terminal"),
    "cmd.exe": "Command Prompt",
    "powershell.exe": "PowerShell",
    "pwsh.exe": "PowerShell",
}


@dataclass
class Holder:
    """Something that has the disk open."""

    pid: int
    program: str  # its path, or just its name
    parent: str = ""  # its parent's program: for a shell, the terminal app it's in
    writing: bool = False  # has a file on the disk open for writing, where that's known
    name: str = ""  # what the program calls itself, where that's known (Windows)


@dataclass
class Judged:
    kind: str  # "nobody", "helper" or "app"
    name: str = ""  # what to call it
    why: str = ""  # what it's doing, if that's known


def file_name(program):
    """A program's file name, in lower case if it's a Windows one (notepad.exe)."""
    name = re.split(r"[/\\]", program)[-1]
    return name.lower() if name.lower().endswith(".exe") else name


def app_name(program):
    """What to call a program: its app's name if it's inside one, else its own name."""
    for part in program.split("/"):
        if part.endswith(".app"):
            return part[: -len(".app")]
    name = re.split(r"[/\\]", program)[-1]
    return name[: -len(".exe")] if name.lower().endswith(".exe") else name


def judge(holder):
    """Whether what holds the disk is nobody, one of the system's helpers, or an app."""
    base = file_name(holder.program).lstrip("-")  # ps calls a login shell "-zsh"
    if holder.pid <= 0 or not base or base in NOBODY:
        return Judged("nobody")
    if base in HELPERS:
        if holder.writing and base in FILE_MANAGERS:
            return Judged("app", HELPERS[base])
        return Judged("helper", HELPERS[base])
    if base in SHELLS:
        terminal = app_name(holder.parent) if ".app/" in holder.parent else ""
        why = "" if holder.writing else "a window's current folder is on it"
        return Judged("app", terminal or SHELLS[base], why)
    return Judged("app", holder.name or app_name(holder.program))


@dataclass
class Answer:
    """What the system said, asked once to let go of the disk."""

    free: bool = False
    holders: list[Holder] = field(default_factory=list)
    give_up: bool = False  # asking again won't help


@dataclass
class Access:
    """How ADI got the disk, and what to put back afterwards."""

    words: str  # for the receipt's "Disk access:" line
    disk: Any = None  # the system's part, for finish()

    def finish(self, ejected):
        """Puts back what ADI changed, once it's done with the disk."""
        try:
            if self.disk is not None:
                self.disk.finish(ejected)
        except Exception:  # the image is made: nothing here may spoil it
            log.exception("couldn't put the disk back as it was")


def budget_for(target):
    return BUDGET.get(disk_type(target.kind, target.size, target.model), DEFAULT_BUDGET)


def seconds(s):
    return f"{round(s)} s" if s < 90 else f"{round(s / 60)} min"


def names(judged):
    found = list(dict.fromkeys(j.name for j in judged if j.name))
    return " and ".join(found)


def take_disk(job, disk, budget, clock=time.monotonic, sleep=time.sleep):
    """Gets the disk to ADI as Ashley decided (see the top of this file), and returns
    an Access. `disk` is the system's part; `job` gives the status line, Stop and the
    question. If it's stopped on the way (Cancel or Stop), what was done so far is put
    back: a Mac disk with several volumes may be part unmounted, and a Windows volume
    opened to lock."""
    try:
        got = get_disk_to_adi(job, disk, budget, clock, sleep)
        if not disk.guarded:
            got.words += NOT_GUARDED
        return got
    except BaseException:
        Access("", disk).finish(ejected=False)
        raise


def get_disk_to_adi(job, disk, budget, clock, sleep):
    """take_disk(), up to having the disk."""
    if disk.read_only():
        return Access(disk.as_is(), disk)
    disk.guard()
    began = clock()
    tries = 0
    while True:
        job.check_cancel()
        if disk.checking():  # it won't let go until the check is done: wait it out
            job.send_status(disk.checking_words)
            budget += disk.retry_after_check
            sleep(disk.retry_after_check)
            continue
        waited = clock() - began
        answer = disk.let_go(max(TRY_AT_LEAST, min(TRY_AT_MOST, budget - waited)))
        tries += 1
        log.info("try %d to get the disk: %s", tries, answer)
        if answer.free:
            return Access(disk.let_go_words(clock() - began), disk)
        if answer.give_up or clock() - began >= budget:
            break
        job.send_status(f"Waiting for {disk.system} to let go of the disk…")
        sleep(disk.retry)
    holders = everyone(disk, answer)
    judged = [judge(h) for h in holders]
    log.info("after %s the disk is still held by %s: %s", seconds(clock() - began), holders, judged)
    apps = [j for j in judged if j.kind == "app"]
    if apps and disk.can_ask:
        return ask(job, disk, apps[0], judged, began, clock)
    return Access(disk.take(judged, clock() - began), disk)


def everyone(disk, answer):
    """What holds the disk: what the system's part finds, and what the system named
    (a Mac names only one, so an app could hide behind Spotlight). Where both name a
    process, the system's part wins, as it knows whether the process is writing."""
    found = {h.pid: h for h in disk.holders()}
    for h in answer.holders:
        found.setdefault(h.pid, h)
    return list(found.values())


def ask(job, disk, app, judged, began, clock):
    """Asks about the app holding the disk, trying again while the question is open,
    and does what the person chose. If the app lets go while it's open, the question
    goes away: the disk is free, or held only by helpers or nobody, and taken."""

    def try_again():
        """ "free", "no apps" (only helpers or nobody hold it now), or "" (an app does)."""
        nonlocal judged
        answer = disk.let_go(TRY_AT_LEAST)
        if answer.free:
            return "free"
        judged = [judge(h) for h in everyone(disk, answer)]  # [] is nobody
        return "" if any(j.kind == "app" for j in judged) else "no apps"

    while True:
        choice = job.ask_busy(app.name, app.why, try_again)
        log.info("asked about %s: %s", app.name, choice)
        if choice == "retry":
            choice = try_again() or "ask"
        if choice == "free":
            return Access(disk.let_go_words(clock() - began), disk)
        if choice == "no apps":
            return Access(disk.take(judged, clock() - began), disk)
        if choice == "cancel":
            raise Cancelled()
        if choice == "anyway":
            return Access(disk.take(judged, clock() - began, chosen=True), disk)
        app = next(j for j in judged if j.kind == "app")  # still held by an app: ask


# ---------------------------------------------------------------- Mac


def mac_answer(code, output):
    """What `diskutil unmountDisk` said, as an Answer.

    It says "dissented by PID n (path)" and "Dissenter parent PPID n (path)" when
    something holds a volume; exit 1 with "already unmounted" isn't a failure;
    giving up after a minute (or our timeout) isn't busy, only slow; and a disk
    that's gone ("Unmount failed for disk7") won't come back by asking again.
    """
    if code == 0 or "already unmounted" in output:
        return Answer(free=True)
    if re.search(r"^Unmount failed for |^Unable to find disk", output, re.M):
        return Answer(give_up=True)
    # The path runs to the line's last ")", as an app's may have its own: "Foo (Beta).app".
    who = re.search(r"(?<!P)PID (\d+)(?: \((.*)\)\s*$)?", output, re.M)
    parent = re.search(r"PPID \d+ \((.*)\)\s*$", output, re.M)
    if not who:
        return Answer()
    return Answer(holders=[Holder(int(who[1]), who[2] or "", parent[1] if parent else "")])


def lsof_holders(output):
    """The processes in `lsof -F pcan` output, and whether each writes to the disk."""
    found: dict[int, Holder] = {}
    holder = None
    for line in output.splitlines():
        if line.startswith("p") and line[1:].isdigit():
            holder = found.setdefault(int(line[1:]), Holder(int(line[1:]), ""))
        elif line.startswith("c") and holder and not holder.program:
            holder.program = line[1:]
        elif line.startswith("a") and holder and line[1:].strip() in ("w", "u"):
            holder.writing = True
    return [h for pid, h in found.items() if pid != os.getpid()]


class MacDisk:
    """A Mac's part: diskutil, and the disk's own `diskN` name."""

    system = "your Mac"
    checking_words = "macOS is checking the disk…"
    retry = 1.0
    retry_after_check = 2.0
    can_ask = True

    def __init__(self, target):
        self.id = target.id
        self.virtual = target.extra.get("virtual")  # a disk image, for testing
        self.was_mounted: bool | None = None  # before ADI first asked: what to put back
        self.was_checked = False  # macOS was checking it when ADI wanted it
        self.guarded = True  # unless guard() can't
        self._block: MountBlock | None = None
        self._listing: str | None = None

    def listing(self):
        """`diskutil list -plist`, asked once ("" if it can't be)."""
        if self._listing is None:
            code, out = run_quiet(["diskutil", "list", "-plist"], timeout=30)
            self._listing = out if code == 0 else ""
        return self._listing

    def ids(self):
        """The disk and any APFS container on it (see mac_disk_ids)."""
        return mac_disk_ids(self.id, self.listing())

    def read_only(self):
        """A write-protected disk. (A CD is handled by take_mac_disc.)"""
        code, out = run_quiet(["diskutil", "info", "-plist", self.id], timeout=30)
        try:
            return code == 0 and plistlib.loads(out.encode()).get("WritableMedia") is False
        except (plistlib.InvalidFileException, ValueError):
            return False

    def as_is(self):
        return AS_IS if self.mounted() else NOT_MOUNTED

    def checking(self):
        """Whether macOS is checking or repairing the disk, which an unmount waits
        behind. This happens to a FAT disk taken out without ejecting it. Up to macOS
        15 an fsck process for it does that; from macOS 26 FSKit does, and Disk
        Arbitration says so (mac_repairing)."""
        checking = mac_repairing(mac_names(self.ids(), self.listing()))
        if not checking:
            code, out = run_quiet(["ps", "-axo", "command="], timeout=10)
            ids = "|".join(map(re.escape, self.ids()))
            disk = re.compile(rf"/dev/r?(?:{ids})(s\d+)?\b")
            lines = out.splitlines() if code == 0 else []
            checking = any("fsck" in line and disk.search(line) for line in lines)
        self.was_checked = self.was_checked or checking
        return checking

    def mounted(self):
        """Whether any of the disk's volumes is mounted (or `mount` can't say)."""
        code, out = run_quiet(["mount"], timeout=10)
        return code != 0 or bool(mac_mounts(self.ids(), out))

    def guard(self):
        """Keeps macOS from mounting anything on the disk until finish()."""
        self.was_mounted = self.mounted()
        self._block = MountBlock(self.id)
        self.guarded = self._block.start()

    def let_go(self, timeout):
        # macOS checks a disk to mount it, so one it was checking counts as mounted. The
        # check may also have ended, and the disk been mounted, since guard() looked.
        self.was_mounted = self.was_mounted or self.was_checked or self.mounted()
        code, out = run_quiet(["diskutil", "unmountDisk", self.id], timeout=timeout)
        log.info("diskutil unmountDisk %s: %s %s", self.id, code, out.strip())
        answer = mac_answer(code, out)
        for h in answer.holders:
            if h.pid > 0 and not h.program:  # an app that said no its own way
                h.program, h.parent = self._program(h.pid)
        return answer

    def let_go_words(self, took):
        return "let go normally" if took < 5 else f"let go after {seconds(took)}"

    def holders(self):
        """Everything that keeps the disk from unmounting (diskutil names only the
        first it finds). That's what volume_users() says; lsof adds which of them
        write. lsof alone would also list a Finder window open on the disk, which
        doesn't hold it, and asking about Finder then would be a false "busy"."""
        code, mounted = run_quiet(["mount"], timeout=10)
        found = []
        for place in mac_mounts(self.ids(), mounted) if code == 0 else []:
            listed = lsof_holders(
                run_quiet(["lsof", "-F", "pcan", "+f", "--", place], timeout=30)[1]
            )
            users = volume_users(place)
            if users is not None:
                named = {h.pid for h in listed}
                listed = [h for h in listed if h.pid in users]
                listed += [Holder(pid, "") for pid in sorted(users - named) if pid != os.getpid()]
            found += listed
        for h in found:
            h.program, h.parent = self._program(h.pid)
        return found

    def _program(self, pid):
        """A process's program and its parent's, from ps: ("", "") if it's gone."""

        def ps(pid):
            out = run_quiet(["ps", "-o", "ppid=,comm=", "-p", str(pid)])[1].strip()
            ppid, _, program = out.partition(" ")
            return (int(ppid), program.strip()) if ppid.isdigit() else (0, "")

        ppid, program = ps(pid)
        return program, ps(ppid)[1] if ppid > 1 else ""

    def force(self):
        code, out = run_quiet(["diskutil", "unmountDisk", "force", self.id], timeout=60)
        log.info("diskutil unmountDisk force %s: %s %s", self.id, code, out.strip())
        return code == 0

    def take(self, judged, took, chosen=False):
        if not self.force():
            words = "macOS wouldn't let go, so it was read while in use"
            return words + (", when you chose Image anyway" if chosen else "")
        who = names(judged)
        if chosen:
            return f"taken from {who} after {seconds(took)}, when you chose Image anyway"
        if who:
            return f"taken from {who} after {seconds(took)}"
        return "macOS wouldn't let go, possibly because of read errors; read anyway"

    def finish(self, ejected):
        """Mounts the disk again, to show it in Finder, if it was mounted (or about to be)
        before ADI asked for it and it's still in. (Mounting an Amiga or unformatted floppy that
        never was would only bring up macOS's "Initialize…" box.)"""
        if self._block:
            self._block.stop()
        if self.was_mounted and not ejected and not self.virtual:
            run_quiet(["diskutil", "mountDisk", self.id])


def take_mac_disc(target):
    """A CD or DVD on a Mac: redumper needs it to itself, and taking a disc can't
    change it, so it's let go of, or taken, with no waiting and no question. macOS is kept
    from mounting it again when redumper lets go, which would be in the next method's way."""
    disk = MacDisk(target)
    disk.guard()
    answer = disk.let_go(TRY_AT_LEAST)
    who = names([judge(h) for h in answer.holders])
    if answer.free:
        words = "let go normally"
    elif disk.force():
        words = f"taken{' from ' + who if who else ''} (a disc can't be changed)"
    else:
        words = "macOS wouldn't let go, so it was read while in use"
    return Access(words + ("" if disk.guarded else NOT_GUARDED), disk)


# ---------------------------------------------------------------- Windows

WIN_DENIED = 5  # access denied
WIN_BUSY = {WIN_DENIED, 32}  # and sharing violation, from the lock: something has it open
WIN_NOT_READY = 21  # spinning up, or no disk: not busy, so keep trying


def win_answer(error):
    """What a try at locking the volume (winapi.VolumeLock) said, as an Answer."""
    if error == 0:
        return Answer(free=True)
    if error in WIN_BUSY or error == WIN_NOT_READY:
        return Answer()
    # e.g. 87: the lock was asked for wrongly (ADI's mistake), or 2: the drive's gone
    return Answer(give_up=True)


class DiskLock:
    """A lock on every volume on the disk (E:, and F: on the same card), as one: the
    whole device may be read, so nothing should change any of it meanwhile."""

    def __init__(self, locks):
        self.locks = locks
        self.held: list[Any] = []
        self.refused = locks[0]  # the one last refused, for `opened`

    @property
    def opened(self):
        return self.refused.opened

    @property
    def paths(self):
        return [lock.path for lock in self.locks]

    def try_lock(self):
        """Tries each volume not locked yet: 0 once all are, or the first's error."""
        first = 0
        for lock in self.locks:
            if lock in self.held:
                continue
            error = lock.try_lock()
            if error == 0:
                self.held.append(lock)
            elif first == 0:
                first, self.refused = error, lock
        return first

    def release(self):
        self.held = []
        for lock in self.locks:
            lock.release()


def disk_lock(target):
    """The lock on the Windows disk `target` (see DiskLock), or None on other systems."""
    if not IS_WIN:
        return None
    from adi import winapi

    paths = ["\\\\.\\" + target.id, *other_volumes(target)]
    log.info("the volumes on the disk are %s", paths)
    return DiskLock([winapi.VolumeLock(path) for path in paths])


def other_volumes(target):
    """The volumes on the Windows disk `target` besides the one with the letter picked."""
    if not IS_WIN or not target.extra.get("physical_ok"):
        return []  # or the letter may not be on the disk its number says
    from adi import winapi

    return winapi.other_volumes(target.id, target.extra["devnum"])


def other_places(target):
    """Where those volumes are mounted (F:\\)."""
    if not IS_WIN:
        return []
    from adi import winapi

    return [place for volume in other_volumes(target) for place in winapi.mounted_at(volume)]


def windows_users(paths):
    """What has the Windows volumes at `paths` open (see winapi.volume_users)."""
    if not IS_WIN:
        return []
    from adi import winapi

    return winapi.volume_users(paths)


class WinDisk:
    """Windows' part: a lock on the disk's volumes (E:), tried every 0.1 s, held while
    it's read and let go of afterwards. If the lock doesn't come, ADI looks at what has
    the disk open (winapi.volume_users) and asks about a real app, as on a Mac. It never
    forces: when it takes over, the disk is read as it is, still in use."""

    system = "Windows"
    checking_words = ""
    retry = 0.1
    retry_after_check = 0.0
    can_ask = True

    def __init__(self, target, lock=None, users=None):
        self.letter = target.id
        self.lock = lock or disk_lock(target)
        self.users = users or windows_users  # what has the volumes at some paths open
        self.guarded = True  # the lock is the guard, and take() says if there's none
        self.error = 0

    def guard(self):
        pass

    def read_only(self):
        if not IS_WIN:
            return False
        from adi import winapi

        return not winapi.is_writable(self.letter)

    def as_is(self):
        return AS_IS  # a Windows disk always has its letter

    def checking(self):
        return False

    def let_go(self, timeout):
        before, self.error = self.error, self.lock.try_lock()
        if self.error == WIN_DENIED and not self.lock.opened:  # a policy, not busy
            log.warning("Windows won't let ADI open %s to lock it: writing is denied", self.letter)
            return Answer(give_up=True)
        if self.error not in (0, *WIN_BUSY) and self.error != before:  # not every 0.1 s
            log.info("locking %s: Windows error %s", self.letter, self.error)
        return win_answer(self.error)

    def let_go_words(self, took):
        locked = "locked, so nothing else could use it while it was read"
        return locked if took < 5 else f"{locked} (after {seconds(took)})"

    def holders(self):
        if self.error not in WIN_BUSY:  # nothing has it: it won't lock for another reason
            return []
        return [
            Holder(u.pid, u.program, writing=u.writing, name=u.name)
            for u in self.users(self.lock.paths)
        ]

    def take(self, judged, took, chosen=False):
        if self.error == WIN_DENIED and not self.lock.opened:
            return (
                "couldn't be locked, because this computer doesn't allow writing to "
                "removable disks, so it was read while mounted"
            )
        if self.error == WIN_NOT_READY:
            log.warning("%s wasn't ready in %s", self.letter, seconds(took))
            return "couldn't be locked, because the drive wasn't ready, so it was read as it was"
        if self.error in WIN_BUSY:
            log.warning("Windows didn't let ADI lock %s in %s", self.letter, seconds(took))
            when = ", when you chose Image anyway" if chosen else ""
            return (
                f"{names(judged) or 'Windows'} kept it in use, so it was read while mounted"
                f"{when}; something may have changed it during the read"
            )
        log.error("couldn't lock %s: Windows error %s, which isn't busy", self.letter, self.error)
        return f"couldn't be locked (Windows error {self.error}), so it was read while mounted"

    def finish(self, ejected):
        self.lock.release()


# ---------------------------------------------------------------- Linux


def unescape(path):
    """A path from /proc/self/mountinfo, where a space is \\040 and so on."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), path)


def umount(path):
    """Unmounts `path` as umount(2) does, never lazily: 0, or the error number."""
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    return 0 if libc.umount2(os.fsencode(path), 0) == 0 else ctypes.get_errno()


def hold_disk(dev):
    """Opens the disk `dev` (/dev/sdb) as ADI's own, and returns the open file. Until
    it's closed, or the worker ends, Linux won't mount the disk or a partition on it,
    nor let a checker that asks for it alone (fsck.ext4) have it. Reading it is still
    open to anyone. Fails while something on it is mounted."""
    return os.open(dev, os.O_RDONLY | os.O_EXCL)


class LinuxDisk:
    """Linux's part: every place the disk (/dev/sdb) or its partitions are mounted.

    Each is unmounted plainly (never lazily, which only hides a disk that can still
    be written). If something still has it open, what is comes from /proc, and
    taking it over means switching it to read-only, which works while only readers
    have it open, rather than forcing.

    Once it's unmounted, ADI keeps it open as its own (hold_disk) until it's done, so
    that nothing can mount it or a partition on it."""

    system = "your computer"
    checking_words = ""
    retry = 1.0
    retry_after_check = 0.0
    can_ask = True

    def __init__(self, target, proc="/proc", sysfs="/sys", unmount=umount, hold=None):
        self.dev, self.name = target.id, os.path.basename(target.id)
        self.proc, self.sysfs, self.unmount = proc, sysfs, unmount
        self.made_read_only: list[str] = []
        self.hold = hold or hold_disk
        self.held: int | None = None  # the disk, open as ADI's own
        self.guarded = True  # unless it's let go of, but can't be held
        self.disc = target.kind == "optical"  # can't be changed, and cdrdao needs it itself

    def _devices(self):
        """The disk's and its partitions' device numbers (8:16) and paths."""
        found = {}
        base = os.path.join(self.sysfs, "class", "block", self.name)
        for name in [self.name, *sorted(os.listdir(base) if os.path.isdir(base) else [])]:
            where = base if name == self.name else os.path.join(base, name)
            if name != self.name and not name.startswith(self.name):
                continue
            try:
                with open(os.path.join(where, "dev"), encoding="ascii") as f:
                    found[f.read().strip()] = "/dev/" + name
            except OSError:
                continue
        return found

    def mounts(self):
        """Where the disk is mounted, deepest first."""
        return [path for path, _ in self.mount_table()]

    def mount_table(self):
        """Where the disk is mounted, deepest first, and whether each is read-only."""
        devices = self._devices()
        paths = set(devices.values()) | {self.dev}
        found = {}
        try:
            # Mount paths are bytes: one that isn't UTF-8, anywhere, mustn't hide the rest.
            mountinfo = os.path.join(self.proc, "self", "mountinfo")
            with open(mountinfo, encoding="utf-8", errors="surrogateescape") as f:
                for line in f:
                    fields = line.split()
                    rest = fields[fields.index("-") + 1 :] if "-" in fields else []
                    source = rest[1] if len(rest) > 1 else ""
                    if fields[2] in devices or source in paths:
                        found[unescape(fields[4])] = "ro" in fields[5].split(",")
        except (OSError, IndexError, ValueError):
            log.exception("couldn't read where %s is mounted", self.dev)
        return sorted(found.items(), key=lambda mount: len(mount[0]), reverse=True)

    def read_only(self):
        try:
            with open(os.path.join(self.sysfs, "class", "block", self.name, "ro")) as f:
                return f.read().strip() == "1"
        except OSError:
            return False

    def as_is(self):
        return AS_IS if self.mounts() else NOT_MOUNTED

    def checking(self):
        return False

    def guard(self):
        pass  # it can't be held while it's mounted: _keep() does it, once it isn't

    def _keep(self):
        """Holds the disk, now that it's not mounted, so it can't be mounted again."""
        if self.held is None and not self.disc:
            try:
                self.held = self.hold(self.dev)
            except OSError as e:
                log.warning("couldn't keep %s from being mounted: %s", self.dev, e)
            self.guarded = self.held is not None

    def let_go(self, timeout):
        give_up = False
        for path in self.mounts():
            error = self.unmount(path)
            log.info("unmounting %s: %s", path, os.strerror(error) if error else "done")
            if error not in (0, errno.EINVAL, errno.ENOENT, errno.EBUSY):
                give_up = True  # e.g. not permitted: waiting won't help
        if not self.mounts():
            self._keep()
        # Asked again, as it may have been mounted again before ADI held it.
        free = not self.mounts()
        self.guarded = self.guarded or not free
        return Answer(free=free, give_up=give_up)

    def let_go_words(self, took):
        return "let go normally" if took < 5 else f"let go after {seconds(took)}"

    def holders(self):
        """What has files, folders or programs on the disk open, from /proc."""
        places = self.mounts()

        def on_disk(path):
            return any(path == p or path.startswith(p.rstrip("/") + "/") for p in places)

        found = []
        for pid in (p for p in os.listdir(self.proc) if p.isdigit()):
            if int(pid) == os.getpid():
                continue
            here = os.path.join(self.proc, pid)
            links = [os.path.join(here, n) for n in ("cwd", "root", "exe")]
            fds = os.path.join(here, "fd")
            try:
                links += [os.path.join(fds, n) for n in os.listdir(fds)]
            except OSError:
                pass
            uses = writing = False
            for link in links:
                try:
                    target = os.readlink(link)
                except OSError:
                    continue
                if on_disk(target):
                    uses = True
                    writing = writing or self._writes(here, link)
            if uses:
                found.append(Holder(int(pid), self._program(here), self._parent(here), writing))
        return found

    def _writes(self, here, link):
        if os.path.basename(os.path.dirname(link)) != "fd":
            return False
        try:
            with open(os.path.join(here, "fdinfo", os.path.basename(link))) as f:
                flags = re.search(r"flags:\s*([0-7]+)", f.read())
        except OSError:
            return False
        return bool(flags and int(flags[1], 8) & (os.O_WRONLY | os.O_RDWR))

    def _program(self, here):
        """A process's program, from /proc. A program updated while it runs is linked
        as "/usr/libexec/tracker-miner-fs-3 (deleted)": it's still that program."""
        try:
            return os.readlink(os.path.join(here, "exe")).removesuffix(" (deleted)")
        except OSError:
            try:
                with open(os.path.join(here, "comm")) as f:
                    return f.read().strip()
            except OSError:
                return ""

    def _parent(self, here):
        try:
            with open(os.path.join(here, "stat")) as f:
                ppid = f.read().rsplit(")", 1)[1].split()[1]
            return self._program(os.path.join(self.proc, ppid))
        except (OSError, IndexError):
            return ""

    def take(self, judged, took, chosen=False):
        """Switches the disk to read-only where it's still mounted: what has it open can
        go on reading, and nothing can change it. That fails while something has a
        file on it open for writing, and then it's read as it is. A mount that was
        read-only already (Linux does that to a FAT disk with errors) is left so, and
        stays so afterwards."""
        mounted = self.mount_table()
        if not mounted:  # it let go after all
            self._keep()
            return self.let_go_words(took)
        for path, read_only in mounted:
            if read_only:
                continue
            code, out = run_quiet(["mount", "-o", "remount,ro", path])
            log.info("switching %s to read-only: %s %s", path, code, out.strip())
            if code != 0:
                who = names(judged) or "Something"
                return (
                    f"{who} kept it in use, so it was read while mounted; something may "
                    "have changed it during the read"
                )
            self.made_read_only.append(path)
        if not self.made_read_only:
            return "read while mounted read-only (it already was)"
        who = names(judged)
        when = f"after {seconds(took)}"
        if chosen:
            return f"switched to read-only {when}, when you chose Image anyway"
        if who:
            return f"switched to read-only {when}, because {who} had it open"
        return f"switched to read-only {when}, because Linux wouldn't let go of it"

    def finish(self, ejected):
        if self.held is not None:
            os.close(self.held)
            self.held = None
        for path in self.made_read_only:  # as it was
            run_quiet(["mount", "-o", "remount,rw", path])


def take_linux_disc(target, disk=None):
    """A CD or DVD on Linux: unmounted once if it can be, as ADI always has (it can't be
    changed either way), with no waiting and no question."""
    disk = disk or LinuxDisk(target)
    if disk.let_go(0).free:
        return Access("let go normally", disk)
    return Access("read while mounted (a disc can't be changed)", disk)


# ---------------------------------------------------------------- ADI's own disk


def mac_mounts(disk_ids, mount_output):
    """Where `mount` says the Mac disks `disk_ids` (disk7) or their volumes are mounted."""
    ids = "|".join(map(re.escape, disk_ids))
    pattern = re.compile(rf"^/dev/(?:{ids})(?:s\d+)* on (.+) \(")
    return [m[1] for m in map(pattern.match, mount_output.splitlines()) if m]


def mac_containers(disk_id, list_plist):
    """The APFS containers whose volumes are on the Mac disk `disk_id`, from `diskutil
    list -plist`: a container (disk9) names the partition it's on (disk8s1) among its
    APFSPhysicalStores."""
    try:
        disks = plistlib.loads(list_plist.encode()).get("AllDisksAndPartitions", [])
    except (ValueError, ExpatError, AttributeError):  # not a plist, or not one of these
        return []
    on_it = re.compile(rf"{re.escape(disk_id)}(?:s\d+)*$")
    return [
        d["DeviceIdentifier"]
        for d in disks
        if any(on_it.match(s.get("DeviceIdentifier", "")) for s in d.get("APFSPhysicalStores", []))
    ]


def mac_disk_ids(disk_id, list_plist=None):
    """The Mac disk and any APFS container on it. An APFS disk's volumes are on a disk
    macOS makes up for its container (disk9s1), not on the disk itself (disk8), though
    unmounting the disk unmounts them. `list_plist` is `diskutil list -plist`, if it's
    been asked already."""
    if list_plist is None:
        code, out = run_quiet(["diskutil", "list", "-plist"], timeout=30)
        list_plist = out if code == 0 else ""
    return [disk_id, *mac_containers(disk_id, list_plist)]


def mac_names(disk_ids, list_plist):
    """The Mac disks `disk_ids` and every partition and volume on them (disk7s1), from
    `diskutil list -plist`."""
    try:
        every = plistlib.loads(list_plist.encode()).get("AllDisks", [])
    except (ValueError, ExpatError, AttributeError):  # not a plist, or not one of these
        every = []
    ids = "|".join(map(re.escape, disk_ids))
    on_them = re.compile(rf"(?:{ids})(?:s\d+)+$")
    return [*disk_ids, *(name for name in every if on_them.match(name))]


def mount_points(target):
    """Where the disk is mounted now, on this system."""
    if IS_MAC:
        code, out = run_quiet(["mount"], timeout=10)
        return mac_mounts(mac_disk_ids(target.id), out) if code == 0 else []
    if IS_LINUX:
        return LinuxDisk(target).mounts()
    if IS_WIN:
        return [target.id + "\\", *other_places(target)]
    return []


def inside(path, places):
    """Whether `path` is in one of the folders `places`."""
    path = os.path.normcase(os.path.realpath(path))
    for place in places:
        place = os.path.normcase(os.path.realpath(place)).rstrip("/\\")
        if path == place or path.startswith(place + os.sep):
            return True
    return False


def runs_from(target):
    """Whether ADI itself is on the disk: imaging it would mean letting go of the very
    disk ADI is running from."""
    return inside(sys.executable, mount_points(target)) or inside(__file__, mount_points(target))


def get(target, job):
    """Gets the disk to ADI on this system (see the top of this file): an Access, or
    None where there's nothing to do. Raises UserError("own_disk") if ADI is running
    from the disk."""
    if target.kind == "flux":  # a Greaseweazle reads the drive, not a disk the system knows
        return None
    if runs_from(target):
        raise UserError("own_disk")
    if IS_MAC:
        if target.kind == "optical":
            return take_mac_disc(target)
        return take_disk(job, MacDisk(target), budget_for(target))
    if IS_LINUX:
        if target.kind == "optical":
            return take_linux_disc(target)
        return take_disk(job, LinuxDisk(target), budget_for(target))
    if IS_WIN:
        if target.kind == "optical":  # read where it is, as redumper and the copier expect
            return Access("read while mounted (a disc can't be changed)")
        return take_disk(job, WinDisk(target), budget_for(target))
    return None
