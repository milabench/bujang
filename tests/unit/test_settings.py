"""The /settings routes, through FastAPI and Flask: same status and body, temp HOME, mocked ssh."""

from __future__ import annotations

import json
import os
import subprocess
import time

import pytest
import yaml
from conftest import make_bujang, make_config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from flask import Blueprint, Flask

from bujang import Bujang, sshcheck
from bujang import sshconfig as sc
from bujang.fastapi import create_router
from bujang.flask import register_flask
from bujang.server.sources import BujangPlugin

PLUGIN_CONFIG = """# demo clusters
Host alpha-login
    HostName alpha.example.org
    User DEMO_USER
"""

ORIGINAL = "# my own entries\r\nHost alpha-login\r\n    User old\r\n\r\nHost *\r\n    ServerAliveInterval 60\r\n"

# differ between the two sides (timestamps)
VOLATILE = {"backup"}


def _strip(value):
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in VOLATILE}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Temp HOME / XDG dirs, no BUJANG_* variable, and a demo plugin shipping an ssh config"""
    for key in list(os.environ):
        if key.startswith("BUJANG_"):
            monkeypatch.delenv(key)
    monkeypatch.delenv("TOKEN", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "home" / ".local" / "share"))

    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    (plugin_dir / "ssh_config").write_text(PLUGIN_CONFIG)

    def discover(names=None):
        plugin = BujangPlugin("demo", str(plugin_dir), "1.0.0", str(plugin_dir / "ssh_config"))
        return [plugin]

    monkeypatch.setattr("bujang.server.sources.discover_plugins", discover)
    monkeypatch.setattr(sc, "check_aliases", lambda path, aliases, timeout=10: [])
    return tmp_path


class Both:
    """The same Bujang setup behind Flask and FastAPI, each in its own folder"""

    def __init__(self, tmp_path, **kwargs):
        self.bases = {}
        self.bujangs = {}
        self.clients = {}
        for side in ("flask", "fastapi"):
            base = tmp_path / side
            base.mkdir()
            (base / "ssh").mkdir()
            bujang = make_bujang(base, user_config_dir=str(base / "config"), **kwargs)
            self.bases[side], self.bujangs[side] = base, bujang
            if side == "flask":
                app = Flask(__name__)
                bp = Blueprint("bujang", __name__)
                register_flask(bp, bujang)
                app.register_blueprint(bp)
                self.clients[side] = app.test_client()
            else:
                api = FastAPI()
                api.include_router(create_router(bujang))
                self.clients[side] = TestClient(api)

    def each(self, fn):
        for side in ("flask", "fastapi"):
            fn(self.bases[side], self.bujangs[side])

    def call(self, method, path, body=None, raw=None, headers=None):
        """`<base>` in the path and body is each side's folder; returns (status, data, body text)"""
        out = {}
        for side, client in self.clients.items():
            base = str(self.bases[side])
            url = path.replace("<base>", base)
            kwargs = {"headers": dict(headers or {})}
            if body is not None:
                kwargs["json"] = json.loads(json.dumps(body).replace("<base>", base))
            if raw is not None:
                kwargs["data" if side == "flask" else "content"] = raw
            if side == "flask":
                r = client.open(url, method=method, **kwargs)
                text = r.get_data().decode()
            else:
                r = client.request(method, url, **kwargs)
                text = r.content.decode()
            out[side] = (r.status_code, text.replace(base, "<base>"))

        (f_status, f_text), (a_status, a_text) = out["flask"], out["fastapi"]
        assert f_status == a_status, (path, f_text, a_text)
        f_data, a_data = json.loads(f_text), json.loads(a_text)
        if _strip(f_data) == f_data:
            assert f_text == a_text, path
        else:
            assert _strip(f_data) == _strip(a_data), path
        return f_status, f_data, f_text


@pytest.fixture
def ro(home):
    return Both(home)


@pytest.fixture
def rw(home):
    return Both(home, settings_writable=True)


def _ssh_body(**extra):
    return {"file": "<base>/ssh/config", **extra}


#
# Read only (the default for hosts)
#
def test_get_settings(ro):
    status, data, _ = ro.call("GET", "/api/slurm/settings")
    assert status == 200
    assert data["writable"] is False and "settings_writable=True" in data["read_only_reason"]
    assert data["user_file"]["path"] == "<base>/config/config.yaml"
    assert data["fields"]["local_cache"]["value"] == "<base>/cache"
    assert data["fields"]["local_cache"]["origin"]["kind"] == "code"
    assert data["fields"]["local_cache"]["restart"] is True
    assert data["fields"]["workdir"]["restart"] is False
    assert {c["name"]: c["remote_folder"] for c in data["clusters"]} == {
        "alpha": "~/scratch/bujang",
        "beta": "/scratch/bujang",
    }
    assert data["clusters"][0]["origin"]["kind"] == "explicit"
    assert data["database"]["backend"] == "sqlite" and data["database"]["host_provided"] is False
    tables = {t["name"]: t["rows"] for t in data["database"]["tables"]}
    assert tables["scheduled_jobs"] == 0
    general = data["general"]
    assert general["plugins"] == [{"name": "demo", "version": "1.0.0", "ssh_config": True}]
    assert general["default_cluster"] == "alpha"
    assert general["server"]["standalone"] is False
    default_instructions = general["mcp"].pop("default_instructions")
    assert general["mcp"] == {"mounted": False, "path": None, "disabled": False, "url": None}
    assert "log_note" in default_instructions
    assert data["fields"]["mcp_instructions"]["value"] is None
    assert "abcdefgh" not in json.dumps(data)


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("PUT", "/api/slurm/settings", {"workdir": "x"}),
        ("POST", "/api/slurm/settings/ssh/install", _ssh_body(values={"DEMO_USER": "me"})),
        ("POST", "/api/slurm/settings/ssh/remove", _ssh_body()),
    ],
)
def test_read_only_writes_are_403(ro, method, path, body):
    status, data, _ = ro.call(method, path, body)
    assert status == 403
    assert "read-only" in data["error"]
    ro.each(lambda base, b: assert_untouched(base))


def assert_untouched(base):
    assert not (base / "config" / "config.yaml").exists()
    assert not (base / "ssh" / "config").exists()


def test_read_only_still_previews_and_lists(ro):
    status, data, _ = ro.call("POST", "/api/slurm/settings/ssh/plan", _ssh_body(values={"DEMO_USER": "me"}))
    assert status == 200 and data["changed"] and "+    User me" in data["diff"]
    status, data, _ = ro.call("GET", "/api/slurm/settings/ssh?file=<base>/ssh/config")
    assert status == 200 and data["plugins"][0]["installed"] is False


#
# The user file
#
def test_put_writes_the_user_file(rw):
    status, data, _ = rw.call(
        "PUT", "/api/slurm/settings", {"workdir": "scratch/proj", "database_url": "sqlite:///<base>/other.db"}
    )
    assert status == 200, data
    assert data["written"] == {"path": "<base>/config/config.yaml", "keys": ["database_url", "workdir"]}

    def check(base, bujang):
        text = (base / "config" / "config.yaml").read_text()
        assert text.startswith("# bujang user settings")
        assert yaml.safe_load(text) == {"workdir": "scratch/proj", "database_url": f"sqlite:///{base}/other.db"}

    rw.each(check)
    # database_url is given in code (make_config): the file does not win, nothing to restart
    assert data["restart"] == []
    assert data["settings"]["fields"]["database_url"]["overridden"] is True

    # local_cache: expanded like `bujang init`, the folder is created
    status, data, _ = rw.call("PUT", "/api/slurm/settings", {"local_cache": "<base>/jobs/../jobs2"})
    assert status == 200
    rw.each(lambda base, b: (base / "jobs2").is_dir() or pytest.fail("not created"))
    assert data["settings"]["fields"]["local_cache"]["file"] == "<base>/jobs2"


def test_put_from_the_defaults_needs_a_restart_or_applies(home):
    from bujang.config import default_local_cache

    bujang = make_bujang(
        home / "one", user_config_dir=str(home / "cfg"), local_cache=default_local_cache(), settings_writable=True
    )
    bujang.config.workdir = "~/scratch/bujang"
    settings = bujang.settings
    out = settings.update({"local_cache": str(home / "jobs"), "workdir": "~/w"})
    assert out["restart"] == ["local_cache"] and out["applied"] == ["workdir"]
    fields = out["settings"]["fields"]
    assert fields["local_cache"]["pending"] is True and fields["local_cache"]["value"] == default_local_cache()
    # workdir applies now (the clusters without remote_folder use it)
    assert bujang.config.workdir == "~/w"


def test_env_override_is_reported(home, monkeypatch):
    monkeypatch.setenv("BUJANG_WORKDIR", "/from/env")
    bujang = make_bujang(home / "one", user_config_dir=str(home / "cfg"), workdir="/from/env")
    field = bujang.settings.info()["fields"]["workdir"]
    assert field["env"] == "BUJANG_WORKDIR" and field["origin"]["kind"] == "env" and field["overridden"]


@pytest.mark.parametrize(
    "body",
    [
        {"workdir": "a\nb: c"},
        {"workdir": "a\rb"},
        {"local_cache": "/tmp/x\n  evil: 1"},
        {"database_url": "sqlite:///x\nlocal_cache: /"},
        {"workdir": ""},
        {"workdir": 3},
        {"secrets_dir": "/x"},
        {},
    ],
)
def test_put_rejects_bad_values(rw, body):
    status, data, _ = rw.call("PUT", "/api/slurm/settings", body)
    assert status == 400, data
    rw.each(lambda base, b: assert_untouched(base))


def test_writes_need_a_json_content_type(rw):
    status, data, _ = rw.call(
        "PUT", "/api/slurm/settings", raw='{"workdir": "x"}', headers={"Content-Type": "text/plain"}
    )
    assert status == 415
    rw.each(lambda base, b: assert_untouched(base))


#
# Database
#
def test_database_password_is_masked(home):
    config = make_config(home, database_url="postgresql://alice:s3cr3tpw@db.example.org:5432/bujang")
    config.create_tables = False
    bujang = Bujang(config)
    for client in _clients(bujang):
        body = client("/api/slurm/settings")
        assert "s3cr3tpw" not in body
        data = json.loads(body)
        db = data["database"]
        assert db["url"] == "postgresql://alice:***@db.example.org:5432/bujang"
        assert (db["backend"], db["host"], db["name"]) == ("postgresql", "db.example.org", "bujang")
        assert data["fields"]["database_url"]["value"] == db["url"]


def test_host_provided_database_is_not_editable(home):
    from sqlalchemy import create_engine

    engine = create_engine(f"sqlite:///{home / 'host.db'}")
    bujang = make_bujang(home, database=engine, settings_writable=True)
    info = bujang.settings.info()
    assert info["database"]["host_provided"] and info["database"]["kind"] == "engine"
    assert info["fields"]["database_url"]["editable"] is False
    from bujang import BujangError

    with pytest.raises(BujangError) as err:
        bujang.settings.update({"database_url": "sqlite:///x.db"})
    assert err.value.status_code == 400


def _clients(bujang):
    app = Flask(__name__)
    register_flask(app, bujang)
    flask = app.test_client()
    api = FastAPI()
    api.include_router(create_router(bujang))
    fastapi = TestClient(api)
    yield lambda path: flask.get(path).get_data().decode()
    yield lambda path: fastapi.get(path).content.decode()


#
# SSH
#
def test_ssh_plan_install_remove_round_trip(rw):
    rw.each(lambda base, b: (base / "ssh" / "config").write_bytes(ORIGINAL.encode()))
    status, data, _ = rw.call("GET", "/api/slurm/settings/ssh?file=<base>/ssh/config")
    plugin = data["plugins"][0]
    assert plugin["installed"] is False and plugin["placeholders"] == ["DEMO_USER"]
    assert plugin["hosts"] == [
        {
            "alias": "alpha-login",
            "source": "alpha-login",
            "yours": {"User": "old"},
            "plugin": {"HostName": "alpha.example.org"},
        }
    ]
    assert plugin["inferred"] == {"DEMO_USER": "old"}

    status, plan, _ = rw.call("POST", "/api/slurm/settings/ssh/plan", _ssh_body(values={"DEMO_USER": "me"}))
    assert status == 200 and plan["changed"] and plan["hosts"] == plugin["hosts"]
    rw.each(lambda base, b: (base / "ssh" / "config").read_bytes() == ORIGINAL.encode() or pytest.fail("written"))

    status, done, _ = rw.call(
        "POST", "/api/slurm/settings/ssh/install", _ssh_body(values={"DEMO_USER": "me"}, base=plan["base"])
    )
    assert status == 200 and done["written"] and done["diff"] == plan["diff"]

    def installed(base, bujang):
        text = (base / "ssh" / "config").read_bytes().decode()
        # the user's User wins: left out of the block
        assert "# >>> bujang:demo 1.0.0" in text and "\r\n    User me\r\n" not in text
        assert "\r\n    HostName alpha.example.org\r\n" in text
        assert done["backup"] is not None

    rw.each(installed)

    status, data, _ = rw.call("GET", "/api/slurm/settings/ssh?file=<base>/ssh/config")
    plugin = data["plugins"][0]
    assert plugin["installed"] and plugin["up_to_date"] and plugin["values"] == {"DEMO_USER": "me"}

    status, done, _ = rw.call("POST", "/api/slurm/settings/ssh/remove", _ssh_body())
    assert status == 200 and done["written"]
    rw.each(lambda base, b: (base / "ssh" / "config").read_bytes() == ORIGINAL.encode() or pytest.fail("not restored"))
    rw.each(lambda base, b: len(list((base / "ssh").glob("config.bujang-*.bak"))) == 2 or pytest.fail("backups"))


def test_ssh_install_refuses_a_stale_preview(rw):
    status, plan, _ = rw.call("POST", "/api/slurm/settings/ssh/plan", _ssh_body(values={"DEMO_USER": "me"}))
    rw.each(lambda base, b: (base / "ssh" / "config").write_text("Host changed\n"))
    status, data, _ = rw.call(
        "POST", "/api/slurm/settings/ssh/install", _ssh_body(values={"DEMO_USER": "me"}, base=plan["base"])
    )
    assert status == 409 and "preview again" in data["error"]


@pytest.mark.parametrize(
    "body",
    [
        _ssh_body(values={"DEMO_USER": "me\nHost evil\n    ProxyCommand sh"}),
        _ssh_body(values={"DEMO_USER": "two words"}),
        _ssh_body(values={"DEMO_USER": "me#x"}),
        _ssh_body(values={"DEMO_USER": ""}),
        _ssh_body(values={"OTHER_NAME": "x"}),
        _ssh_body(values={}),  # DEMO_USER has no value
        {"file": "<base>/ssh/config\nx", "values": {"DEMO_USER": "me"}},
        _ssh_body(values={"DEMO_USER": "me"}, plugins=["nope"]),
    ],
)
def test_ssh_install_rejects_injection(rw, body):
    status, data, _ = rw.call("POST", "/api/slurm/settings/ssh/install", body)
    assert status == 400, data
    rw.each(lambda base, b: assert_untouched(base))


class FakeSsh:
    """sshcheck runner: alpha-login answers, beta-login asks for a password"""

    def __init__(self):
        self.calls = []

    def __call__(self, args, timeout):
        self.calls.append(args)
        assert "-o" in args or "-O" in args
        host = next(a for a in args if a.endswith("-login"))
        if "-O" in args:
            return subprocess.CompletedProcess(args, 255, "", "No ControlPath specified")
        if host == "beta-login":
            return subprocess.CompletedProcess(args, 255, "", "user@beta: Permission denied (keyboard-interactive).")
        if args[-1] == "true":
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 0, "alpha1\nhas:sbatch\nhas:squeue\nhas:sacct\nworkdir:ok\n", "")


def test_ssh_test(ro):
    fakes = []

    def setup(base, bujang):
        fakes.append(FakeSsh())
        bujang.ssh_check_runner = fakes[-1]

    ro.each(setup)
    status, data, _ = ro.call("POST", "/api/slurm/settings/ssh/test", {"timeout": 3})
    assert status == 200, data
    rows = {r["host"]: r for r in data["results"]}
    assert data["ok"] is False
    assert rows["alpha-login"]["ok"] and rows["alpha-login"]["slurm"] == "ok"
    assert rows["beta-login"]["ssh"] == "auth" and "ssh beta-login" in rows["beta-login"]["hints"][0]
    # BatchMode on every connection: never a prompt
    assert all("BatchMode=yes" in c for c in fakes[0].calls if "-O" not in c)

    status, data, _ = ro.call("POST", "/api/slurm/settings/ssh/test", {"clusters": ["beta"]})
    assert [r["host"] for r in data["results"]] == ["beta-login"]
    status, data, _ = ro.call("POST", "/api/slurm/settings/ssh/test", {"clusters": ["nope"]})
    assert status == 400


def test_check_all_deadline():
    def slow(args, timeout):
        time.sleep(1.5)
        return subprocess.CompletedProcess(args, 0, "", "")

    start = time.monotonic()
    results = sshcheck.check_all([sshcheck.Target("h", "c")], 1, slow, deadline=0.3)
    assert time.monotonic() - start < 1.2
    assert results[0].ssh == "timeout" and "0.3" in results[0].message


#
# Secrets
#
def test_secrets_names_and_env_shadowing(ro, monkeypatch):
    monkeypatch.setenv("TOKEN", "from-env-value")
    status, data, text = ro.call("GET", "/api/slurm/settings/secrets")
    assert status == 200
    assert data["secrets"] == [{"name": "TOKEN", "source": "file", "env_shadowed": True}]
    assert data["file"] == "<base>/secrets/.secrets" and data["editable"] is True
    assert "abcdefgh" not in text and "from-env-value" not in text


def test_secret_values_never_come_back(rw):
    status, _, text = rw.call("POST", "/api/slurm/secrets/set", {"key": "NEW_ONE", "value": "hunter2-value"})
    assert status == 200 and "hunter2-value" not in text
    for path in ("/api/slurm/settings", "/api/slurm/settings/secrets", "/api/slurm/secrets/list"):
        status, _, text = rw.call("GET", path)
        assert status == 200 and "hunter2-value" not in text and "abcdefgh" not in text
    status, data, _ = rw.call("GET", "/api/slurm/settings/secrets")
    assert [s["name"] for s in data["secrets"]] == ["NEW_ONE", "TOKEN"]


@pytest.mark.parametrize(
    "body", [{"key": "A", "value": "x\nB=y"}, {"key": "A\nB", "value": "x"}, {"key": "A-B", "value": "x"}]
)
def test_secret_set_rejects_newline_injection(rw, body):
    status, _, _ = rw.call("POST", "/api/slurm/secrets/set", body)
    assert status == 400
    rw.each(lambda base, b: (base / "secrets" / ".secrets").read_text() == "TOKEN=abcdefgh\n" or pytest.fail())


#
# The standalone server
#
def test_standalone_app_is_writable_and_reports_mcp(home):
    from bujang.cli.serve import app as app_module

    app = app_module.create_app(bujang=make_bujang(home / "s"), start=False, mcp=False)
    data = TestClient(app).get("/api/slurm/settings").json()
    assert data["writable"] is True
    assert data["general"]["server"] == {"standalone": True, "host": "127.0.0.1", "url": None}
    assert data["general"]["mcp"]["disabled"] is True and data["general"]["mcp"]["mounted"] is False


def test_dev_mode_redirects_the_ui_to_vite(home, monkeypatch):
    from bujang.cli import dev
    from bujang.cli.serve import app as app_module

    env = dev.child_env([], None, "127.0.0.1", 8000, 5173)
    assert env["BUJANG_DEV_UI_URL"] == "http://127.0.0.1:5173"

    monkeypatch.setenv("BUJANG_DEV_UI_URL", "http://127.0.0.1:5173/")
    client = TestClient(app_module.create_app(bujang=make_bujang(home / "d"), start=False, mcp=False))
    r = client.get("/jobs/submit?cluster=alpha", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "http://127.0.0.1:5173/jobs/submit?cluster=alpha"
    assert client.get("/", follow_redirects=False).headers["location"] == "http://127.0.0.1:5173/"
    assert client.get("/api/slurm/settings").status_code == 200
    assert client.get("/api/nope", follow_redirects=False).status_code == 404


def test_dev_prints_the_ui_url_first(home, monkeypatch, tmp_path):
    import io

    from bujang.cli import dev

    ui = tmp_path / "ui"
    (ui / "node_modules").mkdir(parents=True)
    (ui / "package.json").write_text("{}")
    monkeypatch.setattr(dev.shutil, "which", lambda name: "/usr/bin/npm")

    class Proc:
        stdout = None

        def poll(self):
            return 0

        def send_signal(self, sig):
            pass

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(dev.subprocess, "Popen", lambda *a, **k: Proc())
    out = io.StringIO()
    dev.run_dev(ui_dir=ui, out=out)
    lines = [line for line in out.getvalue().splitlines() if line.startswith("bujang dev:")]
    assert lines[0] == "bujang dev: open the UI at http://127.0.0.1:5173"
    assert lines[1].startswith("bujang dev: API on http://127.0.0.1:8765")


def test_ssh_test_uses_the_real_runner_by_default(home, monkeypatch):
    fake = FakeSsh()
    monkeypatch.setattr(sshcheck, "_run", fake)
    bujang = make_bujang(home / "r")
    assert bujang.ssh_check_runner is None
    out = bujang.settings.ssh_test({"clusters": ["alpha"]})
    assert out["ok"] and fake.calls


def test_put_show_examples_applies_now(home):
    from bujang import BujangError

    bujang = make_bujang(home / "one", user_config_dir=str(home / "cfg"), settings_writable=True)
    assert "hello_world.sh" in bujang.templates.list_templates()
    out = bujang.settings.update({"show_examples": False})
    assert out["applied"] == ["show_examples"] and out["restart"] == []
    assert out["settings"]["fields"]["show_examples"]["value"] is False
    assert yaml.safe_load((home / "cfg" / "config.yaml").read_text()) == {"show_examples": False}
    assert "hello_world.sh" not in bujang.templates.list_templates()
    with pytest.raises(BujangError):
        bujang.settings.update({"show_examples": "no"})


def test_put_jobs_merged_applies_now(home):
    from bujang import BujangError

    bujang = make_bujang(home / "one", user_config_dir=str(home / "cfg"), settings_writable=True)
    assert bujang.settings.info()["fields"]["jobs_merged"]["value"] is True
    out = bujang.settings.update({"jobs_merged": False})
    assert out["applied"] == ["jobs_merged"] and bujang.config.jobs_merged is False
    assert yaml.safe_load((home / "cfg" / "config.yaml").read_text()) == {"jobs_merged": False}
    with pytest.raises(BujangError):
        bujang.settings.update({"jobs_merged": "split"})


def test_put_mcp_instructions_applies_now(home, monkeypatch):
    pytest.importorskip("mcp")
    from bujang import BujangError, mcp_server

    monkeypatch.setattr(mcp_server, "INSTRUCTIONS", mcp_server.DEFAULT_INSTRUCTIONS)
    bujang = make_bujang(home / "one", user_config_dir=str(home / "cfg"), settings_writable=True)
    text = "Use only the cpu profiles.\nAsk before running more than 4 jobs."
    out = bujang.settings.update({"mcp_instructions": f"  {text}\r\n"})
    assert out["applied"] == ["mcp_instructions"] and out["restart"] == []
    assert out["settings"]["fields"]["mcp_instructions"]["value"] == text
    assert yaml.safe_load((home / "cfg" / "config.yaml").read_text()) == {"mcp_instructions": text}
    assert mcp_server.INSTRUCTIONS == text

    # blank: back to the default ones, the key removed from the user file
    bujang.settings.update({"mcp_instructions": "  "})
    assert mcp_server.INSTRUCTIONS == mcp_server.DEFAULT_INSTRUCTIONS
    assert "mcp_instructions" not in (yaml.safe_load((home / "cfg" / "config.yaml").read_text()) or {})

    for bad in (3, "a\x00b", "x" * 5000):
        with pytest.raises(BujangError):
            bujang.settings.update({"mcp_instructions": bad})


def test_put_twice_applies_both(home):
    # the second PUT of a field the first one applied (the sources were read at start up)
    bujang = make_bujang(home / "one", user_config_dir=str(home / "cfg"), settings_writable=True)
    assert bujang.settings.update({"show_examples": False})["applied"] == ["show_examples"]
    out = bujang.settings.update({"show_examples": True})
    assert out["applied"] == ["show_examples"] and bujang.config.show_examples is True
    assert out["settings"]["fields"]["show_examples"]["overridden"] is False
