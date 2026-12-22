"""Things every part of ADI shares: platform flags, the Target record, names and paths."""

import base64
import datetime
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import NamedTuple

from adi import __version__

APP_NAME = "Ashley's Disk Imager"
VERSION = __version__

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")

# Bytes in a sector, when a drive doesn't say: the data part of a CD or DVD sector,
# and the sector of a floppy, card or stick.
DATA_SECTOR = {"optical": 2048, "removable": 512}
RAW_CD_SECTOR = 2352  # a whole CD sector: the 2048 of data plus its header and error codes


def data_sector(kind):
    return DATA_SECTOR.get(kind, 512)


# Keeps console tools from flashing a black window on Windows.
NO_WINDOW = 0x08000000 if IS_WIN else 0

# Set for ADI's --gw role when the worker starts it: gw then takes a line from the
# worker, or the worker going away, as Ctrl-C (main.stop_on_input).
STOP_ON_INPUT = "ADI_GW_STOP_ON_INPUT"


class Status(StrEnum):
    """How a reading method, or a whole job, turned out. Each is also a plain string,
    which is how it travels to the window."""

    COMPLETE = "complete"  # every sector read
    PARTIAL = "partial"  # some sectors unreadable; the rest were saved
    FAILED = "failed"  # nothing usable


class Cancelled(Exception):
    """The person closed the window while imaging."""


class TimeLimit(Exception):
    """ADI has spent as long as it may on parts of the disk that won't read (RetryClock)."""


class DiskGone(Exception):
    """The disk or drive went away partway through."""


class UserError(Exception):
    """A problem the window explains in plain words. `code` picks the message."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass
class Target:
    """One disk we could image."""

    kind: str  # "optical" (CD/DVD), "removable" (floppy, Zip, card) or "flux" (Greaseweazle)
    id: str  # macOS "disk4", Windows "E:", Linux "/dev/sr0", Greaseweazle serial port
    name: str  # friendly kind, such as "CD or DVD"
    model: str = ""  # the drive's make and model, if known
    label: str = ""  # the disk's volume label, if any
    size: int = 0  # bytes, 0 if unknown
    extra: dict = field(default_factory=dict)

    def encode(self):
        return base64.urlsafe_b64encode(json.dumps(asdict(self)).encode()).decode()

    @classmethod
    def decode(cls, text):
        return cls(**json.loads(base64.urlsafe_b64decode(text.encode())))

    def describe(self):
        """One line for the "which disk?" chooser."""
        bits = [self.name]
        if self.label:
            bits.append(f"“{self.label}”")
        size = human_size(self.size)
        if size:
            bits.append(f"({size})")
        return " ".join(bits)


class DiskType(NamedTuple):
    shown: str  # what the window and the receipt call it (Target.name)
    file: str  # the image's file name when the disk has no label


# Every kind of disk ADI names. Rewording `shown` doesn't change file names.
CD_OR_DVD = DiskType("CD or DVD", "CD")
FLUX_FLOPPY = DiskType("Floppy disk (Greaseweazle)", "Floppy")
FLOPPY = DiskType("Floppy disk", "Floppy")
ZIP = DiskType("Zip disk", "Disk")
JAZ = DiskType("Jaz disk", "Disk")
SUPERDISK = DiskType("SuperDisk", "Disk")
CARD = DiskType("Memory card or USB stick", "Disk")
DISK_TYPES = (CD_OR_DVD, FLUX_FLOPPY, FLOPPY, ZIP, JAZ, SUPERDISK, CARD)


def disk_type(kind, size=0, model=""):
    m = (model or "").lower()
    if kind == "optical":
        return CD_OR_DVD
    if kind == "flux":
        return FLUX_FLOPPY
    if 0 < size <= 3_000_000 or "floppy" in m or "ufd" in m or " fd" in f" {m}":
        return FLOPPY
    if "zip" in m:
        return ZIP
    if "jaz" in m:
        return JAZ
    if "ls-120" in m or "superdisk" in m:
        return SUPERDISK
    return CARD


def friendly_kind(kind, size=0, model=""):
    return disk_type(kind, size, model).shown


def default_base(target):
    """File name to use when the disk has no label."""
    return next((t.file for t in DISK_TYPES if t.shown == target.name), "Disk")


def human_size(n):
    if not n or n <= 0:
        return ""
    for unit, div in (("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if n >= div:
            v = n / div
            return f"{v:.1f} {unit}" if v < 10 else f"{v:.0f} {unit}"
    return f"{n} bytes"


_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def how_long(seconds):
    """A length of time in words: "45 seconds", "20 minutes", "2 hours"."""
    if seconds < 120:
        return f"{seconds:.0f} seconds"
    return f"{seconds / 60:.0f} minutes" if seconds < 7200 else f"{seconds / 3600:g} hours"


def safe_name(text, fallback):
    """Makes a disk label safe to use as a file name on every system."""
    s = _UNSAFE.sub(" ", text or "")
    s = re.sub(r"\s+", " ", s).strip().strip(".").strip()
    s = s[:40].strip()
    if s.upper() in _RESERVED:
        s = ""
    return s or fallback


def flush_to_disk(path):
    """Waits until the file's contents are on the drive, not just in the system's cache.

    Then a checksum taken now matches what a power cut would leave. Best effort:
    returns False if the system won't do it for this file.
    """
    try:
        with open(path, "r+b") as f:  # Windows can only flush a file opened for writing
            os.fsync(f.fileno())
        return True
    except OSError:
        return False


def stamp(when=None):
    return (when or datetime.datetime.now()).strftime("%Y-%m-%d %H-%M")


def resource_root():
    """Where bundled files (vendor/, assets/) live, frozen or not."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def self_command(*args):
    """The command line that runs this program again with `args`."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, os.path.join(resource_root(), "ADI.py"), *args]


def redumper_root():
    return os.path.join(resource_root(), "vendor", "redumper")


def find_redumper():
    name = "redumper.exe" if IS_WIN else "redumper"
    for dirpath, _dirs, files in os.walk(redumper_root()):
        if name in files:
            return os.path.join(dirpath, name)
    return None


def redumper_version():
    try:
        with open(os.path.join(redumper_root(), "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "unknown version"


def work_parent(requested=""):
    """The folder the worker makes its private ADI-xxxx work folder in.

    Why these folders were chosen isn't recorded. What's known: the worker runs as an
    administrator, and both it and the window (running as the signed-in person) can
    reach these, which isn't true of the administrator's own temporary folder. Neither
    keeps things for long, so ADI moves results out and deletes its own folders:
    macOS deletes anything in /private/tmp left untouched for 3 days
    (/usr/libexec/tmp_cleaner), and systemd usually clears /var/tmp after 30 days,
    though unlike /tmp on many systems it's on disk and survives a restart. On Windows
    the worker uses the window's own temporary folder, passed in as `requested`.
    """
    if IS_MAC:
        return "/private/tmp"
    if IS_LINUX:
        return "/var/tmp"
    return requested or tempfile.gettempdir()


def downloads_dir():
    if IS_WIN:
        try:
            from adi import winapi

            return winapi.downloads_folder()
        except Exception:  # ruff: ignore[BLE001, S110] baseline: review in the cleanup
            pass
    elif IS_LINUX:
        try:
            p = subprocess.run(  # ruff: ignore[PLW1510] baseline: review in the cleanup
                ["xdg-user-dir", "DOWNLOAD"],  # ruff: ignore[S607] baseline: review in the cleanup
                capture_output=True,
                env=tool_env("xdg-user-dir"),
                text=True,
                timeout=5,
            ).stdout.strip()
            if p and os.path.isdir(p):
                return p
        except (OSError, subprocess.SubprocessError):
            pass
    return os.path.join(os.path.expanduser("~"), "Downloads")


def tool_env(exe):
    """The environment to start the program `exe` in: None (the same as ours), except
    for a system program started from the built Linux app.

    There PyInstaller points LD_LIBRARY_PATH at the libraries bundled inside the app,
    and a system program (lsblk, xdg-open…) started with that can load those instead of
    the system's own, and fail. PyInstaller keeps the original in LD_LIBRARY_PATH_ORIG.
    ADI itself and the programs bundled with it (redumper) keep the bundle's setting.
    """
    if not (IS_LINUX and getattr(sys, "frozen", False)):
        return None
    if os.path.isabs(exe) and (
        exe == sys.executable or exe.startswith(os.path.join(resource_root(), ""))
    ):
        return None
    env = dict(os.environ)
    original = env.pop("LD_LIBRARY_PATH_ORIG", None)
    if original:
        env["LD_LIBRARY_PATH"] = original
    else:
        env.pop("LD_LIBRARY_PATH", None)
    return env


def run_quiet(cmd, timeout=60):
    """Runs a short command and returns (exit code, output). Never raises."""
    try:
        p = subprocess.run(  # ruff: ignore[PLW1510] baseline: review in the cleanup
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
            env=tool_env(cmd[0]),
            errors="replace",
        )
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return -1, str(e)


def os_description():
    if IS_MAC:
        return f"macOS {platform.mac_ver()[0]} ({platform.machine()})"
    if IS_WIN:
        return f"Windows {platform.version()} ({platform.machine()})"
    try:
        name = platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
    except OSError:
        name = "Linux"
    return f"{name}, kernel {platform.release()} ({platform.machine()})"
