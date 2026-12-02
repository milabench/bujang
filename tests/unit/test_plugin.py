"""bujang.plugin: one Plugin object per package (configuration, organizers, JSONL processors, MCP
instructions)."""

import json
import logging
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
import yaml
from conftest import make_bujang

from bujang import Bujang, BujangConfig, BujangPlugin, Plugin
from bujang.organizer import Organizer
from bujang.plugin import LOG, METRIC, OTHER, JsonlProcessor
from bujang.server import jsonldata, organize, sources
from bujang.server.organize import load_organizers


class ByOwner(Organizer):
    name = "owners"

    def __init__(self, default="nobody"):
        self.default = default

    def paths(self, job):
        return [f"{self.default}/{job.id}"]


class Months(Organizer):
    name = "months"

    def paths(self, job):
        return []


class Bench(JsonlProcessor):
    """Files whose lines are {"kind": ..., "values": {...}}; kind "note" is a log, "env" neither"""

    name = "bench"

    def match(self, path, first):
        return first is not None and "kind" in first

    def unwrap(self, record):
        if record.get("kind") == "bad":
            raise ValueError("cannot read a bad line")
        return record["kind"], dict(record.get("values") or {})

    def role(self, event, row):
        return {"note": LOG, "env": OTHER}.get(event, METRIC)


class Picky(JsonlProcessor):
    name = "picky"

    def match(self, path, first):
        raise RuntimeError("match failed")


class Full(Plugin):
    """Configuration and hooks"""

    def __init__(self, config_dir):
        self.config_dir = config_dir

    def organizers(self):
        return [ByOwner, Months(), "not an organizer"]

    def jsonl_processors(self):
        return [Picky(), Bench, "not a processor"]

    def mcp_instructions(self):
        return "  Never cancel the jobs of the nightly experiment.  "


class HooksOnly(Plugin):
    """No configuration, a class entry point; its hooks fail"""

    name = "hooks"

    def organizers(self):
        raise RuntimeError("broken")

    def mcp_instructions(self):
        raise RuntimeError("broken too")


@pytest.fixture
def plugins(tmp_path, monkeypatch):
    """Entry points: `full` (function returning a Plugin), `hooks` (Plugin class), `old` (BujangPlugin)"""
    folder = tmp_path / "plugin_full"
    folder.mkdir()
    (folder / "clusters.yaml").write_text(yaml.safe_dump({"alpha": {"ssh": "alpha"}}))

    module = type("mod", (), {})()
    module.full = lambda: Full(folder)
    module.hooks = HooksOnly
    module.old = lambda: BujangPlugin(name="old", config_dir=str(folder))

    eps = [EntryPoint(name=n, value=f"fake:{n}", group=sources.ENTRY_POINT_GROUP) for n in ("old", "hooks", "full")]
    monkeypatch.setattr(sources, "entry_points", lambda group: [e for e in eps if e.group == group])
    monkeypatch.setattr(organize, "entry_points", lambda group: [])
    monkeypatch.setattr(EntryPoint, "load", lambda self: getattr(module, self.name))
    return folder


def test_discovery(plugins):
    found = sources.discover_plugins()
    assert [p.name for p in found] == ["full", "hooks", "old"]
    full, hooks, old = found
    # the entry point name when the plugin has none, paths as strings
    assert isinstance(full, Full) and full.config_dir == str(plugins)
    assert isinstance(hooks, HooksOnly) and hooks.config_dir is None
    assert isinstance(old, Plugin) and list(old.organizers()) == []


def test_hooks_only_plugin_has_no_sources(plugins):
    found_sources, _ = sources.collect_sources(None, [], None)
    assert sorted(s.name for s in found_sources if s.kind == "plugin") == ["full", "old"]


def test_plugin_organizers(plugins, caplog):
    found = sources.discover_plugins()
    # by default: the built-in ones, then the plugins'
    names = [o.name for o in load_organizers(None, plugins=found)]
    assert names[-2:] == ["owners", "months"]
    assert "is not an Organizer" in caplog.text
    assert "hooks: organizers() failed: broken" in caplog.text

    # by name, with options for a class
    organizers = load_organizers([{"use": "owners", "default": "team"}, "months"], plugins=found)
    assert [o.name for o in organizers] == ["owners", "months"]
    assert organizers[0].default == "team"
    # without the plugins, the names are unknown
    assert load_organizers(["owners"]) == []


def test_mcp_instructions(plugins, tmp_path):
    from bujang import mcp_server

    config = BujangConfig(local_cache=str(tmp_path / "cache"), user_config_dir=None, book_keeping_interval=0)
    bujang = Bujang(config)
    assert [o.name for o in bujang.organizers][-2:] == ["owners", "months"]
    try:
        mcp_server.set_plugins(bujang.config_sources.plugins)
        default = mcp_server.default_instructions()
        assert default == mcp_server.DEFAULT_INSTRUCTIONS + "\n\nNever cancel the jobs of the nightly experiment."
        assert mcp_server.set_instructions(None) == default
        # the setting replaces them all
        assert mcp_server.set_instructions("Only alpha.") == "Only alpha."
    finally:
        mcp_server.set_plugins([])
        mcp_server.set_instructions(None)


def _lines(*records):
    return "".join(json.dumps(r) + "\n" for r in records)


def test_generic_roles(tmp_path):
    path = tmp_path / "mixed.jsonl"
    path.write_text(
        _lines(
            {"event": "config", "data": {"name": "net"}},
            {"event": "line", "data": "hello"},
            {"event": "data", "data": {"rate": 1.5}},
            {"time": 1, "type": "log", "level": "info", "logger": "x", "message": "start", "data": {}},
            # a logging record whose type was changed (extra={"type": ...}) is still a log
            {"time": 2, "type": "checkpoint", "level": "info", "logger": "x", "message": "saved", "data": {}},
            {"step": 1, "loss": 2.0},
        )
    )
    schema = jsonldata.scan(str(path))
    assert schema["processor"] == "generic"
    roles = {e["event"]: e["role"] for e in schema["events"]}
    assert roles == {"config": OTHER, "line": OTHER, "data": METRIC, "log": LOG, "checkpoint": LOG, "": METRIC}

    files = [("output/mixed.jsonl", str(path))]
    assert [r["message"] for r in jsonldata.rows(files, roles="log")] == ["start", "saved"]
    assert len(jsonldata.rows(files, roles="metric,other")) == 4


def test_plugin_processors(plugins, tmp_path, caplog):
    bujang = make_bujang(tmp_path, plugins=None)
    assert [p.name for p in bujang.jsonl_processors] == ["picky", "bench"]
    assert "is not a JsonlProcessor" in caplog.text

    output = Path(bujang.jobs_folder) / "train_a1" / "output"
    output.mkdir(parents=True)
    (output.parent / "meta").mkdir()
    (output / "bench.jsonl").write_text(
        _lines(
            {"kind": "env", "values": {"gpu": "a100"}},
            {"kind": "train", "values": {"loss": 1.0}},
            {"kind": "note", "values": {"message": "warming up"}},
        )
    )
    (output / "data.jsonl").write_text(_lines({"type": "train", "data": {"loss": 2.0}}))
    (output / "broken.jsonl").write_text(_lines({"kind": "bad"}))

    files = {f["path"]: f for f in bujang.data_list("train_a1")["files"]}
    bench = files["output/bench.jsonl"]
    assert bench["processor"] == "bench"
    assert {e["event"]: e["role"] for e in bench["events"]} == {"env": OTHER, "train": METRIC, "note": LOG}
    # match() failing: the next processor, the generic one when none takes the file
    assert files["output/data.jsonl"]["processor"] == "generic"
    assert "picky: match(" in caplog.text
    # unwrap() failing: an error on that file only
    assert "cannot read a bad line" in files["output/broken.jsonl"]["error"]

    with caplog.at_level(logging.WARNING):
        logs = bujang.data_rows("train_a1", role="log")
    # the rows have their event as `type`, whatever the processor
    assert logs == [{"message": "warming up", "type": "note", "_file": "output/bench.jsonl", "_name": "bench"}]
    assert "bench failed on" in caplog.text
    train = bujang.data_rows("train_a1", event="train", fields="loss")
    assert sorted(r["loss"] for r in train) == [1.0, 2.0]
