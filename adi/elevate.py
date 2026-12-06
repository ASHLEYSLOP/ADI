"""Starting the worker, with admin rights when reading the disk needs them.

macOS: the standard password dialog, via AppleScript's "with administrator privileges".
Windows: the standard UAC "Do you want to allow…" prompt ("Run as administrator").
Linux: pkexec's password dialog, if pkexec is installed.
"""

import os
import shlex
import shutil
import subprocess

from adi.common import APP_NAME, IS_LINUX, IS_MAC, IS_WIN, NO_WINDOW, self_command

# How each password prompt reports that it was closed or refused.
APPLESCRIPT_CANCELLED = "-128"  # osascript's "User canceled" error number
PKEXEC_DISMISSED, PKEXEC_NOT_AUTHORIZED = 126, 127


class AuthCancelled(Exception):
    """The person closed the password prompt."""


class Launch:
    """A running worker. wait() returns its exit code."""

    def __init__(self, proc=None, elevated=None, kind="plain"):
        self.proc, self.elevated, self.kind = proc, elevated, kind
        self.stderr = ""

    def wait(self):
        if self.elevated is not None:
            return self.elevated.wait()
        _, err = self.proc.communicate()
        self.stderr = (err or b"").decode("utf-8", "replace")
        return self.proc.returncode

    def auth_cancelled(self, code):
        if self.kind == "osascript":
            return code != 0 and APPLESCRIPT_CANCELLED in self.stderr
        if self.kind == "pkexec":
            return code in (PKEXEC_DISMISSED, PKEXEC_NOT_AUTHORIZED)
        return False

    def kill(self):
        try:
            if self.elevated is not None:
                self.elevated.kill()
            elif self.proc.poll() is None:
                self.proc.kill()
        except OSError:
            pass


def _applescript_string(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def will_ask(need_admin):
    """True if launch_worker(..., need_admin) will show a password or Yes/No prompt."""
    if not need_admin:
        return False
    if IS_MAC:
        return os.geteuid() != 0
    if IS_WIN:
        from adi import winapi

        return not winapi.is_elevated()
    return IS_LINUX and os.geteuid() != 0 and shutil.which("pkexec") is not None


def launch_worker(args, need_admin):
    argv = self_command("--worker", *args)
    if need_admin and IS_MAC and os.geteuid() != 0:
        shell = " ".join(shlex.quote(a) for a in argv) + " >/dev/null 2>&1"
        prompt = f"{APP_NAME} needs your password to read the disk."
        script = (
            f"do shell script {_applescript_string(shell)} "
            f"with prompt {_applescript_string(prompt)} with administrator privileges"
        )
        proc = subprocess.Popen(
            ["osascript", "-e", script],  # ruff: ignore[S607] baseline: review in the cleanup
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        return Launch(proc, kind="osascript")
    if need_admin and IS_WIN:
        from adi import winapi

        if not winapi.is_elevated():
            try:
                return Launch(elevated=winapi.ElevatedProcess(argv))
            except PermissionError:
                raise AuthCancelled()  # ruff: ignore[B904] baseline: review in the cleanup
    if need_admin and IS_LINUX and os.geteuid() != 0 and shutil.which("pkexec"):
        proc = subprocess.Popen(
            ["pkexec", *argv],  # ruff: ignore[S607] baseline: review in the cleanup
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        return Launch(proc, kind="pkexec")
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=NO_WINDOW,
    )
    return Launch(proc)
