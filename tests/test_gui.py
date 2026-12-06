"""The window's handling of a worker's result, without opening a window."""

import os
import queue
from types import SimpleNamespace

import pytest

from adi import gui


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


def finish(msg):
    """Runs App.finish on a stand-in for the window; returns what it said and linked."""
    said: list[str] = []
    shown: list[str] = []
    window = SimpleNamespace(idle=said.append, show_link=shown.append)
    gui.App.finish(window, {"status": "complete", **msg})  # type: ignore[arg-type]  # a stand-in
    return said, shown


def test_a_finished_folder_goes_to_downloads(homes):
    temp, downloads = homes
    path = result_folder(temp)
    said, shown = finish({"path": path, "name": os.path.basename(path)})
    assert shown == [str(downloads / "GAME 2026-12-03 14-22")]
    assert said[0].startswith("Done!")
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
    said: list[str] = []
    window = SimpleNamespace(job_gen=1, job_done=False, idle=said.append)
    detail = 'Traceback (most recent call last):\n  File "worker.py"\nValueError: kaboom\n'
    gui.App.handle(window, {"type": "error", "code": "crash", "detail": detail, "gen": 1})  # type: ignore[arg-type]  # a stand-in
    assert said == [gui.TEXT["crash"]]
    assert "ValueError: kaboom" in caplog.text


def test_a_failed_disk_scan_is_logged(caplog, monkeypatch):
    def scan(allow_virtual):
        raise OSError("diskutil went away")

    monkeypatch.setattr(gui.devices, "scan", scan)
    q: queue.Queue[dict] = queue.Queue()
    window = SimpleNamespace(
        busy=False,
        pending=[],
        hide_link=lambda: None,
        set_busy=lambda busy, text=None: None,
        progress=lambda fraction: None,
        q=q,
    )
    gui.App.on_click(window)  # type: ignore[arg-type]  # a stand-in
    assert q.get(timeout=3)["scan"].targets == []
    assert "diskutil went away" in caplog.text
