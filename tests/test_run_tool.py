"""run_tool with real (tiny Python) processes: stuck tools and stopping."""

import os
import subprocess
import sys
import threading
import time

import pytest

from adi import methods
from adi.common import Cancelled, Target, TimeLimit
from adi.methods import GreaseweazleRead, run_tool
from adi.worker import Job
from tests.test_worker import FakeLink


def make_job(tmp_path):
    target = Target(kind="removable", id="disk9", name="Floppy disk")
    return Job(target, FakeLink(), str(tmp_path / "work"), "GAME")


def tool(script):
    return [sys.executable, "-c", script]


def test_a_tool_that_goes_quiet_is_stopped_and_the_log_says_so(tmp_path):
    job = make_job(tmp_path)
    log = str(tmp_path / "log.txt")
    began = time.monotonic()
    rc = run_tool(
        job, tool("import time; print('T0.0', flush=True); time.sleep(30)"), log, quiet_limit=1
    )
    assert time.monotonic() - began < 10 and rc != 0
    with open(log, encoding="utf-8") as f:
        text = f.read()
    assert text.startswith("T0.0") and "ADI error: stopped responding" in text


def test_a_tool_is_stopped_at_the_time_limit_and_its_last_words_kept(tmp_path):
    # redumper says what it couldn't read when it's stopped, which the receipt needs.
    job, log = make_job(tmp_path), tmp_path / "log.txt"
    job.retries.limit = 0.5
    job.retries.start()
    script = """
import signal, time
signal.signal(signal.SIGINT, signal.default_int_handler)  # off if the tests run in the background
print("reading", flush=True)
try:
    time.sleep(30)
finally:
    print("last words", flush=True)
"""
    began = time.monotonic()
    with pytest.raises(TimeLimit):
        run_tool(job, tool(script), str(log))
    assert time.monotonic() - began < 10 and job.retries.reached
    assert log.read_text().startswith("reading")
    if os.name != "nt":  # Windows has no Ctrl-C for a windowless process
        assert "last words" in log.read_text()


def test_a_tool_that_doesnt_read_the_disk_isnt_limited(tmp_path):
    job = make_job(tmp_path)
    job.retries.limit = 0
    job.retries.start()
    script = "import time; time.sleep(0.5)"
    assert run_tool(job, tool(script), str(tmp_path / "log.txt"), limited=False) == 0


def test_a_tool_that_keeps_talking_isnt_stopped(tmp_path):
    job = make_job(tmp_path)
    script = "import time\nfor i in range(4):\n    print(i, flush=True)\n    time.sleep(0.6)"
    assert run_tool(job, tool(script), str(tmp_path / "log.txt"), quiet_limit=1) == 0


@pytest.mark.skipif(os.name == "nt", reason="Windows has no Ctrl-C for a windowless process")
def test_stopping_a_tool_lets_it_tidy_up_first(tmp_path):
    # Greaseweazle turns the motor off and saves what it read when it gets Ctrl-C.
    job = make_job(tmp_path)
    tidied = tmp_path / "tidied"
    script = f"""
import signal, sys, time
def tidy(*args):
    open({str(tidied)!r}, "w").close()
    sys.exit(1)
signal.signal(signal.SIGINT, tidy)
print("reading", flush=True)
time.sleep(30)
"""
    threading.Timer(1, job.link.cancel.set).start()
    with pytest.raises(Cancelled):
        run_tool(job, tool(script), str(tmp_path / "log.txt"))
    assert tidied.exists()


# ADI's real --gw role, running a stand-in for gw's read: like gw, on Ctrl-C it writes
# the tracks read so far to the .scp and exits 1. Run as: python -c FAKE_GW --gw LOG ... SCP
# While "reading" it runs `wait`: Python that takes an interrupt at once, or a call that
# blocks the way gw's serial read with no timeout does.
FAKE_GW = """
import os, sys, time
sys.path.insert(0, {root!r})
import greaseweazle.cli
from adi import main

def read():
    scp = sys.argv[-1]
    print("T0.0: Raw Flux (3 revs)", flush=True)
    try:
        {wait}
    except KeyboardInterrupt:
        open(scp, "wb").write(b"SCP partial")
        return 1
    open(scp, "wb").write(b"SCP whole")
    return 0

greaseweazle.cli.main = read
sys.exit(main.run_greaseweazle(sys.argv[2:]))
"""
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def fake_gw(seconds):
    """A gw that reads for `seconds`, in Python, so it can be stopped at any time."""
    return tool(FAKE_GW.format(root=ROOT, wait=f"[time.sleep(0.1) for _ in range({seconds * 10})]"))


def blocked_gw():
    """A gw stuck waiting on its device, inside a call that never returns."""
    return tool(FAKE_GW.format(root=ROOT, wait="os.read(os.pipe()[0], 1)"))


@pytest.mark.parametrize(
    "windows",
    [
        True,
        pytest.param(
            False,
            marks=pytest.mark.skipif(os.name == "nt", reason="Windows has no Ctrl-C to send"),
        ),
    ],
)
def test_a_greaseweazle_gone_quiet_keeps_the_tracks_it_read(tmp_path, monkeypatch, windows):
    # Quiet, but still running Python, so it takes the stop at once. For one blocked in
    # its serial read, see the next test.
    monkeypatch.setattr(methods, "IS_WIN", windows)  # Windows stops it by writing to it
    monkeypatch.setattr(methods, "self_command", lambda *args: [*fake_gw(30), *args])
    monkeypatch.setattr(GreaseweazleRead, "quiet_limit", 1)
    out = tmp_path / "out"
    out.mkdir()
    began = time.monotonic()
    outcome = GreaseweazleRead("A").run(make_job(tmp_path), str(out))
    assert outcome.status == "partial" and "stopped responding" in outcome.note
    assert (out / "GAME.scp").read_bytes() == b"SCP partial"
    assert time.monotonic() - began < 10


@pytest.mark.parametrize(
    "windows",
    [
        True,
        pytest.param(
            False,
            marks=pytest.mark.skipif(os.name == "nt", reason="Windows has no Ctrl-C to send"),
        ),
    ],
)
def test_a_greaseweazle_blocked_in_its_serial_read(tmp_path, monkeypatch, windows):
    # A real Ctrl-C (Mac, Linux) interrupts the blocked call, so the tracks are kept.
    # Windows' stop through stdin only lands when gw's Python runs again, so gw is
    # ended outright 5 s later and its tracks are lost: a known limit (methods.stop).
    monkeypatch.setattr(methods, "IS_WIN", windows)
    monkeypatch.setattr(methods, "self_command", lambda *args: [*blocked_gw(), *args])
    monkeypatch.setattr(GreaseweazleRead, "quiet_limit", 1)
    out = tmp_path / "out"
    out.mkdir()
    outcome = GreaseweazleRead("A").run(make_job(tmp_path), str(out))
    assert outcome.status == ("failed" if windows else "partial")


def run_fake_gw(tmp_path, seconds, stdin, listening):
    scp = tmp_path / "GAME.scp"
    log = tmp_path / "log.txt"
    env = {**os.environ, methods.STOP_ON_INPUT: "1"} if listening else None
    proc = subprocess.Popen(
        [*fake_gw(seconds), "--gw", str(log), "read", str(scp)], stdin=stdin, env=env
    )
    return proc, scp, log


def test_greaseweazle_stops_and_keeps_what_it_read_if_the_worker_goes_away(tmp_path):
    proc, scp, log = run_fake_gw(tmp_path, 30, subprocess.PIPE, listening=True)
    deadline = time.monotonic() + 20
    while "T0.0" not in (log.read_text() if log.exists() else "") and time.monotonic() < deadline:
        time.sleep(0.1)
    assert proc.stdin
    proc.stdin.close()  # what the worker ending does to the pipe
    assert proc.wait(10) == 1
    assert scp.read_bytes() == b"SCP partial"


def test_greaseweazle_listens_only_when_the_worker_asks(tmp_path):
    # The self-test runs the --gw role with no input at all, and it must run to the end.
    proc, scp, _ = run_fake_gw(tmp_path, 1, subprocess.DEVNULL, listening=False)
    assert proc.wait(20) == 0
    assert scp.read_bytes() == b"SCP whole"
