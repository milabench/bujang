"""ssh logins from the UI (bujang.sshlogin): a fake ssh that asks its prompts through the real
askpass helper and unix socket, then the /ssh routes through FastAPI."""

from __future__ import annotations

import os
import stat
import sys
import time

import pytest
from conftest import make_bujang
from fastapi import FastAPI
from fastapi.testclient import TestClient

from bujang.fastapi import create_router
from bujang.sshlogin import LoginManager

# The fake ssh: `-O check <host>` looks for <state>/master-<host>; a login to
#   mfa-*     asks a passcode (123456 opens the master), the banner on stderr first
#   key-*     no prompt, opens the master
#   plain-*   no prompt, no master (no ControlMaster in the ssh config)
#   hostkey-* a yes / no question, then like mfa-*
#   loop-*    asks a password again and again
#   down-*    cannot connect
FAKE_SSH = r"""#!{python}
import os, subprocess, sys
state = {state!r}
args = sys.argv[1:]
if "-O" in args:
    host = args[-1]
    if os.path.exists(os.path.join(state, "master-" + host)):
        sys.exit(0)
    if host.startswith("plain-"):
        print("No ControlPath specified for \"-O\" command", file=sys.stderr)
    else:
        print("Control socket connect(...): No such file or directory", file=sys.stderr)
    sys.exit(255)
host = args[-2]
with open(os.path.join(state, "calls"), "a") as fp:
    fp.write(" ".join(args) + "\n")

def ask(prompt):
    r = subprocess.run([os.environ["SSH_ASKPASS"], prompt], capture_output=True, text=True)
    if r.returncode != 0:
        print("read_passphrase: can't open /dev/tty", file=sys.stderr)
        sys.exit(255)
    return r.stdout.rstrip("\n")

def master():
    open(os.path.join(state, "master-" + host), "w").close()
    sys.exit(0)

if host.startswith("down-"):
    print("ssh: connect to host down port 22: Connection refused", file=sys.stderr)
    sys.exit(255)
if host.startswith("key-"):
    master()
if host.startswith("plain-"):
    sys.exit(0)
if host.startswith("loop-"):
    while True:
        ask("(me@loop) Password: ")
if host.startswith("hostkey-"):
    if ask("Are you sure you want to continue connecting (yes/no/[fingerprint])? ") != "yes":
        print("Host key verification failed.", file=sys.stderr)
        sys.exit(255)
print("Duo two-factor login for me", file=sys.stderr, flush=True)
if ask("(me@mfa) Passcode or option (1-1): ") == "123456":
    master()
print("me@mfa: Permission denied (keyboard-interactive).", file=sys.stderr)
sys.exit(255)
"""


@pytest.fixture
def fake_ssh(tmp_path):
    state = tmp_path / "ssh-state"
    state.mkdir()
    path = tmp_path / "ssh"
    path.write_text(FAKE_SSH.format(python=sys.executable, state=str(state)))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path), state


def _manager(fake_ssh, **kwargs) -> LoginManager:
    import subprocess

    path, _ = fake_ssh

    def master(host):
        r = subprocess.run([path, "-O", "check", host], capture_output=True, text=True)
        if r.returncode == 0:
            return "open"
        return "none" if "no controlpath" in r.stderr.lower() else "no"

    return LoginManager(ssh=path, master=master, **kwargs)


def _wait(manager, login_id, states, timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        login = manager.get(login_id)
        if login.state in states:
            return login
        time.sleep(0.05)
    raise AssertionError(f"login stuck in {manager.get(login_id).state}")


def test_mfa_prompt_round_trip(fake_ssh):
    manager = _manager(fake_ssh)
    login = manager.start("mfa-one", "one")
    login = _wait(manager, login.id, ("prompt",))
    assert login.kind == "secret"
    assert "Passcode or option" in login.prompt
    assert "Duo two-factor login for me" in login.info
    # one login per host: the same one comes back
    assert manager.start("mfa-one").id == login.id

    manager.answer(login.id, "123456")
    login = _wait(manager, login.id, ("ok", "failed"))
    assert login.state == "ok", login.message
    assert manager.master("mfa-one") == "open"
    # the answer is gone
    assert "123456" not in repr(login.as_dict())
    # BatchMode off for this one call only
    assert "BatchMode=no" in (fake_ssh[1] / "calls").read_text()


def test_wrong_passcode_fails(fake_ssh):
    manager = _manager(fake_ssh)
    login = _wait(manager, manager.start("mfa-two").id, ("prompt",))
    manager.answer(login.id, "000000")
    login = _wait(manager, login.id, ("ok", "failed"))
    assert login.state == "failed"
    assert "Permission denied" in login.message


def test_already_open_and_key_only(fake_ssh):
    manager = _manager(fake_ssh)
    login = _wait(manager, manager.start("key-a").id, ("ok", "failed"))
    assert login.state == "ok" and login.prompts == 0
    assert manager.master("key-a") == "open"
    login = _wait(manager, manager.start("key-a").id, ("ok", "failed"))
    assert login.message == "already connected"


def test_no_controlmaster_is_ok_with_a_note(fake_ssh):
    manager = _manager(fake_ssh)
    login = _wait(manager, manager.start("plain-a").id, ("ok", "failed"))
    assert login.state == "ok" and "ControlMaster" in login.message


def test_host_key_confirmation_then_mfa(fake_ssh):
    manager = _manager(fake_ssh)
    login = _wait(manager, manager.start("hostkey-a").id, ("prompt",))
    assert login.kind == "confirm"
    manager.answer(login.id, "yes")
    login = _wait(manager, login.id, ("prompt",))
    while login.kind == "confirm":  # the state can still show the first prompt for a moment
        login = _wait(manager, login.id, ("prompt",))
    manager.answer(login.id, "123456")
    assert _wait(manager, login.id, ("ok", "failed")).state == "ok"


def test_too_many_prompts_stops(fake_ssh):
    manager = _manager(fake_ssh, max_prompts=2)
    login = manager.start("loop-a")
    for _ in range(2):
        login = _wait(manager, login.id, ("prompt",))
        manager.answer(login.id, "nope")
    login = _wait(manager, login.id, ("failed", "cancelled"))
    assert login.state == "failed" and "asked 3 times" in login.message


def test_prompt_timeout_and_cancel(fake_ssh):
    manager = _manager(fake_ssh, prompt_timeout=0.5)
    login = _wait(manager, manager.start("mfa-slow").id, ("prompt",))
    login = _wait(manager, login.id, ("failed",))
    assert "no answer" in login.message

    manager = _manager(fake_ssh)
    login = _wait(manager, manager.start("mfa-cancel").id, ("prompt",))
    manager.cancel(login.id)
    assert _wait(manager, login.id, ("cancelled", "failed")).state == "cancelled"


def test_connection_refused(fake_ssh):
    manager = _manager(fake_ssh)
    login = _wait(manager, manager.start("down-a").id, ("ok", "failed"))
    assert login.state == "failed" and "Connection refused" in login.message


def test_refuses_option_like_hosts(fake_ssh):
    from bujang.sshlogin import LoginError

    manager = _manager(fake_ssh)
    for bad in ("-oProxyCommand=x", "a b", ""):
        with pytest.raises(LoginError):
            manager.start(bad)


def test_askpass_without_socket(monkeypatch, capsys):
    from bujang import askpass

    monkeypatch.delenv("BUJANG_ASKPASS_SOCK", raising=False)
    assert askpass.main(["askpass", "Password: "]) == 1


#
# Routes
#
def _client(tmp_path, fake_ssh, writable=True):
    bujang = make_bujang(tmp_path, settings_writable=writable)
    bujang.ssh_logins = _manager(fake_ssh)
    api = FastAPI()
    api.include_router(create_router(bujang))
    return TestClient(api), bujang


def test_routes(tmp_path, fake_ssh, monkeypatch):
    # the test clusters' hosts behave like mfa / key hosts
    client, bujang = _client(tmp_path, fake_ssh)
    bujang.clusters["alpha"].ssh = "mfa-alpha"
    bujang.clusters["beta"].ssh = "key-beta"

    r = client.get("/api/slurm/ssh/connections")
    assert r.status_code == 200, r.text
    hosts = {h["cluster"]: h for h in r.json()["hosts"]}
    assert hosts["alpha"]["host"] == "mfa-alpha" and hosts["alpha"]["master"] == "no"
    assert hosts["alpha"]["login_node"] is True and hosts["alpha"]["login"] is None
    assert client.get("/api/slurm/ssh/connections", params={"cluster": "beta"}).json()["hosts"][0]["host"] == "key-beta"
    assert client.get("/api/slurm/ssh/connections", params={"cluster": "nope"}).status_code == 400

    # by cluster: its login node
    r = client.post("/api/slurm/ssh/login", json={"cluster": "alpha"})
    assert r.status_code == 200, r.text
    login_id = r.json()["id"]
    login = _wait(bujang.ssh_logins, login_id, ("prompt",))
    r = client.get(f"/api/slurm/ssh/login/{login_id}")
    assert r.json()["state"] == "prompt" and "Passcode" in r.json()["prompt"]
    # the login in progress shows on the connections
    assert {h["cluster"]: h for h in client.get("/api/slurm/ssh/connections").json()["hosts"]}["alpha"]["login"]

    assert client.post(f"/api/slurm/ssh/login/{login_id}/answer", json={"answer": "1\n2"}).status_code == 400
    r = client.post(f"/api/slurm/ssh/login/{login_id}/answer", json={"answer": "123456"})
    assert r.status_code == 200, r.text
    assert _wait(bujang.ssh_logins, login.id, ("ok", "failed")).state == "ok"
    # not waiting any more
    assert client.post(f"/api/slurm/ssh/login/{login_id}/answer", json={"answer": "1"}).status_code == 409
    assert {h["cluster"]: h for h in client.get("/api/slurm/ssh/connections").json()["hosts"]}["alpha"][
        "master"
    ] == "open"

    # only the configured hosts
    assert client.post("/api/slurm/ssh/login", json={"host": "evil"}).status_code == 404
    assert client.post("/api/slurm/ssh/login", json={}).status_code == 400
    assert client.get("/api/slurm/ssh/login/nope").status_code == 404
    # a form post (cross site, no preflight) is refused
    assert client.post("/api/slurm/ssh/login", data={"cluster": "beta"}).status_code in (400, 415)


def test_routes_read_only(tmp_path, fake_ssh):
    client, bujang = _client(tmp_path, fake_ssh, writable=False)
    r = client.get("/api/slurm/ssh/connections")
    assert r.status_code == 200 and r.json()["writable"] is False
    assert client.post("/api/slurm/ssh/login", json={"cluster": "alpha"}).status_code == 403
    assert not os.path.exists(os.path.join(str(tmp_path), "ssh-state", "calls"))
