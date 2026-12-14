"""The fake slurm API: the HTTP routes the fake slurm shims (bujang.fakeslurm_shim) call.

The server does all the work (bujang.server.fakeslurm.FakeSlurm: the jobs database, the commands,
the scheduler thread that runs the jobs); the shims only send their command line. Mounted next to the
bujang API on the same server, but not part of it: the routes are not bujang routes, the MCP tools
and the UI go through the regular bujang API (which reaches the fake slurm through the shims, like a
real cluster).

    POST <prefix>/<command>      {"args": [...], "cwd": str?, "env": {...}?, "stdin": str?}
                              -> {"returncode": int, "stdout": str, "stderr": str}
                              or {"needs_stdin": true}: sbatch without a script, send the stdin

`command`: sbatch, squeue, sacct, scontrol, scancel, sinfo. ``sbatch --wrap`` runs any command as
the server's user: like the rest of the API, serve it on a trusted interface (127.0.0.1).

    app.include_router(create_fakeslurm_router(bujang.fake_slurm))            # FastAPI
    app.register_blueprint(fakeslurm_blueprint(bujang.fake_slurm))            # Flask

`bujang serve --fake-slurm` mounts it (off by default), `bujang slurm serve` serves it alone
(``create_app``). The scheduler runs while the server does (``start`` / ``stop``, the app lifespan);
the first call starts it too, for hosts that do not.
"""
# no `from __future__ import annotations`: FastAPI reads the annotations of the local endpoint

from collections.abc import Callable, Sequence

from .fakeslurm import COMMANDS, FakeSlurm, NeedsStdin

PREFIX = "/api/fakeslurm"


class FakeSlurmServer:
    """The fake slurm of one database behind the API, framework independent: ``handle`` -> (status, data)"""

    def __init__(
        self, slurm: "FakeSlurm | str | None" = None, enabled: Callable[[], bool] = lambda: True, **options
    ):
        """`slurm`: a FakeSlurm or its database; `enabled`: the routes answer 404 while it is false;
        `options`: of the FakeSlurm made from a database (max_running, idle_command, ...)"""
        self.slurm = slurm if isinstance(slurm, FakeSlurm) else FakeSlurm(slurm, **options)
        self.enabled = enabled

    @property
    def database(self) -> str:
        return self.slurm.database

    def start(self):
        self.slurm.start()

    def stop(self):
        self.slurm.stop()

    def handle(self, command: str, body) -> tuple[int, dict]:
        if not self.enabled():
            return 404, {"error": "the fake slurm is off"}
        if command not in COMMANDS:
            return 404, {"error": f"unknown command {command}"}
        if body is None:
            body = {}
        if not isinstance(body, dict):
            return 400, {"error": "the body is a JSON object"}
        args, stdin, cwd, env = body.get("args") or [], body.get("stdin"), body.get("cwd"), body.get("env")
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            return 400, {"error": "args: a list of strings"}
        if stdin is not None and not isinstance(stdin, str):
            return 400, {"error": "stdin: a string"}
        if cwd is not None and not isinstance(cwd, str):
            return 400, {"error": "cwd: a string"}
        if env is not None and not (
            isinstance(env, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())
        ):
            return 400, {"error": "env: an object of strings"}
        self.slurm.start()
        try:
            code, out, err = self.slurm.execute(command, args, stdin=stdin, cwd=cwd, env=env, ask_stdin=True)
        except NeedsStdin:
            return 200, {"needs_stdin": True}
        return 200, {"returncode": code, "stdout": out, "stderr": err}


def create_fakeslurm_router(server: FakeSlurmServer, *, prefix: str = PREFIX, dependencies: Sequence = ()):
    """FastAPI APIRouter of the fake slurm API (left out of the OpenAPI schema)"""
    from fastapi import APIRouter, Request
    from fastapi.responses import JSONResponse
    from starlette.concurrency import run_in_threadpool

    from .routes import parse_json_body

    router = APIRouter(prefix=prefix, dependencies=list(dependencies), include_in_schema=False)

    @router.post("/{command}")
    async def fakeslurm_command(command: str, request: Request):
        raw = await request.body()
        body = parse_json_body(raw)
        if raw and body is None:
            return JSONResponse({"error": "invalid JSON body"}, status_code=400)
        # sbatch --wait holds the call until the job ends: in the thread pool
        status, data = await run_in_threadpool(server.handle, command, body)
        return JSONResponse(data, status_code=status)

    return router


def create_app(database: str | None = None, **options):
    """A standalone app serving only the fake slurm API (`bujang slurm serve`); its scheduler runs
    with the app (lifespan). `options`: of the FakeSlurm (max_running, idle_command, ...)"""
    from contextlib import asynccontextmanager

    from fastapi import FastAPI

    server = FakeSlurmServer(database, **options)

    @asynccontextmanager
    async def lifespan(app):
        server.start()
        try:
            yield
        finally:
            server.stop()

    app = FastAPI(title="bujang fake slurm", lifespan=lifespan)
    app.state.fake_slurm = server
    app.include_router(create_fakeslurm_router(server))
    return app


def fakeslurm_blueprint(server: FakeSlurmServer, *, prefix: str = PREFIX, name: str = "bujang_fakeslurm"):
    """Flask Blueprint of the fake slurm API"""
    from flask import Blueprint, jsonify, request

    blueprint = Blueprint(name, __name__, url_prefix=prefix)

    @blueprint.post("/<command>")
    def fakeslurm_command(command):
        body = request.get_json(silent=True) if request.data else {}
        if body is None:
            return jsonify({"error": "invalid JSON body"}), 400
        status, data = server.handle(command, body)
        return jsonify(data), status

    return blueprint
