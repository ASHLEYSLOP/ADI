"""Reading a CD's layout: what a copy of only its data track would lack."""

import struct

import pytest

from adi import disc
from adi.common import Target
from adi.disc import UNKNOWN, Layout

MIXED_MODE_CUE = """FILE "GAME (Track 1).bin" BINARY
  TRACK 01 MODE1/2352
    INDEX 01 00:00:00
FILE "GAME (Track 2).bin" BINARY
  TRACK 02 AUDIO
    INDEX 00 00:00:00
    INDEX 01 00:02:00
FILE "GAME (Track 3).bin" BINARY
  TRACK 03 AUDIO
    INDEX 01 00:00:00
"""
DATA_ONLY_CUE = 'FILE "GAME.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n'


def test_a_cue_says_which_tracks_are_audio():
    assert disc.from_cue(MIXED_MODE_CUE) == Layout(3, 2, 1)
    assert disc.from_cue(DATA_ONLY_CUE) == Layout(1, 0, 1)


def test_a_cue_counts_sessions():
    cue = (
        'REM SESSION 01\nFILE "a.bin" BINARY\n  TRACK 01 AUDIO\n'
        'REM SESSION 02\nFILE "b.bin" BINARY\n  TRACK 02 MODE2/2352\n'
    )
    assert disc.from_cue(cue) == Layout(2, 1, 2)


def test_a_cue_with_no_tracks_says_nothing():
    assert disc.from_cue("REM nothing here\n") is None


def toc(*tracks):
    """A table of contents (MMC READ TOC format 0) for (number, is data) tracks."""
    entry = ">BBBBI"  # reserved, ADR (high 4 bits) and CONTROL, number, reserved, address
    body = b"".join(struct.pack(entry, 0, 0x10 | (4 if data else 0), n, 0, 0) for n, data in tracks)
    body += struct.pack(entry, 0, 0x14, 0xAA, 0, 0)  # the lead-out
    return struct.pack(">HBB", len(body) + 2, tracks[0][0], tracks[-1][0]) + body


def test_a_table_of_contents_says_which_tracks_are_audio():
    assert disc.from_toc(toc((1, True), (2, False), (3, False))) == Layout(3, 2, 1)
    assert disc.from_toc(toc((1, True)), 1, 2) == Layout(1, 0, 2)


def test_only_the_length_a_table_of_contents_gives_is_read():
    assert disc.from_toc(toc((1, True)) + b"\0" * 780) == Layout(1, 0, 1)  # Windows pads


def test_a_short_table_of_contents_says_nothing():
    assert disc.from_toc(b"\0\x02") is None and disc.from_toc(None) is None


DRUTIL = """ Vendor   Product           Rev
 MATSHITA DVD-R   UJ-85J     FM0S

           Type: CD-ROM               Name: /dev/disk4
       Sessions: 1                  Tracks: 12
   Overwritable:   00:00:00         blocks:        0 /   0.00MB /   0.00MiB
"""


def test_drutil_counts_the_tracks_in_the_right_drive():
    assert disc.from_drutil(DRUTIL, "disk4") == Layout(12, UNKNOWN, 1)
    assert disc.from_drutil(DRUTIL, "disk5") is None  # another drive


# Two drives: one with a blank disc, which has no /dev name, then the one with the CD.
TWO_DRIVES = """ Vendor   Product           Rev
 PIONEER  BD-RW   BDR-XD07  1.01

           Type: DVD-R                Name:
       Sessions: 2                  Tracks: 3
""" + DRUTIL.replace("Tracks: 12", "Tracks: 1")


def test_drutil_counts_only_the_tracks_in_the_drive_with_the_disc():
    assert disc.from_drutil(TWO_DRIVES, "disk4") == Layout(1, UNKNOWN, 1)
    assert disc.from_drutil(DRUTIL + DRUTIL.replace("disk4", "disk5"), "disk5") == Layout(
        12, UNKNOWN, 1
    )


@pytest.mark.parametrize(
    "layout, words",
    [
        (None, ""),
        (Layout(1, 0, 1), ""),
        (Layout(12, 11, 1), "The disc also has 11 audio tracks, which this copy doesn't have."),
        (Layout(2, 1, 1), "The disc also has 1 audio track, which this copy doesn't have."),
        (Layout(3, UNKNOWN, 1), "The disc has 3 tracks, and this copy has only the first."),
        (Layout(1, 0, 2), "The disc has more than one session, and this copy may have only one."),
    ],
)
def test_what_a_data_track_copy_lacks(layout, words):
    assert disc.missing_from_data_copy(layout) == words


@pytest.mark.real_layout
def test_on_a_mac_the_layout_comes_from_drutil(monkeypatch):
    monkeypatch.setattr(disc, "IS_MAC", True)
    monkeypatch.setattr(disc, "IS_LINUX", False)
    monkeypatch.setattr(disc, "IS_WIN", False)
    monkeypatch.setattr(disc, "run_quiet", lambda cmd, timeout=60: (0, DRUTIL))
    cd = Target(kind="optical", id="disk4", name="CD or DVD")
    assert disc.read_layout(cd) == Layout(12, UNKNOWN, 1)
