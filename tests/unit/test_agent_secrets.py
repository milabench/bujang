"""An agent (MCP) knows the secret names, never their values: through the Flask adapter."""

import base64
import json

import pytest
from conftest import make_bujang
from flask import Flask

from bujang.flask import register_flask
from bujang.server.secrets import Redactor, agent_scope, resolve_secrets

AGENT = {"X-Agent-Session": "s1", "X-Agent-Name": "claude", "X-Agent-Tool": "job_logs"}
# conftest's .secrets: TOKEN=abcdefgh
VALUE = "abcdefgh"


@pytest.fixture
def setup(tmp_path):
    bujang = make_bujang(tmp_path)
    app = Flask(__name__)
    register_flask(app, bujang)
    return bujang, app.test_client()


def _job_file(tmp_path, name, content, job="job_a"):
    folder = tmp_path / "cache" / "jobs" / job
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    (path.write_bytes if isinstance(content, bytes) else path.write_text)(content)
    return path


def test_agent_lists_names(setup):
    _, client = setup
    assert client.get("/api/slurm/secrets/list", headers=AGENT).get_json() == ["TOKEN"]


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/api/slurm/secrets/test/TOKEN"),
        ("post", "/api/slurm/secrets/set"),
        ("delete", "/api/slurm/secrets/delete/TOKEN"),
    ],
)
def test_agent_cannot_preview_or_change(setup, method, path):
    bujang, client = setup
    kwargs = {"json": {"key": "TOKEN", "value": "mine"}} if method == "post" else {}
    r = getattr(client, method)(path, headers=AGENT, **kwargs)
    assert r.status_code == 403
    assert VALUE[:4] not in r.get_data(as_text=True)
    assert bujang.secret_store.get("TOKEN") == VALUE
    # a person still can
    assert client.get("/api/slurm/secrets/test/TOKEN").status_code == 200


def test_logs_are_redacted_for_the_agent_only(setup, tmp_path):
    _, client = setup
    b64 = base64.b64encode(f"token: {VALUE}\n".encode()).decode()
    _job_file(tmp_path, "log.stdout", f"token={VALUE}\nb64={b64}\nhex={VALUE.encode().hex()}\nrev={VALUE[::-1]}\n")

    agent = client.get("/api/slurm/jobs/job_a/stdout/0/1000", headers=AGENT).get_json()["data"]
    assert VALUE not in agent and VALUE.encode().hex() not in agent and VALUE[::-1] not in agent
    assert "token={{ secrets.TOKEN }}" in agent
    assert "[redacted: secret TOKEN (base64)]" in agent and "(hex)" in agent and "(reversed)" in agent

    person = client.get("/api/slurm/jobs/job_a/stdout/0/1000").get_json()["data"]
    assert f"token={VALUE}" in person


def test_resolved_script_is_redacted(setup, tmp_path):
    bujang, client = setup
    r = client.post(
        "/api/slurm/submit",
        json={"cluster": "alpha", "script": "#!/bin/bash\nexport TOKEN={{ secrets.TOKEN }}\necho hi\n"},
        headers={**AGENT, "X-Agent-Tool": "submit_job", "X-Agent-Reason": "test"},
    )
    jr = r.get_json()["jr_job_id"]
    # the job got the value
    assert VALUE in open(f"{bujang.job_dir(jr)}/script.sbatch").read()
    # the agent does not
    script = client.get(f"/api/slurm/jobs/{jr}/script", headers=AGENT).get_data(as_text=True)
    assert VALUE not in script and "{{ secrets.TOKEN }}" in script
    # nor the activity log of the agent calls
    assert VALUE not in json.dumps(bujang.agent.read_events())


def test_agent_cannot_resolve_unlisted_names(setup, monkeypatch):
    bujang, client = setup
    monkeypatch.setenv("SERVER_ONLY_KEY", "server-env-value-123")
    script = "#!/bin/bash\necho {{ secrets.SERVER_ONLY_KEY }}\n"
    headers = {**AGENT, "X-Agent-Tool": "submit_job", "X-Agent-Reason": "test"}
    r = client.post("/api/slurm/submit", json={"cluster": "alpha", "script": script}, headers=headers)
    assert "Not a listed secret: SERVER_ONLY_KEY" in r.get_data(as_text=True)
    assert "server-env-value-123" not in r.get_data(as_text=True)
    # a person still resolves any name (environment, Bitwarden, command)
    assert client.post("/api/slurm/submit", json={"cluster": "alpha", "script": script}).status_code == 200


def test_env_secret_resolved_for_a_person_is_redacted_for_the_agent(setup, tmp_path, monkeypatch):
    bujang, client = setup
    monkeypatch.setenv("PERSON_KEY", "person-only-value")
    assert resolve_secrets("{{ secrets.PERSON_KEY }}", bujang.secret_store) == "person-only-value"
    _job_file(tmp_path, "log.stdout", "person-only-value\n")
    data = client.get("/api/slurm/jobs/job_a/stdout/0/100", headers=AGENT).get_json()["data"]
    assert data == "{{ secrets.PERSON_KEY }}\n"


def test_binary_file_holding_a_secret_is_refused(setup, tmp_path):
    bujang, _ = setup
    path = _job_file(tmp_path, "out.bin", b"\x00\xff" + VALUE.encode() + b"\x00")
    from bujang.server.routes import Reply

    reply = bujang._redact_for_agent(Reply(file=str(path), media_type="application/octet-stream"))
    assert reply.status == 403
    text = _job_file(tmp_path, "out.txt", f"v={VALUE}")
    reply = bujang._redact_for_agent(Reply(file=str(text), media_type="text/plain"))
    assert reply.content == b"v={{ secrets.TOKEN }}"


def test_pipeline_threads_keep_the_agent_scope(setup):
    bujang, _ = setup
    import contextvars

    from bujang.server.secrets import in_agent_scope

    with agent_scope():
        ctx = contextvars.copy_context()
    assert ctx.run(in_agent_scope) and not in_agent_scope()


@pytest.mark.parametrize("prefix", ["", "x", "xy", "a longer prefix "])
@pytest.mark.parametrize("suffix", ["", "z", "\n", "zz-tail"])
def test_base64_found_at_any_alignment(prefix, suffix):
    secret = "hf_SuperSecretToken42"
    redactor = Redactor({secret: "HF"})
    encoded = base64.b64encode(f"{prefix}{secret}{suffix}".encode()).decode()
    out = redactor.text(f"line {encoded} end")
    assert "[redacted: secret HF (base64)]" in out
    # what is left cannot be decoded back to the secret
    assert secret not in out


def test_short_values_are_left_alone():
    assert Redactor({"abc": "SHORT"}).text("abc abc") == "abc abc"
