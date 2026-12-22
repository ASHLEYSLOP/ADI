"""Mac-only helpers, written with ctypes so ADI needs no extra packages: who keeps a
volume from unmounting (libproc), and whether macOS is repairing a disk (Disk
Arbitration). Off a Mac they say they can't tell."""

import ctypes
import logging
import os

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


def mac_repairing(names):
    """Whether Disk Arbitration says macOS is repairing one of the Mac disks or
    volumes `names` (disk7s1). From macOS 26 FSKit checks a FAT disk inside its own
    process, with no fsck to see; this is how to see it. False before macOS 26, which
    doesn't say, and anywhere Disk Arbitration can't be asked."""
    void = ctypes.c_void_p
    try:
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        da = ctypes.CDLL("/System/Library/Frameworks/DiskArbitration.framework/DiskArbitration")
        key = void.in_dll(da, "kDADiskDescriptionRepairRunningKey").value  # macOS 26+
        true = void.in_dll(cf, "kCFBooleanTrue").value
    except (OSError, ValueError, AttributeError):
        return False
    cf.CFRelease.argtypes = [void]
    cf.CFDictionaryGetValue.argtypes, cf.CFDictionaryGetValue.restype = [void, void], void
    da.DASessionCreate.argtypes, da.DASessionCreate.restype = [void], void
    da.DADiskCreateFromBSDName.argtypes = [void, void, ctypes.c_char_p]
    da.DADiskCreateFromBSDName.restype = void
    da.DADiskCopyDescription.argtypes, da.DADiskCopyDescription.restype = [void], void
    session = da.DASessionCreate(None)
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
