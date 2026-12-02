"""bujang.instrumentation.logs: JSON lines logging with the standard library, in the format the job pages plot."""

from __future__ import annotations

import io
import json
import logging
import subprocess
import sys
import time

import pytest

from bujang.instrumentation import logs
from bujang.instrumentation.logs import (
    JsonlFormatter,
    JsonlWriter,
    default_path,
    event,
    read_jsonl,
    setup_events,
    setup_jsonl,
)


@pytest.fixture
def logger():
    log = logging.getLogger("bujang.test_logs")
    yield log
    for handler in list(log.handlers):
        log.removeHandler(handler)
        handler.close()
    log.setLevel(logging.NOTSET)
    log.propagate = True


def test_records_are_json_lines(tmp_path, logger):
    path = tmp_path / "logs" / "log.jsonl"
    setup_jsonl(path, logger=logger, static={"rank": 0})

    before = time.time()
    logger.debug("not at INFO")
    logger.info("submitted %s", "train", extra={"job_id": 4242, "cluster": "mila"})
    try:
        raise ValueError("boom\nsecond line")
    except ValueError:
        logger.exception("failed")

    lines = path.read_text().splitlines()
    assert len(lines) == 2, "one line per record, multi-line tracebacks included"
    first, second = (json.loads(line) for line in lines)
    assert first["type"] == "log" and first["message"] == "submitted train" and first["level"] == "info"
    assert first["logger"] == "bujang.test_logs"
    assert first["data"] == {"rank": 0, "job_id": 4242, "cluster": "mila"}
    assert isinstance(first["time"], float) and before - 1 < first["time"] <= time.time()
    assert second["level"] == "error" and "ValueError: boom" in second["exception"]
    assert read_jsonl(path) == [first, second]


def test_event_writes_without_logging(tmp_path, monkeypatch):
    monkeypatch.setattr(logs, "_writer", None)
    monkeypatch.setenv("BUJANG_OUTPUT_DIR", str(tmp_path / "output"))
    for name in ("WORLD_SIZE", "SLURM_NTASKS"):
        monkeypatch.delenv(name, raising=False)
    root_handlers = list(logging.getLogger().handlers)

    event("train", {"epoch": 1}, loss=0.5, acc=[float("inf"), float("-inf"), (1, 2)])
    [line] = read_jsonl(tmp_path / "output" / "data.jsonl")
    assert set(line) == {"time", "type", "data"} and line["type"] == "train"
    assert line["data"] == {"epoch": 1, "loss": 0.5, "acc": ["inf", "-inf", [1, 2]]}
    assert logging.getLogger().handlers == root_handlers, "event() does not touch logging"

    writer = setup_events(tmp_path / "other.jsonl", static={"rank": 0})
    event("test", accuracy=0.9, rank=1)
    writer.close()
    assert read_jsonl(tmp_path / "other.jsonl")[0]["data"] == {"rank": 1, "accuracy": 0.9}
    assert len(read_jsonl(tmp_path / "output" / "data.jsonl")) == 1


def test_writer(tmp_path):
    with JsonlWriter(tmp_path / "gpu.jsonl") as gpu:
        assert not (tmp_path / "gpu.jsonl").exists(), "opened on the first event"
        gpu.event("gpu", util=0.93)
        gpu.event("gpu", {"util": 0.5})
    assert [r["data"]["util"] for r in read_jsonl(tmp_path / "gpu.jsonl")] == [0.93, 0.5]


def test_logging_type_and_data(tmp_path, logger):
    path = tmp_path / "x.jsonl"
    setup_jsonl(path, logger=logger)
    logger.info("typed", extra={"type": "gpu", "data": 0.9})
    [line] = read_jsonl(path)
    assert line["type"] == "gpu" and line["data"] == {"value": 0.9}


def test_setup_twice_does_not_double_lines(tmp_path, logger):
    path = tmp_path / "x.jsonl"
    first = setup_jsonl(path, logger=logger)
    second = setup_jsonl(str(path), logger=logger, level="DEBUG")
    assert first is second and len(logger.handlers) == 1
    logger.debug("once")
    assert [r["message"] for r in read_jsonl(path)] == ["once"]


def test_stream(logger):
    out = io.StringIO()
    setup_jsonl(logger=logger, stream=out, propagate=False)
    logger.warning("unserializable", extra={"obj": object()})
    [entry] = [json.loads(line) for line in out.getvalue().splitlines()]
    assert set(entry) == {"time", "type", "level", "logger", "message", "data"}
    assert entry["data"]["obj"].startswith("<object object") and logger.propagate is False


def test_formatter_alone():
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "hello %d", (1,), None)
    entry = json.loads(JsonlFormatter().format(record))
    assert entry == {
        "time": round(record.created, 6),
        "type": "log",
        "level": "info",
        "logger": "x",
        "message": "hello 1",
        "data": {},
    }


def test_default_path(tmp_path, monkeypatch):
    for name in ("WORLD_SIZE", "RANK", "SLURM_NTASKS", "SLURM_PROCID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BUJANG_OUTPUT_DIR", str(tmp_path))
    assert default_path() == str(tmp_path / "data.jsonl")
    monkeypatch.setenv("SLURM_NTASKS", "4")
    monkeypatch.setenv("SLURM_PROCID", "2")
    assert default_path("mnist") == str(tmp_path / "mnist.2.jsonl")
    monkeypatch.setenv("WORLD_SIZE", "1")  # a single torchrun process inside a 4 task step: the srun rank
    assert default_path("mnist") == str(tmp_path / "mnist.2.jsonl")


def test_bad_level(logger):
    with pytest.raises(ValueError):
        setup_jsonl(logger=logger, level="LOUD")


def test_imports_without_the_server():
    """A job installs bujang with --no-deps: bujang.instrumentation needs the standard library only"""
    code = (
        "import sys, bujang.instrumentation; "
        "print(sorted(m for m in sys.modules if m.startswith(('bujang', 'sqlalchemy', 'voir', 'torch'))))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    names = ["bujang", "bujang.instrumentation", "bujang.instrumentation.logs", "bujang.instrumentation.timing"]
    assert out.strip() == str(names)
