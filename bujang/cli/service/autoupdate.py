"""`bujang service auto-update`: run `bujang service update` from a systemd user timer.

    bujang service auto-update                          # daily, ~/.config/systemd/user/bujang-update.timer
    bujang service auto-update --on-calendar weekly     # any systemd OnCalendar= value
    bujang service auto-update --print                  # show the units, change nothing
    bujang service auto-update --uninstall              # stop and remove the timer
    bujang service auto-update --run-now                # also run an update now

Two units: `bujang-update.service` (oneshot, runs `bujang service update`) and `bujang-update.timer`.
The timer is Persistent: a run missed while the machine was off happens at the next boot / login, and
a random delay spreads the runs. Its logs: `journalctl --user -u bujang-update`.

On macOS it is a launchd agent (~/Library/LaunchAgents/bujang.update.plist) with a
StartCalendarInterval: --on-calendar takes hourly, daily, weekly, HH:MM or `Sun 04:00`, --delay is
ignored, and a run missed while the Mac sleeps happens at wake.
"""

from __future__ import annotations

import shutil
import sys
from dataclasses import dataclass

from argklass.arguments import argument
from argklass.command import Command

from . import common

UPDATE_UNIT = "bujang-update"


def render_service(command: list[str], env: dict[str, str]) -> str:
    lines = [
        "# written by `bujang service auto-update`: rewrite it with the same command, remove it with --uninstall",
        "[Unit]",
        "Description=Update bujang from PyPI and restart its services",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=oneshot",
        "WorkingDirectory=%h",
        *[f"Environment={common._quote(f'{key}={value}')}" for key, value in env.items()],
        f"ExecStart={' '.join(common._quote(word) for word in command)}",
        "",
    ]
    return "\n".join(lines)


def render_timer(on_calendar: str, delay: str) -> str:
    lines = [
        "# written by `bujang service auto-update`",
        "[Unit]",
        "Description=Update bujang periodically",
        "",
        "[Timer]",
        f"OnCalendar={on_calendar}",
        f"RandomizedDelaySec={delay}",
        "Persistent=true",
        f"Unit={UPDATE_UNIT}.service",
        "",
        "[Install]",
        "WantedBy=timers.target",
        "",
    ]
    return "\n".join(lines)


class AutoUpdate(Command):
    """Update bujang periodically (a systemd user timer running `bujang service update`)"""

    name: str = "auto-update"

    @dataclass
    class Arguments:
        on_calendar: str = "daily"  # when to check, a systemd OnCalendar= value (daily, weekly, *-*-* 04:00)
        delay: str = "1h"  # RandomizedDelaySec= of the timer
        unit: list[str] = argument(action="append", default=[])  # unit to restart, repeatable (default: both)
        env: list[str] = argument(action="append", default=[])  # more environment, KEY=VALUE, repeatable
        no_start: bool = False  # write the units, do not enable the timer
        run_now: bool = False  # also run an update now
        print: bool = False  # print the units and change nothing
        uninstall: bool = False  # stop, disable and remove the timer and its service

    @staticmethod
    def execute(opts) -> int:
        if common.backend() == "launchd":
            return _execute_launchd(opts)
        folder = common.units_folder()
        if opts.uninstall:
            if shutil.which("systemctl") is not None:
                common.systemctl("disable", "--now", f"{UPDATE_UNIT}.timer", check=False)
            for suffix in ("timer", "service"):
                path = folder / f"{UPDATE_UNIT}.{suffix}"
                if path.exists():
                    path.unlink()
                    print(f"[service] removed {path}", file=sys.stderr)
            if shutil.which("systemctl") is not None:
                common.systemctl("daemon-reload", check=False)
            return 0

        service = render_service(_update_command(opts), common.captured_env(opts.env))
        timer = render_timer(opts.on_calendar, opts.delay)
        if opts.print:
            print(f"# {folder / f'{UPDATE_UNIT}.service'}\n{service}")
            print(f"# {folder / f'{UPDATE_UNIT}.timer'}\n{timer}")
            return 0

        if shutil.which("systemctl") is None:
            print("bujang service: systemctl not found (systemd only)", file=sys.stderr)
            return 1
        folder.mkdir(parents=True, exist_ok=True)
        for suffix, text in (("service", service), ("timer", timer)):
            path = folder / f"{UPDATE_UNIT}.{suffix}"
            path.write_text(text)
            print(f"[service] wrote {path}", file=sys.stderr)
        common.systemctl("daemon-reload")
        if opts.no_start:
            print(f"[service] enable it: systemctl --user enable --now {UPDATE_UNIT}.timer", file=sys.stderr)
        else:
            common.systemctl("enable", "--now", f"{UPDATE_UNIT}.timer")
            print(f"[service] next run: systemctl --user list-timers {UPDATE_UNIT}.timer", file=sys.stderr)
        if opts.run_now:
            # --no-block: the update restarts units, do not wait on it from here
            common.systemctl("start", "--no-block", f"{UPDATE_UNIT}.service")
        print(f"[service] logs: journalctl --user -u {UPDATE_UNIT}", file=sys.stderr)
        return 0


def _update_command(opts) -> list[str]:
    from ...server.update import install_method

    method = install_method()
    if method["command"] is None:
        print(f"[service] WARNING: the timer will not update this installation: {method['hint']}", file=sys.stderr)
    command = [*common.bujang_command(), "service", "update"]
    for unit in opts.unit:
        command += ["--unit", unit]
    return command


def _execute_launchd(opts) -> int:
    from . import launchd

    if opts.uninstall:
        return launchd.uninstall(UPDATE_UNIT)
    calendar = launchd.calendar(opts.on_calendar)
    text = launchd.render(UPDATE_UNIT, _update_command(opts), common.captured_env(opts.env), calendar=calendar)
    if opts.print:
        print(f"# {launchd.plist_path(UPDATE_UNIT)}\n{text}")
        return 0
    if not common.can_manage():
        print("bujang service: launchctl not found", file=sys.stderr)
        return 1
    launchd.install(UPDATE_UNIT, text, start=not opts.no_start)
    if opts.run_now and not opts.no_start:
        launchd.start_now(UPDATE_UNIT)
    return 0


COMMANDS = AutoUpdate
