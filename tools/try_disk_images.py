"""Tries getting a disk to ADI alone with the real system, on disk images it makes itself.

    python tools/try_disk_images.py     # as an administrator on Windows and Linux

ADI's tests stand in for the system, so nothing there shows that Windows, Linux or a Mac
really does what adi/access.py expects. This does: CI runs it on each. It never touches a
real disk: it makes an image, attaches it, tries things on it, and takes it away again.
"""

import hashlib
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from adi import access, rawdev
from adi.common import IS_LINUX, IS_MAC, IS_WIN, Target

WAIT = 2  # seconds to wait for a disk that's in use, not the 30 s or more a person's gets


class Job:
    """Answers ADI's question about an app using the disk, and notes what it asked."""

    def __init__(self, answer="anyway"):
        self.answer, self.asked = answer, []

    def check_cancel(self):
        pass

    def send_status(self, text, fraction=None):
        pass

    def ask_busy(self, app, why, try_again):
        self.asked.append((app, why))
        return self.answer


failed: list[str] = []


def check(what, ok, found=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {what}" + (f": {found}" if found != "" else ""), flush=True)
    if not ok:
        failed.append(what)


def run(*cmd, **options):
    p = subprocess.run(cmd, capture_output=True, text=True, check=False, **options)
    return p.returncode, (p.stdout + p.stderr).strip()


def started(*cmd, **options):
    """A process that has started its work: it prints a line once it has."""
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, **options)
    assert p.stdout
    p.stdout.readline()
    return p


def python(script, *args):
    return [sys.executable, "-c", script, *args]


# Keeps a file open until it's ended.
HOLD = "import sys, time; f = open(sys.argv[1], sys.argv[2]); print('open', flush=True); time.sleep(99)"


def writable(folder):
    """Whether another program can write to a file in `folder`."""
    code, _ = run(
        *python("import sys; open(sys.argv[1], 'w').write('x')", os.path.join(folder, "try"))
    )
    return code == 0


# ---------------------------------------------------------------- Windows


def diskpart(*lines):
    code, out = run("diskpart", input="\n".join(lines) + "\n")
    if code != 0:
        sys.exit(f"diskpart couldn't: {out}")


def try_windows(folder):
    if not IS_WIN:  # also tells the type checker this is Windows-only
        return
    from adi import winapi

    image = os.path.join(folder, "card.vhd")
    diskpart(
        f'create vdisk file="{image}" maximum=64 type=fixed',
        "attach vdisk",
        "create partition primary size=30",
        "format fs=fat quick label=ADIONE",
        "assign letter=S",
        "create partition primary",
        "format fs=fat quick label=ADITWO",
        "assign letter=T",
    )
    try:
        h = winapi.open_handle("\\\\.\\S:", winapi.FILE_READ_ATTRIBUTES)
        number = winapi.device_number(h)[1]
        winapi.k32.CloseHandle(h)
        extra = {"devnum": number, "physical_ok": True}
        card = Target(kind="removable", id="S:", name="Memory card", size=30_000_000, extra=extra)
        for letter in "ST":
            with open(f"{letter}:\\file.txt", "w", encoding="ascii") as f:
                f.write("x")

        others = winapi.other_volumes("S:", number)
        check("the disk's other partition is found", len(others) == 1, others)
        places = access.mount_points(card)
        check("so is where each partition is mounted", places == ["S:\\", "T:\\"], places)

        job = Job()
        got = access.take_disk(job, access.WinDisk(card), WAIT)
        check("a disk nothing has open is locked", got.words.startswith("locked"), got.words)
        check("nobody else can write to the partition picked", not writable("S:\\"))
        check("nobody else can write to its other partition", not writable("T:\\"))
        whole = rawdev.open_device(f"\\\\.\\PhysicalDrive{number}", "removable")
        part = rawdev.open_device("\\\\.\\S:", "removable")
        check("the whole disk is all of it", whole.disk_size == whole.size, whole.size)
        check(
            "one partition knows the disk is bigger",
            part.size < part.disk_size == whole.size,
            (part.size, part.disk_size),
        )
        start = whole.read_at(0, 512)
        check("the locked disk can be read", start[510:] == b"\x55\xaa")
        check("so can the locked partition", part.read_at(0, 512)[510:] == b"\x55\xaa")
        whole.close()
        part.close()
        got.finish(ejected=False)
        check("it can be written to again afterwards", writable("S:\\") and writable("T:\\"))

        for what, path, mode, writing in (
            ("reading from the partition picked", "S:\\file.txt", "r", False),
            ("writing to the other partition", "T:\\file.txt", "a", True),
            ("with the partition itself open", "\\\\.\\S:", "r+b", False),
        ):
            p = started(*python(HOLD, path, mode))
            began = time.monotonic()
            users = winapi.volume_users(["\\\\.\\S:", *others])
            took = f"{time.monotonic() - began:.2f} s"
            found = [(u.pid, u.writing) for u in users] == [(p.pid, writing)]
            check(f"an app {what} is found, and nothing else", found, (users, took))
            job = Job()
            got = access.take_disk(job, access.WinDisk(card), WAIT)
            check("and ADI asks about it", job.asked == [("Python", "")], (job.asked, got.words))
            got.finish(ejected=False)
            p.kill()
            p.wait()

        p = started("cmd.exe", "/k", "echo open", cwd="S:\\")
        job = Job()
        got = access.take_disk(job, access.WinDisk(card), WAIT)
        why = "a window's current folder is on it"
        check(
            "so is a Command Prompt in the disk", job.asked == [("Command Prompt", why)], job.asked
        )
        got.finish(ejected=False)
        p.kill()
        p.wait()
    finally:
        diskpart(f'select vdisk file="{image}"', "detach vdisk")


# ---------------------------------------------------------------- Mac and Linux


# Takes a disk as ADI does and keeps it until it's ended.
KEEP = """
import sys, time
sys.path.insert(0, {root!r})
from adi import access
from adi.common import Target
disk = access.{disk}(Target(kind="removable", id={id!r}, name="Card"))
disk.guard()
print(disk.let_go(30), disk.guarded, flush=True)
time.sleep(99)
"""


def keeper(disk, name):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return started(*python(KEEP.format(root=root, disk=disk, id=name)))


def digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def attach(image, *options):
    """Attaches a disk image on a Mac: its disk (disk7), and every name on it."""
    cmd = ["hdiutil", "attach", "-plist", *options, image]
    p = subprocess.run(cmd, capture_output=True, check=True)  # it may say more on stderr
    entries = plistlib.loads(p.stdout)
    names = [e["dev-entry"].removeprefix("/dev/") for e in entries["system-entities"]]
    names.sort(key=lambda n: [int(x) for x in re.findall(r"\d+", n)])
    return names[0], names


def mac_mounted(name):
    return bool(access.mac_mounts(access.mac_disk_ids(name), run("mount")[1]))


def try_mac(folder):
    other = os.path.join(folder, "other.dmg")
    run("hdiutil", "create", "-size", "20m", "-fs", "MS-DOS", "-volname", "ADIOTHER", other)
    for fs in ("MS-DOS", "APFS"):
        print(f"--- {fs}")
        image = os.path.join(folder, f"{fs}.dmg")
        run("hdiutil", "create", "-size", "20m", "-fs", fs, "-volname", "ADICARD", image)
        disk, names = attach(image)
        volume = names[-1]
        card = Target(kind="removable", id=disk, name="Memory card", size=20_000_000)
        try:
            check("it's mounted to begin with", mac_mounted(disk), names)
            got = access.take_disk(Job(), access.MacDisk(card), WAIT)
            check("it's let go of", got.words.startswith("let go"), got.words)
            for what, command in (
                ("its volume", ("mount", volume)),
                ("the whole disk", ("mountDisk", disk)),
                ("its volume read-only", ("mount", "readOnly", volume)),
            ):
                run("diskutil", *command)
                check(f"nobody can mount {what}", not mac_mounted(disk))
            before = digest(f"/dev/r{disk}")
            run("diskutil", "mount", volume)
            check("being asked changed nothing on it", digest(f"/dev/r{disk}") == before)
            spare, spare_names = attach(other)
            check("another disk still mounts by itself", mac_mounted(spare), spare_names)
            run("hdiutil", "detach", spare)
            got.finish(ejected=False)
            check("it's mounted again straight after", mac_mounted(disk))

            p = keeper("MacDisk", disk)
            run("diskutil", "mount", volume)
            check("another ADI keeps it from mounting", not mac_mounted(disk))
            p.kill()
            p.wait()
            run("diskutil", "mount", volume)
            check("and once that's killed, it mounts", mac_mounted(disk))
        finally:
            run("hdiutil", "detach", "-force", disk)


def try_mac_repair(folder):
    """A FAT disk taken out without ejecting it is marked so, and macOS repairs it, which
    writes to it, before it mounts it. ADI mustn't let that happen to a disk it's reading."""
    print("--- a disk that needs repair")
    image = os.path.join(folder, "dirty.dmg")
    run("hdiutil", "create", "-size", "20m", "-fs", "MS-DOS FAT16", "-volname", "ADIDIRTY", image)
    disk, names = attach(image, "-nomount")
    volume = names[-1]
    try:
        with open(f"/dev/r{volume}", "r+b", buffering=0) as f:
            boot = f.read(512)
            table = int.from_bytes(boot[14:16], "little") * 512  # after the reserved sectors
            f.seek(table)
            sector = bytearray(f.read(512))
            sector[3] &= 0x7F  # the "taken out properly" bit of a FAT16 disk's second entry
            f.seek(table)
            f.write(sector)
        card = Target(kind="removable", id=disk, name="Memory card", size=20_000_000)
        before = digest(f"/dev/r{disk}")
        got = access.take_disk(Job(), access.MacDisk(card), WAIT)
        run("diskutil", "mount", volume)
        check("macOS doesn't repair it while ADI has it", digest(f"/dev/r{disk}") == before)
        got.finish(ejected=False)
        run("diskutil", "mount", volume)
        run("diskutil", "unmountDisk", disk)
        check("(it does once ADI is done)", digest(f"/dev/r{disk}") != before)
    finally:
        run("hdiutil", "detach", "-force", disk)


def try_linux(folder):
    def loop(name):
        """A two-partition disk image as a disk (/dev/loop7)."""
        image = os.path.join(folder, name)
        with open(image, "wb") as f:
            f.truncate(64 << 20)
        run("sfdisk", image, input="label: dos\n,30M,c\n,,83\n")
        dev = run("losetup", "--find", "--show", "--partscan", image)[1]
        run("udevadm", "settle")
        run("mkfs.vfat", dev + "p1")
        run("mkfs.ext4", "-q", dev + "p2")
        return dev

    dev, other = loop("card.img"), loop("other.img")
    place = os.path.join(folder, "mounted")
    os.mkdir(place)
    card = Target(kind="removable", id=dev, name="Memory card", size=64 << 20)

    def mounts(part):
        """Whether `part` can be mounted. It's unmounted again."""
        ok = run("mount", part, place)[0] == 0
        if ok:
            run("umount", place)
        return ok

    try:
        check("both partitions mount to begin with", mounts(dev + "p1") and mounts(dev + "p2"))
        run("mount", dev + "p1", place)
        got = access.take_disk(Job(), access.LinuxDisk(card), WAIT)
        check("it's let go of", got.words.startswith("let go"), got.words)
        check("nobody can mount its first partition", not mounts(dev + "p1"))
        check("nor its second", not mounts(dev + "p2"))
        check("nor can fsck repair it", run("fsck.ext4", "-fy", dev + "p2")[0] & 8 != 0)
        whole = rawdev.open_device(dev, "removable")
        check("ADI can read it", whole.read_at(0, 512)[510:] == b"\x55\xaa")
        whole.close()
        code, said = run("dd", f"if={dev}", "of=/dev/null", "bs=1M")
        check("so can dd", code == 0, said if code else "")
        check("another disk still mounts", mounts(other + "p1"))
        got.finish(ejected=False)
        check("it can be mounted again straight after", mounts(dev + "p1"))

        p = keeper("LinuxDisk", dev)
        check("another ADI keeps it from mounting", not mounts(dev + "p1"))
        p.kill()
        p.wait()
        check("and once that's killed, it mounts", mounts(dev + "p1"))
    finally:
        for d in (dev, other):
            run("losetup", "--detach", d)


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        if IS_MAC:
            try_mac(folder)
            try_mac_repair(folder)
        if IS_LINUX:
            try_linux(folder)
        if IS_WIN:
            try_windows(folder)
    print("SOME CHECKS FAILED" if failed else "ALL OK")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
