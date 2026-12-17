"""The bujang-mila plugin (plugins/bujang-mila, installed in the dev environment)."""

import re
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from bujang import Bujang, BujangConfig
from bujang.fastapi import create_router

bujang_mila = pytest.importorskip("bujang_mila")


def _client(tmp_path, **kwargs):
    config = BujangConfig(local_cache=str(tmp_path), user_config_dir=None, book_keeping_interval=0, **kwargs)
    app = FastAPI()
    app.include_router(create_router(Bujang(config)))
    return TestClient(app)


def test_clusters_come_from_mila(tmp_path):
    client = _client(tmp_path)
    names = [c["name"] for c in client.get("/api/slurm/clusters").json()]
    assert "mila" in names

    sources = client.get("/api/slurm/config/sources").json()
    assert "mila" in [p["name"] for p in sources["plugins"]]
    # defined by the mila plugin (another installed plugin may add to it after)
    first = sources["clusters"]["mila"]["sources"][0]
    assert first["kind"] == "plugin" and first["name"] == "mila"

    profiles = client.get("/api/slurm/profiles").json()
    assert any(p["cluster"] == "mila" for p in profiles)


def test_mnist_layout(tmp_path):
    """The layout of the MNIST example: the built-in one and the images; the other jobs keep theirs"""
    client = _client(tmp_path)
    for jr, template in (("mnist_0123abcd", "mnist_example.sh"), ("train_0123abcd", "train.sh")):
        job = tmp_path / "jobs" / jr
        (job / "meta").mkdir(parents=True)
        (job / "meta" / "template.txt").write_text(template)
        (job / "output").mkdir()
        (job / "output" / "data.jsonl").write_text('{"type": "train", "data": {"step": 1, "loss": 2.0}}\n')

    def layout(jr):
        found = client.get(f"/api/slurm/jobs/{jr}/overview/layout").json()
        panels = found["layout"]["panels"]
        return found["source"], [p.get("title") or [c[0]["title"] for c in p["columns"]] for p in panels]

    assert layout("mnist_0123abcd") == (
        {"kind": "plugin", "name": "mila/mnist_example.yaml"},
        ["Loss", "Validation samples", ["Logs", "Files"]],
    )
    assert layout("train_0123abcd") == (
        {"kind": "default", "name": None},
        ["Run Health", "Convergence & Metrics", "Loss", "Logs & Artifacts", ["Logs", "Files"]],
    )


def test_disabled_with_empty_plugin_list(tmp_path):
    assert _client(tmp_path, plugins=[]).get("/api/slurm/clusters").json() == []


def _ssh_hosts():
    hosts = set()
    for line in bujang_mila.SSH_CONFIG.read_text().splitlines():
        if m := re.match(r"\s*Host\s+(.+)", line):
            hosts.update(m.group(1).split())
    return hosts


def test_ssh_config_has_every_alias():
    config = Path(bujang_mila.CONFIG_DIR)
    assert bujang_mila.SSH_CONFIG.is_file()
    hosts = _ssh_hosts()

    clusters = yaml.safe_load((config / "clusters.yaml").read_text())
    wanted = {spec.get("ssh", name) for name, spec in clusters.items()}

    from bujang.server.slurm import cluster_profiles, clusters_from_dict

    for name, ctx in clusters_from_dict(clusters, str(config)).items():
        for profile in cluster_profiles(name, ctx):
            if profile["executor"] == "ssh":
                wanted.update(profile["hosts"])
    assert len(wanted) > len(clusters)

    assert wanted - hosts == set()


def test_ssh_config_is_installable(tmp_path):
    from bujang import sshconfig as sc
    from bujang.server.sources import discover_plugins

    (plugin,) = discover_plugins(["mila"])
    assert plugin.ssh_config == str(bujang_mila.SSH_CONFIG)
    text = bujang_mila.SSH_CONFIG.read_text()
    assert sc.placeholders(text) == ["MILA_USER", "ALLIANCE_USER"]
    plan = sc.plan_install("", "mila", plugin.version, text, {"MILA_USER": "me", "ALLIANCE_USER": "me2"})
    assert sc.placeholders(plan.new) == []
    assert "    User me\n" in plan.new and "    User me2\n" in plan.new
    assert set(plan.aliases) >= {"mila", "rorqual", "tri-dm1", "lynx"}
