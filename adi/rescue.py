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

from adi.common import DiskGone, TimeLimit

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


# How long ADI may spend, over a whole job, on parts of a disk that won't read. Each one
# can take the drive seconds to give up on, so without a limit a badly scratched CD could
# take days. Until there's a copy, trying each sector once isn't limited: that's what gets
# the most back, and a good sector next to a bad one is only read on its own.
RETRY_LIMIT = 2 * 60 * 60  # seconds


class RetryClock:
    """Adds up the time spent on parts that won't read, by every method of a job: going
    over them again, and reading the whole disk again another way when there's already a
    copy with parts missing."""

    def __init__(self, limit=RETRY_LIMIT, now=time.monotonic):
        self.limit, self.now = limit, now
        self.spent = 0.0
        self.since: float | None = None  # when it was last started, if it's running
        self.reached = False  # a read was cut short

    def start(self):
        if self.since is None:
            self.since = self.now()

    def stop(self):
        if self.since is not None:
            self.spent += self.now() - self.since
            self.since = None

    def check(self):
        """Raises TimeLimit if it's running and the time is up."""
        if self.since is not None and self.spent + self.now() - self.since >= self.limit:
            self.reached = True
            raise TimeLimit()


@dataclass
class RescueResult:
    """What a copy read, kept up to date as it goes, so a stopped copy can say too."""

    sector_size: int = 0
    sectors: int = 0
    bad: list = field(default_factory=list)  # sectors tried that couldn't be read
    untried: int = 0  # sectors at the end never tried, because the copy was stopped

    @property
    def bad_bytes(self):
        return (len(self.bad) + self.untried) * self.sector_size

    @property
    def nothing_read(self):
        return self.sectors > 0 and len(self.bad) + self.untried == self.sectors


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
    dev,
    out_path,
    on_progress=None,
    check_cancel=None,
    chunk_bytes=64 * 1024,
    retries=3,
    result=None,
    on_retry=None,
):
    """Copies `dev` (with .size, .sector_size and .read_at) into the file `out_path`.

    Returns a RescueResult. Pass one in as `result` to see what was read even if the
    copy is stopped partway (Cancelled, TimeLimit, DiskGone): it's kept up to date as it
    goes. `on_retry` is called once every sector has been tried on its own (or read in a
    chunk), before the ones that still won't read are tried again.
    """
    result = RescueResult() if result is None else result
    result.sector_size = ss = dev.sector_size
    result.sectors = total = dev.size // ss
    if total <= 0:
        raise OSError("the device reported a size of zero")
    chunk = max(1, chunk_bytes // ss)
    progress = on_progress or (lambda fraction, stubborn: None)
    cancel = check_cancel or (lambda: None)

    with open(out_path, "wb") as f:
        f.truncate(total * ss)  # unread areas stay zero

        def read_into(lba, n):
            data = _read(dev, lba * ss, n * ss)
            if data is None:
                return False
            f.seek(lba * ss)
            f.write(data)
            return True

        # Pass 1: big chunks.
        last = 0.0
        lba = 0
        result.untried = total
        while lba < total:
            cancel()
            n = min(chunk, total - lba)
            if not read_into(lba, n):
                result.bad.extend(range(lba, lba + n))
            lba += n
            result.untried = total - lba
            now = time.monotonic()
            if now - last > 0.25 or lba >= total:
                progress(0.9 * lba / total, bool(result.bad))
                last = now

        # Pass 2, then `retries` more: each sector still unread, one at a time.
        for round_ in range(1 + retries):
            if not result.bad:
                break
            if round_ == 1 and on_retry:
                on_retry()
            todo, result.bad = result.bad, []
            for i, s in enumerate(todo):
                try:
                    cancel()
                    ok = read_into(s, 1)
                except BaseException:
                    result.bad += todo[i:]  # not tried again yet, so still unread
                    raise
                if not ok:
                    result.bad.append(s)
                if round_ == 0:
                    progress(0.9 + 0.05 * (i + 1) / len(todo), True)
                else:
                    progress(0.95 + 0.05 * (round_ - 1 + i / len(todo)) / retries, True)

        f.flush()
        os.fsync(f.fileno())  # on the drive before anything hashes it

    progress(1.0, bool(result.bad))
    return result
