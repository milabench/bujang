"""Timings of a training loop, as events: where each batch spends its time, the throughput, the laps.

::

    from bujang.instrumentation import TimedDataset, TimedIterator

    loader = DataLoader(TimedDataset(dataset), ...)   # optional: the loading, in the workers
    loader = TimedIterator(loader, device=device)
    for epoch in range(epochs):
        for x, y in loader:
            ...
        loader.record_lap("epoch_end")

Events (times in epoch seconds, durations in seconds):

* ``span``: what took the time from ``start`` to ``end``, a bar of a Gantt chart; its ``name`` is the lane
  (``task`` is in its own field): "dataloader.init" (the iterator is created and its first batch
  fetched), "dataloader.next" (waiting for a batch), "body" (the body of the loop, on the device),
  "dataset.load" (a batch made by a data loader worker, with `TimedDataset`; ``worker`` is its number,
  a lane per worker).
* ``rate``: the throughput of a batch, ``rate`` items/s between ``start`` and ``end`` (wait included)
* ``lap``: the code went through a point, ``elapsed`` seconds after the creation of the iterator
* ``timing``: written by **every** rank at the end of each pass over the loader, on the clock of the CPU (no
  synchronization): ``batches``, ``items`` (of this rank), ``wait`` (seconds waiting for batches), ``elapsed``
  (from the start of the pass to the end of its last batch), ``rank``. A rank waiting much more than the others
  holds them back (the ``straggler`` check of `bujang.instrumentation.validation`).
"""

from __future__ import annotations

import math
import os
import sys
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from .logs import JsonlWriter, default_path, event

# the names of the spans (the lanes of the Gantt chart; the task is in the field ``task``)
INIT = "dataloader.init"
NEXT = "dataloader.next"
BODY = "body"
LOAD = "dataset.load"


class CPUEvent:
    """The part of `torch.cuda.Event` used here, on the clock of the CPU"""

    def __init__(self, enable_timing: bool = True):
        self._time = 0.0

    def record(self):
        self._time = time.time()

    def synchronize(self):
        pass

    def elapsed_time(self, end: CPUEvent) -> float:
        return (end._time - self._time) * 1000


def default_event() -> Callable:
    """`torch.cuda.Event` (or the one of another accelerator) when the script uses it, else `CPUEvent`"""
    torch = sys.modules.get("torch")
    for name in ("cuda", "xpu"):
        backend = getattr(torch, name, None)
        if backend is not None and backend.is_available():
            return backend.Event
    return CPUEvent


def _sync():
    torch = sys.modules.get("torch")
    for name in ("cuda", "xpu"):
        backend = getattr(torch, name, None)
        if backend is not None and backend.is_available():
            backend.synchronize()


def _dist():
    """torch.distributed when the process group is up, else None"""
    dist = getattr(sys.modules.get("torch"), "distributed", None)
    return dist if dist is not None and dist.is_available() and dist.is_initialized() else None


@dataclass
class _Batch:
    id: int
    size: int
    # waiting for it, on the clock of the CPU
    wait: tuple[float, float] | None
    # on the device: the end of the previous batch, the start and the end of the body of the loop
    previous: Any
    start: Any
    end: Any


class TimedIterator:
    """Time the body of a loop over `loader`.

    The timings are device events (`torch.cuda.Event`): nothing is synchronized during the epoch. They are
    read and written at its end, outside of what is measured. With torch.distributed the size of a batch is
    the sum over the processes, and only rank 0 writes; every process has to iterate over its own
    TimedIterator.

    loader: the DataLoader, or any iterable of batches
    event_fn: makes a device event (`torch.cuda.Event`, ...), found when None
    rank: of this process, the one of torch.distributed when None
    device: where the batch sizes are reduced, needed with torch.distributed
    earlystop: stop the iteration after that many batches
    push: called with (type, values) for each event, `bujang.instrumentation.event` by default
    batch_size_fn: the number of items of a batch, found when None
    task: "train", "validation", ...
    max_spans: batches whose spans are written (the rates are written for all), None: every batch
    """

    def __init__(
        self,
        loader,
        event_fn: Callable | None = None,
        rank: int | None = None,
        push: Callable[[str, dict], None] = event,
        device=None,
        earlystop: int | None = None,
        batch_size_fn: Callable[[Any], int] | None = None,
        task: str = "train",
        max_spans: int | None = 2000,
        timer: Timer | None = None,
    ):
        self.loader = loader
        self.event_fn = event_fn or default_event()
        dist = _dist()
        if dist is not None and device is None:
            raise ValueError("TimedIterator: device is required with torch.distributed")
        self.rank = rank if rank is not None else dist.get_rank() if dist is not None else 0
        self.push = push
        self.device = device
        self.earlystop = earlystop
        self.batch_size_fn = batch_size_fn
        self.task = task
        self.max_spans = max_spans
        self.timer = timer

        self.created = time.time()
        self.batch_id = 0
        self._laps: list[tuple[str, float]] = []
        self._batches: list[_Batch] = []
        self._init: tuple[float, float] | None = None
        self._anchor: tuple[Any, float] | None = None
        self._current = None
        # the end of the body of the last batch, on the clock of the CPU
        self._last_end: float | None = None

    def __getattr__(self, name):
        if name == "loader":  # not set yet (copy, pickle)
            raise AttributeError(name)
        return getattr(self.loader, name)

    def __len__(self):
        return len(self.loader)

    def record_lap(self, name: str) -> None:
        """The code went through the point `name`; written at the end of the epoch, at once between two"""
        self._laps.append((name, time.time()))
        if self._current is None:
            self._push_laps()

    def _push_laps(self) -> None:
        laps, self._laps = self._laps, []
        for name, at in laps if self.rank == 0 else ():
            self._write("lap", name=name, at=at, elapsed=at - self.created)

    def is_done(self) -> bool:
        return self.earlystop is not None and self.batch_id >= self.earlystop

    def _event(self):
        e = self.event_fn(enable_timing=True)
        e.record()
        return e

    def __iter__(self):
        self.record_lap("iter_create")
        start = time.time()
        iterator = iter(self.loader)
        # slow (the workers start), and not what a batch takes: not part of the first one
        first = [batch for batch in [next(iterator, self)] if batch is not self]
        self._init = (start, time.time())
        self._current = iterator
        return self._wrapped(iterator, first)

    def _wrapped(self, iterator, first: list):
        self.record_lap("iter_start")
        _sync()
        # the device events on the clock of the CPU: this one happens now
        previous = self._event()
        self._anchor = (previous, time.time())
        finished = False
        try:
            # a newer iterator took over: this one is done
            while self._current is iterator and not self.is_done():
                wait = None
                if first:
                    batch = first.pop()
                else:
                    begin = time.time()
                    try:
                        batch = next(iterator)
                    except StopIteration:
                        break
                    wait = (begin, time.time())
                size = self.batch_size(batch)
                start = self._event()
                yield batch
                end = self._event()
                self._last_end = time.time()
                self._batches.append(_Batch(self.batch_id, size, wait, previous, start, end))
                previous = end
                self.batch_id += 1
            finished = True
        finally:
            self.record_lap("iter_end")
            # left by a break or an error: the other processes may not be there to reduce with
            self._push(reduce=finished)
            self._push_laps()
            if self._current is iterator:
                self._current = None

    def batch_size(self, batch) -> int:
        if self.batch_size_fn is not None:
            return self.batch_size_fn(batch)
        if isinstance(batch, dict):
            batch = next(iter(batch.values()), ())
        elif isinstance(batch, (list, tuple)) and batch:
            batch = batch[0]
        try:
            return len(batch)
        except TypeError:
            return 0

    def _sizes(self, batches: list[_Batch], reduce: bool) -> list[int]:
        """The sizes of the batches over every process"""
        sizes = [b.size for b in batches]
        dist = _dist()
        if dist is None or not sizes:
            return sizes
        if not reduce:
            return [size * dist.get_world_size() for size in sizes]
        tensor = sys.modules["torch"].tensor(sizes, dtype=sys.modules["torch"].int64, device=self.device)
        dist.reduce(tensor, dst=0)
        return tensor.tolist()

    def _push(self, reduce: bool) -> None:
        batches, self._batches = self._batches, []
        init, self._init = self._init, None
        self._timing(batches)
        sizes = self._sizes(batches, reduce)
        if self.rank != 0:
            return
        _sync()
        origin, origin_time = self._anchor

        def wall(e):
            return origin_time + origin.elapsed_time(e) / 1000

        if init is not None:
            self._span(INIT, *init)
            if self.timer is not None:
                self.timer.record(INIT, init[1] - init[0])
        for batch, size in zip(batches, sizes):
            batch.end.synchronize()
            previous, start, end = wall(batch.previous), wall(batch.start), wall(batch.end)
            elapsed = end - previous
            self._write(
                "rate",
                batch=batch.id,
                batch_size=size,
                rate=size / elapsed if elapsed > 0 else 0.0,
                units="items/s",
                elapsed=elapsed,
                start=previous,
                end=end,
            )
            if self.timer is not None:
                if batch.wait is not None:
                    self.timer.record(NEXT, batch.wait[1] - batch.wait[0])
                self.timer.record(BODY, max(0.0, end - start))
            if self.max_spans is None or batch.id < self.max_spans:
                if batch.wait is not None:
                    self._span(NEXT, *batch.wait, batch=batch.id)
                self._span(BODY, start, end, batch=batch.id)
        if self.timer is not None:
            self.timer.flush()

    def _timing(self, batches: list[_Batch]) -> None:
        """The ``timing`` event of this rank for the pass that ends (CPU clock only)"""
        last_end, self._last_end = self._last_end, None
        if not batches or self._anchor is None or last_end is None:
            return
        wait = sum(b.wait[1] - b.wait[0] for b in batches if b.wait is not None)
        self._write(
            "timing",
            rank=self.rank,
            batches=len(batches),
            items=sum(b.size for b in batches),
            wait=wait,
            elapsed=last_end - self._anchor[1],
        )

    def _span(self, name: str, start: float, end: float, **values) -> None:
        self._write("span", name=name, start=start, end=end, seconds=end - start, **values)

    def _write(self, type: str, **values) -> None:
        self.push(type, {"task": self.task, **values})


class TimedDataset:
    """A map style dataset whose loading is timed, in the workers of the DataLoader: a
    "dataset.load" span per batch.

    Each worker writes its own file (``load.<task>.w<worker>.jsonl``). `max_spans`: per worker (per epoch
    when the workers are not persistent).
    """

    def __init__(self, dataset, task: str = "train", max_spans: int | None = 1000):
        self.dataset = dataset
        self.task = task
        self.max_spans = max_spans
        self._count = 0
        self._writer: tuple[int, JsonlWriter] | None = None

    def __getattr__(self, name):
        if name == "dataset" or name.startswith("__"):
            raise AttributeError(name)
        return getattr(self.dataset, name)

    def __getstate__(self):
        # the workers open their own file
        return {**self.__dict__, "_writer": None}

    def __setstate__(self, state):
        self.__dict__.update(state)

    def __len__(self):
        return len(self.dataset)

    def __getitem__(self, index):
        return self.dataset[index]

    def __getitems__(self, indices):
        """The samples of a batch (what a DataLoader calls)"""
        start = time.time()
        many = getattr(self.dataset, "__getitems__", None)
        samples = many(indices) if many is not None else [self.dataset[i] for i in indices]
        end = time.time()
        if self.max_spans is None or self._count < self.max_spans:
            self._count += 1
            data = getattr(sys.modules.get("torch"), "utils", None)
            info = data.data.get_worker_info() if data is not None and hasattr(data, "data") else None
            worker = info.id if info is not None else 0
            # not the writer of the process it was forked from
            if self._writer is None or self._writer[0] != os.getpid():
                self._writer = (os.getpid(), JsonlWriter(default_path(f"load.{self.task}.w{worker}")))
            self._writer[1].event(
                "span",
                {"task": self.task, "name": LOAD, "worker": worker, "start": start, "end": end},
                seconds=end - start,
                items=len(samples),
            )
        return samples


@dataclass
class _TimerNode:
    id: int
    name: str
    parent_id: int | None
    drop_obs: int = 0
    seen: int = 0
    count: int = 0
    mean: float = 0.0
    m2: float = 0.0
    min_s: float = math.inf
    max_s: float = 0.0
    last_s: float = 0.0

    def observe(self, seconds: float) -> None:
        val = max(0.0, float(seconds))
        self.seen += 1
        self.last_s = val
        if self.seen <= self.drop_obs:
            return
        self.count += 1
        delta = val - self.mean
        self.mean += delta / self.count
        self.m2 += delta * (val - self.mean)
        if val < self.min_s:
            self.min_s = val
        if val > self.max_s:
            self.max_s = val

    @property
    def avg_s(self) -> float:
        return self.mean if self.count > 0 else self.last_s

    @property
    def effective_count(self) -> int:
        return self.count if self.count > 0 else self.seen

    @property
    def total_s(self) -> float:
        return self.avg_s * self.effective_count

    @property
    def sd_s(self) -> float:
        if self.count < 2:
            return 0.0
        return math.sqrt(max(0.0, self.m2 / (self.count - 1)))


class Timer:
    """Hierarchical context-manager timer with Welford online stats and flame-chart Gantt export.

    ::

        from bujang.instrumentation import Timer

        timer = Timer()
        with timer.time("dataloader.work"):
            with timer.time("forward"):
                ...
            with timer.time("backward"):
                ...
        timer.flush()

    Nested ``timer.time(...)`` calls build a parent/child tree per thread. ``flush()`` emits
    ``timing`` events with ``lane``, ``path``, ``root``, ``depth``, ``order``, ``start``, ``end``,
    ``seconds``, ``avg_ms``, ``min_ms``, ``max_ms``, ``sd_ms``, ``count``, and ``pct`` — directly
    rendered by bujang's built-in flame-style Timing Gantt and Speed charts.
    """

    def __init__(
        self,
        *,
        push: Callable[[str, dict], None] = event,
        drop_obs: int = 2,
        task: str = "train",
    ):
        self.push = push
        self.drop_obs = max(0, int(drop_obs))
        self.task = task
        self._lock = threading.Lock()
        self._local = threading.local()
        self._nodes: dict[tuple[int | None, str], _TimerNode] = {}
        self._by_id: dict[int, _TimerNode] = {}
        self._children: dict[int | None, list[int]] = {}
        self._next_id = 1
        self._flush_seq = 0

    def _stack(self) -> list[int]:
        st = getattr(self._local, "stack", None)
        if st is None:
            st = []
            self._local.stack = st
        return st

    def _get_or_create(self, name: str, parent_id: int | None, drop_obs: int | None = None) -> _TimerNode:
        key = (parent_id, name)
        with self._lock:
            node = self._nodes.get(key)
            if node is None:
                nid = self._next_id
                self._next_id += 1
                node = _TimerNode(
                    id=nid,
                    name=name,
                    parent_id=parent_id,
                    drop_obs=self.drop_obs if drop_obs is None else max(0, int(drop_obs)),
                )
                self._nodes[key] = node
                self._by_id[nid] = node
                self._children.setdefault(parent_id, []).append(nid)
            return node

    def record(self, name: str, seconds: float, *, parent: str | None = None, drop_obs: int | None = None) -> None:
        """Record a pre-measured duration under the current active scope (or named root `parent`)."""
        if parent is not None:
            pnode = self._get_or_create(parent, None, drop_obs=drop_obs)
            parent_id: int | None = pnode.id
        else:
            st = self._stack()
            parent_id = st[-1] if st else None
        node = self._get_or_create(name, parent_id, drop_obs=drop_obs)
        with self._lock:
            node.observe(seconds)

    @contextmanager
    def time(self, name: str, *, gpu: bool = False, drop_obs: int | None = None):
        """Time a block as a child of the currently active ``time()`` block on this thread."""
        st = self._stack()
        parent_id = st[-1] if st else None
        node = self._get_or_create(name, parent_id, drop_obs=drop_obs)
        if gpu:
            _sync()
        began = time.perf_counter()
        st.append(node.id)
        try:
            yield node
        finally:
            st.pop()
            if gpu:
                _sync()
            elapsed = time.perf_counter() - began
            with self._lock:
                node.observe(elapsed)

    def snapshot(self) -> list[dict]:
        """Build hierarchical flame-chart waterfall rows for all timed nodes."""
        with self._lock:
            nodes = dict(self._by_id)
            children = {k: list(v) for k, v in self._children.items()}

        roots = [nid for nid in children.get(None, ()) if nid in nodes and nodes[nid].total_s > 0]
        if not roots:
            return []

        grand_total = sum(nodes[r].total_s for r in roots) or 1.0
        rows: list[dict] = []
        order_idx = 0

        def walk(nid: int, start_s: float, depth: int, prefix: str, root_name: str, parent_name: str) -> None:
            nonlocal order_idx
            node = nodes[nid]
            total_s = node.total_s
            if total_s <= 0 or node.effective_count <= 0:
                return
            end_s = start_s + total_s
            path = f"{prefix}/{node.name}" if prefix else node.name
            indent = "\u00a0\u00a0" * depth
            min_s = node.min_s if math.isfinite(node.min_s) else node.avg_s
            max_s = node.max_s if node.count > 0 else node.avg_s
            rows.append(
                {
                    "task": self.task,
                    "name": node.name,
                    "lane": f"{indent}{node.name}",
                    "path": path,
                    "parent": parent_name,
                    "root": root_name,
                    "depth": depth,
                    "order": order_idx,
                    "start": round(start_s, 4),
                    "end": round(end_s, 4),
                    "seconds": round(total_s, 4),
                    "avg_ms": round(node.avg_s * 1000.0, 3),
                    "min_ms": round(min_s * 1000.0, 3),
                    "max_ms": round(max_s * 1000.0, 3),
                    "sd_ms": round(node.sd_s * 1000.0, 3),
                    "count": node.effective_count,
                    "pct": round(100.0 * total_s / grand_total, 1),
                }
            )
            order_idx += 1

            cursor = start_s
            for cid in children.get(nid, ()):
                if cid in nodes and nodes[cid].total_s > 0:
                    walk(cid, cursor, depth + 1, path, root_name, node.name)
                    cursor += nodes[cid].total_s

        cursor = 0.0
        for rid in roots:
            walk(rid, cursor, 0, "", nodes[rid].name, "")
            cursor += nodes[rid].total_s
        return rows

    def flush(self) -> list[dict]:
        """Emit the current timing tree snapshot as ``timing`` events (tagged with ``snapshot_id``)."""
        rows = self.snapshot()
        if not rows:
            return []
        self._flush_seq += 1
        seq = self._flush_seq
        for row in rows:
            self.push("timing", {**row, "snapshot_id": seq})
        return rows


def progress(
    current: int,
    total: int,
    *,
    elapsed: float | None = None,
    task: str = "train",
    rank: int = 0,
    push: Callable[[str, dict], None] = event,
    **extra: Any,
) -> None:
    """Emit a ``progress`` event consumed by bujang's built-in Overview progress bar."""
    payload: dict[str, Any] = {
        "task": task,
        "rank": int(rank),
        "global_current_step": int(current),
        "global_total_step": int(total),
    }
    if elapsed is not None:
        payload["elapsed"] = round(float(elapsed), 2)
    payload.update(extra)
    push("progress", payload)
