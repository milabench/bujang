"""bujang.instrumentation: the voir instruments started by setup_jsonl, the timings of a training loop."""

from __future__ import annotations

import logging
import time

import pytest

import bujang.logs
from bujang.instrumentation import TimedDataset, TimedIterator, instruments, logs, read_jsonl, setup_jsonl


@pytest.fixture
def job(tmp_path, monkeypatch):
    """The output folder of a job, and a logger of its own"""
    for name in ("WORLD_SIZE", "RANK", "LOCAL_RANK", "SLURM_NTASKS", "SLURM_PROCID", "SLURM_LOCALID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BUJANG_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(logs, "_writer", None)
    logger = logging.getLogger("bujang.test_instrumentation")
    yield tmp_path, logger
    instruments.stop()
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.NOTSET)


def _until(condition):
    end = time.time() + 5
    while not condition() and time.time() < end:
        time.sleep(0.02)
    return condition()


def test_the_former_module():
    assert bujang.logs is logs


def test_setup_jsonl_samples_the_gpus(job, monkeypatch):
    folder, logger = job
    gpu = [{"device": d, "load": 0.5, "power": 300.0} for d in (0, 1)]
    monkeypatch.setitem(instruments.INSTRUMENTS, "gpu", lambda: lambda: gpu)
    monkeypatch.setitem(instruments.INSTRUMENTS, "cpu", lambda: lambda: [{"load": 0.1}])

    setup_jsonl(logger=logger, interval=0.01)
    data = folder / "data.jsonl"
    assert _until(lambda: data.exists() and len(read_jsonl(data)) >= 4)
    instruments.stop()
    lines = read_jsonl(data)
    # the GPUs only, by default
    assert {line["type"] for line in lines} == {"gpu"}
    first, second = lines[0]["data"], lines[1]["data"]
    assert (first["device"], second["device"], first["power"]) == (0, 1, 300.0)
    assert first["sampled"] == second["sampled"]

    setup_jsonl(logger=logger, instruments=["cpu"], interval=0.01)
    assert _until(lambda: any(line["type"] == "cpu" for line in read_jsonl(data)))
    instruments.stop()


def test_nothing_to_sample(job, monkeypatch):
    folder, logger = job

    def broken():
        raise ImportError("No module named 'voir'")

    monkeypatch.setitem(instruments.INSTRUMENTS, "gpu", broken)
    setup_jsonl(logger=logger)  # voir is optional
    assert instruments._sampler is None

    monkeypatch.setitem(instruments.INSTRUMENTS, "gpu", lambda: lambda: [{"load": 1}])
    setup_jsonl(folder / "server.jsonl", logger=logger)  # not the log of a job
    assert instruments._sampler is None
    setup_jsonl(logger=logger, instruments=())
    assert instruments._sampler is None
    monkeypatch.setenv("LOCAL_RANK", "1")  # the node is sampled by its first process
    setup_jsonl(logger=logger)
    assert instruments._sampler is None
    with pytest.raises(ValueError, match="disk"):
        instruments.start(["disk"])


def test_an_instrument_failing_stops(job, monkeypatch):
    def failing():
        raise RuntimeError("lost the device")

    monkeypatch.setitem(instruments.INSTRUMENTS, "gpu", lambda: failing)
    sampler = instruments.start(interval=0.01)
    sampler.join(timeout=5)
    assert not sampler.is_alive()


class Loader:
    def __len__(self):
        return 3

    def __iter__(self):
        for _ in range(3):
            time.sleep(0.02)
            yield [0] * 8, [1] * 8


def _by_type(events, type, **match):
    return [d for t, d in events if t == type and all(d.get(k) == v for k, v in match.items())]


def test_timed_iterator():
    events = []
    loader = TimedIterator(Loader(), push=lambda t, d: events.append((t, d)))
    assert len(loader) == 3
    for _ in range(2):
        for x, _y in loader:
            assert len(x) == 8
            time.sleep(0.01)
        loader.record_lap("epoch_end")

    rates = _by_type(events, "rate")
    assert [r["batch"] for r in rates] == list(range(6))
    assert all(r["batch_size"] == 8 and 0 < r["rate"] <= 8 / 0.009 and r["task"] == "train" for r in rates)
    # the first batch of each epoch is fetched by init
    assert len(_by_type(events, "span", name="init")) == 2
    waits, work = _by_type(events, "span", name="next"), _by_type(events, "span", name="work")
    assert [w["batch"] for w in waits] == [1, 2, 4, 5] and all(w["seconds"] > 0.015 for w in waits)
    assert len(work) == 6 and all(0.009 < w["seconds"] < 0.5 and w["end"] > w["start"] for w in work)
    # a wait ends where the work starts
    assert all(abs(w["end"] - work[w["batch"]]["start"]) < 0.01 for w in waits)
    # the laps of both epochs, the one after the last epoch too
    laps = [lap["name"] for lap in _by_type(events, "lap")]
    assert laps == ["iter_create", "iter_start", "iter_end", "epoch_end"] * 2


def test_timed_iterator_stops_early():
    events = []
    push = lambda t, d: events.append((t, d))  # noqa: E731
    assert sum(1 for _ in TimedIterator(Loader(), push=push, earlystop=2)) == 2
    assert len(_by_type(events, "rate")) == 2

    events.clear()
    for _ in TimedIterator(Loader(), push=push, max_spans=1):
        pass
    assert len(_by_type(events, "span", name="work")) == 1 and len(_by_type(events, "rate")) == 3
    # only rank 0 writes
    events.clear()
    for _ in TimedIterator(Loader(), push=push, rank=1):
        pass
    assert events == []
    # an empty loader
    assert list(TimedIterator([], push=push)) == []


def test_timed_dataset(job):
    folder, _ = job
    dataset = TimedDataset([10, 11, 12], max_spans=1)
    assert len(dataset) == 3 and dataset[1] == 11
    assert dataset.__getitems__([0, 2]) == [10, 12]
    assert dataset.__getitems__([1]) == [11]
    [line] = read_jsonl(folder / "load.train.w0.jsonl")
    assert line["type"] == "span" and line["data"]["name"] == "load" and line["data"]["items"] == 2
