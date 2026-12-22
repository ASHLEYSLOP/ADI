"""Mac-only helpers, written with ctypes so ADI needs no extra packages: who keeps a
volume from unmounting (libproc), whether macOS is repairing a disk, and keeping macOS
from mounting one (Disk Arbitration). Off a Mac they say they can't."""

import ctypes
import logging
import os
import threading
from typing import Any

log = logging.getLogger(__name__)


def volume_users(place):
    """The processes that keep the volume holding `place` from unmounting, from
    libproc (as root it sees every process), or None if it can't be asked.

    It's the check Disk Arbitration itself makes before an unmount, so it leaves out
    opens that only watch for changes (O_EVTONLY), which is what a Finder window, or
    an app watching a folder, holds. Those don't stop an unmount."""
    all_pids, is_volume, not_watches = 1, 1, 2  # PROC_ALL_PIDS, PROC_LISTPIDSPATH_*
    try:
        call = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True).proc_listpidspath
    except (OSError, AttributeError):
        return None
    call.argtypes = [
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    call.restype = ctypes.c_int
    room = 4096
    while True:
        pids = (ctypes.c_int * room)()
        size = call(
            all_pids, 0, os.fsencode(place), is_volume | not_watches, pids, ctypes.sizeof(pids)
        )
        if size < 0:
            log.warning("libproc couldn't list who uses %s: errno %s", place, ctypes.get_errno())
            return None
        if size < ctypes.sizeof(pids) or room >= 1 << 20:  # not full, so that's everyone
            return {pids[i] for i in range(size // ctypes.sizeof(ctypes.c_int))}
        room *= 4


# ---------------------------------------------------------------- Disk Arbitration

VOID = ctypes.c_void_p
POINTERS = ctypes.POINTER(VOID)  # an array of them
UTF8 = 0x08000100  # kCFStringEncodingUTF8
NOT_PERMITTED = 0xF8DA0008  # kDAReturnNotPermitted
# What Disk Arbitration calls to ask whether a disk may be mounted: the disk and a
# context in, and a "dissenter" back to refuse, or nothing to allow it.
MOUNT_APPROVAL = ctypes.CFUNCTYPE(VOID, VOID, VOID)


def frameworks():
    """Core Foundation and Disk Arbitration, with what's called in them described to
    ctypes, or None off a Mac."""
    try:
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        da = ctypes.CDLL("/System/Library/Frameworks/DiskArbitration.framework/DiskArbitration")
        calls: list[tuple[Any, Any, list[Any]]] = [  # each, what it gives, what it takes
            (cf.CFRelease, None, [VOID]),
            (cf.CFDictionaryGetValue, VOID, [VOID, VOID]),
            (cf.CFDictionaryCreate, VOID, [VOID, POINTERS, POINTERS, ctypes.c_long, VOID, VOID]),
            (cf.CFStringCreateWithCString, VOID, [VOID, ctypes.c_char_p, ctypes.c_uint32]),
            (cf.CFRunLoopGetCurrent, VOID, []),
            (cf.CFRunLoopRunInMode, ctypes.c_int32, [VOID, ctypes.c_double, ctypes.c_bool]),
            (da.DASessionCreate, VOID, [VOID]),
            (da.DASessionScheduleWithRunLoop, None, [VOID, VOID, VOID]),
            (da.DASessionUnscheduleFromRunLoop, None, [VOID, VOID, VOID]),
            (da.DADiskCreateFromBSDName, VOID, [VOID, VOID, ctypes.c_char_p]),
            (da.DADiskCopyDescription, VOID, [VOID]),
            (da.DARegisterDiskMountApprovalCallback, None, [VOID, VOID, MOUNT_APPROVAL, VOID]),
            (da.DAUnregisterApprovalCallback, None, [VOID, MOUNT_APPROVAL, VOID]),
            (da.DADissenterCreate, VOID, [VOID, ctypes.c_uint32, VOID]),
        ]
    except (OSError, AttributeError):
        return None
    for call, gives, takes in calls:
        call.restype, call.argtypes = gives, takes
    return cf, da


def constant(library, name):
    """A constant that's a pointer, such as a dictionary's key, or None if there's none."""
    try:
        return VOID.in_dll(library, name).value
    except ValueError:  # not in this macOS
        return None


def mac_repairing(names):
    """Whether Disk Arbitration says macOS is repairing one of the Mac disks or
    volumes `names` (disk7s1). From macOS 26 FSKit checks a FAT disk inside its own
    process, with no fsck to see; this is how to see it. False before macOS 26, which
    doesn't say, and anywhere Disk Arbitration can't be asked."""
    found = frameworks()
    if not found:
        return False
    cf, da = found
    key = constant(da, "kDADiskDescriptionRepairRunningKey")  # macOS 26+
    true = constant(cf, "kCFBooleanTrue")
    session = da.DASessionCreate(None) if key and true else None
    if not session:
        return False
    try:
        for name in names:
            disk = da.DADiskCreateFromBSDName(None, session, name.encode())
            about = da.DADiskCopyDescription(disk) if disk else None
            repairing = bool(about) and cf.CFDictionaryGetValue(about, key) == true
            for made in (about, disk):
                if made:
                    cf.CFRelease(made)
            if repairing:
                return True
        return False
    finally:
        cf.CFRelease(session)


class MountBlock:
    """Keeps macOS from mounting anything on one drive, until stop().

    Before macOS mounts a disk it asks every program that has said it wants to be asked,
    and only then checks it, repairs it (which writes to it) and mounts it. This says
    no, for the drive the disk `name` (disk7) is in: its partitions and its APFS
    volumes, which have the same "device path", and no other drive. It's this process
    that's asked, so the block can't outlive it, however it ends."""

    def __init__(self, name):
        self.name = name
        self.on = False
        self._told, self._over = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        """Starts the block, and returns whether it's on."""
        self._thread.start()
        self._told.wait(5)
        return self.on

    def stop(self):
        """Ends the block. The disk can be mounted again once this returns."""
        self._over.set()
        if self._thread.ident is not None:  # it was started
            self._thread.join(5)

    def _run(self):
        try:
            self._block()
        except Exception:  # without the block, the disk is read as before there was one
            log.exception("couldn't keep macOS from mounting %s", self.name)
        self.on = False
        self._told.set()

    def _block(self):
        found = frameworks()
        if not found:
            return
        cf, da = found
        kept = []  # what to release at the end

        def keep(made):
            if not made:
                raise OSError("Disk Arbitration didn't answer")
            kept.append(made)
            return made

        def refuse(disk, context):
            log.info("macOS asked to mount something on %s, and was told no", self.name)
            why = cf.CFStringCreateWithCString(None, b"ADI is reading this disk", UTF8)
            no = da.DADissenterCreate(None, NOT_PERMITTED, why)
            cf.CFRelease(why)
            return no  # macOS releases it

        answer = MOUNT_APPROVAL(refuse)  # kept here: macOS holds only its address
        key, mode = (
            constant(da, "kDADiskDescriptionDevicePathKey"),
            constant(cf, "kCFRunLoopDefaultMode"),
        )
        try:
            session = keep(da.DASessionCreate(None))
            disk = keep(da.DADiskCreateFromBSDName(None, session, self.name.encode()))
            path = cf.CFDictionaryGetValue(keep(da.DADiskCopyDescription(disk)), key)
            if not path:  # matching on nothing would block every disk on the Mac
                raise OSError(f"macOS doesn't say which drive {self.name} is in")
            callbacks = [
                ctypes.addressof(ctypes.c_char.in_dll(cf, f"kCFTypeDictionary{x}CallBacks"))
                for x in ("Key", "Value")
            ]
            this_drive = keep(
                cf.CFDictionaryCreate(None, (VOID * 1)(key), (VOID * 1)(path), 1, *callbacks)
            )
            loop = cf.CFRunLoopGetCurrent()
            da.DARegisterDiskMountApprovalCallback(session, this_drive, answer, None)
            da.DASessionScheduleWithRunLoop(session, loop, mode)
            log.info("macOS won't mount anything on %s until ADI is done", self.name)
            self.on = True
            self._told.set()
            while not self._over.is_set():
                cf.CFRunLoopRunInMode(mode, 0.25, False)
            da.DAUnregisterApprovalCallback(session, answer, None)
            da.DASessionUnscheduleFromRunLoop(session, loop, mode)
        finally:
            for made in reversed(kept):
                cf.CFRelease(made)
