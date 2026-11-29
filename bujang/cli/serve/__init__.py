"""`bujang serve`: the default standalone server (FastAPI app + bundled UI)."""

from __future__ import annotations

import os
import signal
import sys
import threading

from argklass.command import Command, newparser


class Serve(Command):
    """Start the bujang server (API on /api/slurm and the UI) on this machine."""

    name: str = "serve"

    @staticmethod
    def arguments(subparsers):
        parser = newparser(subparsers, Serve)
        parser.add_argument("--host", type=str, default="127.0.0.1", help="interface to listen on (127.0.0.1)")
        parser.add_argument("--port", type=int, default=8000, help="port (8000)")
        parser.add_argument(
            "--config",
            action="append",
            default=[],
            help="YAML file or config directory, repeatable (added to BUJANG_CONFIG)",
        )
        parser.add_argument("--plugins", type=str, default=None, help="comma separated plugins to load (all)")
        parser.add_argument("--log-level", type=str, default="info")
        parser.add_argument("--no-mcp", action="store_true", help="do not serve the MCP endpoint at /mcp")

    @staticmethod
    def execute(args):
        import uvicorn

        from ...config import BujangConfig
        from .app import create_app

        config = BujangConfig.from_env()
        config.config_paths = [*config.config_paths, *args.config]
        if args.plugins is not None:
            config.plugins = [p.strip() for p in args.plugins.split(",") if p.strip()]

        url = f"http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}"
        app = create_app(config, mcp=not args.no_mcp, mcp_host=args.host, mcp_url=url)
        print(f"[bujang] UI and API on {url}")
        if app.state.mcp:
            print(f"[bujang] MCP endpoint on {url}/mcp  (claude mcp add --transport http bujang {url}/mcp)")

        # POST /update: stop the server the way Ctrl-C does, then start the new version in its place
        restart = threading.Event()

        def request_restart():
            restart.set()
            os.kill(os.getpid(), signal.SIGINT)

        app.state.bujang.updates.restart_handler = request_restart
        uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
        if restart.is_set():
            argv = [sys.executable, *sys.orig_argv[1:]]
            print(f"[bujang] restarting after the update: {' '.join(argv)}", flush=True)
            os.execv(sys.executable, argv)
        return 0


COMMANDS = [Serve]
