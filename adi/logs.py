"""ADI's log files, so that when something goes wrong someone can find out why.

The window keeps one log in the usual place for the system (log_dir()). The worker,
which may run as an administrator, keeps its own inside its work folder, so it never
writes anywhere else; a problem report includes it. A windowed build has no console,
so without these files errors would go nowhere.

Every module logs through `logging.getLogger(__name__)`; start() decides where it goes.
"""

import logging
import logging.handlers
import os
import sys
import threading

from adi.common import IS_MAC, IS_WIN

FORMAT = "%(asctime)s %(process)d %(name)s %(levelname)s: %(message)s"


def log_dir():
    home = os.path.expanduser("~")
    if IS_MAC:
        return os.path.join(home, "Library", "Logs", "ADI")
    if IS_WIN:
        base = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        return os.path.join(base, "ADI", "Logs")
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state")
    return os.path.join(base, "adi")


def start(path):
    """Sends ADI's log records to the file `path`, from now until stop(handler).

    Returns the handler. Never raises: ADI works without a log.
    """
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        handler: logging.Handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
        )
    except OSError:
        handler = logging.NullHandler()
    handler.setFormatter(logging.Formatter(FORMAT))
    logging.getLogger().addHandler(handler)
    logging.getLogger("adi").setLevel(logging.INFO)
    return handler


def log_uncaught():
    """Logs exceptions nothing caught, in any thread, instead of printing them to no one."""

    def hook(kind, value, tb):
        logging.getLogger("adi").critical("uncaught exception", exc_info=(kind, value, tb))

    sys.excepthook = hook
    threading.excepthook = lambda a: hook(a.exc_type, a.exc_value, a.exc_traceback)


def stop(handler):
    logging.getLogger().removeHandler(handler)
    handler.close()
