"""FastAPI application factory of the standalone server: the bujang router plus the bundled UI."""

from __future__ import annotations

import logging
import os
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from ... import __version__
from ...config import BujangConfig
from ...fastapi import create_router
from ...server.service import Bujang

_BUNDLED_STATIC = Path(__file__).parent / "static"

log = logging.getLogger("bujang")


def _mcp_default() -> bool:
    """BUJANG_SERVE_MCP=0 turns the /mcp endpoint off (the `--no-mcp` of serve and dev)"""
    return os.environ.get("BUJANG_SERVE_MCP", "1") not in ("", "0", "false")


def create_app(
    config: BujangConfig | None = None,
    *,
    bujang: Bujang | None = None,
    start: bool = True,
    mcp: bool | None = None,
    mcp_host: str | None = None,
    mcp_url: str | None = None,
) -> FastAPI:
    """Standalone app; `config` defaults to BujangConfig.from_env() with a sqlite database.

    `mcp`: also serve the MCP endpoint at /mcp (default on, BUJANG_SERVE_MCP=0 to turn it off;
    skipped with a warning when the mcp package is missing). `mcp_host`: the interface the
    server listens on (BUJANG_HOST, 127.0.0.1); `mcp_url`: where the app is reachable, for the
    links given to the agent (BUJANG_URL).
    """
    if bujang is None:
        config = config or BujangConfig.from_env()
        if config.database is None:
            config.create_tables = True
        bujang = Bujang(config)

    mcp_manager = None
    want_mcp = _mcp_default() if mcp is None else mcp

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with AsyncExitStack() as stack:
            if mcp_manager is not None:
                await stack.enter_async_context(mcp_manager.run())
            if start:
                bujang.start()
                stack.callback(bujang.stop)
            yield

    app = FastAPI(title="bujang", version=__version__, lifespan=lifespan)
    app.state.bujang = bujang
    app.include_router(create_router(bujang))

    if want_mcp:
        try:
            from ... import mcp_server
        except ImportError:
            log.warning("bujang: the mcp package is not installed, no /mcp endpoint (pip install 'mcp>=2')")
        else:
            mcp_manager = mcp_server.mount(
                app,
                host=mcp_host or os.environ.get("BUJANG_HOST", "127.0.0.1"),
                url=mcp_url or os.environ.get("BUJANG_URL"),
            )
    app.state.mcp = mcp_manager is not None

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
