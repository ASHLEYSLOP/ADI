# ADI: notes for working on it

ADI (Ashley's Disk Imager) is one Python 3.12 / Tkinter app for Mac, Windows and
Linux. How it works, and why its odd parts are odd, is in
[ARCHITECTURE.md](ARCHITECTURE.md). What to try on real drives is in
[SMOKE_TEST.md](SMOKE_TEST.md).

## Conventions

### Checks

Run these before every commit. CI runs the same ones and must stay green.

```bash
python -m pip install -r requirements-dev.txt   # once: exact versions of everything
python -m ruff format --check . && python -m ruff check .   # formatting and lint
python tools/typecheck.py                       # type checks as Mac, Windows and Linux (3 "Success")
zizmor .github/workflows                        # security of the GitHub workflow
python -m pytest -q                             # tests; no drives needed
```

`python -m ruff format .` fixes the formatting. Code for one system needs a guard like
`if not IS_LINUX: return`, or the other systems' type checks fail.

### Tests

- **Never edit a test to make it pass.** A failing test means the code is wrong,
  or the behaviour is changing on purpose. In that case, say so in the commit
  message and change the test in the same commit.
- Each `fix` commit carries a test that fails without the fix.
- Tests never touch real drives, tools or the network. Stand-ins replay what a
  tool or the system says (see `tests/test_access.py` and `tests/test_outcomes.py`).

### Errors

- **A problem the person can act on** is a `UserError(code, detail)`. The window
  turns `code` into plain words (`gui.TEXT`), and says whose fault it is: the disk,
  the computer (space, permission) or ADI. Never show a traceback.
- **Anything else is logged with what ADI was doing**, then the job goes on if it
  safely can. A method that crashes is logged with `log.exception` and counts as
  failed, and the next method is tried.
- **What was read is never thrown away.** Stopping, a disk taken out or a late
  error still saves what was read, marked CANCELLED or INCOMPLETE (ARCHITECTURE.md,
  "When a job ends early").
- A new `except Exception` needs a comment saying why nothing there may stop the
  job, and it must log. Where you can, catch only the errors you expect. The older
  ones marked `baseline: review in the cleanup` haven't been looked at yet.

### Logging

- One logger per module that logs: `log = logging.getLogger(__name__)`. `adi/logs.py` decides
  where it goes. Don't use `print`: a windowed build has no console.
- The worker, which may run as an administrator, writes only inside its work
  folder.

### Commits

- One kind of change per commit, with a prefix: `fix`, `feat`, `refactor`,
  `docs`, `test`, `style`, `build`, `ci` or `chore`, plus the part touched, such as
  `fix(access): …`. Name the audit item it closes (ADI-0NN, or audit Qnn) if
  there is one.
- Words the person sees, in the window or the receipt, are Ashley's to approve. So
  is anything that changes what ADI does, beyond a bug fix. Keep them plain: the
  window speaks as "I", and the receipt talks about "ADI".
- Update CHANGELOG.md ("Not released yet") for anything a person would notice.
