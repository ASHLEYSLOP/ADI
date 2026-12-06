"""What's on a CD besides its data track: audio tracks, more tracks, more sessions.

ADI's plainer copies (ADI's copier, hdiutil, ddrescue, dd) read a CD through the
system, which hands out only its data track. For a data-only, single-session CD or
a DVD that's the whole disc, so such a copy is complete. For a CD with audio
tracks or more sessions it isn't, and ADI should say so. Only evidence of more
counts: if the layout can't be read, the copy is taken as complete. So is any DVD
(or BD), whatever its sessions or borders say: only a CD's layout is read.

The layout comes from redumper's .cue when it made one, or else from the system.
The system readers haven't been tried on real drives yet (see SMOKE_TEST.md).
"""

import os
import re
import struct
from typing import NamedTuple

from adi.common import IS_LINUX, IS_MAC, IS_WIN, run_quiet

UNKNOWN = -1


class Layout(NamedTuple):
    tracks: int
    audio: int  # how many of them are audio tracks, or UNKNOWN
    sessions: int  # 2 can mean "more than one" where that's all a system says


def missing_from_data_copy(layout):
    """What a copy of only the data track lacks, in words, or "" if nothing (or unknown)."""
    if layout is None:
        return ""
    said = []
    if layout.audio > 0:
        tracks = "track" if layout.audio == 1 else "tracks"
        said.append(
            f"The disc also has {layout.audio} audio {tracks}, which this copy doesn't have."
        )
    elif layout.tracks > 1:
        said.append(f"The disc has {layout.tracks} tracks, and this copy has only one of them.")
    if layout.sessions > 1:
        said.append("The disc has more than one session, and this copy may have only one.")
    return " ".join(said)


# ---------------------------------------------------------------- reading it


TRACK = re.compile(r"^\s*TRACK\s+\d+\s+(\S+)", re.I | re.M)
SESSION = re.compile(r"^\s*REM\s+SESSION\s+(\d+)", re.I | re.M)


def from_cue(text):
    """The layout a .cue sheet describes, such as redumper's."""
    modes = TRACK.findall(text)
    if not modes:
        return None
    sessions = {int(n) for n in SESSION.findall(text)}
    audio = sum(1 for m in modes if m.upper() == "AUDIO")
    return Layout(len(modes), audio, max(1, len(sessions)))


LEAD_OUT = 0xAA
DATA_TRACK = 0x04  # in a track's CONTROL bits


def from_toc(toc, first_session=1, last_session=1):
    """The layout from a CD's table of contents as drives give it (MMC READ TOC format
    0, which is also Windows' CDROM_TOC): a 4-byte header, then 8 bytes a track."""
    if not toc or len(toc) < 4:
        return None
    length, first, last = struct.unpack_from(">HBB", toc)
    if not 1 <= first <= last <= 99:
        return None
    audio = 0
    for offset in range(4, min(len(toc), length + 2) - 7, 8):
        control, number = toc[offset + 1] & 0x0F, toc[offset + 2]
        if number != LEAD_OUT and not control & DATA_TRACK:
            audio += 1
    return Layout(last - first + 1, audio, max(1, last_session - first_session + 1))


DRIVE = re.compile(r"^\s*Vendor\s+Product", re.M)  # each drive's part of drutil status


def from_drutil(text, disk_id):
    """The layout from macOS's `drutil status`, from the part about the drive with the
    disc `disk_id`. It covers every drive, one after another.

    It counts tracks and sessions but doesn't say which tracks are audio."""
    for drive in DRIVE.split(text):
        name = re.search(r"Name:\s*/dev/(\w+)", drive)
        if not name or name.group(1) != disk_id:
            continue
        kind = re.search(r"Type:\s*(\S+)", drive)
        if kind and not kind.group(1).upper().startswith("CD"):  # a DVD or BD
            return None
        tracks = re.search(r"Tracks:\s*(\d+)", drive)
        sessions = re.search(r"Sessions:\s*(\d+)", drive)
        if not (tracks and sessions):
            return None
        return Layout(int(tracks.group(1)), UNKNOWN, int(sessions.group(1)))
    return None


# The MMC profiles (what kind of disc is in a drive) of a CD-ROM, CD-R and CD-RW.
# 0x10 and up are DVDs, BDs and HD DVDs; 0 is "no disc" or "can't say".
CD_PROFILES = (0x08, 0x09, 0x0A)


def read_layout(target):
    """Asks the system for the layout of the CD in `target`'s drive. None if it can't,
    or if the disc isn't a CD."""
    try:
        if IS_MAC:
            code, out = run_quiet(["drutil", "status"], timeout=20)
            return from_drutil(out, target.id) if code == 0 else None
        if IS_LINUX:
            return _linux_layout(target.id) if _linux_is_cd(target.id) else None
        if IS_WIN:
            from adi import winapi

            profile = winapi.disc_profile(target.id)
            if profile and profile not in CD_PROFILES:
                return None
            toc = winapi.read_toc(target.id)
            sessions = winapi.sessions(target.id) or (1, 1)
            return from_toc(toc, *sessions)
    except OSError:
        pass
    return None


DVD_OR_BD = ("ID_CDROM_MEDIA_DVD", "ID_CDROM_MEDIA_BD", "ID_CDROM_MEDIA_HDDVD")


def _linux_is_cd(path):
    """False if udev says the disc in `path` is a DVD, BD or HD DVD; True if it's a CD,
    or udev can't say."""
    code, out = run_quiet(["udevadm", "info", "--query=property", f"--name={path}"], timeout=10)
    if code != 0:
        return True
    said = (line.partition("=") for line in out.splitlines())
    return not any(key.startswith(DVD_OR_BD) and value == "1" for key, _, value in said)


def _linux_layout(path, ioctl=None):
    """The layout from the Linux CD ioctls (linux/cdrom.h), with `ioctl` standing in
    for fcntl.ioctl in tests."""
    if ioctl is None:
        if not IS_LINUX:  # the ioctls are Linux only
            return None
        import fcntl

        ioctl = fcntl.ioctl
    CDROMREADTOCHDR, CDROMREADTOCENTRY, CDROMMULTISESSION = 0x5305, 0x5306, 0x5310
    CDROM_LBA = 0x01
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))  # no disc: don't wait
    try:
        first, last = struct.unpack("BB", ioctl(fd, CDROMREADTOCHDR, b"\0\0"))
        audio = 0
        for track in range(first, last + 1):
            # struct cdrom_tocentry: track, adr:4 and ctrl:4 (ctrl in the high bits),
            # format, then the address (an int at offset 4), then datamode.
            entry = struct.pack("BBB5xB3x", track, 0, CDROM_LBA, 0)
            entry = ioctl(fd, CDROMREADTOCENTRY, entry)
            if not (entry[1] >> 4) & DATA_TRACK:
                audio += 1
        # struct cdrom_multisession: the last session's address, xa_flag, addr_format.
        # A last session that starts past sector 0 means there's more than one. (Not
        # xa_flag: Linux can set that for any Mode 2 disc, such as a PlayStation one.)
        try:
            multi = ioctl(fd, CDROMMULTISESSION, struct.pack("4xBB2x", 0, CDROM_LBA))
            sessions = 2 if struct.unpack_from("=i", multi)[0] > 0 else 1
        except OSError:  # a drive that can't tell (ENOSYS): the tracks still count
            sessions = 1
    finally:
        os.close(fd)
    return Layout(last - first + 1, audio, sessions)
