"""`bujang service`: run `bujang serve` or the fake slurm as a systemd user service.

    bujang service serve --port 8000 --fake-slurm      # ~/.config/systemd/user/bujang.service
    bujang service slurm --port 8001 --add-to-path     # bujang-fakeslurm.service + the shims in PATH
    bujang service serve --print                       # show the unit, change nothing
    bujang service slurm --uninstall                   # stop, disable and remove it (and the PATH line)

The unit runs the `bujang` of this environment with the PATH and the BUJANG_* variables of this
shell (not the secrets: give them with --env, or keep them in the secret store). It is enabled and
started at once (--no-start: only written). A user service stops when the user logs out, unless
lingering is on: `loginctl enable-linger $USER`.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from argklass.command import Command, newparser

SERVE_UNIT = "bujang"
SLURM_UNIT = "bujang-fakeslurm"
# the BUJANG_* variables not copied into the unit file, which other users may read
SECRET_HINTS = ("SECRET", "TOKEN", "PASSWORD", "SESSION", "KEY")
RC_BEGIN = "# >>> bujang fake slurm shims >>>"
RC_END = "# <<< bujang fake slurm shims <<<"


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


def systemctl(*args: str, check: bool = True) -> int:
    command = ["systemctl", "--user", *args]
    print(f"[service] {' '.join(command)}", file=sys.stderr)
    returncode = subprocess.run(command).returncode
    if check and returncode != 0:
        raise SystemExit(f"bujang service: `{' '.join(command)}` failed ({returncode})")
    return returncode


def install(name: str, text: str, start: bool) -> int:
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


def _common(parser: argparse.ArgumentParser, unit: str):
    parser.add_argument("--name", default=unit, help=f"the unit name ({unit})")
    parser.add_argument("--env", action="append", default=[], metavar="KEY=VALUE", help="more environment, repeatable")
    parser.add_argument("--no-start", action="store_true", help="write the unit, do not enable / start it")
    parser.add_argument("--print", action="store_true", help="print the unit and change nothing")
    parser.add_argument("--uninstall", action="store_true", help="stop, disable and remove the unit")


def _local_url(host: str, port: int) -> str:
    return f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}"


def service_serve(argv: list[str]) -> int:
    """`bujang service serve`: `bujang serve` as a systemd user service"""
    parser = argparse.ArgumentParser(prog="bujang service serve", description=service_serve.__doc__)
    _common(parser, SERVE_UNIT)
    # the options of `bujang serve`
    parser.add_argument("--host", default="127.0.0.1", help="interface to listen on (127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="port (8000)")
    parser.add_argument("--config", action="append", default=[], help="YAML file or config directory, repeatable")
    parser.add_argument("--plugins", default=None, help="comma separated plugins to load (all)")
    parser.add_argument("--log-level", default="info")
    parser.add_argument("--no-mcp", action="store_true", help="do not serve the MCP endpoint at /mcp")
    parser.add_argument("--fake-slurm", action="store_true", help="also serve the fake slurm API at /api/fakeslurm")
    opts = parser.parse_args(argv)

    if opts.uninstall:
        return uninstall(opts.name)

    from .serve import warn_if_not_local

    warn_if_not_local(opts.host, fake_slurm=opts.fake_slurm)

    command = [*bujang_command(), "serve", "--host", opts.host, "--port", str(opts.port), "--log-level", opts.log_level]
    for config in opts.config:
        command += ["--config", os.path.abspath(os.path.expanduser(config))]
    if opts.plugins is not None:
        command += ["--plugins", opts.plugins]
    if opts.no_mcp:
        command.append("--no-mcp")
    if opts.fake_slurm:
        command.append("--fake-slurm")

    text = render_unit(f"bujang server on {_local_url(opts.host, opts.port)}", command, captured_env(opts.env))
    if opts.print:
        print(text)
        return 0
    returncode = install(opts.name, text, start=not opts.no_start)
    if returncode == 0:
        print(f"[service] bujang on {_local_url(opts.host, opts.port)}", file=sys.stderr)
    return returncode


def add_to_path(rcfile: Path, folder: str):
    """The shims folder first in PATH, in a marked block of `rcfile` (replaced on a reinstall)"""
    text = rcfile.read_text() if rcfile.exists() else ""
    text = remove_block(text)
    if text and not text.endswith("\n"):
        text += "\n"
    text += f'{RC_BEGIN}\nexport PATH="{folder}:$PATH"\n{RC_END}\n'
    rcfile.write_text(text)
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


def service_slurm(argv: list[str]) -> int:
    """`bujang service slurm`: the fake slurm server (`bujang slurm serve`) as a systemd user service,
    and its shims (sbatch, squeue, ...)"""
    from .. import fakeslurm_shim
    from ..server.fakeslurm_api import PREFIX

    parser = argparse.ArgumentParser(prog="bujang service slurm", description=service_slurm.__doc__)
    _common(parser, SLURM_UNIT)
    parser.add_argument("--host", default="127.0.0.1", help="interface to listen on (127.0.0.1)")
    parser.add_argument("--port", type=int, default=8001, help="port (8001)")
    parser.add_argument("--db", default=None, help="the jobs database (default: $BUJANG_FAKE_SLURM_DB)")
    parser.add_argument("--log-level", default="info")
    parser.add_argument(
        "--shims",
        default=fakeslurm_shim.default_shims_folder(),
        help=f"where to write sbatch, squeue, ... ({fakeslurm_shim.default_shims_folder()})",
    )
    parser.add_argument(
        "--add-to-path",
        nargs="?",
        const="~/.bashrc",
        default=None,
        metavar="RCFILE",
        help="put the shims first in PATH in this shell startup file (~/.bashrc)",
    )
    opts = parser.parse_args(argv)
    shims = os.path.abspath(os.path.expanduser(opts.shims))
    rcfile = Path(os.path.expanduser(opts.add_to_path)) if opts.add_to_path else None

    if opts.uninstall:
        uninstall(opts.name)
        rcfile = rcfile or Path(os.path.expanduser("~/.bashrc"))
        if rcfile.exists():
            text = rcfile.read_text()
            cleaned = remove_block(text)
            if cleaned != text:
                rcfile.write_text(cleaned)
                print(f"[service] removed the shims from PATH in {rcfile}", file=sys.stderr)
        print(f"[service] the shims stay in {shims}: remove them by hand if you want", file=sys.stderr)
        return 0

    from .serve import warn_if_not_local

    warn_if_not_local(opts.host, api=False, fake_slurm=True)

    url = f"{_local_url(opts.host, opts.port)}{PREFIX}"
    command = [*bujang_command(), "slurm", "serve", "--host", opts.host, "--port", str(opts.port)]
    command += ["--log-level", opts.log_level, "--shims", shims]
    if opts.db:
        command += ["--db", os.path.abspath(os.path.expanduser(opts.db))]
    env = captured_env(opts.env, path_first=shims)
    # the jobs that call sbatch, squeue, ... reach this server
    env.setdefault("BUJANG_FAKE_SLURM_URL", url)

    text = render_unit(f"bujang fake slurm on {url}", command, env)
    if opts.print:
        print(text)
        return 0

    fakeslurm_shim.write_shims(shims, url)
    print(f"[service] {', '.join(fakeslurm_shim.COMMANDS)} in {shims}, calling {url}", file=sys.stderr)
    returncode = install(opts.name, text, start=not opts.no_start)
    if rcfile:
        add_to_path(rcfile, shims)
    elif shims not in os.environ.get("PATH", "").split(os.pathsep):
        print(f"[service] use the shims: export PATH={shims}:$PATH  (or --add-to-path)", file=sys.stderr)
    return returncode


TARGETS = {"serve": service_serve, "slurm": service_slurm}


class Service(Command):
    """Install `bujang serve` or the fake slurm (and its shims) as a systemd user service"""

    name: str = "service"

    @staticmethod
    def arguments(subparsers):
        parser = newparser(subparsers, Service)
        parser.add_argument("target", choices=sorted(TARGETS), help="serve: bujang serve, slurm: the fake slurm")
        parser.add_argument("service_args", nargs=argparse.REMAINDER, help="see bujang service <target> --help")

    @staticmethod
    def execute(args):
        return TARGETS[args.target](args.service_args)


COMMANDS = [Service]
