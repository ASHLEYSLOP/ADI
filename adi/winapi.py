"""Windows-only helpers, written with ctypes so ADI needs no extra packages.

Covers: listing removable and CD drives, locking a disk for ADI alone, naming what has
a disk open, reading a drive sector by sector, ejecting a disc, finding the Downloads
folder, and asking for admin rights (UAC).
"""

import ctypes
import logging
import msvcrt
import os
import struct
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from typing import NamedTuple

from adi.common import data_sector
from adi.rawdev import size_from_geometry

# Only ever imported on Windows; this also tells the type checker to skip it elsewhere.
assert sys.platform == "win32"

log = logging.getLogger(__name__)

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
ntdll = ctypes.WinDLL("ntdll")
version = ctypes.WinDLL("version", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
ole32 = ctypes.WinDLL("ole32")

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000  # needed to lock a volume; ADI never writes with it
FILE_READ_ATTRIBUTES = 0x80
FILE_SHARE_READ, FILE_SHARE_WRITE = 1, 2
OPEN_EXISTING = 3
INVALID_HANDLE = ctypes.c_void_p(-1).value

DRIVE_REMOVABLE, DRIVE_CDROM = 2, 5
FILE_DEVICE_DISK = 0x07

IOCTL_DISK_GET_DRIVE_GEOMETRY = 0x00070000
IOCTL_DISK_GET_DRIVE_GEOMETRY_EX = 0x000700A0
IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C
IOCTL_CDROM_GET_DRIVE_GEOMETRY = 0x0002404C
IOCTL_CDROM_READ_TOC = 0x00024000
IOCTL_CDROM_GET_LAST_SESSION = 0x00024038
IOCTL_CDROM_GET_CONFIGURATION = 0x00024058
IOCTL_STORAGE_CHECK_VERIFY2 = 0x002D0800
IOCTL_STORAGE_GET_DEVICE_NUMBER = 0x002D1080
IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400
IOCTL_STORAGE_EJECT_MEDIA = 0x002D4808
FSCTL_ALLOW_EXTENDED_DASD_IO = 0x00090083
FSCTL_LOCK_VOLUME = 0x00090018
FSCTL_UNLOCK_VOLUME = 0x0009001C
IOCTL_DISK_IS_WRITABLE = 0x00070024
ERROR_WRITE_PROTECT = 19
DUPLICATE_SAME_ACCESS = 2

MEM_COMMIT, MEM_RESERVE, MEM_RELEASE, PAGE_READWRITE = 0x1000, 0x2000, 0x8000, 0x04

k32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
]
k32.CreateFileW.restype = wintypes.HANDLE
k32.DeviceIoControl.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
]
k32.DeviceIoControl.restype = wintypes.BOOL
k32.ReadFile.argtypes = [
    wintypes.HANDLE,
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
]
k32.ReadFile.restype = wintypes.BOOL
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.FindFirstVolumeW.argtypes = [wintypes.LPWSTR, wintypes.DWORD]
k32.FindFirstVolumeW.restype = wintypes.HANDLE
k32.FindNextVolumeW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD]
k32.FindNextVolumeW.restype = wintypes.BOOL
k32.FindVolumeClose.argtypes = [wintypes.HANDLE]
k32.GetVolumeNameForVolumeMountPointW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.LPWSTR,
    wintypes.DWORD,
]
k32.GetVolumeNameForVolumeMountPointW.restype = wintypes.BOOL
k32.GetVolumePathNamesForVolumeNameW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.LPWSTR,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
]
k32.GetVolumePathNamesForVolumeNameW.restype = wintypes.BOOL
k32.GetCurrentProcess.restype = wintypes.HANDLE
k32.DuplicateHandle.argtypes = [
    wintypes.HANDLE,
    wintypes.HANDLE,
    wintypes.HANDLE,
    ctypes.POINTER(wintypes.HANDLE),
    wintypes.DWORD,
    wintypes.BOOL,
    wintypes.DWORD,
]
k32.DuplicateHandle.restype = wintypes.BOOL
k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
k32.GetLogicalDrives.restype = wintypes.DWORD
k32.GetVolumeInformationW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.LPWSTR,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.LPVOID,
    wintypes.LPVOID,
    wintypes.LPWSTR,
    wintypes.DWORD,
]
k32.GetDiskFreeSpaceExW.argtypes = [
    wintypes.LPCWSTR,
    ctypes.POINTER(ctypes.c_ulonglong),
    ctypes.POINTER(ctypes.c_ulonglong),
    ctypes.POINTER(ctypes.c_ulonglong),
]
k32.VirtualAlloc.argtypes = [wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
k32.VirtualAlloc.restype = wintypes.LPVOID
k32.VirtualFree.argtypes = [wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD]
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.SetErrorMode.argtypes = [wintypes.UINT]
k32.SetErrorMode.restype = wintypes.UINT


class OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


def _err(what):
    code = ctypes.get_last_error()
    e = OSError(None, f"{what}: {ctypes.FormatError(code).strip()}")
    e.winerror = code
    return e


def quiet_errors():
    """Stops Windows popping up "There is no disk in the drive" boxes."""
    k32.SetErrorMode(0x0001 | 0x8000)  # SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX


def open_handle(path, access):
    h = k32.CreateFileW(
        path, access, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None
    )
    if h in (None, INVALID_HANDLE):
        return None
    return h


def ioctl(h, code, inbuf=None, outsize=0):
    """Returns the output bytes, or None if the call failed."""
    out = ctypes.create_string_buffer(outsize) if outsize else None
    got = wintypes.DWORD(0)
    inp = ctypes.create_string_buffer(inbuf, len(inbuf)) if inbuf else None
    ok = k32.DeviceIoControl(
        h, code, inp, len(inbuf) if inbuf else 0, out, outsize, ctypes.byref(got), None
    )
    if not ok:
        return None
    return out.raw[: got.value] if out is not None else b""


def device_number(h):
    out = ioctl(h, IOCTL_STORAGE_GET_DEVICE_NUMBER, outsize=12)
    if not out or len(out) < 8:
        return None
    dtype, num = struct.unpack_from("<II", out)
    return dtype, num


def device_properties(h):
    """Vendor, product, serial number and whether the media is removable, from
    STORAGE_DEVICE_DESCRIPTOR."""
    query = struct.pack("<II4x", 0, 0)  # StorageDeviceProperty, PropertyStandardQuery
    out = ioctl(h, IOCTL_STORAGE_QUERY_PROPERTY, query, 1024)
    if not out or len(out) < 32:
        return None

    def text(offset):
        if not offset or offset >= len(out):
            return ""
        end = out.find(b"\0", offset)
        return out[offset : end if end >= 0 else None].decode("ascii", "replace").strip()

    removable = out[10] != 0
    vendor_off, product_off, rev_off, serial_off = struct.unpack_from("<IIII", out, 12)
    return {
        "vendor": text(vendor_off),
        "product": text(product_off),
        "revision": text(rev_off),
        "serial": text(serial_off),
        "removable": removable,
    }


def volume_label(letter):
    buf = ctypes.create_unicode_buffer(261)
    if k32.GetVolumeInformationW(letter + "\\", buf, 261, None, None, None, None, 0):
        return buf.value
    return ""


def volume_size(letter):
    total = ctypes.c_ulonglong(0)
    if k32.GetDiskFreeSpaceExW(letter + "\\", None, ctypes.byref(total), None):
        return total.value
    return 0


def list_drives():
    """Every CD or removable drive letter, with or without a disk in it."""
    quiet_errors()
    drives = []
    mask = k32.GetLogicalDrives()
    for i in range(26):
        if not mask & (1 << i):
            continue
        letter = f"{chr(65 + i)}:"
        dtype = k32.GetDriveTypeW(letter + "\\")
        if dtype not in (DRIVE_REMOVABLE, DRIVE_CDROM):
            continue
        info = {
            "letter": letter,
            "cdrom": dtype == DRIVE_CDROM,
            "present": False,
            "devtype": None,
            "devnum": None,
            "vendor": "",
            "product": "",
            "serial": "",
            "label": "",
            "size": 0,
            "physical_ok": False,
        }
        h = open_handle("\\\\.\\" + letter, FILE_READ_ATTRIBUTES)
        if h:
            try:
                info["present"] = ioctl(h, IOCTL_STORAGE_CHECK_VERIFY2) is not None
                dn = device_number(h)
                if dn:
                    info["devtype"], info["devnum"] = dn
                props = device_properties(h)
                if props:
                    info["vendor"], info["product"] = props["vendor"], props["product"]
                    info["serial"] = props["serial"]
            finally:
                k32.CloseHandle(h)
        if info["present"]:
            info["label"] = volume_label(letter)
            info["size"] = volume_size(letter)
            info["physical_ok"] = (
                not info["cdrom"] and letter not in ("A:", "B:") and _physical_drive_matches(info)
            )
        drives.append(info)
    return drives


def _physical_drive_matches(info):
    """True only if \\\\.\\PhysicalDriveN is safely the same removable device as the letter.

    Floppy drives number themselves separately, so PhysicalDrive0 is usually the
    computer's own disk. We never use a PhysicalDrive unless it says it is removable
    and has the same product name and number as the drive letter.
    """
    if info["devtype"] != FILE_DEVICE_DISK or info["devnum"] is None:
        return False
    h = open_handle(f"\\\\.\\PhysicalDrive{info['devnum']}", 0)
    if not h:
        return False
    try:
        props = device_properties(h)
        dn = device_number(h)
        return bool(
            props
            and props["removable"]
            and props["product"] == info["product"]
            and dn
            and dn[1] == info["devnum"]
        )
    finally:
        k32.CloseHandle(h)


# Volumes ADI has locked (\\.\E:), and the handle holding each lock. While a volume
# is locked, Windows lets nothing else open it, ADI included, so a read of it goes
# through a copy of that handle (RawWinDevice).
LOCKED: dict[str, int] = {}


def is_writable(letter):
    """False if the disk in `letter` (E:) is write-protected; True otherwise, or if
    Windows won't say."""
    h = open_handle("\\\\.\\" + letter, GENERIC_READ)
    if not h:
        return True
    try:
        return ioctl(h, IOCTL_DISK_IS_WRITABLE) is not None or (
            ctypes.get_last_error() != ERROR_WRITE_PROTECT
        )
    finally:
        k32.CloseHandle(h)


def volumes_on(devnum):
    """Every volume on disk number `devnum`, with a drive letter or not, as paths to open
    (\\\\?\\Volume{…})."""
    name = ctypes.create_unicode_buffer(261)
    search = k32.FindFirstVolumeW(name, len(name))
    if search in (None, INVALID_HANDLE):
        return []
    found = []
    try:
        while True:
            path = name.value.rstrip("\\")
            h = open_handle(path, FILE_READ_ATTRIBUTES)
            if h:
                try:
                    if device_number(h) == (FILE_DEVICE_DISK, devnum):
                        found.append(path)
                finally:
                    k32.CloseHandle(h)
            if not k32.FindNextVolumeW(search, name, len(name)):
                return found
    finally:
        k32.FindVolumeClose(search)


def other_volumes(letter, devnum):
    """The volumes on disk number `devnum` besides the one in `letter` (E:)."""
    name = ctypes.create_unicode_buffer(261)
    if not k32.GetVolumeNameForVolumeMountPointW(letter + "\\", name, len(name)):
        return []  # which one is `letter` isn't known, and locking it twice would fail
    picked = name.value.rstrip("\\").upper()
    return [path for path in volumes_on(devnum) if path.upper() != picked]


def mounted_at(volume):
    """Where the volume at `volume` (\\\\?\\Volume{…}) is mounted: its drive letter (F:\\),
    and any folders."""
    need = wintypes.DWORD(0)
    k32.GetVolumePathNamesForVolumeNameW(volume + "\\", None, 0, ctypes.byref(need))
    names = ctypes.create_unicode_buffer(need.value or 1)
    if not k32.GetVolumePathNamesForVolumeNameW(
        volume + "\\", names, len(names), ctypes.byref(need)
    ):
        return []
    return [name for name in ctypes.wstring_at(names, len(names)).split("\0") if name]


class VolumeLock:
    """Asks Windows for a volume (\\\\.\\E:) for ADI alone, and holds it until release().

    Windows refuses the first lock on purpose: it tells whatever has the volume open to
    let go, and a lock asked for again a moment later usually works. So try() is
    called again and again. It returns 0 once the volume is locked, or else the
    Windows error: 5 or 32 while something has it open, 21 while the disk isn't
    ready, 87 if the handle lacks the access a lock needs (ADI's mistake, not busy).
    """

    def __init__(self, path):
        self.path = path
        self.h = None

    @property
    def opened(self):
        """Whether the volume could be opened to lock it. Opening it to write is
        refused (error 5) where a policy denies writing to removable disks: that isn't
        busy, and trying again won't help."""
        return self.h is not None

    def try_lock(self):
        if self.h is None:
            h = k32.CreateFileW(
                self.path,
                GENERIC_READ | GENERIC_WRITE,
                FILE_SHARE_READ | FILE_SHARE_WRITE,
                None,
                OPEN_EXISTING,
                0,
                None,
            )
            if h in (None, INVALID_HANDLE):
                return ctypes.get_last_error()
            self.h = h
        if ioctl(self.h, FSCTL_LOCK_VOLUME) is None:
            return ctypes.get_last_error()
        LOCKED[self.path.upper()] = self.h
        return 0

    def release(self):
        if self.h is None:
            return
        if LOCKED.pop(self.path.upper(), None) is not None:
            ioctl(self.h, FSCTL_UNLOCK_VOLUME)
        k32.CloseHandle(self.h)
        self.h = None


# ---------------------------------------------------------------- what has a disk open

# ntdll's names (winternl.h, ntifs.h) and values for what's asked below.
SYSTEM_EXTENDED_HANDLES = 64  # SystemExtendedHandleInformation
OBJECT_NAME = 1  # ObjectNameInformation
STATUS_INFO_LENGTH_MISMATCH = 0xC0000004  # the answer didn't fit
PROCESS_DUP_HANDLE, PROCESS_QUERY_LIMITED_INFORMATION = 0x40, 0x1000
PROCESS_NAME_NATIVE = 1
FILE_WRITE_DATA, FILE_APPEND_DATA = 2, 4
# One SYSTEM_HANDLE_TABLE_ENTRY_INFO_EX: its object, process id, handle, access, two
# numbers of which the second is its type, attributes and a reserved field.
HANDLE_ENTRY = struct.Struct("@PNNIHHII")
# Asking what another program's handle is can wait forever, if it's a pipe being read. Those
# have this access, which a file opened the usual ways doesn't, so they aren't asked about.
PIPE_READ_ACCESS = 0x120189  # FILE_GENERIC_READ | FILE_WRITE_ATTRIBUTES
# Any other that hasn't answered in this many seconds is skipped, and the whole search
# ends after so many. (An answer takes about 0.02 ms, and a computer has thousands.)
HANDLE_ANSWERS_WITHIN = 0.2
SEARCH_FOR_AT_MOST = 5


class UNICODE_STRING(ctypes.Structure):
    _fields_ = [
        ("Length", wintypes.USHORT),
        ("MaximumLength", wintypes.USHORT),
        ("Buffer", ctypes.c_void_p),
    ]


ntdll.NtQuerySystemInformation.argtypes = [
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.ULONG,
    ctypes.POINTER(wintypes.ULONG),
]
ntdll.NtQuerySystemInformation.restype = ctypes.c_ulong
ntdll.NtQueryObject.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.ULONG,
    ctypes.POINTER(wintypes.ULONG),
]
ntdll.NtQueryObject.restype = ctypes.c_ulong
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.OpenProcess.restype = wintypes.HANDLE
k32.QueryDosDeviceW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
k32.QueryDosDeviceW.restype = wintypes.DWORD
k32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
version.GetFileVersionInfoW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
]
version.GetFileVersionInfoW.restype = wintypes.BOOL
version.VerQueryValueW.argtypes = [
    ctypes.c_void_p,
    wintypes.LPCWSTR,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(wintypes.UINT),
]
version.VerQueryValueW.restype = wintypes.BOOL


class User(NamedTuple):
    """A process with something on a volume open."""

    pid: int
    program: str  # its path, or "" if Windows won't say
    name: str  # what the program calls itself ("Notepad"), or ""
    writing: bool


def volume_users(paths):
    """What has something on the volumes at `paths` (\\\\.\\E:) open, or runs from them,
    ADI left out.

    Windows has no simple way to ask, so like Rufus this goes through every file open on
    the computer. (NtQueryInformationFile can list a file's users, but asked about a
    volume it names programs that have nothing on it open.)"""
    devices = {name for name in map(_device_name, paths) if name}

    def on_them(name):
        return any(name == d or name.startswith(d + "\\") for d in devices)

    found: dict[int, bool] = {}  # each process id, and whether it's writing
    handles = _file_handles()
    for pid in {pid for pid, _, _ in handles}:
        if on_them(_program(pid, PROCESS_NAME_NATIVE)):
            found[pid] = False

    def look(pid, access, name):
        if on_them(name):
            # Something with the volume itself open isn't writing a file: File Explorer
            # opens it to ask about the disk.
            writing = bool(access & (FILE_WRITE_DATA | FILE_APPEND_DATA)) and name not in devices
            found[pid] = found.get(pid, False) or writing

    _name_each(handles, look)
    users = []
    for pid, writing in sorted(found.items()):
        program = _program(pid)
        users.append(User(pid, program, _description(program), writing))
    return users


def _device_name(path):
    """The system's own name for a volume: \\Device\\HarddiskVolume7 for \\\\.\\E:, or ""."""
    name = ctypes.create_unicode_buffer(261)
    return name.value if k32.QueryDosDeviceW(path[4:], name, len(name)) else ""


def _file_handles():
    """Every file open in other processes, as (process id, handle, access)."""
    me = os.getpid()
    with open(os.devnull, "rb") as f:  # its handle's type, a number, is a file's
        mine = msvcrt.get_osfhandle(f.fileno())
        every = _handles()
    kinds = {kind for _, pid, handle, _, _, kind, _, _ in every if (pid, handle) == (me, mine)}
    return [
        (pid, handle, access)
        for _, pid, handle, access, _, kind, _, _ in every
        if kind in kinds and pid != me and access != PIPE_READ_ACCESS
    ]


def _handles():
    """Every open handle on the computer (HANDLE_ENTRY), or [] if Windows won't say."""
    room, need = 1 << 20, wintypes.ULONG(0)
    while room <= 1 << 28:
        out = ctypes.create_string_buffer(room)
        code = ntdll.NtQuerySystemInformation(
            SYSTEM_EXTENDED_HANDLES, out, room, ctypes.byref(need)
        )
        if code == STATUS_INFO_LENGTH_MISMATCH:
            room = max(room * 2, need.value + (1 << 16))  # more open every moment
            continue
        if code != 0:
            log.warning("Windows didn't list what's open: status %#x", code)
            return []
        count, start = ctypes.c_size_t.from_buffer(out).value, 2 * ctypes.sizeof(ctypes.c_size_t)
        table = memoryview(out)[start : start + count * HANDLE_ENTRY.size]
        return list(HANDLE_ENTRY.iter_unpack(table))
    return []


# Handles that haven't answered yet, as (process id, handle), and the thread left waiting
# for each. ADI searches every 2 seconds while its question is open, so later searches
# leave these out: each would only leave one more thread behind.
STUCK: dict[tuple[int, int], threading.Thread] = {}


def _name_each(handles, each):
    """Calls each(process id, access, name) for each of `handles` with a name. It asks in
    a thread of its own, so a handle that never answers can be left behind (STUCK)."""
    for key in [key for key, thread in STUCK.items() if not thread.is_alive()]:
        del STUCK[key]  # it answered after all
    handles = sorted(h for h in handles if h[:2] not in STUCK)  # one process at a time
    asking = [0]  # which handle is being asked about
    give_up = time.monotonic() + SEARCH_FOR_AT_MOST

    def ask(start, left):
        opened, process = None, None  # only one, as a thread left behind keeps it open
        for i in range(start, len(handles)):
            if left.is_set():
                break
            asking[0] = i
            pid, handle, access = handles[i]
            if pid != opened:
                if process:
                    k32.CloseHandle(process)
                opened, process = pid, k32.OpenProcess(PROCESS_DUP_HANDLE, False, pid)
            name = _handle_name(process, handle) if process else ""
            if name and not left.is_set():
                each(pid, access, name)
        if process:
            k32.CloseHandle(process)

    start = 0
    while start < len(handles):
        left, asking[0] = threading.Event(), start
        thread = threading.Thread(target=ask, args=(start, left), daemon=True)
        thread.start()
        while thread.is_alive():
            before = asking[0]
            thread.join(HANDLE_ANSWERS_WITHIN)
            late, now = time.monotonic() > give_up, asking[0]
            if thread.is_alive() and (late or now == before):
                left.set()
                STUCK[handles[now][:2]] = thread
                log.info("a handle of process %s didn't answer", handles[now][0])
                if late:
                    log.warning("stopped looking for what has the disk open: it took too long")
                    return
                break
        else:
            return
        start = now + 1


def _handle_name(process, handle):
    """The name of what the open process `process` has open as `handle`, or ""."""
    copy = wintypes.HANDLE()
    me = k32.GetCurrentProcess()
    if not k32.DuplicateHandle(
        process, handle, me, ctypes.byref(copy), 0, False, DUPLICATE_SAME_ACCESS
    ):
        return ""
    try:
        out = ctypes.create_string_buffer(1 << 16)
        if ntdll.NtQueryObject(copy, OBJECT_NAME, out, len(out), None) != 0:
            return ""
        name = UNICODE_STRING.from_buffer(out)
        return ctypes.wstring_at(name.Buffer, name.Length // 2) if name.Buffer else ""
    finally:
        k32.CloseHandle(copy)


def _program(pid, form=0):
    """A process's program, or "" if Windows won't say (it's gone, or it's the system)."""
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        path, size = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
        ok = k32.QueryFullProcessImageNameW(h, form, path, ctypes.byref(size))
        return path.value if ok else ""
    finally:
        k32.CloseHandle(h)


def _description(program):
    """What a program calls itself ("Notepad"), from its version information, or ""."""
    size = version.GetFileVersionInfoSizeW(program, None) if program else 0
    if not size:
        return ""
    info = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(program, 0, size, info):
        return ""
    at, length = ctypes.c_void_p(), wintypes.UINT(0)

    def value(key):
        ok = version.VerQueryValueW(info, key, ctypes.byref(at), ctypes.byref(length))
        return bool(ok and at.value and length.value)

    if not value("\\VarFileInfo\\Translation"):  # which language its texts are in
        return ""
    language, codepage = struct.unpack("<HH", ctypes.string_at(at, 4))
    if not value(f"\\StringFileInfo\\{language:04x}{codepage:04x}\\FileDescription"):
        return ""
    return ctypes.wstring_at(at).strip()


# ---------------------------------------------------------------- reading a drive


def copy_of_lock(path):
    """A new handle to the volume at `path` if ADI has locked it, else None."""
    held = LOCKED.get(path.upper())
    if held is None:
        return None
    me, copy = k32.GetCurrentProcess(), wintypes.HANDLE()
    if not k32.DuplicateHandle(me, held, me, ctypes.byref(copy), 0, False, DUPLICATE_SAME_ACCESS):
        raise _err(f"could not use the locked {path}")
    return copy.value


class RawWinDevice:
    """Reads a drive (\\\\.\\E:, \\\\.\\CdRom0 or \\\\.\\PhysicalDrive2) at any sector."""

    MAX_READ = 1024 * 1024

    def __init__(self, path, kind):
        quiet_errors()
        self.path = path
        self.h = copy_of_lock(path) or open_handle(path, GENERIC_READ)
        if not self.h:
            raise _err(f"could not open {path}")
        ioctl(self.h, FSCTL_ALLOW_EXTENDED_DASD_IO)  # read past the end of the filesystem
        self.sector_size = self._sector_size(kind)
        self.size = self._size()
        if not self.size:
            self.close()
            raise OSError(f"could not tell exactly how big {path} is, so didn't guess")
        self.disk_size = self._disk_size() or self.size
        # Page-aligned buffer: some drives refuse unaligned reads.
        self.buf = k32.VirtualAlloc(None, self.MAX_READ, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE)

    def _sector_size(self, kind):
        for code in (IOCTL_DISK_GET_DRIVE_GEOMETRY, IOCTL_CDROM_GET_DRIVE_GEOMETRY):
            out = ioctl(self.h, code, outsize=24)
            if out and len(out) >= 24:
                bps = struct.unpack_from("<I", out, 20)[0]
                if bps in (512, 1024, 2048, 4096):
                    return bps
        return data_sector(kind)

    def _size(self):
        out = ioctl(self.h, IOCTL_DISK_GET_LENGTH_INFO, outsize=8)
        if out and len(out) == 8:
            return struct.unpack("<q", out)[0]
        out = ioctl(self.h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, outsize=256)
        if out and len(out) >= 32:
            return struct.unpack_from("<q", out, 24)[0]
        # Last, a floppy's layout (only exact for floppies: see size_from_geometry).
        return size_from_geometry(ioctl(self.h, IOCTL_DISK_GET_DRIVE_GEOMETRY, outsize=24))

    def _disk_size(self):
        """The size of the whole disk, or 0 if Windows won't say. Asked about a volume
        (\\\\.\\E:), this answers for the disk it's on, and the length is only the volume's."""
        if "PhysicalDrive" in self.path:  # it is the whole disk
            return self.size
        out = ioctl(self.h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, outsize=256)
        return struct.unpack_from("<q", out, 24)[0] if out and len(out) >= 32 else 0

    def read_at(self, offset, length):
        if length > self.MAX_READ:
            raise ValueError("read too large")
        ov = OVERLAPPED(Offset=offset & 0xFFFFFFFF, OffsetHigh=offset >> 32)
        got = wintypes.DWORD(0)
        if not k32.ReadFile(self.h, self.buf, length, ctypes.byref(got), ctypes.byref(ov)):
            raise _err(f"read at {offset}")
        return ctypes.string_at(self.buf, got.value)

    def close(self):
        if getattr(self, "buf", None):
            k32.VirtualFree(self.buf, 0, MEM_RELEASE)
            self.buf = None
        if self.h:
            k32.CloseHandle(self.h)
            self.h = None


def read_toc(letter):
    """The CD's table of contents, as a CDROM_TOC (4 + 100 * 8 bytes), or None."""
    h = open_handle("\\\\.\\" + letter, GENERIC_READ)
    if not h:
        return None
    try:
        return ioctl(h, IOCTL_CDROM_READ_TOC, outsize=804)
    finally:
        k32.CloseHandle(h)


def sessions(letter):
    """The CD's first and last complete session numbers, or None."""
    h = open_handle("\\\\.\\" + letter, GENERIC_READ)
    if not h:
        return None
    try:
        out = ioctl(h, IOCTL_CDROM_GET_LAST_SESSION, outsize=12)  # CDROM_TOC_SESSION_DATA
        return (out[2], out[3]) if out and len(out) >= 4 else None
    finally:
        k32.CloseHandle(h)


def disc_profile(letter):
    """The MMC profile of the disc in the drive (see disc.CD_PROFILES), or None."""
    h = open_handle("\\\\.\\" + letter, GENERIC_READ)
    if not h:
        return None
    try:
        # GET_CONFIGURATION_IOCTL_INPUT: the profile list feature (0), only that one
        # (SCSI_GET_CONFIGURATION_REQUEST_TYPE_ONE, 2), then two reserved pointers.
        query = struct.pack("<II", 0, 2) + bytes(2 * ctypes.sizeof(ctypes.c_void_p))
        out = ioctl(h, IOCTL_CDROM_GET_CONFIGURATION, query, 1024)
        # GET_CONFIGURATION_HEADER: DataLength[4], Reserved[2], CurrentProfile[2].
        return struct.unpack_from(">H", out, 6)[0] if out and len(out) >= 8 else None
    finally:
        k32.CloseHandle(h)


def eject(letter):
    h = open_handle("\\\\.\\" + letter, GENERIC_READ)
    if h:
        try:
            ioctl(h, IOCTL_STORAGE_EJECT_MEDIA)
        finally:
            k32.CloseHandle(h)


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def downloads_folder():
    # FOLDERID_Downloads {374DE290-123F-4565-9164-39C4925E467B}
    guid = GUID(
        0x374DE290,
        0x123F,
        0x4565,
        (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B),
    )
    path = ctypes.c_wchar_p()
    shell32.SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(GUID),
        wintypes.DWORD,
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_wchar_p),
    ]
    if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path)) != 0:
        raise OSError("no Downloads folder")
    try:
        return path.value
    finally:
        ole32.CoTaskMemFree(path)


def is_elevated():
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:  # ruff: ignore[BLE001] baseline: review in the cleanup
        return False


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", wintypes.LPVOID),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


class ElevatedProcess:
    """A process started with "Run as administrator". Raises PermissionError if declined."""

    def __init__(self, argv):
        info = SHELLEXECUTEINFOW()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = 0x00000040 | 0x00000100  # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
        info.lpVerb = "runas"
        info.lpFile = argv[0]
        info.lpParameters = subprocess.list2cmdline(argv[1:])
        info.nShow = 0  # SW_HIDE
        shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
        shell32.ShellExecuteExW.restype = wintypes.BOOL
        if not shell32.ShellExecuteExW(ctypes.byref(info)):
            code = ctypes.get_last_error()
            if code == 1223:  # ERROR_CANCELLED: they said No
                raise PermissionError("declined")
            raise _err("could not start the imaging process")
        self.h = info.hProcess

    def wait(self):
        k32.WaitForSingleObject(self.h, 0xFFFFFFFF)
        code = wintypes.DWORD(0)
        k32.GetExitCodeProcess(self.h, ctypes.byref(code))
        return code.value

    def kill(self):
        try:
            k32.TerminateProcess(self.h, 1)
        except Exception:  # ruff: ignore[BLE001, S110] baseline: review in the cleanup
            pass
