"""Opening a whole drive for raw, read-only access, on each system."""

import os
import stat
import struct

from adi.common import IS_LINUX, IS_MAC, IS_WIN


def device_path(target, variant="primary"):
    """The raw device to read for `target`, or None if this variant doesn't apply.

    "primary" is the best path; "alternate" is a second way in on Windows.
    """
    if target.extra.get("path"):  # tests read a plain file
        return target.extra["path"] if variant == "primary" else None
    if IS_MAC:
        return f"/dev/r{target.id}" if variant == "primary" else None
    if IS_LINUX:
        return target.id if variant == "primary" else None
    if IS_WIN:
        letter_path = "\\\\.\\" + target.id
        num = target.extra.get("devnum")
        if target.kind == "optical":
            if variant == "primary":
                return letter_path
            return f"\\\\.\\CdRom{num}" if num is not None else None
        if target.extra.get("physical_ok"):
            # The whole device (with its partition table), then just the volume.
            return f"\\\\.\\PhysicalDrive{num}" if variant == "primary" else letter_path
        return letter_path if variant == "primary" else None
    return None


def open_device(path, kind):
    if IS_WIN and path.startswith("\\\\.\\"):
        from adi.winapi import RawWinDevice

        return RawWinDevice(path, kind)
    return PosixDevice(path, kind)


class PosixDevice:
    def __init__(self, path, kind):
        self.path = path
        self.fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            self.sector_size, self.size = self._geometry(kind)
        except Exception:
            os.close(self.fd)
            raise

    def _geometry(self, kind):
        st = os.fstat(self.fd)
        if stat.S_ISREG(st.st_mode):
            return (2048 if kind == "optical" else 512), st.st_size
        import fcntl  # Mac and Linux only: Windows drives are read by winapi.RawWinDevice

        if IS_MAC:
            DKIOCGETBLOCKSIZE, DKIOCGETBLOCKCOUNT = 0x40046418, 0x40086419
            bs = struct.unpack("I", fcntl.ioctl(self.fd, DKIOCGETBLOCKSIZE, b"\0" * 4))[0]
            count = struct.unpack("Q", fcntl.ioctl(self.fd, DKIOCGETBLOCKCOUNT, b"\0" * 8))[0]
            return bs, bs * count
        if IS_LINUX:
            BLKSSZGET, BLKGETSIZE64 = 0x1268, 0x80081272
            ss = struct.unpack("i", fcntl.ioctl(self.fd, BLKSSZGET, b"\0" * 4))[0]
            size = struct.unpack("Q", fcntl.ioctl(self.fd, BLKGETSIZE64, b"\0" * 8))[0]
            return ss, size
        raise OSError(f"can't measure {self.path} on this system")

    def read_at(self, offset, length):
        if hasattr(os, "pread"):
            return os.pread(self.fd, length, offset)
        os.lseek(self.fd, offset, os.SEEK_SET)  # Windows, plain files in tests
        return os.read(self.fd, length)

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1
