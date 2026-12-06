"""`--self-test [OUTFILE]`: checks a build has everything it needs. Used by CI.

It doesn't need a drive: it checks the bundled redumper runs, the drive scan
runs, Greaseweazle's tool starts and its decoders read a test floppy, and the
built-in copier copies a test image.
"""

import os
import random
import subprocess
import sys
import tempfile

from adi.common import (
    APP_NAME,
    IS_MAC,
    IS_WIN,
    NO_WINDOW,
    VERSION,
    find_redumper,
    os_description,
    redumper_version,
    self_command,
)


def self_test(args):
    lines, ok = [], True

    def check(label, fn):
        nonlocal ok
        try:
            lines.append(f"ok    {label}: {fn()}")
        except Exception as e:  # ruff: ignore[BLE001] baseline: review in the cleanup
            ok = False
            lines.append(f"FAIL  {label}: {type(e).__name__}: {e}")

    lines.append(f"{APP_NAME} {VERSION} on {os_description()}")

    def tk_check():
        import tkinter

        return f"Tk {tkinter.Tcl().eval('info patchlevel')}"

    def redumper_check():
        from adi.methods import prepare_redumper

        exe = find_redumper()
        if not exe:
            raise FileNotFoundError("redumper is not bundled")
        if not IS_WIN and not os.access(exe, os.X_OK):
            raise PermissionError(f"{exe} is not executable")
        # Run it exactly as imaging would (on a Mac, the copy in a work folder).
        work = tempfile.mkdtemp()
        exe = prepare_redumper(work)
        env = dict(os.environ)
        if IS_MAC:  # it must find its own libraries, not lean on the ones in macOS
            env["DYLD_FALLBACK_LIBRARY_PATH"] = work
        p = subprocess.run(  # ruff: ignore[PLW1510] baseline: review in the cleanup
            [exe, "--version"],
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
            env=env,
            errors="replace",
        )
        said = (p.stdout + p.stderr).strip()
        if p.returncode != 0:
            raise RuntimeError(f"{exe} --version exited with {p.returncode}: {said[-300:]!r}")
        return f"{redumper_version()} runs from {exe}: {said.splitlines()[0] if said else ''}"

    def scan_check():
        from adi import devices

        found = devices.scan()
        return (
            f"{len(found.targets)} disk(s): {[t.describe() for t in found.targets]}; "
            f"empty drives: {found.empty_drives}"
        )

    def gw_check():
        import greaseweazle

        log = os.path.join(tempfile.mkdtemp(), "gw.txt")
        subprocess.run(  # ruff: ignore[PLW1510] baseline: review in the cleanup
            self_command("--gw", log, "read", "--help"),
            timeout=60,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
        )
        with open(log, encoding="utf-8") as f:
            text = f.read()
        if "usage" not in text.lower():
            raise RuntimeError(f"unexpected gw output: {text[:200]!r}")
        return f"Greaseweazle {greaseweazle.__version__} runs"

    def floppy_check():
        from adi import floppy

        scp = os.path.join(tempfile.mkdtemp(), "test.scp")
        floppy.make_test_disk(scp, "amiga.amigados", [0])
        found = floppy.decode(scp)
        if found != floppy.Decoded("amiga.amigados", 22, 1760):
            raise RuntimeError(f"a test disk decoded as {found}")
        return "decoded a test Amiga track"

    def copier_check():
        from adi.rawdev import PosixDevice
        from adi.rescue import rescue_copy

        folder = tempfile.mkdtemp()
        src, dst = os.path.join(folder, "src.img"), os.path.join(folder, "dst.img")
        data = random.Random(1).randbytes(1474560)
        with open(src, "wb") as f:
            f.write(data)
        dev = PosixDevice(src, "removable")
        try:
            result = rescue_copy(dev, dst)
        finally:
            dev.close()
        with open(dst, "rb") as f:
            if f.read() != data or result.bad:
                raise RuntimeError("copy differs")
        return "copied a 1.44 MB test image exactly"

    check("Tk", tk_check)
    check("redumper", redumper_check)
    check("drive scan", scan_check)
    check("Greaseweazle", gw_check)
    check("floppy decoding", floppy_check)
    check("built-in copier", copier_check)
    lines.append("ALL OK" if ok else "SOME CHECKS FAILED")
    text = "\n".join(lines) + "\n"
    if args:
        with open(args[0], "w", encoding="utf-8") as f:
            f.write(text)
    if sys.stdout:
        try:
            sys.stdout.write(text)
        except OSError:
            pass
    return 0 if ok else 1
