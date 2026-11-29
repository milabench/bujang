"""FastAPI application factory of the standalone server: the bujang router plus the bundled UI."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from ... import __version__
from ...config import BujangConfig
from ...fastapi import create_router
from ...server.service import Bujang

_BUNDLED_STATIC = Path(__file__).parent / "static"


def create_app(config: BujangConfig | None = None, *, bujang: Bujang | None = None, start: bool = True) -> FastAPI:
    """Standalone app; `config` defaults to BujangConfig.from_env() with a sqlite database"""
    if bujang is None:
        config = config or BujangConfig.from_env()
        if config.database is None:
            config.create_tables = True
        bujang = Bujang(config)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start:
            bujang.start()
        try:
            yield
        finally:
            if start:
                bujang.stop()

    app = FastAPI(title="bujang", version=__version__, lifespan=lifespan)
    app.state.bujang = bujang
    app.include_router(create_router(bujang))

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
