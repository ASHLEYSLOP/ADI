# PyInstaller recipe for all three systems:
#   python packaging/fetch_tools.py && python -m PyInstaller --noconfirm packaging/adi.spec
# macOS gets dist/Ashley's Disk Imager.app. Windows and Linux get a folder in dist/, with
# the program and an _internal folder it can't run without. (As one file, it would unpack
# itself into a temporary folder every time it starts, and it starts itself again to read.)

import os
import sys

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
sys.path.insert(0, ROOT)
from adi import __version__ as VERSION  # noqa: E402

NAME = "Ashley's Disk Imager"
datas = [(os.path.join(ROOT, "vendor"), "vendor"),
         (os.path.join(ROOT, "assets", "icon-256.png"), "assets"),
         (os.path.join(ROOT, "LICENSE"), "."),
         (os.path.join(ROOT, "THIRD_PARTY_NOTICES.md"), ".")]
binaries, hiddenimports = [], []
d, b, h = collect_all("greaseweazle")  # its tools are imported by name at run time
datas += d
binaries += b
hiddenimports += h + collect_submodules("serial.tools")

a = Analysis([os.path.join(ROOT, "ADI.py")], pathex=[ROOT], datas=datas, binaries=binaries,
             hiddenimports=hiddenimports, excludes=["pytest", "PIL"], noarchive=False)
pyz = PYZ(a.pure)

if sys.platform == "darwin":
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=NAME, console=False,
              argv_emulation=False, icon=os.path.join(ROOT, "assets", "icon.icns"))
    coll = COLLECT(exe, a.binaries, a.datas, name=NAME)
    app = BUNDLE(coll, name=f"{NAME}.app", icon=os.path.join(ROOT, "assets", "icon.icns"),
                 bundle_identifier="org.ashleyslop.adi",
                 info_plist={
                     "CFBundleName": "Disk Imager",
                     "CFBundleDisplayName": NAME,
                     "CFBundleShortVersionString": VERSION,
                     "CFBundleVersion": VERSION,
                     "NSHighResolutionCapable": True,
                     "NSHumanReadableCopyright": "Free and open source (GPL-3.0)",
                     "NSDownloadsFolderUsageDescription":
                         "Your disk images are saved in your Downloads folder.",
                     "NSRemovableVolumesUsageDescription":
                         "Reading the disk you want to image.",
                 })
else:
    name = NAME if sys.platform == "win32" else "ashleys-disk-imager"
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=name, console=False, upx=False,
              icon=os.path.join(ROOT, "assets", "icon.ico") if sys.platform == "win32" else None)
    coll = COLLECT(exe, a.binaries, a.datas, name=name, upx=False)
