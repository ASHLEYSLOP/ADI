"""Settings shared by every test."""

import os

import pytest

from adi import access, disc


class NoBlock:
    """Stands in for macapi.MountBlock."""

    def __init__(self, name):
        pass

    def start(self):
        return True

    def stop(self):
        pass


@pytest.fixture(autouse=True)
def no_real_disk_is_held(monkeypatch):
    """Tests never keep the real system from mounting a disk, whatever a name such as
    disk7 or /dev/sdb is on the computer they run on."""
    monkeypatch.setattr(access, "MountBlock", NoBlock)
    monkeypatch.setattr(access, "hold_disk", lambda dev: os.open(os.devnull, os.O_RDONLY))


@pytest.fixture(autouse=True)
def no_real_disc_layout(request, monkeypatch):
    """Tests never ask the real system about a CD (drutil, ioctls): it says "unknown".

    A test that sets its own layout patches disc.read_layout again; one marked
    `real_layout` gets the real function, with what it calls patched instead."""
    if "real_layout" not in request.keywords:
        monkeypatch.setattr(disc, "read_layout", lambda target: None)
