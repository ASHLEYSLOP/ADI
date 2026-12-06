"""Type-checks ADI as it runs on each operating system, from any computer.

    python tools/typecheck.py

ADI branches on IS_MAC, IS_WIN and IS_LINUX (adi/common.py). A plain `mypy` run checks every
branch against the current computer's standard library, so Windows-only calls look wrong on a
Mac and the other way round. This runs mypy once per system, telling it which flag is true,
so each branch is checked against the library it will really run with. Settings are in
pyproject.toml.
"""

import subprocess
import sys

SYSTEMS = {"darwin": "IS_MAC", "win32": "IS_WIN", "linux": "IS_LINUX"}


def main():
    failed = []
    for platform, flag in SYSTEMS.items():
        cmd = [sys.executable, "-m", "mypy", "--platform", platform, "--always-true", flag]
        for other in SYSTEMS.values():
            if other != flag:
                cmd += ["--always-false", other]
        print(f"== {platform}", flush=True)
        if subprocess.run(cmd, check=False).returncode != 0:
            failed.append(platform)
    if failed:
        sys.exit("type errors on: " + ", ".join(failed))


if __name__ == "__main__":
    main()
