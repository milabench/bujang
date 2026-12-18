"""`bujang service update`: upgrade the installed bujang from PyPI, then restart its services.

    bujang service update              # upgrade when PyPI has a newer release, restart the active units
    bujang service update --check      # say whether one is out, change nothing
    bujang service update --force      # run the installer even when PyPI says up to date
    bujang service update --no-restart

The upgrade uses the tool that installed bujang (`uv tool upgrade bujang`, pip or `uv pip`), the same
as the Update button of the UI. A source checkout (editable install) is pulled and rebuilt instead,
unless it has local changes: see `source_update`. The units restarted are the bujang user units that are running
(`bujang`, `bujang-fakeslurm`, or the ones given with --unit), only when the version changed. Jobs
keep running: the fake slurm unit uses KillMode=process. `bujang service auto-update` runs this
command from a systemd timer (a launchd agent on macOS).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass

from argklass.arguments import argument
from argklass.command import Command

from . import common

UPGRADE_TIMEOUT = 900
# after a restart, a unit still active this long later is taken as started
SETTLE_SECONDS = 5


def log(message: str):
    print(f"[update] {message}", file=sys.stderr, flush=True)


def lock_path() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "bujang", "update.lock")


def unit_active(name: str) -> bool:
    return common.is_active(name)


def restart_units(units: list[str]) -> int:
    """Restart the active units among `units`; 1 when one of them is not running a few seconds later"""
    if not common.can_manage():
        log("no systemctl / launchctl: restart bujang yourself")
        return 0
    active = [name for name in units if unit_active(name)]
    if not active:
        log(f"no running unit among {', '.join(units)}: nothing to restart")
        return 0
    for name in active:
        common.restart(name)
    time.sleep(SETTLE_SECONDS)
    failed = [name for name in active if not unit_active(name)]
    for name in failed:
        log(f"{name} is not running after the restart: {common.logs_hint(name)}")
    return 1 if failed else 0


def run_update(check: bool = False, force: bool = False, restart: bool = True, units: list[str] = ()) -> int:
    from ...server import update

    units = list(units) or [common.SERVE_UNIT, common.SLURM_UNIT]
    method = update.install_method()
    if method["kind"] == "editable":
        from .source_update import run_source_update

        return run_source_update(check=check, force=force, restart=restart, units=units)
    previous = update.installed_version() or update.current_version()
    log(f"installed: {previous} ({method['kind']})")

    try:
        latest = update.fetch_latest(timeout=15)
    except Exception as exc:
        log(f"cannot reach PyPI ({type(exc).__name__}: {exc})")
        if not force:
            return 1
        latest = None
    else:
        log(f"latest on PyPI: {latest}")

    newer = update.is_newer(latest, previous)
    if check:
        log("an update is available" if newer else "up to date")
        if newer and method["command"] is None:
            log(f"but this installation cannot be updated by bujang: {method['hint']}")
        return 0
    if not newer and not force:
        log("up to date")
        return 0
    if method["command"] is None:
        log(f"cannot update this installation: {method['hint']}")
        return 2

    from filelock import FileLock, Timeout

    path = lock_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with FileLock(path, timeout=0):
            log(f"running: {' '.join(method['command'])}")
            try:
                proc = subprocess.run(method["command"], timeout=UPGRADE_TIMEOUT)
            except subprocess.TimeoutExpired:
                log(f"the upgrade did not finish in {UPGRADE_TIMEOUT}s")
                return 1
            if proc.returncode != 0:
                log(f"the upgrade failed ({proc.returncode}); {previous} is still installed")
                return proc.returncode
    except Timeout:
        log(f"another update is running ({path})")
        return 1

    installed = update.installed_version()
    if not installed or installed == previous:
        log(f"still {installed or previous}: nothing to restart")
        return 0
    log(f"updated {previous} -> {installed}")
    if not restart:
        log("not restarting (--no-restart)")
        return 0
    return restart_units(units)


class Update(Command):
    """Upgrade bujang (from PyPI, or git pull a source checkout) and restart its running services"""

    name: str = "update"

    @dataclass
    class Arguments:
        check: bool = False  # only say whether an update is available
        force: bool = False  # run the installer even when PyPI says up to date
        no_restart: bool = False  # do not restart the units after the upgrade
        unit: list[str] = argument(action="append", default=[])  # unit to restart, repeatable (default: both)

    @staticmethod
    def execute(opts) -> int:
        return run_update(check=opts.check, force=opts.force, restart=not opts.no_restart, units=opts.unit)


COMMANDS = Update
