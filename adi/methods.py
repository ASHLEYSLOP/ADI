"""The ways ADI can read a disk, and the order it tries them in.

Each method writes into its own folder and returns an Outcome whose status is a
common.Status: complete, partial (some sectors unreadable) or failed. The worker
tries them in order and stops at the first complete one.
"""

import io
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import threading
import time
from typing import cast

from adi import rawdev
from adi.common import (
    IS_LINUX,
    IS_MAC,
    IS_WIN,
    NO_WINDOW,
    RAW_CD_SECTOR,
    Cancelled,
    Status,
    data_sector,
    find_redumper,
    redumper_root,
    redumper_version,
    resource_root,
    self_command,
    tool_env,
)
from adi.rescue import rescue_copy, write_bad_sector_map

log = logging.getLogger(__name__)


# bad_bytes for a partial copy when how much is missing isn't known. Only flux reads
# use it, and they're only ever ranked against each other.
UNKNOWN_AMOUNT = 1 << 30


class Outcome:
    def __init__(self, status, note="", bad_bytes=0, description=""):
        self.status = status  # a Status
        self.note = note  # short technical detail for the receipt
        self.bad_bytes = bad_bytes  # unreadable bytes, for picking the best partial copy
        self.description = description
        self.dir = None
        self.method = None


class Method:
    id = "method"
    title = "method"

    def available(self, target):
        return True

    def run(self, job, out):
        raise NotImplementedError


def chain_for(target):
    """Every method that can read this disk, best first."""
    if target.kind == "flux":
        # The usual Greaseweazle cable setups: PC drive A or B, or Shugart unit 0 or 1.
        methods: list[Method] = [GreaseweazleRead(d) for d in ("A", "B", "0", "1")]
    else:
        methods = []
        if target.kind == "optical":
            methods.append(Redumper())
            if IS_LINUX:
                methods.append(Cdrdao())
        methods += [RescueCopy("primary"), RescueCopy("alternate")]
        if IS_MAC:
            methods.append(HdiutilCopy())
        if IS_LINUX:
            methods += [Ddrescue(), DdCopy()]
    return [m for m in methods if m.available(target)]


# ---------------------------------------------------------------- running tools


# How long a tool may go without printing anything before it counts as stuck. A drive
# retrying a bad sector can be silent for a long time, so this is generous; each
# method can set its own. All the limits are guesses, still to be checked on real
# drives with damaged disks (see SMOKE_TEST.md).
QUIET_LIMIT = 10 * 60


def run_tool(
    job, cmd, log_path, parse=None, cwd=None, child_writes_log=False, quiet_limit=QUIET_LIMIT
):
    """Runs a command-line tool, keeping its output in `log_path`, and returns its exit code.

    `parse(text)` is called with each line (or progress update) as it arrives.
    Stops the tool and raises Cancelled if the person closes the window. Stops it,
    and says so at the end of the log, if it prints nothing for `quiet_limit` seconds.
    """
    lines_done = threading.Event()
    unreadable: list[str] = []  # lines `parse` choked on
    heard = [time.monotonic()]  # when the tool last printed anything

    def feed(buffer):
        heard[0] = time.monotonic()
        parts = re.split(r"[\r\n]", buffer)
        for part in parts[:-1]:
            if part.strip() and parse:
                try:
                    parse(part)
                except Exception:  # a progress line we can't follow mustn't stop the read
                    if not unreadable:  # once is enough to see what changed
                        log.warning("couldn't follow %s's output: %r", cmd[0], part, exc_info=True)
                    unreadable.append(part)
        return parts[-1]

    if child_writes_log:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=cwd,
            creationflags=NO_WINDOW,
            env=tool_env(cmd[0]),
        )

        def tail():
            pending, pos = "", 0
            while True:
                finished = proc.poll() is not None
                try:
                    with open(log_path, encoding="utf-8", errors="replace") as f:
                        f.seek(pos)
                        chunk = f.read()
                        pos = f.tell()
                except OSError:
                    chunk = ""
                if chunk:
                    pending = feed(pending + chunk)
                elif finished:
                    break
                else:
                    time.sleep(0.3)
            lines_done.set()

        threading.Thread(target=tail, daemon=True).start()
    else:
        logf = open(log_path, "wb")
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=cwd,
            creationflags=NO_WINDOW,
            env=tool_env(cmd[0]),
        )

        def pump():
            pending = ""
            stdout = cast(io.BufferedReader, proc.stdout)  # stdout=PIPE gives a buffered pipe
            while True:
                chunk = stdout.read1(65536)
                if not chunk:
                    break
                logf.write(chunk)
                logf.flush()
                pending = feed(pending + chunk.decode("utf-8", "replace"))
            logf.close()
            lines_done.set()

        threading.Thread(target=pump, daemon=True).start()

    stuck = False
    while proc.poll() is None:
        if job.cancelled():
            stop(proc)
            raise Cancelled()
        if time.monotonic() - heard[0] > quiet_limit:
            stuck = True
            stop(proc)
            break
        time.sleep(0.25)
    lines_done.wait(10)
    if stuck:
        quiet = f"{quiet_limit // 60} minutes" if quiet_limit >= 120 else f"{quiet_limit} seconds"
        log.warning("%s printed nothing for %s, so it was stopped", cmd[0], quiet)
        with open(log_path, "a", encoding="utf-8") as f:  # where the receipt's note comes from
            f.write(
                f"\nADI error: stopped responding (nothing printed for {quiet}), so I stopped it\n"
            )
    return proc.returncode


def stop(proc):
    """Stops a tool: first as Ctrl-C would, then firmly.

    Ctrl-C lets a tool tidy up: Greaseweazle turns the drive motor off and saves the
    tracks it has read. Windows has no Ctrl-C to send to a windowless process, so
    there it's terminated straight away.
    """
    if not IS_WIN:
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(5)
            return
        except subprocess.TimeoutExpired:
            pass
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()  # a process stuck inside the drive may not even die; don't wait for it


def last_lines(path, count=3, pattern=None):
    """The last few (matching) lines of a log, for the receipt."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return ""
    lines = [line.strip() for line in re.split(r"[\r\n]", text) if line.strip()]
    if pattern:
        picked = []
        for i, line in enumerate(lines):
            if re.search(pattern, line, re.I):
                if line.endswith(":") and i + 1 < len(lines):  # gw's "** FATAL ERROR:"
                    line = f"{line} {lines[i + 1]}"  # gives the reason on the next line
                picked.append(line)
        lines = picked or lines
    return " / ".join(lines[-count:])[:500]


def percent_parser(job, regex, scale=100.0):
    def parse(line):
        m = re.search(regex, line)
        if m:
            job.progress(min(float(m.group(1)) / scale, 1.0))

    return parse


# ---------------------------------------------------------------- redumper: CDs and DVDs


def prepare_redumper(work):
    """The redumper to run: the bundled one, or on macOS a copy inside `work`.

    macOS blocks redumper's drive access when it runs from a privacy-protected
    folder (Downloads, Desktop, Documents), where this app may well be, so on a
    Mac we run a copy. In the built app, PyInstaller moves redumper's libraries
    (libc++ and friends) to the app's top folder and points redumper there, so the
    copy keeps that layout: <work>/_tools/vendor/redumper/... with the libraries
    in <work>/_tools. Run from source, redumper finds them in its own lib/ folder.
    """
    exe = find_redumper()
    if not IS_MAC or exe is None:
        return exe
    root, tools = resource_root(), os.path.join(work, "_tools")
    dest = os.path.join(tools, os.path.relpath(redumper_root(), root))
    shutil.copytree(redumper_root(), dest, dirs_exist_ok=True)
    lib = os.path.join(redumper_root(), "lib")
    for name in os.listdir(lib) if os.path.isdir(lib) else []:
        moved = os.path.join(root, name)
        if os.path.isfile(moved):
            shutil.copy2(moved, os.path.join(tools, name))
    copied = os.path.join(dest, os.path.relpath(exe, redumper_root()))
    os.chmod(copied, os.stat(copied).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return copied


class Redumper(Method):
    """redumper: the dumper redump.org uses. BIN/CUE with every track and session."""

    id = "redumper"
    title = "redumper"
    quiet_limit = 20 * 60  # a guess: the drive's own retries on a scratched CD take minutes

    def available(self, target):
        return target.kind == "optical" and find_redumper() is not None

    def run(self, job, out):
        exe = prepare_redumper(job.work)
        base = job.base
        image = [f"--image-path={out}", f"--image-name={base}"]
        drive = self._drive(job.target)
        drive_opt = [f"--drive={drive}"] if drive else []
        parse = self._parser(job)

        log = job.log_path("redumper-disc")
        rc = run_tool(
            job,
            [exe, "disc", "--retries=20", *drive_opt, *image],
            log,
            parse,
            cwd=out,
            quiet_limit=self.quiet_limit,
        )
        if rc == 0 and self._has_image(out, base):
            return Outcome(Status.COMPLETE, description=self._describe(out, base))
        note = last_lines(log, 2, r"error|warning")

        if self._has_dump(out, base):
            # The dump finished with errors: go over the bad parts again, then split.
            job.progress(None, stubborn=True)
            refine_log = job.log_path("redumper-refine")
            run_tool(
                job,
                [exe, "refine", "--retries=20", *drive_opt, *image],
                refine_log,
                parse,
                cwd=out,
                quiet_limit=self.quiet_limit,
            )
            rc = run_tool(job, [exe, "split", *image], job.log_path("redumper-split"), cwd=out)
            if rc == 0 and self._has_image(out, base):
                return Outcome(Status.COMPLETE, description=self._describe(out, base))
            run_tool(
                job,
                [exe, "split", "--force-split", *image],
                job.log_path("redumper-force-split"),
                cwd=out,
            )
            if self._has_image(out, base):
                # refine re-reads the bad parts, so its count is the up-to-date one.
                samples = self._error_samples(refine_log)
                if samples is None:
                    samples = self._error_samples(log)
                # A CD audio sample is 4 bytes (16-bit stereo); with no count, say one sector.
                bad = (samples or 0) * 4 or RAW_CD_SECTOR
                return Outcome(
                    Status.PARTIAL,
                    bad_bytes=bad,
                    note=note,
                    description=self._describe(out, base)
                    + "; some sectors had read errors (split with --force-split)",
                )
        return Outcome(Status.FAILED, note=note or f"redumper exited with code {rc}")

    @staticmethod
    def _drive(target):
        if IS_LINUX:
            # redumper wants the SCSI generic node (/dev/sgN) for a CD drive.
            name = os.path.basename(target.id)
            sg = f"/sys/class/block/{name}/device/scsi_generic"
            try:
                return "/dev/" + sorted(os.listdir(sg))[0]
            except (OSError, IndexError):
                return target.id
        return target.id  # "disk4" on macOS, "E:" on Windows

    # redumper reports read errors in two places, and these read each. Neither format has
    # been checked against a log from a real damaged disc yet (see SMOKE_TEST.md):
    # - its progress line, e.g. "[ 45%] LBA: 1234/330000, errors: { SCSI: 0, C2: 12 }"
    PROGRESS_ERRORS = re.compile(r"(?:SCSIs?|C2s?|EDC): (\d+)")
    # - the summary when it finishes, e.g. "  C2: 4816 samples", one line per kind
    SUMMARY_ERRORS = re.compile(r"^\s*(?:SCSI|C2): (\d+) samples", re.M)

    def _parser(self, job):
        def parse(line):
            m = re.search(r"\[\s*(\d+)%\]", line)
            errors = sum(int(x) for x in self.PROGRESS_ERRORS.findall(line))
            if m:
                job.progress(int(m.group(1)) / 100, stubborn=errors > 0)

        return parse

    @staticmethod
    def _has_image(out, base):
        cue, iso = os.path.join(out, base + ".cue"), os.path.join(out, base + ".iso")
        return (os.path.exists(cue) and any(f.endswith(".bin") for f in os.listdir(out))) or (
            os.path.exists(iso) and os.path.getsize(iso) > 0
        )

    @staticmethod
    def _has_dump(out, base):
        return any(
            f.startswith(base) and f.endswith((".scram", ".state", ".iso")) for f in os.listdir(out)
        )

    @classmethod
    def _error_samples(cls, log):
        """The unreadable samples in a redumper log's last summary, or None if it has none."""
        try:
            with open(log, encoding="utf-8", errors="replace") as f:
                counts = cls.SUMMARY_ERRORS.findall(f.read())
        except OSError:
            return None
        return sum(int(x) for x in counts[-2:]) if counts else None  # the last SCSI and C2

    @staticmethod
    def _describe(out, base):
        version = f"redumper {redumper_version()}"
        cue = os.path.join(out, base + ".cue")
        if os.path.exists(cue):
            with open(cue, encoding="utf-8", errors="replace") as f:
                tracks = re.findall(r"TRACK \d+ (\S+)", f.read())
            audio = sum(1 for t in tracks if t == "AUDIO")
            what = f"BIN/CUE, {len(tracks)} track{'s' if len(tracks) != 1 else ''}"
            if audio:
                what += f" ({audio} audio)"
            return f"{what}, made with {version}"
        return f"ISO, made with {version}"


# ---------------------------------------------------------------- ADI's own copier


class RescueCopy(Method):
    """Reads every sector straight off the device, retrying bad ones."""

    def __init__(self, variant="primary"):
        self.variant = variant
        self.id = "rescue" if variant == "primary" else "rescue-alt"
        self.title = (
            "built-in sector copy"
            if variant == "primary"
            else "built-in sector copy (second device path)"
        )

    def available(self, target):
        return (
            target.kind in ("optical", "removable")
            and rawdev.device_path(target, self.variant) is not None
        )

    def run(self, job, out):
        path = rawdev.device_path(job.target, self.variant)
        optical = job.target.kind == "optical"
        dev = rawdev.open_device(path, job.target.kind)
        # A drive that hands out whole raw CD sectors gives a BIN, not an ISO.
        if not optical:
            ext, kind = ".img", "raw sector image"
        elif dev.sector_size == RAW_CD_SECTOR:
            ext, kind = ".bin", "raw CD sectors (BIN)"
        else:
            ext, kind = ".iso", "ISO (data only)"
        image = os.path.join(out, job.base + ext)
        try:
            result = rescue_copy(
                dev,
                image,
                on_progress=lambda f, s: job.progress(f, stubborn=s),
                check_cancel=job.check_cancel,
                retries=2 if optical else 3,
            )
        finally:
            dev.close()
        desc = (
            f"{kind}: {result.sectors:,} sectors of {result.sector_size} bytes "
            f"read from {path} by ADI's own copier"
        )
        if result.nothing_read:
            os.remove(image)
            return Outcome(Status.FAILED, note=f"no sector of {path} could be read")
        if result.bad:
            write_bad_sector_map(
                os.path.join(out, job.base + " unreadable sectors.txt"), result, path
            )
            return Outcome(
                Status.PARTIAL,
                bad_bytes=result.bad_bytes,
                description=desc,
                note=f"{len(result.bad):,} unreadable sectors, filled with zeros",
            )
        return Outcome(Status.COMPLETE, description=desc)


# ---------------------------------------------------------------- macOS: hdiutil


class HdiutilCopy(Method):
    id = "hdiutil"
    title = "macOS hdiutil"

    def available(self, target):
        return (
            IS_MAC
            and target.kind in ("optical", "removable")
            and shutil.which("hdiutil") is not None
        )

    def run(self, job, out):
        stem = os.path.join(out, job.base)
        log = job.log_path("hdiutil")
        rc = run_tool(
            job,
            [
                "hdiutil",
                "create",
                "-puppetstrings",
                "-srcdevice",
                f"/dev/{job.target.id}",
                "-format",
                "UDTO",
                "-o",
                stem,
            ],
            log,
            percent_parser(job, r"PERCENT:([\d.]+)"),
        )
        cdr = stem + ".cdr"
        if rc == 0 and os.path.exists(cdr):
            ext = ".iso" if job.target.kind == "optical" else ".img"
            os.replace(cdr, stem + ext)
            return Outcome(
                Status.COMPLETE,
                description="raw sector image made with macOS hdiutil (UDTO format)",
            )
        if os.path.exists(cdr):
            os.remove(cdr)
        return Outcome(Status.FAILED, note=last_lines(log, 2) or f"hdiutil exited with code {rc}")


# ---------------------------------------------------------------- Linux tools


class Cdrdao(Method):
    id = "cdrdao"
    title = "cdrdao"

    def available(self, target):
        return IS_LINUX and target.kind == "optical" and shutil.which("cdrdao") is not None

    def run(self, job, out):
        stem = os.path.join(out, job.base)
        log = job.log_path("cdrdao")
        rc = run_tool(
            job,
            [
                "cdrdao",
                "read-cd",
                "--read-raw",
                "--device",
                job.target.id,
                "--datafile",
                stem + ".bin",
                stem + ".toc",
            ],
            log,
        )
        if rc == 0 and os.path.exists(stem + ".bin"):
            if shutil.which("toc2cue"):
                run_tool(job, ["toc2cue", stem + ".toc", stem + ".cue"], job.log_path("toc2cue"))
            return Outcome(Status.COMPLETE, description="BIN/TOC made with cdrdao (raw mode)")
        return Outcome(
            Status.FAILED, note=last_lines(log, 2, r"error") or f"cdrdao exited with code {rc}"
        )


class Ddrescue(Method):
    id = "ddrescue"
    title = "GNU ddrescue"

    def available(self, target):
        return IS_LINUX and shutil.which("ddrescue") is not None

    def run(self, job, out):
        optical = job.target.kind == "optical"
        image = os.path.join(out, job.base + (".iso" if optical else ".img"))
        mapfile = os.path.join(out, job.base + " ddrescue map.txt")
        rc = run_tool(
            job,
            [
                "ddrescue",
                "-r3",
                "-b",
                str(data_sector(job.target.kind)),
                job.target.id,
                image,
                mapfile,
            ],
            job.log_path("ddrescue"),
            percent_parser(job, r"pct rescued:\s*([\d.]+)%"),
        )
        bad = _ddrescue_bad_bytes(mapfile)
        if rc == 0 and os.path.exists(image) and bad == 0:
            return Outcome(Status.COMPLETE, description="raw sector image made with GNU ddrescue")
        if os.path.exists(image) and os.path.getsize(image) > 0 and bad is not None:
            return Outcome(
                Status.PARTIAL,
                bad_bytes=bad or 1,
                description="raw sector image made with GNU ddrescue",
                note=f"{bad:,} bytes unreadable (see the map file)",
            )
        return Outcome(Status.FAILED, note=f"ddrescue exited with code {rc}")


def _ddrescue_bad_bytes(mapfile):
    try:
        with open(mapfile, encoding="utf-8", errors="replace") as f:
            lines = [line.split() for line in f if line.strip() and not line.startswith("#")]
    except OSError:
        return None
    bad = 0
    for parts in lines[1:]:  # the first line is the current position
        if len(parts) >= 3 and parts[2] != "+":
            bad += int(parts[1], 0)
    return bad


class DdCopy(Method):
    id = "dd"
    title = "dd"

    def available(self, target):
        return IS_LINUX and shutil.which("dd") is not None

    def run(self, job, out):
        optical = job.target.kind == "optical"
        image = os.path.join(out, job.base + (".iso" if optical else ".img"))
        log = job.log_path("dd")
        size = job.target.size or 1
        rc = run_tool(
            job,
            [
                "dd",
                f"if={job.target.id}",
                f"of={image}",
                f"bs={data_sector(job.target.kind)}",
                "conv=noerror,sync",
                "status=progress",
            ],
            log,
            percent_parser(job, r"^(\d+) bytes", scale=size),
        )
        errors = 0
        try:
            with open(log, encoding="utf-8", errors="replace") as f:
                errors = f.read().count("error reading")
        except OSError:
            pass
        if not os.path.exists(image) or os.path.getsize(image) == 0:
            return Outcome(Status.FAILED, note=last_lines(log, 2) or f"dd exited with code {rc}")
        if rc == 0 and errors == 0:
            return Outcome(Status.COMPLETE, description="raw sector image made with dd")
        return Outcome(
            Status.PARTIAL,
            bad_bytes=max(errors, 1) * data_sector(job.target.kind),
            description="raw sector image made with dd (conv=noerror,sync)",
            note=f"{errors} read errors, filled with zeros",
        )


# ---------------------------------------------------------------- Greaseweazle: flux


def gw_versions(log_path):
    """The Greaseweazle software and hardware, from the "ADI:" lines main.py adds to gw's
    log: "Greaseweazle host tools 1.23; Greaseweazle V4.1, firmware 1.6"."""
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            found = [line[4:].strip() for line in f if line.startswith("ADI: Greaseweazle")]
    except OSError:
        return ""
    return "; ".join(dict.fromkeys(found))  # once each, in order


class GreaseweazleRead(Method):
    """A raw magnetic flux read through a Greaseweazle: every bit, any format."""

    # gw prints a line per track, about one a second. Much longer than this (a guess,
    # see QUIET_LIMIT) and the Greaseweazle has stopped answering: gw waits on its
    # serial port with no timeout.
    quiet_limit = 2 * 60
    # Which tracks to read: gw's own default for a PC drive, said out loud so the
    # description and the progress bar follow from it.
    cylinders = 82  # 80 tracks, and 2 more that some disks use
    heads = 2

    def __init__(self, drive):
        self.drive = drive
        self.id = f"greaseweazle-{drive}"
        self.title = f"Greaseweazle, drive {drive}"

    def available(self, target):
        return target.kind == "flux"

    def run(self, job, out):
        scp = os.path.join(out, job.base + ".scp")
        log = os.path.join(out, job.base + " greaseweazle log.txt")
        cmd = self_command(
            "--gw",
            log,
            "read",
            "--device",
            job.target.id,
            "--drive",
            self.drive,
            "--revs",
            "3",
            "--tracks",
            f"c=0-{self.cylinders - 1}:h=0-{self.heads - 1}",
            scp,
        )
        tracks = self.cylinders * self.heads

        def parse(line):  # gw prints "T<cylinder>.<head>: ..." as it reads each track
            m = re.match(r"T(\d+)\.(\d+)", line)
            if m:
                done = int(m.group(1)) * self.heads + int(m.group(2)) + 1
                job.progress(min(done / tracks, 1.0))

        rc = run_tool(job, cmd, log, parse, child_writes_log=True, quiet_limit=self.quiet_limit)
        note = last_lines(log, 2, r"error|fatal|fail")
        sides = "both sides" if self.heads == 2 else "one side"
        desc = (
            "raw flux, SuperCard Pro (.scp) format, 3 revolutions per track, "
            f"cylinders 0-{self.cylinders - 1}, {sides}, Greaseweazle drive {self.drive}"
        )
        versions = gw_versions(log)
        if versions:
            desc += f" ({versions})"
        if rc == 0 and os.path.exists(scp) and os.path.getsize(scp) > 0:
            return Outcome(Status.COMPLETE, description=desc)
        if os.path.exists(scp) and os.path.getsize(scp) > 0:
            return Outcome(Status.PARTIAL, bad_bytes=UNKNOWN_AMOUNT, description=desc, note=note)
        return Outcome(Status.FAILED, note=note or f"gw exited with code {rc}")
