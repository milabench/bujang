"""The MCP tools saving scripts, pipelines and profiles (through the HTTP routes, in process)"""

from __future__ import annotations

import pytest
import yaml
from conftest import make_bujang

pytest.importorskip("mcp")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from bujang import mcp_server as m  # noqa: E402
from bujang.fastapi import create_router  # noqa: E402

REASON = "saving it for the sweeps of next week"


@pytest.fixture
def bujang(tmp_path, monkeypatch):
    b = make_bujang(tmp_path)
    api = FastAPI()
    api.include_router(create_router(b))
    monkeypatch.setattr(m, "_app", None)
    monkeypatch.setattr(m, "_client", TestClient(api))
    monkeypatch.setattr(m, "API", "/api/slurm")
    monkeypatch.setattr(m, "READONLY", False)
    monkeypatch.setattr(m, "ALLOWED_CLUSTERS", set())
    return b


def test_save_template(bujang):
    m.save_template("train.sh", "#!/bin/bash\necho hi\n", REASON)
    assert "train.sh" in m.list_templates()
    assert "echo hi" in m.get_template("train.sh")["content"]

    with pytest.raises(m.AgentToolError, match="already exists"):
        m.save_template("train.sh", "#!/bin/bash\necho other\n", REASON)
    m.save_template("train.sh", "#!/bin/bash\necho other\n", REASON, overwrite=True)
    assert "echo other" in m.get_template("train.sh")["content"]

    with pytest.raises(m.AgentToolError, match="reason"):
        m.save_template("x.sh", "#!/bin/bash\n", "")
    with pytest.raises(m.AgentToolError, match=r"\.sh"):
        m.save_template("x.txt", "#!/bin/bash\n", REASON)


def test_save_pipeline(bujang):
    definition = {"type": "sequential", "name": "main", "jobs": [{"type": "job", "name": "a", "script": "train.sh"}]}
    m.save_pipeline("my_sweep", definition, REASON, description="a sweep")
    assert "my_sweep" in m.list_pipelines()
    saved = m.get_pipeline("my_sweep")
    assert saved["definition"] == definition and saved["description"] == "a sweep"
    with pytest.raises(m.AgentToolError, match="already exists"):
        m.save_pipeline("my_sweep", definition, REASON)


def test_save_profile(bujang):
    m.save_profile("gpu-2h", ["--gres=gpu:1", "--time=2:00:00", "--dependency=afterok:1"], REASON)
    profile = next(p for p in m._profiles() if p["name"] == "gpu-2h")
    assert profile["sbatch_args"] == ["--gres=gpu:1", "--time=2:00:00"]
    with open(bujang.config.profiles_path) as fp:
        assert "gpu-2h" in yaml.safe_load(fp)
    with pytest.raises(m.AgentToolError, match="already exists"):
        m.save_profile("gpu-2h", ["--time=1:00:00"], REASON)


def test_readonly_refuses(bujang, monkeypatch):
    monkeypatch.setattr(m, "READONLY", True)
    with pytest.raises(m.AgentToolError, match="read-only"):
        m.save_profile("p", ["--time=1"], REASON)
