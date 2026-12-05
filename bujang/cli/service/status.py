"""`bujang service status`: the installed version, the latest release, and the state of the bujang user units."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass

from argklass.command import Command

from . import common
from .autoupdate import UPDATE_UNIT


def _systemctl_show(unit: str, *props: str) -> dict[str, str]:
    out = subprocess.run(
        ["systemctl", "--user", "show", unit, *[f"--property={p}" for p in props]],
        capture_output=True,
        text=True,
    )
    values = {}
    for line in out.stdout.splitlines():
        key, _, value = line.partition("=")
        values[key] = value
    return values


def _linger() -> str:
    import getpass

    if shutil.which("loginctl") is None:
        return "unknown"
    out = subprocess.run(
        ["loginctl", "show-user", getpass.getuser(), "--property=Linger", "--value"], capture_output=True, text=True
    )
    return out.stdout.strip() or "unknown"


class Status(Command):
    """The installed bujang, the latest release and the state of its user services"""

    name: str = "status"

    @dataclass
    class Arguments:
        offline: bool = False  # do not ask PyPI for the latest release

    @staticmethod
    def execute(opts) -> int:
        from ...server import update

        method = update.install_method()
        current = update.installed_version() or update.current_version()
        print(f"bujang     {current}  ({method['kind']}: {' '.join(common.bujang_command())})")
        if not opts.offline:
            try:
                latest = update.fetch_latest(timeout=10)
                note = "  <- update available: bujang service update" if update.is_newer(latest, current) else ""
                print(f"latest     {latest}{note}")
            except Exception as exc:
                print(f"latest     unknown (cannot reach PyPI: {type(exc).__name__})")

        if common.backend() == "launchd":
            return _launchd_status()
        if shutil.which("systemctl") is None:
            print("systemd    not found: no units")
            return 0

        folder = common.units_folder()
        for name in (common.SERVE_UNIT, common.SLURM_UNIT):
            if not (folder / f"{name}.service").exists():
                print(f"{name:<18} not installed")
                continue
            info = _systemctl_show(f"{name}.service", "ActiveState", "SubState", "UnitFileState")
            print(f"{name:<18} {info.get('ActiveState')} ({info.get('SubState')}), {info.get('UnitFileState')}")

        if (folder / f"{UPDATE_UNIT}.timer").exists():
            timer = _systemctl_show(f"{UPDATE_UNIT}.timer", "ActiveState", "TimersCalendar", "NextElapseUSecRealtime")
            last = _systemctl_show(f"{UPDATE_UNIT}.service", "Result", "ExecMainExitTimestamp")
            print(
                f"{'auto-update':<18} {timer.get('ActiveState')}, next {timer.get('NextElapseUSecRealtime') or '?'}, "
                f"last {last.get('ExecMainExitTimestamp') or 'never'} ({last.get('Result')})"
            )
        else:
            print(f"{'auto-update':<18} off (bujang service auto-update)")
        print(f"{'linger':<18} {_linger()}  (yes: the units keep running after logout)")
        return 0


def _launchd_status() -> int:
    from . import launchd

    for name in (common.SERVE_UNIT, common.SLURM_UNIT, UPDATE_UNIT):
        label = "auto-update" if name == UPDATE_UNIT else name
        if not launchd.plist_path(name).exists():
            hint = "  (bujang service auto-update)" if name == UPDATE_UNIT else ""
            print(f"{label:<18} not installed{hint}")
            continue
        info = launchd.info(name)
        if not info:
            print(f"{label:<18} not loaded ({launchd.plist_path(name)})")
            continue
        pid = f", pid {info['pid']}" if info.get("pid") else ""
        last = info.get("last exit code", "never exited")
        print(f"{label:<18} {info.get('state', '?')}{pid}, last exit: {last}")
    print(f"{'logs':<18} {launchd.log_path('<name>')}")
    print(f"{'linger':<18} n/a on macOS: the agents run while you are logged in")
    return 0


COMMANDS = Status
