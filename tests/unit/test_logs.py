"""bujang.logs: JSON lines logging with the standard library."""

from __future__ import annotations

import io
import json
import logging

import pytest

from bujang.logs import JsonlFormatter, read_jsonl, setup_jsonl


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
    path = tmp_path / "logs" / "bujang.jsonl"
    setup_jsonl(path, logger=logger, static={"service": "bujang"})

    logger.debug("not at INFO")
    logger.info("submitted %s", "train", extra={"job_id": 4242, "cluster": "mila"})
    try:
        raise ValueError("boom\nsecond line")
    except ValueError:
        logger.exception("failed")

    lines = path.read_text().splitlines()
    assert len(lines) == 2, "one line per record, multi-line tracebacks included"
    first, second = (json.loads(line) for line in lines)
    assert first["message"] == "submitted train" and first["level"] == "INFO"
    assert first["logger"] == "bujang.test_logs" and first["func"] == "test_records_are_json_lines"
    assert first["job_id"] == 4242 and first["cluster"] == "mila" and first["service"] == "bujang"
    assert first["ts"].endswith("+00:00")
    assert second["level"] == "ERROR" and "ValueError: boom" in second["exc"]
    assert read_jsonl(path) == [first, second]


def test_setup_twice_does_not_double_lines(tmp_path, logger):
    path = tmp_path / "x.jsonl"
    first = setup_jsonl(path, logger=logger)
    second = setup_jsonl(str(path), logger=logger, level="DEBUG")
    assert first is second and len(logger.handlers) == 1
    logger.debug("once")
    assert [r["message"] for r in read_jsonl(path)] == ["once"]


def test_stream_and_fields(logger):
    out = io.StringIO()
    setup_jsonl(logger=logger, stream=out, fields=("line",), propagate=False)
    logger.warning("unserializable", extra={"obj": object(), "path": "kept as extra"})
    [entry] = [json.loads(line) for line in out.getvalue().splitlines()]
    assert set(entry) == {"ts", "level", "logger", "message", "line", "obj", "path"}
    assert entry["obj"].startswith("<object object") and logger.propagate is False


def test_formatter_alone():
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "hello %d", (1,), None)
    assert json.loads(JsonlFormatter(fields=()).format(record)) == {
        "ts": json.loads(JsonlFormatter(fields=()).format(record))["ts"],
        "level": "INFO",
        "logger": "x",
        "message": "hello 1",
    }


def test_bad_level(logger):
    with pytest.raises(ValueError):
        setup_jsonl(logger=logger, level="LOUD")
