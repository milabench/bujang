"""bujang.plugin: one Plugin object per package (configuration, organizers, data formats, JSONL
processors, MCP instructions)."""

import json
import logging
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
import yaml
from conftest import make_bujang

from bujang import Bujang, BujangConfig, BujangPlugin, Plugin
from bujang.instrumentation import reader as D
from bujang.organizer import Organizer
from bujang.plugin import LOG, METRIC, OTHER, CsvProcessor, DataProcessor, JsonlProcessor, RecordProcessor
from bujang.server import organize, sources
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
    """JSONL files whose lines are {"kind": ..., "values": {...}}; kind "note" is a log, "env" neither"""

    name = "bench"

    def match(self, path):
        return super().match(path) and "kind" in (self.first(path) or {})

    def unwrap(self, record):
        if record.get("kind") == "bad":
            raise ValueError("cannot read a bad line")
        return record["kind"], dict(record.get("values") or {})

    def role(self, event, row):
        return {"note": LOG, "env": OTHER}.get(event, METRIC)


class KeyValue(RecordProcessor):
    """Lines of ``key=value`` pairs separated by spaces: ``step=1 loss=2.0``"""

    name = "kv"
    suffixes = (".kv",)

    def records(self, path):
        with open(path) as fp:
            for line in fp:
                pairs = (item.split("=", 1) for item in line.split() if "=" in item)
                yield {k: float(v) if k != "type" else v for k, v in pairs}


class Summary(DataProcessor):
    """Not records: a whole JSON document (``*.summary.json``) is one row of the event `summary`"""

    name = "summary"

    def match(self, path):
        return path.endswith(".summary.json")

    def read(self, path):
        with open(path) as fp:
            yield "summary", json.load(fp)

    def stem(self, name):
        return name.removesuffix(".summary.json")


class Picky(DataProcessor):
    name = "picky"

    def match(self, path):
        raise RuntimeError("match failed")


class Full(Plugin):
    """Configuration and hooks"""

    def __init__(self, config_dir):
        self.config_dir = config_dir

    def organizers(self):
        return [ByOwner, Months(), "not an organizer"]

    def data_processors(self):
        return [Picky(), Bench, KeyValue, CsvProcessor(), Summary, "not a processor"]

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
    schema = D.scan(str(path))
    assert schema["processor"] == "jsonl"
    roles = {e["event"]: e["role"] for e in schema["events"]}
    assert roles == {"config": OTHER, "line": OTHER, "data": METRIC, "log": LOG, "checkpoint": LOG, "": METRIC}

    files = [("output/mixed.jsonl", str(path))]
    assert [r["message"] for r in D.rows(files, roles="log")] == ["start", "saved"]
    assert len(D.rows(files, roles="metric,other")) == 4


def test_plugin_processors(plugins, tmp_path, caplog):
    bujang = make_bujang(tmp_path, plugins=None)
    assert [p.name for p in bujang.data_processors] == ["picky", "bench", "kv", "csv", "summary"]
    assert "is not a DataProcessor" in caplog.text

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
    # match() failing: the next processor, the JSONL one when none takes the file
    assert files["output/data.jsonl"]["processor"] == "jsonl"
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


def test_plugin_formats(plugins, tmp_path):
    bujang = make_bujang(tmp_path, plugins=None)

    output = Path(bujang.jobs_folder) / "train_b2" / "output"
    output.mkdir(parents=True)
    (output.parent / "meta").mkdir()
    (output / "data.jsonl").write_text(_lines({"type": "train", "data": {"step": 1, "loss": 3.0}}))
    (output / "metrics.kv").write_text("type=train step=2 loss=2.0\ntype=train step=3 loss=1.0\n")
    (output / "eval.csv").write_text("type,step,acc,note\ntest,3,0.9,\ntest,4,0.95,best\n")
    (output / "final.summary.json").write_text(json.dumps({"best": {"loss": 0.5}, "epochs": 3}))
    (output / "notes.txt").write_text("not data\n")

    files = {f["path"]: f for f in bujang.data_list("train_b2")["files"]}
    assert {p: f["processor"] for p, f in files.items()} == {
        "output/data.jsonl": "jsonl",
        "output/eval.csv": "csv",
        "output/final.summary.json": "summary",
        "output/metrics.kv": "kv",
    }
    acc = files["output/eval.csv"]["events"][0]
    assert acc["event"] == "test" and {f["name"]: f["type"] for f in acc["fields"]}["acc"] == "number"

    train = bujang.data_rows("train_b2", event="train", fields="step,loss")
    assert sorted((r["_name"], r["step"], r["loss"]) for r in train) == [
        ("data", 1, 3.0),
        ("metrics", 2.0, 2.0),
        ("metrics", 3.0, 1.0),
    ]
    # an empty CSV cell is no value
    test = bujang.data_rows("train_b2", event="test")
    assert [r.get("note") for r in test] == [None, "best"]
    assert test[0] == {"type": "test", "step": 3, "acc": 0.9, "_file": "output/eval.csv", "_name": "eval"}
    # a processor that is not made of records
    [summary] = bujang.data_rows("train_b2", event="summary", fields="best.loss")
    assert summary == {"best": {"loss": 0.5}, "type": "summary", "_file": "output/final.summary.json", "_name": "final"}


def test_jsonl_is_the_only_default_processor(tmp_path):
    (tmp_path / "a.jsonl").write_text(_lines({"x": 1}))
    (tmp_path / "b.csv").write_text("x\n1\n")
    (tmp_path / ".hidden.jsonl").write_text(_lines({"x": 1}))
    roots = [("output", str(tmp_path))]
    assert [rel for rel, _ in D.list_files(str(tmp_path), roots, 10)] == ["a.jsonl"]
    listed = D.list_files(str(tmp_path), roots, 10, [CsvProcessor()])
    assert [rel for rel, _ in listed] == ["a.jsonl", "b.csv"]
    assert D.scan(str(tmp_path / "b.csv"), CsvProcessor())["events"][0]["fields"][0]["max"] == 1
