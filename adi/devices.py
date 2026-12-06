"""Finding disks to image, and getting them ready (unmount) and done (eject).

Only removable media are ever offered: CDs and DVDs, floppies, Zip disks, memory
cards and the like. A computer's own disk and external hard drives never are.
"""

import json
import os
import plistlib
import subprocess
from dataclasses import dataclass, field

from adi.common import (
    FLOPPY,
    IS_LINUX,
    IS_MAC,
    IS_WIN,
    Target,
    UserError,
    disk_type,
    friendly_kind,
    run_quiet,
)

# Drives found with nothing in them, so the window can say which disk to put in.
EMPTY_CD, EMPTY_FLOPPY, EMPTY_OTHER = "CD drive", "floppy drive", "drive"


@dataclass
class Scan:
    targets: list = field(default_factory=list)
    empty_drives: list = field(default_factory=list)  # EMPTY_CD, EMPTY_FLOPPY, EMPTY_OTHER


def scan(allow_virtual=False):
    result = Scan()
    try:
        if IS_MAC:
            _scan_mac(result, allow_virtual)
        elif IS_WIN:
            _scan_windows(result)
        elif IS_LINUX:
            _scan_linux(result)
    finally:
        for port in find_greaseweazles():
            result.targets.append(
                Target(kind="flux", id=port, name=friendly_kind("flux"), model="Greaseweazle")
            )
    return result


def revalidate(target, allow_virtual=False):
    """Finds the disk the user picked again, right before imaging, and checks it's the same.

    The worker runs with admin rights and is told which disk to read, so it looks
    again rather than trusting that: still there, still removable, and still the
    same drive and disk. A different disk that has taken its place isn't imaged.
    """
    if target.kind == "flux":
        return target
    for t in scan(allow_virtual).targets:
        if t.id == target.id and t.kind == target.kind:
            if not same_disk(t, target):
                raise UserError("changed", f"{target.id} was {target}, but is now {t}")
            return t
    raise UserError("gone", f"{target.id} is no longer available")


def same_disk(a, b):
    """False if anything tells these apart: the drive's model or serial number, or the
    disk's size or label. A detail only one of them knows proves nothing (on Linux an
    administrator can sometimes read a label or serial that the user couldn't)."""

    def details(t):
        return t.model, t.extra.get("serial", ""), t.size, t.label

    return all(x == y for x, y in zip(details(a), details(b), strict=True) if x and y)


# ---------------------------------------------------------------- Greaseweazle


def find_greaseweazles():
    try:
        from serial.tools.list_ports import comports
    except ImportError:
        return []
    ports = []
    for p in comports():
        product = (p.product or "").lower()
        is_gw = (
            (p.vid == 0x1209 and p.pid == 0x4D69)
            or (p.manufacturer or "") == "Keir Fraser"
            or "greaseweazle" in product
            or "gw-compat" in product
            or (
                p.vid == 0x1209
                and p.pid == 0x0001
                and (p.serial_number or "").upper().startswith("GW")
            )
        )
        if is_gw:
            ports.append(p.device)
    return ports


# ---------------------------------------------------------------- macOS


def _plist(cmd):
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=30).stdout  # ruff: ignore[PLW1510] baseline: review in the cleanup
        return plistlib.loads(out) if out else {}
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException):
        return {}


def _scan_mac(result, allow_virtual):
    listing = _plist(["diskutil", "list", "-plist"])
    entries = {e.get("DeviceIdentifier"): e for e in listing.get("AllDisksAndPartitions", [])}
    found_optical = False
    for disk in listing.get("WholeDisks", []):
        info = _plist(["diskutil", "info", "-plist", disk])
        if not info:
            continue
        virtual = (
            info.get("VirtualOrPhysical") == "Virtual" or info.get("BusProtocol") == "Disk Image"
        )
        optical = bool(info.get("OpticalDeviceType") or info.get("OpticalMediaType"))
        removable = bool(info.get("RemovableMedia") or info.get("Removable"))
        if virtual and not (allow_virtual and info.get("BusProtocol") == "Disk Image"):
            continue
        if info.get("OSInternalMedia") or not (optical or removable):
            continue
        if optical:
            found_optical = True
        size = int(info.get("TotalSize") or info.get("Size") or info.get("IOKitSize") or 0)
        model = (info.get("MediaName") or info.get("IORegistryEntryName") or "").strip()
        entry = entries.get(disk, {})
        label = entry.get("VolumeName") or info.get("VolumeName") or ""
        if not label:
            for part in entry.get("Partitions", []):
                if part.get("VolumeName") and part.get("VolumeName") != "EFI":
                    label = part["VolumeName"]
                    break
        kind = "optical" if optical else "removable"
        result.targets.append(
            Target(
                kind=kind,
                id=disk,
                name=friendly_kind(kind, size, model),
                model=model,
                label=label,
                size=size,
                extra={"virtual": virtual},
            )
        )
    if not found_optical:
        code, out = run_quiet(["drutil", "status"], timeout=10)
        if code == 0 and "No Media" in out:
            result.empty_drives.append(EMPTY_CD)


def _prepare_mac(target):
    code, _ = run_quiet(["diskutil", "unmountDisk", target.id])
    if code != 0:
        run_quiet(["diskutil", "unmountDisk", "force", target.id])


# ---------------------------------------------------------------- Windows


def _scan_windows(result):
    if not IS_WIN:  # also tells the type checker this is Windows-only
        return
    from adi import winapi

    for d in winapi.list_drives():
        floppy_letter = d["letter"] in ("A:", "B:")
        if not d["present"]:
            if d["cdrom"]:
                result.empty_drives.append(EMPTY_CD)
            elif floppy_letter:
                result.empty_drives.append(EMPTY_FLOPPY)
            continue
        kind = "optical" if d["cdrom"] else "removable"
        model = " ".join(x for x in (d["vendor"], d["product"]) if x)
        size = d["size"]
        name = friendly_kind(kind, size, model)
        if floppy_letter and kind == "removable":
            name = FLOPPY.shown
        # One entry per physical card or Zip disk, even if it has several letters.
        if (
            kind == "removable"
            and d["physical_ok"]
            and any(
                t.extra.get("devnum") == d["devnum"] and t.extra.get("physical_ok")
                for t in result.targets
            )
        ):
            continue
        result.targets.append(
            Target(
                kind=kind,
                id=d["letter"],
                name=name,
                model=model,
                label=d["label"],
                size=size,
                extra={
                    "devnum": d["devnum"],
                    "physical_ok": d["physical_ok"],
                    "serial": d["serial"],
                },
            )
        )


# ---------------------------------------------------------------- Linux


def _lsblk():
    columns = "NAME,TYPE,RM,SIZE,MODEL,SERIAL,LABEL,MOUNTPOINT"
    code, out = run_quiet(["lsblk", "-J", "-b", "-o", columns])
    if code != 0:
        return []
    try:
        return json.loads(out).get("blockdevices", [])
    except ValueError:
        return []


def _truthy(v):
    return str(v).lower() in ("1", "true")


def _no_disc(path):
    """True if a Linux CD drive says it has no disc or its tray is open.

    lsblk can't tell: Linux gives an empty CD drive a made-up size (often 1 GB).
    If we can't ask the drive (no permission), we trust lsblk.
    """
    if not IS_LINUX:  # the ioctl and O_NONBLOCK are Linux/Unix only
        return False
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        import fcntl

        CDROM_DRIVE_STATUS, CDSL_CURRENT = 0x5326, 0x7FFFFFFF
        CDS_NO_DISC, CDS_TRAY_OPEN = 1, 2
        return fcntl.ioctl(fd, CDROM_DRIVE_STATUS, CDSL_CURRENT) in (CDS_NO_DISC, CDS_TRAY_OPEN)
    except OSError:
        return False
    finally:
        os.close(fd)


def _scan_linux(result):
    for d in _lsblk():
        dtype = d.get("type")
        if dtype == "rom":
            kind = "optical"
        elif dtype == "disk" and _truthy(d.get("rm")):
            kind = "removable"
        else:
            continue
        size = int(d.get("size") or 0)
        model = (d.get("model") or "").strip()
        if size == 0 or (kind == "optical" and _no_disc("/dev/" + d["name"])):
            if kind == "optical":
                result.empty_drives.append(EMPTY_CD)
            elif disk_type(kind, 0, model) == FLOPPY:  # a USB floppy drive says so in its model
                result.empty_drives.append(EMPTY_FLOPPY)
            else:
                result.empty_drives.append(EMPTY_OTHER)
            continue
        label = d.get("label") or next(
            (c.get("label") for c in d.get("children", []) if c.get("label")), ""
        )
        result.targets.append(
            Target(
                kind=kind,
                id="/dev/" + d["name"],
                name=friendly_kind(kind, size, model),
                model=model,
                label=label or "",
                size=size,
                extra={"serial": (d.get("serial") or "").strip()},
            )
        )


def _prepare_linux(target):
    name = os.path.basename(target.id)
    for d in _lsblk():
        if d.get("name") != name:
            continue
        for node in [d, *d.get("children", [])]:
            if node.get("mountpoint"):
                run_quiet(["umount", node["mountpoint"]])


# ---------------------------------------------------------------- shared


def prepare(target):
    """Unmounts the disk so nothing else touches it while we read it."""
    if target.kind == "flux":
        return
    if IS_MAC:
        _prepare_mac(target)
    elif IS_LINUX:
        _prepare_linux(target)


def remount(target):
    """Mounts the disk again after prepare(), when it isn't being ejected (after a
    failure or a stop), so it shows up in Finder again instead of only after replugging.

    Linux isn't covered: prepare() unmounted it as root, and mounting it back for the
    signed-in person is the desktop's job, which it does when the disk is next plugged in.
    """
    if IS_MAC and target.kind != "flux" and not target.extra.get("virtual"):
        run_quiet(["diskutil", "mountDisk", target.id])


def eject(target):
    if target.kind == "flux" or target.extra.get("virtual"):
        return
    if IS_MAC:
        run_quiet(["diskutil", "eject", target.id])
    elif IS_LINUX and target.kind == "optical":
        run_quiet(["eject", target.id])
    elif IS_WIN and target.kind == "optical":
        try:
            from adi import winapi

            winapi.eject(target.id)
        except Exception:  # ruff: ignore[BLE001, S110] baseline: review in the cleanup
            pass
