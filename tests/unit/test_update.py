"""GET /update (PyPI check, once a day) and POST /update (self-update, then restart)."""

from __future__ import annotations

import subprocess

import pytest
from conftest import make_bujang
from fastapi import FastAPI
from fastapi.testclient import TestClient

from bujang import __version__
from bujang.fastapi import create_router
from bujang.server import update as U

UV_TOOL = {"kind": "uv-tool", "command": ["uv", "tool", "upgrade", "bujang"], "hint": None}
EDITABLE = {"kind": "editable", "command": None, "hint": "a source checkout: update it with git pull"}


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.delenv("BUJANG_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(U, "install_method", lambda: dict(UV_TOOL))

    def build(writable=True, standalone=True, latest="99.0.0"):
        bujang = make_bujang(tmp_path)
        bujang.settings_writable = writable
        bujang.server_info["standalone"] = standalone
        calls = []

        def fetch():
            calls.append(1)
            if isinstance(latest, Exception):
                raise latest
            return latest

        bujang.updates._fetch = fetch
        app = FastAPI()
        app.include_router(create_router(bujang))
        return bujang, TestClient(app), calls

    return build


def test_version_compare():
    assert U.is_newer("0.2.0", "0.1.10")
    assert U.is_newer("0.1.10", "0.1.9")
    assert not U.is_newer("0.1.2", "0.1.2")
    assert not U.is_newer(None, "0.1.2")


def test_check_asks_pypi_once_a_day(make, monkeypatch):
    bujang, client, calls = make()
    data = client.get("/api/slurm/update").json()
    assert data["current"] == __version__ and data["latest"] == "99.0.0"
    assert data["update_available"] and data["can_update"] and data["error"] is None

    client.get("/api/slurm/update")
    assert len(calls) == 1
    client.get("/api/slurm/update", params={"force": 1})
    assert len(calls) == 2

    # a day later
    now = U.time.time()
    monkeypatch.setattr(U.time, "time", lambda: now + U.CHECK_INTERVAL + 1)
    client.get("/api/slurm/update")
    assert len(calls) == 3


def test_failed_check_retries_after_an_hour(make, monkeypatch):
    bujang, client, calls = make(latest=OSError("offline"))
    data = client.get("/api/slurm/update").json()
    assert data["error"] == "cannot reach PyPI (OSError)" and not data["update_available"]
    client.get("/api/slurm/update")
    assert len(calls) == 1
    now = U.time.time()
    monkeypatch.setattr(U.time, "time", lambda: now + U.RETRY_INTERVAL + 1)
    client.get("/api/slurm/update")
    assert len(calls) == 2


def test_check_can_be_turned_off(make, monkeypatch):
    monkeypatch.setenv("BUJANG_UPDATE_CHECK", "0")
    bujang, client, calls = make()
    data = client.get("/api/slurm/update").json()
    assert data["enabled"] is False and data["latest"] is None and not calls


def test_same_version_is_not_an_update(make):
    bujang, client, _ = make(latest=__version__)
    assert client.get("/api/slurm/update").json()["update_available"] is False


@pytest.mark.parametrize(
    "writable, standalone, status",
    [(False, True, 403), (True, False, 403)],
)
def test_upgrade_refused(make, writable, standalone, status):
    bujang, client, _ = make(writable=writable, standalone=standalone)
    assert client.get("/api/slurm/update").json()["can_update"] is False
    assert client.post("/api/slurm/update", json={}).status_code == status


def test_upgrade_refused_for_a_source_checkout(make, monkeypatch):
    monkeypatch.setattr(U, "install_method", lambda: dict(EDITABLE))
    bujang, client, _ = make()
    reply = client.post("/api/slurm/update", json={})
    assert reply.status_code == 409 and "git pull" in reply.json()["error"]


def test_upgrade_needs_json(make):
    bujang, client, _ = make()
    assert client.post("/api/slurm/update", content=b"", headers={"content-type": "text/plain"}).status_code == 415


def test_upgrade_runs_the_installer_and_restarts(make, monkeypatch):
    bujang, client, _ = make()
    ran = []

    def run(cmd, **kwargs):
        ran.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "Updated bujang v0.1.2 -> v99.0.0\n", "")

    monkeypatch.setattr(U.subprocess, "run", run)
    monkeypatch.setattr(U, "installed_version", lambda: "99.0.0")
    restarted = []
    bujang.updates.restart_handler = lambda: restarted.append(1)

    class Timer:
        def __init__(self, delay, fn):
            self.fn = fn

        def start(self):
            self.fn()

    monkeypatch.setattr(U.threading, "Timer", Timer)

    data = client.post("/api/slurm/update", json={}).json()
    assert ran == [UV_TOOL["command"]]
    assert data["success"] and data["installed"] == "99.0.0" and data["restarting"] is True
    assert restarted == [1]


def test_upgrade_failure_returns_the_output(make, monkeypatch):
    bujang, client, _ = make()
    monkeypatch.setattr(U.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "no network"))
    bujang.updates.restart_handler = lambda: pytest.fail("no restart after a failure")
    data = client.post("/api/slurm/update", json={}).json()
    assert data["success"] is False and "no network" in data["output"]
    # not stuck as running
    assert client.get("/api/slurm/update").json()["running"] is False
