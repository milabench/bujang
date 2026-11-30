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
