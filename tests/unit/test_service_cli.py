"""`bujang service`: the systemd user units of `bujang serve` and of the fake slurm"""

from __future__ import annotations

import pytest

from bujang.cli import main
from bujang.cli.service import common as service


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("BUJANG_CONFIG", "/etc/bujang")
    monkeypatch.setenv("BUJANG_SECRET_TOKEN", "hidden")
    calls = []
    monkeypatch.setattr(service, "systemctl", lambda *args, check=True: calls.append(args) or 0)
    monkeypatch.setattr(service.shutil, "which", lambda name: f"/usr/bin/{name}")
    return tmp_path, calls


def test_serve_print_changes_nothing(home, capsys):
    tmp, calls = home
    assert main(["service", "serve", "--print", "--port", "9000", "--fake-slurm", "--config", "c.yaml"]) == 0
    unit = capsys.readouterr().out
    assert "serve --host 127.0.0.1 --port 9000" in unit and "--fake-slurm" in unit
    assert "Environment=BUJANG_CONFIG=/etc/bujang" in unit
    assert "hidden" not in unit
    assert not (tmp / "config").exists() and calls == []


def test_slurm_install_shims_path_and_uninstall(home):
    tmp, calls = home
    bashrc = tmp / ".bashrc"
    bashrc.write_text("alias ll='ls -l'\n")
    assert main(["service", "slurm", "--port", "8123", "--add-to-path"]) == 0

    unit = (tmp / "config" / "systemd" / "user" / "bujang-fakeslurm.service").read_text()
    shims = tmp / "cache" / "bujang" / "fakeslurm" / "bin"
    assert f"--shims {shims}" in unit
    assert "BUJANG_FAKE_SLURM_URL=http://127.0.0.1:8123/api/fakeslurm" in unit
    assert "http://127.0.0.1:8123/api/fakeslurm" in (shims / "sbatch").read_text()
    assert ("enable", "bujang-fakeslurm.service") in calls
    # a reinstall keeps one block
    assert main(["service", "slurm", "--port", "8123", "--add-to-path"]) == 0
    assert bashrc.read_text().count(service.RC_BEGIN) == 1

    assert main(["service", "slurm", "--uninstall"]) == 0
    assert bashrc.read_text() == "alias ll='ls -l'\n"
    assert not (tmp / "config" / "systemd" / "user" / "bujang-fakeslurm.service").exists()


def test_quote():
    assert service._quote("/a/b") == "/a/b"
    assert service._quote("a b") == '"a b"'
    assert service._quote("50%") == "50%%"


def test_auto_update_install_and_uninstall(home, capsys):
    tmp, calls = home
    assert main(["service", "auto-update", "--print", "--on-calendar", "weekly"]) == 0
    out = capsys.readouterr().out
    assert "OnCalendar=weekly" in out and "service update" in out and "Type=oneshot" in out
    assert not (tmp / "config").exists() and calls == []

    assert main(["service", "auto-update", "--unit", "bujang"]) == 0
    folder = tmp / "config" / "systemd" / "user"
    assert "service update --unit bujang" in (folder / "bujang-update.service").read_text()
    assert "Persistent=true" in (folder / "bujang-update.timer").read_text()
    assert ("enable", "--now", "bujang-update.timer") in calls

    assert main(["service", "auto-update", "--uninstall"]) == 0
    assert not (folder / "bujang-update.timer").exists() and not (folder / "bujang-update.service").exists()


@pytest.fixture
def fake_update(home, monkeypatch):
    from bujang.cli.service import update as cli_update
    from bujang.server import update

    state = {"installed": "0.1.0", "latest": "0.2.0", "ran": [], "restarted": [], "active": {"bujang"}}
    method = {"kind": "uv-tool", "command": ["uv", "tool", "upgrade", "bujang"], "hint": None}

    def run(command, timeout=None):
        state["ran"].append(command)
        state["installed"] = state["latest"]
        return type("P", (), {"returncode": 0})()

    monkeypatch.setattr(update, "install_method", lambda: method)
    monkeypatch.setattr(update, "installed_version", lambda: state["installed"])
    monkeypatch.setattr(update, "fetch_latest", lambda timeout=5: state["latest"])
    monkeypatch.setattr(cli_update.subprocess, "run", run)
    monkeypatch.setattr(cli_update, "unit_active", lambda name: name in state["active"])
    monkeypatch.setattr(cli_update, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(service, "systemctl", lambda *args, check=True: state["restarted"].append(args) or 0)
    return state, method


def test_update_upgrades_and_restarts_active_units(fake_update):
    state, _ = fake_update
    assert main(["service", "update", "--check"]) == 0
    assert state["ran"] == []

    assert main(["service", "update"]) == 0
    assert state["ran"] == [["uv", "tool", "upgrade", "bujang"]]
    # bujang-fakeslurm is not running: left alone
    assert state["restarted"] == [("restart", "bujang.service")]

    # up to date now: nothing runs
    assert main(["service", "update"]) == 0
    assert len(state["ran"]) == 1


def test_update_source_checkout_is_left_alone(fake_update):
    state, method = fake_update
    method.update(kind="editable", command=None, hint="git pull")
    assert main(["service", "update"]) == 2
    assert state["ran"] == [] and state["restarted"] == []


# ── macOS: launchd agents ───────────────────────────────────────────────


@pytest.fixture
def mac(home, monkeypatch):
    import plistlib

    from bujang.cli.service import launchd

    tmp, _ = home
    calls = []
    monkeypatch.setattr(service, "backend", lambda: "launchd")
    monkeypatch.setattr(launchd, "launchctl", lambda *args, check=True, quiet=False: calls.append(args) or 0)
    monkeypatch.setattr(launchd, "is_loaded", lambda name: True)
    agents = tmp / "Library" / "LaunchAgents"
    return agents, calls, lambda name: plistlib.loads((agents / f"{name}.plist").read_bytes())


def test_launchd_serve_install_and_uninstall(mac):
    agents, calls, load = mac
    assert main(["service", "serve", "--port", "9000"]) == 0
    agent = load("bujang")
    assert agent["Label"] == "bujang"
    assert agent["ProgramArguments"][1:6] == ["serve", "--host", "127.0.0.1", "--port", "9000"]
    assert agent["EnvironmentVariables"]["BUJANG_CONFIG"] == "/etc/bujang"
    assert "BUJANG_SECRET_TOKEN" not in agent["EnvironmentVariables"]
    assert agent["KeepAlive"] == {"SuccessfulExit": False} and agent["AbandonProcessGroup"] is True
    assert agent["StandardOutPath"].endswith("Library/Logs/bujang/bujang.log")
    assert any(c[0] == "bootstrap" for c in calls)

    assert main(["service", "serve", "--uninstall"]) == 0
    assert not (agents / "bujang.plist").exists()
    assert any(c[0] == "bootout" for c in calls)


def test_launchd_auto_update(mac, capsys):
    agents, calls, load = mac
    assert main(["service", "auto-update", "--print", "--on-calendar", "Sun 04:30"]) == 0
    out = capsys.readouterr().out
    assert "StartCalendarInterval" in out and not agents.exists()

    assert main(["service", "auto-update"]) == 0
    agent = load("bujang.update")
    assert agent["StartCalendarInterval"] == [{"Hour": 0, "Minute": 0}]
    assert agent["ProgramArguments"][-2:] == ["service", "update"] and "KeepAlive" not in agent

    with pytest.raises(SystemExit):
        main(["service", "auto-update", "--on-calendar", "*-*-01 04:00"])


def test_launchd_calendar():
    from bujang.cli.service.launchd import calendar

    assert calendar("weekly") == [{"Weekday": 1, "Hour": 0, "Minute": 0}]
    assert calendar("*-*-* 04:15:00") == [{"Hour": 4, "Minute": 15}]
    assert calendar("Mon,Thu 4:00") == [{"Weekday": 1, "Hour": 4, "Minute": 0}, {"Weekday": 4, "Hour": 4, "Minute": 0}]


# ── a source checkout: bujang service rebuild ───────────────────────────


@pytest.fixture
def fake_rebuild(fake_update, tmp_path, monkeypatch):
    from bujang.cli.service import rebuild

    state, method = fake_update
    method.update(kind="editable", command=None, hint="git pull")
    root = tmp_path / "checkout"
    (root / "ui" / "node_modules").mkdir(parents=True)
    (root / "ui" / "package.json").write_text("{}")
    (root / "ui" / "package-lock.json").write_text("{}")
    (root / "ui" / "node_modules" / ".package-lock.json").write_text("{}")
    ran = []

    def run(command, cwd=None, timeout=None):
        ran.append((command[1:], cwd))
        return type("P", (), {"returncode": state.get("fail", {}).get(command[1], 0)})()

    monkeypatch.setattr(rebuild, "checkout_root", lambda: root)
    monkeypatch.setattr(rebuild.subprocess, "run", run)
    return state, ran, root


def test_rebuild_builds_the_ui_and_restarts(fake_rebuild):
    state, ran, root = fake_rebuild
    assert main(["service", "rebuild"]) == 0
    # node_modules is newer than the lock file: no npm install
    assert ran == [(["run", "build:app"], str(root / "ui"))]
    assert state["restarted"] == [("restart", "bujang.service")]


def test_rebuild_pull_install_and_a_failed_build(fake_rebuild):
    state, ran, root = fake_rebuild
    (root / "ui" / "node_modules" / ".package-lock.json").unlink()
    state["fail"] = {"run": 1}
    assert main(["service", "rebuild", "--pull"]) == 1
    assert ran == [
        (["pull", "--ff-only"], str(root)),
        (["install"], str(root / "ui")),
        (["run", "build:app"], str(root / "ui")),
    ]
    # the build failed: the services keep running the previous UI
    assert state["restarted"] == []


def test_rebuild_refuses_an_install_from_pypi(fake_update):
    state, _ = fake_update
    assert main(["service", "rebuild"]) == 2
    assert state["restarted"] == []
