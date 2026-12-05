"""What `bujang service serve` and `bujang service slurm` share: the systemd user units on Linux,
the launchd user agents on macOS (launchd.py)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SERVE_UNIT = "bujang"
SLURM_UNIT = "bujang-fakeslurm"
# the BUJANG_* variables not copied into the unit file, which other users may read
SECRET_HINTS = ("SECRET", "TOKEN", "PASSWORD", "SESSION", "KEY")
RC_BEGIN = "# >>> bujang fake slurm shims >>>"
RC_END = "# <<< bujang fake slurm shims <<<"


def backend() -> str:
    """`launchd` on macOS, `systemd` elsewhere"""
    return "launchd" if sys.platform == "darwin" else "systemd"


def units_folder() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "systemd" / "user"


def bujang_command() -> list[str]:
    """The `bujang` of this environment, as an absolute command line"""
    script = Path(sys.executable).parent / "bujang"
    if script.is_file() and os.access(script, os.X_OK):
        return [str(script)]
    found = shutil.which("bujang")
    if found:
        return [os.path.abspath(found)]
    return [sys.executable, "-c", "from bujang.cli import main_force; main_force()"]


def _quote(value: str) -> str:
    """A word of a systemd ExecStart= / Environment= line"""
    value = value.replace("%", "%%")
    if value and not any(c in value for c in " \t\"'\\;$"):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def captured_env(extra: list[str], path_first: str | None = None) -> dict[str, str]:
    """PATH and the BUJANG_* variables of this shell, then the --env KEY=VALUE"""
    env = {}
    path = os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    if path_first:
        path = os.pathsep.join([path_first, *[p for p in path.split(os.pathsep) if p != path_first]])
    env["PATH"] = path
    for key, value in sorted(os.environ.items()):
        if key.startswith("BUJANG_") and not any(hint in key for hint in SECRET_HINTS):
            env[key] = value
    for item in extra:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise SystemExit(f"bujang service: --env {item!r}: expected KEY=VALUE")
        env[key] = value
    return env


def render_unit(description: str, command: list[str], env: dict[str, str]) -> str:
    lines = [
        "# written by `bujang service`: rewrite it with the same command, remove it with --uninstall",
        "[Unit]",
        f"Description={description}",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        "WorkingDirectory=%h",
        *[f"Environment={_quote(f'{key}={value}')}" for key, value in env.items()],
        f"ExecStart={' '.join(_quote(word) for word in command)}",
        "Restart=on-failure",
        "RestartSec=5",
        # the jobs of the fake slurm run in sessions of their own: let them outlive a restart
        "KillMode=process",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ]
    return "\n".join(lines)


def render(name: str, description: str, command: list[str], env: dict[str, str]) -> str:
    """The service definition of this platform: a systemd unit, or a launchd plist"""
    if backend() == "launchd":
        from . import launchd

        return launchd.render(name, command, env)
    return render_unit(description, command, env)


def systemctl(*args: str, check: bool = True) -> int:
    command = ["systemctl", "--user", *args]
    print(f"[service] {' '.join(command)}", file=sys.stderr)
    returncode = subprocess.run(command).returncode
    if check and returncode != 0:
        raise SystemExit(f"bujang service: `{' '.join(command)}` failed ({returncode})")
    return returncode


def install(name: str, text: str, start: bool) -> int:
    if backend() == "launchd":
        from . import launchd

        return launchd.install(name, text, start)
    if shutil.which("systemctl") is None:
        print("bujang service: systemctl not found (systemd only). The unit would be:\n", file=sys.stderr)
        print(text)
        return 1
    path = units_folder() / f"{name}.service"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    print(f"[service] wrote {path}", file=sys.stderr)
    systemctl("daemon-reload")
    if start:
        systemctl("enable", f"{name}.service")
        # restart, not start: a reinstall picks up the new unit
        systemctl("restart", f"{name}.service")
        print(f"[service] logs: journalctl --user -u {name} -f", file=sys.stderr)
    else:
        print(f"[service] start it: systemctl --user enable --now {name}", file=sys.stderr)
    print(
        f"[service] keep it running after logout: loginctl enable-linger {os.environ.get('USER', '$USER')}",
        file=sys.stderr,
    )
    return 0


def uninstall(name: str) -> int:
    if backend() == "launchd":
        from . import launchd

        return launchd.uninstall(name)
    path = units_folder() / f"{name}.service"
    if shutil.which("systemctl") is not None:
        systemctl("disable", "--now", f"{name}.service", check=False)
    if path.exists():
        path.unlink()
        print(f"[service] removed {path}", file=sys.stderr)
    else:
        print(f"[service] no {path}", file=sys.stderr)
    if shutil.which("systemctl") is not None:
        systemctl("daemon-reload", check=False)
    return 0


def is_active(name: str) -> bool:
    if backend() == "launchd":
        from . import launchd

        return launchd.is_running(name)
    return subprocess.run(["systemctl", "--user", "is-active", "--quiet", f"{name}.service"]).returncode == 0


def restart(name: str) -> int:
    if backend() == "launchd":
        from . import launchd

        return launchd.restart(name)
    return systemctl("restart", f"{name}.service", check=False)


def can_manage() -> bool:
    """launchctl on macOS, systemctl elsewhere"""
    return shutil.which("launchctl" if backend() == "launchd" else "systemctl") is not None


def logs_hint(name: str) -> str:
    if backend() == "launchd":
        from . import launchd

        return f"tail -n 50 {launchd.log_path(name)}"
    return f"journalctl --user -u {name} -n 50"


def _local_url(host: str, port: int) -> str:
    return f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}"


def add_to_path(rcfile: Path, folder: str):
    """The shims folder first in PATH, in a marked block at the top of `rcfile` (replaced on a reinstall).

    At the top: `ssh host sbatch ...` runs a non interactive bash, which reads ~/.bashrc, and most
    ~/.bashrc stop early for non interactive shells (`case $- in *i*) ;; *) return;; esac`)."""
    text = rcfile.read_text() if rcfile.exists() else ""
    text = remove_block(text)
    block = f'{RC_BEGIN}\nexport PATH="{folder}:$PATH"\n{RC_END}\n'
    rcfile.write_text(block + text)
    print(f"[service] {folder} added to PATH in {rcfile} (open a new shell, or source it)", file=sys.stderr)


def remove_block(text: str) -> str:
    lines, out, inside = text.splitlines(keepends=True), [], False
    for line in lines:
        if line.rstrip("\n") == RC_BEGIN:
            inside = True
        elif line.rstrip("\n") == RC_END and inside:
            inside = False
        elif not inside:
            out.append(line)
    return "".join(out)
