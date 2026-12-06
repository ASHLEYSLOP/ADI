import os
import struct
from dataclasses import replace

import pytest

from adi import devices, methods, rawdev
from adi.common import Target, UserError
from adi.methods import RescueCopy, prepare_redumper
from adi.worker import Job
from tests.test_rescue import FakeDevice, make
from tests.test_worker import FakeLink


def test_mac_redumper_copy_keeps_the_app_bundle_layout(tmp_path, monkeypatch):
    # How PyInstaller lays out a built Mac app: redumper under vendor/, and its
    # libc++ moved to the top folder, where redumper is told to look for it.
    root = tmp_path / "Frameworks"
    (root / "vendor" / "redumper" / "bin").mkdir(parents=True)
    (root / "vendor" / "redumper" / "lib").mkdir()
    (root / "vendor" / "redumper" / "bin" / "redumper").write_bytes(b"exe")
    for name in ("libc++.1.dylib", "libc++.1.0.dylib"):
        (root / "vendor" / "redumper" / "lib" / name).write_bytes(b"lib")
    (root / "libc++.1.dylib").write_bytes(b"moved lib")
    exe = str(root / "vendor" / "redumper" / "bin" / "redumper")
    monkeypatch.setattr(methods, "IS_MAC", True)
    monkeypatch.setattr(methods, "resource_root", lambda: str(root))
    monkeypatch.setattr(methods, "redumper_root", lambda: str(root / "vendor" / "redumper"))
    monkeypatch.setattr(methods, "find_redumper", lambda: exe)

    work = tmp_path / "work"
    copied = prepare_redumper(str(work))

    tools = work / "_tools"
    assert copied == str(tools / "vendor" / "redumper" / "bin" / "redumper")
    assert os.access(copied, os.X_OK)
    # The same distance from redumper to its libraries as inside the app.
    assert (tools / "libc++.1.dylib").read_bytes() == b"moved lib"
    assert not (tools / "libc++.1.0.dylib").exists()  # wasn't moved, so isn't needed there


def rescue_job(tmp_path, kind):
    target = Target(kind=kind, id="disk9", name="CD or DVD")
    work = tmp_path / "work"
    work.mkdir()
    return Job(target, FakeLink(), str(work), "GAME")


def test_rescue_copy_names_raw_cd_sectors_bin(tmp_path, monkeypatch):
    dev = FakeDevice(make(2352 * 100), sector_size=2352)
    monkeypatch.setattr(rawdev, "device_path", lambda target, variant="primary": "unused")
    monkeypatch.setattr(rawdev, "open_device", lambda path, kind: dev)
    out = tmp_path / "out"
    out.mkdir()
    outcome = RescueCopy().run(rescue_job(tmp_path, "optical"), str(out))
    assert outcome.status == "complete"
    assert os.listdir(out) == ["GAME.bin"]
    assert "2352 bytes" in outcome.description and "BIN" in outcome.description


def test_rescue_copy_names_data_cd_sectors_iso(tmp_path, monkeypatch):
    dev = FakeDevice(make(2048 * 100), sector_size=2048)
    monkeypatch.setattr(rawdev, "device_path", lambda target, variant="primary": "unused")
    monkeypatch.setattr(rawdev, "open_device", lambda path, kind: dev)
    out = tmp_path / "out"
    out.mkdir()
    outcome = RescueCopy().run(rescue_job(tmp_path, "optical"), str(out))
    assert os.listdir(out) == ["GAME.iso"] and "ISO" in outcome.description


def test_no_disc_check_trusts_lsblk_when_it_cant_ask(tmp_path, monkeypatch):
    if os.name != "nt":  # exercise the drive check itself; Windows only gets the early "no"
        monkeypatch.setattr(devices, "IS_LINUX", True)
    assert devices._no_disc(str(tmp_path / "no such drive")) is False
    plain = tmp_path / "plain file"
    plain.write_bytes(b"x")
    assert devices._no_disc(str(plain)) is False


def test_a_target_cant_name_a_file_for_the_worker_to_read(monkeypatch):
    # The worker runs with admin rights and takes its target from its command line. It
    # used to read any file named in extra["path"], a shortcut left in for tests.
    target = Target(kind="removable", id="disk9", name="Floppy disk", extra={"path": "/etc/hosts"})
    assert rawdev.device_path(target) != "/etc/hosts"
    monkeypatch.setattr(devices, "scan", lambda allow_virtual=False: devices.Scan())
    with pytest.raises(UserError):
        devices.revalidate(target)  # not a disk that's plugged in


def test_adis_copier_has_one_name_everywhere():
    # The README calls it "ADI's copier"; receipts should too, so people can look it up.
    for variant in ("primary", "alternate"):
        assert RescueCopy(variant).title.startswith("ADI's copier")


def test_an_empty_usb_floppy_drive_on_linux_is_called_a_floppy_drive(monkeypatch):
    drives = [
        {"name": "sdb", "type": "disk", "rm": True, "size": 0, "model": "TEAC FD-05PUB"},
        {"name": "sdc", "type": "disk", "rm": True, "size": 0, "model": "Generic SD/MMC"},
    ]
    monkeypatch.setattr(devices, "_lsblk", lambda: drives)
    found = devices.Scan()
    devices._scan_linux(found)
    assert found.empty_drives == [devices.EMPTY_FLOPPY, devices.EMPTY_OTHER]


def geometry(cylinders, media_type, heads, sectors, sector_size=512):
    """The DISK_GEOMETRY Windows' IOCTL_DISK_GET_DRIVE_GEOMETRY returns."""
    return struct.pack("<qIIII", cylinders, media_type, heads, sectors, sector_size)


def test_a_floppys_size_comes_from_its_layout():
    assert rawdev.size_from_geometry(geometry(80, 2, 2, 18)) == 1_474_560  # F3_1Pt44_512
    assert rawdev.size_from_geometry(geometry(963, 13, 8, 32)) == 126_222_336  # LS-120


@pytest.mark.parametrize("media_type", [0, 11, 12])  # unknown, removable, fixed
def test_a_made_up_layout_gives_no_size_rather_than_a_short_one(media_type):
    # A Zip or card's cylinders are rounded down to fit, so the product is too small.
    assert rawdev.size_from_geometry(geometry(95, media_type, 64, 32)) == 0


def test_a_short_answer_gives_no_size():
    assert rawdev.size_from_geometry(b"\0" * 8) == 0 and rawdev.size_from_geometry(None) == 0


ZIP_DISK = Target(
    kind="removable",
    id="disk9",
    name="Zip disk",
    model="IOMEGA ZIP 100",
    label="BACKUP 1",
    size=100_431_872,
    extra={"serial": "A1B2"},
)


def found(monkeypatch, *targets):
    monkeypatch.setattr(devices, "scan", lambda allow_virtual=False: devices.Scan(list(targets)))


def test_the_disk_you_picked_is_found_again(monkeypatch):
    found(monkeypatch, replace(ZIP_DISK, extra={"serial": "A1B2", "virtual": False}))
    assert devices.revalidate(ZIP_DISK).extra["virtual"] is False  # the fresh details


@pytest.mark.parametrize(
    "change",
    [
        {"label": "BACKUP 2"},  # another disk in the same drive
        {"size": 250_609_664},  # a 250 MB disk
        {"model": "IOMEGA ZIP 250"},  # another drive, given the same name
        {"extra": {"serial": "C3D4"}},  # an identical drive, given the same name
    ],
)
def test_a_different_disk_in_the_same_place_isnt_imaged(monkeypatch, change):
    found(monkeypatch, replace(ZIP_DISK, **change))
    with pytest.raises(UserError) as e:
        devices.revalidate(ZIP_DISK)
    assert e.value.code == "changed"


def test_a_detail_only_one_scan_knows_proves_nothing(monkeypatch):
    found(monkeypatch, replace(ZIP_DISK, label="", extra={}))  # say, no udev for the user
    assert devices.revalidate(ZIP_DISK).id == "disk9"
