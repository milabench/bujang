"""`bujang ssh`: managed blocks in an ssh config (temp files only) and the connectivity test (mocked ssh)."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

from bujang import sshcheck
from bujang import sshconfig as sc
from bujang.cli import main
from bujang.cli.ssh import install as ssh_install
from bujang.cli.ssh import test as ssh_test
from bujang.server.sources import BujangPlugin

PLUGIN_CONFIG = """# demo clusters
# replace DEMO_USER (comments are not rendered)

Host alpha
    HostName alpha.example.org
    User DEMO_USER

Host beta-login beta
    HostName beta.example.org
    User DEMO_USER
"""


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    path = tmp_path / "plugin_ssh_config"
    path.write_text(PLUGIN_CONFIG)
    state = {"version": "1.0.0"}

    def discover(names=None):
        p = BujangPlugin(name="demo", config_dir=str(tmp_path), version=state["version"], ssh_config=str(path))
        return [p] if names is None or "demo" in names else []

    monkeypatch.setattr("bujang.server.sources.discover_plugins", discover)
    monkeypatch.setattr(sc, "check_aliases", lambda path, aliases, timeout=10: [])
    return SimpleNamespace(path=path, state=state)


@pytest.fixture
def config(tmp_path):
    return tmp_path / "ssh" / "config"


def run(*args):
    return main(["ssh", *args])


def install(config, *extra):
    return run("install", "--plugin", "demo", "--file", str(config), "--set", "DEMO_USER=me", *extra)


def backups(config):
    return sorted(p for p in config.parent.iterdir() if ".bujang-" in p.name and p.name.endswith(".bak"))


#
# install / update / remove
#
def test_install_into_missing_file(plugin, config):
    assert install(config) == 0
    text = config.read_text()
    assert text.startswith("# >>> bujang:demo 1.0.0 (managed by `bujang ssh`, do not edit inside) >>>\n")
    assert "# bujang-vars: DEMO_USER=me\n" in text
    assert "    User me\n" in text and "DEMO_USER\n" not in text.split("bujang-vars")[1]
    assert "# replace DEMO_USER" in text, "comments are kept as they are"
    assert text.endswith("# <<< bujang:demo <<<\n")
    assert stat.S_IMODE(os.stat(config).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(config.parent).st_mode) == 0o700
    assert backups(config) == [], "nothing to back up"


def test_install_into_empty_file(plugin, config):
    config.parent.mkdir()
    config.write_text("")
    assert install(config, "--no-backup") == 0
    assert sc.installed(config.read_text())[0].name == "demo"


def test_install_twice_is_idempotent(plugin, config, capsys):
    install(config)
    first = config.read_text()
    assert install(config) == 0
    assert config.read_text() == first
    assert "up to date" in capsys.readouterr().out
    # the values are remembered: no --set needed
    assert run("install", "--plugin", "demo", "--file", str(config)) == 0
    assert config.read_text() == first


def test_update_replaces_the_block_in_place(plugin, config):
    config.parent.mkdir()
    config.write_text("Host before\n    User a\n")
    install(config)
    with open(config, "a") as fp:
        fp.write("Host after\n    User b\n")

    plugin.state["version"] = "2.0.0"
    plugin.path.write_text(PLUGIN_CONFIG.replace("alpha.example.org", "alpha2.example.org"))
    assert install(config) == 0
    text = config.read_text()
    assert text.count("# >>> bujang:demo") == 1
    assert "bujang:demo 2.0.0" in text and "alpha2.example.org" in text and "alpha.example.org" not in text
    assert text.startswith("Host before\n    User a\n# >>> bujang:demo 2.0.0")
    assert text.endswith("# <<< bujang:demo <<<\nHost after\n    User b\n")


def test_remove_restores_the_original(plugin, config):
    config.parent.mkdir()
    original = "# mine\nHost x\n    User y\n"
    config.write_text(original)
    install(config, "--no-backup")
    assert config.read_text() != original
    assert run("remove", "--plugin", "demo", "--file", str(config), "--no-backup") == 0
    assert config.read_bytes() == original.encode()


def test_crlf_and_missing_final_newline(plugin, config):
    config.parent.mkdir()
    config.write_bytes(b"Host x\r\n    User y")
    install(config, "--no-backup")
    data = config.read_bytes()
    assert data.startswith(b"Host x\r\n    User y\r\n# >>> bujang:demo")
    assert b"\n" not in data.replace(b"\r\n", b"")
    run("remove", "--file", str(config), "--no-backup")
    assert config.read_bytes() == b"Host x\r\n    User y\r\n"


def test_backups(plugin, config):
    config.parent.mkdir()
    config.write_text("Host x\n")
    install(config)
    copies = backups(config)
    assert len(copies) == 1 and copies[0].read_text() == "Host x\n"

    run("remove", "--file", str(config))
    assert len(backups(config)) == 2

    install(config, "--no-backup")
    assert len(backups(config)) == 2


def test_dry_run_writes_nothing(plugin, config, capsys):
    config.parent.mkdir()
    config.write_text("Host x\n")
    assert install(config, "--dry-run") == 0
    out = capsys.readouterr().out
    assert "+# >>> bujang:demo" in out and "dry run" in out
    assert config.read_text() == "Host x\n"
    assert backups(config) == []


def test_mode_is_kept(plugin, config):
    config.parent.mkdir()
    config.write_text("Host x\n")
    os.chmod(config, 0o640)
    install(config)
    assert stat.S_IMODE(os.stat(config).st_mode) == 0o640


def test_symlink_is_followed(plugin, tmp_path):
    target = tmp_path / "real_config"
    target.write_text("Host x\n")
    link = tmp_path / "link_config"
    link.symlink_to(target)
    install(link, "--no-backup")
    assert link.is_symlink()
    assert "bujang:demo" in target.read_text()


def test_placeholder_without_value_and_no_tty(plugin, config, capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert run("install", "--plugin", "demo", "--file", str(config)) == 2
    assert "DEMO_USER" in capsys.readouterr().err
    assert not config.exists()


def test_placeholder_prompt_on_a_tty(plugin, config, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: "asked")
    args = SimpleNamespace(plugin=["demo"], file=str(config), set=[], dedupe=False, no_backup=True, dry_run=False)
    assert ssh_install.Install.execute(args, out=io.StringIO(), interactive=True) == 0
    assert "User asked" in config.read_text()


def test_show(plugin, config, capsys):
    assert run("show", "--plugin", "demo", "--file", str(config), "--set", "DEMO_USER=me") == 0
    out = capsys.readouterr().out
    assert "    User me" in out and out.startswith("# >>> bujang:demo")


#
# dedupe
#
USER_FILE = """Host alpha
    User old

Host gamma beta other
    User x

Host alpha*
    User wild

Match host alpha
    User matched

Host *
    ServerAliveInterval 10
"""


def test_conflicts_are_warned_without_dedupe(plugin, config, capsys):
    config.parent.mkdir()
    config.write_text(USER_FILE)
    install(config, "--no-backup")
    err = capsys.readouterr().err
    assert "line 1: `Host alpha` also defines alpha" in err
    assert "line 4: `Host gamma beta other` also defines beta" in err
    assert config.read_text().startswith(USER_FILE)


def test_dedupe(plugin, config):
    config.parent.mkdir()
    config.write_text(USER_FILE)
    assert install(config, "--no-backup", "--dedupe") == 0
    text = config.read_text()
    outside = text.split("# >>> bujang:demo")[0]
    # exact duplicate: the stanza is gone
    assert "Host alpha\n    User old" not in outside
    # multi pattern line: only the alias goes
    assert "Host gamma other\n    User x\n" in outside
    # wildcards, Match and Host * are left alone
    assert "Host alpha*\n    User wild\n" in outside
    assert "Match host alpha\n    User matched\n" in outside
    assert "Host *\n    ServerAliveInterval 10\n" in outside


def test_dedupe_keeps_stanzas_with_include(plugin, config):
    config.parent.mkdir()
    config.write_text("Host alpha\n    Include other.conf\n")
    install(config, "--no-backup", "--dedupe")
    assert config.read_text().startswith("Host alpha\n    Include other.conf\n")


def test_dedupe_collapses_duplicate_blocks(plugin, config):
    install(config, "--no-backup")
    block = config.read_text()
    config.write_text(block + "Host mine\n" + block)
    assert install(config, "--no-backup") == 0
    assert config.read_text().count("# >>> bujang:demo") == 2, "warned, not removed without --dedupe"
    assert install(config, "--no-backup", "--dedupe") == 0
    assert config.read_text() == block + "Host mine\n"


#
# test: ssh mocked
#
class FakeSsh:
    """Answers the ssh commands of one host: ssh -O check, ssh ... true, ssh ... <script>"""

    def __init__(self, master=0, connect=(0, ""), script="cn-login1\nhas:sbatch\nhas:squeue\nhas:sacct\nworkdir:ok\n"):
        self.master, self.connect, self.script = master, connect, script
        self.calls = []

    def __call__(self, args, timeout):
        self.calls.append(args)
        assert "-O" in args or "BatchMode=yes" in args, "never prompts"
        if "-O" in args:
            return subprocess.CompletedProcess(args, self.master, "", "" if self.master == 0 else "No ControlPath")
        if args[-1] == "true":
            if self.connect == "timeout":
                raise subprocess.TimeoutExpired(args, timeout)
            rc, err = self.connect
            return subprocess.CompletedProcess(args, rc, "", err)
        return subprocess.CompletedProcess(args, 0, self.script, "")


def _check(fake, **target):
    return sshcheck.check(
        sshcheck.Target(**{"host": "alpha", "cluster": "alpha", "remote_folder": "~/w", **target}), timeout=3, run=fake
    )


def test_check_pass():
    fake = FakeSsh()
    r = _check(fake)
    assert (r.ok, r.ssh, r.master, r.slurm, r.workdir, r.remote_hostname) == (
        True,
        "ok",
        "open",
        "ok",
        "ok",
        "cn-login1",
    )
    assert r.latency is not None
    script = fake.calls[-1][-1]
    assert 'd="$HOME"' in script and "test -w" in script and "mkdir" not in script


def test_check_auth_failure_with_hint():
    fake = FakeSsh(master=255, connect=(255, "user@alpha: Permission denied (publickey,keyboard-interactive).\n"))
    r = _check(fake)
    assert (r.ok, r.ssh, r.master) == (False, "auth", "none")
    assert any("run `ssh alpha` once in a terminal to open the shared connection" in h for h in r.hints)


def test_check_timeout():
    assert _check(FakeSsh(connect="timeout")).ssh == "timeout"
    r = _check(FakeSsh(connect=(255, "ssh: connect to host alpha port 22: Connection timed out\n")))
    assert (r.ok, r.ssh) == (False, "timeout")


def test_check_dns_and_refused():
    r = _check(FakeSsh(connect=(255, "ssh: Could not resolve hostname alpha: Name or service not known\n")))
    assert r.ssh == "dns" and not any("terminal" in h for h in r.hints)
    assert _check(FakeSsh(connect=(255, "ssh: connect to host a port 22: Connection refused\n"))).ssh == "refused"


def test_check_slurm_missing():
    r = _check(FakeSsh(script="dm1\nmissing:sbatch\nhas:squeue\nmissing:sacct\nworkdir:ok\n"))
    assert (r.ok, r.slurm) == (False, "missing sbatch sacct")
    # an ssh executor host (data mover) does not need them
    r = _check(FakeSsh(script="dm1\nmissing:sbatch\nmissing:squeue\nmissing:sacct\nworkdir:ok\n"), needs_slurm=False)
    assert (r.ok, r.slurm) == (True, "n/a")


def test_check_workdir():
    missing = _check(FakeSsh(script="h\nhas:sbatch\nhas:squeue\nhas:sacct\nworkdir:missing\n"))
    assert (missing.ok, missing.workdir) == (True, "missing")
    assert any("will be created on first submit" in h for h in missing.hints)
    readonly = _check(FakeSsh(script="h\nhas:sbatch\nhas:squeue\nhas:sacct\nworkdir:readonly\n"))
    assert (readonly.ok, readonly.workdir) == (False, "not writable")


CLUSTERS_YAML = """
clusters:
  alpha:
    ssh: alpha
    remote_folder: ~/w
    nodes:
      nodes:
      - name: dm
        chunks:
        - {name: dm, executor: ssh, hosts: [alpha-dm]}
  beta:
    ssh: beta
"""


@pytest.fixture
def clusters(tmp_path, monkeypatch):
    path = tmp_path / "clusters.yaml"
    path.write_text(CLUSTERS_YAML)
    monkeypatch.setenv("BUJANG_PLUGINS", "")
    monkeypatch.setenv("BUJANG_USER_CONFIG_DIR", str(tmp_path / "none"))
    return path


def _test_args(clusters, *names, as_json=False):
    return SimpleNamespace(clusters=list(names), plugin=[], config=[str(clusters)], timeout=3, json=as_json, file=None)


def test_targets_include_executor_hosts(clusters):
    targets = ssh_test.targets([], [], [str(clusters)])
    assert [(t.host, t.cluster, t.needs_slurm) for t in targets] == [
        ("alpha", "alpha", True),
        ("alpha-dm", "alpha", False),
        ("beta", "beta", True),
    ]
    assert [t.host for t in ssh_test.targets(["beta"], [], [str(clusters)])] == ["beta"]
    with pytest.raises(sc.SshConfigError):
        ssh_test.targets(["nope"], [], [str(clusters)])


def test_exit_code_and_table(clusters):
    out = io.StringIO()
    assert ssh_test.Test.execute(_test_args(clusters), out=out, run=FakeSsh()) == 0
    lines = out.getvalue().splitlines()
    assert lines[0].split() == ["host", "cluster", "ssh", "master", "slurm", "workdir", "latency"]

    def failing(args, timeout):
        if "beta" in args and args[-1] == "true":
            return subprocess.CompletedProcess(args, 255, "", "beta: Permission denied (keyboard-interactive).")
        return FakeSsh()(args, timeout)

    out = io.StringIO()
    assert ssh_test.Test.execute(_test_args(clusters), out=out, run=failing) == 1
    assert "beta: authentication needs a prompt" in out.getvalue()


def test_json_output(clusters):
    out = io.StringIO()
    assert ssh_test.Test.execute(_test_args(clusters, "alpha", as_json=True), out=out, run=FakeSsh()) == 0
    data = json.loads(out.getvalue())
    assert [d["host"] for d in data] == ["alpha", "alpha-dm"]
    assert data[0]["ok"] is True and data[0]["slurm"] == "ok" and data[0]["remote_hostname"] == "cn-login1"
