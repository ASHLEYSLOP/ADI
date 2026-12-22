"""The Windows helpers, on any system: their module is loaded with stand-ins for Windows'
own libraries. tools/try_disk_images.py tries them on a real Windows."""

import ctypes
import importlib.util
import os
import sys
import threading
from types import ModuleType
from unittest.mock import MagicMock

import pytest

import adi


@pytest.fixture
def winapi(monkeypatch):
    """adi.winapi, apart from the real one, with nothing real behind it."""
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: MagicMock(), raising=False)
    monkeypatch.setitem(sys.modules, "msvcrt", ModuleType("msvcrt"))
    path = os.path.join(os.path.dirname(adi.__file__), "winapi.py")
    spec = importlib.util.spec_from_file_location("winapi_with_stand_ins", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as m:
        m.setattr(sys, "platform", "win32")
        spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- what has a disk open


class Processes:
    """Programs with files open, one of which never answers when asked about its handle."""

    def __init__(self, winapi, monkeypatch, stuck):
        self.stuck, self.answer = stuck, threading.Event()
        self.open: list[int] = []  # the processes ADI has open now
        self.waiting: list[threading.Thread] = []  # each thread that got stuck
        monkeypatch.setattr(winapi, "HANDLE_ANSWERS_WITHIN", 0.05)
        monkeypatch.setattr(winapi, "_handle_name", self.name)
        winapi.k32.OpenProcess = self.open_process
        winapi.k32.CloseHandle = self.open.remove

    def open_process(self, access, inherit, pid):
        self.open.append(pid)
        return pid

    def name(self, process, handle):
        if (process, handle) == self.stuck:
            self.waiting.append(threading.current_thread())
            self.answer.wait(10)
        return f"file {handle} of {process}"


def test_searching_again_and_again_doesnt_pile_up_threads_and_handles(winapi, monkeypatch):
    # ADI searches every 2 seconds while its question is open, which can be all night.
    handles = [(pid, handle, 0) for handle in (4, 8) for pid in range(100, 140)]
    processes = Processes(winapi, monkeypatch, stuck=(120, 4))

    def search():
        found: list[tuple[int, str]] = []
        winapi._name_each(handles, lambda pid, access, name: found.append((pid, name)))
        return found

    everything = {(pid, f"file {handle} of {pid}") for pid, handle, _ in handles}
    for _ in range(5):
        assert set(search()) == everything - {(120, "file 4 of 120")}
    assert len(processes.waiting) == 1 and processes.open == [120]

    processes.answer.set()  # once it answers, it's asked about again, and nothing stays open
    processes.waiting[0].join(5)
    assert set(search()) == everything and processes.open == []


# ---------------------------------------------------------------- where a volume is


@pytest.mark.parametrize("places", [["F:\\"], ["F:\\", "C:\\Card\\"], []])
def test_where_a_volume_is_mounted(winapi, places):
    listed = "".join(place + "\0" for place in places) + "\0"

    def names(volume, out, room, need):
        assert volume == "\\\\?\\Volume{1}\\"  # Windows wants the last backslash
        need._obj.value = len(listed)
        if room < len(listed):
            return 0
        out[:] = listed
        return 1

    winapi.k32.GetVolumePathNamesForVolumeNameW = names
    assert winapi.mounted_at("\\\\?\\Volume{1}") == places
