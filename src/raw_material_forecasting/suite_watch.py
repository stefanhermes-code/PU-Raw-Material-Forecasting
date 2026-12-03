"""An email when the test suite breaks, once, naming what broke.

Stefan, 2 December 2026: *"Yes fix them but build in a mechanism that fixes the future failures
too."*

WHAT WENT WRONG WITHOUT THIS. Three tests failed on 28 November. The suite runs at noon and nine
in the evening, so it reported them ten times over five days, each time as one line in
`logs/test_suite_runs.log`:

    [01/12/2026 21:40:56.87] exit 1: 3 failed, 4784 passed, 6 skipped ...

Nobody opens that file. And none of the three was a broken application: one test read the live data
folder and the market had moved, one counted call sites and failed when the rule it asks for was
followed in one more place, one checked for a sort by looking at nearby text and could not see the
sort. Five days of red, no defect, and a red suite that is always red is a suite whose answer has
stopped being information. That is the state the sign-in alerts were shipped into, and it is why
fifty test emails could go out without anything noticing.

I CANNOT FIX A FAILING TEST FROM HERE, and a mechanism that claims to would be worse than none.
What this does is make sure no failure survives unseen: the first run that breaks says so, by
email, naming the tests, so a failure costs one evening rather than a week.

THE RULES, AND WHY EACH ONE IS HERE
-----------------------------------
`BROKEN`   a test that was passing is now failing. Always sent, with every new test named. This is
           the whole point: it arrives on the first run, not the tenth.
`STOPPED`  pytest did not finish - a collection error, an interpreter that would not start, a
           machine that went to sleep. Sent, and sent FIRST, because a baseline comparison would
           otherwise read "no failures" off a run that never happened and call it green. A suite
           that stopped is worse news than a suite that failed.
`MENDED`   everything that was failing passes again. One email, then silence.

WHAT IS NOT SENT. Nothing for a failure already reported - that is the whole difference between
this and the log. Nothing for partial progress, because "two of your three are fixed" is not a
thing anybody acts on. Nothing at all when the run is the same as the last one, which is almost
every run.

WHERE THE MEMORY LIVES. `logs/test_suite_known_failures.json`, beside the log, not in the
repository: which tests are failing on this machine today is the state of a machine, it changes
without a commit, and a file in git would turn every red run into a diff.

OFF WITHOUT A RELEASE. `SUITE_ALERTS=off` stops them; `SUITE_ALERT_TO` sends them somewhere else.
Neither is a secret. Both follow the mailbox and the sender in `mail.py`.

THIS SENDS, AND THE SUITE MAY NOT. `tests/conftest.py` takes the credentials away from a test run
and refuses the send; this runs after pytest has exited, loads the keys itself, and is the one
thing in the project allowed to send about a test run. The two are not in conflict: nothing a test
does can send, and the watcher reports on what the tests did.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Iterable, Mapping
from zoneinfo import ZoneInfo

PURPOSE = "Test suite alert"
SWITCH = "SUITE_ALERTS"
RECIPIENT = "SUITE_ALERT_TO"

BROKEN = "BROKEN"
STOPPED = "STOPPED"
MENDED = "MENDED"

ZONE = "Asia/Bangkok"

# pytest's own short summary: "FAILED tests/x.py::test_y - AssertionError: ...", and ERROR for a
# test whose fixture or import blew up. Both are failures to a reader; both are named here.
_REPORTED = re.compile(r"^(?:FAILED|ERROR)\s+(\S+)", re.M)
# The count it prints last: "3 failed, 4792 passed, 5 skipped, 1 deselected, 8 warnings in 2686s".
_COUNTED = re.compile(r"^=*\s*((?:\d+ (?:failed|passed|skipped|deselected|error|errors|xfailed|"
                      r"xpassed|warnings?|deselected))(?:,\s*[^=\n]*)?)\s*(?:in [\d.]+s.*)?$", re.M)


def switched_on(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(SWITCH, "on")).strip().lower() not in {"off", "0", "false", "no"}


def recipient(env: Mapping[str, str] | None = None) -> str:
    from .platform_admin.auth import PLATFORM_ADMIN_EMAIL

    env = os.environ if env is None else env
    return str(env.get(RECIPIENT, "")).strip() or PLATFORM_ADMIN_EMAIL


def failures_in(output: str) -> list[str]:
    """Every test pytest named as failed or errored, in the order it named them, no duplicates."""
    seen: dict[str, None] = {}
    for found in _REPORTED.finditer(output or ""):
        seen.setdefault(found.group(1), None)
    return list(seen)


def summary_of(output: str) -> str:
    """pytest's own counting line, or "" where it never printed one.

    The counts only. How long the run took is already on the log line beside it, and leaving the
    duration in made the same email read two ways: a red run carried "... in 2686.08s (0:44:46)"
    and a green one did not, because of where the pattern happened to stop.
    """
    found = _COUNTED.findall(output or "")
    if not found:
        return ""
    return re.sub(r"\s+in \d[\d.]*s.*$", "", found[-1].strip()).strip()


def it_finished(output: str) -> bool:
    """Whether pytest got to the end and counted. A run that did not is its own alert.

    Read off the summary line rather than the exit code: exit 1 is an ordinary failing suite, and
    the codes for "interrupted" and "internal error" are not worth memorising when the thing we
    actually need to know - did it count the tests - is printed.
    """
    return bool(summary_of(output))


def what_changed(failing: Iterable[str], known: Iterable[str]) -> tuple[list[str], list[str]]:
    """(newly broken, newly mended), both sorted, so the email reads the same way every time."""
    failing, known = set(failing), set(known)
    return sorted(failing - known), sorted(known - failing)


def kind_of_alert(*, finished: bool, broken: Iterable[str], mended: Iterable[str],
                  failing: Iterable[str]) -> str | None:
    """Which email this run deserves, or None for the runs not worth one.

    Order matters. A run that did not finish is reported as that and nothing else: its empty
    failure list is not news that everything passes.
    """
    if not finished:
        return STOPPED
    if list(broken):
        return BROKEN
    if list(mended) and not list(failing):
        return MENDED
    return None


def _when(moment: datetime) -> str:
    local = moment.astimezone(ZoneInfo(ZONE))
    return f"{local:%H:%M on %#d %B %Y}" if os.name == "nt" else f"{local:%H:%M on %-d %B %Y}"


def subject(kind: str, *, broken: list[str], mended: list[str]) -> str:
    """Readable on a phone without opening it: how many, and of what."""
    if kind == STOPPED:
        return "PU Forecast: the test suite did not finish"
    if kind == BROKEN:
        one = len(broken) == 1
        return (f"PU Forecast: {len(broken)} test{'' if one else 's'} "
                f"{'has' if one else 'have'} started failing")
    return "PU Forecast: the test suite is green again"


def body(kind: str, *, broken: list[str], mended: list[str], failing: list[str],
         summary: str, when: datetime, output_path: str = "") -> str:
    at = _when(when)
    if kind == STOPPED:
        lines = [f"The test suite ran at {at} and did not finish.",
                 "",
                 "pytest printed no count, so this is not a failing test: it is a run that stopped "
                 "- a collection error, an interpreter that would not start, or a machine that "
                 "went to sleep partway.",
                 "",
                 "Nothing was checked. Whatever broke since the last green run is still broken and "
                 "has not been looked at."]
    elif kind == BROKEN:
        lines = [f"These were passing and are now failing, as of {at}:", ""]
        lines += [f"    {one}" for one in broken]
        still = [one for one in failing if one not in broken]
        if still:
            lines += ["", f"{len(still)} other test{'' if len(still) == 1 else 's'} "
                          f"{'was' if len(still) == 1 else 'were'} already failing and "
                          f"{'has' if len(still) == 1 else 'have'} been reported before."]
        lines += ["", "Run one of them on its own:", "",
                  f"    python -m pytest -q {broken[0]}"]
    else:
        lines = [f"Everything passes again, as of {at}.", ""]
        lines += ["Mended since the last email:", ""]
        lines += [f"    {one}" for one in mended]
    if summary:
        lines += ["", f"pytest: {summary}"]
    if output_path:
        lines += ["", f"The whole output: {output_path}"]
    lines += ["", "This is sent by the scheduled run itself. Nobody typed it.",
              f"To stop these, set {SWITCH}=off."]
    return "\n".join(lines)


# ------------------------------------------------------------------------------ the kept memory
def remembered(path: Path) -> list[str]:
    """The failures already reported. An unreadable file is an empty memory, never a crash."""
    try:
        held = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:                       # noqa: BLE001 - no memory is a usable state
        return []
    if isinstance(held, dict):
        held = held.get("failing", [])
    return [str(one) for one in held] if isinstance(held, list) else []


def remember(path: Path, failing: Iterable[str], *, when: datetime) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(
        {"failing": sorted(set(failing)), "written_at": when.isoformat()}, indent=2),
        encoding="utf-8")


def watch(output: str, *, known: Path, when: datetime, output_path: str = "",
          send=None, env: Mapping[str, str] | None = None) -> str | None:
    """Decide, send, and remember. Returns the kind sent, or None where there was nothing to say.

    `send(recipients, subject, body)` is the one thing this needs from the outside, so the whole
    decision can be tested without a mailbox.
    """
    env = os.environ if env is None else env
    finished = it_finished(output)
    failing = failures_in(output)
    broken, mended = what_changed(failing, remembered(known))
    kind = kind_of_alert(finished=finished, broken=broken, mended=mended, failing=failing)
    # Remembered even when nothing is sent, and NOT remembered after a run that did not finish:
    # that run checked nothing, so its empty list must not be mistaken for "all mended".
    if finished:
        remember(known, failing, when=when)
    if kind is None or not switched_on(env):
        return None
    if send is not None:
        send([recipient(env)],
             subject(kind, broken=broken, mended=mended),
             body(kind, broken=broken, mended=mended, failing=failing,
                  summary=summary_of(output), when=when, output_path=output_path))
    return kind


# ---------------------------------------------------------------------------------- the command
def _graph_send(recipients: list[str], subject_line: str, body_text: str) -> None:
    """Send through the mailbox the application already uses. Keys loaded here, never printed."""
    from raw_material_forecasting import mail, secrets_file

    secrets_file.load()
    settings = mail.settings_from_environment()
    if settings is None:
        raise RuntimeError("email is not configured: " + ", ".join(mail.missing_settings()))
    mail.GraphMailSender(settings).send(recipients, subject=subject_line, body=body_text)


def main(argv: list[str] | None = None) -> int:
    """`python -m raw_material_forecasting.suite_watch <pytest-output-file> [<log-file>]`.

    Never fails the run it reports on. A watcher that breaks the suite it watches is a watcher that
    gets switched off, so every outcome here is a line in the log and an exit code of 0.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("usage: suite_watch <pytest-output-file> [<log-file>]")
        return 0
    output_file = Path(argv[0])
    log = Path(argv[1]) if len(argv) > 1 else output_file.with_name("test_suite_runs.log")
    known = output_file.with_name("test_suite_known_failures.json")
    now = datetime.now().astimezone()
    try:
        output = output_file.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        _note(log, f"suite watch could not read {output_file.name}: {type(exc).__name__}")
        return 0
    try:
        kind = watch(output, known=known, when=now, output_path=str(output_file), send=_graph_send)
        _note(log, f"suite watch: {kind} emailed to {recipient()}" if kind
                   else "suite watch: nothing new to report")
    except Exception as exc:                # noqa: BLE001 - see the docstring
        _note(log, f"suite watch could not send: {type(exc).__name__}: {exc}")
    return 0


def _note(log: Path, text: str) -> None:
    try:
        Path(log).parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as writing:
            writing.write(f"[{datetime.now():%d/%m/%Y %H:%M:%S}] {text}\n")
    except OSError:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
