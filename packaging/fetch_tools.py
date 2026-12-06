"""Downloads the redumper build for this computer into vendor/redumper.

    python packaging/fetch_tools.py            # this computer's platform
    python packaging/fetch_tools.py macos-x64  # a specific one

The version and checksums are pinned here; update them together.
"""

import hashlib
import os
import platform
import shutil
import stat
import sys
import tempfile
import urllib.request
import zipfile

REDUMPER = "b778"
SHA256 = {
    "linux-arm64": "352fb20f281b3e40c0ca791ab966107461f2c1259498eed3fc2945a12c11e209",
    "linux-x64": "2d74c73dee67c8337031feaa47354d8b1782eacbf9ee6c71bac321e505b5f5f7",
    "macos-arm64": "5a0d6f23c2d58c23018718c2d6a087e8be6471ae38f5d1f60941169415aebba1",
    "macos-x64": "6f75dbf073d7551f60659818baf4c7f90b423c16bc8e8a3eb559ebe28531ca93",
    "windows-arm64": "1e13de6e689cfc7781719e102cee23f7a889905166c57fe1ac2c6c6718ba6c8e",
    "windows-x64": "0c691ce8bcc794a3c1c04d936e8b3a5db55446bc0348a18644c442e44f3f8291",
}
URL = "https://github.com/superg/redumper/releases/download/{v}/redumper-{v}-{p}.zip"
LICENSE_URL = "https://raw.githubusercontent.com/superg/redumper/{v}/LICENSE"

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
DEST = os.path.join(ROOT, "vendor", "redumper")


def this_platform():
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
    system = {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")
    return f"{system}-{arch}"


def download(url):
    context = None
    try:  # python.org's macOS Python has no certificates of its own
        import ssl

        import certifi

        context = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    with urllib.request.urlopen(url, timeout=120, context=context) as r:
        return r.read()


def main():
    plat = sys.argv[1] if len(sys.argv) > 1 else this_platform()
    if plat not in SHA256:
        sys.exit(f"no redumper build for {plat}")
    data = download(URL.format(v=REDUMPER, p=plat))
    digest = hashlib.sha256(data).hexdigest()
    if digest != SHA256[plat]:
        sys.exit(f"checksum mismatch for redumper {plat}: {digest}")

    tmp = tempfile.mkdtemp()
    zpath = os.path.join(tmp, "redumper.zip")
    with open(zpath, "wb") as f:
        f.write(data)
    with zipfile.ZipFile(zpath) as z:
        z.extractall(os.path.join(tmp, "x"))
        # zipfile writes symlinks (libc++.1.dylib -> libc++.1.0.dylib) as text files
        # holding the target's name. Replace each with a copy of its target.
        for info in z.infolist():
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                link = os.path.join(tmp, "x", info.filename)
                target = os.path.join(os.path.dirname(link), z.read(info).decode())
                os.remove(link)
                shutil.copy2(target, link)

    exe_name = "redumper.exe" if plat.startswith("windows") else "redumper"
    exe = next(
        (
            os.path.join(d, exe_name)
            for d, _, files in os.walk(os.path.join(tmp, "x"))
            if exe_name in files
        ),
        None,
    )
    if not exe:
        sys.exit("redumper executable not found in the download")
    top = os.path.dirname(exe)
    if os.path.basename(top) == "bin":  # macOS/Linux: bin/redumper with lib/ beside it
        top = os.path.dirname(top)

    shutil.rmtree(DEST, ignore_errors=True)
    shutil.copytree(top, DEST)
    for d, _, files in os.walk(DEST):
        for name in files:
            if name == exe_name or name.endswith((".dylib", ".so")) or ".so." in name:
                p = os.path.join(d, name)
                os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    with open(os.path.join(DEST, "VERSION"), "w", encoding="utf-8") as f:
        f.write(f"{REDUMPER} ({plat})\n")
    with open(os.path.join(DEST, "LICENSE"), "wb") as f:
        f.write(download(LICENSE_URL.format(v=REDUMPER)))
    shutil.rmtree(tmp)
    print(f"redumper {REDUMPER} for {plat} is in {DEST}")
    for d, _, files in os.walk(DEST):
        for name in files:
            print("  ", os.path.relpath(os.path.join(d, name), DEST))


if __name__ == "__main__":
    main()
