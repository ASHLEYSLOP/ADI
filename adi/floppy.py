"""How much of a floppy's flux image decodes to sectors, checked once it's saved.

ADI reads a floppy as raw flux, every bit in any format, and never tells Greaseweazle
what format to expect, so a wrong guess can't lose anything. Afterwards this tries the
usual formats on a few tracks of the saved .scp, takes the one that decodes most, and
counts how many of that format's sectors decode on the whole disk.

It's a hint, not a verdict: a game that lays out tracks its own way (often to stop
copying) has tracks that won't decode as sectors even when they were read perfectly.
"""

import contextlib
import io
import logging
from typing import NamedTuple

log = logging.getLogger(__name__)

# The formats tried (Greaseweazle's names), and what the receipt calls them. A 360 KB
# disk is laid out like a 720 KB one on each track, but has only 40 of them, so it's
# tried only when the read was of a 40-track disk (the window's box), and only it is.
# Missing tracks can't tell the two apart: a 720 KB disk whose inner half doesn't
# decode, or a read stopped before cylinder 40, would look like a 360 KB disk.
FORTY_TRACK_FORMATS = {"ibm.360"}
FORMATS = {
    "ibm.360": "a 360 KB PC-style disk",
    "ibm.1440": "a 1.44 MB PC-style disk",
    "ibm.720": "a 720 KB PC-style disk",
    "ibm.1200": "a 1.2 MB PC-style disk",
    "ibm.dmf": "a 1.68 MB DMF disk",
    "amiga.amigados": "an Amiga disk",
    "amiga.amigados_hd": "a high-density Amiga disk",
    "mac.800": "an 800 KB Mac disk",
    "mac.400": "a 400 KB Mac disk",
}
SAMPLE_CYLINDERS = (0, 20, 40, 60, 79)  # where the formats are tried, on both sides


class Decoded(NamedTuple):
    format: str  # Greaseweazle's name for the format, a key of FORMATS; "" if none fit
    good: int  # sectors that decoded
    total: int  # sectors the format has


NO_FORMAT = Decoded("", 0, 0)


def check(scp_path, on_progress=None, cancelled=lambda: False, forty_track=False):
    """How much of the .scp at `scp_path` decodes: a Decoded, NO_FORMAT if none of
    FORMATS fit, or None if it was stopped or the file couldn't be decoded at all.
    `forty_track`: it's a read of a 40-track disk."""
    said = io.StringIO()
    try:
        with contextlib.redirect_stdout(said):  # gw prints a note for every odd sector
            return decode(scp_path, on_progress, cancelled, forty_track)
    except Exception:  # only a hint: nothing in it may stop the image being kept
        log.exception("couldn't check how much of %s decodes", scp_path)
        return None
    finally:
        if said.getvalue():
            log.info("Greaseweazle said, while decoding:\n%s", said.getvalue()[-4000:])


def decode(scp_path, on_progress=None, cancelled=lambda: False, forty_track=False):
    """What check() does, but a file it can't decode raises the reason, and gw's notes go
    to stdout."""
    from greaseweazle.codec import codec
    from greaseweazle.image.scp import SCP

    image = SCP.from_file(scp_path, None, {})
    tried = [name for name in FORMATS if (name in FORTY_TRACK_FORMATS) == forty_track]
    formats = {name: codec.get_diskdef(name) for name in tried}
    samples = [(c, h) for c in SAMPLE_CYLINDERS for h in (0, 1)]
    steps = len(samples) * len(formats) + 160  # trying the formats, then up to 160 tracks
    step = 0

    def read_track(disk, cyl, head):
        """The track as `disk` has it, decoded from the image, or None if `disk` has
        no such track. A track missing from the image decodes to nothing."""
        nonlocal step
        if cancelled():
            raise _Stopped
        step += 1
        if on_progress:
            on_progress(min(step / steps, 1.0))
        track = disk.mk_track(cyl, head)
        flux = image.get_track(cyl, head) if track is not None else None
        if flux is not None:
            track.decode_flux(flux)
        return track

    try:
        scores = {}
        for name, disk in formats.items():
            good = missing = 0
            for cyl, head in samples:
                track = read_track(disk, cyl, head)
                if track is not None:
                    good += track.nsec - track.nr_missing()
                    missing += track.nr_missing()
            scores[name] = (good, -missing)
        name = max(scores, key=lambda n: scores[n])
        if scores[name][0] == 0:
            return NO_FORMAT
        disk, good, total = formats[name], 0, 0
        for cyl in range(disk.cyls):
            for head in range(disk.heads):
                track = read_track(disk, cyl, head)
                if track is not None:
                    good += track.nsec - track.nr_missing()
                    total += track.nsec
        return Decoded(name, good, total)
    except _Stopped:
        return None


class _Stopped(Exception):
    pass


def in_words(decoded):
    """What a check found, for the receipt."""
    if not decoded.format:
        return (
            "None of the usual formats fit, so how much of the data is readable isn't "
            "known. That's normal for a disk laid out its own way, as many games are."
        )
    read_as = f"reading it as {FORMATS[decoded.format]} (Greaseweazle's {decoded.format})"
    if decoded.good == decoded.total:
        return f"All {decoded.total:,} sectors, {read_as}."
    return (
        f"{decoded.good:,} of {decoded.total:,} sectors, {read_as}. Tracks a game lays out "
        "its own way, often to stop copying, don't decode like this even when they were "
        "read perfectly."
    )


def make_test_disk(path, fmt, cylinders=None, unreadable=(), seed=1):
    """Writes a .scp of a disk in Greaseweazle's format `fmt`, 3 revolutions a track
    like ADI's reads, with only `cylinders` on it (default: all of them) and noise on
    the (cylinder, head) tracks in `unreadable`. For the self-test and tests."""
    import random

    from greaseweazle.codec import codec
    from greaseweazle.flux import Flux
    from greaseweazle.image.scp import SCP

    disk = codec.get_diskdef(fmt)
    rng = random.Random(seed)
    with SCP.to_file(str(path), None, False, {}) as image:
        for cyl in range(disk.cyls) if cylinders is None else cylinders:
            for head in range(disk.heads):
                track = disk.mk_track(cyl, head)
                track.set_img_track(rng.randbytes(len(track.get_img_track())))
                flux = track.master_track().flux()
                if (cyl, head) in unreadable:  # what a scratched track gives: no pattern
                    ticks, mean = flux.index_list[0], flux.index_list[0] / len(flux.list)
                    times, total = [], 0.0
                    while total < ticks:
                        times.append(rng.uniform(0.3, 3) * mean)
                        total += times[-1]
                    flux = Flux([total], times, flux.sample_freq)
                flux.set_nr_revs(3)
                image.emit_track(cyl, head, flux)
    return path
