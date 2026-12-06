import os
import shutil
import sys

import pytest

from adi import common
from adi.common import run_quiet, tool_env


@pytest.fixture
def built_linux_app(monkeypatch, tmp_path):
    """Makes ADI think it's the built Linux app, with PyInstaller's library path set."""
    monkeypatch.setattr(common, "IS_LINUX", True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(common, "resource_root", lambda: str(tmp_path / "_MEI123"))
    monkeypatch.setenv("LD_LIBRARY_PATH", str(tmp_path / "_MEI123"))
    return tmp_path / "_MEI123"


@pytest.mark.skipif(not shutil.which("printenv"), reason="needs printenv")
def test_system_tools_get_the_systems_library_path(built_linux_app, monkeypatch):
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/usr/local/lib")
    assert run_quiet(["printenv", "LD_LIBRARY_PATH"])[1].strip() == "/usr/local/lib"
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG")
    assert run_quiet(["printenv", "LD_LIBRARY_PATH"]) == (1, "")  # not set at all


def test_adi_and_its_bundled_tools_keep_the_bundles_library_path(built_linux_app):
    assert tool_env(sys.executable) is None
    assert tool_env(os.path.join(built_linux_app, "vendor", "redumper", "redumper")) is None
    assert tool_env("lsblk") is not None


def test_an_unlabelled_disks_file_name_follows_its_type():
    def base(kind, size=0, model=""):
        name = common.friendly_kind(kind, size, model)
        return common.default_base(common.Target(kind=kind, id="x", name=name, size=size))

    assert base("optical") == "CD"
    assert base("flux") == "Floppy"
    assert base("removable", size=1474560) == "Floppy"
    assert base("removable", model="IOMEGA ZIP 100") == "Disk"
    assert base("removable", size=32_000_000_000) == "Disk"
