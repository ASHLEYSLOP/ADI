"""Entry point. The same program runs in four roles, picked by the first argument:

(none)           the window
--worker ...     the imaging process (started by the window, with admin rights)
--gw LOG ...     Greaseweazle's own `gw` tool, with its output going to LOG
--self-test OUT  checks the build works, for CI
"""

import _thread
import os
import signal
import sys
import threading


def main():
    args = sys.argv[1:]
    if args[:1] == ["--worker"]:
        from adi.worker import worker_main

        sys.exit(worker_main(args[1:]))
    if args[:1] == ["--gw"]:
        sys.exit(run_greaseweazle(args[1:]))
    if args[:1] == ["--self-test"]:
        from adi.selftest import self_test

        sys.exit(self_test(args[1:]))
    from adi.gui import run

    run()


def run_greaseweazle(args):
    """Runs Greaseweazle's `gw` command in this process, logging to a file.

    Windowed builds have no console, so gw's output goes to the log file named
    by the first argument, which the worker reads for progress.
    """
    from adi.common import STOP_ON_INPUT

    log_path, gw_args = args[0], args[1:]
    # The worker stops gw with Ctrl-C (SIGINT) so it can save what it has read and turn
    # the drive off. Python ignores SIGINT if it was started ignoring it; make sure not.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    if os.environ.get(STOP_ON_INPUT):
        threading.Thread(target=stop_on_input, daemon=True).start()
    log = open(log_path, "w", buffering=1, encoding="utf-8", errors="replace")
    saved = sys.stdout, sys.stderr, sys.argv
    sys.stdout = sys.stderr = log
    sys.argv = ["gw"] + gw_args
    try:
        from greaseweazle.cli import main as gw_main

        report_versions()
        return gw_main()
    except SystemExit as e:  # argparse --help and errors
        return e.code if isinstance(e.code, int) else 1
    finally:
        sys.stdout, sys.stderr, sys.argv = saved
        log.close()


def stop_on_input():
    """Takes a line from the worker, or the worker going away, as Ctrl-C.

    Windows has no Ctrl-C to send to a program without a window, so there the worker
    stops gw by writing a line to it (methods.stop). Ctrl-C makes gw turn the drive
    off and save the tracks it has read.

    interrupt_main() only raises it when gw's own code runs again, so a gw stuck in a
    serial read with no timeout isn't stopped by it. And with nothing on stdin (no
    pipe, or one already closed) it stops gw at once: only run_tool sets the
    variable, and it always gives a pipe.
    """
    try:
        os.read(0, 1)  # waits for the line, or for the pipe to close
    except OSError:  # nothing to listen to
        return
    _thread.interrupt_main()  # raises KeyboardInterrupt in gw, as Ctrl-C does


def report_versions():
    """Prints which Greaseweazle software and hardware did the reading, for the receipt.

    The firmware and model are only known once gw has opened the device, so this
    wraps gw's own usb_open to print them then. ("gw info" would say the same, but it
    also looks online for newer firmware.) Lines start "ADI:" so they can be found.
    This relies on gw's tools calling util.usb_open through the module, as the pinned
    v1.23 does; tests/test_outcomes.py checks that, so an upgrade that changes it fails.
    """
    from greaseweazle import __version__
    from greaseweazle.tools import util

    sys.stdout.write(f"ADI: Greaseweazle host tools {__version__}\n")  # stdout is gw's log
    usb_open = util.usb_open

    def opened(*args, **kwargs):
        usb = usb_open(*args, **kwargs)
        try:
            from greaseweazle.tools.info import model_id

            model = f"Greaseweazle {model_id[usb.hw_model][usb.hw_submodel]}"
        except (ImportError, KeyError, AttributeError):
            model = "Greaseweazle of unknown model"
        version = getattr(usb, "version", None)  # (major, minor)
        firmware = f"{version[0]}.{version[1]}" if version else "unknown"
        sys.stdout.write(f"ADI: {model}, firmware {firmware}\n")
        return usb

    util.usb_open = opened
