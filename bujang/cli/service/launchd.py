"""The macOS side of `bujang service`: launchd user agents (~/Library/LaunchAgents/*.plist).

A unit `name` of the systemd side is the agent `name` with dots (bujang, bujang.fakeslurm,
bujang.update), in the `gui/<uid>` domain: it
starts at login and runs while the user is logged in (macOS has no lingering). The systemd settings
map to:

    Restart=on-failure, RestartSec=5   KeepAlive={SuccessfulExit: false}, ThrottleInterval=5
    KillMode=process                   AbandonProcessGroup (the fake slurm jobs outlive a restart)
    journalctl --user -u NAME          ~/Library/Logs/bujang/NAME.log
    OnCalendar= timer                  StartCalendarInterval (a run missed while asleep happens at wake)
"""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path

WEEKDAYS = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}


def label(name: str) -> str:
    return name.replace("-", ".")


def agents_folder() -> Path:
    return Path(os.path.expanduser("~")) / "Library" / "LaunchAgents"


def plist_path(name: str) -> Path:
    return agents_folder() / f"{label(name)}.plist"


def log_path(name: str) -> Path:
    return Path(os.path.expanduser("~")) / "Library" / "Logs" / "bujang" / f"{name}.log"


def domain() -> str:
    return f"gui/{os.getuid()}"


def target(name: str) -> str:
    return f"{domain()}/{label(name)}"


def render(name: str, command: list[str], env: dict[str, str], calendar: list[dict] | None = None) -> str:
    """A LaunchAgent plist: a long running service, or a job run at `calendar` times when given"""
    agent = {
        "Label": label(name),
        "ProgramArguments": list(command),
        "EnvironmentVariables": dict(env),
        "WorkingDirectory": os.path.expanduser("~"),
        "StandardOutPath": str(log_path(name)),
        "StandardErrorPath": str(log_path(name)),
        "ProcessType": "Background",
    }
    if calendar is None:
        agent.update(
            RunAtLoad=True,
            KeepAlive={"SuccessfulExit": False},
            ThrottleInterval=5,
            AbandonProcessGroup=True,
        )
    else:
        agent.update(RunAtLoad=False, StartCalendarInterval=calendar)
    return plistlib.dumps(agent, sort_keys=False).decode()


def launchctl(*args: str, check: bool = True, quiet: bool = False) -> int:
    command = ["launchctl", *args]
    if not quiet:
        print(f"[service] {' '.join(command)}", file=sys.stderr)
    returncode = subprocess.run(command, capture_output=quiet).returncode
    if check and returncode != 0:
        raise SystemExit(f"bujang service: `{' '.join(command)}` failed ({returncode})")
    return returncode


def is_loaded(name: str) -> bool:
    return subprocess.run(["launchctl", "print", target(name)], capture_output=True).returncode == 0


def info(name: str) -> dict[str, str]:
    """`state`, `pid`, `last exit code`, ... of a loaded agent ({} when not loaded)"""
    out = subprocess.run(["launchctl", "print", target(name)], capture_output=True, text=True)
    if out.returncode != 0:
        return {}
    values = {}
    for line in out.stdout.splitlines():
        # the top level `key = value` lines of the agent (one tab deep)
        match = re.match(r"^\t([a-z][a-z ]*?) = (.*)$", line)
        if match and match.group(1) not in values:
            values[match.group(1)] = match.group(2).strip()
    return values


def is_running(name: str) -> bool:
    return info(name).get("state") == "running"


def install(name: str, text: str, start: bool) -> int:
    path = plist_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    log_path(name).parent.mkdir(parents=True, exist_ok=True)
    # unload the previous version: a reinstall picks up the new plist
    if is_loaded(name):
        launchctl("bootout", target(name), check=False)
    path.write_text(text)
    print(f"[service] wrote {path}", file=sys.stderr)
    if start:
        launchctl("enable", target(name), check=False)
        launchctl("bootstrap", domain(), str(path))
        print(f"[service] logs: tail -f {log_path(name)}", file=sys.stderr)
    else:
        print(f"[service] start it: launchctl bootstrap {domain()} {path}  (or log in again)", file=sys.stderr)
    print("[service] a LaunchAgent runs while you are logged in (no lingering on macOS)", file=sys.stderr)
    return 0


def uninstall(name: str) -> int:
    path = plist_path(name)
    if is_loaded(name):
        launchctl("bootout", target(name), check=False)
    if path.exists():
        path.unlink()
        print(f"[service] removed {path}", file=sys.stderr)
    else:
        print(f"[service] no {path}", file=sys.stderr)
    return 0


def restart(name: str) -> int:
    return launchctl("kickstart", "-k", target(name), check=False)


def start_now(name: str) -> int:
    return launchctl("kickstart", target(name), check=False)


def calendar(on_calendar: str) -> list[dict]:
    """The StartCalendarInterval of the systemd OnCalendar= values bujang documents:
    hourly, daily, weekly, `HH:MM`, `*-*-* HH:MM[:SS]`, `Sun *-*-* 04:00`, `Mon,Thu 04:00`"""
    value = on_calendar.strip().lower()
    if value == "hourly":
        return [{"Minute": 0}]
    if value == "daily":
        return [{"Hour": 0, "Minute": 0}]
    if value == "weekly":
        return [{"Weekday": 1, "Hour": 0, "Minute": 0}]
    match = re.fullmatch(r"(?:([a-z]{3}(?:,[a-z]{3})*)\s+)?(?:\*-\*-\*\s+)?(\d{1,2}):(\d{2})(?::\d{2})?", value)
    if not match or int(match.group(2)) > 23 or int(match.group(3)) > 59:
        raise SystemExit(
            f"bujang service: --on-calendar {on_calendar!r} has no launchd equivalent "
            "(use hourly, daily, weekly, HH:MM, or 'Sun 04:00')"
        )
    when = {"Hour": int(match.group(2)), "Minute": int(match.group(3))}
    if not match.group(1):
        return [when]
    days = match.group(1).split(",")
    unknown = [day for day in days if day not in WEEKDAYS]
    if unknown:
        raise SystemExit(f"bujang service: --on-calendar {on_calendar!r}: unknown day {unknown[0]!r}")
    return [{"Weekday": WEEKDAYS[day], **when} for day in days]
