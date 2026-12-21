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
        # one block of compact JSON, no structured copy
        assert len(result["content"]) == 1 and "structuredContent" not in result
        clusters = json.loads(result["content"][0]["text"])
        assert [c["name"] for c in clusters] == ["alpha", "beta"]
        assert ", " not in result["content"][0]["text"] and "\n" not in result["content"][0]["text"]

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


def test_instructions_follow_the_setting(app):
    from bujang import mcp_server

    def instructions(client):
        init = _rpc(
            client,
            "initialize",
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "0"}},
        )
        return _result(init)["result"].get("instructions")

    try:
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            assert instructions(client) == mcp_server.DEFAULT_INSTRUCTIONS
            mcp_server.set_instructions("Only use cluster alpha.")
            # read at each new session
            assert instructions(client) == "Only use cluster alpha."
    finally:
        mcp_server.set_instructions(None)


def test_profiles_grouped():
    from bujang import mcp_server

    profiles = [
        {"name": "a", "cluster": "c", "node": "partitions", "description": "same", "sbatch_args": ["-p a", "-c1"]},
        {"name": "b", "cluster": "c", "node": "partitions", "description": "same", "sbatch_args": ["-p b"]},
        {"name": "login", "cluster": "c", "node": "login", "description": "login", "executor": "ssh", "hosts": ["h"]},
        {"name": "x", "cluster": "d", "node": "gpu", "description": "one", "sbatch_args": ["-G1"]},
        {"name": "y", "cluster": "d", "node": "gpu", "description": "two", "sbatch_args": ["-G2"]},
    ]
    assert mcp_server._group_profiles(profiles) == {
        "c": {
            "partitions": {"about": "same", "profiles": {"a": "-p a -c1", "b": "-p b"}},
            "login": {"profiles": {"login": "ssh: h"}},
        },
        "d": {"gpu": {"profiles": {"x": "-G1  # one", "y": "-G2  # two"}}},
    }


def test_short_replies(monkeypatch):
    from bujang import mcp_server

    reason = "a test of the short replies"
    monkeypatch.setattr(
        mcp_server,
        "_post",
        lambda path, tool, reason, body=None, **kw: {
            "success": True,
            "jr_job_id": "j",
            "job_id": "1",
            "message": "Submitted batch job 1",
            "run_id": "r",
            "name": "p",
            "template": None,
            "experiment": None,
        },
    )
    out = mcp_server.submit_job(cluster="alpha", reason=reason, script="x", sbatch_args=["-c1"])
    assert set(out) == {"jr_job_id", "job_id", "ui"}
    assert mcp_server.run_pipeline(reason=reason, definition={"type": "job", "script": "x.sh"}) == {
        "run_id": "r",
        "name": "p",
    }

    def get(path, tool, **kw):
        assert path == "/pipeline/runs/r"
        return {
            "run_id": "r",
            "status": "submitted",
            "error": None,
            "definition": {"big": 1},
            "log": "\n".join(str(i) for i in range(100)),
            "steps": [{"name": "s", "state": "RUNNING", "job_id": None}],
        }

    monkeypatch.setattr(mcp_server, "_get", get)
    status = mcp_server.pipeline_status("r")
    assert "definition" not in status and "error" not in status
    assert status["log"].splitlines() == [str(i) for i in range(80, 100)]
    assert status["steps"] == [{"name": "s", "state": "RUNNING"}]


def test_job_logs_grep(monkeypatch):
    from bujang import mcp_server

    log = "\n".join(["step 1", "loss 0.5", "Traceback (most recent call last):", "ValueError: nan", "end"])

    def get(path, tool, **kw):
        start, end = (int(x) for x in path.rsplit("/", 2)[1:])
        if start == end:
            return {"size": len(log), "status": "rsynced", "data": ""}
        return {"data": log[start:end], "size": len(log), "status": "rsynced"}

    monkeypatch.setattr(mcp_server, "_get", get)
    out = mcp_server.job_logs("j", grep="Traceback|Error")
    assert out == {
        "size": len(log),
        "matches": 2,
        "data": "3: Traceback (most recent call last):\n4: ValueError: nan",
    }
    assert mcp_server.job_logs("j", tail_lines=2) == {"size": len(log), "data": "ValueError: nan\nend"}


def test_submit_attaches_local_paths(tmp_path, monkeypatch):
    import base64

    from bujang import mcp_server

    (tmp_path / "data" / "sub").mkdir(parents=True)
    (tmp_path / "data" / "train.csv").write_text("a,b")
    (tmp_path / "data" / "sub" / "x.bin").write_bytes(b"\x00\x01")
    (tmp_path / "data" / ".git").mkdir()
    (tmp_path / "data" / ".git" / "HEAD").write_text("ref")
    (tmp_path / "config.yaml").write_text("lr: 1")

    sent = []
    monkeypatch.setattr(
        mcp_server, "_post", lambda path, tool, reason, body=None, **kw: sent.append(body) or {"jr_job_id": "j"}
    )
    reason = "a test of the attached files"
    out = mcp_server.submit_job(
        cluster="alpha",
        reason=reason,
        script="x",
        sbatch_args=["-c1"],
        paths=[str(tmp_path / "data"), str(tmp_path / "config.yaml")],
    )
    assert out["attached"] == 3
    files = {f["name"]: base64.b64decode(f["content"]) for f in sent[0]["files"]}
    assert files == {"data/sub/x.bin": b"\x00\x01", "data/train.csv": b"a,b", "config.yaml": b"lr: 1"}

    for bad in (["relative.txt"], [str(tmp_path / "missing")], [str(tmp_path / "config.yaml")] * 2):
        with pytest.raises(mcp_server.AgentToolError):
            mcp_server.submit_job(cluster="alpha", reason=reason, script="x", sbatch_args=["-c1"], paths=bad)

    monkeypatch.setattr(mcp_server, "_attachment_limit", lambda: 2)
    with pytest.raises(mcp_server.AgentToolError, match="attachment_max_mb"):
        mcp_server.submit_job(cluster="alpha", reason=reason, script="x", sbatch_args=["-c1"], paths=[str(tmp_path)])


def test_attached_paths_reach_the_job_folder(app, tmp_path):
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "train.csv").write_text("a,b")
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        session = _session(client)
        args = {
            "cluster": "alpha",
            "reason": "end to end test of the attached files",
            "script": "#!/bin/bash\necho hi",
            "sbatch_args": ["-c1"],
            "paths": [str(tmp_path / "in")],
        }
        call = _rpc(client, "tools/call", {"name": "submit_job", "arguments": args}, id_=2, session=session)
        result = _result(call)["result"]
        assert not result.get("isError"), result
        out = json.loads(result["content"][0]["text"])
        assert out["attached"] == 1
        job_dir = app.state.bujang.job_dir(out["jr_job_id"])
        with open(f"{job_dir}/input/in/train.csv") as fp:
            assert fp.read() == "a,b"


def test_instrumentation_guide():
    """The skill shipped in the package, without its front matter, and listed as a tool"""
    from bujang import mcp_server

    text = mcp_server.instrumentation_guide()
    assert text.startswith("# Instrument a training script for bujang")
    assert "TimedIterator" in text and "setup_events" in text and "name: bujang-instrument" not in text
    assert "instrumentation_guide" in {fn.__name__ for fn in mcp_server._TOOLS}
    assert "instrumentation_guide" in mcp_server.default_instructions()


def test_env_sets_a_script_argument_rather_than_shadowing_it(monkeypatch):
    """`env` must win over a script's own `export NAME=default`, not sit above it.

    A script's arguments ARE its `export NAME=value` lines. Injecting the override above them
    let the default overwrite it, so the job ran with the template's settings and nothing said
    so -- a run that looks fine and is not the experiment that was asked for.
    """
    from bujang import mcp_server

    sent = {}
    monkeypatch.setattr(
        mcp_server,
        "_post",
        lambda path, tool, reason, body=None, **kw: sent.update(body or {})
        or {"jr_job_id": "j", "job_id": "1"},
    )
    script = (
        "#!/bin/bash\n"
        "#SBATCH --ntasks=1\n"
        "\n"
        'export TOY="rot2d"\n'
        'export STEPS="3000"\n'
        "\n"
        '"$PY" -m "$TOY" --steps "$STEPS"\n'
    )
    mcp_server.submit_job(
        cluster="alpha",
        reason="a test of the argument override",
        script=script,
        sbatch_args=["-c1"],
        env={"TOY": "rot2d_codec", "EXTRA": "1"},
    )
    out = sent["script"]
    assert "export TOY=rot2d_codec" in out, "the declared argument is set in place"
    assert 'export TOY="rot2d"' not in out, "the default is gone, not shadowed"
    assert out.index("export EXTRA=") < out.index("export TOY="), "what the script does not declare goes on top"
    assert 'export STEPS="3000"' in out, "arguments that were not overridden keep their default"
