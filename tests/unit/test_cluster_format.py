"""The cluster format: profiles (and groups) and scripts in the cluster, global_scripts; `bujang cluster`."""

import pytest
import yaml

from bujang import Bujang, BujangConfig
from bujang.cli import main
from bujang.cli.service import common as service_cli


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data) if not isinstance(data, str) else data)
    return path


def _bujang(tmp_path, config_paths):
    return Bujang(
        BujangConfig(
            local_cache=str(tmp_path / "cache"),
            user_config_dir=None,
            plugins=[],
            book_keeping_interval=0,
            config_paths=[str(p) for p in config_paths],
        )
    )


@pytest.fixture
def two_files(tmp_path):
    base = tmp_path / "base"
    _write(
        base / "profiles" / "box.yaml",
        {
            "short": ["--time=0:10:00"],
            "login": {"executor": "ssh", "hosts": ["box-login"]},
            "h100": {"description": "4x H100", "profiles": {"1-gpu": ["--gpus=1"], "full-node": ["--gpus=4"]}},
        },
    )
    _write(base / "scripts" / "box" / "run.sh", "echo base")
    _write(base / "scripts" / "box" / "pipeline" / "p.json", "{}")
    _write(base / "shared" / "everywhere.sh", "echo shared")
    first = _write(
        base / "clusters.yaml",
        {
            "clusters": {"box": {"ssh": "box", "profiles": "profiles/box.yaml", "scripts": "scripts/box"}},
            "global_scripts": "shared",
        },
    )
    over = tmp_path / "over"
    _write(over / "mine" / "run.sh", "echo mine")
    second = _write(
        over / "box.yaml",
        {"clusters": {"box": {"profiles": {"short": ["--time=0:05:00"]}, "scripts": "mine"}}},
    )
    return first, second


def test_profiles_groups_and_merge(tmp_path, two_files):
    b = _bujang(tmp_path, two_files)
    profiles = {(p.get("node"), p["name"]): p for p in b.all_profiles() if p["cluster"] == "box"}
    # merged per name: the later file wins `short`, keeps the others
    assert profiles[(None, "short")]["sbatch_args"] == ["--time=0:05:00"]
    assert profiles[(None, "login")]["executor"] == "ssh"
    assert profiles[(None, "login")]["hosts"] == ["box-login"]
    assert profiles[("h100", "1-gpu")]["description"] == "4x H100"
    assert profiles[("h100", "full-node")]["sbatch_args"] == ["--gpus=4"]


def test_cluster_scripts_and_global_scripts(tmp_path, two_files):
    b = _bujang(tmp_path, two_files)
    # the later file's folder first, the earlier one still searched
    assert b.templates.read_template("run.sh") == "echo mine"
    assert b.templates.find_pipeline("p").endswith("scripts/box/pipeline/p.json")
    assert b.templates.read_template("everywhere.sh") == "echo shared"
    # a script found in a cluster folder is saved for that cluster, whatever the folder name
    assert b.templates.template_save_path("run.sh") == str(tmp_path / "cache" / "scripts" / "box" / "run.sh")


@pytest.fixture
def user_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("BUJANG_USER_CONFIG_DIR", str(tmp_path / "user"))
    monkeypatch.setenv("BUJANG_PLUGINS", "")
    monkeypatch.setenv("BUJANG_LOCAL_CACHE", str(tmp_path / "cache"))
    return tmp_path / "user"


def test_cluster_add_list_remove(user_dir, tmp_path, capsys):
    assert (
        main(["cluster", "add", "box", "--fake-slurm", "--no-test", "--profile", "cpu=--time=1:00:00 --ntasks=1"]) == 0
    )
    data = yaml.safe_load((user_dir / "cluster-box.yaml").read_text())
    assert data["clusters"]["box"] == {
        "ssh": "box",
        "remote_folder": "~/bujang/jobs",
        "login_host": "local",
        "profiles": {"cpu": ["--time=1:00:00", "--ntasks=1"]},
    }
    # refuses to overwrite without --force
    assert main(["cluster", "add", "box", "--no-test"]) == 1
    capsys.readouterr()

    assert main(["cluster", "list"]) == 0
    assert "box" in capsys.readouterr().out

    b = _bujang(tmp_path, [user_dir / "cluster-box.yaml"])
    assert b.clusters["box"].login_host == "local"
    assert [p["name"] for p in b.all_profiles() if p["cluster"] == "box"][0] == "cpu"

    assert main(["cluster", "remove", "box"]) == 0
    assert not (user_dir / "cluster-box.yaml").exists()


def test_add_to_path_goes_first(tmp_path):
    rc = tmp_path / ".bashrc"
    rc.write_text("case $- in *i*) ;; *) return;; esac\nalias ll='ls -l'\n")
    service_cli.add_to_path(rc, "/shims")
    service_cli.add_to_path(rc, "/shims")
    text = rc.read_text()
    assert text.startswith(service_cli.RC_BEGIN) and text.count(service_cli.RC_BEGIN) == 1
    assert service_cli.remove_block(text) == "case $- in *i*) ;; *) return;; esac\nalias ll='ls -l'\n"
