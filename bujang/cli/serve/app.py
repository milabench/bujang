"""FastAPI application factory of the standalone server: the bujang router plus the bundled UI."""

from __future__ import annotations

import logging
import os
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from ... import __version__
from ...config import BujangConfig
from ...server.fakeslurm_api import PREFIX as FAKE_SLURM_PREFIX
from ...server.fakeslurm_api import create_fakeslurm_router
from ...fastapi import create_router
from ...server.service import Bujang

_BUNDLED_STATIC = Path(__file__).parent / "static"

log = logging.getLogger("bujang")


def _mcp_default() -> bool:
    """BUJANG_SERVE_MCP=0 turns the /mcp endpoint off (the `--no-mcp` of serve and dev)"""
    return os.environ.get("BUJANG_SERVE_MCP", "1") not in ("", "0", "false")


def _fake_slurm_default() -> bool:
    """BUJANG_SERVE_FAKE_SLURM=1 turns the fake slurm API on (the `--fake-slurm` of serve)"""
    return os.environ.get("BUJANG_SERVE_FAKE_SLURM", "0") not in ("", "0", "false")


def _dev_ui_url() -> str | None:
    """BUJANG_DEV_UI_URL (set by `bujang dev`): the Vite dev server, which serves the live UI"""
    return (os.environ.get("BUJANG_DEV_UI_URL") or "").rstrip("/") or None


def create_app(
    config: BujangConfig | None = None,
    *,
    bujang: Bujang | None = None,
    start: bool = True,
    mcp: bool | None = None,
    mcp_host: str | None = None,
    mcp_url: str | None = None,
    settings_writable: bool = True,
    fake_slurm: bool | None = None,
) -> FastAPI:
    """Standalone app; `config` defaults to BujangConfig.from_env() with a sqlite database.

    `mcp`: also serve the MCP endpoint at /mcp (default on, BUJANG_SERVE_MCP=0 to turn it off;
    skipped with a warning when the mcp package is missing). `mcp_host`: the interface the
    server listens on (BUJANG_HOST, 127.0.0.1); `mcp_url`: where the app is reachable, for the
    links given to the agent (BUJANG_URL). `settings_writable`: the settings page may edit the
    user file and the ssh config (on: this is the user's own server). `fake_slurm`: also serve the
    fake slurm API at /api/fakeslurm, which the `local` clusters need (default off,
    BUJANG_SERVE_FAKE_SLURM=1 to turn it on).

    With BUJANG_DEV_UI_URL set (`bujang dev`), the UI paths redirect to the Vite dev server
    instead of serving the bundled build, which is stale or missing in a checkout.
    """
    if bujang is None:
        config = config or BujangConfig.from_env()
        if config.database is None:
            config.create_tables = True
        bujang = Bujang(config)

    mcp_manager = None
    want_mcp = _mcp_default() if mcp is None else mcp
    host = mcp_host or os.environ.get("BUJANG_HOST", "127.0.0.1")
    url = (mcp_url or os.environ.get("BUJANG_URL") or "").rstrip("/") or None
    bujang.settings_writable = settings_writable
    want_fake_slurm = _fake_slurm_default() if fake_slurm is None else fake_slurm

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with AsyncExitStack() as stack:
            if mcp_manager is not None:
                await stack.enter_async_context(mcp_manager.run())
            if start:
                bujang.start()
                stack.callback(bujang.stop)
                if want_fake_slurm:
                    # the fake slurm scheduler: runs the jobs of the local clusters
                    bujang.fake_slurm.start()
                    stack.callback(bujang.fake_slurm.stop)
            yield

    app = FastAPI(title="bujang", version=__version__, lifespan=lifespan)
    app.state.bujang = bujang
    app.include_router(create_router(bujang))
    # the fake slurm server of the local clusters: not a bujang route (not in the MCP tools), the
    # sbatch, squeue, ... shims of the local shell call it
    if want_fake_slurm:
        app.include_router(create_fakeslurm_router(bujang.fake_slurm))
        if url:
            bujang.serve_fake_slurm(url + FAKE_SLURM_PREFIX)

    if want_mcp:
        try:
            from ... import mcp_server
        except ImportError:
            log.warning("bujang: the mcp package is not installed, no /mcp endpoint (pip install 'mcp>=2')")
        else:
            mcp_manager = mcp_server.mount(app, host=host, url=url)
    app.state.mcp = mcp_manager is not None
    bujang.server_info.update(
        standalone=True,
        host=host,
        url=url,
        mcp={
            "mounted": app.state.mcp,
            "path": "/mcp" if app.state.mcp else None,
            "url": f"{url}/mcp" if app.state.mcp and url else None,
            "disabled": not want_mcp,
        },
        fake_slurm={
            "mounted": want_fake_slurm,
            "path": FAKE_SLURM_PREFIX if want_fake_slurm else None,
            "database": bujang.fake_slurm.database if want_fake_slurm else None,
        },
    )

    # ── `bujang dev`: the UI is the Vite dev server ──────────
    if dev_ui := _dev_ui_url():

        @app.get("/{full_path:path}", include_in_schema=False)
        async def to_dev_ui(full_path: str, request: Request):
            if full_path.startswith(("api/",)):
                raise HTTPException(status_code=404)
            query = f"?{request.url.query}" if request.url.query else ""
            return RedirectResponse(f"{dev_ui}/{full_path}{query}", status_code=307)

        return app

    # ── Bundled UI static files ───────────────────────────────
    static_dir = _BUNDLED_STATIC
    index_html = static_dir / "index.html"

    if static_dir.is_dir() and index_html.is_file():
        if (static_dir / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=str(static_dir / "assets")), name="static-assets")

        @app.get("/favicon.ico", include_in_schema=False)
        async def favicon():
            path = static_dir / "favicon.ico"
            if path.is_file():
                return FileResponse(str(path))
            raise HTTPException(status_code=404)

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str):
            if full_path.startswith(("api/",)):
                raise HTTPException(status_code=404)
            requested = (static_dir / full_path).resolve()
            if full_path and requested.is_file() and static_dir.resolve() in requested.parents:
                return FileResponse(str(requested))
            return HTMLResponse(index_html.read_text())

    return app
