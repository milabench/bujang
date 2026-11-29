"""The default server serves MCP at /mcp on its own port; tools call the API in process."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("mcp")
pytest.importorskip("fastapi")

from conftest import make_bujang  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from bujang.cli.serve import app as app_module  # noqa: E402

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _rpc(client, method, params=None, id_=1, session=None):
    headers = dict(HEADERS)
    if session:
        headers["mcp-session-id"] = session
    body = {"jsonrpc": "2.0", "method": method, **({"id": id_} if id_ is not None else {})}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", headers=headers, json=body)


def _result(response):
    """JSON-RPC result of a response, plain JSON or one SSE `data:` event"""
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        data = [line[5:].strip() for line in response.text.splitlines() if line.startswith("data:")]
        return json.loads(data[-1])
    return response.json()


def _session(client):
    init = _rpc(
        client,
        "initialize",
        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "0"}},
    )
    assert init.status_code == 200, init.text
    session = init.headers.get("mcp-session-id")
    _rpc(client, "notifications/initialized", id_=None, session=session)
    return session


@pytest.fixture
def app(tmp_path):
    return app_module.create_app(bujang=make_bujang(tmp_path), start=False, mcp=True, mcp_host="127.0.0.1")


def test_mcp_on_the_api_port(app):
    assert app.state.mcp
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        session = _session(client)
        tools = _result(_rpc(client, "tools/list", {}, id_=2, session=session))["result"]["tools"]
        names = {t["name"] for t in tools}
        assert {"list_clusters", "submit_job", "wait_for_job"} <= names

        # the tool calls the API of the same app, in process
        call = _rpc(client, "tools/call", {"name": "list_clusters", "arguments": {}}, id_=3, session=session)
        result = _result(call)["result"]
        assert not result.get("isError"), result
        text = " ".join(c["text"] for c in result["content"])
        assert "alpha" in text and "beta" in text

        # the API and the UI routes still answer next to it
        assert [c["name"] for c in client.get("/api/slurm/clusters").json()] == ["alpha", "beta"]


def test_mcp_rejects_foreign_host_on_localhost(app):
    # mcp's DNS rebinding protection is on when the server listens on localhost
    with TestClient(app, base_url="http://evil.example.com") as client:
        assert _rpc(client, "tools/list", {}).status_code in (400, 403, 421)


def test_mcp_off(tmp_path, monkeypatch):
    app = app_module.create_app(bujang=make_bujang(tmp_path), start=False, mcp=False)
    assert not app.state.mcp
    with TestClient(app) as client:
        assert client.post("/mcp", headers=HEADERS, json={}).status_code in (404, 405)

    monkeypatch.setenv("BUJANG_SERVE_MCP", "0")
    assert not app_module.create_app(bujang=make_bujang(tmp_path / "b"), start=False).state.mcp


def test_dev_passes_mcp_settings():
    from bujang.cli import dev

    env = dev.child_env([], None, "127.0.0.1", 8000, 5173, mcp=True)
    assert env["BUJANG_SERVE_MCP"] == "1"
    assert env["BUJANG_UI_URL"] == "http://127.0.0.1:5173"
    assert dev.child_env([], None, "127.0.0.1", 8000, mcp=False)["BUJANG_SERVE_MCP"] == "0"
