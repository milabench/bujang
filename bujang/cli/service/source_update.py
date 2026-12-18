"""`bujang service update` for a source checkout (an editable install): pull, rebuild, restart.

    bujang service update              # pull the upstream branch when it has new commits, rebuild, restart
    bujang service update --check      # fetch and say how far behind the checkout is, change nothing
    bujang service update --force      # rebuild the UI, reinstall and restart even when up to date

A checkout with local changes to tracked files (or a merge in progress) is left alone: nothing is pulled,
built or restarted. Untracked files do not count. The pull is a fast-forward of the branch's upstream
(`git merge --ff-only @{u}`): a branch with local commits that diverged from it is not updated either.

After the pull, only what changed since the last update is redone, so an interrupted update finishes at
the next run (the last commit of each part is kept in <cache>/bujang/source-update.json):

* the UI (`ui/`): `npm ci` when `ui/package-lock.json` changed or `ui/node_modules` is missing, then
  `npm run build:app` (into bujang/cli/serve/static, not tracked);
* the packaging (pyproject.toml, setup.py, the plugins' ones): the environment is reinstalled, so new
  dependencies and the new version number are picked up (`uv tool upgrade bujang --reinstall-package ...`
  for a uv tool, `pip install -e` / `uv pip install -e` for a virtual environment);
* the running units: restarted when the checkout moved since they were last restarted by this command.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

from . import update as cli_update

GIT_TIMEOUT = 120
BUILD_TIMEOUT = 900

UI_PATHS = ["ui"]
PACKAGING_PATHS = ["pyproject.toml", "setup.py", "plugins/*/pyproject.toml", "plugins/*/setup.py"]


def log(message: str):
    cli_update.log(message)


def package_root() -> str:
    import bujang

    return os.path.dirname(os.path.dirname(os.path.abspath(bujang.__file__)))


def git(root: str, *args: str, timeout: float = GIT_TIMEOUT) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, timeout=timeout)


def git_out(root: str, *args: str) -> str | None:
    proc = git(root, *args)
    return proc.stdout.strip() if proc.returncode == 0 else None


def repo_root() -> str | None:
    if shutil.which("git") is None:
        return None
    return git_out(package_root(), "rev-parse", "--show-toplevel")


def dirty_files(root: str) -> list[str]:
    """Tracked files with local changes (staged or not, conflicts included); untracked files do not count"""
    out = git_out(root, "status", "--porcelain", "--untracked-files=no")
    return [line[3:] for line in (out or "").splitlines() if line.strip()]


def last_commit(root: str, paths: list[str]) -> str:
    """The last commit of HEAD that touched `paths` ('' when none did)"""
    return git_out(root, "log", "-1", "--format=%H", "HEAD", "--", *paths) or ""


# ── what the last update did ─────────────────────────────────────────


def state_path() -> str:
    return os.path.join(os.path.dirname(cli_update.lock_path()), "source-update.json")


def load_state(root: str) -> dict:
    try:
        with open(state_path()) as f:
            return json.load(f).get(root, {})
    except (OSError, ValueError):
        return {}


def save_state(root: str, values: dict):
    path = state_path()
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data[root] = {**data.get(root, {}), **values}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


# ── the steps ─────────────────────────────────────────────────────────


def run(command: list[str], cwd: str | None = None, timeout: float = BUILD_TIMEOUT) -> int:
    log(f"running: {' '.join(command)}" + (f" (in {cwd})" if cwd else ""))
    try:
        return subprocess.run(command, cwd=cwd, timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        log(f"{command[0]} did not finish in {timeout}s")
        return 1
    except FileNotFoundError:
        log(f"{command[0]} is not on PATH")
        return 127


def build_ui(root: str, changed: list[str]) -> int:
    ui = os.path.join(root, "ui")
    if not os.path.isfile(os.path.join(ui, "package.json")):
        log("no ui/package.json: no UI to build")
        return 0
    npm = shutil.which("npm")
    if npm is None:
        log("npm is not on PATH: cannot build the UI (add Node to the PATH of the unit)")
        return 127
    if "ui/package-lock.json" in changed or not os.path.isdir(os.path.join(ui, "node_modules")):
        code = run([npm, "ci"], cwd=ui)
        if code != 0:
            return code
    return run([npm, "run", "build:app"], cwd=ui)


def reinstall_command(root: str) -> list[str] | None:
    """The command that reinstalls the editable bujang of this environment (new dependencies, new version)"""
    uv = shutil.which("uv")
    packages = ["bujang"]
    plugins = os.path.join(root, "plugins")
    if os.path.isdir(plugins):
        packages += sorted(name for name in os.listdir(plugins) if name.startswith("bujang-"))
    if uv and os.path.exists(os.path.join(sys.prefix, "uv-receipt.toml")):
        command = [uv, "tool", "upgrade", "bujang"]
        for name in packages:
            command += ["--reinstall-package", name]
        return command
    try:
        import pip  # noqa: F401

        return [sys.executable, "-m", "pip", "install", "-e", root]
    except ImportError:
        pass
    if uv and sys.prefix != sys.base_prefix:
        return [uv, "pip", "install", "--python", sys.executable, "-e", root]
    return None


def reinstall(root: str) -> int:
    command = reinstall_command(root)
    if command is None:
        log(f"cannot tell how this environment was made: reinstall {root} yourself")
        return 2
    return run(command)


# ── the command ───────────────────────────────────────────────────────


def run_source_update(check: bool = False, force: bool = False, restart: bool = True, units: list[str] = ()) -> int:
    root = repo_root()
    if root is None:
        log(f"{package_root()} is not a git checkout (or git is not on PATH): update it yourself")
        return 2
    branch = git_out(root, "rev-parse", "--abbrev-ref", "HEAD")
    upstream = git_out(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    log(f"installed: source checkout {root} ({branch or 'detached HEAD'})")
    if not upstream:
        log(f"{branch or 'HEAD'} has no upstream branch: nothing to pull from")
        return 2

    fetched = git(root, "fetch", "--quiet")
    if fetched.returncode != 0:
        log(f"git fetch failed: {fetched.stderr.strip()}")
        return 1
    behind = int(git_out(root, "rev-list", "--count", "HEAD..@{u}") or 0)
    ahead = int(git_out(root, "rev-list", "--count", "@{u}..HEAD") or 0)
    dirty = dirty_files(root)
    log(f"{behind} commit(s) behind {upstream}" + (f", {ahead} ahead" if ahead else ""))

    if dirty:
        shown = ", ".join(dirty[:5]) + (f" and {len(dirty) - 5} more" if len(dirty) > 5 else "")
        log(f"local changes ({shown}): not updating; commit or stash them")
        return 0
    if check:
        log("an update is available" if behind else "up to date")
        return 0
    if behind and ahead:
        log(f"{branch} and {upstream} diverged: not updating (rebase or merge it yourself)")
        return 1

    from filelock import FileLock, Timeout

    path = cli_update.lock_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with FileLock(path, timeout=0):
            return _update(root, upstream, behind, force, restart, units)
    except Timeout:
        log(f"another update is running ({path})")
        return 1


def _update(root: str, upstream: str, behind: int, force: bool, restart: bool, units) -> int:
    previous = git_out(root, "rev-parse", "HEAD")
    if behind:
        merged = git(root, "merge", "--ff-only", "--quiet", "@{u}")
        if merged.returncode != 0:
            log(f"git merge --ff-only {upstream} failed: {merged.stderr.strip()}")
            return 1
    head = git_out(root, "rev-parse", "HEAD")
    if head != previous:
        log(f"pulled {previous[:10]} -> {head[:10]}")

    state = load_state(root)
    changed: list[str] = []
    if state.get("head") and state["head"] != head:
        changed = (git_out(root, "diff", "--name-only", state["head"], head) or "").splitlines()

    ui_commit = last_commit(root, UI_PATHS)
    static = os.path.join(root, "bujang", "cli", "serve", "static", "index.html")
    if force or state.get("ui") != ui_commit or not os.path.isfile(static):
        code = build_ui(root, changed)
        if code != 0:
            log("the UI build failed: the service keeps running the previous version")
            return code
        save_state(root, {"ui": ui_commit})

    packaging = last_commit(root, PACKAGING_PATHS)
    if force or state.get("packaging") != packaging:
        code = reinstall(root)
        if code != 0:
            log("the reinstall failed: the service keeps running the previous version")
            return code
        save_state(root, {"packaging": packaging})

    if not force and state.get("head") == head:
        log("up to date")
        return 0
    if not restart:
        log("not restarting (--no-restart)")
        save_state(root, {"head": head})
        return 0
    code = cli_update.restart_units(list(units) or [cli_update.common.SERVE_UNIT, cli_update.common.SLURM_UNIT])
    if code == 0:
        save_state(root, {"head": head})
    return code
