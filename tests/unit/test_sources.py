"""Cluster configuration: plugin discovery, user YAML files and the merge order."""

from importlib.metadata import EntryPoint

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from bujang import Bujang, BujangConfig, BujangPlugin
from bujang.fastapi import create_router
from bujang.server import sources


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data))
    return path


@pytest.fixture
def plugin_dirs(tmp_path, monkeypatch):
    """Two fake plugins registered as entry points: `aaa` (dir) and `zzz` (BujangPlugin)"""
    aaa = tmp_path / "plugin_aaa"
    _write(aaa / "clusters.yaml", {"shared": {"ssh": "from-aaa", "remote_folder": "/a"}, "only_a": {"ssh": "a"}})
    _write(aaa / "profiles.yaml", {"prof": ["--time=1"], "prof_a": ["--mem=1G"]})
    (aaa / "scripts" / "shared").mkdir(parents=True)
    (aaa / "scripts" / "shared" / "a.sh").write_text("echo a")

    zzz = tmp_path / "plugin_zzz"
    _write(zzz / "clusters.yaml", {"shared": {"ssh": "from-zzz", "nodes": "nodes/shared.yaml"}})
    _write(
        zzz / "nodes" / "shared.yaml", {"nodes": [{"name": "n", "chunks": [{"name": "chunk", "slurm": ["--gpus=1"]}]}]}
    )
    _write(zzz / "profiles.yaml", {"prof": ["--time=2"]})

    module = type("mod", (), {})()
    module.aaa = str(aaa)
    module.zzz = lambda: BujangPlugin(name="zzz", config_dir=str(zzz))

    eps = [
        EntryPoint(name="zzz", value="fake:zzz", group=sources.ENTRY_POINT_GROUP),
        EntryPoint(name="aaa", value="fake:aaa", group=sources.ENTRY_POINT_GROUP),
    ]
    monkeypatch.setattr(sources, "entry_points", lambda group: [e for e in eps if e.group == group])
    monkeypatch.setattr(EntryPoint, "load", lambda self: getattr(module, self.name))
    return aaa, zzz


def _bujang(tmp_path, **kwargs):
    values = dict(local_cache=str(tmp_path / "cache"), user_config_dir=None, book_keeping_interval=0)
    values.update(kwargs)
    return Bujang(BujangConfig(**values))


def test_discovery_sorted_and_filtered(plugin_dirs):
    assert [p.name for p in sources.discover_plugins()] == ["aaa", "zzz"]
    assert [p.name for p in sources.discover_plugins(["zzz"])] == ["zzz"]
    assert sources.discover_plugins([]) == []


def test_plugins_merge_by_name(plugin_dirs, tmp_path):
    b = _bujang(tmp_path)
    assert sorted(b.clusters) == ["only_a", "shared"]
    # zzz after aaa: its fields win, the others are kept
    assert b.clusters["shared"].ssh == "from-zzz"
    assert b.clusters["shared"].remote_folder == "/a"
    # profiles merged per key
    profiles = {p["name"]: p for p in b.all_profiles()}
    assert profiles["prof"]["sbatch_args"] == ["--time=2"]
    assert profiles["prof_a"]["sbatch_args"] == ["--mem=1G"]
    assert profiles["chunk"]["cluster"] == "shared"
    # plugin scripts are found
    assert b.templates.list_templates()[0] == "a.sh"  # then the built-in examples (common/)


def test_plugin_filter(plugin_dirs, tmp_path):
    assert _bujang(tmp_path, plugins=["aaa"]).clusters["shared"].ssh == "from-aaa"
    assert _bujang(tmp_path, plugins=[]).clusters == {}


def test_env_plugins(plugin_dirs, tmp_path, monkeypatch):
    monkeypatch.setenv("BUJANG_PLUGINS", "aaa")
    monkeypatch.setenv("BUJANG_LOCAL_CACHE", str(tmp_path / "cache"))
    config = BujangConfig.from_env(user_config_dir=None)
    assert config.plugins == ["aaa"]
    assert Bujang(config).clusters["shared"].ssh == "from-aaa"
    monkeypatch.setenv("BUJANG_PLUGINS", "")
    assert BujangConfig.from_env().plugins == []


def test_user_file_overrides_plugins(plugin_dirs, tmp_path):
    user = _write(
        tmp_path / "user.yaml",
        {
            "clusters": {"shared": {"remote_folder": "~/mine"}, "mine": {"ssh": "mine"}},
            "profiles": {"prof": ["--time=3"]},
            "default_cluster": "mine",
        },
    )
    b = _bujang(tmp_path, config_paths=[str(user)])
    assert b.clusters["shared"].ssh == "from-zzz"
    assert b.clusters["shared"].remote_folder == "~/mine"
    assert b.default_cluster_name == "mine"
    assert {p["name"]: p for p in b.all_profiles()}["prof"]["sbatch_args"] == ["--time=3"]

    info = b.config_sources.describe()
    assert info["clusters"]["shared"]["source"]["name"] == "user.yaml"
    assert [s["name"] for s in info["clusters"]["shared"]["sources"]] == ["aaa", "zzz", "user.yaml"]
    assert info["clusters"]["only_a"]["source"]["kind"] == "plugin"
    assert info["profiles"]["prof"]["source"]["name"] == "user.yaml"


def test_user_config_dir_and_env(plugin_dirs, tmp_path, monkeypatch):
    folder = tmp_path / "home_config"
    _write(folder / "a.yaml", {"clusters": {"shared": {"ssh": "from-home"}}})
    second = _write(tmp_path / "second.yaml", {"clusters": {"shared": {"ssh": "from-env"}}})

    assert _bujang(tmp_path, user_config_dir=str(folder)).clusters["shared"].ssh == "from-home"

    # BUJANG_CONFIG comes after the user config dir
    monkeypatch.setenv("BUJANG_CONFIG", str(second))
    config = BujangConfig.from_env(local_cache=str(tmp_path / "cache"), user_config_dir=str(folder))
    assert Bujang(config).clusters["shared"].ssh == "from-env"


def test_config_dir_layout(tmp_path):
    folder = tmp_path / "conf"
    _write(folder / "clusters.yaml", {"c1": {"ssh": "c1"}})
    _write(folder / "extra.yaml", {"clusters": {"c2": {"ssh": "c2"}}})
    b = _bujang(tmp_path, plugins=[], config_paths=[str(folder)])
    assert sorted(b.clusters) == ["c1", "c2"]


def test_explicit_config_wins(plugin_dirs, tmp_path):
    user = _write(tmp_path / "user.yaml", {"clusters": {"shared": {"ssh": "from-user"}}})
    b = _bujang(tmp_path, config_paths=[str(user)], clusters={"shared": {"ssh": "explicit"}})
    assert b.clusters["shared"].ssh == "explicit"
    assert b.config_sources.describe()["clusters"]["shared"]["source"]["kind"] == "explicit"


def test_settings_do_not_override_explicit(tmp_path):
    user = _write(tmp_path / "user.yaml", {"workdir": "~/from-user", "default_cluster": "x"})
    b = _bujang(tmp_path, plugins=[], config_paths=[str(user)], default_cluster="y")
    assert b.config.workdir == "~/from-user"
    assert b.config.default_cluster == "y"


def test_default_remote_folder_is_workdir(tmp_path):
    b = _bujang(tmp_path, plugins=[], clusters={"c": {"ssh": "c"}})
    assert b.clusters["c"].remote_folder == "~/scratch/bujang"


def test_sources_route(plugin_dirs, tmp_path):
    b = _bujang(tmp_path)
    app = FastAPI()
    app.include_router(create_router(b))
    client = TestClient(app)
    data = client.get("/api/slurm/config/sources").json()
    assert [p["name"] for p in data["plugins"]] == ["aaa", "zzz"]
    assert data["clusters"]["shared"]["source"]["name"] == "zzz"
    assert sorted(c["name"] for c in client.get("/api/slurm/clusters").json()) == ["only_a", "shared"]


def test_show_examples_off_hides_the_examples_from_the_lists(tmp_path):
    folder = tmp_path / "mine"
    (folder / "pipeline").mkdir(parents=True)
    (folder / "train.sh").write_text("#!/bin/bash\n")
    (folder / "gpu_example.sh").write_text("#!/bin/bash\n")
    (folder / "pipeline" / "split_example.json").write_text("{}")
    (folder / "pipeline" / "sweep.json").write_text("{}")
    (tmp_path / "user.yaml").write_text(f"global_scripts: {folder}\n")
    b = _bujang(tmp_path, plugins=[], config_paths=[str(tmp_path / "user.yaml")])

    assert {"train.sh", "gpu_example.sh", "hello_world.sh"} <= set(b.templates.list_templates())
    assert {"sweep", "split_example", "two_step_pipeline"} <= set(b.templates.list_pipelines())

    b.config.show_examples = False
    assert b.templates.list_templates() == ["train.sh"]
    assert b.templates.list_pipelines() == ["sweep"]
    # still found by name: the jobs and pipelines using them keep working
    assert b.templates.find_template("hello_world.sh") and b.templates.find_template("gpu_example.sh")
    assert b.templates.find_pipeline("two_step_pipeline")

    # a saved copy is the user's own: listed whatever its name
    with open(b.templates.template_save_path("gpu_example.sh"), "w") as fp:
        fp.write("#!/bin/bash\n")
    assert "gpu_example.sh" in b.templates.list_templates()
