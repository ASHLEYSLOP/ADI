"""run_tool with real (tiny Python) processes: stuck tools and stopping."""

import os
import sys
import threading
import time

import pytest

from adi import methods
from adi.common import Cancelled, Target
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


@pytest.mark.skipif(os.name == "nt", reason="Windows has no Ctrl-C for a windowless process")
def test_a_stuck_greaseweazle_keeps_the_tracks_it_read(tmp_path, monkeypatch):
    # Like gw: on Ctrl-C it writes the tracks read so far to the .scp and exits 1.
    fake_gw = """
import signal, sys, time
log, scp = sys.argv[2], sys.argv[-1]
def save(*args):
    open(scp, "wb").write(b"SCP partial")
    sys.exit(1)
signal.signal(signal.SIGINT, save)
open(log, "w").write("T0.0: Raw Flux (3 revs)\\n")
time.sleep(30)
"""
    monkeypatch.setattr(methods, "self_command", lambda *args: [*tool(fake_gw), *args])
    monkeypatch.setattr(GreaseweazleRead, "quiet_limit", 1)
    out = tmp_path / "out"
    out.mkdir()
    outcome = GreaseweazleRead("A").run(make_job(tmp_path), str(out))
    assert outcome.status == "partial" and "stopped responding" in outcome.note
    assert (out / "GAME.scp").read_bytes() == b"SCP partial"
