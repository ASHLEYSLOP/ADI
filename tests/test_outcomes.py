"""Characterization tests: they pin down what ADI does today, not what it should do.

Each method turns a tool's exit code, log and output files into "complete", "partial" or
"failed", and the worker turns those into the folder and receipt you get. These tests
record that behavior so a later change to it is deliberate and visible. A test whose name
says "today" pins behavior that may be wrong; change it only together with the fix.
"""

import argparse
import datetime
import os
import sys
import threading
from types import SimpleNamespace

import pytest

from adi import disc, methods, worker
from adi.common import APP_NAME, VERSION, Cancelled, DiskGone, Target, TimeLimit, UserError
from adi.disc import Layout
from adi.floppy import NO_FORMAT, Decoded, make_test_disk
from adi.methods import (
    Cdrdao,
    DdCopy,
    Ddrescue,
    GreaseweazleRead,
    HdiutilCopy,
    Method,
    Outcome,
    Redumper,
    RescueCopy,
)
from adi.receipt import RECEIPT_NAME, write_receipt
from adi.rescue import RetryClock
from adi.worker import Job, best_of, finalize, needed_space, orchestrate, run_job
from tests.test_disc import DATA_ONLY_CUE, MIXED_MODE_CUE
from tests.test_rescue import FakeDevice, make
from tests.test_worker import FakeLink


def write(path, data):
    with open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())


class Tools:
    """Stands in for methods.run_tool. Each call runs the next scripted step, which gets
    (cmd, log_path) and returns the exit code."""

    def __init__(self, *steps):
        self.steps, self.calls = list(steps), []

    def __call__(self, job, cmd, log_path, parse=None, **options):
        self.calls.append(list(cmd))
        return self.steps.pop(0)(cmd, log_path)


def make_job(tmp_path, kind="removable", **extra):
    target = Target(kind=kind, id="disk9", name="Disk", label="GAME", size=1474560, extra=extra)
    work = tmp_path / "work"
    work.mkdir()
    return Job(target, FakeLink(), str(work), "GAME")


def out_dir(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    return str(out)


# ---------------------------------------------------------------- Greaseweazle


def gw_step(rc, scp_bytes=None, log=""):
    def step(cmd, log_path):
        write(log_path, log)
        if scp_bytes is not None:
            write(cmd[-1], scp_bytes)
        return rc

    return step


def run_gw(tmp_path, monkeypatch, step):
    tools = Tools(step)
    monkeypatch.setattr(methods, "run_tool", tools)
    out = out_dir(tmp_path)
    return GreaseweazleRead("A").run(make_job(tmp_path, kind="flux"), out), tools, out


def test_gw_command_line(tmp_path, monkeypatch):
    _, tools, out = run_gw(tmp_path, monkeypatch, gw_step(0, b"SCP"))
    log = os.path.join(out, "GAME greaseweazle log.txt")
    scp = os.path.join(out, "GAME.scp")
    tail = ["--gw", log, "read", "--device", "disk9", "--drive", "A", "--revs", "3"]
    tail += ["--tracks", "c=0-81:h=0-1", scp]
    assert tools.calls[0][-len(tail) :] == tail


def test_gw_reads_every_other_track_of_a_40_track_disk(tmp_path, monkeypatch):
    tools = Tools(gw_step(0, b"SCP"))
    monkeypatch.setattr(methods, "run_tool", tools)
    job = make_job(tmp_path, kind="flux", forty_track=True)
    outcome = GreaseweazleRead("A").run(job, out_dir(tmp_path))
    assert tools.calls[0][-3:-1] == ["--tracks", "c=0-39:h=0-1:step=2"]
    assert "cylinders 0-39 of a 40-track disk (every other track of an 80-track drive)" in (
        outcome.description
    )


def test_gw_exit_0_with_a_file_is_complete(tmp_path, monkeypatch):
    outcome, _, _ = run_gw(tmp_path, monkeypatch, gw_step(0, b"SCP"))
    assert outcome.status == "complete"
    assert outcome.description == (
        "raw flux, SuperCard Pro (.scp) format, 3 revolutions per track, "
        "cylinders 0-81, both sides, Greaseweazle drive A"
    )


def test_gw_hardware_error_deletes_the_image_file(tmp_path):
    # gw v1.23 prints "Command Failed" and still exits 0 after No Index, Track 0 not
    # found or No Unit. ADI relies on what gw does then: its image's __exit__ deletes
    # the file (image/image.py:64-76), so ADI finds no .scp and calls the read failed.
    # This test fails if a Greaseweazle upgrade stops doing that.
    from greaseweazle.image.scp import SCP
    from greaseweazle.usb import Ack, Cmd, CmdError

    path = tmp_path / "GAME.scp"
    with pytest.raises(CmdError):
        with SCP.to_file(str(path), None, False, {}):
            raise CmdError((Cmd.GetFluxStatus,), Ack.NoIndex)
    assert not path.exists()


def test_gw_command_failed_with_exit_0_and_no_file_is_failed(tmp_path, monkeypatch):
    log = "T0.0: Raw Flux (3 revs)\nCommand Failed: GetFluxStatus: No Index\n"
    outcome, _, _ = run_gw(tmp_path, monkeypatch, gw_step(0, None, log))
    assert outcome.status == "failed" and outcome.note == "Command Failed: GetFluxStatus: No Index"


def test_gw_error_exit_with_a_file_is_partial_with_an_unknown_amount(tmp_path, monkeypatch):
    log = "T40.1: Raw Flux\nFATAL ERROR: USB disconnected\n"
    outcome, _, _ = run_gw(tmp_path, monkeypatch, gw_step(1, b"SCP", log))
    assert outcome.status == "partial" and outcome.bad_bytes == methods.UNKNOWN_AMOUNT
    assert outcome.note == "FATAL ERROR: USB disconnected"


def test_gw_fatal_error_keeps_the_reason_gw_prints_on_the_next_line(tmp_path, monkeypatch):
    log = "T0.0: Raw Flux\n** FATAL ERROR:\nTrack0 signal absent\nTime elapsed: 2.10 seconds\n"
    outcome, _, _ = run_gw(tmp_path, monkeypatch, gw_step(1, None, log))
    assert outcome.status == "failed" and outcome.note == "** FATAL ERROR: Track0 signal absent"


def test_gw_no_file_is_failed_with_the_log_error(tmp_path, monkeypatch):
    log = "Command Failed: GetFluxStatus: No Index\n"
    outcome, _, _ = run_gw(tmp_path, monkeypatch, gw_step(0, b"", log))
    assert outcome.status == "failed" and outcome.note == "Command Failed: GetFluxStatus: No Index"


def test_gw_no_file_and_quiet_log_says_the_exit_code(tmp_path, monkeypatch):
    outcome, _, _ = run_gw(tmp_path, monkeypatch, gw_step(2))
    assert outcome.status == "failed" and outcome.note == "gw exited with code 2"


# ---------------------------------------------------------------- redumper


@pytest.fixture
def redumper(monkeypatch):
    monkeypatch.setattr(methods, "prepare_redumper", lambda work: "redumper")
    monkeypatch.setattr(Redumper, "_drive", staticmethod(lambda target: "disk4"))
    monkeypatch.setattr(methods, "redumper_version", lambda: "b778")


CUE = "FILE x BINARY\n  TRACK 01 MODE1/2352\nFILE y BINARY\n  TRACK 02 AUDIO\n"


def make_image(cmd):
    out, base = cmd[-2].split("=", 1)[1], cmd[-1].split("=", 1)[1]
    write(os.path.join(out, base + ".cue"), CUE)
    write(os.path.join(out, base + " (Track 1).bin"), b"bin")


def dump_only(rc, log=""):
    def step(cmd, log_path):
        out, base = cmd[-2].split("=", 1)[1], cmd[-1].split("=", 1)[1]
        write(os.path.join(out, base + ".scram"), b"scram")
        write(log_path, log)
        return rc

    return step


def image_step(rc):
    def step(cmd, log_path):
        make_image(cmd)
        return rc

    return step


def nothing(rc):
    return lambda cmd, log_path: rc


def run_redumper(tmp_path, monkeypatch, *steps):
    tools = Tools(*steps)
    monkeypatch.setattr(methods, "run_tool", tools)
    out = out_dir(tmp_path)
    outcome = Redumper().run(make_job(tmp_path, kind="optical"), out)
    return outcome, [c[1] for c in tools.calls], tools, out


def test_redumper_clean_dump(tmp_path, monkeypatch, redumper):
    outcome, steps, tools, out = run_redumper(tmp_path, monkeypatch, image_step(0))
    assert steps == ["disc"] and outcome.status == "complete"
    assert tools.calls[0] == [
        "redumper",
        "disc",
        "--retries=20",
        "--drive=disk4",
        f"--image-path={out}",
        "--image-name=GAME",
    ]
    assert outcome.description == "BIN/CUE, 2 tracks (1 audio), made with redumper b778"


def test_redumper_errors_then_refine_and_split_work(tmp_path, monkeypatch, redumper):
    outcome, steps, _, _ = run_redumper(
        tmp_path, monkeypatch, dump_only(1), nothing(0), image_step(0)
    )
    assert steps == ["disc", "refine", "split"] and outcome.status == "complete"


def redumper_log(what, scsi, c2, unit=" samples"):
    """The summary redumper b778 prints after a pass (cd_dump.ixx; dvd_dump.ixx has no unit)."""
    second = "C2" if unit else "EDC"
    return f"{what}: \n  SCSI: {scsi}{unit}\n  {second}: {c2}{unit}\n"


def test_redumper_force_split_is_partial_with_error_samples(tmp_path, monkeypatch, redumper):
    log = redumper_log("media errors", 10, 5) + "error: SCSI/read/data errors detected\n"
    outcome, steps, _, _ = run_redumper(
        tmp_path, monkeypatch, dump_only(1, log), nothing(0), nothing(1), image_step(1)
    )
    assert steps == ["disc", "refine", "split", "split"]
    assert outcome.status == "partial" and outcome.bad_bytes == (10 + 5) * 4
    assert outcome.note == (
        "media errors: SCSI: 10 samples / error: SCSI/read/data errors detected"
    )
    assert outcome.description.endswith("; some sectors had read errors (split with --force-split)")


@pytest.mark.parametrize(
    "got_back, unread, unit, each",
    [
        ((4, 1), 600 + 300 - 5 - 100, " samples", 4),
        ((0, 0), 600 + 300 - 100, " samples", 4),  # nothing more: not "one sector"
        ((4, 1), 600 + 300 - 5 - 100, "", 2048),  # a DVD's are sectors
    ],
)
def test_redumper_partial_counts_what_refine_left_unread(
    tmp_path, monkeypatch, redumper, got_back, unread, unit, each
):
    # Going over the bad parts, redumper says how much it got back, not what's left. It
    # does that once as part of "disc", then again when ADI asks it to refine.
    disc_log = redumper_log("media errors", 600, 300, unit)
    disc_log += redumper_log("correction statistics", 100, 0, unit)

    def refine(cmd, log_path):
        write(log_path, redumper_log("correction statistics", got_back[0], got_back[1], unit))
        return 0

    outcome, _, _, _ = run_redumper(
        tmp_path, monkeypatch, dump_only(1, disc_log), refine, nothing(1), image_step(1)
    )
    assert outcome.status == "partial" and outcome.bad_bytes == unread * each


def test_redumper_force_split_with_no_counts_assumes_one_sector(tmp_path, monkeypatch, redumper):
    outcome, _, _, _ = run_redumper(
        tmp_path, monkeypatch, dump_only(1), nothing(0), nothing(1), image_step(1)
    )
    assert outcome.status == "partial" and outcome.bad_bytes == 2352


def test_redumper_nothing_dumped_is_failed(tmp_path, monkeypatch, redumper):
    outcome, steps, _, _ = run_redumper(tmp_path, monkeypatch, nothing(5))
    assert steps == ["disc"] and outcome.status == "failed"
    assert outcome.note == "redumper exited with code 5"


def test_redumper_split_that_never_makes_an_image_is_failed(tmp_path, monkeypatch, redumper):
    outcome, steps, _, _ = run_redumper(
        tmp_path, monkeypatch, dump_only(1), nothing(0), nothing(1), nothing(1)
    )
    assert steps == ["disc", "refine", "split", "split"] and outcome.status == "failed"
    assert outcome.note == "redumper exited with code 1"


# ---------------------------------------------------------------- ADI's copier


def run_rescue(tmp_path, monkeypatch, dev, path="unused"):
    monkeypatch.setattr(methods.rawdev, "device_path", lambda target, variant="primary": path)
    monkeypatch.setattr(methods.rawdev, "open_device", lambda path, kind: dev)
    out = out_dir(tmp_path)
    return RescueCopy().run(make_job(tmp_path), out), out


def test_rescue_copy_with_bad_sectors_is_partial_with_a_map(tmp_path, monkeypatch):
    outcome, out = run_rescue(tmp_path, monkeypatch, FakeDevice(make(512 * 64), bad={3, 4}))
    assert outcome.status == "partial" and outcome.bad_bytes == 2 * 512
    assert outcome.note == "2 unreadable sectors, filled with zeros"
    assert sorted(os.listdir(out)) == ["GAME unreadable sectors.txt", "GAME.img"]


def test_rescue_copy_that_reads_nothing_is_failed_and_leaves_no_image(tmp_path, monkeypatch):
    outcome, out = run_rescue(tmp_path, monkeypatch, FakeDevice(make(512 * 8), bad=range(8)))
    assert outcome.status == "failed" and outcome.note == "no sector of unused could be read"
    assert os.listdir(out) == []


ONE_PARTITION = (
    "This is only the disk's E: partition. The rest of the disk (about 1.0 MB, with its "
    "partition table) isn't in it."
)


@pytest.mark.parametrize(
    "bad, missing",
    [
        ((), ONE_PARTITION),
        (
            {3, 4},
            f"{ONE_PARTITION} About 1.0 KB of the partition couldn't be read either; "
            "those parts are filled with zeros.",
        ),
    ],
)
def test_a_copy_of_one_partition_isnt_complete(tmp_path, monkeypatch, bad, missing):
    # Windows' second way in reads the drive letter: one partition of a partitioned disk.
    dev = FakeDevice(make(512 * 64), bad=bad)
    dev.disk_size += 1_048_576
    outcome, _ = run_rescue(tmp_path, monkeypatch, dev, "\\\\.\\E:")
    assert outcome.status == "partial" and outcome.missing == missing
    assert outcome.bad_bytes == 1_048_576 + len(bad) * 512


def test_a_drive_letter_that_is_the_whole_disk_is_complete(tmp_path, monkeypatch):
    # A floppy, or a card with no partition table.
    outcome, _ = run_rescue(tmp_path, monkeypatch, FakeDevice(make(512 * 64)), "\\\\.\\E:")
    assert outcome.status == "complete" and not outcome.missing


def test_a_whole_disk_copy_with_little_unread_beats_a_copy_of_one_partition(tmp_path, monkeypatch):
    whole = Outcome("partial", bad_bytes=4096)
    dev = FakeDevice(make(512 * 64))
    dev.disk_size += 1_048_576
    one, _ = run_rescue(tmp_path, monkeypatch, dev, "\\\\.\\E:")
    assert best_of([whole, one]) is whole


def test_a_copy_of_one_partition_stopped_partway_says_both(tmp_path, monkeypatch):
    dev = FakeDevice(make(512 * 1024))
    dev.disk_size += 1_048_576
    monkeypatch.setattr(methods.rawdev, "device_path", lambda *a: "\\\\.\\E:")
    monkeypatch.setattr(methods.rawdev, "open_device", lambda path, kind: dev)
    job, out, copier = make_job(tmp_path), out_dir(tmp_path), RescueCopy("alternate")
    real_read = dev.read_at

    def read_at(offset, length):
        if offset:
            job.link.cancel.set()
        return real_read(offset, length)

    dev.read_at = read_at  # type: ignore[method-assign]
    with pytest.raises(Cancelled):
        copier.run(job, out)
    outcome = copier.stopped(job, out)
    assert outcome.missing.startswith(f"{ONE_PARTITION} It was stopped at sector 256 of 1,024")
    assert outcome.bad_bytes == 1_048_576 + 768 * 512


# ---------------------------------------------------------------- the time limit on retries


class Clock:
    """A clock that only moves when it's told to."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def limited_job(tmp_path, limit, kind="removable"):
    job, clock = make_job(tmp_path, kind), Clock()
    job.retries = RetryClock(limit, clock)
    return job, clock


def slow_disk(clock, sectors, bad, seconds):
    """A disk whose bad reads each take the drive `seconds`."""
    dev = FakeDevice(make(512 * sectors), bad=bad)
    read = dev.read_at

    def read_at(offset, length):
        try:
            return read(offset, length)
        except OSError:
            clock.now += seconds
            raise

    dev.read_at = read_at  # type: ignore[method-assign]
    return dev


def test_the_copier_stops_retrying_at_the_time_limit_and_keeps_what_it_read(tmp_path, monkeypatch):
    # The first 128 sectors are read as one chunk. Tried one by one, all but 2-9 read.
    job, clock = limited_job(tmp_path, limit=50)
    dev = slow_disk(clock, 1024, set(range(2, 10)), seconds=10)
    monkeypatch.setattr(methods.rawdev, "device_path", lambda *a: "disk")
    monkeypatch.setattr(methods.rawdev, "open_device", lambda path, kind: dev)
    later = Scripted("later", Outcome("complete"))
    best, attempts = orchestrate(job, [RescueCopy(), later])
    # Trying 2-6 again took the 50 s. Trying each sector once came first, so doesn't count.
    assert best.status == "partial" and best.bad_bytes == 8 * 512
    assert best.missing == (
        "8 sectors couldn't be read (it was stopped while trying them again). "
        "They're filled with zeros."
    )
    assert not later.ran and attempts[1].skipped
    assert attempts[1].note == "the time for hard-to-read parts was used up"
    with open(os.path.join(best.dir, "GAME.img"), "rb") as f:
        image = f.read()
    assert image[:1024] == dev.data[:1024] and image[10 * 512 :] == dev.data[10 * 512 :]


def test_a_first_try_at_each_sector_isnt_limited(tmp_path, monkeypatch):
    job, clock = limited_job(tmp_path, limit=50)
    dev = slow_disk(clock, 1024, {0, 200, 400, 600, 800, 1000}, seconds=10)
    monkeypatch.setattr(methods.rawdev, "device_path", lambda *a: "disk")
    monkeypatch.setattr(methods.rawdev, "open_device", lambda path, kind: dev)
    best, _ = orchestrate(job, [RescueCopy()])
    # Six bad chunks took 60 s and their six bad sectors 60 s, before the 50 s began.
    assert job.retries.reached and best.bad_bytes == 6 * 512


def test_good_sectors_are_kept_when_an_earlier_method_used_up_the_time(tmp_path, monkeypatch):
    # redumper took the whole 2 hours and made no image.
    job, clock = limited_job(tmp_path, limit=50)
    job.retries.spent, job.retries.reached = 50, True
    dev = slow_disk(clock, 1024, {5, 300, 900}, seconds=10)
    monkeypatch.setattr(methods.rawdev, "device_path", lambda *a: "disk")
    monkeypatch.setattr(methods.rawdev, "open_device", lambda path, kind: dev)
    best, _ = orchestrate(job, [Scripted("redumper", Outcome("failed")), RescueCopy()])
    assert best.status == "partial" and best.bad_bytes == 3 * 512


def test_with_a_copy_already_every_try_at_a_sector_is_limited(tmp_path, monkeypatch):
    job, clock = limited_job(tmp_path, limit=50)
    dev = slow_disk(clock, 1024, set(range(2, 10)), seconds=10)
    monkeypatch.setattr(methods.rawdev, "device_path", lambda *a: "disk")
    monkeypatch.setattr(methods.rawdev, "open_device", lambda path, kind: dev)
    copy = Scripted("first", Outcome("partial", bad_bytes=512))
    best, attempts = orchestrate(job, [copy, RescueCopy()])
    assert best is attempts[0] and attempts[1].stopped and clock.now == 50


def test_only_ddrescues_retrying_counts_towards_the_limit(tmp_path, monkeypatch):
    job, clock = limited_job(tmp_path, limit=100)

    def run_tool(job, cmd, log_path, parse):
        for step in ("Copying non-tried", "Trimming failed", "Scraping failed", "Retrying bad"):
            parse(f"{step} blocks... Pass 1 (forwards)")
            clock.now += 60
        job.retries.stop()
        return ddrescue_step(0, BAD_MAP)(cmd, log_path)

    monkeypatch.setattr(methods, "run_tool", run_tool)
    Ddrescue().run(job, out_dir(tmp_path))
    assert job.retries.spent == 60


class TakesTime(Method):
    """A method that reads for `seconds`, saving as it goes."""

    def __init__(self, ident, clock, seconds, result):
        self.id = self.title = ident
        self.clock, self.seconds, self.result = clock, seconds, result

    def run(self, job, out):
        write(os.path.join(out, "GAME.img"), b"some")
        self.clock.now += self.seconds
        job.retries.check()
        return self.result


def test_reading_the_disk_again_counts_towards_the_limit(tmp_path):
    job, clock = limited_job(tmp_path, limit=100)
    first = TakesTime("first", clock, 1000, Outcome("partial", bad_bytes=512))
    again = TakesTime("again", clock, 60, Outcome("partial", bad_bytes=1024))
    third = TakesTime("third", clock, 60, Outcome("complete"))
    fourth = Scripted("fourth", Outcome("complete"))
    best, attempts = orchestrate(job, [first, again, third, fourth])
    assert best is attempts[0] and not fourth.ran
    assert [(a.stopped, a.skipped) for a in attempts] == [
        (False, False),
        (False, False),
        (True, False),
        (False, True),
    ]
    assert os.listdir(attempts[2].dir) == ["GAME.img"]  # what it read is kept too


def test_without_a_copy_yet_the_next_method_still_gets_its_first_pass(tmp_path):
    job, clock = limited_job(tmp_path, limit=100)
    job.retries.reached = True
    second = TakesTime("second", clock, 1000, Outcome("partial", bad_bytes=512))
    best, _ = orchestrate(job, [Scripted("first", Outcome("failed")), second])
    assert best.method is second


def out_of_time(step):
    """A tool that was stopped at the time limit after doing `step`."""

    def stopped(cmd, log_path):
        step(cmd, log_path)
        raise TimeLimit()

    return stopped


def test_redumper_out_of_time_makes_an_image_from_what_it_read(tmp_path, monkeypatch, redumper):
    log = redumper_log("media errors", 600, 300) + redumper_log("correction statistics", 5, 100)
    outcome, steps, tools, _ = run_redumper(
        tmp_path, monkeypatch, out_of_time(dump_only(1, log)), image_step(0)
    )
    # No more going over the bad parts, and a forced split even exits 0: never COMPLETE.
    assert steps == ["disc", "split"] and "--force-split" in tools.calls[1]
    assert outcome.status == "partial" and outcome.bad_bytes == (900 - 105) * 4


def test_redumper_out_of_time_in_its_second_go_makes_an_image_too(tmp_path, monkeypatch, redumper):
    outcome, steps, _, _ = run_redumper(
        tmp_path, monkeypatch, dump_only(1), out_of_time(nothing(0)), image_step(0)
    )
    assert steps == ["disc", "refine", "split"] and outcome.status == "partial"


def test_only_redumpers_going_over_bad_parts_counts_towards_the_limit(tmp_path):
    job, clock = limited_job(tmp_path, limit=100, kind="optical")
    parse = Redumper()._parser(job)
    for step, seconds in (("DUMP", 1000), ("REFINE", 60), ("SPLIT", 1000), ("END", 0)):
        parse(f"*** {step} (time check: 0s)")
        clock.now += seconds
    assert job.retries.spent == 60 and job.retries.since is None


def test_ddrescue_out_of_time_says_whats_missing_from_its_map(tmp_path, monkeypatch):
    monkeypatch.setattr(methods, "run_tool", Tools(out_of_time(ddrescue_step(1, BAD_MAP))))
    outcome = Ddrescue().run(make_job(tmp_path), out_dir(tmp_path))
    assert (outcome.status, outcome.bad_bytes) == ("partial", 0x400)


# ---------------------------------------------------------------- hdiutil, cdrdao, ddrescue, dd


def test_hdiutil_success_renames_cdr(tmp_path, monkeypatch):
    def step(cmd, log_path):
        write(cmd[-1] + ".cdr", b"img")
        return 0

    monkeypatch.setattr(methods, "run_tool", Tools(step))
    out = out_dir(tmp_path)
    outcome = HdiutilCopy().run(make_job(tmp_path), out)
    assert outcome.status == "complete" and os.listdir(out) == ["GAME.img"]


def test_hdiutil_failure_removes_cdr(tmp_path, monkeypatch):
    def step(cmd, log_path):
        write(cmd[-1] + ".cdr", b"half")
        write(log_path, "hdiutil: create failed - Resource busy\n")
        return 1

    monkeypatch.setattr(methods, "run_tool", Tools(step))
    out = out_dir(tmp_path)
    outcome = HdiutilCopy().run(make_job(tmp_path), out)
    assert outcome.status == "failed" and os.listdir(out) == []
    assert outcome.note == "hdiutil: create failed - Resource busy"


def test_cdrdao_is_complete_when_it_exits_0_with_a_bin(tmp_path, monkeypatch):
    def step(cmd, log_path):
        write(cmd[cmd.index("--datafile") + 1], b"bin")
        return 0

    monkeypatch.setattr(methods, "run_tool", Tools(step))
    monkeypatch.setattr(methods.shutil, "which", lambda name: None)  # no toc2cue
    outcome = Cdrdao().run(make_job(tmp_path, kind="optical"), out_dir(tmp_path))
    assert outcome.status == "complete"


def ddrescue_step(rc, mapfile):
    def step(cmd, log_path):
        write(cmd[-2], b"x" * 4096)
        if mapfile is not None:
            write(cmd[-1], mapfile)
        return rc

    return step


GOOD_MAP = "# Mapfile\n0x00001000  +  1\n0x00000000  0x00001000  +\n"
BAD_MAP = "# Mapfile\n0x00001000  +  1\n0x00000000  0x00000C00  +\n0x00000C00  0x00000400  -\n"


@pytest.mark.parametrize(
    ("rc", "mapfile", "status", "bad"),
    [
        (0, GOOD_MAP, "complete", 0),
        (0, BAD_MAP, "partial", 0x400),
        (1, GOOD_MAP, "partial", 1),  # error exit but nothing marked bad: 1 byte, to rank it
        (0, None, "failed", 0),  # no map file at all
    ],
)
def test_ddrescue_outcomes(tmp_path, monkeypatch, rc, mapfile, status, bad):
    monkeypatch.setattr(methods, "run_tool", Tools(ddrescue_step(rc, mapfile)))
    outcome = Ddrescue().run(make_job(tmp_path), out_dir(tmp_path))
    assert (outcome.status, outcome.bad_bytes) == (status, bad)


@pytest.mark.parametrize(
    ("rc", "image", "log", "status", "bad"),
    [
        (0, b"x" * 1024, "1024 bytes copied\n", "complete", 0),
        (
            1,
            b"x" * 1024,
            "dd: error reading '/dev/sr0'\ndd: error reading '/dev/sr0'\n",
            "partial",
            1024,
        ),
        (1, b"x" * 1024, "", "partial", 512),  # error exit, no errors counted: one sector
        (1, b"", "dd: failed to open\n", "failed", 0),
    ],
)
def test_dd_outcomes(tmp_path, monkeypatch, rc, image, log, status, bad):
    def step(cmd, log_path):
        write(cmd[2].split("=", 1)[1], image)
        write(log_path, log)
        return rc

    monkeypatch.setattr(methods, "run_tool", Tools(step))
    outcome = DdCopy().run(make_job(tmp_path), out_dir(tmp_path))
    assert (outcome.status, outcome.bad_bytes) == (status, bad)


# ---------------------------------------------------------------- the worker


class Scripted(Method):
    def __init__(self, ident, result):
        self.id = self.title = ident
        self.result = result
        self.ran = False

    def run(self, job, out):
        self.ran = True
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


@pytest.mark.parametrize("stop", [Cancelled(), DiskGone()])
def test_cancel_and_disk_gone_stop_the_chain(tmp_path, stop):
    job = make_job(tmp_path)
    later = Scripted("later", Outcome("complete"))
    with pytest.raises(type(stop)):
        orchestrate(job, [Scripted("first", stop), later])
    assert not later.ran


def test_dev_fail_forces_a_method_to_fail(tmp_path):
    job = make_job(tmp_path)
    job.dev_fail = {"first"}
    best, attempts = orchestrate(
        job, [Scripted("first", Outcome("complete")), Scripted("ok", Outcome("complete"))]
    )
    assert best.method.id == "ok"
    assert attempts[0].note == "RuntimeError: failure forced for testing"


def test_problem_report_keeps_only_small_text_files(tmp_path):
    job = make_job(tmp_path)

    class LeavesFiles(Method):
        id, title = "gw", "Greaseweazle"

        def run(self, job, out):
            write(os.path.join(out, "GAME greaseweazle log.txt"), "No Index")
            write(os.path.join(out, "GAME.scp"), b"flux")
            write(os.path.join(out, "huge.log"), b"x" * 2_000_001)
            return Outcome("failed", note="Command Failed: No Index")

    best, attempts = orchestrate(job, [LeavesFiles()])
    _, final, _ = finalize(job, best, attempts, datetime.datetime(2026, 12, 3, 14, 22))
    assert sorted(os.listdir(os.path.join(final, "Logs"))) == ["gw GAME greaseweazle log.txt"]


def test_space_needed(tmp_path):
    assert needed_space(Target(kind="removable", id="x", name="x", size=0)) == 0
    assert needed_space(Target(kind="removable", id="x", name="x", size=1474560)) == 51_622_016
    # 700 MB × 2.3 + 50 MB, one byte short from float rounding (harmless).
    assert needed_space(Target(kind="optical", id="x", name="x", size=700_000_000)) == 1_659_999_999


class Got:
    """How a stand-in got the disk: puts it back (remounts it) if it isn't ejected."""

    words = "let go normally"

    def __init__(self, target, remounted):
        self.target, self.remounted = target, remounted

    def finish(self, ejected):
        if not ejected:
            self.remounted.append(self.target)


@pytest.fixture
def worker_env(tmp_path, monkeypatch):
    """run_job with the disk handling stubbed out.

    Returns (work folder, targets ejected, targets remounted)."""
    work = tmp_path / "ADI-work"
    ejected: list[Target] = []
    remounted: list[Target] = []
    monkeypatch.setattr(worker, "make_work_dir", lambda parent: (work.mkdir(), str(work))[1])
    monkeypatch.setattr(worker.devices, "revalidate", lambda target, allow_virtual: target)
    monkeypatch.setattr(worker.devices, "prepare", lambda target, job: Got(target, remounted))
    monkeypatch.setattr(worker.devices, "eject", ejected.append)
    return work, ejected, remounted


ARGS = argparse.Namespace(
    work_parent="", dev_fail="", dev_retry_limit=7200, uid=-1, gid=-1, allow_virtual=False
)
FLOPPY = Target(kind="flux", id="/dev/ttyACM0", name="Floppy (Greaseweazle)", size=0)


def test_greaseweazle_hint_when_every_drive_says_no_index(worker_env, monkeypatch):
    work, ejected, _ = worker_env
    chain = [Scripted(d, Outcome("failed", note="Command Failed: No Index")) for d in "AB01"]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(FLOPPY, FakeLink(), ARGS)
    assert result["type"] == "done" and result["status"] == "failed"
    assert result["hint"] == "greaseweazle" and result["name"].startswith("Problem report ")
    assert sorted(os.listdir(work)) == [result["name"]]  # _attempts, _logs, _tools removed
    assert ejected == []


@pytest.mark.parametrize(
    ("note", "hint"),
    [
        ("ERROR: Device firmware version 0.27 is unsupported", "firmware"),
        ("ERROR: Device is in Firmware Update Mode", "firmware"),
        ("OSError: [Errno 28] No space left on device", "space"),
        ("PermissionError: [Errno 13] Permission denied: '/dev/sr0'", "permission"),
        ("no sector of /dev/rdisk4 could be read", None),  # the disk, as far as we know
    ],
)
def test_a_failed_job_says_why_when_the_notes_tell(worker_env, monkeypatch, note, hint):
    chain = [Scripted("first", Outcome("failed", note=note)), Scripted("x", Outcome("failed"))]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    target = Target(kind="optical", id="disk4", name="CD or DVD", size=0)
    assert run_job(target, FakeLink(), ARGS).get("hint") == hint


def test_a_finished_job_leaves_only_its_folder_and_ejects(worker_env, monkeypatch):
    work, ejected, _ = worker_env

    class Writes(Method):
        id = title = "ok"

        def run(self, job, out):
            write(os.path.join(out, job.base + ".img"), b"img")
            return Outcome("complete")

    monkeypatch.setattr(worker, "chain_for", lambda target: [Writes()])
    target = Target(kind="removable", id="disk9", name="Floppy disk", label="GAME", size=0)
    result = run_job(target, FakeLink(), ARGS)
    assert result["status"] == "complete" and "hint" not in result
    assert sorted(os.listdir(os.path.join(work, result["name"]))) == [
        "About this image.txt",
        "GAME.img",
    ]
    assert ejected == [target]


class Writes(Scripted):
    """Leaves an image in its folder, then returns or raises like Scripted. When
    stopped, says it kept `kept` (an Outcome), or nothing."""

    def __init__(self, ident, result, kept=None):
        super().__init__(ident, result)
        self.kept = kept

    def run(self, job, out):
        with open(os.path.join(out, f"{self.id}.img"), "wb") as f:
            f.write(b"what was read")
        return super().run(job, out)

    def stopped(self, job, out):
        return self.kept


ZIP = Target(kind="removable", id="disk9", name="Zip disk", label="GAME", size=100_000)


def test_the_receipt_says_the_time_limit_was_reached(tmp_path):
    job, clock = limited_job(tmp_path, limit=7200)
    first = TakesTime("first", clock, 60, Outcome("partial", bad_bytes=512))
    again = TakesTime("again", clock, 7200, Outcome("complete"))
    best, attempts = orchestrate(job, [first, again])
    _, final, _ = finalize(job, best, attempts, datetime.datetime(2026, 12, 3, 14, 22))
    with open(os.path.join(final, RECEIPT_NAME), encoding="utf-8") as f:
        receipt = " ".join(f.read().split())
    assert (
        "Time limit: ADI spends at most 2 hours on parts of a disk that won't read, and "
        "this disk took all of it. Everything it had read by then was kept."
    ) in receipt
    assert "2. again: stopped partway" in receipt


def receipt_of(work, result):
    with open(os.path.join(work, result["name"], RECEIPT_NAME), encoding="utf-8") as f:
        return f.read()


@pytest.mark.parametrize("stop, reason", [(Cancelled(), "cancelled"), (DiskGone(), "gone")])
def test_stopping_keeps_what_was_read_in_a_cancelled_folder(worker_env, monkeypatch, stop, reason):
    work, ejected, remounted = worker_env
    chain = [Writes("first", Outcome("partial", bad_bytes=512)), Scripted("second", stop)]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(ZIP, FakeLink(), ARGS)
    assert result["type"] == "done" and result["stopped"] == reason
    assert result["name"].endswith(" CANCELLED")
    assert sorted(os.listdir(work / result["name"])) == [RECEIPT_NAME, "first.img"]
    receipt = receipt_of(work, result)
    assert "Result:        CANCELLED." in receipt and "About 512 bytes" in receipt
    assert "  2. second: stopped before it read anything" in receipt
    assert "Disk access:   let go normally" in receipt
    assert ejected == [] and remounted == [ZIP]  # left in the drive, to try again


def test_what_a_stopped_method_had_read_is_kept_with_whats_missing(worker_env, monkeypatch):
    work, _, _ = worker_env
    kept = Outcome("partial", bad_bytes=60_000, missing="Sectors 80 to 195 weren't read.")
    monkeypatch.setattr(worker, "chain_for", lambda target: [Writes("copier", Cancelled(), kept)])
    result = run_job(ZIP, FakeLink(), ARGS)
    assert sorted(os.listdir(work / result["name"])) == [RECEIPT_NAME, "copier.img"]
    receipt = receipt_of(work, result)
    assert "Sectors 80 to 195 weren't read." in receipt
    assert "  1. copier: stopped partway" in receipt


def test_an_earlier_copy_that_beats_the_stopped_one_says_what_it_lacks(worker_env, monkeypatch):
    work, _, _ = worker_env
    kept = Outcome("partial", bad_bytes=60_000, missing="Sectors 80 to 195 weren't read.")
    chain = [
        Writes("first", Outcome("partial", bad_bytes=512)),
        Writes("second", Cancelled(), kept),
    ]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(ZIP, FakeLink(), ARGS)
    assert os.listdir(work / result["name"] / "Other attempts") == ["second"]
    receipt = flat(receipt_of(work, result))
    assert "Made with: first" in receipt
    assert "Missing: About 512 bytes could not be read; those parts are filled with zeros." in (
        receipt
    )
    assert "Sectors 80 to 195" not in receipt and "2. second: stopped partway" in receipt


def test_stopping_before_anything_was_read_keeps_nothing(worker_env, monkeypatch):
    work, _, _ = worker_env
    chain = [Scripted("x", Outcome("failed")), Writes("y", Cancelled(), kept=None)]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    with pytest.raises(Cancelled):
        run_job(ZIP, FakeLink(), ARGS)
    assert not work.exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows has no Ctrl-C for a windowless process")
def test_stopping_a_stuck_greaseweazle_keeps_its_tracks_in_a_cancelled_folder(
    worker_env, monkeypatch
):
    # Like gw: on Ctrl-C it writes the tracks read so far to the .scp and exits 1.
    fake_gw = """
import signal, sys, time
log, scp = sys.argv[2], sys.argv[-1]
def save(*args):
    open(scp, "wb").write(b"SCP partial")
    sys.exit(1)
signal.signal(signal.SIGINT, save)
open(log, "w").write("T0.0: Raw Flux (3 revs)\\nT0.1: Raw Flux (3 revs)\\n")
time.sleep(30)  # stuck, and the person clicks Stop
"""
    work, _, _ = worker_env
    monkeypatch.setattr(methods, "self_command", lambda *a: [sys.executable, "-c", fake_gw, *a])
    monkeypatch.setattr(worker, "chain_for", lambda target: [GreaseweazleRead("A")])
    link = FakeLink()
    threading.Timer(1.5, link.cancel.set).start()
    result = run_job(FLOPPY, link, ARGS)
    folder = work / result["name"]
    assert result["stopped"] == "cancelled" and result["name"].endswith(" CANCELLED")
    assert [p.read_bytes() for p in folder.glob("*.scp")] == [b"SCP partial"]
    assert "Missing:       Every track after cylinder 0, side 1." in receipt_of(work, result)


def test_a_problem_report_has_the_worker_log_with_any_traceback(worker_env, monkeypatch):
    work, _, _ = worker_env
    chain = [Scripted("boom", ValueError("kaboom")), Scripted("no", Outcome("failed"))]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(FLOPPY, FakeLink(), ARGS)
    logs = os.path.join(work, result["name"], "Logs")
    with open(os.path.join(logs, "ADI worker.log"), encoding="utf-8") as f:
        text = f.read()
    assert "Traceback" in text and "ValueError: kaboom" in text
    assert "no: failed" in text


@pytest.mark.parametrize("end", ["failed", "cancelled"])
def test_a_disk_that_isnt_ejected_is_mounted_again(worker_env, monkeypatch, end):
    _, ejected, remounted = worker_env
    last = Outcome("failed") if end == "failed" else Cancelled()
    monkeypatch.setattr(worker, "chain_for", lambda target: [Scripted("x", last)])
    target = Target(kind="removable", id="disk9", name="Floppy disk", size=0)
    try:
        run_job(target, FakeLink(), ARGS)
    except Cancelled:
        pass
    assert ejected == [] and remounted == [target]


def test_not_enough_space_stops_before_reading(worker_env, monkeypatch):
    work, _, _ = worker_env
    monkeypatch.setattr(worker.shutil, "disk_usage", lambda p: SimpleNamespace(free=0))
    target = Target(kind="removable", id="disk9", name="Floppy disk", size=1474560)
    with pytest.raises(UserError) as e:
        run_job(target, FakeLink(), ARGS)
    assert (e.value.code, e.value.detail) == ("space", "51622016")
    assert not work.exists()


# ---------------------------------------------------------------- the receipt


def flux_receipt(tmp_path, status, **more):
    write(tmp_path / "GAME.scp", b"SCP")
    info = {
        "target": FLOPPY,
        "status": status,
        "method": "Greaseweazle, drive A",
        "description": "raw flux",
        "bad_bytes": methods.UNKNOWN_AMOUNT if status == "partial" else 0,
        "started": datetime.datetime(2026, 12, 3, 14, 22, 5),
        "finished": datetime.datetime(2026, 12, 3, 14, 25, 41),
        "os": "macOS 27.0 (arm64)",
        "attempts": [("Greaseweazle, drive A", status, "", "")],
        **more,
    }
    with open(write_receipt(str(tmp_path), info), encoding="utf-8") as f:
        return f.read()


def test_a_flux_receipt_doesnt_claim_the_data_was_read(tmp_path):
    text = flux_receipt(tmp_path, "complete")
    assert "Every part of the disk was read" not in text
    assert "COMPLETE. Flux was captured on every track. It hasn't\n" in text
    assert "been decoded, so whether its data is readable isn't known." in text


def test_a_partial_flux_receipt_says_the_read_stopped_early(tmp_path):
    text = flux_receipt(tmp_path, "partial")
    assert "INCOMPLETE. The flux read stopped early, so tracks are missing." in text
    assert "filled with zeros" not in text and "GB" not in text


def test_a_checked_flux_receipt_says_how_much_decodes(tmp_path):
    text = flux_receipt(tmp_path, "complete", decoded=Decoded("amiga.amigados", 1423, 1760))
    assert (
        "Result: COMPLETE. Flux was captured on every track. Decoded: 1,423 of 1,760 sectors,"
        " reading it as an Amiga disk (Greaseweazle's amiga.amigados). Tracks a game lays"
    ) in flat(text)
    assert "hasn't been decoded" not in flat(text)


def test_a_partial_flux_receipt_says_how_much_of_it_decodes(tmp_path):
    text = flux_receipt(tmp_path, "partial", decoded=Decoded("ibm.1440", 90, 2880))
    assert (
        "INCOMPLETE. The flux read stopped early, so tracks are missing. Decoded: 90 of"
        " 2,880 sectors, reading it as a 1.44 MB PC-style disk"
    ) in flat(text)


def test_a_flux_receipt_says_when_no_usual_format_fits(tmp_path):
    text = flux_receipt(tmp_path, "complete", decoded=NO_FORMAT)
    assert "Decoded: None of the usual formats fit" in flat(text)


def test_gw_checks_how_much_of_what_it_read_decodes(tmp_path, monkeypatch):
    made = make_test_disk(tmp_path / "made.scp", "amiga.amigados", [0])
    monkeypatch.setattr(methods, "run_tool", Tools(gw_step(0, made.read_bytes())))
    job = make_job(tmp_path, kind="flux")
    outcome = GreaseweazleRead("A").run(job, out_dir(tmp_path))
    assert outcome.status == "complete"
    assert outcome.decoded == Decoded("amiga.amigados", 22, 1760)
    said = [m["text"] for m in job.link.sent]
    assert said[0].startswith("Checking what was read… ")
    assert said[-1] == "Checking what was read… 100%"


@pytest.mark.parametrize("forty", [False, True])
def test_gw_checks_a_40_track_read_as_a_40_track_disk(tmp_path, monkeypatch, forty):
    made = make_test_disk(tmp_path / "made.scp", "ibm.360", [0, 20])
    monkeypatch.setattr(methods, "run_tool", Tools(gw_step(0, made.read_bytes())))
    job = make_job(tmp_path, kind="flux", forty_track=forty)
    outcome = GreaseweazleRead("A").run(job, out_dir(tmp_path))
    assert (outcome.decoded.format == "ibm.360") == forty


def test_what_the_check_found_goes_in_the_receipt(worker_env, monkeypatch):
    work, _, _ = worker_env
    checked = Outcome("complete")
    checked.decoded = Decoded("mac.800", 1600, 1600)
    monkeypatch.setattr(worker, "chain_for", lambda target: [Scripted("gw", checked)])
    result = run_job(FLOPPY, FakeLink(), ARGS)
    assert "Decoded: All 1,600 sectors, reading it as an 800 KB Mac disk" in flat(
        receipt_of(work, result)
    )


def test_the_receipt_flushes_each_file_before_hashing_it(tmp_path, monkeypatch):
    synced: list[int] = []
    monkeypatch.setattr(os, "fsync", synced.append)
    text = flux_receipt(tmp_path, "complete")  # one image, then the receipt itself
    assert "GAME.scp" in text and len(synced) == 2


def test_gw_versions_go_in_the_description(tmp_path, monkeypatch):
    log = (
        "ADI: Greaseweazle host tools 1.23\n"
        "ADI: Greaseweazle V4.1, firmware 1.6\n"
        "Reading c=0-81:h=0-1 revs=3\nT0.0: Raw Flux (3 revs)\n"
    )
    outcome, _, _ = run_gw(tmp_path, monkeypatch, gw_step(0, b"SCP", log))
    assert outcome.description.endswith(
        "Greaseweazle drive A (Greaseweazle host tools 1.23; Greaseweazle V4.1, firmware 1.6)"
    )


def test_the_gw_role_logs_the_greaseweazle_versions(tmp_path, monkeypatch):
    import greaseweazle.cli
    from greaseweazle.tools import util

    from adi.main import run_greaseweazle

    def fake_gw():  # opens the device, as gw read does, and stops there
        util.usb_open("/dev/ttyACM0")
        return 0

    monkeypatch.setattr(greaseweazle.cli, "main", fake_gw)
    usb = SimpleNamespace(hw_model=4, hw_submodel=1, version=(1, 6))
    monkeypatch.setattr(util, "usb_open", lambda device: usb)
    log = tmp_path / "gw log.txt"
    assert run_greaseweazle([str(log), "read"]) == 0
    assert log.read_text().splitlines() == [
        "ADI: Greaseweazle host tools 1.23",
        "ADI: Greaseweazle V4 Slim, firmware 1.6",
    ]


def test_gw_read_still_opens_the_device_the_way_report_versions_relies_on():
    # report_versions() wraps util.usb_open, so it sees the device only if gw read calls
    # it through the util module (not a copy imported by name).
    import inspect

    from greaseweazle.tools import read

    assert "util.usb_open(" in inspect.getsource(read.main)


def test_receipt_text(tmp_path):
    os.makedirs(tmp_path / "Other attempts" / "dd")
    write(tmp_path / "GAME.img", b"B" * 1024)
    write(tmp_path / "GAME unreadable sectors.txt", b"sector 2\n")
    write(tmp_path / "Other attempts" / "dd" / "GAME.img", b"A" * 1024)
    target = Target(
        kind="removable",
        id="disk9",
        name="Floppy disk",
        label="GAME",
        size=1474560,
        model="TEAC FD-05PUB",
    )
    info = {
        "target": target,
        "status": "partial",
        "problem": False,
        "method": "ADI's copier",
        "description": "raw sector image: 2,880 sectors of 512 bytes read from /dev/rdisk9",
        "bad_bytes": 1024,
        "started": datetime.datetime(2026, 12, 3, 14, 22, 5),
        "finished": datetime.datetime(2026, 12, 3, 14, 25, 41),
        "os": "macOS 27.0 (arm64)",
        "attempts": [
            ("ADI's copier", "partial", "2 unreadable sectors, filled with zeros", ""),
            ("dd", "partial", "4 read errors, filled with zeros", ""),
        ],
    }
    path = write_receipt(str(tmp_path), info)
    other = os.path.join("Other attempts", "dd", "GAME.img")
    expected = f"""{APP_NAME} {VERSION}

Disk:          Floppy disk, labelled “GAME”
Size:          1,474,560 bytes (1.5 MB)
Drive:         TEAC FD-05PUB (disk9)
Computer:      macOS 27.0 (arm64)
Started:       2026-12-03 14:22:05
Finished:      2026-12-03 14:25:41
Made with:     ADI's copier
Image type:    raw sector image: 2,880 sectors of 512 bytes read from /dev/rdisk9
Result:        INCOMPLETE. About 1.0 KB could not be read; those parts are filled with zeros.

Methods tried, in order:
  1. ADI's copier: partly worked (2 unreadable sectors, filled with zeros)
  2. dd: partly worked (4 read errors, filled with zeros)

“Other attempts” holds incomplete copies from methods that only partly
worked. They may have parts the main image is missing.

Files:
  GAME unreadable sectors.txt
      9 bytes  CRC32 727d2fca  MD5 05ee84edda559487f2c8ea325a052694
      SHA-1 ceb55755c7a71ecc044607c113b32ef87f4823c2
      SHA-256 c3cb7141df81cb4768a2dc93b98793a5109509700e7e819b07a9fed05e1363c6
  GAME.img
      1,024 bytes  CRC32 886f664f  MD5 e9f8000caffbce369d7fee9c07d43509
      SHA-1 992cab8f523e291ad24dc6e1e548564f902a4efc
      SHA-256 9b6ce55f379e9771551de6939556a7e6b949814ae27c2f5cfd5dbeb378ce7c2a
  {other}
      1,024 bytes  CRC32 b737fb1a  MD5 d47b127bc2de2d687ddc82dac354c415
      SHA-1 746c3f4d286c531e065e8af76e0ac0868831c6b4
      SHA-256 6ab72eeb9e77b07540897e0c8d6d23ec8eef0f8c3a47e1b3f4e93443d9536bed

ADI never writes to the disk. Images are read-only copies of every sector,
so deleted files and unused space are included.
"""
    with open(path, "rb") as f:
        assert f.read() == expected.replace("\n", "\r\n").encode()


def fails_once(real, error):
    """`real`, except that its first call raises `error`."""
    calls = []

    def wrapper(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise error
        return real(*args, **kwargs)

    return wrapper


def test_an_error_while_finishing_keeps_what_was_read_as_cancelled(worker_env, monkeypatch):
    work, ejected, _ = worker_env
    chain = [Writes("first", Outcome("partial", bad_bytes=512))]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    full = OSError(28, "No space left on device")
    monkeypatch.setattr(worker, "write_receipt", fails_once(worker.write_receipt, full))
    result = run_job(ZIP, FakeLink(), ARGS)
    assert result["stopped"] == "error" and result["name"].endswith(" CANCELLED")
    assert sorted(os.listdir(work)) == [result["name"]]  # the half-built folder was renamed
    assert sorted(os.listdir(work / result["name"])) == [RECEIPT_NAME, "first.img"]
    receipt = receipt_of(work, result)
    assert "Something went wrong before ADI finished" in receipt and "No space left" in receipt
    assert ejected == []


@pytest.mark.parametrize(
    ("target", "words"),
    [
        (ZIP, "Nothing: every part of the disk was read."),
        (FLOPPY, "Nothing: flux was captured on every track."),
    ],
)
def test_an_error_while_finishing_a_whole_image_doesnt_say_parts_are_missing(
    worker_env, monkeypatch, target, words
):
    # Only the receipt went wrong, so the image is whole. Its receipt used to say
    # "About some could not be read" (or, for flux, that tracks were missing).
    work, _, _ = worker_env
    monkeypatch.setattr(worker, "chain_for", lambda t: [Writes("first", Outcome("complete"))])
    full = OSError(28, "No space left on device")
    monkeypatch.setattr(worker, "write_receipt", fails_once(worker.write_receipt, full))
    result = run_job(target, FakeLink(), ARGS)
    assert result["stopped"] == "error" and result["status"] == "complete"
    receipt = flat(receipt_of(work, result))
    assert f"Missing: {words}" in receipt
    assert "could not be read" not in receipt and "tracks are missing" not in receipt


def test_when_no_receipt_can_be_written_a_short_one_says_so(worker_env, monkeypatch):
    work, _, _ = worker_env
    chain = [Writes("first", Outcome("partial", bad_bytes=512))]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)

    def broken(folder, info, on_progress=None):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(worker, "write_receipt", broken)
    result = run_job(ZIP, FakeLink(), ARGS)
    assert sorted(os.listdir(work / result["name"])) == [RECEIPT_NAME, "first.img"]
    receipt = receipt_of(work, result)
    assert "couldn't finish this receipt" in receipt and "Input/output error" in receipt


def test_an_error_after_reading_started_keeps_what_was_read(worker_env, monkeypatch):
    work, _, _ = worker_env

    class Broken(Scripted):
        def stopped(self, job, out):
            raise RuntimeError("a bug")

    chain = [Writes("first", Outcome("partial", bad_bytes=512)), Broken("second", Cancelled())]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(ZIP, FakeLink(), ARGS)
    assert result["stopped"] == "error" and "first.img" in os.listdir(work / result["name"])
    assert "RuntimeError: a bug" in receipt_of(work, result)


def test_if_no_folder_can_be_made_everything_read_is_left_where_it_is(worker_env, monkeypatch):
    work, _, _ = worker_env
    chain = [Writes("first", Outcome("partial", bad_bytes=512))]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)

    def broken(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(worker, "finalize", broken)
    result = run_job(ZIP, FakeLink(), ARGS)
    assert result == {"type": "error", "code": "kept", "detail": str(work)}
    assert (work / "_attempts" / "1 first" / "first.img").exists()


def test_an_error_before_anything_was_read_keeps_nothing(worker_env, monkeypatch):
    work, _, _ = worker_env

    class Broken(Scripted):
        def stopped(self, job, out):
            raise RuntimeError("a bug")

    monkeypatch.setattr(worker, "chain_for", lambda target: [Broken("only", Cancelled())])
    with pytest.raises(RuntimeError):
        run_job(ZIP, FakeLink(), ARGS)
    assert not work.exists()


class DataCopy(Writes):
    data_track_only = True  # like ADI's copier, hdiutil, ddrescue and dd on a CD


class FakeRedumper(Scripted):
    """Leaves a BIN/CUE whose .cue is `cue`."""

    def __init__(self, result, cue):
        super().__init__("redumper", result)
        self.cue = cue

    def run(self, job, out):
        with open(os.path.join(out, "GAME.cue"), "w", encoding="utf-8") as f:
            f.write(self.cue)
        with open(os.path.join(out, "GAME (Track 1).bin"), "wb") as f:
            f.write(b"raw")
        return super().run(job, out)


CD = Target(kind="optical", id="disk4", name="CD or DVD", label="GAME", size=1_000_000)


def flat(text):
    return " ".join(text.split())


def test_a_data_track_copy_isnt_tried_after_a_dump_with_every_track(worker_env, monkeypatch):
    work, _, _ = worker_env
    chain = [
        FakeRedumper(Outcome("partial", bad_bytes=4096), MIXED_MODE_CUE),
        DataCopy("copier", Outcome("complete")),
    ]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(CD, FakeLink(), ARGS)
    assert result["status"] == "partial" and result["name"].endswith(" INCOMPLETE")
    assert "GAME.cue" in os.listdir(work / result["name"]) and not chain[1].ran
    receipt = receipt_of(work, result)
    assert "Made with:     redumper" in receipt
    assert "  2. copier: skipped (it reads only the data track, so it couldn't do" in receipt


def test_a_data_track_copy_says_what_it_lacks_when_the_disc_has_more(worker_env, monkeypatch):
    work, _, _ = worker_env
    monkeypatch.setattr(disc, "read_layout", lambda target: Layout(12, 11, 1))
    chain = [Scripted("redumper", Outcome("failed")), DataCopy("copier", Outcome("complete"))]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(CD, FakeLink(), ARGS)
    assert result["status"] == "partial" and result["name"].endswith(" INCOMPLETE")
    receipt = flat(receipt_of(work, result))
    assert (
        "Result: INCOMPLETE. The disc also has 11 audio tracks, which this copy doesn't" in receipt
    )


@pytest.mark.parametrize("layout", [Layout(1, 0, 1), None])  # data only, or nothing says
def test_a_data_track_copy_is_complete_when_nothing_says_the_disc_has_more(
    worker_env, monkeypatch, layout
):
    work, _, _ = worker_env
    monkeypatch.setattr(disc, "read_layout", lambda target: layout)
    chain = [Scripted("redumper", Outcome("failed")), DataCopy("copier", Outcome("complete"))]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(CD, FakeLink(), ARGS)
    assert result["status"] == "complete" and "INCOMPLETE" not in result["name"]


def test_a_data_only_disc_still_gets_a_data_track_copy_after_a_partial_dump(
    worker_env, monkeypatch
):
    work, _, _ = worker_env
    chain = [
        FakeRedumper(Outcome("partial", bad_bytes=4096), DATA_ONLY_CUE),
        DataCopy("copier", Outcome("complete")),
    ]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(CD, FakeLink(), ARGS)
    assert result["status"] == "complete" and chain[1].ran
    assert os.listdir(work / result["name"] / "Other attempts") == ["redumper"]


def test_a_copy_with_every_track_outranks_a_cleaner_data_track_copy():
    full, data = Outcome("partial", bad_bytes=4096), Outcome("partial", bad_bytes=0)
    data.lacks_tracks = True
    assert best_of([data, full]) is full


def test_a_clean_data_track_copy_outranks_one_with_unreadable_parts(worker_env, monkeypatch):
    work, _, _ = worker_env
    monkeypatch.setattr(disc, "read_layout", lambda target: Layout(12, 11, 1))
    chain = [
        Scripted("redumper", Outcome("failed")),
        DataCopy("dirty", Outcome("partial", bad_bytes=100_000)),
        DataCopy("clean", Outcome("complete")),
    ]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(CD, FakeLink(), ARGS)
    receipt = flat(receipt_of(work, result))
    assert "Made with: clean" in receipt
    assert "Result: INCOMPLETE. The disc also has 11 audio tracks, which this copy" in receipt


def test_a_data_track_copy_with_unreadable_parts_says_both(worker_env, monkeypatch):
    work, _, _ = worker_env
    monkeypatch.setattr(disc, "read_layout", lambda target: Layout(12, 11, 1))
    chain = [
        Scripted("redumper", Outcome("failed")),
        DataCopy("dirty", Outcome("partial", bad_bytes=100_000)),
    ]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(CD, FakeLink(), ARGS)
    assert flat(receipt_of(work, result)).count(
        "Result: INCOMPLETE. The disc also has 11 audio tracks, which this copy doesn't have. "
        "About 100 KB of its data track couldn't be read either; those parts are filled with "
        "zeros."
    )


def stopped_at():
    """What ADI's copier keeps when it's stopped at 5% of a CD."""
    return Outcome(
        "partial",
        bad_bytes=600_000_000,
        missing="It was stopped at sector 15,000 of 300,000, so nothing from there on was read.",
    )


def test_a_stopped_data_track_copy_doesnt_outrank_an_earlier_one(worker_env, monkeypatch):
    work, _, _ = worker_env
    monkeypatch.setattr(disc, "read_layout", lambda target: Layout(12, 11, 1))
    chain = [
        Scripted("redumper", Outcome("failed")),
        DataCopy("first", Outcome("partial", bad_bytes=100_000)),
        DataCopy("stopped", Cancelled(), kept=stopped_at()),
    ]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(CD, FakeLink(), ARGS)
    assert result["name"].endswith(" CANCELLED")
    assert "Made with: first" in flat(receipt_of(work, result))


def test_a_stopped_data_track_copy_says_the_disc_has_more(worker_env, monkeypatch):
    work, _, _ = worker_env
    monkeypatch.setattr(disc, "read_layout", lambda target: Layout(12, 11, 1))
    chain = [
        Scripted("redumper", Outcome("failed")),
        DataCopy("stopped", Cancelled(), kept=stopped_at()),
    ]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(CD, FakeLink(), ARGS)
    assert (
        "Missing: The disc also has 11 audio tracks, which this copy doesn't have. It was "
        "stopped at sector 15,000 of 300,000" in flat(receipt_of(work, result))
    )


def test_a_data_track_copy_isnt_tried_after_a_clean_one(worker_env, monkeypatch):
    work, _, _ = worker_env
    monkeypatch.setattr(disc, "read_layout", lambda target: Layout(12, 11, 1))
    chain = [
        Scripted("redumper", Outcome("failed")),
        DataCopy("first", Outcome("complete")),
        DataCopy("second", Outcome("complete")),
    ]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    result = run_job(CD, FakeLink(), ARGS)
    assert not chain[2].ran
    receipt = flat(receipt_of(work, result))
    assert "Made with: first" in receipt and "3. second: skipped (it reads only the data" in receipt


def test_a_data_track_copy_is_still_tried_after_one_with_unreadable_parts(worker_env, monkeypatch):
    monkeypatch.setattr(disc, "read_layout", lambda target: Layout(12, 11, 1))
    chain = [
        Scripted("redumper", Outcome("failed")),
        DataCopy("first", Outcome("partial", bad_bytes=4096)),
        DataCopy("second", Outcome("complete")),
    ]
    monkeypatch.setattr(worker, "chain_for", lambda target: chain)
    run_job(CD, FakeLink(), ARGS)
    assert chain[2].ran


def test_the_window_is_told_before_finishing_up(worker_env, monkeypatch):
    monkeypatch.setattr(worker, "chain_for", lambda target: [Writes("only", Outcome("complete"))])
    link = FakeLink()
    run_job(ZIP, link, ARGS)
    said = [m.get("text", m["type"]) for m in link.sent]
    assert said.index("finishing") == said.index("Finishing up…") - 1
