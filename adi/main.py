"""Entry point. The same program runs in four roles, picked by the first argument:

(none)           the window
--worker ...     the imaging process (started by the window, with admin rights)
--gw LOG ...     Greaseweazle's own `gw` tool, with its output going to LOG
--self-test OUT  checks the build works, for CI
"""

import signal
import sys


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
    log_path, gw_args = args[0], args[1:]
    # The worker stops gw with Ctrl-C (SIGINT) so it can save what it has read and turn
    # the drive off. Python ignores SIGINT if it was started ignoring it; make sure not.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    log = open(log_path, "w", buffering=1, encoding="utf-8", errors="replace")
    sys.stdout = sys.stderr = log
    sys.argv = ["gw"] + gw_args
    try:
        from greaseweazle.cli import main as gw_main

        return gw_main()
    except SystemExit as e:  # argparse --help and errors
        return e.code if isinstance(e.code, int) else 1
    finally:
        log.flush()
