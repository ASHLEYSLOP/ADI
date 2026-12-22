import errno
import random

import pytest

from adi import rescue
from adi.common import Cancelled, DiskGone
from adi.rescue import bad_ranges, rescue_copy


class FakeDevice:
    """A disk in memory with bad sectors, flaky sectors, or a habit of disappearing."""

    def __init__(self, data, sector_size=512, bad=(), flaky=None, gone_after=None):
        self.data, self.sector_size, self.size = data, sector_size, len(data)
        self.disk_size = self.size  # more, if this is one partition of a disk on Windows
        self.bad = set(bad)
        self.flaky = dict(flaky or {})  # sector -> failures before it reads
        self.gone_after = gone_after
        self.reads = 0

    def read_at(self, offset, length):
        self.reads += 1
        if self.gone_after is not None and self.reads > self.gone_after:
            raise OSError(errno.ENXIO, "Device not configured")
        first, last = offset // self.sector_size, (offset + length - 1) // self.sector_size
        for s in range(first, last + 1):
            if s in self.bad:
                raise OSError(errno.EIO, "Input/output error")
            if self.flaky.get(s, 0) > 0:
                self.flaky[s] -= 1
                raise OSError(errno.EIO, "Input/output error")
        return self.data[offset : offset + length]

    def close(self):
        pass


def make(size=1474560, seed=1):
    return random.Random(seed).randbytes(size)


def test_clean_copy_is_exact(tmp_path):
    data = make()
    out = tmp_path / "out.img"
    result = rescue_copy(FakeDevice(data), str(out))
    assert result.bad == [] and result.sectors == 2880
    assert out.read_bytes() == data


def test_bad_sectors_are_zeroed_and_listed(tmp_path):
    data = make()
    bad = {0, 100, 101, 102, 2879}
    out = tmp_path / "out.img"
    result = rescue_copy(FakeDevice(data, bad=bad), str(out), retries=1)
    assert sorted(result.bad) == sorted(bad)
    got = out.read_bytes()
    assert len(got) == len(data)
    for s in range(2880):
        chunk = got[s * 512 : (s + 1) * 512]
        assert chunk == (b"\0" * 512 if s in bad else data[s * 512 : (s + 1) * 512])


def test_flaky_sectors_are_recovered_by_retries(tmp_path):
    data = make()
    out = tmp_path / "out.img"
    # Sector 7 fails in pass 1 (the chunk) and pass 2, then reads on the first retry.
    result = rescue_copy(FakeDevice(data, flaky={7: 2}), str(out), retries=3)
    assert result.bad == []
    assert out.read_bytes() == data


def test_cd_sector_size_and_odd_length(tmp_path):
    data = make(2048 * 1001)
    out = tmp_path / "out.iso"
    result = rescue_copy(
        FakeDevice(data, sector_size=2048, bad={1000}), str(out), chunk_bytes=65536
    )
    assert result.bad == [1000] and result.sectors == 1001
    assert out.read_bytes()[: 2048 * 1000] == data[: 2048 * 1000]


@pytest.fixture
def quick_waits(monkeypatch):
    monkeypatch.setattr(rescue, "GONE_AFTER_SECONDS", 0.3)
    monkeypatch.setattr(rescue, "RETRY_PAUSE_SECONDS", 0.01)


def test_disk_removed_raises(tmp_path, quick_waits):
    with pytest.raises(DiskGone):
        rescue_copy(FakeDevice(make(), gone_after=3), str(tmp_path / "x.img"))


class SpinningUp(FakeDevice):
    """Says "not ready" for its first few reads, like a CD drive spinning back up."""

    def __init__(self, data, not_ready_reads):
        super().__init__(data)
        self.not_ready_reads = not_ready_reads

    def read_at(self, offset, length):
        if self.not_ready_reads > 0:
            self.not_ready_reads -= 1
            raise OSError(errno.ENXIO, "Device not configured")
        return super().read_at(offset, length)


def test_drive_that_is_briefly_not_ready_is_waited_for(tmp_path, quick_waits):
    data = make()
    out = tmp_path / "out.img"
    result = rescue_copy(SpinningUp(data, not_ready_reads=5), str(out))
    assert result.bad == [] and out.read_bytes() == data


def test_cancel_stops(tmp_path):
    calls = []

    def cancel():
        calls.append(1)
        if len(calls) > 2:
            raise Cancelled()

    with pytest.raises(Cancelled):
        rescue_copy(FakeDevice(make()), str(tmp_path / "x.img"), check_cancel=cancel)


def test_bad_ranges():
    assert bad_ranges([9, 3, 4, 5]) == [(3, 5), (9, 9)]
    assert bad_ranges([]) == []


def test_the_copy_is_on_the_drive_before_anything_hashes_it(tmp_path, monkeypatch):
    synced: list[int] = []
    monkeypatch.setattr(rescue.os, "fsync", synced.append)
    rescue_copy(FakeDevice(make(512 * 64)), str(tmp_path / "x.img"))
    assert len(synced) == 1


def stop_after(checks):
    """A check_cancel that stops the copy on its `checks`+1th call."""
    calls = [0]

    def check():
        calls[0] += 1
        if calls[0] > checks:
            raise Cancelled()

    return check


def test_a_copy_stopped_partway_knows_what_it_read(tmp_path):
    dev = FakeDevice(make(512 * 100), bad=[5])
    result = rescue.RescueResult()
    with pytest.raises(Cancelled):  # 4 chunks of 10 sectors in, the first of them bad
        rescue_copy(dev, str(tmp_path / "out"), None, stop_after(4), 512 * 10, result=result)
    assert result.bad == list(range(10)) and result.untried == 60
    assert result.bad_bytes == 70 * 512 and not result.nothing_read


def test_a_copy_stopped_while_retrying_knows_whats_still_unread(tmp_path):
    dev = FakeDevice(make(512 * 100), bad=[5, 6])
    result = rescue.RescueResult()
    with pytest.raises(Cancelled):  # all 10 chunks, then sectors 0, 1 and 2 one at a time
        rescue_copy(dev, str(tmp_path / "out"), None, stop_after(13), 512 * 10, result=result)
    assert result.bad == [3, 4, 5, 6, 7, 8, 9] and result.untried == 0


def test_a_copy_that_goes_away_knows_what_it_read(tmp_path, monkeypatch):
    monkeypatch.setattr(rescue, "GONE_AFTER_SECONDS", 0)
    monkeypatch.setattr(rescue, "RETRY_PAUSE_SECONDS", 0)
    result = rescue.RescueResult()
    with pytest.raises(DiskGone):
        rescue_copy(
            FakeDevice(make(512 * 100), gone_after=3),
            str(tmp_path / "out"),
            None,
            None,
            512 * 10,
            result=result,
        )
    assert result.untried == 70 and result.bad == []
