"""`bujang init` (job folder in ~/.config/bujang/config.yaml) and `bujang secret add`."""

from __future__ import annotations

import io
import os
import stat
import sys
from types import SimpleNamespace

import pytest
import yaml

from bujang.cli import main
from bujang.cli.init import Init
from bujang.cli.secret.add import Add
from bujang.cli.settings import resolve_config

SECRET = "BUJANG_TEST_SECRET_X"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fresh user: config dir and data dir under tmp_path, no plugin, no BUJANG_* override"""
    for key in list(os.environ):
        if key.startswith("BUJANG_"):
            monkeypatch.delenv(key)
    monkeypatch.delenv(SECRET, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".local" / "share"))
    monkeypatch.setenv("BUJANG_PLUGINS", "")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _config_file(home):
    return home / ".config" / "bujang" / "config.yaml"


def test_init_writes_the_job_folder(home):
    jobs = home / "research" / "jobs"
    assert main(["init", "--job-folder", str(jobs)]) == 0
    assert jobs.is_dir()
    assert yaml.safe_load(_config_file(home).read_text()) == {"local_cache": str(jobs)}
    # every command and the server read it
    assert resolve_config().local_cache == str(jobs)


def test_init_updates_and_keeps_other_keys(home):
    path = _config_file(home)
    path.parent.mkdir(parents=True)
    path.write_text("default_cluster: mila\nlocal_cache: /old\n")
    assert main(["init", "--job-folder", str(home / "new"), "--workdir", "scratch/proj"]) == 0
    data = yaml.safe_load(path.read_text())
    assert data == {"default_cluster": "mila", "local_cache": str(home / "new"), "workdir": "scratch/proj"}
    config = resolve_config()
    assert (config.local_cache, config.workdir, config.default_cluster) == (str(home / "new"), "scratch/proj", "mila")


def test_init_asks_with_the_current_folder_as_default(home, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    args = SimpleNamespace(job_folder=None, workdir=None, yes=False)
    assert Init.execute(args, out=io.StringIO(), interactive=True) == 0
    assert resolve_config().local_cache == str(home)

    monkeypatch.setattr("builtins.input", lambda prompt: "~/elsewhere")
    assert Init.execute(args, out=io.StringIO(), interactive=True) == 0
    assert resolve_config().local_cache == str(home / "elsewhere")


def test_init_without_terminal_uses_the_default(home):
    assert main(["init", "--yes"]) == 0
    assert resolve_config().local_cache == str(home)


def test_init_rejects_a_file(home):
    (home / "afile").write_text("x")
    assert main(["init", "--job-folder", str(home / "afile")]) == 2


def test_init_warns_when_the_environment_wins(home, monkeypatch, capsys):
    monkeypatch.setenv("BUJANG_LOCAL_CACHE", str(home / "env"))
    assert main(["init", "--job-folder", str(home / "jobs")]) == 0
    assert "BUJANG_LOCAL_CACHE is set" in capsys.readouterr().err


def test_init_notes_jobs_left_behind(home, capsys):
    main(["init", "--job-folder", str(home / "a")])
    (home / "a" / "train_1234").mkdir()
    capsys.readouterr()
    assert main(["init", "--job-folder", str(home / "b")]) == 0
    assert "stay there" in capsys.readouterr().out


def _stdin(monkeypatch, text):
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))


def _secrets_file(home):
    return home / "jobs" / ".secrets"


def test_secret_add_from_stdin_goes_to_the_job_folder(home, monkeypatch, capsys):
    main(["init", "--job-folder", str(home / "jobs")])
    _stdin(monkeypatch, "s3cret-value\n")
    assert main(["secret", "add", SECRET, "--stdin"]) == 0
    path = _secrets_file(home)
    assert path.read_text() == f"{SECRET}=s3cret-value\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    out = capsys.readouterr().out
    assert "s3cret-value" not in out and f"{{{{ secrets.{SECRET} }}}}" in out

    # the store the server builds resolves it
    from bujang.server.secrets import create_default_store

    assert create_default_store(resolve_config().secrets_root).get(SECRET) == "s3cret-value"


def test_secret_add_keeps_an_existing_one_unless_forced(home, monkeypatch):
    main(["init", "--job-folder", str(home / "jobs")])
    _stdin(monkeypatch, "one\n")
    main(["secret", "add", SECRET, "--stdin"])
    _stdin(monkeypatch, "two\n")
    assert main(["secret", "add", SECRET, "--stdin"]) == 1
    assert _secrets_file(home).read_text() == f"{SECRET}=one\n"
    _stdin(monkeypatch, "two\n")
    assert main(["secret", "add", SECRET, "--stdin", "--force"]) == 0
    assert _secrets_file(home).read_text() == f"{SECRET}=two\n"


def test_secret_add_prompt_hidden_and_confirmed(home, monkeypatch):
    main(["init", "--job-folder", str(home / "jobs")])
    answers = iter(["hidden", "hidden"])
    monkeypatch.setattr("getpass.getpass", lambda prompt: next(answers))
    args = SimpleNamespace(name=SECRET, stdin=False, force=False)
    assert Add.execute(args, out=io.StringIO(), interactive=True) == 0
    assert _secrets_file(home).read_text() == f"{SECRET}=hidden\n"

    answers = iter(["a", "b"])
    args.force = True
    assert Add.execute(args, out=io.StringIO(), interactive=True) == 2
    assert _secrets_file(home).read_text() == f"{SECRET}=hidden\n"


@pytest.mark.parametrize("name", ["bad-name", "with space", ""])
def test_secret_add_rejects_bad_names(home, name):
    args = SimpleNamespace(name=name, stdin=True, force=False)
    assert Add.execute(args, out=io.StringIO(), interactive=False) == 2


def test_secret_add_needs_a_terminal_or_stdin(home):
    args = SimpleNamespace(name=SECRET, stdin=False, force=False)
    assert Add.execute(args, out=io.StringIO(), interactive=False) == 2


def test_secret_add_refuses_when_secrets_toml_is_used(home, monkeypatch, capsys):
    main(["init", "--job-folder", str(home / "jobs")])
    (home / "jobs" / "secrets.toml").write_text("[dev]\n")
    _stdin(monkeypatch, "x\n")
    assert main(["secret", "add", SECRET, "--stdin"]) == 2
    assert "secrets.toml" in capsys.readouterr().err


def test_secret_add_warns_when_the_environment_shadows_it(home, monkeypatch, capsys):
    main(["init", "--job-folder", str(home / "jobs")])
    monkeypatch.setenv(SECRET, "from-env")
    _stdin(monkeypatch, "from-file\n")
    assert main(["secret", "add", SECRET, "--stdin"]) == 0
    assert "wins over the file" in capsys.readouterr().err


def test_secret_without_subcommand(home):
    assert main(["secret"]) == 1
