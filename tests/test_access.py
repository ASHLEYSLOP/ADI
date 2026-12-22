"""Getting the disk to ADI alone (adi/access.py), with the systems' answers replayed.

The Mac answers are what diskutil said for a FAT disk image on macOS 27, with a
process whose current folder was on it (2026-12-05). Where a test needs a holder that
couldn't be made there (Terminal, Spotlight), it's the same format with that path.
"""

import errno
import os
import plistlib
import sys
import threading
from types import SimpleNamespace

import pytest

from adi import access
from adi.access import Holder, Judged, MacDisk, judge, mac_answer, take_disk
from adi.common import Cancelled, Target, UserError
from adi.worker import Job
from tests.test_worker import FakeLink

# diskutil unmountDisk disk7, with a process whose current folder was on the disk
DISSENTED = (
    "Unmount of disk7 failed: at least one volume could not be unmounted\n"
    "Unmount was dissented by PID 75172 (/bin/sleep)\n"
    "Dissenter parent PPID 75171 (/bin/bash)\n"
)
# diskutil unmount disk7s1, the same
VOLUME_DISSENTED = (
    "Volume ADITEST on disk7s1 failed to unmount: dissented by PID 75172 (/bin/sleep)\n"
    "Dissenter parent PPID 75171 (/bin/bash)\n"
)
FORCED = "Forced unmount of all volumes on disk7 was successful\n"
UNMOUNTED = "Unmount of all volumes on disk7 was successful\n"  # also when none were mounted
ALREADY = "disk7s1 was already unmounted\n"  # diskutil unmount: exit 1
TIMED_OUT = "Command '['diskutil', 'unmountDisk', 'disk7']' timed out after 15 seconds"
TERMINAL = (
    "Unmount of disk7 failed: at least one volume could not be unmounted\n"
    "Unmount was dissented by PID 812 (/bin/zsh)\n"
    "Dissenter parent PPID 640 (/System/Applications/Utilities/Terminal.app/Contents/MacOS/"
    "Terminal)\n"
)
SPOTLIGHT = (
    "Unmount of disk7 failed: at least one volume could not be unmounted\n"
    "Unmount was dissented by PID 301 (/System/Library/Frameworks/CoreServices.framework/"
    "Frameworks/Metadata.framework/Versions/A/Support/mds_stores)\n"
    "Dissenter parent PPID 1 (/sbin/launchd)\n"
)
LIGHTROOM = (
    "Unmount of disk7 failed: at least one volume could not be unmounted\n"
    "Unmount was dissented by PID 900 (/Applications/Adobe Lightroom Classic/Adobe "
    "Lightroom Classic.app/Contents/MacOS/Adobe Lightroom Classic)\n"
)
KERNEL = "Unmount of disk7 failed: at least one volume could not be unmounted\n"
GONE = "Unmount failed for disk7\n"  # the disk was taken out


def test_diskutils_answers():
    assert mac_answer(1, DISSENTED).holders == [Holder(75172, "/bin/sleep", "/bin/bash")]
    assert mac_answer(1, VOLUME_DISSENTED).holders == [Holder(75172, "/bin/sleep", "/bin/bash")]
    assert mac_answer(0, FORCED).free and mac_answer(0, UNMOUNTED).free
    assert mac_answer(1, ALREADY).free  # never busy
    for slow_or_unnamed in (mac_answer(-1, TIMED_OUT), mac_answer(1, KERNEL)):
        assert not slow_or_unnamed.free and not slow_or_unnamed.holders


def test_a_disk_thats_gone_is_given_up_on_at_once(monkeypatch):
    # Asking again won't bring it back; the read then says it's gone.
    assert mac_answer(1, GONE).give_up and not mac_answer(1, KERNEL).give_up
    mac = Mac(monkeypatch, [(1, GONE)], force=(1, GONE))
    _, clock = take(Asker(), MacDisk(FLOPPY))
    assert clock.now < 5 and len(mac.unmounts()) == 2  # once, then the force


def test_an_app_whose_path_has_brackets_is_named_in_full():
    answer = mac_answer(
        1,
        "Unmount of disk7 failed: at least one volume could not be unmounted\n"
        "Unmount was dissented by PID 900 (/Applications/Foo (Beta).app/Contents/MacOS/Foo)\n"
        "Dissenter parent PPID 1 (/sbin/launchd)\n",
    )
    assert answer.holders == [
        Holder(900, "/Applications/Foo (Beta).app/Contents/MacOS/Foo", "/sbin/launchd")
    ]
    assert judge(answer.holders[0]).name == "Foo (Beta)"


def test_an_app_that_says_no_its_own_way_is_named_by_its_pid():
    answer = mac_answer(1, "Unmount of disk7 failed: 'A backup is running' (PID 4242)\n")
    assert answer.holders == [Holder(4242, "", "")]


@pytest.mark.parametrize(
    "output, judged",
    [
        (TERMINAL, Judged("app", "Terminal", "a window's current folder is on it")),
        (DISSENTED, Judged("app", "sleep")),
        (SPOTLIGHT, Judged("helper", "Spotlight")),
        (LIGHTROOM, Judged("app", "Adobe Lightroom Classic")),
    ],
)
def test_what_holds_the_disk(output, judged):
    assert judge(mac_answer(1, output).holders[0]) == judged


def test_nobody_holds_it_when_its_the_system_or_no_one_is_named():
    assert judge(Holder(0, "kernel_task")).kind == "nobody"
    assert judge(Holder(57, "/usr/libexec/diskarbitrationd")).kind == "nobody"
    assert judge(Holder(57, "")).kind == "nobody"


def test_a_helper_writing_its_own_files_is_still_a_helper():
    # Spotlight keeps its index on the disk open for writing.
    assert judge(Holder(301, "mds_stores", writing=True)) == Judged("helper", "Spotlight")


def test_macos_keeping_document_versions_is_a_helper():
    # revisiond keeps .DocumentRevisions-V100 open on an HFS+ disk.
    daemon = "/System/Library/PrivateFrameworks/GenerationalStorage.framework/Versions/A/Support"
    assert judge(Holder(423, daemon + "/revisiond")) == Judged("helper", "macOS")


def test_a_file_manager_writing_is_someone_copying_files_onto_the_disk():
    assert judge(Holder(9, "/usr/bin/nautilus", writing=True)) == Judged("app", "Files")
    assert judge(Holder(9, "/usr/bin/nautilus")) == Judged("helper", "Files")


def test_a_shell_outside_an_app_is_in_a_terminal():
    assert judge(Holder(5, "/usr/bin/bash", "/usr/libexec/gnome-terminal-server")).name == (
        "Terminal"
    )


# ---------------------------------------------------------------- the Mac, replayed


class Mac:
    """Replays diskutil's answers to MacDisk, one per unmount, the last one forever."""

    def __init__(
        self,
        monkeypatch,
        answers,
        force=(0, FORCED),
        checking=(),
        writable=True,
        lsof="",
        ps=None,
        users=None,
        repairing=(),
        mounted=True,
    ):
        self.answers, self.force, self.checking = list(answers), force, list(checking)
        self.repairing, self.repair_asked = list(repairing), list[list[str]]()
        self.ran: list[list[str]] = []
        self.writable, self.lsof, self.mounted = writable, lsof, mounted
        self.ps = {4242: "1 /Applications/Backup.app/Contents/MacOS/Backup", **(ps or {})}
        monkeypatch.setattr(access, "run_quiet", self.run)
        # What libproc says keeps the disk from unmounting; None: it couldn't be asked.
        monkeypatch.setattr(access, "volume_users", lambda place: users, raising=False)
        monkeypatch.setattr(access, "mac_repairing", self.repair, raising=False)

    def repair(self, names):
        """What Disk Arbitration says about FSKit repairing the disk (macOS 26+)."""
        self.repair_asked.append(list(names))
        return self.repairing.pop(0) if self.repairing else False

    def run(self, cmd, timeout=60):
        self.ran.append(cmd)
        if cmd[:2] == ["diskutil", "info"]:
            return 0, PLIST.format("true" if self.writable else "false")
        if cmd[:2] == ["ps", "-axo"]:
            busy = self.checking.pop(0) if self.checking else False
            return 0, "/sbin/fsck_msdos -y /dev/rdisk7s1\n" if busy else "/sbin/launchd\n"
        if cmd[:3] == ["diskutil", "unmountDisk", "force"]:
            return self.force
        if cmd[:2] == ["diskutil", "unmountDisk"]:
            return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if cmd[:2] == ["ps", "-o"]:
            return 0, self.ps.get(int(cmd[-1]), "")
        if cmd == ["mount"]:
            return 0, MOUNT if self.mounted else ""
        if cmd[0] == "lsof":
            return 0, self.lsof
        return 0, ""

    def unmounts(self):
        return [c for c in self.ran if c[:2] == ["diskutil", "unmountDisk"]]


PLIST = (
    '<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>'
    "<key>WritableMedia</key><{}/></dict></plist>"
)


class Clock:
    """Time that passes only when ADI sleeps, or when an unmount takes a while."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Asker(Job):
    """A job whose questions are answered from a list; "wait" lets ADI try again."""

    def __init__(self, choices=()):
        self.link, self.choices, self.asked = FakeLink(), list(choices), []
        self._last = (None, 0.0)

    def ask_busy(self, app, why, try_again):
        self.asked.append((app, why))
        while self.choices:
            choice = self.choices.pop(0)
            if choice != "wait":
                return choice
            over = try_again()
            if over:
                return over
        raise AssertionError("asked more than expected")

    def statuses(self):
        return [m["text"] for m in self.link.sent if m["type"] == "status"]


FLOPPY = Target(kind="removable", id="disk7", name="Floppy disk", size=1_474_560)
WHOLE_WAIT = 61  # tries in a floppy's 60 s, one a second
CARD = Target(kind="removable", id="disk7", name="Memory card", size=8_000_000_000)


def take(job, disk, target=FLOPPY):
    clock = Clock()
    return take_disk(job, disk, access.budget_for(target), clock, clock.sleep), clock


def test_a_disk_let_go_at_once(monkeypatch):
    mac = Mac(monkeypatch, [(0, UNMOUNTED)])
    got, _ = take(Asker(), MacDisk(FLOPPY))
    assert got.words == "let go normally" and len(mac.unmounts()) == 1


def test_a_disk_let_go_after_a_quiet_wait(monkeypatch):
    mac = Mac(monkeypatch, [(1, SPOTLIGHT)] * 12 + [(0, UNMOUNTED)])
    job = Asker()
    got, _ = take(job, MacDisk(FLOPPY))
    assert got.words == "let go after 12 s" and job.asked == []
    assert job.statuses() == ["Waiting for your Mac to let go of the disk…"]
    assert ["diskutil", "unmountDisk", "force", "disk7"] not in mac.ran


def test_the_systems_helpers_are_taken_over_without_asking(monkeypatch):
    mac = Mac(monkeypatch, [(1, SPOTLIGHT)])
    job = Asker()
    got, clock = take(job, MacDisk(CARD), CARD)
    assert got.words == "taken from Spotlight after 30 s" and job.asked == []
    assert clock.now == 30 and mac.unmounts()[-1] == ["diskutil", "unmountDisk", "force", "disk7"]


@pytest.mark.parametrize("answer", [(-1, TIMED_OUT), (1, KERNEL)])
def test_no_one_named_isnt_busy_but_maybe_read_errors(monkeypatch, answer):
    Mac(monkeypatch, [answer])
    job = Asker()
    got, clock = take(job, MacDisk(FLOPPY))
    assert got.words == "macOS wouldn't let go, possibly because of read errors; read anyway"
    assert job.asked == [] and clock.now == 60


def test_if_even_forcing_fails_its_read_anyway(monkeypatch):
    Mac(monkeypatch, [(1, KERNEL)], force=(1, "Forced unmount of disk7 failed\n"))
    got, _ = take(Asker(), MacDisk(FLOPPY))
    assert got.words == "macOS wouldn't let go, so it was read while in use"


def test_image_anyway_is_in_the_receipt_even_if_forcing_fails(monkeypatch):
    Mac(monkeypatch, [(1, LIGHTROOM)], force=(1, "Forced unmount of disk7 failed\n"))
    got, _ = take(Asker(["anyway"]), MacDisk(FLOPPY))
    assert got.words == (
        "macOS wouldn't let go, so it was read while in use, when you chose Image anyway"
    )


def test_an_app_is_asked_about_once_and_image_anyway_takes_it(monkeypatch):
    mac = Mac(monkeypatch, [(1, TERMINAL)])
    job = Asker(["anyway"])
    got, _ = take(job, MacDisk(FLOPPY))
    assert job.asked == [("Terminal", "a window's current folder is on it")]
    assert got.words == "taken from Terminal after 60 s, when you chose Image anyway"
    assert mac.unmounts()[-1] == ["diskutil", "unmountDisk", "force", "disk7"]


def test_an_app_that_lets_go_while_asked_closes_the_question(monkeypatch):
    Mac(monkeypatch, [(1, TERMINAL)] * WHOLE_WAIT + [(0, UNMOUNTED)])
    job = Asker(["wait", "wait"])
    got, _ = take(job, MacDisk(FLOPPY))
    assert got.words.startswith("let go after") and len(job.asked) == 1


def test_try_again_asks_again_if_its_still_held(monkeypatch):
    Mac(monkeypatch, [(1, TERMINAL)] * WHOLE_WAIT + [(1, LIGHTROOM)])
    job = Asker(["retry", "anyway"])
    got, _ = take(job, MacDisk(FLOPPY))
    assert [app for app, _ in job.asked] == ["Terminal", "Adobe Lightroom Classic"]
    assert "Image anyway" in got.words


def test_try_again_takes_it_from_helpers_without_asking_again(monkeypatch):
    Mac(monkeypatch, [(1, TERMINAL)] * WHOLE_WAIT + [(1, SPOTLIGHT)])
    job = Asker(["retry"])
    got, _ = take(job, MacDisk(FLOPPY))
    assert len(job.asked) == 1 and got.words.startswith("taken from Spotlight")


def test_try_again_with_nobody_left_takes_it_without_asking_again(monkeypatch):
    # Terminal let go, and the disk is held by nobody named (a slow or worn disk).
    Mac(monkeypatch, [(1, TERMINAL)] * WHOLE_WAIT + [(-1, TIMED_OUT)])
    job = Asker(["retry"])
    got, _ = take(job, MacDisk(FLOPPY))
    assert len(job.asked) == 1
    assert got.words == "macOS wouldn't let go, possibly because of read errors; read anyway"


def test_the_question_goes_when_only_helpers_are_left(monkeypatch):
    # Terminal let go while the question was open, but Spotlight still holds the disk.
    Mac(monkeypatch, [(1, TERMINAL)] * WHOLE_WAIT + [(1, SPOTLIGHT)])
    job = Asker(["wait"])
    got, _ = take(job, MacDisk(FLOPPY))
    assert len(job.asked) == 1 and got.words.startswith("taken from Spotlight after")


def test_cancel_stops_before_reading(monkeypatch):
    Mac(monkeypatch, [(1, TERMINAL)])
    with pytest.raises(Cancelled):
        take(Asker(["cancel"]), MacDisk(FLOPPY))


def test_cancel_puts_back_what_was_done_so_far(monkeypatch):
    # diskutil may have unmounted some of a disk's volumes before one said no.
    mac = Mac(monkeypatch, [(1, TERMINAL)])
    with pytest.raises(Cancelled):
        take(Asker(["cancel"]), MacDisk(FLOPPY))
    assert ["diskutil", "mountDisk", "disk7"] in mac.ran


def test_an_app_that_says_no_its_own_way_is_named(monkeypatch):
    Mac(monkeypatch, [(1, "Unmount of disk7 failed: 'A backup is running' (PID 4242)\n")])
    job = Asker(["anyway"])
    take(job, MacDisk(FLOPPY))
    assert job.asked == [("Backup", "")]


# lsof -F pcan +f -- /Volumes/ADITEST, with a process whose current folder was on the
# disk (80495) and a shell writing a file on it (80496), on this Mac.
LSOF = (
    "p80495\ncsleep\nfcwd\na \nn/Volumes/ADITEST\np80496\ncbash\nf3\naw\nn/Volumes/ADITEST/w.txt\n"
)
PS = {80495: "80490 /bin/sleep", 80496: "80490 /bin/bash", 80490: "1 /bin/bash"}


def test_lsof_lists_everything_with_the_disk_open():
    assert access.lsof_holders(LSOF) == [
        Holder(80495, "sleep"),
        Holder(80496, "bash", writing=True),
    ]


def test_an_app_hiding_behind_spotlight_is_still_asked_about(monkeypatch):
    # diskutil names only the first holder it finds.
    Mac(monkeypatch, [(1, SPOTLIGHT)], lsof=LSOF, ps=PS)
    job = Asker(["anyway"])
    take(job, MacDisk(FLOPPY))
    assert job.asked == [("sleep", "")]


def test_an_app_is_found_even_when_diskutil_names_no_one(monkeypatch):
    Mac(monkeypatch, [(-1, TIMED_OUT)], lsof=LSOF, ps=PS)
    job = Asker(["cancel"])
    with pytest.raises(Cancelled):
        take(job, MacDisk(FLOPPY))
    assert job.asked == [("sleep", "")]


def test_a_terminal_window_in_the_disk_is_named_terminal(monkeypatch):
    # ps names a Terminal window's login shell "-zsh"; diskutil names it /bin/zsh.
    lsof = "p812\nc-zsh\nfcwd\na \nn/Volumes/ADITEST\n"
    terminal = "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal"
    Mac(monkeypatch, [(1, TERMINAL)], lsof=lsof, ps={812: "640 -zsh", 640: f"1 {terminal}"})
    job = Asker(["anyway"])
    take(job, MacDisk(FLOPPY))
    assert job.asked == [("Terminal", "a window's current folder is on it")]


def test_spotlight_writing_its_index_is_taken_over_without_asking(monkeypatch):
    lsof = "p301\ncmds_stores\nf5\nau\nn/Volumes/ADITEST/.Spotlight-V100/Store-V2/x/store.db\n"
    mds = "/System/Library/Frameworks/CoreServices.framework/Frameworks/Metadata.framework/"
    Mac(monkeypatch, [(1, SPOTLIGHT)], lsof=lsof, ps={301: f"1 {mds}Versions/A/Support/mds_stores"})
    job = Asker()
    got, _ = take(job, MacDisk(FLOPPY))
    assert job.asked == [] and got.words == "taken from Spotlight after 60 s"


# lsof on this Mac with the disk's top folder open only to watch it, as a Finder window
# holds it (O_EVTONLY; recorded from a process doing that, named Finder here), and a
# file on it open to read (named mds, Spotlight, here). lsof can't tell the two apart.
LSOF_FINDER = (
    "p81602\ncFinder\nf3\nar\nn/Volumes/ADITEST\np81603\ncmds\nf3\nar\nn/Volumes/ADITEST/f.txt\n"
)
PS_FINDER = {
    81602: "1 /System/Library/CoreServices/Finder.app/Contents/MacOS/Finder",
    81603: "1 /System/Library/Frameworks/CoreServices.framework/Frameworks/Metadata.framework/"
    "Versions/A/Support/mds",
}


def test_a_finder_window_open_on_the_disk_isnt_asked_about(monkeypatch):
    # libproc, like Disk Arbitration, leaves out the watch: it doesn't hold the disk.
    Mac(monkeypatch, [(1, SPOTLIGHT)], lsof=LSOF_FINDER, ps=PS_FINDER, users={81603})
    job = Asker()
    got, _ = take(job, MacDisk(FLOPPY))
    assert job.asked == [] and got.words == "taken from Spotlight after 60 s"


def test_an_app_with_a_file_open_on_the_disk_is_still_asked_about(monkeypatch):
    Mac(monkeypatch, [(1, SPOTLIGHT)], lsof=LSOF_FINDER, ps=PS_FINDER, users={81602, 81603})
    job = Asker(["anyway"])
    take(job, MacDisk(FLOPPY))
    assert job.asked == [("Finder", "")]


def test_something_lsof_didnt_list_is_still_asked_about(monkeypatch):
    Mac(monkeypatch, [(1, SPOTLIGHT)], lsof=LSOF_FINDER, ps=PS_FINDER, users={81603, 4242})
    job = Asker(["anyway"])
    take(job, MacDisk(FLOPPY))
    assert job.asked == [("Backup", "")]


@pytest.mark.skipif(sys.platform != "darwin", reason="libproc is macOS's")
def test_libproc_names_a_process_with_a_file_open_on_the_volume(tmp_path):
    held = tmp_path / "held.txt"
    held.write_text("x")
    with open(held):
        users = access.volume_users(str(tmp_path))
    assert users is not None and os.getpid() in users


def test_a_disk_being_checked_is_waited_for(monkeypatch):
    # macOS checks a FAT disk taken out without ejecting; the unmount waits behind it.
    Mac(monkeypatch, [(1, KERNEL)] * 3 + [(0, UNMOUNTED)], checking=[True] * 50)
    job = Asker()
    got, clock = take(job, MacDisk(FLOPPY))
    assert clock.now >= 100 and got.words.startswith("let go after")
    assert "macOS is checking the disk…" in job.statuses()


def test_a_disk_being_repaired_by_fskit_is_waited_for(monkeypatch):
    # From macOS 26 FSKit repairs a FAT disk inside its own process, with no fsck to
    # see. Disk Arbitration says so.
    mac = Mac(monkeypatch, [(1, KERNEL)] * 3 + [(0, UNMOUNTED)], repairing=[True] * 50)
    job = Asker()
    got, clock = take(job, MacDisk(FLOPPY))
    assert clock.now >= 100 and got.words.startswith("let go after")
    assert "macOS is checking the disk…" in job.statuses()
    assert mac.repair_asked[0] == ["disk7"]


def test_a_write_protected_disk_is_read_where_it_is(monkeypatch):
    mac = Mac(monkeypatch, [(0, UNMOUNTED)], writable=False)
    got, _ = take(Asker(), MacDisk(FLOPPY))
    assert got.words == "read while mounted read-only (the disk can't be written)"
    assert mac.unmounts() == []
    got.finish(ejected=False)
    assert ["diskutil", "mountDisk", "disk7"] not in mac.ran  # it was never unmounted


def test_a_write_protected_disk_that_never_mounted_isnt_called_mounted(monkeypatch):
    # A write-protected Amiga floppy.
    Mac(monkeypatch, [(0, UNMOUNTED)], writable=False, mounted=False)
    got, _ = take(Asker(), MacDisk(FLOPPY))
    assert got.words == "read as it was, not mounted (the disk can't be written)"


def test_stop_is_heard_while_waiting(monkeypatch):
    Mac(monkeypatch, [(1, SPOTLIGHT)])
    job = Asker()
    job.link.cancel.set()
    with pytest.raises(Cancelled):
        take(job, MacDisk(FLOPPY))


@pytest.mark.parametrize("ejected, remounted", [(False, True), (True, False)])
def test_a_disk_adi_let_go_of_is_mounted_again_if_its_still_in(monkeypatch, ejected, remounted):
    mac = Mac(monkeypatch, [(0, UNMOUNTED)])
    got, _ = take(Asker(), MacDisk(FLOPPY))
    got.finish(ejected)
    assert (["diskutil", "mountDisk", "disk7"] in mac.ran) == remounted


def test_a_disk_that_wasnt_mounted_isnt_mounted_afterwards(monkeypatch):
    # An Amiga or unformatted floppy: diskutil "unmounts" it, but there was nothing.
    mac = Mac(monkeypatch, [(0, UNMOUNTED)], mounted=False)
    got, _ = take(Asker(), MacDisk(FLOPPY))
    got.finish(ejected=False)
    assert ["diskutil", "mountDisk", "disk7"] not in mac.ran


def test_a_disk_being_repaired_when_adi_began_is_mounted_again_afterwards(monkeypatch):
    # A card taken out without ejecting and put back isn't mounted until it's repaired.
    mac = Mac(monkeypatch, [(0, UNMOUNTED)], repairing=[True] * 3, mounted=False)
    got, _ = take(Asker(), MacDisk(FLOPPY))
    got.finish(ejected=False)
    assert ["diskutil", "mountDisk", "disk7"] in mac.ran


def test_a_disk_mounted_since_adi_first_looked_is_mounted_again_afterwards(monkeypatch):
    # The repair ended just as ADI began, before it could see there was one.
    mac = Mac(monkeypatch, [(0, UNMOUNTED)], mounted=False)

    def repaired(names):
        mac.mounted = True
        return False

    monkeypatch.setattr(access, "mac_repairing", repaired)
    got, _ = take(Asker(), MacDisk(FLOPPY))
    got.finish(ejected=False)
    assert ["diskutil", "mountDisk", "disk7"] in mac.ran


class Block:
    """Stands in for macapi.MountBlock, noting what happens in what order."""

    def __init__(self, happened, works=True):
        self.happened, self.works = happened, works

    def __call__(self, name):
        self.happened.append(f"made for {name}")
        return self

    def start(self):
        self.happened.append("on")
        return self.works

    def stop(self):
        self.happened.append("off")


def block_mounts(monkeypatch, mac, works=True):
    """Makes `mac` note its diskutil commands among what the block does."""
    happened: list[str] = []
    monkeypatch.setattr(access, "MountBlock", Block(happened, works))
    real = access.run_quiet

    def run_quiet(cmd, timeout=60):
        if cmd[0] == "diskutil" and cmd[1] in ("unmountDisk", "mountDisk"):
            happened.append(cmd[1])
        return real(cmd, timeout)

    monkeypatch.setattr(access, "run_quiet", run_quiet)
    return happened


def test_macos_is_kept_from_mounting_the_disk_until_adi_is_done(monkeypatch):
    happened = block_mounts(monkeypatch, Mac(monkeypatch, [(0, UNMOUNTED)]))
    got, _ = take(Asker(), MacDisk(FLOPPY))
    got.finish(ejected=False)
    # On before the disk is let go of, and off before it's mounted again.
    assert happened == ["made for disk7", "on", "unmountDisk", "off", "mountDisk"]
    assert got.words == "let go normally"


def test_if_mounting_cant_be_blocked_the_disk_is_read_and_the_receipt_says_so(monkeypatch):
    block_mounts(monkeypatch, Mac(monkeypatch, [(0, UNMOUNTED)]), works=False)
    got, _ = take(Asker(), MacDisk(FLOPPY))
    assert got.words == (
        "let go normally; ADI couldn't keep the computer from opening it again during the read"
    )


def test_a_disk_can_be_mounted_again_after_cancel(monkeypatch):
    happened = block_mounts(monkeypatch, Mac(monkeypatch, [(1, TERMINAL)]))
    with pytest.raises(Cancelled):
        take(Asker(["cancel"]), MacDisk(FLOPPY))
    assert "on" in happened and "off" in happened


def test_a_write_protected_disk_isnt_kept_from_mounting(monkeypatch):
    happened = block_mounts(monkeypatch, Mac(monkeypatch, [], writable=False))
    got, _ = take(Asker(), MacDisk(FLOPPY))
    got.finish(ejected=False)
    assert "on" not in happened and "couldn't keep" not in got.words


def test_a_disc_is_taken_at_once(monkeypatch):
    mac = Mac(monkeypatch, [(1, SPOTLIGHT)])
    got = access.take_mac_disc(Target(kind="optical", id="disk7", name="CD"))
    assert got.words == "taken from Spotlight (a disc can't be changed)"
    assert len(mac.unmounts()) == 2


def test_if_mounting_a_disc_cant_be_blocked_the_receipt_says_so_too(monkeypatch):
    block_mounts(monkeypatch, Mac(monkeypatch, [(0, UNMOUNTED)]), works=False)
    got = access.take_mac_disc(Target(kind="optical", id="disk7", name="CD"))
    assert got.words == (
        "let go normally; ADI couldn't keep the computer from opening it again during the read"
    )


# ---------------------------------------------------------------- asking the window


def test_the_question_is_sent_and_its_answer_returned(tmp_path):
    link = FakeLink()
    job = Job(FLOPPY, link, str(tmp_path), "GAME")
    threading.Timer(0.1, link.answers.put, [{"type": "answer", "id": 1, "choice": "retry"}]).start()
    assert job.ask_busy("Terminal", "why", lambda: "") == "retry"
    assert link.sent[-1] == {"type": "busy", "id": 1, "app": "Terminal", "why": "why"}


def test_an_answer_to_an_old_question_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setattr(access, "ASK_RETRY", 0.05)
    link = FakeLink()
    link.answers.put({"type": "answer", "id": 7, "choice": "anyway"})
    job = Job(FLOPPY, link, str(tmp_path), "GAME")
    frees = iter(["", "free"])
    assert job.ask_busy("Terminal", "", lambda: next(frees)) == "free"
    assert link.sent[-1] == {"type": "busy_over", "id": 1}


@pytest.mark.parametrize("stop_too", [True, False])
def test_cancel_while_the_disk_is_let_go_still_stops(tmp_path, monkeypatch, stop_too):
    monkeypatch.setattr(access, "ASK_RETRY", 0.05)
    link = FakeLink()
    job = Job(FLOPPY, link, str(tmp_path), "GAME")

    def try_again():  # Cancel is clicked while this try runs, and it works
        link.answers.put({"type": "answer", "id": 1, "choice": "cancel"})
        if stop_too:
            link.cancel.set()
        return "free"

    with pytest.raises(Cancelled):
        job.ask_busy("Terminal", "", try_again)


def test_stop_is_heard_while_asking(tmp_path, monkeypatch):
    monkeypatch.setattr(access, "ASK_RETRY", 0.05)
    link = FakeLink()
    link.cancel.set()
    job = Job(FLOPPY, link, str(tmp_path), "GAME")
    with pytest.raises(Cancelled):
        job.ask_busy("Terminal", "", lambda: "")


# ---------------------------------------------------------------- Windows, replayed


class Lock:
    """Replays a volume lock's answers (Windows errors, 0 once locked), the last forever."""

    def __init__(self, errors, opened=True):
        self.errors, self.tries, self.released = list(errors), 0, False
        self.opened = opened  # False: the volume couldn't even be opened to lock it
        self.path = "\\\\.\\E:"

    def try_lock(self):
        self.tries += 1
        return self.errors.pop(0) if len(self.errors) > 1 else self.errors[0]

    def release(self):
        self.released = True


def take_win(errors, target=CARD, opened=True, users=(), choices=()):
    lock = Lock(errors, opened)
    disk = access.WinDisk(target, access.DiskLock([lock]), lambda paths: users)
    disk.read_only = lambda: False  # type: ignore[method-assign]
    job = Asker(choices)
    got, clock = take(job, disk, target)
    return got, clock, lock, job


def user(program, name="", writing=False, pid=4321):
    """What winapi.volume_users says about a process."""
    return SimpleNamespace(pid=pid, program=program, name=name, writing=writing)


def test_a_policy_against_writing_to_removable_disks_isnt_waited_out():
    # Opening the volume to lock it is refused (5) by the policy, not by an app.
    got, clock, lock, _ = take_win([5], opened=False)
    assert lock.tries == 1 and clock.now == 0
    assert got.words == (
        "couldn't be locked, because this computer doesn't allow writing to removable "
        "disks, so it was read while mounted"
    )


def test_windows_refuses_the_first_lock_on_purpose():
    got, clock, lock, _ = take_win([5, 0])
    assert got.words == "locked, so nothing else could use it while it was read"
    assert lock.tries == 2 and clock.now == pytest.approx(0.1)
    got.finish(ejected=False)
    assert lock.released


def test_stop_lets_go_of_the_volume_opened_to_lock():
    lock = Lock([32])
    disk = access.WinDisk(CARD, lock)
    disk.read_only = lambda: False  # type: ignore[method-assign]
    job = Asker()
    job.link.cancel.set()
    with pytest.raises(Cancelled):
        take(job, disk, CARD)
    assert lock.released


def test_a_disk_that_isnt_ready_yet_is_waited_for():
    got, clock, _, _ = take_win([21] * 80 + [0])
    assert got.words.endswith("(after 8 s)")


def test_a_drive_that_never_gets_ready_isnt_called_in_use():
    got, _, _, _ = take_win([21])
    assert got.words == (
        "couldn't be locked, because the drive wasn't ready, so it was read as it was"
    )


def test_windows_reads_anyway_without_asking_if_it_cant_say_what_has_the_disk():
    got, clock, lock, job = take_win([5])
    assert got.words.startswith("Windows kept it in use, so it was read while mounted")
    assert job.asked == [] and clock.now == pytest.approx(30)
    assert job.statuses() == ["Waiting for Windows to let go of the disk…"]


NOTEPAD = user(r"C:\Windows\System32\notepad.exe", "Notepad")
EXPLORER = r"C:\Windows\explorer.exe"


def test_windows_asks_about_an_app_by_name():
    got, clock, _, job = take_win([5], users=[NOTEPAD], choices=["anyway"])
    assert job.asked == [("Notepad", "")] and clock.now == pytest.approx(30)
    assert got.words == (
        "Notepad kept it in use, so it was read while mounted, when you chose Image "
        "anyway; something may have changed it during the read"
    )


def test_windows_locks_the_disk_if_the_app_lets_go_while_asked():
    # 301 tries in a card's 30 s, then the one while the question's open.
    got, _, _, job = take_win([5] * 301 + [0], users=[NOTEPAD], choices=["wait"])
    assert job.asked == [("Notepad", "")] and got.words.startswith("locked")


def test_windows_own_helpers_arent_asked_about():
    defender = user(r"C:\ProgramData\Microsoft\Windows Defender\MsMpEng.exe", pid=99)
    got, _, _, job = take_win([5], users=[user(EXPLORER, "Windows Explorer"), defender])
    assert job.asked == [] and got.words == (
        "File Explorer and Microsoft Defender kept it in use, so it was read while "
        "mounted; something may have changed it during the read"
    )


@pytest.mark.parametrize(
    "program, name",
    [
        ("AvastSvc.exe", "Avast"),
        ("AVGSvc.exe", "AVG"),
        ("avp.exe", "Kaspersky"),
        ("bdservicehost.exe", "Bitdefender"),
        ("coreServiceShell.exe", "Trend Micro"),
        ("ekrn.exe", "ESET"),
        ("MBAMService.exe", "Malwarebytes"),
        ("mcshield.exe", "McAfee"),
        ("NortonSvc.exe", "Norton"),
        ("SophosFileScanner.exe", "Sophos"),
    ],
)
def test_a_virus_scanner_isnt_asked_about(program, name):
    scanner = user(rf"C:\Program Files\{name}\{program}", f"{name} Service")
    got, _, _, job = take_win([5], users=[scanner])
    assert job.asked == [] and got.words.startswith(f"{name} kept it in use")


def test_windows_doesnt_look_for_an_app_when_the_disk_isnt_in_use():
    for error in (21, 87):
        assert take_win([error], users=[NOTEPAD])[3].asked == []


@pytest.mark.parametrize(
    "holder, judged",
    [
        (Holder(9, EXPLORER, writing=True), Judged("app", "File Explorer")),  # copying files
        (Holder(9, r"C:\WINDOWS\Explorer.EXE"), Judged("helper", "File Explorer")),
        (
            Holder(9, r"C:\Windows\System32\cmd.exe", name="Windows Command Processor"),
            Judged("app", "Command Prompt", "a window's current folder is on it"),
        ),
        (Holder(9, r"D:\Tools\Imager.exe"), Judged("app", "Imager")),  # doesn't say its name
        (Holder(4, ""), Judged("nobody")),  # Windows itself
    ],
)
def test_what_holds_a_windows_disk(holder, judged):
    assert judge(holder) == judged


def test_a_drive_that_isnt_ready_is_logged_once_not_every_try(caplog):
    caplog.set_level("INFO", logger="adi.access")
    _, _, lock, _ = take_win([21] * 50 + [0])
    assert lock.tries == 51
    assert sum("Windows error 21" in r.getMessage() for r in caplog.records) == 1


def test_a_drive_thats_gone_isnt_called_adis_mistake(caplog):
    got, _, _, _ = take_win([2])
    assert got.words == "couldn't be locked (Windows error 2), so it was read while mounted"
    assert "mistake" not in caplog.text


def take_partitions(*errors):
    """A card with several partitions, each with its own lock's answers."""
    locks = [Lock(e) for e in errors]
    disk = access.WinDisk(CARD, access.DiskLock(locks))
    disk.read_only = lambda: False  # type: ignore[method-assign]
    got, clock = take(Asker(), disk, CARD)
    return got, clock, locks


def test_every_partition_on_a_windows_disk_is_locked():
    # The whole device is read, so a second partition mustn't be writable meanwhile.
    got, clock, (first, second) = take_partitions([0], [5, 5, 0])
    assert got.words == "locked, so nothing else could use it while it was read"
    assert first.tries == 1 and second.tries == 3 and clock.now == pytest.approx(0.2)
    got.finish(ejected=False)
    assert first.released and second.released


def test_a_partition_that_wont_lock_isnt_called_locked():
    got, _, (first, second) = take_partitions([0], [5])
    assert got.words.startswith("Windows kept it in use, so it was read while mounted")
    got.finish(ejected=False)
    assert first.released and second.released


def test_a_lock_asked_for_wrongly_isnt_busy():
    # Error 87: the handle lacks the access a lock needs. ADI's mistake: don't wait.
    got, clock, lock, _ = take_win([87])
    assert got.words == "couldn't be locked (Windows error 87), so it was read while mounted"
    assert lock.tries == 1 and clock.now == 0


# ---------------------------------------------------------------- Linux, replayed

MOUNTINFO = (
    "22 1 8:2 / / rw,relatime shared:1 - ext4 /dev/sda2 rw\n"
    "36 25 8:17 / /media/ash/GAME\\040DISK rw,nosuid,nodev,relatime shared:5 - vfat /dev/sdb1 "
    "rw,uid=1000\n"
    "40 36 0:55 / /media/ash/GAME\\040DISK/inner rw - fuseblk /dev/sdb2 rw\n"
)
DISK = "/media/ash/GAME DISK"


class Linux:
    """A made-up /proc and /sys for a USB floppy, /dev/sdb, mounted twice, with
    unmount answers (error numbers) replayed per mount point, the last forever."""

    def __init__(self, tmp_path, monkeypatch, errors, remount_ok=True, ro="0"):
        self.proc, self.sys = tmp_path / "proc", tmp_path / "sys"
        block = self.sys / "class" / "block" / "sdb"
        for name, dev in (("", "8:16"), ("sdb1", "8:17"), ("sdb2", "8:18")):
            (block / name).mkdir(parents=True, exist_ok=True)
            (block / name / "dev").write_text(dev + "\n")
        (block / "ro").write_text(ro + "\n")
        (self.proc / "self").mkdir(parents=True)
        self.mountinfo = self.proc / "self" / "mountinfo"
        self.mountinfo.write_text(MOUNTINFO)
        self.errors = {path: list(e) for path, e in errors.items()}
        self.unmounted: list[str] = []
        self.ran: list[list[str]] = []
        self.remount_ok = remount_ok
        monkeypatch.setattr(access, "run_quiet", self.run)

    def unmount(self, path):
        errors = self.errors.get(path, [0])
        error = errors.pop(0) if len(errors) > 1 else errors[0]
        if error == 0:
            self.unmounted.append(path)
            escaped = path.replace(" ", "\\040")
            lines = self.mountinfo.read_text().splitlines(keepends=True)
            self.mountinfo.write_text("".join(x for x in lines if f" {escaped} " not in x))
        return error

    def run(self, cmd, timeout=60):
        self.ran.append(cmd)
        return (0, "") if self.remount_ok else (32, "mount point is busy.")

    def process(self, pid, exe, parent=1, files=(), cwd="/", writing=False):
        here = self.proc / str(pid)
        (here / "fd").mkdir(parents=True)
        (here / "fdinfo").mkdir()
        os.symlink(exe, here / "exe")
        os.symlink(cwd, here / "cwd")
        os.symlink("/", here / "root")
        (here / "stat").write_text(f"{pid} ({os.path.basename(exe)}) S {parent} 1 1 0\n")
        for fd, path in enumerate(files, 3):
            os.symlink(path, here / "fd" / str(fd))
            (here / "fdinfo" / str(fd)).write_text(
                f"pos:\t0\nflags:\t{'0100001' if writing else '0100000'}\n"
            )

    def disk(self):
        return access.LinuxDisk(LINUX_FLOPPY, str(self.proc), str(self.sys), self.unmount)


LINUX_FLOPPY = Target(kind="removable", id="/dev/sdb", name="Floppy disk", size=1_474_560)
# The made-up /proc links to files as the real one does, which Windows may not allow.
needs_links = pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights")


def test_every_place_the_disk_is_mounted_is_found(tmp_path, monkeypatch):
    linux = Linux(tmp_path, monkeypatch, {})
    assert linux.disk().mounts() == [DISK + "/inner", DISK]


def test_a_mount_path_that_isnt_utf8_doesnt_hide_the_disks_mounts(tmp_path, monkeypatch):
    linux = Linux(tmp_path, monkeypatch, {})
    other = b"50 22 8:33 / /mnt/\x81\xa2DISK rw - vfat /dev/sdc1 rw\n"  # an old CP437 label
    linux.mountinfo.write_bytes(other + MOUNTINFO.encode())
    assert linux.disk().mounts() == [DISK + "/inner", DISK]


def test_linux_lets_go_of_every_mount(tmp_path, monkeypatch):
    linux = Linux(tmp_path, monkeypatch, {})
    got, _ = take(Asker(), linux.disk(), LINUX_FLOPPY)
    assert got.words == "let go normally" and linux.unmounted == [DISK + "/inner", DISK]


def test_not_mounted_any_more_isnt_busy(tmp_path, monkeypatch):
    linux = Linux(tmp_path, monkeypatch, {DISK: [errno.EBUSY, 0]})
    linux.mountinfo.write_text(MOUNTINFO.splitlines(keepends=True)[0])  # gone meanwhile
    assert linux.disk().let_go(15).free


def test_not_permitted_isnt_waited_on(tmp_path, monkeypatch):
    linux = Linux(tmp_path, monkeypatch, {DISK: [errno.EPERM]})
    answer = linux.disk().let_go(15)
    assert not answer.free and answer.give_up


@needs_links
def test_who_has_the_disk_open_comes_from_proc(tmp_path, monkeypatch):
    linux = Linux(tmp_path, monkeypatch, {DISK: [errno.EBUSY]})
    linux.process(100, "/usr/libexec/gnome-terminal-server")
    linux.process(123, "/usr/bin/bash", parent=100, cwd=DISK + "/games")
    linux.process(200, "/usr/bin/nautilus", files=[DISK + "/a.jpg"])
    linux.process(300, "/usr/bin/cp", files=[DISK + "/b.bin"], writing=True)
    linux.process(400, "/usr/bin/cp", files=["/home/ash/c.bin"], writing=True)  # elsewhere
    held = sorted(linux.disk().holders(), key=lambda h: h.pid)
    assert [(h.pid, h.writing) for h in held] == [(123, False), (200, False), (300, True)]
    assert [judge(h) for h in held] == [
        Judged("app", "Terminal", "a window's current folder is on it"),
        Judged("helper", "Files"),
        Judged("app", "cp"),
    ]


@needs_links
def test_a_helper_updated_while_it_runs_is_still_a_helper(tmp_path, monkeypatch):
    # After an upgrade replaces its program, Linux links it as "… (deleted)".
    linux = Linux(tmp_path, monkeypatch, {DISK: [errno.EBUSY]})
    linux.process(210, "/usr/libexec/tracker-miner-fs-3 (deleted)", files=[DISK + "/a.jpg"])
    job = Asker()
    got, _ = take(job, linux.disk(), LINUX_FLOPPY)
    assert job.asked == []
    assert got.words == "switched to read-only after 60 s, because the desktop's search had it open"


@needs_links
def test_linux_helpers_get_the_disk_switched_to_read_only_without_asking(tmp_path, monkeypatch):
    linux = Linux(tmp_path, monkeypatch, {DISK: [errno.EBUSY]})
    linux.process(200, "/usr/bin/nautilus", files=[DISK + "/a.jpg"])
    job = Asker()
    got, _ = take(job, linux.disk(), LINUX_FLOPPY)
    assert (
        job.asked == []
        and got.words == "switched to read-only after 60 s, because Files had it open"
    )
    assert linux.ran == [["mount", "-o", "remount,ro", DISK]]
    got.finish(ejected=False)
    assert linux.ran[-1] == ["mount", "-o", "remount,rw", DISK]  # as it was


@needs_links
def test_a_mount_that_was_read_only_already_isnt_made_writable_afterwards(tmp_path, monkeypatch):
    # Linux makes a FAT disk read-only when it finds errors on it: leave it so.
    linux = Linux(tmp_path, monkeypatch, {DISK: [errno.EBUSY]})
    linux.mountinfo.write_text(MOUNTINFO.replace("DISK rw,nosuid", "DISK ro,nosuid"))
    linux.process(200, "/usr/bin/nautilus", files=[DISK + "/a.jpg"])
    got, _ = take(Asker(), linux.disk(), LINUX_FLOPPY)
    got.finish(ejected=False)
    assert linux.ran == [] and got.words == "read while mounted read-only (it already was)"


@needs_links
def test_linux_asks_about_an_app_and_image_anyway_switches_to_read_only(tmp_path, monkeypatch):
    linux = Linux(tmp_path, monkeypatch, {DISK: [errno.EBUSY]})
    linux.process(100, "/usr/libexec/gnome-terminal-server")
    linux.process(123, "/usr/bin/bash", parent=100, cwd=DISK)
    job = Asker(["anyway"])
    got, _ = take(job, linux.disk(), LINUX_FLOPPY)
    assert job.asked == [("Terminal", "a window's current folder is on it")]
    assert got.words == "switched to read-only after 60 s, when you chose Image anyway"


@needs_links
def test_a_writer_keeps_it_mounted_and_the_receipt_says_so(tmp_path, monkeypatch):
    linux = Linux(tmp_path, monkeypatch, {DISK: [errno.EBUSY]}, remount_ok=False)
    linux.process(300, "/usr/bin/cp", files=[DISK + "/b.bin"], writing=True)
    job = Asker(["anyway"])
    got, _ = take(job, linux.disk(), LINUX_FLOPPY)
    assert job.asked == [("cp", "")]
    assert got.words.startswith("cp kept it in use, so it was read while mounted")
    got.finish(ejected=False)
    assert ["mount", "-o", "remount,rw", DISK] not in linux.ran  # never made read-only


def test_a_write_protected_linux_disk_stays_mounted(tmp_path, monkeypatch):
    linux = Linux(tmp_path, monkeypatch, {}, ro="1")
    got, _ = take(Asker(), linux.disk(), LINUX_FLOPPY)
    assert got.words.startswith("read while mounted read-only") and linux.unmounted == []


def test_a_write_protected_linux_disk_that_never_mounted_isnt_called_mounted(tmp_path, monkeypatch):
    linux = Linux(tmp_path, monkeypatch, {}, ro="1")
    linux.mountinfo.write_text(MOUNTINFO.splitlines(keepends=True)[0])  # only /
    got, _ = take(Asker(), linux.disk(), LINUX_FLOPPY)
    assert got.words == "read as it was, not mounted (the disk can't be written)"


class Hold:
    """Stands in for access.hold_disk: each time, an error number, or 0 to hold it. While
    it's held, `file` is open."""

    def __init__(self, *errors, meanwhile=None):
        self.errors, self.meanwhile = list(errors), meanwhile
        self.file = -1

    def __call__(self, dev):
        error = self.errors.pop(0)
        if error:
            if self.meanwhile:
                self.meanwhile()
            raise OSError(error, os.strerror(error))
        self.file = os.open(os.devnull, os.O_RDONLY)
        return self.file

    def holding(self):
        try:
            os.fstat(self.file)
        except OSError:
            return False
        return True


def test_a_linux_disk_is_held_until_adi_is_done(tmp_path, monkeypatch):
    hold = Hold(0)
    monkeypatch.setattr(access, "hold_disk", hold)
    got, _ = take(Asker(), Linux(tmp_path, monkeypatch, {}).disk(), LINUX_FLOPPY)
    assert got.words == "let go normally" and hold.holding()
    got.finish(ejected=False)
    assert not hold.holding()


def test_a_linux_disk_mounted_again_before_its_held_is_let_go_of_again(tmp_path, monkeypatch):
    linux = Linux(tmp_path, monkeypatch, {})
    hold = Hold(errno.EBUSY, 0, meanwhile=lambda: linux.mountinfo.write_text(MOUNTINFO))
    monkeypatch.setattr(access, "hold_disk", hold)
    got, clock = take(Asker(), linux.disk(), LINUX_FLOPPY)
    assert got.words == "let go normally" and clock.now == 1 and hold.holding()
    assert linux.unmounted == [DISK + "/inner", DISK] * 2
    got.finish(ejected=False)


def test_a_linux_disk_that_cant_be_held_is_read_and_the_receipt_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(access, "hold_disk", Hold(errno.EACCES))
    got, _ = take(Asker(), Linux(tmp_path, monkeypatch, {}).disk(), LINUX_FLOPPY)
    assert got.words == (
        "let go normally; ADI couldn't keep the computer from opening it again during the read"
    )


def test_a_linux_disc_isnt_held(tmp_path, monkeypatch):
    # cdrdao asks for the drive to itself, so holding it would stop it reading.
    monkeypatch.setattr(access, "hold_disk", Hold())  # would fail if it were called
    linux = Linux(tmp_path, monkeypatch, {})
    disc = Target(kind="optical", id="/dev/sdb", name="CD")
    disk = access.LinuxDisk(disc, str(linux.proc), str(linux.sys), linux.unmount)
    assert access.take_linux_disc(disc, disk).words == "let go normally"


@pytest.mark.parametrize(
    "error, words",
    [(0, "let go normally"), (errno.EBUSY, "read while mounted (a disc can't be changed)")],
)
def test_a_linux_disc_is_let_go_of_once_or_read_where_it_is(tmp_path, monkeypatch, error, words):
    linux = Linux(tmp_path, monkeypatch, {DISK: [error], DISK + "/inner": [error]})
    assert access.take_linux_disc(LINUX_FLOPPY, linux.disk()).words == words


# ---------------------------------------------------------------- ADI's own disk

MOUNT = (  # `mount` on macOS 27, with the test disk image attached (user name changed)
    "/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)\n"
    "devfs on /dev (devfs, local, nobrowse)\n"
    "/dev/disk7s1 on /Volumes/ADITEST (msdos, local, nodev, nosuid, noowners, noatime, "
    "fskit, mounted by user)\n"
    "/dev/disk71s1 on /Volumes/OTHER (msdos, local, nodev, nosuid, noowners)\n"
)


def test_where_a_mac_disk_is_mounted():
    assert access.mac_mounts(["disk7"], MOUNT) == ["/Volumes/ADITEST"]
    assert access.mac_mounts(["disk3"], MOUNT) == ["/"]


# `diskutil list -plist` on macOS 27, cut down, with an APFS disk image attached: the
# disk (disk8), its one partition, and the container macOS made up for it (disk9).
LIST_APFS = plistlib.dumps(
    {
        "AllDisksAndPartitions": [
            {
                "Content": "GUID_partition_scheme",
                "DeviceIdentifier": "disk8",
                "Partitions": [{"Content": "Apple_APFS", "DeviceIdentifier": "disk8s1"}],
            },
            {
                "APFSPhysicalStores": [{"DeviceIdentifier": "disk8s1"}],
                "APFSVolumes": [{"DeviceIdentifier": "disk9s1", "MountPoint": "/Volumes/ADIAPFS"}],
                "Content": "Apple_APFS_Container",
                "DeviceIdentifier": "disk9",
            },
        ],
        "AllDisks": ["disk8", "disk8s1", "disk9", "disk9s1"],
    }
).decode()
MOUNT_APFS = MOUNT + "/dev/disk9s1 on /Volumes/ADIAPFS (apfs, local, nodev, nosuid, journaled)\n"


def test_an_apfs_disks_volumes_are_found_on_its_container(monkeypatch):
    # So ADI sees it's running from an APFS stick, and lists what holds one.
    for name in ("IS_MAC", "IS_LINUX", "IS_WIN"):
        monkeypatch.setattr(access, name, name == "IS_MAC")
    said = {("diskutil", "list", "-plist"): LIST_APFS, ("mount",): MOUNT_APFS}
    monkeypatch.setattr(access, "run_quiet", lambda cmd, timeout=60: (0, said[tuple(cmd)]))
    stick = Target(kind="removable", id="disk8", name="USB stick")
    assert access.mount_points(stick) == ["/Volumes/ADIAPFS"]
    assert access.mac_containers("disk7", LIST_APFS) == []
    assert access.mac_containers("disk8", "not a plist") == []


def test_everything_on_a_mac_disk_is_named():
    # What's asked whether macOS is repairing it: the disk, its partitions, and the
    # volumes on its APFS container.
    assert access.mac_names(["disk8", "disk9"], LIST_APFS) == [
        "disk8",
        "disk9",
        "disk8s1",
        "disk9s1",
    ]
    assert access.mac_names(["disk7"], LIST_APFS) == ["disk7"]
    assert access.mac_names(["disk8"], "not a plist") == ["disk8"]


def test_no_disk_is_being_repaired_where_it_cant_be_asked():
    # Before macOS 26, on Windows and Linux, and for a disk that isn't there.
    assert access.mac_repairing(["disk999", "disk999s1"]) is False


def test_inside_a_folder():
    assert access.inside("/Volumes/ADITEST/ADI.app/Contents/MacOS/ADI", ["/Volumes/ADITEST"])
    assert not access.inside("/Volumes/ADITESTER/ADI", ["/Volumes/ADITEST"])
    assert access.inside("/anything", ["/"])


def test_adi_running_from_a_windows_disks_other_partition_is_on_the_disk(monkeypatch):
    # E: was picked, and ADI is on F:, on the same card.
    for system in ("IS_MAC", "IS_LINUX", "IS_WIN"):
        monkeypatch.setattr(access, system, system == "IS_WIN")
    here = os.path.dirname(os.path.realpath(sys.executable))
    monkeypatch.setattr(access, "other_places", lambda target: [here], raising=False)
    assert access.runs_from(Target(kind="removable", id="E:", name="Memory card"))


def test_adi_wont_image_the_disk_its_running_from(monkeypatch):
    mac = Mac(monkeypatch, [(0, UNMOUNTED)])
    here = os.path.dirname(os.path.realpath(sys.executable))  # where ADI is running from
    monkeypatch.setattr(access, "mount_points", lambda target: [here])
    with pytest.raises(UserError) as e:
        access.get(FLOPPY, Asker())
    assert e.value.code == "own_disk" and mac.unmounts() == []
