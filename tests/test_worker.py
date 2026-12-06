import hashlib
import os
import queue
import threading

import pytest

from adi import worker
from adi.common import Target, safe_name
from adi.methods import Method, Outcome
from adi.receipt import RECEIPT_NAME
from adi.worker import Job, finalize, orchestrate, time_left_words


class FakeLink:
    def __init__(self):
        self.cancel = threading.Event()
        self.answers: queue.Queue[dict] = queue.Queue()
        self.sent = []

    def send(self, msg):
        self.sent.append(msg)


class Fake(Method):
    def __init__(self, ident, status, bad=0, content=b"image"):
        self.id = self.title = ident
        self.status, self.bad, self.content = status, bad, content
        self.ran = False

    def run(self, job, out):
        self.ran = True
        if self.status != "failed":
            with open(os.path.join(out, job.base + ".img"), "wb") as f:
                f.write(self.content)
        return Outcome(
            self.status,
            bad_bytes=self.bad,
            note=f"{self.id} note",
            description=f"made by {self.id}",
        )


def job_for(tmp_path):
    target = Target(kind="removable", id="disk9", name="Floppy disk", label="GAME", size=1474560)
    return Job(target, FakeLink(), str(tmp_path), "GAME")


def test_falls_back_until_one_works(tmp_path):
    job = job_for(tmp_path)
    methods = [
        Fake("a", "failed"),
        Fake("b", "failed"),
        Fake("c", "complete"),
        Fake("d", "complete"),
    ]
    best, attempts = orchestrate(job, methods)
    assert best.method.id == "c"
    assert [a.status for a in attempts] == ["failed", "failed", "complete"]
    assert not methods[3].ran


def test_keeps_best_partial_and_extras(tmp_path):
    job = job_for(tmp_path)
    methods = [
        Fake("a", "partial", bad=4096, content=b"A"),
        Fake("b", "partial", bad=512, content=b"B"),
        Fake("c", "failed"),
    ]
    best, attempts = orchestrate(job, methods)
    assert best.method.id == "b"
    import datetime

    status, final, name = finalize(job, best, attempts, datetime.datetime(2026, 12, 3, 14, 22))
    assert status == "partial" and name == "GAME 2026-12-03 14-22 INCOMPLETE"
    assert open(os.path.join(final, "GAME.img"), "rb").read() == b"B"
    assert open(os.path.join(final, "Other attempts", "a", "GAME.img"), "rb").read() == b"A"
    receipt = open(os.path.join(final, RECEIPT_NAME), encoding="utf-8").read()
    assert "INCOMPLETE" in receipt and hashlib.md5(b"B").hexdigest() in receipt
    assert "1. a: partly worked" in receipt and "3. c: failed (c note)" in receipt


def test_complete_after_partial_keeps_partial_as_extra(tmp_path):
    job = job_for(tmp_path)
    methods = [
        Fake("redumper", "partial", bad=2352, content=b"R"),
        Fake("rescue", "complete", content=b"C"),
    ]
    best, attempts = orchestrate(job, methods)
    import datetime

    status, final, name = finalize(job, best, attempts, datetime.datetime(2026, 12, 3, 14, 22))
    assert status == "complete" and name == "GAME 2026-12-03 14-22"
    assert os.path.exists(os.path.join(final, "Other attempts", "redumper", "GAME.img"))
    receipt = open(os.path.join(final, RECEIPT_NAME), encoding="utf-8").read()
    assert "COMPLETE" in receipt and hashlib.sha1(b"C").hexdigest() in receipt


def test_all_failed_makes_problem_report(tmp_path):
    job = job_for(tmp_path)
    with open(job.log_path("tool"), "w") as f:
        f.write("error: no disc")
    best, attempts = orchestrate(job, [Fake("a", "failed"), Fake("b", "failed")])
    assert best is None
    import datetime

    status, final, name = finalize(job, best, attempts, datetime.datetime(2026, 12, 3, 14, 22))
    assert status == "failed" and name.startswith("Problem report")
    assert os.listdir(os.path.join(final, "Logs"))
    assert "PROBLEM REPORT" in open(os.path.join(final, RECEIPT_NAME), encoding="utf-8").read()


def test_a_crashing_method_counts_as_failed(tmp_path):
    class Boom(Method):
        id = title = "boom"

        def run(self, job, out):
            raise ValueError("kaboom")

    best, attempts = orchestrate(job_for(tmp_path), [Boom(), Fake("ok", "complete")])
    assert best.method.id == "ok" and "kaboom" in attempts[0].note


def test_safe_names():
    assert safe_name('WIN95: "DISK" 1/2', "Disk") == "WIN95 DISK 1 2"
    assert safe_name("   ", "Floppy") == "Floppy"
    assert safe_name("CON", "Disk") == "Disk"
    assert safe_name("x" * 80, "Disk") == "x" * 40


def test_target_round_trip():
    t = Target(kind="optical", id="E:", name="CD or DVD", label="MYST", extra={"devnum": 0})
    assert Target.decode(t.encode()) == t


@pytest.mark.parametrize(
    ("seconds", "words"),
    [
        (20, "less than a minute left"),
        (65, "about 1 minute left"),
        (8 * 60 + 20, "about 8 minutes left"),
        (23 * 60, "about 25 minutes left"),
        (58 * 60, "about 1 hour left"),
        (84 * 60, "about 1 hour 20 minutes left"),
        (127 * 60, "about 2 hours 10 minutes left"),
    ],
)
def test_time_left_in_words(seconds, words):
    assert time_left_words(seconds) == words


def said(job, monkeypatch, *reports):
    """What the window would show for each (seconds, fraction, stubborn) report."""
    texts = []
    for seconds, fraction, stubborn in reports:
        monkeypatch.setattr(worker.time, "monotonic", lambda s=seconds: 1000.0 + s)
        job.progress(fraction, stubborn=stubborn)
        texts.append(job.link.sent[-1]["text"])
    return texts


def test_it_says_how_long_a_read_has_left_once_it_can_tell(tmp_path, monkeypatch):
    job = job_for(tmp_path)
    assert said(job, monkeypatch, (0, 0.10, False), (10, 0.12, False), (60, 0.20, False)) == [
        "Reading your disk… 10%",
        "Reading your disk… 12%",  # too soon to tell
        "Reading your disk… 20%, about 8 minutes left",  # 10% a minute, 80% to go
    ]


def test_no_guess_while_parts_are_hard_to_read(tmp_path, monkeypatch):
    job = job_for(tmp_path)
    assert said(job, monkeypatch, (0, 0.10, False), (60, 0.20, True))[-1] == (
        "Reading your disk… 20%\nSome parts are hard to read, so this may take a while."
    )


def test_the_guess_starts_over_for_another_attempt_or_pass(tmp_path, monkeypatch):
    job = job_for(tmp_path)
    said(job, monkeypatch, (0, 0.10, False), (60, 0.20, False))
    job.attempt = 1
    assert said(job, monkeypatch, (70, 0.50, False), (90, 0.60, False))[-1] == (
        "Trying another way to read your disk… 60%"
    )
    assert said(job, monkeypatch, (130, 0.70, False), (140, 0.05, False))[-1] == (
        "Trying another way to read your disk… 5%"
    )
