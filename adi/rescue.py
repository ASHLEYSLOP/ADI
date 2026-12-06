"""ADI's own sector-by-sector copier, in the spirit of GNU ddrescue.

It reads the whole device, including unused and deleted space:
  1. a fast pass in big chunks, skipping any chunk that gives an error;
  2. a slow pass over those chunks, one sector at a time;
  3. a few more tries at each sector that still failed.
Sectors that never read are left as zeros and listed in the result.
"""

import errno
import os
import time
from dataclasses import dataclass, field

from adi.common import DiskGone

# Errors that mean "the disk or drive is gone", as opposed to "this sector is bad".
_GONE_ERRNOS = {errno.ENXIO, errno.ENODEV, getattr(errno, "ENOMEDIUM", 123)}
# Windows: not ready, device not connected, device does not exist, no media.
_GONE_WINERRORS = {21, 55, 1167, 1112}


def _is_gone(err):
    return err.errno in _GONE_ERRNOS or getattr(err, "winerror", None) in _GONE_WINERRORS


# A drive can say "not ready" or "no disk" for a while when it is only spinning up,
# for example just after another tool let go of it. Wait this long before deciding
# the disk was taken out.
GONE_AFTER_SECONDS = 20
RETRY_PAUSE_SECONDS = 2


@dataclass
class RescueResult:
    sector_size: int
    sectors: int
    bad: list = field(default_factory=list)

    @property
    def bad_bytes(self):
        return len(self.bad) * self.sector_size

    @property
    def nothing_read(self):
        return self.sectors > 0 and len(self.bad) == self.sectors


def bad_ranges(bad):
    """[3, 4, 5, 9] -> [(3, 5), (9, 9)]"""
    out: list[tuple[int, int]] = []
    for s in sorted(bad):
        if out and s == out[-1][1] + 1:
            out[-1] = (out[-1][0], s)
        else:
            out.append((s, s))
    return out


def write_bad_sector_map(path, result, device_path):
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"Unreadable sectors on {device_path}\n")
        f.write(f"Sector size: {result.sector_size} bytes; {result.sectors:,} sectors in all.\n")
        f.write(
            f"{len(result.bad):,} sectors could not be read and are filled with zeros "
            f"in the image.\n\nFirst-last sector (counting from 0), byte offset:\n"
        )
        for a, b in bad_ranges(result.bad):
            f.write(
                f"  {a}-{b}  (offset {a * result.sector_size:#x}, "
                f"{(b - a + 1) * result.sector_size} bytes)\n"
            )


def _read(dev, offset, length):
    """One read. Returns bytes, or None for a bad read. Raises DiskGone."""
    give_up = None
    while True:
        try:
            data = dev.read_at(offset, length)
            return data if len(data) == length else None
        except OSError as e:
            if not _is_gone(e):
                return None
            now = time.monotonic()
            if give_up is None:
                give_up = now + GONE_AFTER_SECONDS
            if now >= give_up:
                raise DiskGone()  # ruff: ignore[B904] baseline: review in the cleanup
            time.sleep(RETRY_PAUSE_SECONDS)


def rescue_copy(
    dev, out_path, on_progress=None, check_cancel=None, chunk_bytes=64 * 1024, retries=3
):
    """Copies `dev` (with .size, .sector_size and .read_at) into the file `out_path`."""
    ss = dev.sector_size
    total = dev.size // ss
    if total <= 0:
        raise OSError("the device reported a size of zero")
    chunk = max(1, chunk_bytes // ss)
    progress = on_progress or (lambda fraction, stubborn: None)
    cancel = check_cancel or (lambda: None)

    bad_chunks = []
    last = 0.0
    with open(out_path, "wb") as f:
        f.truncate(total * ss)  # unread areas stay zero

        # Pass 1: big chunks.
        lba = 0
        while lba < total:
            cancel()
            n = min(chunk, total - lba)
            data = _read(dev, lba * ss, n * ss)
            if data is None:
                bad_chunks.append((lba, n))
            else:
                f.seek(lba * ss)
                f.write(data)
            lba += n
            now = time.monotonic()
            if now - last > 0.25 or lba >= total:
                progress(0.9 * lba / total, bool(bad_chunks))
                last = now

        # Pass 2: one sector at a time inside the chunks that failed.
        bad = []
        todo = sum(n for _, n in bad_chunks)
        done = 0
        for start, n in bad_chunks:
            for s in range(start, start + n):
                cancel()
                data = _read(dev, s * ss, ss)
                if data is None:
                    bad.append(s)
                else:
                    f.seek(s * ss)
                    f.write(data)
                done += 1
                progress(0.9 + 0.05 * done / max(todo, 1), True)

        # Pass 3: retry what is still bad.
        for r in range(retries):
            if not bad:
                break
            still = []
            for i, s in enumerate(bad):
                cancel()
                data = _read(dev, s * ss, ss)
                if data is None:
                    still.append(s)
                else:
                    f.seek(s * ss)
                    f.write(data)
                progress(0.95 + 0.05 * (r + i / len(bad)) / retries, True)
            bad = still

        f.flush()
        os.fsync(f.fileno())  # on the drive before anything hashes it

    progress(1.0, bool(bad))
    return RescueResult(sector_size=ss, sectors=total, bad=bad)
