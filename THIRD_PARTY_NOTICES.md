# Third-party software in ADI

ADI's own code is GPL-3.0 (see `LICENSE`). The downloads also contain:

| Part | Version | License | Source |
|---|---|---|---|
| redumper (CD/DVD dumper) | b778 | GPL-3.0 | https://github.com/superg/redumper/tree/b778 |
| LLVM libc++, libc++abi, libunwind (with redumper on macOS) | as shipped by redumper b778 | Apache-2.0 with LLVM exception | https://github.com/llvm/llvm-project |
| Greaseweazle host tools | 1.23 | Unlicense (public domain) | https://github.com/keirf/greaseweazle/tree/v1.23 |
| pyserial | 3.5 | BSD-3-Clause | https://github.com/pyserial/pyserial |
| bitarray | 3.x | PSF-2.0 | https://github.com/ilanschnell/bitarray |
| crcmod | 1.7 | MIT | https://crcmod.sourceforge.net |
| requests, urllib3, idna, charset-normalizer | (Greaseweazle dependencies) | Apache-2.0, MIT, BSD-3-Clause, MIT | https://pypi.org |
| certifi | (Greaseweazle dependency) | MPL-2.0 | https://github.com/certifi/python-certifi |
| Python | 3.12 | PSF-2.0 | https://www.python.org |
| Tcl/Tk | 8.6 | Tcl/Tk license (BSD-style) | https://www.tcl-lang.org |
| PyInstaller bootloader | 6.x | GPL-2.0 with bootloader exception | https://github.com/pyinstaller/pyinstaller |

redumper's license text is bundled at `vendor/redumper/LICENSE` inside the app.
The exact source of every bundled program is at the links above.
