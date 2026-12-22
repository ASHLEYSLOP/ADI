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

from adi import floppy, rawdev
from adi.common import (
    IS_LINUX,
    IS_MAC,
    IS_WIN,
    NO_WINDOW,
    RAW_CD_SECTOR,
    STOP_ON_INPUT,
    Cancelled,
    Status,
    TimeLimit,
    data_sector,
    find_redumper,
    how_long,
    human_size,
    redumper_root,
    redumper_version,
    resource_root,
    self_command,
    tool_env,
)
from adi.rescue import RescueResult, rescue_copy, write_bad_sector_map

log = logging.getLogger(__name__)


# bad_bytes for a partial copy when how much is missing isn't known: a flux read cut
# short, or a method stopped that can't tell. It ranks below any copy that can.
UNKNOWN_AMOUNT = 1 << 30


class Outcome:
    def __init__(self, status, note="", bad_bytes=0, description="", missing=""):
        self.status = status  # a Status
        self.note = note  # short technical detail for the receipt
        self.bad_bytes = bad_bytes  # unreadable bytes, for picking the best partial copy
        self.description = description
        self.missing = missing  # what this copy lacks, in words, when that's known
        # The method was stopped partway: Stop, the disk went away, or the time limit.
        self.stopped = False
        self.skipped = False  # not run: it couldn't have done better than an earlier copy
        # A copy of only a CD's data track, of a disc known to have more (audio tracks,
        # more tracks or sessions): every copy that has them outranks it.
        self.lacks_tracks = False
        self.decoded = None  # for a flux image, how much of it decodes (adi.floppy.check)
        self.dir = None
        self.method = None


class Method:
    id = "method"
    title = "method"
    # True for a method that reads a CD the way the system hands it out: its data
    # track only. That's all of a data-only CD or a DVD, but not of one with audio
    # tracks or more sessions (see disc.py). copies_only_data_track() applies it.
    data_track_only = False

    def available(self, target):
        return True

    def copies_only_data_track(self, target):
        """True if this method's copy of `target` can hold only a CD's data track."""
        return self.data_track_only and target.kind == "optical"

    def run(self, job, out):
        raise NotImplementedError

    def stopped(self, job, out):
        """What this method had read when it was stopped partway (by Stop, the disk going
        away or the time limit), as an Outcome, or None if it had read nothing worth
        keeping.

        Its files stay where they are. This keeps anything that isn't a log, without
        knowing how much is missing; a method that can tell says so instead.
        """
        wrote = any(
            os.path.getsize(os.path.join(dirpath, n)) > 0
            for dirpath, _, names in os.walk(out)
            for n in names
            if not n.endswith((".txt", ".log"))
        )
        if not wrote:
            return None
        return Outcome(
            Status.PARTIAL,
            bad_bytes=UNKNOWN_AMOUNT,
            description=f"what {self.title} had written when it was stopped",
        )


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
    job,
    cmd,
    log_path,
    parse=None,
    cwd=None,
    child_writes_log=False,
    quiet_limit=QUIET_LIMIT,
    stops_on_input=False,
    limited=True,
):
    """Runs a command-line tool, keeping its output in `log_path`, and returns its exit code.

    `parse(text)` is called with each line (or progress update) as it arrives.
    Stops the tool and raises Cancelled if the person closes the window, or TimeLimit if
    the job's time for retries is up (unless `limited` is False, for a tool that only works
    on what's been read). Stops it, and says so at the end of the log, if it prints nothing
    for `quiet_limit` seconds.
    `stops_on_input`: the tool is ADI's --gw role, which can be stopped on Windows by
    writing to it (see stop).
    """
    lines_done = threading.Event()
    unreadable: list[str] = []  # lines `parse` choked on
    heard = [time.monotonic()]  # when the tool last printed anything
    env, stdin = tool_env(cmd[0]), subprocess.DEVNULL
    if stops_on_input:
        env, stdin = {**(os.environ if env is None else env), STOP_ON_INPUT: "1"}, subprocess.PIPE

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
            stdin=stdin,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=cwd,
            creationflags=NO_WINDOW,
            env=env,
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
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=cwd,
            creationflags=NO_WINDOW,
            env=env,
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

    stuck = out_of_time = False
    while proc.poll() is None:
        if job.cancelled():
            stop(proc)
            raise Cancelled()
        try:
            if limited:
                job.retries.check()
        except TimeLimit:
            out_of_time = True
            stop(proc)
            break
        if time.monotonic() - heard[0] > quiet_limit:
            stuck = True
            stop(proc)
            break
        time.sleep(0.25)
    if proc.stdin:
        proc.stdin.close()
    lines_done.wait(10)
    if out_of_time:  # its log is whole now, with what it says when it's stopped
        log.info("the time for retries is up, so %s was stopped", cmd[0])
        raise TimeLimit()
    if stuck:
        quiet = how_long(quiet_limit)
        log.warning("%s printed nothing for %s, so it was stopped", cmd[0], quiet)
        with open(log_path, "a", encoding="utf-8") as f:  # where the receipt's note comes from
            f.write(
                f"\nADI error: stopped responding (nothing printed for {quiet}), so I stopped it\n"
            )
    return proc.returncode


def stop(proc):
    """Stops a tool: first as Ctrl-C would, then firmly.

    Ctrl-C lets a tool tidy up: Greaseweazle turns the drive motor off and saves the
    tracks it has read. Windows has no Ctrl-C to send to a program without a window,
    so there ADI's --gw role is sent a line instead, which it takes as Ctrl-C
    (main.stop_on_input), and any other tool is ended straight away. That Ctrl-C
    only lands when gw's Python runs again, so a gw stuck waiting on its serial port
    (it sets no timeout) is ended outright after 5 s, and its tracks are lost.
    """
    asked = True
    if not IS_WIN:
        proc.send_signal(signal.SIGINT)
    elif proc.stdin and not proc.stdin.closed:
        try:
            proc.stdin.write(b"stop\n")
            proc.stdin.close()
        except OSError:  # it has just ended
            pass
    else:
        asked = False
    if asked:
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
        out_of_time = False

        log = job.log_path("redumper-disc")
        try:
            rc = run_tool(
                job,
                [exe, "disc", "--retries=20", *drive_opt, *image],
                log,
                parse,
                cwd=out,
                quiet_limit=self.quiet_limit,
            )
        except TimeLimit:  # it was going over the bad parts, so the rest has been read
            rc, out_of_time = None, True
        if rc == 0 and self._has_image(out, base):
            return Outcome(Status.COMPLETE, description=self._describe(out, base))
        note = last_lines(log, 2, r"error|warning")

        if self._has_dump(out, base):
            # The dump finished with errors: go over the bad parts again, then split.
            job.progress(None, stubborn=True)
            refine_log = job.log_path("redumper-refine")
            try:
                if not out_of_time:
                    job.retries.start()
                    run_tool(
                        job,
                        [exe, "refine", "--retries=20", *drive_opt, *image],
                        refine_log,
                        parse,
                        cwd=out,
                        quiet_limit=self.quiet_limit,
                    )
            except TimeLimit:
                out_of_time = True
            if not out_of_time:  # or parts are still unread, and only a forced split works
                rc = run_tool(
                    job,
                    [exe, "split", *image],
                    job.log_path("redumper-split"),
                    cwd=out,
                    limited=False,
                )
                if rc == 0 and self._has_image(out, base):
                    return Outcome(Status.COMPLETE, description=self._describe(out, base))
            run_tool(
                job,
                [exe, "split", "--force-split", *image],
                job.log_path("redumper-force-split"),
                cwd=out,
                limited=False,
            )
            if self._has_image(out, base):
                return Outcome(
                    Status.PARTIAL,
                    # With no count, say one sector.
                    bad_bytes=self._unread(log, refine_log) or RAW_CD_SECTOR,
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

    # redumper reports read errors in two places, and these read each, going by the source
    # of the version ADI bundles (cd/cd_dump.ixx and dvd/dvd_dump.ixx in b778). Neither
    # has been checked against a log from a real damaged disc yet (see SMOKE_TEST.md):
    # - its progress line, e.g. "[ 45%] LBA: 1234/330000, errors: { SCSIs: 0, C2s: 12 }"
    PROGRESS_ERRORS = re.compile(r"(?:SCSIs?|C2s?|EDC): (\d+)")
    # Before each step it prints "*** REFINE (time check: 812s)", say; that's the step that
    # goes over the bad parts again.
    STEP = re.compile(r"\*\*\* (\w+)")
    # - a summary after each pass: "media errors:" after the first, what didn't read, and
    #   "correction statistics:" after going over the bad parts, how much of that was got
    #   back. Then a line per kind: "  C2: 4816 samples" for a CD, "  SCSI: 3" (sectors)
    #   for a DVD.
    SUMMARY = re.compile(
        r"^(?P<what>media errors|correction statistics):"
        r"|^[ \t]*(?:SCSI|C2|EDC): (?P<count>\d+)(?P<samples> samples)?[ \t]*\r?$",
        re.M,
    )

    def _parser(self, job):
        def parse(line):
            step = self.STEP.match(line)
            if step and step[1] == "REFINE":
                job.retries.start()
            elif step:
                job.retries.stop()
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
    def _unread(cls, *logs):
        """How many bytes redumper couldn't read, from its logs in order: what didn't read
        the first time, less what each later pass got back. 0 if they don't say."""
        unread, sign = 0, 0
        for path in logs:
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            for m in cls.SUMMARY.finditer(text):
                if m["what"]:
                    sign = 1 if m["what"] == "media errors" else -1
                    unread = 0 if sign == 1 else unread
                else:  # a CD's sample is 4 bytes (16-bit stereo)
                    each = 4 if m["samples"] else data_sector("optical")
                    unread += sign * int(m["count"]) * each
        return max(0, unread)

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


# ---------------------------------------------------------------- ADI's copier


class RescueCopy(Method):
    """Reads every sector straight off the device, retrying bad ones."""

    data_track_only = True

    def __init__(self, variant="primary"):
        self.variant = variant
        self.id = "rescue" if variant == "primary" else "rescue-alt"
        self.title = "ADI's copier" if variant == "primary" else "ADI's copier (second device path)"
        self.copied = RescueResult()  # what's been read, kept up to date while copying
        self.outside = 0  # bytes of the disk that aren't in what's being read (_judge)
        self.path = self.image = self.kind = ""

    def available(self, target):
        return (
            target.kind in ("optical", "removable")
            and rawdev.device_path(target, self.variant) is not None
        )

    def run(self, job, out):
        self.path = rawdev.device_path(job.target, self.variant)
        optical = job.target.kind == "optical"

        def check():
            job.check_cancel()
            job.retries.check()

        dev = rawdev.open_device(self.path, job.target.kind)
        self.outside = 0 if optical else max(0, dev.disk_size - dev.size)
        # A drive that hands out whole raw CD sectors gives a BIN, not an ISO.
        if not optical:
            ext, self.kind = ".img", "raw sector image"
        elif dev.sector_size == RAW_CD_SECTOR:
            ext, self.kind = ".bin", "raw CD sectors (BIN)"
        else:
            ext, self.kind = ".iso", "ISO (data only)"
        self.image = os.path.join(out, job.base + ext)
        try:
            rescue_copy(
                dev,
                self.image,
                on_progress=lambda f, s: job.progress(f, stubborn=s),
                check_cancel=check,
                retries=2 if optical else 3,
                result=self.copied,
                on_retry=job.retries.start,
            )
        finally:
            dev.close()
        result = self.copied
        if result.nothing_read:
            os.remove(self.image)
            return Outcome(Status.FAILED, note=f"no sector of {self.path} could be read")
        if result.bad:
            self._write_map(job, out)
            return self._judge(
                Outcome(
                    Status.PARTIAL,
                    bad_bytes=result.bad_bytes,
                    description=self._description(),
                    note=f"{len(result.bad):,} unreadable sectors, filled with zeros",
                )
            )
        return self._judge(Outcome(Status.COMPLETE, description=self._description()))

    def _judge(self, outcome):
        """A copy of one partition isn't a copy of the disk. On Windows ADI may read a
        drive letter (E:), which is only the disk's partition if it has a partition
        table. Then the copy is incomplete, however well it read, and says so."""
        if not self.outside:
            return outcome
        letter = self.path.rsplit("\\", 1)[-1]
        only = (
            f"This is only the disk's {letter} partition. The rest of the disk "
            f"(about {human_size(self.outside)}, with its partition table) isn't in it."
        )
        if outcome.missing:  # stopped partway
            outcome.missing = f"{only} {outcome.missing}"
        elif outcome.status == Status.PARTIAL:
            outcome.missing = (
                f"{only} About {human_size(outcome.bad_bytes)} of the partition couldn't be "
                "read either; those parts are filled with zeros."
            )
        else:
            outcome.missing = only
        outcome.status = Status.PARTIAL
        outcome.bad_bytes += self.outside
        return outcome

    def stopped(self, job, out):
        result = self.copied
        if not os.path.exists(self.image) or not result.sectors or result.nothing_read:
            if os.path.exists(self.image):
                os.remove(self.image)  # all zeros
            return None
        if result.bad:
            self._write_map(job, out)
        if result.untried:
            stop = result.sectors - result.untried
            missing = (
                f"It was stopped at sector {stop:,} of {result.sectors:,}, so nothing "
                "from there on was read"
            )
            if result.bad:
                missing += f", and {len(result.bad):,} sectors before it couldn't be"
            missing += ". All of that is filled with zeros."
        else:
            missing = (
                f"{len(result.bad):,} sectors couldn't be read (it was stopped while trying "
                "them again). They're filled with zeros."
            )
        return self._judge(
            Outcome(
                Status.PARTIAL,
                bad_bytes=result.bad_bytes,
                description=self._description(),
                missing=missing,
            )
        )

    def _description(self):
        r = self.copied
        return (
            f"{self.kind}: {r.sectors:,} sectors of {r.sector_size} bytes "
            f"read from {self.path} by ADI's copier"
        )

    def _write_map(self, job, out):
        path = os.path.join(out, job.base + " unreadable sectors.txt")
        write_bad_sector_map(path, self.copied, self.path)


# ---------------------------------------------------------------- macOS: hdiutil


class HdiutilCopy(Method):
    id = "hdiutil"
    title = "macOS hdiutil"
    data_track_only = True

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
    data_track_only = True

    def available(self, target):
        return IS_LINUX and shutil.which("ddrescue") is not None

    def run(self, job, out):
        optical = job.target.kind == "optical"
        image = os.path.join(out, job.base + (".iso" if optical else ".img"))
        mapfile = os.path.join(out, job.base + " ddrescue map.txt")
        percent = percent_parser(job, r"pct rescued:\s*([\d.]+)%")

        def parse(line):
            # Trimming and scraping come first: they try each sector near a bad one once.
            if re.match(r"\s*Retrying", line):
                job.retries.start()
            percent(line)

        try:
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
                parse,
            )
        except TimeLimit:  # it saves its map when it's stopped, so what's missing is known
            rc = None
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
    data_track_only = True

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
    # A 40-track 5¼-inch disk (PC 360 KB, Apple II, C64…) read in an 80-track drive,
    # when the window's "40-track" box is ticked: its tracks are twice as far apart,
    # so gw reads every other one ("step=2"), saving them as cylinders 0-39.
    FORTY_TRACK = 40

    def __init__(self, drive):
        self.drive = drive
        self.id = f"greaseweazle-{drive}"
        self.title = f"Greaseweazle, drive {drive}"
        self.reached = None  # (cylinder, head) of the last track gw said it read
        self.forty = False  # reading a 40-track disk

    def available(self, target):
        return target.kind == "flux"

    def run(self, job, out):
        self.forty = bool(job.target.extra.get("forty_track"))
        cylinders = self.FORTY_TRACK if self.forty else self.cylinders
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
            f"c=0-{cylinders - 1}:h=0-{self.heads - 1}" + (":step=2" if self.forty else ""),
            scp,
        )
        tracks = cylinders * self.heads

        def parse(line):  # gw prints "T<cylinder>.<head>: ..." as it reads each track
            m = re.match(r"T(\d+)\.(\d+)", line)
            if m:
                self.reached = int(m.group(1)), int(m.group(2))
                done = self.reached[0] * self.heads + self.reached[1] + 1
                job.progress(min(done / tracks, 1.0))

        rc = run_tool(
            job,
            cmd,
            log,
            parse,
            child_writes_log=True,
            quiet_limit=self.quiet_limit,
            stops_on_input=True,
        )
        note = last_lines(log, 2, r"error|fatal|fail")
        desc = self._description(log)
        if not os.path.exists(scp) or os.path.getsize(scp) == 0:
            return Outcome(Status.FAILED, note=note or f"gw exited with code {rc}")
        if rc == 0:
            outcome = Outcome(Status.COMPLETE, description=desc)
        else:
            outcome = Outcome(Status.PARTIAL, bad_bytes=UNKNOWN_AMOUNT, description=desc, note=note)
        outcome.decoded = floppy.check(
            scp,
            lambda f: job.send_status(f"Checking what was read… {int(f * 100)}%", f),
            job.cancelled,  # Stop ends the check, and keeps what was read as it is
            forty_track=self.forty,
        )
        return outcome

    def stopped(self, job, out):
        # Stopped with Ctrl-C, gw saves the tracks it has read (on Windows the Ctrl-C
        # goes through its stdin: see stop() and main.stop_on_input). Ended outright,
        # or after an error of its own, gw deletes the file, so there's nothing.
        scp = os.path.join(out, job.base + ".scp")
        if not os.path.exists(scp) or os.path.getsize(scp) == 0:
            return None
        if self.reached:
            missing = "Every track after cylinder {}, side {}.".format(*self.reached)
        else:
            missing = "Which tracks were read isn't known."
        log = os.path.join(out, job.base + " greaseweazle log.txt")
        return Outcome(
            Status.PARTIAL,
            bad_bytes=UNKNOWN_AMOUNT,
            description=self._description(log),
            missing=missing,
        )

    def _description(self, log):
        sides = "both sides" if self.heads == 2 else "one side"
        if self.forty:
            where = (
                f"cylinders 0-{self.FORTY_TRACK - 1} of a 40-track disk "
                "(every other track of an 80-track drive)"
            )
        else:
            where = f"cylinders 0-{self.cylinders - 1}"
        desc = (
            "raw flux, SuperCard Pro (.scp) format, 3 revolutions per track, "
            f"{where}, {sides}, Greaseweazle drive {self.drive}"
        )
        versions = gw_versions(log)
        return f"{desc} ({versions})" if versions else desc
