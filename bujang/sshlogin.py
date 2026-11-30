"""Open the shared ssh connection (ControlMaster) of a host from the UI, MFA included.

bujang runs every ssh / rsync / scp without prompts: on the clusters with two-factor
authentication it reuses the ControlMaster connection the ssh config keeps open
(``ControlMaster auto`` + ``ControlPersist``). This module only opens that connection; nothing
else changes in how bujang talks to the clusters.

A login runs ``ssh -o BatchMode=no <host> true`` in a thread, with ``SSH_ASKPASS`` pointing at
:mod:`bujang.askpass` and ``SSH_ASKPASS_REQUIRE=force`` (OpenSSH >= 8.4): every prompt of ssh
(an MFA passcode or option, a password, a host key confirmation, the prompts of a ProxyJump host)
reaches the server over a private unix socket, the UI shows it and posts the answer. When ssh
exits the master stays in the background (ControlPersist), like after ``ssh <host>`` in a terminal.

States of a login: starting -> prompt <-> waiting -> ok | failed | cancelled. The answers are
handed to ssh and dropped: never logged, never stored.
"""

from __future__ import annotations

import json
import os
import secrets
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from . import sshcheck

ACTIVE = ("starting", "prompt", "waiting")

# stderr lines that say nothing to the user
_NOISE = ("warning: permanently added",)


@dataclass
class Login:
    id: str
    host: str
    cluster: str | None = None
    state: str = "starting"
    # the prompt waiting for an answer, and its kind: secret (masked input) | confirm (yes / no)
    prompt: str | None = None
    kind: str | None = None
    # what ssh printed so far (the instructions of the server: Duo menu, ...), no answer in it
    info: list[str] = field(default_factory=list)
    message: str = ""
    prompts: int = 0
    started: float = field(default_factory=time.time)
    finished: float | None = None

    # internal
    _answer: str | None = None
    _event: threading.Event = field(default_factory=threading.Event)
    _cancel: threading.Event = field(default_factory=threading.Event)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "host": self.host,
            "cluster": self.cluster,
            "state": self.state,
            "prompt": self.prompt,
            "kind": self.kind,
            "info": list(self.info),
            "message": self.message,
            "prompts": self.prompts,
            "started": self.started,
            "finished": self.finished,
        }


class LoginError(Exception):
    pass


# master(host) -> open | none | no
MasterCheck = Callable[[str], str]


class LoginManager:
    """The ssh logins started from the UI, one at a time per host.

    `ssh`: the ssh program (tests use a fake one); `master`: the ControlMaster check
    (:func:`bujang.sshcheck.master_state` by default); `prompt_timeout`: seconds to wait for an
    answer; `timeout`: seconds for the whole login; `max_prompts`: more prompts than this, the
    login stops (usually the key was refused and ssh keeps asking for a password).
    """

    def __init__(
        self,
        ssh: str = "ssh",
        master: MasterCheck | None = None,
        prompt_timeout: float = 180,
        timeout: float = 600,
        max_prompts: int = 5,
        connect_timeout: int = 30,
        keep: float = 900,
        on_connected: Callable[[str], None] | None = None,
    ):
        self.ssh = ssh
        self.master = master or (lambda host: sshcheck.master_state(host))
        self.prompt_timeout = prompt_timeout
        self.timeout = timeout
        self.max_prompts = max_prompts
        self.connect_timeout = connect_timeout
        # finished logins are kept this long (the UI reads their outcome)
        self.keep = keep
        # called with the host once a login succeeded (the syncs ask the connection again)
        self.on_connected = on_connected
        self._lock = threading.Lock()
        self._logins: dict[str, Login] = {}
        self._dir: str | None = None

    #
    # API
    #
    def start(self, host: str, cluster: str | None = None) -> Login:
        """Start a login to `host`, or return the one in progress"""
        if not host or host.startswith("-") or any(c.isspace() for c in host):
            raise LoginError(f"not an ssh host: {host!r}")
        with self._lock:
            self._gc()
            for login in self._logins.values():
                if login.host == host and login.state in ACTIVE:
                    return login
            login = Login(id=secrets.token_hex(6), host=host, cluster=cluster)
            self._logins[login.id] = login
        threading.Thread(target=self._run, args=(login,), name=f"ssh-login-{host}", daemon=True).start()
        return login

    def get(self, login_id: str) -> Login:
        with self._lock:
            login = self._logins.get(login_id)
        if login is None:
            raise KeyError(login_id)
        return login

    def active(self, host: str) -> Login | None:
        with self._lock:
            return next((x for x in self._logins.values() if x.host == host and x.state in ACTIVE), None)

    def answer(self, login_id: str, answer: str) -> Login:
        login = self.get(login_id)
        if login.state != "prompt":
            raise LoginError(f"the login to {login.host} is not waiting for an answer ({login.state})")
        login._answer = answer
        login.state = "waiting"
        login.prompt = None
        login._event.set()
        return login

    def cancel(self, login_id: str) -> Login:
        login = self.get(login_id)
        if login.state in ACTIVE:
            login._cancel.set()
            login._event.set()
        return login

    def shutdown(self):
        with self._lock:
            logins = list(self._logins.values())
        for login in logins:
            if login.state in ACTIVE:
                login._cancel.set()
                login._event.set()

    #
    # The login thread
    #
    def _gc(self):
        now = time.time()
        for key, login in list(self._logins.items()):
            if login.finished and now - login.finished > self.keep:
                del self._logins[key]

    def _workdir(self) -> str:
        """A private folder (0700): the askpass wrapper and the sockets of the logins"""
        if self._dir is None or not os.path.isdir(self._dir):
            self._dir = tempfile.mkdtemp(prefix="bujang-ssh-")
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "askpass.py")
            wrapper = os.path.join(self._dir, "askpass")
            with open(wrapper, "w", encoding="utf-8") as fp:
                fp.write(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -I {shlex.quote(script)} "$@"\n')
            os.chmod(wrapper, 0o700)
        return self._dir

    def _finish(self, login: Login, state: str, message: str = ""):
        login.state = state
        login.message = message
        login.prompt = None
        login.kind = None
        login._answer = None
        login.finished = time.time()

    def _run(self, login: Login):
        try:
            self._login(login)
        except Exception as exc:  # a bug, not a failure of the host: still an outcome
            self._finish(login, "failed", f"{type(exc).__name__}: {exc}")
        if login.state == "ok" and self.on_connected is not None:
            try:
                self.on_connected(login.host)
            except Exception:
                pass

    def _login(self, login: Login):
        if self.master(login.host) == "open":
            self._finish(login, "ok", "already connected")
            return

        workdir = self._workdir()
        token = secrets.token_hex(16)
        sock_path = os.path.join(workdir, f"{login.id}.sock")
        err_path = os.path.join(workdir, f"{login.id}.err")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        proc = None
        try:
            server.bind(sock_path)
            os.chmod(sock_path, 0o600)
            server.listen(1)
            server.settimeout(0.5)
            env = dict(os.environ)
            env.update(
                SSH_ASKPASS=os.path.join(workdir, "askpass"),
                SSH_ASKPASS_REQUIRE="force",
                BUJANG_ASKPASS_SOCK=sock_path,
                BUJANG_ASKPASS_TOKEN=token,
            )
            args = [
                self.ssh,
                "-o", "BatchMode=no",
                "-o", f"ConnectTimeout={self.connect_timeout}",
                login.host,
                "true",
            ]  # fmt: skip
            with open(err_path, "wb") as err:
                # its own session: the master it leaves behind is not tied to the server
                proc = subprocess.Popen(
                    args,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=err,
                    env=env,
                    start_new_session=True,
                )
            deadline = time.monotonic() + self.timeout
            while proc.poll() is None:
                if login._cancel.is_set():
                    self._kill(proc)
                    self._finish(login, "cancelled", "cancelled")
                    return
                if time.monotonic() > deadline:
                    self._kill(proc)
                    self._finish(login, "failed", f"no result in {self.timeout:g}s")
                    return
                try:
                    conn, _ = server.accept()
                except TimeoutError:
                    continue
                except OSError:
                    continue
                with conn:
                    if not self._prompt(login, conn, token, proc, err_path):
                        self._kill(proc)
                        if login.state in ACTIVE:
                            self._finish(login, "cancelled" if login._cancel.is_set() else "failed", login.message)
                        return

            stderr = _read(err_path)
            if proc.returncode != 0:
                _, last = sshcheck.classify(stderr)
                self._finish(login, "failed", last)
                login.info = _lines(stderr)
                return
            master = self.master(login.host)
            if master == "open":
                self._finish(login, "ok", "connected: bujang reuses this connection")
            else:
                self._finish(
                    login,
                    "ok",
                    "connected, but the ssh config keeps no shared connection for this host "
                    "(ControlMaster / ControlPersist): the next ssh may prompt again",
                )
        finally:
            server.close()
            for path in (sock_path, err_path):
                try:
                    os.unlink(path)
                except OSError:
                    pass
            if proc is not None and proc.poll() is None:
                self._kill(proc)

    def _prompt(self, login: Login, conn: socket.socket, token: str, proc, err_path: str) -> bool:
        """One prompt of ssh: show it, wait for the answer, hand it back. False: stop the login"""
        conn.settimeout(10)
        data = b""
        try:
            while not data.endswith(b"\n") and len(data) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
            request = json.loads(data or b"{}")
        except (OSError, ValueError):
            return True  # not a usable request: ignore it, ssh gets no answer for that prompt
        if not secrets.compare_digest(str(request.get("token", "")), token):
            return True

        text = str(request.get("prompt") or "").strip()
        kind = request.get("kind") or ""
        if kind == "none":
            # a notice (touch your security key, ...): no answer expected
            if text:
                login.info.append(text)
            _reply(conn, "")
            return True

        login.prompts += 1
        if login.prompts > self.max_prompts:
            login.message = f"ssh asked {login.prompts} times: is the key refused, or the answers wrong?"
            _reply(conn, None)
            return False

        login.info = _lines(_read(err_path))
        login._event.clear()
        login._answer = None
        login.kind = "confirm" if kind == "confirm" or _is_confirmation(text) else "secret"
        login.prompt = text
        login.state = "prompt"

        waited = time.monotonic() + self.prompt_timeout
        while not login._event.wait(0.5):
            if proc.poll() is not None:
                return True  # ssh gave up (server side timeout): the caller reads its exit
            if time.monotonic() > waited:
                login.message = f"no answer in {self.prompt_timeout:g}s"
                _reply(conn, None)
                return False
        if login._cancel.is_set():
            login.message = "cancelled"
            _reply(conn, None)
            return False
        answer, login._answer = login._answer, None
        _reply(conn, answer)
        return True

    @staticmethod
    def _kill(proc):
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


def _reply(conn: socket.socket, answer: str | None):
    try:
        conn.sendall(json.dumps({"answer": answer}).encode() + b"\n")
    except OSError:
        pass


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fp:
            return fp.read()
    except OSError:
        return ""


def _lines(text: str, limit: int = 30) -> list[str]:
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    lines = [line for line in lines if not line.lower().startswith(_NOISE)]
    return lines[-limit:]


def _is_confirmation(prompt: str) -> bool:
    text = prompt.lower()
    return "(yes/no" in text or "continue connecting" in text
