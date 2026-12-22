"""The window's handling of a worker's result, without opening a window."""

import errno
import os
import queue
import shutil
import threading
import time
import tkinter as tk
from types import SimpleNamespace
from typing import cast

import pytest

from adi import devices, gui
from adi.common import Target


@pytest.fixture
def homes(tmp_path, monkeypatch):
    """Points the work folders and Downloads into tmp_path; returns (temp, downloads)."""
    temp, downloads = tmp_path / "tmp", tmp_path / "Downloads"
    temp.mkdir()
    monkeypatch.setattr(gui, "work_parent", lambda requested="": str(temp))
    monkeypatch.setattr(gui, "downloads_dir", lambda: str(downloads))
    return temp, downloads


def result_folder(parent, name="GAME 2026-12-03 14-22", work="ADI-abc123"):
    folder = parent / work / name
    folder.mkdir(parents=True)
    (folder / "GAME.img").write_bytes(b"img")
    return str(folder)


class Ticked:
    """A checkbox's value, without Tk."""

    ticked = False

    def get(self):
        return self.ticked

    def set(self, value):
        self.ticked = value


class Window(gui.App):
    """The window's logic without a window: it records what it would say and show."""

    def __init__(self):  # no Tk
        self.q = queue.Queue()
        self.said: list[str] = []
        self.shown: list[str] = []
        self.sent: list[dict] = []  # to the worker
        self.busy, self.pending, self.looking = False, [], False
        self.job_gen, self.job_done = 1, False
        self.placing = self.closing = self.quit = False
        self.stopping = self.stop_shown = False
        self.question, self.asked = None, None  # the open question, and its words
        self.forty, self.forty_shown = cast(tk.BooleanVar, Ticked()), False
        self.heard = time.monotonic()
        self.channel = cast(gui.Channel, SimpleNamespace(send=self.sent.append))
        self.launch = None
        self.root = cast(tk.Tk, SimpleNamespace(after=lambda ms, *call: None))

    def say(self, text):
        self.said.append(text)

    def show_link(self, path):
        self.shown.append(path)

    def progress(self, fraction):
        pass

    def set_busy(self, busy, text=None):
        self.busy = busy
        if text:
            self.say(text)

    def hide_link(self):
        pass

    def show_forty(self, shown):
        self.forty_shown = shown

    def show_stop(self):
        self.stop_shown = True

    def hide_stop(self):
        self.stop_shown = False

    def show_question(self, head, body):
        self.asked = (head, body)

    def hide_question(self):
        self.asked = None

    def _quit(self):
        self.quit = True

    def settle(self):
        """Handles messages until a result being moved is in place."""
        while self.placing:
            self.handle(self.q.get(timeout=5))


def finish(msg):
    """Runs the window's finish() on a result; returns what it said and linked."""
    window = Window()
    window.finish({"status": "complete", **msg})
    window.settle()
    return window.said, window.shown


def test_a_finished_folder_goes_to_downloads(homes):
    temp, downloads = homes
    path = result_folder(temp)
    said, shown = finish({"path": path, "name": os.path.basename(path)})
    assert shown == [str(downloads / "GAME 2026-12-03 14-22")]
    assert said[-1].startswith("Done!")
    assert (downloads / "GAME 2026-12-03 14-22" / "GAME.img").exists()
    assert os.listdir(temp) == []  # the emptied work folder is gone too


@pytest.mark.parametrize(
    "case",
    [
        "name leads out of Downloads",
        "absolute name",
        "name isn't the folder's",
        "not in an ADI work folder",
        "work folder elsewhere",
        "made by another account",
    ],
)
def test_a_result_our_worker_couldnt_have_made_is_left_alone(homes, tmp_path, monkeypatch, case):
    temp, downloads = homes
    path = result_folder(temp)
    name = os.path.basename(path)
    if case == "name leads out of Downloads":
        name = "../outside"
        path = result_folder(temp, name="outside", work="ADI-def456")
        path = os.path.join(os.path.dirname(path), "..", "ADI-def456", "outside")
    elif case == "absolute name":
        name = str(tmp_path / "anywhere")
    elif case == "name isn't the folder's":
        name = "something else"
    elif case == "not in an ADI work folder":
        path = result_folder(temp, work="other")
    elif case == "work folder elsewhere":
        path = result_folder(tmp_path / "elsewhere")
    elif case == "made by another account":
        if os.name == "nt":
            pytest.skip("Windows has no uid to compare")
        monkeypatch.setattr(gui.os, "getuid", lambda: os.lstat(temp).st_uid + 1)
    said, shown = finish({"path": path, "name": name})
    assert said == [gui.TEXT["crash"]] and shown == []
    assert not downloads.exists() and not (tmp_path / "outside").exists()
    assert not (tmp_path / "anywhere").exists()


def test_place_refuses_a_name_that_leads_out_of_downloads(homes, tmp_path):
    temp, downloads = homes
    src = result_folder(temp)
    for name in ("../outside", str(tmp_path / "anywhere"), "..", ""):
        with pytest.raises(ValueError):
            gui.place(src, name)
    assert os.path.isdir(src) and not (tmp_path / "outside").exists()


def test_a_worker_crash_is_logged_with_its_traceback(caplog):
    window = Window()
    detail = 'Traceback (most recent call last):\n  File "worker.py"\nValueError: kaboom\n'
    window.handle({"type": "error", "code": "crash", "detail": detail, "gen": 1})
    assert window.said == [gui.TEXT["crash"]]
    assert "ValueError: kaboom" in caplog.text


@pytest.mark.parametrize(
    ("hint", "words"),
    [
        ("firmware", "needs its firmware updated"),
        ("space", "ran out of free space"),
        ("permission", "isn't the disk's fault"),
        (None, "try cleaning it gently"),
    ],
)
def test_a_failure_message_names_the_cause(homes, hint, words):
    temp, _ = homes
    path = result_folder(temp, name="Problem report 2026-12-03 14-22")
    said, _ = finish(
        {"status": "failed", "hint": hint, "path": path, "name": os.path.basename(path)}
    )
    assert words in said[-1] and "problem report" in said[-1]


def test_a_failed_disk_scan_is_logged(caplog, monkeypatch):
    def scan(allow_virtual):
        raise OSError("diskutil went away")

    monkeypatch.setattr(gui.devices, "scan", scan)
    window = Window()
    window.on_click()
    window.handle(window.q.get(timeout=3))
    assert "diskutil went away" in caplog.text
    assert window.said[-1] == gui.TEXT["crash"]  # not "I can't find a disk"


def test_moving_the_result_doesnt_freeze_the_window(homes, monkeypatch):
    temp, _ = homes
    path = result_folder(temp)
    release = threading.Event()
    real_place = gui.place

    def slow_place(src, name):  # a big copy to another drive
        release.wait(3)
        return real_place(src, name)

    monkeypatch.setattr(gui, "place", slow_place)
    window = Window()
    began = time.monotonic()
    window.finish({"status": "complete", "path": path, "name": os.path.basename(path)})
    assert time.monotonic() - began < 1  # finish() came back while the copy went on
    release.set()
    window.settle()
    assert window.said[-1].startswith("Done!")


def other_drive(monkeypatch, src):
    """Makes renaming `src` fail the way it does when Downloads is on another drive."""
    real_rename = os.rename

    def rename(a, b):
        if a == src:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_rename(a, b)

    monkeypatch.setattr(os, "rename", rename)


def test_a_copy_to_another_drive_that_fails_leaves_nothing_behind(homes, monkeypatch):
    temp, downloads = homes
    path = result_folder(temp)
    (temp / "ADI-abc123" / os.path.basename(path) / "About this image.txt").write_text("r")
    other_drive(monkeypatch, path)
    copied: list[str] = []
    real_copytree = shutil.copytree

    def copy(a, b, **kw):  # the drive fills up after the first file
        if copied:
            raise OSError(errno.ENOSPC, "No space left on device")
        copied.append(a)
        return shutil.copy2(a, b, **kw)

    # Through copytree's copy_function, as Windows' copy2 doesn't call copyfile.
    monkeypatch.setattr(shutil, "copytree", lambda a, b: real_copytree(a, b, copy_function=copy))
    said, shown = finish({"path": path, "name": os.path.basename(path)})
    assert os.listdir(downloads) == []  # no half-copied folder that looks finished
    assert sorted(os.listdir(path)) == ["About this image.txt", "GAME.img"]  # still whole
    assert shown == [] and "some files couldn't be copied" in said[-1] and path in said[-1]


def test_no_room_on_the_other_drive_copies_nothing(homes, monkeypatch):
    temp, downloads = homes
    path = result_folder(temp)
    other_drive(monkeypatch, path)
    monkeypatch.setattr(gui.shutil, "disk_usage", lambda p: SimpleNamespace(free=0))
    said, shown = finish({"path": path, "name": os.path.basename(path)})
    assert os.listdir(downloads) == [] and os.listdir(path) == ["GAME.img"]
    assert "there isn't enough free space there" in said[-1]


def test_a_copy_to_another_drive_is_flushed_before_the_original_goes(homes, monkeypatch):
    temp, downloads = homes
    path = result_folder(temp)
    other_drive(monkeypatch, path)
    synced: list[int] = []

    def fsync(fd):
        assert os.path.exists(path)  # the original is still there
        synced.append(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    said, _ = finish({"path": path, "name": os.path.basename(path)})
    assert said[-1].startswith("Done!") and len(synced) == 1 and not os.path.exists(path)


def test_a_disk_nothing_can_read_gets_its_own_message():
    window = Window()
    window.handle({"type": "error", "code": "no_method", "detail": "removable", "gen": 1})
    assert window.said == ["I don't have a way to read this kind of disk on this computer."]


def test_a_disk_that_changed_after_you_picked_it_gets_its_own_message():
    window = Window()
    window.handle({"type": "error", "code": "changed", "detail": "disk9", "gen": 1})
    assert window.said[-1] == gui.TEXT["changed"]


@pytest.mark.parametrize(
    "stopped, start",
    [("cancelled", "Stopped. I saved what I'd read so far"), ("gone", "The disk was taken out")],
)
def test_a_stopped_result_says_what_was_kept_and_where(homes, stopped, start):
    temp, downloads = homes
    path = result_folder(temp, "GAME 2026-12-03 14-22 CANCELLED")
    said, shown = finish(
        {"path": path, "name": os.path.basename(path), "status": "partial", "stopped": stopped}
    )
    assert said[-1].startswith(start) and "“GAME 2026-12-03 14-22 CANCELLED”" in said[-1]
    assert "receipt says what's missing" in said[-1] and shown


def test_an_error_after_reading_says_what_was_kept(homes):
    temp, _ = homes
    path = result_folder(temp, "GAME 2026-12-03 14-22 CANCELLED")
    said, _ = finish(
        {"path": path, "name": os.path.basename(path), "status": "partial", "stopped": "error"}
    )
    assert said[-1].startswith("Something went wrong before I finished, but I saved")


def test_when_nothing_could_be_moved_the_window_says_where_it_all_is():
    window = Window()
    window.handle({"type": "error", "code": "kept", "detail": "/private/tmp/ADI-x1", "gen": 1})
    assert "Everything I'd read is in /private/tmp/ADI-x1." in window.said[-1]


def reading(monkeypatch, close=True):
    """A window partway through reading a disk, whose person then closes it."""
    window = Window()
    window.busy, window.launch = True, object()
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: close)
    window.on_close()
    return window


def test_closing_while_reading_stops_and_keeps_what_was_read(homes, monkeypatch):
    temp, downloads = homes
    window = reading(monkeypatch)
    assert window.sent == [{"type": "cancel"}] and not window.quit
    assert window.said[-1] == "Stopping… I'll close once what I've read is saved."
    path = result_folder(temp, "GAME 2026-12-03 14-22 CANCELLED")
    done = {"type": "done", "gen": 1, "status": "partial", "stopped": "cancelled"}
    window.handle({**done, "path": path, "name": os.path.basename(path)})
    window.settle()
    assert os.listdir(downloads) == ["GAME 2026-12-03 14-22 CANCELLED"] and window.quit


def test_closing_while_reading_closes_once_stopped_when_nothing_was_read(monkeypatch):
    window = reading(monkeypatch)
    window.handle({"type": "cancelled", "gen": 1})
    assert window.quit


def test_changing_your_mind_about_closing_carries_on(monkeypatch):
    window = reading(monkeypatch, close=False)
    assert window.sent == [] and not window.closing and not window.quit


def test_closing_gives_up_on_a_worker_that_has_gone_quiet(monkeypatch):
    window = reading(monkeypatch)
    window.heard -= gui.QUIET_WHILE_STOPPING - 1
    window.close_if_stuck()
    assert not window.quit  # still within the time it may take
    window.heard -= 2
    window.close_if_stuck()
    assert window.quit


def connected():
    """A window whose worker has just connected and started reading."""
    window = Window()
    window.busy, window.launch = True, object()
    window.handle({"type": "connected", "gen": 1})
    return window


def test_stop_shows_once_the_worker_is_reading_and_goes_when_its_done():
    window = connected()
    assert window.stop_shown
    window.handle({"type": "cancelled", "gen": 1})
    assert not window.stop_shown


def test_stop_goes_once_the_worker_is_finishing_up():
    # Working out checksums can't be stopped, so the button would do nothing.
    window = connected()
    window.handle({"type": "finishing", "gen": 1})
    assert not window.stop_shown


def test_stop_keeps_what_was_read_without_asking(homes, monkeypatch):
    temp, downloads = homes
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: pytest.fail("asked"))
    window = connected()
    window.on_stop()
    window.on_stop()  # a second click changes nothing
    assert window.sent == [{"type": "cancel"}] and not window.stop_shown
    assert window.said[-1] == "Stopping… I'll save what I've read so far."
    window.handle({"type": "status", "gen": 1, "text": "Reading your disk… 45%"})
    assert window.said[-1] == "Stopping… I'll save what I've read so far."
    path = result_folder(temp, "GAME 2026-12-03 14-22 CANCELLED")
    done = {"type": "done", "gen": 1, "status": "partial", "stopped": "cancelled"}
    window.handle({**done, "path": path, "name": os.path.basename(path)})
    window.settle()
    assert window.said[-1].startswith("Stopped. I saved what I'd read so far in")
    assert os.listdir(downloads) == ["GAME 2026-12-03 14-22 CANCELLED"] and not window.quit


def test_stop_before_anything_was_read_says_so():
    window = connected()
    window.on_stop()
    window.handle({"type": "cancelled", "gen": 1})
    assert window.said[-1] == "Stopped. Click Make Image to start again."
    assert not window.busy


def test_closing_after_stop_doesnt_ask_again(monkeypatch):
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: pytest.fail("asked"))
    window = connected()
    window.on_stop()
    window.on_close()
    assert window.sent == [{"type": "cancel"}] and window.closing and not window.quit
    assert window.said[-1] == "Stopping… I'll close once what I've read is saved."
    window.handle({"type": "cancelled", "gen": 1})
    assert window.quit


GW = Target(kind="flux", id="/dev/ttyACM0", name="Floppy (Greaseweazle)", model="Greaseweazle")
ZIP = Target(kind="removable", id="disk9", name="Zip disk", label="GAME", size=100_000)


def test_the_40_track_box_shows_only_while_a_greaseweazle_is_plugged_in(monkeypatch):
    window = Window()
    window.handle({"type": "greaseweazles", "found": True})  # looked at launch
    assert window.forty_shown
    started: list[Target] = []
    monkeypatch.setattr(window, "start", started.append)
    window.on_scan(devices.Scan(targets=[ZIP]))  # Make Image, with it unplugged
    assert not window.forty_shown and started == [ZIP]
    window.on_scan(devices.Scan(targets=[GW]))
    assert window.forty_shown


def test_the_40_track_box_appears_when_a_greaseweazle_is_plugged_in_later(monkeypatch):
    # So it can be ticked before the Make Image click that would start the read.
    window, plugged, again = Window(), list[str](), []
    window.root = cast(tk.Tk, SimpleNamespace(after=lambda ms, call: again.append(call)))
    monkeypatch.setattr(devices, "find_greaseweazles", lambda: plugged)
    window.look_again_for_greaseweazles()  # at launch
    window.handle(window.q.get(timeout=5))
    assert not window.forty_shown
    plugged.append("/dev/ttyACM0")
    again.pop()()  # a couple of seconds later
    window.handle(window.q.get(timeout=5))
    assert window.forty_shown and again == [window.look_again_for_greaseweazles]


def test_the_40_track_box_cant_be_changed_during_a_job():
    window, states = Window(), []
    window.button = cast(gui.BigButton, SimpleNamespace(set=lambda text, enabled: None))
    window.forty_box = cast(
        tk.Checkbutton, SimpleNamespace(configure=lambda state: states.append(state))
    )
    gui.App.set_busy(window, True)
    gui.App.set_busy(window, False)
    assert states == ["disabled", "normal"]


def test_the_40_track_box_isnt_looked_for_during_a_job(monkeypatch):
    window = Window()
    window.busy, window.forty_shown = True, True
    monkeypatch.setattr(devices, "find_greaseweazles", lambda: [])
    window.look_again_for_greaseweazles()
    assert window.q.empty() and not window.looking
    window.handle({"type": "greaseweazles", "found": False})  # a look from before
    assert window.forty_shown


@pytest.mark.parametrize(
    ("ticked", "target", "forty"), [(True, GW, True), (False, GW, False), (True, ZIP, False)]
)
def test_the_40_track_box_goes_to_the_worker_for_a_greaseweazle(monkeypatch, ticked, target, forty):
    window = Window()
    window.forty.set(ticked)
    window.channel = cast(gui.Channel, SimpleNamespace(expect=lambda token: 1, port=1234))
    launched = []

    def launch(args, need_admin):
        launched.append(args)
        return SimpleNamespace(wait=lambda: 0, stderr="", auth_cancelled=lambda code: False)

    monkeypatch.setattr(gui.elevate, "will_ask", lambda need_admin: False)
    monkeypatch.setattr(gui.elevate, "launch_worker", launch)
    window.start(target)
    sent = Target.decode(launched[0][launched[0].index("--target") + 1])
    assert sent.extra.get("forty_track", False) is forty


# ---------------------------------------------------------------- an app using the disk

BUSY = {
    "type": "busy",
    "gen": 1,
    "id": 1,
    "app": "Terminal",
    "why": "a window's current folder is on it",
}


def test_the_question_names_the_app_using_the_disk(monkeypatch):
    monkeypatch.setattr(gui, "IS_WIN", False)
    w = Window()
    w.stop_shown = True
    w.handle(BUSY)
    assert w.asked == (
        "Terminal is using this disk (a window's current folder is on it).",
        "I only read the disk, so taking over won't change it. Anything Terminal was "
        "saving to the disk could be lost.",
    )
    assert w.said[-1] == w.asked[0] and not w.stop_shown  # Cancel is in the question


def test_on_windows_the_question_says_the_copy_is_whats_at_stake(monkeypatch):
    # ADI never forces a disk there, so what the app is saving isn't lost.
    monkeypatch.setattr(gui, "IS_WIN", True)
    w = Window()
    w.handle(BUSY)
    assert w.asked == (
        "Terminal is using this disk (a window's current folder is on it).",
        "It's best to close Terminal first. I can read the disk anyway, but the copy "
        "could be damaged if Terminal changes something.",
    )


@pytest.mark.parametrize("choice", ["anyway", "retry"])
def test_an_answer_goes_to_the_worker(choice):
    w = Window()
    w.handle(BUSY)
    w.answer_busy(choice)
    assert w.sent == [{"type": "answer", "id": 1, "choice": choice}]
    assert w.asked is None and w.stop_shown and w.said[-1] == "Getting the disk ready…"


def test_cancel_stops_the_job():
    w = Window()
    w.handle(BUSY)
    w.answer_busy("cancel")
    # A real stop too: the worker may have the disk by the time it reads the answer.
    assert w.sent == [{"type": "answer", "id": 1, "choice": "cancel"}, {"type": "cancel"}]
    assert w.stopping and w.said[-1] == "Stopping…" and not w.stop_shown


def test_the_question_goes_away_when_the_app_lets_go():
    w = Window()
    w.handle(BUSY)
    w.handle({"type": "busy_over", "gen": 1, "id": 2})  # not this question
    assert w.asked
    w.handle({"type": "busy_over", "gen": 1, "id": 1})
    assert w.asked is None and w.said[-1] == "Getting the disk ready…"
    w.answer_busy("anyway")  # clicked just too late
    assert w.sent == []


def test_stop_takes_the_question_away():
    w = Window()
    w.busy = True
    w.handle(BUSY)
    w.on_stop()
    assert w.asked is None and w.sent == [{"type": "cancel"}]
    w.handle(BUSY)  # asked again just before the worker heard
    assert w.asked is None
