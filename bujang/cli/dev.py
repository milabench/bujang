"""`bujang dev`: the API with auto-reload and the UI Vite dev server (HMR), from a source checkout."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from argklass.command import Command, newparser

PACKAGE_DIR = Path(__file__).resolve().parent.parent
UI_DIR = PACKAGE_DIR.parent / "ui"


def _pump(stream, prefix, out):
    """Copy the lines of a child's output, prefixed"""
    for line in iter(stream.readline, ""):
        out.write(f"{prefix} {line}")
        out.flush()
    stream.close()


def api_command(host, port):
    return [
        sys.executable,
        "-m",
        "uvicorn",
        "bujang.cli.serve.app:create_app",
        "--factory",
        "--reload",
        "--reload-dir",
        str(PACKAGE_DIR),
        "--host",
        host,
        "--port",
        str(port),
    ]


def ui_command(npm, host, ui_port):
    return [npm, "run", "dev", "--", "--host", host, "--port", str(ui_port), "--strictPort"]


def child_env(config_paths, plugins, host, port, ui_port=None, mcp=True):
    env = dict(os.environ)
    if config_paths:
        paths = [os.path.abspath(p) for p in config_paths]
        if env.get("BUJANG_CONFIG"):
            paths = env["BUJANG_CONFIG"].split(os.pathsep) + paths
        env["BUJANG_CONFIG"] = os.pathsep.join(paths)
    if plugins is not None:
        env["BUJANG_PLUGINS"] = plugins
    env["BUJANG_API"] = f"http://{host}:{port}"
    # the /mcp endpoint of the API: links given to the agent open the Vite UI
    env["BUJANG_SERVE_MCP"] = "1" if mcp else "0"
    env["BUJANG_HOST"] = host
    env["BUJANG_URL"] = f"http://{host}:{port}"
    if ui_port is not None:
        env["BUJANG_UI_URL"] = f"http://{host}:{ui_port}"
        # the API redirects the UI paths to the Vite dev server (not the bundled build)
        env["BUJANG_DEV_UI_URL"] = f"http://{host}:{ui_port}"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _stop(procs, timeout=10):
    for proc in procs:
        if proc.poll() is None:
            try:
                proc.send_signal(signal.SIGINT)
            except OSError:
                pass
    deadline = time.time() + timeout
    for proc in procs:
        try:
            proc.wait(max(0.1, deadline - time.time()))
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def run_dev(
    host="127.0.0.1", port=8765, ui_port=5173, config_paths=(), plugins=None, ui_dir=UI_DIR, out=None, mcp=True
):
    """Run both children until Ctrl-C or one of them exits; returns the exit code"""
    out = out or sys.stdout
    ui_dir = Path(ui_dir)
    if not (ui_dir / "package.json").is_file():
        print(
            f"bujang dev needs a source checkout of bujang: no UI found at {ui_dir}.\n"
            "Clone the repository and install it in editable mode, or use `bujang serve`.",
            file=sys.stderr,
        )
        return 2

    npm = shutil.which("npm")
    if npm is None:
        print("bujang dev needs npm (Node.js) to run the UI dev server", file=sys.stderr)
        return 2

    env = child_env(config_paths, plugins, host, port, ui_port, mcp)

    if not (ui_dir / "node_modules").is_dir():
        print("[ui] node_modules missing, running npm install", file=out)
        result = subprocess.run([npm, "install"], cwd=ui_dir, env=env)
        if result.returncode != 0:
            print("[ui] npm install failed", file=sys.stderr)
            return result.returncode or 1

    children = [
        ("[api]", api_command(host, port), None),
        ("[ui]", ui_command(npm, host, ui_port), ui_dir),
    ]
    procs = []
    threads = []
    try:
        for prefix, cmd, cwd in children:
            proc = subprocess.Popen(
                cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
            )
            procs.append(proc)
            if proc.stdout is not None:
                thread = threading.Thread(target=_pump, args=(proc.stdout, prefix, out), daemon=True)
                thread.start()
                threads.append(thread)

        # the UI first: editors (VS Code) offer to open the first URL they see
        print(f"bujang dev: open the UI at http://{host}:{ui_port}", file=out)
        print(f"bujang dev: API on http://{host}:{port} (its UI paths redirect to the UI above)", file=out)
        if mcp:
            print(f"bujang dev: MCP endpoint on http://{host}:{port}/mcp", file=out)
        out.flush()

        while True:
            for (prefix, _, _), proc in zip(children, procs, strict=True):
                code = proc.poll()
                if code is not None:
                    print(f"{prefix} exited with code {code}, stopping", file=sys.stderr)
                    _stop(procs)
                    return code or 1
            time.sleep(0.2)
    except KeyboardInterrupt:
        _stop(procs)
        return 0
    finally:
        _stop(procs)
        for thread in threads:
            thread.join(timeout=1)


class Dev(Command):
    """Development: the API with auto-reload and the UI dev server with hot reload."""

    name: str = "dev"

    @staticmethod
    def arguments(subparsers):
        parser = newparser(subparsers, Dev)
        parser.add_argument("--host", type=str, default="127.0.0.1", help="interface to listen on (127.0.0.1)")
        parser.add_argument("--port", type=int, default=8765, help="API port (8765)")
        parser.add_argument("--ui-port", type=int, default=5173, help="UI dev server port (5173)")
        parser.add_argument("--config", action="append", default=[], help="YAML file or config directory, repeatable")
        parser.add_argument("--plugins", type=str, default=None, help="comma separated plugins to load (all)")
        parser.add_argument("--no-mcp", action="store_true", help="do not serve the MCP endpoint at /mcp")

    @staticmethod
    def execute(args):
        from .serve import warn_if_not_local
        from .serve.app import _fake_slurm_default

        warn_if_not_local(args.host, fake_slurm=_fake_slurm_default())
        return run_dev(args.host, args.port, args.ui_port, args.config, args.plugins, mcp=not args.no_mcp)


COMMANDS = [Dev]
