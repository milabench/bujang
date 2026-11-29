"""Options for the hosts embedding bujang: config paths, Bitwarden settings, MCP server name."""

import importlib
import os

import pytest

from bujang import BujangConfig
from bujang.server.secrets import BitwardenSecretProvider, create_default_store


def test_from_env_extra_config_paths(monkeypatch):
    monkeypatch.setenv("BUJANG_CONFIG", os.pathsep.join(["/a.yaml", "/b"]))
    config = BujangConfig.from_env(extra_config_paths=["/host.yaml"])
    assert config.config_paths == ["/a.yaml", "/b", "/host.yaml"]

    monkeypatch.delenv("BUJANG_CONFIG")
    assert BujangConfig.from_env(extra_config_paths=["/host.yaml"]).config_paths == ["/host.yaml"]
    # config_paths= still replaces everything
    monkeypatch.setenv("BUJANG_CONFIG", "/a.yaml")
    assert BujangConfig.from_env(extra_config_paths=["/x"], config_paths=["/only"]).config_paths == ["/only"]


def test_bitwarden_settings_without_env(tmp_path, monkeypatch):
    monkeypatch.delenv("BW_SESSION", raising=False)
    monkeypatch.delenv("BUJANG_BW_SESSION", raising=False)
    monkeypatch.delenv("BUJANG_BW_COLLECTION", raising=False)

    provider = BitwardenSecretProvider(collection="col-1", session="sess-1")
    assert provider.name == "bitwarden/col-1"
    assert provider._session() == "sess-1"

    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/bw")
    store = create_default_store(tmp_path, collection="col-2", session="sess-2")
    bw = next(p for p in store.providers if isinstance(p, BitwardenSecretProvider))
    assert bw.name == "bitwarden/col-2" and bw._session() == "sess-2"


def test_bujang_config_bitwarden_fields(tmp_path, monkeypatch):
    from bujang import Bujang

    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/bw")
    bujang = Bujang(
        BujangConfig(
            local_cache=str(tmp_path),
            plugins=[],
            user_config_dir=None,
            bitwarden_collection="c",
            bitwarden_session="s",
        )
    )
    assert any(p.name == "bitwarden/c" for p in bujang.secret_store.providers)


def test_mcp_configure_before_the_server(monkeypatch):
    pytest.importorskip("mcp")
    import bujang.mcp_server as m

    m = importlib.reload(m)
    assert m._server is None, "the server is created on first use, not at import"
    m.configure(name="host-slurm", port=5099, host="0.0.0.0")
    assert (m.MCP_PORT, m.MCP_HOST) == (5099, "0.0.0.0")
    assert m.mcp.name == "host-slurm"
    assert m.get_server() is m.mcp
    with pytest.raises(RuntimeError):
        m.configure(name="too-late")
    importlib.reload(m)
