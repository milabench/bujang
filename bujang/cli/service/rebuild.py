"""`bujang service rebuild`: bring the services of a source checkout (an editable install) up to date.

    bujang service rebuild              # build the UI, restart the running units
    bujang service rebuild --pull       # git pull --ff-only first
    bujang service rebuild --sync       # also reinstall the Python dependencies (uv sync / pip install -e)
    bujang service rebuild --no-build   # only restart
    bujang service rebuild --no-restart

`systemctl --user restart bujang` reloads the Python code of a checkout but not its UI: `bujang serve`
serves the bundle in bujang/cli/serve/static, which only `npm run build:app` (in ui/) writes. This
command builds it (npm install first when ui/node_modules is missing or older than the lock file),
then restarts the running bujang units like `bujang service update` does. An install from PyPI comes
with its UI built: use `bujang service update` for it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from argklass.arguments import argument
from argklass.command import Command

from . import common
from . import update as cli_update

STEP_TIMEOUT = 900


def log(message: str):
    print(f"[rebuild] {message}", file=sys.stderr, flush=True)


def checkout_root() -> Path:
    """The source checkout bujang runs from: the folder above the bujang package"""
    import bujang

    return Path(bujang.__file__).resolve().parent.parent


def run(command: list[str], cwd: Path) -> int:
    log(f"{cwd}: {' '.join(command)}")
    try:
        return subprocess.run(command, cwd=str(cwd), timeout=STEP_TIMEOUT).returncode
    except subprocess.TimeoutExpired:
        log(f"did not finish in {STEP_TIMEOUT}s")
        return 1


def needs_npm_install(ui_dir: Path) -> bool:
    """node_modules missing, or older than package-lock.json (a pull changed the dependencies)"""
    marker = ui_dir / "node_modules" / ".package-lock.json"
    if not marker.exists():
        return True
    lock = ui_dir / "package-lock.json"
    return lock.exists() and lock.stat().st_mtime > marker.stat().st_mtime


def sync_command(root: Path) -> list[str]:
    """Reinstall the checkout and its dependencies in the environment bujang runs in"""
    uv = shutil.which("uv")
    if uv and (root / "uv.lock").exists() and Path(sys.prefix).resolve() == (root / ".venv").resolve():
        return [uv, "sync", "--all-extras"]
    if uv:
        return [uv, "pip", "install", "--python", sys.executable, "-e", str(root)]
    return [sys.executable, "-m", "pip", "install", "-e", str(root)]


def run_rebuild(
    pull: bool = False, sync: bool = False, build: bool = True, restart: bool = True, units: list[str] = ()
) -> int:
    from ...server import update

    units = list(units) or [common.SERVE_UNIT, common.SLURM_UNIT]
    method = update.install_method()
    if method["kind"] != "editable":
        log(f"bujang is not a source checkout here ({method['kind']}): use `bujang service update`")
        return 2
    root = checkout_root()
    ui_dir = root / "ui"
    log(f"checkout: {root}")

    from filelock import FileLock, Timeout

    path = cli_update.lock_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with FileLock(path, timeout=0):
            if pull:
                git = shutil.which("git")
                if git is None:
                    log("--pull needs git")
                    return 1
                if (code := run([git, "pull", "--ff-only"], root)) != 0:
                    log("git pull failed: nothing rebuilt")
                    return code
            if sync and (code := run(sync_command(root), root)) != 0:
                log("the reinstall failed: nothing rebuilt")
                return code
            if build:
                if not (ui_dir / "package.json").exists():
                    log(f"no UI sources in {ui_dir}: nothing to build")
                    return 1
                npm = shutil.which("npm")
                if npm is None:
                    log("building the UI needs npm (Node.js) in PATH")
                    return 1
                if needs_npm_install(ui_dir) and (code := run([npm, "install"], ui_dir)) != 0:
                    log("npm install failed: the UI was not rebuilt")
                    return code
                if (code := run([npm, "run", "build:app"], ui_dir)) != 0:
                    log("the UI build failed: the services keep the previous one")
                    return code
    except Timeout:
        log(f"an update or rebuild is running ({path})")
        return 1

    if not restart:
        log("not restarting (--no-restart)")
        return 0
    return cli_update.restart_units(units)


class Rebuild(Command):
    """Rebuild the UI of a source checkout and restart its running services"""

    name: str = "rebuild"

    @dataclass
    class Arguments:
        pull: bool = False  # git pull --ff-only in the checkout first
        sync: bool = False  # reinstall the checkout and its dependencies (uv sync, or pip install -e)
        no_build: bool = False  # do not build the UI
        no_restart: bool = False  # do not restart the units
        unit: list[str] = argument(action="append", default=[])  # unit to restart, repeatable (default: both)

    @staticmethod
    def execute(opts) -> int:
        return run_rebuild(
            pull=opts.pull, sync=opts.sync, build=not opts.no_build, restart=not opts.no_restart, units=opts.unit
        )


COMMANDS = Rebuild
