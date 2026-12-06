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
from bujang.instrumentation.validation import Issue, Validation, Validator, rank_of, validate
from bujang.instrumentation.validation.__main__ import main
from bujang.instrumentation.validation.checks import (
    BUILTIN,
    DataLoaderBound,
    GpuIdle,
    GpuImbalance,
    GpuLimits,
    LogErrors,
    NonFinite,
    RateDrop,
    Restarts,
    Stalled,
    Stragglers,
)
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
    records = [{"time": t, "level": "error", "message": f"error {chr(97 + t)}"} for t in range(5)]
    list(check.check("f", records))
    assert len(list(check.poll(0))) == 2
    check.reset("f")
    list(check.check("f", records[:1]))
    assert len(list(check.poll(0))) == 1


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
    n = len(BUILTIN)
    assert found[:n] == BUILTIN and found[n] is Custom
    assert len(found) == n + 2
    assert plugin_validators([Mine()], builtin=False)[0] is Custom


def test_validate_and_cli(tmp_path, capsys):
    assert validate(tmp_path) == []
    assert main([str(tmp_path)]) == 0
    _append(tmp_path / "log.jsonl", {"time": 1, "type": "log", "level": "critical", "message": "dead", "data": {}})
    assert main([str(tmp_path), "--json"]) == 1
    assert json.loads(capsys.readouterr().out.strip())["check"] == "log-errors"
    assert main([str(tmp_path), "--watch", "0", "--exit-on", "warning"]) == 1


def _gpu(t, load, device=0, **more):
    return {"time": t, "type": "gpu", "data": {"device": device, "load": load, **more}}


def test_rank_of():
    assert rank_of("out/data.3.jsonl") == 3 and rank_of("log.12.ndjson") == 12
    assert rank_of("data.jsonl") is None and rank_of("load.train.w0.jsonl") is None
    assert rank_of("data.jsonl", {"data": {"rank": 5}}) == 5


def test_same_error_on_every_rank_is_one_issue(tmp_path):
    message = "Watchdog caught collective operation timeout: WorkNCCL(SeqNum=12) ran for 600031 ms"
    for rank in range(8):
        # rank 5 is the first one
        _append(
            tmp_path / f"log.{rank}.jsonl",
            {"time": 10 + abs(rank - 5), "type": "log", "level": "error", "logger": "nccl", "message": message},
        )
    validation = Validation(tmp_path)
    [issue] = validation.run()
    assert issue.data["rank"] == 5 and issue.data["ranks"] == list(range(8))
    assert "(rank 5 first, then 0-4, 6-7)" in issue.message and issue.file == "log.5.jsonl"
    # a rank synced later: the same issue
    _append(
        tmp_path / "log.8.jsonl", {"time": 30, "type": "log", "level": "error", "logger": "nccl", "message": message}
    )
    assert validation.run() == []


def test_stalled_ignores_the_instruments_and_learns_the_gaps():
    stalled = Stalled(after=60)
    stalled.check("data.jsonl", [{"time": 0, "type": "train"}])
    list(stalled.poll(0))
    # the GPUs and the logs go on: not progress
    stalled.check("gpu.jsonl", [_gpu(100, 1.0)])
    stalled.check("log.jsonl", [{"time": 100, "type": "log", "level": "info", "message": "x"}])
    assert [i.check for i in stalled.poll(100)] == ["stalled"]
    # events every 1000 s (end of the epochs): wait 3000 s before reporting
    stalled = Stalled(after=60)
    stalled.check("data.jsonl", [{"time": 0, "type": "train"}, {"time": 1000, "type": "train"}])
    list(stalled.poll(0))
    assert list(stalled.poll(2000)) == []
    assert [i.check for i in stalled.poll(3100)] == ["stalled"]


def test_hung_job_with_busy_gpus(tmp_path):
    """The training stops writing, NCCL keeps the 8 GPUs at 100%"""
    _append(tmp_path / "data.0.jsonl", {"time": 0, "type": "train", "data": {"loss": 0.4}})
    validation = Validation(tmp_path)
    found = []
    for minute in range(0, 61, 5):
        _append(tmp_path / "gpu.0.jsonl", *[_gpu(minute * 60, 1.0, device) for device in range(8)])
        found += validation.run(now=minute * 60)
    assert {i.check for i in found} == {"hung", "stalled"}
    [hung] = [i for i in found if i.check == "hung"]
    assert "NCCL" in hung.message


def test_some_gpus_idle():
    idle = GpuIdle(after=600)
    issues = []
    for minute in range(0, 61, 5):
        issues += idle.check("gpu.0.jsonl", [_gpu(minute * 60, 0.0 if d == 3 else 1.0, d) for d in range(8)])
    [issue] = issues
    assert issue.message.startswith("GPU 3 (gpu.0.jsonl) idle") and "7 other GPU(s) work" in issue.message
    # GPU 3 works again, then GPU 3 and 5 stop
    assert list(idle.check("gpu.0.jsonl", [_gpu(3700, 1.0, d) for d in range(8)])) == []
    issues = []
    for minute in range(62, 90, 2):
        issues += idle.check("gpu.0.jsonl", [_gpu(minute * 60, 0.0 if d in (3, 5) else 1.0, d) for d in range(8)])
    assert len(issues) == 1 and "GPU 5" in issues[0].message


def test_dataloader_bound():
    check = DataLoaderBound(share=0.25, batches=10)

    def spans(wait, body, n=10):
        for i in range(n):
            yield {"type": "span", "data": {"task": "train", "name": "dataloader.next", "seconds": wait}}
            yield {"type": "span", "data": {"task": "train", "name": "body", "seconds": body}}

    assert list(check.check("data.jsonl", list(spans(0.01, 0.1)))) == []
    [issue] = check.check("data.jsonl", list(spans(0.1, 0.1)))
    assert "waits for its data 50%" in issue.message
    assert list(check.check("data.jsonl", list(spans(0.1, 0.1)))) == []


def test_rate_drop():
    check = RateDrop(drop=0.3, batches=5)

    def rates(value, n=5):
        return [{"type": "rate", "time": i, "data": {"task": "train", "rate": value}} for i in range(n)]

    # warm up, then the best
    assert list(check.check("d", rates(10) + rates(100) + rates(90))) == []
    [issue] = check.check("d", rates(50))
    assert "50% of the best" in issue.message
    # still low: not again; back up, then low again: reported again
    assert len(list(check.check("d", rates(50) + rates(95) + rates(50)))) == 1


def test_stragglers(tmp_path):
    for rank in range(4):
        wait = 3.0 if rank == 2 else 0.2
        _append(
            tmp_path / f"data.{rank}.jsonl",
            {"time": 1, "type": "timing", "data": {"task": "train", "wait": wait, "elapsed": 10.0, "rank": rank}},
        )
    [issue] = Validation(tmp_path, [Stragglers]).run()
    assert issue.data["rank"] == 2 and issue.message.startswith("rank 2 waits for its data 30%")


def test_gpu_imbalance_and_limits():
    check = GpuImbalance(gap=0.4, window=300)
    issues = []
    for t in range(0, 400, 10):
        issues += check.check("gpu.0.jsonl", [_gpu(t, 0.95, 0), _gpu(t, 0.4, 1), _gpu(t, 0.9, 2)])
    [issue] = issues
    assert "GPU 1 (gpu.0.jsonl) 40%" in issue.message

    limits = GpuLimits()
    sample = _gpu(1, 1.0, 0, memory_used=79500, memory_total=80000, temperature=90)
    # once per GPU and kind (same key: Validation reports it once)
    keys = {i.key for i in limits.check("gpu.0.jsonl", [sample, sample])}
    assert sorted(k.split(":")[-2] for k in keys) == ["memory", "temperature"]


def test_restarts():
    check = Restarts(limit=2)

    def train(step):
        return {"time": step, "type": "train", "data": {"step": step}}

    # resumed from a checkpoint (step 50): not reported alone
    assert list(check.check("d", [train(0), train(100), train(50)])) == []
    # back to the start: reported, and that makes 2 restarts
    issues = list(check.check("d", [train(200), train(0)]))
    assert [i.message for i in issues] == [
        "train step went back from 200 to 0: the run started over without its checkpoint",
        "the run started over 2 times",
    ]
