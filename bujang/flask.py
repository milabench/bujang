"""Flask adapter: ``register_flask(app_or_blueprint, bujang)`` adds the bujang HTTP API routes."""

from __future__ import annotations

from flask import Response, jsonify, request, send_file

from .server.routes import Headers, Reply, RequestInfo, Route
from .server.service import Bujang


def to_response(reply: Reply):
    if reply.content is not None:
        response = Response(reply.content, status=reply.status, mimetype=reply.media_type)
    elif reply.file is not None:
        # keeps its own status: 206 for a part of the file (seeking in a video), 304
        response = send_file(reply.file, mimetype=reply.media_type)
    else:
        response = jsonify(reply.data)
        response.status_code = reply.status
    for key, value in (reply.headers or {}).items():
        response.headers[key] = value
    return response


def _view(bujang: Bujang, route: Route):
    def view(**params):
        body = request.get_json(silent=True) if request.method in ("POST", "PUT", "PATCH", "DELETE") else None
        info = RequestInfo(
            method=request.method,
            path=request.path,
            route_path=route.path,
            query_string=request.query_string.decode("latin-1"),
            headers=Headers(request.headers.items()),
            body=body,
        )
        query = {key: request.args.get(key) for key in request.args.keys()}
        return to_response(bujang.handle(route, info, params, query))

    view.__doc__ = getattr(bujang, route.handler).__doc__
    return view


def register_flask(app_or_blueprint, bujang: Bujang, *, prefix: str = "/api/slurm"):
    """Add the routes to a Flask app or blueprint (register on a protected blueprint for auth)"""
    prefix = prefix.rstrip("/")
    for index, route in enumerate(bujang.routes):
        name = f"bujang_{index}_{route.handler}"
        app_or_blueprint.add_url_rule(
            prefix + route.flask_rule(),
            endpoint=name,
            view_func=_view(bujang, route),
            methods=[route.method],
        )
    return app_or_blueprint
