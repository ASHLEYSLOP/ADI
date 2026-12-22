"""The imaging process. The window starts it (with admin rights where needed).

It talks to the window over a local socket: it sends progress and the result,
and stops if the window says "cancel" or goes away. Everything it writes goes
into a fresh private folder it creates itself; the window then moves the
finished folder into Downloads as the signed-in person. So the part running
with admin rights never writes anywhere else.
"""

import argparse
import datetime
import json
import logging
import os
import queue
import re
import shutil
import socket
import tempfile
import threading
import time
import traceback

from adi import access, devices, disc, logs
from adi.common import (
    APP_NAME,
    IS_WIN,
    VERSION,
    Cancelled,
    DiskGone,
    Status,
    Target,
    TimeLimit,
    UserError,
    default_base,
    how_long,
    human_size,
    os_description,
    safe_name,
    stamp,
    work_parent,
)
from adi.methods import Outcome, chain_for
from adi.receipt import RECEIPT_NAME, write_receipt
from adi.rescue import RETRY_LIMIT, RetryClock

log = logging.getLogger(__name__)


class Link:
    """The socket back to the window."""

    def __init__(self, port, token):
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.answers: queue.Queue[dict] = queue.Queue()  # to a question (Job.ask_busy)
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=15)
        self.sock.settimeout(None)
        self.send({"type": "hello", "token": token, "pid": os.getpid()})
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self):
        try:
            for line in self.sock.makefile("r", encoding="utf-8"):
                msg = json.loads(line)
                if msg.get("type") == "cancel":
                    self.cancel.set()
                elif msg.get("type") == "answer":
                    self.answers.put(msg)
        except (OSError, ValueError):
            pass
        self.cancel.set()  # the window went away

    def send(self, msg):
        data = (json.dumps(msg) + "\n").encode()
        with self.lock:
            try:
                self.sock.sendall(data)
            except OSError:
                self.cancel.set()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


ESTIMATE_AFTER = 30  # seconds of reading before guessing how long is left


def time_left_words(seconds):
    """About how long is left, in words. The longer it is, the rounder, so it doesn't
    keep changing: to the minute under 10 minutes, then to 5, then to 10."""
    minutes = seconds / 60
    if minutes < 1:
        return "less than a minute left"
    step = 1 if minutes < 10 else 5 if minutes < 60 else 10
    hours, mins = divmod(max(1, step * round(minutes / step)), 60)
    said = []
    if hours:
        said.append("1 hour" if hours == 1 else f"{hours} hours")
    if mins:
        said.append("1 minute" if mins == 1 else f"{mins} minutes")
    return f"about {' '.join(said)} left"


class Job:
    """What a method needs while it runs: the disk, the folders, and the progress line."""

    def __init__(self, target, link, work, base, dev_fail=()):
        self.target, self.link, self.work, self.base = target, link, work, base
        self.attempt = 0
        self.attempts: list[Outcome] = []  # every method's outcome so far, in order
        self.dev_fail = set(dev_fail)
        self.logs = os.path.join(work, "_logs")
        os.makedirs(self.logs, exist_ok=True)
        self._last = (None, 0.0)
        # For the time left: which attempt, when and how far along it began, how far now.
        self._pace: tuple[int | None, float, float, float] = (None, 0.0, 0.0, 0.0)
        self._system_layout: disc.Layout | None | bool = False  # False: not asked yet
        self.access = ""  # how ADI got the disk to itself, for the receipt
        self.retries = RetryClock()  # the time spent on parts that won't read
        self._questions = 0

    def beyond_data_track(self):
        """What a CD has beyond its data track, in words, or "" if nothing or unknown.

        From a .cue an earlier method (redumper) made, or else from the system."""
        for a in self.attempts:
            if not a.dir or not os.path.isdir(a.dir):
                continue
            for name in sorted(os.listdir(a.dir)):
                if name.endswith(".cue"):
                    with open(os.path.join(a.dir, name), encoding="utf-8", errors="replace") as f:
                        layout = disc.from_cue(f.read())
                    if layout:
                        return disc.missing_from_data_copy(layout)
        if self._system_layout is False:
            self._system_layout = disc.read_layout(self.target)
            log.info("the system says the disc's layout is %s", self._system_layout)
        return disc.missing_from_data_copy(self._system_layout or None)

    def cancelled(self):
        return self.link.cancel.is_set()

    def ask_busy(self, app, why, try_again):
        """Asks the person what to do about `app` using the disk: returns "anyway",
        "retry" or "cancel". `try_again()` is called every ASK_RETRY seconds while the
        question is open; if it says anything ("free", say), the window takes the
        question away and that's returned."""
        self._questions += 1
        asked = self._questions
        self.link.send({"type": "busy", "id": asked, "app": app, "why": why})
        while True:
            try:
                answer = self.link.answers.get(timeout=access.ASK_RETRY)
            except queue.Empty:
                self.check_cancel()
                over = try_again()
                if over:
                    self._check_cancelled_meanwhile(asked)
                    self.link.send({"type": "busy_over", "id": asked})
                    return over
                continue
            if answer.get("id") == asked and answer.get("choice") in ("anyway", "retry", "cancel"):
                return answer["choice"]

    def _check_cancelled_meanwhile(self, asked):
        """Raises Cancelled if, while the disk was being let go of, the question was
        answered Cancel or Stop came."""
        while True:
            try:
                answer = self.link.answers.get_nowait()
            except queue.Empty:
                break
            if answer.get("id") == asked and answer.get("choice") == "cancel":
                raise Cancelled()
        self.check_cancel()

    def check_cancel(self):
        if self.cancelled():
            raise Cancelled()

    def log_path(self, name):
        return os.path.join(self.logs, f"{self.attempt + 1}-{name}.txt")

    def progress(self, fraction=None, stubborn=False):
        text = "Reading your disk" if self.attempt == 0 else "Trying another way to read your disk"
        if fraction is None:
            text += "…"
        else:
            text += f"… {int(fraction * 100)}%"
            left = self._time_left(fraction)
            if left is not None and not stubborn:  # hard-to-read parts make any guess wrong
                text += f", {time_left_words(left)}"
        if stubborn:
            text += "\nSome parts are hard to read, so this may take a while."
        self.send_status(text, fraction)

    def _time_left(self, fraction):
        """Seconds this read has left at the pace it's kept so far, or None if it's too
        soon to tell. A new attempt, or a new pass of one (going back), starts over."""
        now = time.monotonic()
        attempt, began, start, last = self._pace
        if attempt != self.attempt or fraction < last:
            self._pace = (self.attempt, now, fraction, fraction)
            return None
        self._pace = (attempt, began, start, fraction)
        done, took = fraction - start, now - began
        if took < ESTIMATE_AFTER or done < 0.01 or fraction >= 1:
            return None
        return took / done * (1 - fraction)

    def send_status(self, text, fraction=None):
        now = time.monotonic()
        if text == self._last[0] and now - self._last[1] < 1.0:
            return
        self._last = (text, now)
        self.link.send({"type": "status", "text": text, "fraction": fraction})


def orchestrate(job, methods):
    """Tries each method in turn. Returns (best outcome or None, every outcome).

    If it's stopped (Cancelled, DiskGone), what the method it stopped had read is
    added to job.attempts before the stop goes on up, so it can be kept.

    Once there's a copy with parts missing, everything after it is spent on those parts,
    so it counts towards the time limit on them (RetryClock). When that's reached, the
    method stops, what it read is kept, and the rest are skipped.
    """
    for i, method in enumerate(methods):
        job.check_cancel()
        job.attempt = i
        out_dir = os.path.join(job.work, "_attempts", f"{i + 1} {method.id}")
        os.makedirs(out_dir)
        have_copy = best_of(job.attempts) is not None
        out_of_time = have_copy and job.retries.reached
        if out_of_time or cant_do_better(job, method):
            note = OUT_OF_TIME if out_of_time else CANT_DO_BETTER
            skipped = Outcome(Status.FAILED, note=note)
            skipped.skipped = True
            record(job, method, out_dir, skipped)
            continue
        job.progress(None)
        if have_copy:
            job.retries.start()
        try:
            if method.id in job.dev_fail:
                raise RuntimeError("failure forced for testing")
            outcome = method.run(job, out_dir)
        except (Cancelled, DiskGone):
            outcome = stopped_partway(job, method, out_dir)
            if method.copies_only_data_track(job.target) and outcome.status != Status.FAILED:
                judge_data_copy(job, outcome)
            record(job, method, out_dir, outcome)
            raise
        except TimeLimit:
            outcome = stopped_partway(job, method, out_dir)
        except Exception as e:
            log.exception("%s crashed", method.id)
            outcome = Outcome(Status.FAILED, note=f"{type(e).__name__}: {e}")
        finally:
            job.retries.stop()
        if method.copies_only_data_track(job.target) and outcome.status != Status.FAILED:
            judge_data_copy(job, outcome)
        record(job, method, out_dir, outcome)
        if outcome.status == Status.COMPLETE:
            return outcome, job.attempts
    return best_of(job.attempts), job.attempts


def stopped_partway(job, method, out_dir):
    """What a method that was stopped partway had read, as an Outcome."""
    outcome = method.stopped(job, out_dir) or Outcome(Status.FAILED)
    outcome.stopped = True
    return outcome


def record(job, method, out_dir, outcome):
    log.info(
        "%s: %s%s, %s bad bytes. %s",
        method.id,
        outcome.status,
        " (stopped)" if outcome.stopped else "",
        outcome.bad_bytes,
        outcome.note,
    )
    outcome.dir, outcome.method = out_dir, method
    job.attempts.append(outcome)


def best_of(attempts):
    """The best partial copy, or None: one with every track the disc has over one
    without, then the one with the least unread. The first wins a tie."""
    partial = [a for a in attempts if a.status == Status.PARTIAL]
    return min(partial, key=lambda a: (a.lacks_tracks, a.bad_bytes)) if partial else None


CANT_DO_BETTER = "it reads only the data track, so it couldn't do better than the copy above"
OUT_OF_TIME = "the time for hard-to-read parts was used up"


def cant_do_better(job, method):
    """True if `method` can't beat the best copy so far, so isn't worth the time: it
    reads only a CD's data track, and there's already either a copy with the tracks
    it can't read, or a copy of the data track with nothing unreadable."""
    best = best_of(job.attempts)
    if not (best and method.copies_only_data_track(job.target)):
        return False
    if best.lacks_tracks:
        return best.bad_bytes == 0
    return bool(job.beyond_data_track())


def judge_data_copy(job, outcome):
    """A copy of a CD's data track is complete only if the disc has nothing else on it,
    as far as anything says. Otherwise it's incomplete, and says what it lacks."""
    beyond = job.beyond_data_track()
    if not beyond:
        return
    outcome.lacks_tracks = True
    if outcome.status == Status.COMPLETE:
        # It keeps its own count of unreadable bytes (none), so among copies of the
        # data track the cleanest still wins.
        outcome.status, outcome.missing = Status.PARTIAL, beyond
    elif outcome.stopped:  # and then what it hadn't reached
        outcome.missing = f"{beyond} {outcome.missing or UNKNOWN_MISSING}"
    else:
        size = human_size(outcome.bad_bytes) or "some"
        outcome.missing = (
            f"{beyond} About {size} of its data track couldn't be read either; "
            "those parts are filled with zeros."
        )


# What a receipt says is missing when the method that was stopped couldn't tell.
UNKNOWN_MISSING = "How much of the disk wasn't read isn't known."

# A problem report copies the small text files tools leave (gw logs, ddrescue maps);
# anything bigger than this is more noise than help.
REPORT_FILE_LIMIT = 2_000_000


def final_name(job, best, started, stopped=None):
    if best and stopped:
        return f"{job.base} {stamp(started)} CANCELLED"
    if best:
        incomplete = " INCOMPLETE" if best.status == Status.PARTIAL else ""
        return f"{job.base} {stamp(started)}{incomplete}"
    return f"Problem report {stamp(started)}"


def finalize(job, best, attempts, started, stopped=None, error=None):
    """Builds the finished folder (or a problem report) inside the work folder.

    `stopped` says why it ended early ("cancelled", "gone", or "error" with the
    `error`), if it did. It can be run again on a folder it didn't finish.
    """
    status = best.status if best else Status.FAILED
    name = final_name(job, best, started, stopped)
    final = os.path.join(job.work, name)
    os.makedirs(final, exist_ok=True)

    if best:
        for entry in os.listdir(best.dir):
            shutil.move(os.path.join(best.dir, entry), final)
        for other in attempts:
            if other is not best and other.status == Status.PARTIAL and os.path.isdir(other.dir):
                os.makedirs(os.path.join(final, "Other attempts"), exist_ok=True)
                shutil.move(other.dir, os.path.join(final, "Other attempts", other.method.title))
    else:
        logs = os.path.join(final, "Logs")
        shutil.copytree(job.logs, logs, dirs_exist_ok=True)
        for a in attempts:  # small text files the tools left behind (gw logs, maps)
            for entry in os.listdir(a.dir):
                p = os.path.join(a.dir, entry)
                if (
                    os.path.isfile(p)
                    and os.path.getsize(p) < REPORT_FILE_LIMIT
                    and entry.endswith((".txt", ".log", ".toc", ".cue"))
                ):
                    shutil.copy2(p, os.path.join(logs, f"{a.method.id} {entry}"))

    job.link.send({"type": "finishing"})  # nothing to stop now: Stop goes
    job.send_status("Finishing up…", None)
    info = {
        "target": job.target,
        "status": status,
        "problem": best is None,
        "method": best.method.title if best else "",
        "description": best.description if best else "",
        "bad_bytes": best.bad_bytes if best else 0,
        "started": started,
        "finished": datetime.datetime.now(),
        "os": os_description(),
        "attempts": [(a.method.title, a.status, a.note, ended(a)) for a in attempts],
        "stopped": stopped,
        "error": f"{type(error).__name__}: {error}" if error else "",
        "missing": missing(best),
        "decoded": best.decoded if best else None,
        "access": job.access,
        "time_limit": how_long(job.retries.limit) if job.retries.reached else "",
    }
    write_receipt(
        final, info, on_progress=lambda f: job.send_status(f"Finishing up… {int(f * 100)}%", f)
    )
    return status, final, name


def finish_after_error(job, best, attempts, started, stopped, error):
    """Keeps what was read after building its folder went wrong (say, the disk filled
    up while the receipt was written): the folder becomes a CANCELLED one, with as
    much of a receipt as can be written. Returns what finalize() does, or None if
    not even a folder could be made.
    """
    half_built = os.path.join(job.work, final_name(job, best, started, stopped))
    name = final_name(job, best, started, "error")
    final = os.path.join(job.work, name)
    try:
        if os.path.isdir(half_built) and half_built != final:
            os.rename(half_built, final)
        return finalize(job, best, attempts, started, "error", error)
    except Exception as again:
        log.exception("couldn't finish the folder after an error either")
        if not os.path.isdir(final) or os.listdir(best.dir):
            return None  # the image isn't all in the folder
        errors = dict.fromkeys(f"  {type(e).__name__}: {e}\n" for e in (error, again))
        try:  # the full receipt is what failed, so a short one
            with open(os.path.join(final, RECEIPT_NAME), "w", encoding="utf-8") as f:
                f.write(
                    f"{APP_NAME} {VERSION}\n\nSomething went wrong while ADI was finishing this "
                    f"image, so it couldn't finish this receipt:\n{''.join(errors)}\n"
                    "The image may be incomplete, and it hasn't been checked.\n"
                )
        except OSError:
            pass
        return best.status, final, name


def ended(outcome):
    """How a method's attempt ended, for the receipt, if not simply by finishing."""
    return "stopped" if outcome.stopped else "skipped" if outcome.skipped else ""


def missing(best):
    """What the main image lacks, in words, if a method said; "" to leave it to the receipt."""
    if best is None:
        return ""
    return best.missing or (UNKNOWN_MISSING if best.stopped else "")


def make_work_dir(requested_parent):
    return tempfile.mkdtemp(prefix="ADI-", dir=work_parent(requested_parent))


# When every method failed, what their notes say about why, most telling first. The
# window explains each of these; anything else is put down to the disk.
CAUSES = [
    ("firmware", re.compile(r"firmware", re.I)),  # gw: needs an update, or in update mode
    ("space", re.compile(r"no space left|errno 28\b|not enough space|disk full", re.I)),
    (
        "permission",
        re.compile(r"permission denied|operation not permitted|access is denied", re.I),
    ),
]
NO_INDEX = re.compile(r"no index|not ready|track 0", re.I)  # no disk, or no drive, on gw


def failure_cause(target, attempts):
    """Why nothing could be read, if the methods' notes say: one of CAUSES, "greaseweazle"
    when every Greaseweazle drive saw no disk, or None (the disk itself, probably)."""
    for cause, pattern in CAUSES:
        if any(pattern.search(a.note or "") for a in attempts):
            return cause
    if target.kind == "flux" and all(NO_INDEX.search(a.note or "") for a in attempts):
        return "greaseweazle"
    return None


# Free space to ask for before reading, as a multiple of the disk's size: for a CD or
# DVD, redumper keeps its raw dump and the split BIN files side by side; anything else
# makes one image. Plus a little for logs, receipts and other attempts' leftovers.
SPACE_FACTOR = {"optical": 2.3}
SPACE_FACTOR_OTHERWISE = 1.1
SPACE_SPARE = 50_000_000


def needed_space(target):
    if not target.size:
        return 0
    factor = SPACE_FACTOR.get(target.kind, SPACE_FACTOR_OTHERWISE)
    return int(target.size * factor) + SPACE_SPARE


def hand_over(path, uid, gid):
    """Gives the finished files to the signed-in person (the worker may be root)."""
    if uid < 0 or IS_WIN or os.geteuid() != 0:
        return
    os.lchown(path, uid, gid)
    for dirpath, dirs, files in os.walk(path):
        for n in dirs + files:
            os.lchown(os.path.join(dirpath, n), uid, gid)


def run_job(target, link, args):
    started = datetime.datetime.now()
    target = devices.revalidate(target, args.allow_virtual)
    work = make_work_dir(args.work_parent)
    # Inside _logs, so a problem report includes it (finalize copies that folder).
    log_file = logs.start(os.path.join(work, "_logs", "ADI worker.log"))
    log.info("imaging %s", target)
    got = None
    ejected = False
    try:
        need = needed_space(target)
        if need and shutil.disk_usage(work).free < need:
            raise UserError("space", str(need))
        base = safe_name(target.label, default_base(target))
        job = Job(target, link, work, base, args.dev_fail.split(",") if args.dev_fail else ())
        job.retries.limit = args.dev_retry_limit
        job.send_status("Getting the disk ready…")
        got = devices.prepare(target, job)
        job.access = got.words if got else ""
        methods = chain_for(target)
        if not methods:
            raise UserError("no_method", target.kind)
        stopped = error = None
        try:
            best, attempts = orchestrate(job, methods)
        except Exception as e:
            best, attempts = best_of(job.attempts), job.attempts
            if best is None:
                raise  # nothing was read, so there's nothing to keep
            if isinstance(e, (Cancelled, DiskGone)):
                stopped = "cancelled" if isinstance(e, Cancelled) else "gone"
            else:
                log.exception("something went wrong after reading started")
                stopped, error = "error", e
            log.info("stopped (%s), so keeping what was read", stopped)
        log.info("finishing up")
        logs.stop(log_file)  # the copy in a problem report ends here
        try:
            status, final, name = finalize(job, best, attempts, started, stopped, error)
        except Exception as e:
            if best is None:
                raise  # a problem report: nothing was read
            kept = finish_after_error(job, best, attempts, started, stopped, e)
            if kept is None:  # leave everything where it is, for the person to rescue
                hand_over(work, args.uid, args.gid)
                return {"type": "error", "code": "kept", "detail": work}
            (status, final, name), stopped = kept, "error"
        for leftover in ("_attempts", "_tools", "_logs"):
            shutil.rmtree(os.path.join(work, leftover), ignore_errors=True)
        if best and not stopped:  # a stopped disk stays in, to try again
            devices.eject(target)
            ejected = True
        hand_over(work, args.uid, args.gid)
        result = {"type": "done", "status": status, "path": final, "name": name}
        if stopped:
            result["stopped"] = stopped
        cause = None if best else failure_cause(target, attempts)
        if cause:
            result["hint"] = cause
        return result
    except BaseException:
        logs.stop(log_file)
        shutil.rmtree(work, ignore_errors=True)
        raise
    finally:
        if got:
            got.finish(ejected)


def worker_main(argv):
    p = argparse.ArgumentParser(prog="ADI --worker")
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--token", required=True)
    p.add_argument("--target", required=True)
    p.add_argument("--uid", type=int, default=-1)
    p.add_argument("--gid", type=int, default=-1)
    p.add_argument("--work-parent", default="")
    p.add_argument("--allow-virtual", action="store_true")
    p.add_argument("--dev-fail", default="")
    p.add_argument("--dev-retry-limit", type=float, default=RETRY_LIMIT)
    args = p.parse_args(argv)
    logs.log_uncaught()

    link = Link(args.port, args.token)
    try:
        link.send(run_job(Target.decode(args.target), link, args))
    except Cancelled:
        link.send({"type": "cancelled"})
    except DiskGone:
        link.send({"type": "error", "code": "gone"})
    except UserError as e:
        link.send({"type": "error", "code": e.code, "detail": e.detail})
    except Exception:  # ruff: ignore[BLE001] baseline: review in the cleanup
        link.send({"type": "error", "code": "crash", "detail": traceback.format_exc()})
    finally:
        link.close()
    return 0
