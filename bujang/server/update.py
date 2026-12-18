"""Update check and self-update of bujang (the /update routes).

``GET /update`` compares the running version with the latest release on PyPI. The answer of PyPI
is cached in ``<local folder>/.sys/update_check.json`` and asked again once a day (an hour after
a failure); ``?force=1`` asks now. ``BUJANG_UPDATE_CHECK=0`` turns the check off: nothing is sent.

``POST /update`` upgrades the installed package with the tool that installed it (``uv tool
upgrade bujang`` for ``uv tool install``, pip / uv pip in a virtual environment), then restarts
``bujang serve`` when the server gave a restart handler. It answers 403 unless the settings are
writable, and 409 for a source checkout (editable install: ``git pull`` updates it).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

from ..errors import BujangError

PACKAGE = "bujang"
PYPI_URL = f"https://pypi.org/pypi/{PACKAGE}/json"
CHECK_FILE = "update_check.json"
CHECK_INTERVAL = 24 * 3600
RETRY_INTERVAL = 3600
UPGRADE_TIMEOUT = 600

log = logging.getLogger("bujang")


def check_enabled() -> bool:
    return os.environ.get("BUJANG_UPDATE_CHECK", "1").strip().lower() not in ("", "0", "false", "no")


def current_version() -> str:
    from .. import __version__

    return __version__


def _key(version: str):
    try:
        from packaging.version import Version

        return (0, Version(version))
    except Exception:
        return (1, tuple(int(n) for n in re.findall(r"\d+", version)))


def is_newer(latest: str | None, current: str) -> bool:
    if not latest:
        return False
    try:
        return _key(latest) > _key(current)
    except TypeError:
        return False


def fetch_latest(timeout: float = 5.0) -> str:
    """The latest release of bujang on PyPI (pre-releases excluded by PyPI)"""
    request = urllib.request.Request(PYPI_URL, headers={"Accept": "application/json", "User-Agent": PACKAGE})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.load(response)
    return str(data["info"]["version"])


#
# How bujang was installed
#
def _direct_url() -> dict:
    try:
        from importlib.metadata import distribution

        text = distribution(PACKAGE).read_text("direct_url.json")
        return json.loads(text) if text else {}
    except Exception:
        return {}


def install_method() -> dict:
    """{kind, command}: the command that upgrades this installation (None when there is none)

    kinds: ``editable`` (a source checkout), ``uv-tool`` (uv tool install), ``pip``,
    ``uv-pip`` (a uv virtual environment without pip), ``unknown``.
    """
    direct = _direct_url()
    # the code runs from outside site-packages: a checkout (a bujang.egg-info in the working
    # folder can hide the metadata of the editable install)
    package_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    in_site = any(part in ("site-packages", "dist-packages") for part in package_dir.split(os.sep))
    if direct.get("dir_info", {}).get("editable") or not in_site:
        return {"kind": "editable", "command": None, "hint": "a source checkout: bujang service update pulls it"}

    uv = shutil.which("uv")
    if os.path.exists(os.path.join(sys.prefix, "uv-receipt.toml")) and uv:
        return {"kind": "uv-tool", "command": [uv, "tool", "upgrade", PACKAGE], "hint": None}

    try:
        import pip  # noqa: F401

        has_pip = True
    except ImportError:
        has_pip = False
    if has_pip:
        return {"kind": "pip", "command": [sys.executable, "-m", "pip", "install", "-U", PACKAGE], "hint": None}
    if uv and sys.prefix != sys.base_prefix:
        return {
            "kind": "uv-pip",
            "command": [uv, "pip", "install", "--python", sys.executable, "-U", PACKAGE],
            "hint": None,
        }
    return {"kind": "unknown", "command": None, "hint": f"upgrade the {PACKAGE} package with your installer"}


def installed_version() -> str | None:
    """The version on disk, read by a fresh interpreter (the running one keeps the old metadata)"""
    code = f"import importlib.metadata as m; print(m.version({PACKAGE!r}))"
    try:
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    except Exception:
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


class UpdateService:
    """The /update routes of a Bujang instance (see the module docstring)"""

    def __init__(self, bujang):
        self.bujang = bujang
        # set by `bujang serve`: stops the server and starts the new version in its place
        self.restart_handler = None
        self._lock = threading.Lock()
        self._running = False
        self._fetch = fetch_latest

    def _can_update(self, method: dict) -> tuple[bool, str | None]:
        if not self.bujang.settings_writable:
            return False, "this server does not allow updates (read-only settings)"
        if not self.bujang.server_info.get("standalone"):
            return False, f"{PACKAGE} runs inside another application: update it there"
        if method["command"] is None:
            return False, method["hint"]
        return True, None

    def check(self, force=None) -> dict:
        current = current_version()
        method = install_method()
        can_update, reason = self._can_update(method)
        out = {
            "enabled": check_enabled(),
            "current": current,
            "latest": None,
            "update_available": False,
            "checked_at": None,
            "error": None,
            "install": {"kind": method["kind"], "command": method["command"], "hint": method["hint"]},
            "can_update": can_update,
            "reason": reason,
            "running": self._running,
        }
        if not out["enabled"]:
            return out

        force = str(force or "").lower() in ("1", "true", "yes")
        with self.bujang.system_file(None, CHECK_FILE, {}) as state:
            if state is False:  # lock timeout: report what we have
                return out
            now = time.time()
            last = float(state.get("checked_at") or 0)
            wait = RETRY_INTERVAL if state.get("error") else CHECK_INTERVAL
            if force or not last or now - last > wait:
                try:
                    state.update(latest=self._fetch(), error=None)
                except Exception as exc:
                    log.info("bujang: update check failed: %s", exc)
                    state["error"] = f"cannot reach PyPI ({type(exc).__name__})"
                state["checked_at"] = now
            out.update(latest=state.get("latest"), checked_at=state.get("checked_at"), error=state.get("error"))
        out["update_available"] = is_newer(out["latest"], current)
        return out

    def upgrade(self, request=None) -> dict:
        self.bujang.settings.require_writable(request)
        method = install_method()
        can_update, reason = self._can_update(method)
        if not can_update:
            raise BujangError(409 if method["kind"] in ("editable", "unknown") else 403, reason)

        with self._lock:
            if self._running:
                raise BujangError(409, "an update is already running")
            self._running = True
        previous = current_version()
        try:
            proc = subprocess.run(method["command"], capture_output=True, text=True, timeout=UPGRADE_TIMEOUT)
        except subprocess.TimeoutExpired:
            self._running = False
            raise BujangError(504, f"the update did not finish in {UPGRADE_TIMEOUT}s") from None
        except Exception as exc:
            self._running = False
            raise BujangError(500, f"cannot run the update: {exc}") from None

        output = (proc.stdout + proc.stderr)[-4000:]
        if proc.returncode != 0:
            self._running = False
            return {"success": False, "command": method["command"], "output": output, "previous": previous}

        installed = installed_version()
        changed = bool(installed and installed != previous)
        restart = bool(changed and self.restart_handler)
        if restart:
            # after the response went out
            threading.Timer(1.0, self.restart_handler).start()
        else:
            self._running = False
        return {
            "success": True,
            "command": method["command"],
            "output": output,
            "previous": previous,
            "installed": installed,
            "restarting": restart,
        }
