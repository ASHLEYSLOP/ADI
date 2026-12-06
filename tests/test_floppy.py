"""Checking how much of a flux image decodes, on disks made with Greaseweazle's codecs."""

import pytest

from adi import floppy
from adi.floppy import NO_FORMAT, SAMPLE_CYLINDERS, Decoded, check, make_test_disk

NOISE = {(40, 0)}  # a track that won't decode, like a scratched one


def sectors(fmt, cylinders=None, but=()):
    """How many sectors a disk in `fmt` has on `cylinders` (default: all), less `but`."""
    from greaseweazle.codec import codec

    disk = codec.get_diskdef(fmt)
    return sum(
        disk.mk_track(c, h).nsec
        for c in (range(disk.cyls) if cylinders is None else cylinders)
        for h in range(disk.heads)
        if (c, h) not in but
    )


# One of each family, and the ones only the tie-break (fewest missing) tells apart: a
# DMF disk's first 18 sectors are a whole 1.44 MB track, and a one-sided Mac disk is a
# two-sided one with nothing on side 2.
@pytest.mark.parametrize("fmt", ["ibm.720", "ibm.dmf", "amiga.amigados", "mac.400"])
def test_it_finds_the_format_and_counts_what_decodes(tmp_path, fmt):
    scp = make_test_disk(tmp_path / "Disk.scp", fmt, SAMPLE_CYLINDERS, unreadable=NOISE)
    expected = sectors(fmt, SAMPLE_CYLINDERS, but=NOISE)
    assert check(scp) == Decoded(fmt, expected, sectors(fmt))


def test_a_40_track_disk_read_as_one_is_a_360_kb_disk_not_a_720_kb_one(tmp_path):
    scp = make_test_disk(tmp_path / "Disk.scp", "ibm.360", [0, 20])
    assert check(scp, forty_track=True) == Decoded("ibm.360", 36, 720)


def test_a_720_kb_disk_whose_inner_half_doesnt_decode_isnt_called_360_kb(tmp_path):
    # Or a 720 KB read stopped before cylinder 40: only a 40-track read is 360 KB.
    inner = {(c, h) for c in (40, 60, 79) for h in (0, 1)}
    scp = make_test_disk(tmp_path / "Disk.scp", "ibm.720", SAMPLE_CYLINDERS, unreadable=inner)
    assert check(scp) == Decoded("ibm.720", 36, 1440)


def test_a_1_44_mb_disk_isnt_taken_for_a_dmf_one(tmp_path):
    scp = make_test_disk(tmp_path / "Disk.scp", "ibm.1440", [0, 79])
    assert check(scp) == Decoded("ibm.1440", 72, 2880)


def test_noise_fits_no_format(tmp_path):
    tracks = {(c, h) for c in (0, 40) for h in (0, 1)}
    scp = make_test_disk(tmp_path / "Disk.scp", "amiga.amigados", [0, 40], unreadable=tracks)
    assert check(scp) == NO_FORMAT


def test_it_says_how_far_along_it_is_and_stops_when_asked(tmp_path):
    scp = make_test_disk(tmp_path / "Disk.scp", "amiga.amigados", [0])
    seen: list[float] = []
    assert check(scp, seen.append, cancelled=lambda: len(seen) >= 30) is None
    assert len(seen) == 30 and seen == sorted(seen) and 0 < seen[-1] < 1


def test_a_file_it_cant_decode_is_no_answer_not_an_error(tmp_path, caplog):
    bad = tmp_path / "Disk.scp"
    bad.write_bytes(b"SCP but cut short")
    assert check(bad) is None
    assert "couldn't check how much of" in caplog.text


@pytest.mark.parametrize(
    ("decoded", "words"),
    [
        (
            Decoded("amiga.amigados", 1760, 1760),
            "All 1,760 sectors, reading it as an Amiga disk (Greaseweazle's amiga.amigados).",
        ),
        (
            Decoded("amiga.amigados", 1423, 1760),
            "1,423 of 1,760 sectors, reading it as an Amiga disk (Greaseweazle's"
            " amiga.amigados). Tracks a game lays out its own way, often to stop copying,"
            " don't decode like this even when they were read perfectly.",
        ),
        (
            NO_FORMAT,
            "None of the usual formats fit, so how much of the data is readable isn't known."
            " That's normal for a disk laid out its own way, as many games are.",
        ),
    ],
)
def test_what_it_found_in_words(decoded, words):
    assert floppy.in_words(decoded) == words
