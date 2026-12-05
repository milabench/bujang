"""Event writer backends, the incremental JSONL reader, the validators of the job files."""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import types

import pytest

from bujang.instrumentation import logs, writer
from bujang.instrumentation.reader.jsonl import JSONL
from bujang.instrumentation.reader.tail import HEAD, FolderTail, JsonlTail
from bujang.instrumentation.validation import Issue, Validation, Validator, validate
from bujang.instrumentation.validation.__main__ import main
from bujang.instrumentation.validation.checks import GpuIdle, LogErrors, NonFinite, Stalled
from bujang.plugin import Plugin
from bujang.plugin import validators as plugin_validators


def read_jsonl(path):
    """The records of a JSON lines file (the reader of the job pages)"""
    return list(JSONL.records(path))


def _until(condition):
    end = time.time() + 5
    while not condition() and time.time() < end:
        time.sleep(0.02)
    return condition()


def _append(path, *records, newline=True):
    with open(path, "a") as fp:
        for i, record in enumerate(records):
            text = json.dumps(record)
            fp.write(text + ("\n" if newline or i < len(records) - 1 else ""))


# -- writers


@pytest.fixture
def fake_wandb(monkeypatch):
    logged, configs, finished = [], [], []

    class Run:
        config = types.SimpleNamespace(update=lambda values, allow_val_change=False: configs.append(values))

        def log(self, values):
            logged.append(values)

        def finish(self):
            finished.append(True)

    module = types.SimpleNamespace(run=None, init=lambda **kw: Run())
    monkeypatch.setitem(sys.modules, "wandb", module)
    return logged, configs, finished


def test_event_writer_default_is_jsonl(tmp_path, monkeypatch):
    monkeypatch.setenv("BUJANG_OUTPUT_DIR", str(tmp_path))
    monkeypatch.delenv("BUJANG_EVENT_BACKEND", raising=False)
    with writer.event_writer(static={"rank": 0}, project="ignored") as log:
        assert isinstance(log, writer.JsonlWriter)
        log.event("train", loss=0.5)
    assert read_jsonl(tmp_path / "data.jsonl")[0]["data"] == {"rank": 0, "loss": 0.5}


def test_wandb_and_multi(tmp_path, fake_wandb):
    logged, configs, finished = fake_wandb
    log = writer.event_writer("jsonl,wandb", path=tmp_path / "e.jsonl", static={"rank": 1}, project="p")
    assert isinstance(log, writer.MultiWriter)
    log.event("train", {"loss": float("nan"), "gpu": {"0": {"power": 3}}}, step=2)
    log.close()
    assert logged == [{"train/loss": "nan", "train/gpu.0.power": 3, "train/step": 2}]
    assert configs == [{"rank": 1}] and finished == [True]
    assert read_jsonl(tmp_path / "e.jsonl")[0]["data"]["rank"] == 1


def test_setup_events_backend_from_env(tmp_path, monkeypatch, fake_wandb):
    monkeypatch.setattr(logs, "_writer", None)
    monkeypatch.setenv("BUJANG_EVENT_BACKEND", "wandb")
    logs.event("test", accuracy=0.9)
    assert fake_wandb[0] == [{"test/accuracy": 0.9}]
    monkeypatch.setattr(logs, "_writer", None)


def test_registered_and_unknown_backends(monkeypatch):
    lines = []

    class Mem(writer.EventWriter):
        def write(self, line):
            lines.append(line)

    monkeypatch.setitem(writer.BACKENDS, "mem", Mem)
    writer.event_writer("mem", path="unused", static={"a": 1}).event("x", b=2)
    assert lines[0]["data"] == {"a": 1, "b": 2}
    assert "mem" in writer.backends()
    with pytest.raises(ValueError, match="unknown event backend"):
        writer.event_writer("nope")


def test_one_writer_for_events_logs_and_instruments(tmp_path, monkeypatch):
    from bujang.instrumentation import instrument

    monkeypatch.setenv("BUJANG_OUTPUT_DIR", str(tmp_path))
    monkeypatch.delenv("BUJANG_EVENT_BACKEND", raising=False)
    for name in ("WORLD_SIZE", "RANK", "LOCAL_RANK", "SLURM_NTASKS", "SLURM_PROCID", "SLURM_LOCALID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(instrument.INSTRUMENTS, "gpu", lambda: lambda: [{"device": 0, "load": 0.5}])
    logger = logging.getLogger("bujang.test_writer")

    log = writer.event_writer(static={"rank": 0}, attach_logging=logger, instruments=["gpu"], interval=0.01)
    try:
        log.event("train", loss=0.5)
        logger.info("saved %s", "model.pt", extra={"path": "model.pt"})
        try:
            raise ValueError("bad")
        except ValueError:
            logger.exception("failed")
        gpu = tmp_path / "gpu.jsonl"
        assert _until(lambda: gpu.exists() and read_jsonl(gpu))
    finally:
        log.close()
    assert instrument._sampler is None and logger.handlers == []
    logger.info("after close: not written")

    assert [line["type"] for line in read_jsonl(tmp_path / "data.jsonl")] == ["train"]
    saved, failed = read_jsonl(tmp_path / "log.jsonl")
    assert (saved["level"], saved["message"], saved["data"]) == (
        "info",
        "saved model.pt",
        {"rank": 0, "path": "model.pt"},
    )
    assert "ValueError: bad" in failed["exception"]
    assert read_jsonl(tmp_path / "gpu.jsonl")[0]["data"]["rank"] == 0


def test_files_and_null(tmp_path):
    logger = logging.getLogger("bujang.test_files")
    with writer.event_writer(path=tmp_path / "all.jsonl", files={}, attach_logging=logger) as log:
        log.event("gpu", load=1)
        logger.warning("one file")
    assert [line["type"] for line in read_jsonl(tmp_path / "all.jsonl")] == ["gpu", "log"]
    with writer.event_writer(
        path=tmp_path / "main.jsonl", files={"gpu": str(tmp_path / "metrics" / "gpu.jsonl")}
    ) as log:
        log.event("gpu", load=1)
    assert read_jsonl(tmp_path / "metrics" / "gpu.jsonl")[0]["data"] == {"load": 1}
    # a name: next to `path`
    with writer.event_writer(path=tmp_path / "main.jsonl", files={"gpu": "node"}) as log:
        log.event("gpu", load=1)
    assert read_jsonl(tmp_path / "node.jsonl")[0]["data"] == {"load": 1}
    # os.devnull: nothing anywhere
    with writer.event_writer(path=os.devnull) as log:
        log.event("gpu", load=1)
    with writer.event_writer("null", attach_logging=logger) as log:
        log.event("train", loss=1)
        logger.warning("dropped")
    # main.jsonl: nothing written to it, not created
    assert sorted(p.name for p in tmp_path.iterdir()) == ["all.jsonl", "metrics", "node.jsonl"]


def test_files_are_in_the_output_folder_with_the_rank(tmp_path, monkeypatch):
    for name in ("WORLD_SIZE", "RANK", "SLURM_NTASKS", "SLURM_PROCID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BUJANG_OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "output"
    with writer.event_writer() as log:
        # relative to the output folder, not to the current one; .jsonl added when missing
        assert log.file_of("gpu") == str(out / "gpu.jsonl")
        assert log.file_of("gpu.jsonl") == str(out / "gpu.jsonl")
        assert log.file_of("metrics/gpu.ndjson") == str(out / "metrics" / "gpu.ndjson")
        assert log.file_of("node.v2") == str(out / "node.v2.jsonl")
        assert log.file_of(str(tmp_path / "abs.jsonl")) == str(tmp_path / "abs.jsonl")
    monkeypatch.setenv("WORLD_SIZE", "4")
    monkeypatch.setenv("RANK", "3")
    with writer.event_writer(files={"gpu": "metrics/gpu.jsonl"}) as log:
        assert log.path == str(out / "data.3.jsonl")
        assert log.file_of("gpu") == str(out / "gpu.3.jsonl")
        assert log.file_of(str(tmp_path / "abs.jsonl")) == str(tmp_path / "abs.3.jsonl")
        log.event("gpu", load=1)
    assert read_jsonl(out / "metrics" / "gpu.3.jsonl")[0]["data"] == {"load": 1}
    # an explicit `path`: the files next to it, with the rank too
    with writer.event_writer(path=tmp_path / "mine" / "main.jsonl") as log:
        assert log.file_of("log") == str(tmp_path / "mine" / "log.3.jsonl")
    assert not (tmp_path / "gpu.jsonl").exists() and not (tmp_path / "metrics").exists()


def test_wandb_skips_the_log_records(fake_wandb):
    logger = logging.getLogger("bujang.test_wandb_logs")
    with writer.event_writer("wandb", attach_logging=logger) as log:
        logger.warning("not for wandb")
        log.event("train", loss=1)
    assert fake_wandb[0] == [{"train/loss": 1}]


# -- tail


def test_tail_reads_only_what_is_new(tmp_path):
    path = tmp_path / "data.jsonl"
    _append(path, {"i": 0}, {"i": 1})
    tail = JsonlTail(path)
    assert tail.read() == [{"i": 0}, {"i": 1}]
    assert not tail.changed() and tail.read() == []
    # a half written line waits for its end
    _append(path, {"i": 2}, {"i": 3}, newline=False)
    assert tail.read() == [{"i": 2}]
    with open(path, "a") as fp:
        fp.write("\nnot json\n")
    assert tail.read() == [{"i": 3}]
    assert tail.lines == 5 and not tail.restarted


def test_tail_survives_a_sync_and_restarts_a_rewritten_file(tmp_path):
    path = tmp_path / "data.jsonl"
    _append(path, *({"i": i, "pad": "x" * 100} for i in range(60)))  # past HEAD bytes
    assert os.path.getsize(path) > HEAD
    tail = JsonlTail(path)
    assert len(tail.read()) == 60
    # rsync: a new file (another inode) with the same content and more
    content = path.read_text()
    os.remove(path)
    path.write_text(content + json.dumps({"i": 60}) + "\n")
    assert tail.read() == [{"i": 60}] and not tail.restarted
    # the job restarted: another file
    path.write_text(json.dumps({"i": "new"}) + "\n" + content)
    assert tail.read()[0] == {"i": "new"} and tail.restarted and tail.restarts == 1
    # state round trip
    again = JsonlTail(path, state=json.loads(json.dumps(tail.state())))
    _append(path, {"i": "last"})
    assert again.read() == [{"i": "last"}]


def test_folder_tail(tmp_path):
    _append(tmp_path / "data.0.jsonl", {"i": 0})
    (tmp_path / "notes.txt").write_text("x")
    tail = FolderTail(tmp_path)
    assert tail.read() == {"data.0.jsonl": ([{"i": 0}], False)}
    (tmp_path / "sub").mkdir()
    _append(tmp_path / "sub" / "log.jsonl", {"j": 1})
    assert tail.read() == {os.path.join("sub", "log.jsonl"): ([{"j": 1}], False)}
    assert FolderTail(tmp_path, state=tail.state()).read() == {}


# -- validation


def test_builtin_checks(tmp_path):
    _append(
        tmp_path / "log.jsonl",
        {"time": 1, "type": "log", "level": "info", "logger": "m", "message": "nan is fine here", "data": {}},
        {"time": 2, "type": "log", "level": "error", "logger": "m", "message": "CUDA error\nmore", "data": {}},
    )
    _append(tmp_path / "data.jsonl", {"time": 3, "type": "train", "data": {"loss": "nan", "step": 1}})
    validation = Validation(tmp_path)
    issues = validation.run()
    assert sorted(i.check for i in issues) == ["log-errors", "non-finite"]
    assert any("CUDA error" in i.message and "more" not in i.message for i in issues)
    # the same NaN field again is not reported twice
    _append(tmp_path / "data.jsonl", {"time": 4, "type": "train", "data": {"loss": "nan", "step": 2}})
    assert validation.run() == []
    _append(tmp_path / "data.jsonl", {"time": 5, "type": "train", "data": {"acc": float("inf")}})
    # json writes Infinity, read back as a float
    assert [i.data["field"] for i in validation.run()] == ["acc"]


def test_stalled():
    stalled = Stalled(after=60)
    assert list(stalled.poll(0)) == []
    stalled.check("f", [{}])
    assert list(stalled.poll(100)) == []
    assert list(stalled.poll(150)) == []
    assert [i.check for i in stalled.poll(200)] == ["stalled"]


def test_gpu_idle():
    idle = GpuIdle(after=60)

    def gpu(t, load, device=0):
        return {"time": t, "type": "gpu", "data": {"device": device, "load": load}}

    # idle from the start: not reported (data preparation)
    assert list(idle.check("f", [gpu(0, 0.0), gpu(100, 0.0)])) == []
    assert list(idle.check("f", [gpu(110, 0.9), gpu(110, 0.0, 1), gpu(150, 0.0)])) == []
    issues = list(idle.check("f", [gpu(200, 0.01), gpu(200, 0.0, 1)]))
    assert [i.check for i in issues] == ["gpu-idle"]
    assert list(idle.check("f", [gpu(260, 0.0)])) == []


def test_log_errors_limit():
    check = LogErrors(limit=2)
    records = [{"time": t, "level": "error", "message": f"e{t}"} for t in range(5)]
    assert len(list(check.check("f", records))) == 2
    check.reset("f")
    assert len(list(check.check("f", records[:1]))) == 1


def test_a_failing_validator_is_reported_and_skipped(tmp_path):
    class Broken(Validator):
        def check(self, path, records):
            raise RuntimeError("boom")

    _append(tmp_path / "data.jsonl", {"time": 1, "type": "x", "data": {}})
    validation = Validation(tmp_path, [Broken, NonFinite(ignore=())])
    assert [i.message for i in validation.run()] == ["the validator failed (check: RuntimeError: boom)"]
    _append(tmp_path / "data.jsonl", {"time": 2, "type": "x", "data": {}})
    assert validation.run() == []


def test_plugin_validators():
    class Custom(Validator):
        name = "custom"

        def check(self, path, records):
            yield Issue(self.check_name, "found", key="k")

    class Mine(Plugin):
        name = "mine"

        def validators(self):
            return [Custom, NonFinite(ignore=()), "not one"]

    found = plugin_validators([Mine()])
    assert found[:4] == [LogErrors, NonFinite, Stalled, GpuIdle] and found[4] is Custom
    assert len(found) == 6
    assert plugin_validators([Mine()], builtin=False)[0] is Custom


def test_validate_and_cli(tmp_path, capsys):
    assert validate(tmp_path) == []
    assert main([str(tmp_path)]) == 0
    _append(tmp_path / "log.jsonl", {"time": 1, "type": "log", "level": "critical", "message": "dead", "data": {}})
    assert main([str(tmp_path), "--json"]) == 1
    assert json.loads(capsys.readouterr().out.strip())["check"] == "log-errors"
    assert main([str(tmp_path), "--watch", "0", "--exit-on", "warning"]) == 1
