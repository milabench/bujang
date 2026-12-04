"""FastAPI adapter: ``create_router(bujang)`` returns an APIRouter to ``include_router`` in any app."""

from __future__ import annotations

import inspect
from collections.abc import Sequence

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, Response
from starlette.concurrency import run_in_threadpool

from .server.jsonutil import dumps
from .server.routes import Headers, Reply, RequestInfo, Route, parse_json_body
from .server.service import Bujang

_WITH_BODY = ("POST", "PUT", "PATCH", "DELETE")


class JSONResponse(Response):
    """JSON encoded like the Flask adapter (sorted keys, ASCII, compact, trailing newline)"""

    media_type = "application/json"

    def render(self, content) -> bytes:
        return dumps(content).encode("utf-8")


def to_response(reply: Reply) -> Response:
    if reply.content is not None:
        return Response(reply.content, status_code=reply.status, media_type=reply.media_type, headers=reply.headers)
    if reply.file is not None:
        return FileResponse(reply.file, status_code=reply.status, media_type=reply.media_type, headers=reply.headers)
    return JSONResponse(reply.data, status_code=reply.status)


def _endpoint(bujang: Bujang, route: Route):
    path_params = route.params()

    async def endpoint(request: Request, **kwargs):
        body = None
        if request.method in _WITH_BODY:
            body = parse_json_body(await request.body())

        info = RequestInfo(
            method=request.method,
            path=request.url.path,
            route_path=route.path,
            query_string=request.url.query,
            headers=Headers(request.headers.items()),
            body=body,
        )
        params = {name: kwargs[name] for name, _ in path_params}
        query = {key: request.query_params.get(key) for key in request.query_params.keys()}
        reply = await run_in_threadpool(bujang.handle, route, info, params, query)
        return to_response(reply)

    parameters = [inspect.Parameter("request", inspect.Parameter.KEYWORD_ONLY, annotation=Request)]
    for name, converter in path_params:
        annotation = int if converter == "int" else str
        parameters.append(inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, annotation=annotation))
    for name in route.query:
        parameters.append(
            inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, default=Query(None), annotation=str | None)
        )

    endpoint.__signature__ = inspect.Signature(parameters)
    endpoint.__name__ = f"bujang_{route.handler}"
    endpoint.__doc__ = (getattr(bujang, route.handler).__doc__ or "").strip() or None
    return endpoint


def create_router(
    bujang: Bujang,
    *,
    prefix: str = "/api/slurm",
    dependencies: Sequence = (),
    tags: Sequence[str] = ("bujang",),
) -> APIRouter:
    """APIRouter serving the bujang HTTP API under `prefix`.

    `dependencies`: FastAPI dependencies applied to every route (authentication is the host's job).
    """
    router = APIRouter(prefix=prefix, dependencies=list(dependencies), tags=list(tags))
    for index, route in enumerate(bujang.routes):
        router.add_api_route(
            route.path,
            _endpoint(bujang, route),
            methods=[route.method],
            name=f"bujang_{index}_{route.handler}",
            response_class=JSONResponse,
        )
    return router
