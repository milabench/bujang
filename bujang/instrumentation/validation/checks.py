"""The built-in validators: errors logged, values that are not numbers, a job that stopped making progress (hung,
GPUs idle or spinning), and what slows a run down (data loading, a rank holding back the others, the rate dropping,
uneven GPUs, memory, temperature, restarts).

Progress is any event that is not a log record nor a sample of an instrument (`NOT_PROGRESS`): the instruments
keep writing while the training hangs. A job writing its events only at the end of each epoch has long gaps
between them; the checks on progress wait `factor` times the longest gap seen before reporting.

The rank of a record is `rank_of` (``data.rank``, else the ``.<rank>.jsonl`` of its file).
"""

from __future__ import annotations

import math
import os
import re
import statistics
from collections.abc import Iterable
from typing import Any

from . import WARNING, Issue, Validator, rank_of

NON_FINITE = {"nan", "inf", "-inf", "infinity", "-infinity"}

# the samples of the instruments (bujang.instrumentation.instrument)
INSTRUMENT_TYPES = frozenset({"gpu", "cpu", "io", "network"})
# events that do not tell the training moves forward
NOT_PROGRESS = INSTRUMENT_TYPES | {"log"}

# the spans of TimedIterator (bujang.instrumentation.timing)
NEXT, BODY = "dataloader.next", "body"


def _non_finite(value: Any) -> bool:
    if isinstance(value, float):
        return not math.isfinite(value)
    # the writers of bujang write NaN and infinities as strings
    return isinstance(value, str) and value.lower() in NON_FINITE


def _walk(data: Any, prefix: str = "") -> Iterable[tuple[str, Any]]:
    if isinstance(data, dict):
        for key, value in data.items():
            yield from _walk(value, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(data, list):
        for i, value in enumerate(data):
            yield from _walk(value, f"{prefix}.{i}")
    else:
        yield prefix, data


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _data(record: Any) -> dict:
    data = record.get("data") if isinstance(record, dict) else None
    return data if isinstance(data, dict) else {}


def _ranges(ranks: Iterable[int]) -> str:
    """1, 2, 3, 5 -> "1-3, 5\""""
    out: list[str] = []
    ranks = sorted(set(ranks))
    i = 0
    while i < len(ranks):
        j = i
        while j + 1 < len(ranks) and ranks[j + 1] == ranks[j] + 1:
            j += 1
        out.append(str(ranks[i]) if i == j else f"{ranks[i]}-{ranks[j]}")
        i = j + 1
    return ", ".join(out)


def _gpu_name(path: str, device: Any) -> str:
    return f"GPU {device} ({os.path.basename(path)})"


class Progress:
    """The time of the latest progress event (on the clock of the job) and the longest gap between two"""

    def __init__(self):
        self.latest: float | None = None
        self.gap = 0.0

    def add(self, when: Any) -> None:
        if not _number(when):
            return
        if self.latest is not None and when > self.latest:
            self.gap = max(self.gap, when - self.latest)
        self.latest = when if self.latest is None else max(self.latest, when)

    def reset(self) -> None:
        # a restart: the time between the two runs is not a gap of the training
        self.latest = None


def _is_progress(record: Any, ignore: Iterable[str] = NOT_PROGRESS) -> bool:
    if not isinstance(record, dict) or record.get("type") in ignore:
        return False
    # a log record written under another type
    return not (isinstance(record.get("level"), str) and "message" in record)


class LogErrors(Validator):
    """A log record of level error or critical, or with an exception (``attach_logging=True``, log.jsonl).

    The same error on several ranks (the first line of its message, numbers left out) is one issue: the rank where
    it happened first, the other ranks in ``ranks`` (an NCCL timeout everywhere because one rank failed). The first
    `limit` errors of each file are read."""

    name = "log-errors"

    def __init__(self, levels: Iterable[str] = ("error", "critical", "fatal"), limit: int = 20):
        self.levels = {level.lower() for level in levels}
        self.limit = limit
        self.count: dict[str, int] = {}
        # signature -> the earliest occurrence of this pass, and the ranks it happened on
        self._pending: dict[str, dict] = {}
        # a restart: the same error is reported again
        self._generation = 0

    @staticmethod
    def signature(message: str) -> str:
        return re.sub(r"0x[0-9a-fA-F]+|\d+", "#", message)[:200]

    def check(self, path, records):
        for record in records:
            if not isinstance(record, dict):
                continue
            level = str(record.get("level") or "").lower()
            if level not in self.levels and not record.get("exception"):
                continue
            n = self.count[path] = self.count.get(path, 0) + 1
            if n > self.limit:
                continue
            message = str(record.get("message") or record.get("exception") or "").strip()
            first = message.splitlines()[0] if message else "(no message)"
            rank = rank_of(path, record)
            key = f"{record.get('logger')}:{level}:{self.signature(first)}"
            pending = self._pending.get(key)
            if pending is None:
                self._pending[key] = {"record": record, "path": path, "rank": rank, "first": first, "ranks": {rank}}
                continue
            pending["ranks"].add(rank)
            when, earliest = record.get("time"), pending["record"].get("time")
            if _number(when) and (not _number(earliest) or when < earliest):
                pending.update(record=record, path=path, rank=rank, first=first)
        return ()

    def poll(self, now):
        pending, self._pending = self._pending, {}
        for key, found in pending.items():
            record, rank = found["record"], found["rank"]
            level = str(record.get("level") or "").lower()
            ranks = sorted(r for r in found["ranks"] if r is not None)
            others = [r for r in ranks if r != rank]
            where = f" (rank {rank} first, then {_ranges(others)})" if others else f" (rank {rank})" if ranks else ""
            issue = self.issue(
                f"{record.get('logger') or 'log'} {level or 'exception'}: {found['first'][:300]}{where}",
                found["path"],
                record,
                logger=record.get("logger"),
                rank=rank,
                ranks=ranks,
                exception=(record.get("exception") or "")[-2000:] or None,
            )
            # not the file: the same error of another rank, read in a later pass, is the same issue
            issue.key = f"{self.check_name}::{self._generation}:{key}"
            yield issue

    def reset(self, path):
        self.count.pop(path, None)
        self._generation += 1


class NonFinite(Validator):
    """A NaN or infinite value in the data of an event (a loss that diverged); once per event type and
    field of each file. `ignore`: event types not checked (the logs: a message may say "nan")."""

    name = "non-finite"

    def __init__(self, ignore: Iterable[str] = ("log",)):
        self.ignore = set(ignore)

    def check(self, path, records):
        for record in records:
            if not isinstance(record, dict) or record.get("type") in self.ignore:
                continue
            for field, value in _walk(record.get("data") or {}):
                if _non_finite(value):
                    kind = record.get("type")
                    yield self.issue(
                        f"{kind}.{field} is {value}",
                        path,
                        record,
                        key=f"{kind}:{field}",
                        type=kind,
                        field=field,
                        value=str(value),
                    )


class Stalled(Validator):
    """No new progress event for `after` seconds (local clock: the time since a pass last found one; keep it above
    the period of the sync), or `factor` times the longest gap between two progress events (a job writing at the end
    of each epoch), at most `longest`. The log records and the samples of the instruments are not progress: they go
    on while the training hangs. Reported again after the job makes progress again."""

    name = "stalled"

    def __init__(self, after: float = 1200.0, factor: float = 3.0, longest: float = 4 * 3600.0, ignore=NOT_PROGRESS):
        self.after = after
        self.factor = factor
        self.longest = longest
        self.ignore = frozenset(ignore)
        self.progress = Progress()
        self._new = False
        self.last: float | None = None

    def limit(self) -> float:
        return max(self.after, min(self.longest, self.factor * self.progress.gap))

    def check(self, path, records):
        for record in records:
            if _is_progress(record, self.ignore):
                self._new = True
                self.progress.add(record.get("time"))
        return ()

    def poll(self, now):
        if self._new:
            self._new = False
            self.last = now
        elif self.last is not None and now - self.last > self.limit():
            minutes = (now - self.last) / 60
            yield Issue(
                check=self.check_name,
                message=f"no training event for {minutes:.0f} min",
                severity=WARNING,
                key=f"{self.check_name}::{self.last}",
                data={"since": self.last},
            )

    def reset(self, path):
        self.progress.reset()


class GpuIdle(Validator):
    """GPUs under `load` for `after` seconds, from the "gpu" events (``instruments=["gpu"]``) and their times: every
    GPU (a job stuck: a deadlock, waiting on the other nodes), or some of them while the others work (a rank stuck,
    GPUs the job asked for and does not use). Not before a GPU was busy once: the start of a job (data preparation)
    is not a hang."""

    name = "gpu-idle"

    def __init__(self, load: float = 0.05, after: float = 600.0):
        self.load = load
        self.after = after
        # (file, device) -> the time it was last busy, first seen
        self.busy: dict[tuple[str, Any], float] = {}
        self.seen: dict[tuple[str, Any], float] = {}
        self.latest: float | None = None
        self.reported: float | None = None
        self.reported_some: frozenset | None = None

    def check(self, path, records):
        for record in records:
            if not isinstance(record, dict) or record.get("type") != "gpu":
                continue
            data, when = _data(record), record.get("time")
            load = data.get("load")
            if not _number(when) or not _number(load):
                continue
            self.latest = max(self.latest or when, when)
            device = (path, data.get("device"))
            self.seen.setdefault(device, when)
            if load > self.load:
                self.busy[device] = when
        if not self.busy or self.latest is None:
            return
        last_busy = max(self.busy.values())
        if self.latest - last_busy > self.after:
            if self.reported != last_busy:
                self.reported = last_busy
                yield self.issue(
                    f"the GPUs are idle (load <= {self.load:g}) for {(self.latest - last_busy) / 60:.0f} min",
                    path,
                    severity=WARNING,
                    key=str(last_busy),
                    since=last_busy,
                )
            return
        # some idle while the others work
        idle = {d: self.busy.get(d, self.seen[d]) for d in self.seen}
        idle = {d: since for d, since in idle.items() if self.latest - since > self.after}
        some = frozenset(idle)
        if not some:
            self.reported_some = None
        elif some != self.reported_some:
            self.reported_some = some
            names = ", ".join(_gpu_name(p, dev) for p, dev in sorted(idle, key=str))
            minutes = (self.latest - max(idle.values())) / 60
            yield self.issue(
                f"{names} idle (load <= {self.load:g}) for {minutes:.0f} min while "
                f"{len(self.seen) - len(idle)} other GPU(s) work",
                path,
                severity=WARNING,
                key=f"some:{sorted(map(str, some))}:{min(idle.values())}",
                devices=[{"file": p, "device": dev} for p, dev in sorted(idle, key=str)],
            )

    def reset(self, path):
        self.busy = {k: v for k, v in self.busy.items() if k[0] != path}
        self.seen = {k: v for k, v in self.seen.items() if k[0] != path}


class Hung(Validator):
    """The GPUs are busy (their mean load at least `load`) but no progress event came for `after` seconds, or
    `factor` times the longest gap between two (at most `longest`), on the clock of the job: a collective that
    waits forever (NCCL kernels keep the GPUs at 100% while they wait). Needs ``instruments=["gpu"]`` and progress
    events (``progress`` every few minutes for a job whose epochs are long)."""

    name = "hung"

    def __init__(self, load: float = 0.5, after: float = 1200.0, factor: float = 3.0, longest: float = 4 * 3600.0):
        self.load = load
        self.after = after
        self.factor = factor
        self.longest = longest
        self.progress = Progress()
        # (file, device) -> (time, load) of its latest sample
        self.gpus: dict[tuple[str, Any], tuple[float, float]] = {}
        self.reported: float | None = None

    def limit(self) -> float:
        return max(self.after, min(self.longest, self.factor * self.progress.gap))

    def check(self, path, records):
        for record in records:
            if not isinstance(record, dict):
                continue
            if record.get("type") == "gpu":
                data, when = _data(record), record.get("time")
                if _number(when) and _number(data.get("load")):
                    self.gpus[(path, data.get("device"))] = (when, data["load"])
            elif _is_progress(record):
                self.progress.add(record.get("time"))
        last = self.progress.latest
        if last is None or not self.gpus or self.reported == last:
            return
        latest = max(when for when, _ in self.gpus.values())
        # the samples of the last minute
        loads = [load for when, load in self.gpus.values() if latest - when <= 60]
        if latest - last > self.limit() and loads and statistics.fmean(loads) >= self.load:
            self.reported = last
            yield self.issue(
                f"the GPUs are busy (mean load {statistics.fmean(loads):.0%}) but no training event for "
                f"{(latest - last) / 60:.0f} min: probably stuck in a collective (NCCL)",
                path,
                severity=WARNING,
                key=str(last),
                since=last,
            )

    def reset(self, path):
        self.progress.reset()
        self.gpus = {k: v for k, v in self.gpus.items() if k[0] != path}


class DataLoaderBound(Validator):
    """The loop waits for its batches (``dataloader.next`` spans of TimedIterator) more than `share` of the time of
    its steps (wait and ``body``), over windows of `batches` batches: more data loader workers, a faster dataset
    (TimedDataset shows the loading of each worker). Once per task, again after it got better."""

    name = "dataloader-bound"

    def __init__(self, share: float = 0.25, batches: int = 100):
        self.share = share
        self.batches = batches
        # task -> [wait, body, batches] of the current window
        self.window: dict[str, list[float]] = {}
        self.slow: dict[str, bool] = {}

    def check(self, path, records):
        for record in records:
            if not isinstance(record, dict) or record.get("type") != "span":
                continue
            data = _data(record)
            name, seconds = data.get("name"), data.get("seconds")
            if name not in (NEXT, BODY) or not _number(seconds):
                continue
            task = str(data.get("task") or "")
            window = self.window.setdefault(task, [0.0, 0.0, 0])
            if name == NEXT:
                window[0] += seconds
            else:
                window[1] += seconds
                window[2] += 1
            if window[2] < self.batches:
                continue
            wait, body, count = window
            self.window[task] = [0.0, 0.0, 0]
            share = wait / (wait + body) if wait + body > 0 else 0.0
            slow = share > self.share
            if slow and not self.slow.get(task):
                yield self.issue(
                    f"{task or 'the loop'} waits for its data {share:.0%} of the time "
                    f"({wait:.1f} s of {wait + body:.1f} s over {count} batches)",
                    path,
                    record,
                    severity=WARNING,
                    task=task,
                    share=share,
                )
            self.slow[task] = slow


class RateDrop(Validator):
    """The throughput (``rate`` events of TimedIterator) of a window of `batches` batches (its median) under
    `1 - drop` of the best window so far; the first window is the warm up. Once until it gets back to
    `1 - drop / 2` of the best."""

    name = "rate-drop"

    def __init__(self, drop: float = 0.3, batches: int = 50):
        self.drop = drop
        self.batches = batches
        self.rates: dict[str, list[float]] = {}
        self.windows: dict[str, int] = {}
        self.best: dict[str, float] = {}
        self.dropped: dict[str, bool] = {}

    def check(self, path, records):
        for record in records:
            if not isinstance(record, dict) or record.get("type") != "rate":
                continue
            data = _data(record)
            if not _number(data.get("rate")):
                continue
            task = str(data.get("task") or "")
            rates = self.rates.setdefault(task, [])
            rates.append(data["rate"])
            if len(rates) < self.batches:
                continue
            median = statistics.median(rates)
            rates.clear()
            n = self.windows[task] = self.windows.get(task, 0) + 1
            if n == 1:
                continue
            best = self.best.get(task)
            if best is None or median > best:
                self.best[task] = best = median
            if median < (1 - self.drop) * best:
                if not self.dropped.get(task):
                    self.dropped[task] = True
                    units = data.get("units") or "items/s"
                    yield self.issue(
                        f"{task or 'the loop'} rate dropped to {median:.4g} {units} ({median / best:.0%} of the best,"
                        f" {best:.4g})",
                        path,
                        record,
                        severity=WARNING,
                        key=f"{task}:{record.get('time')}",
                        task=task,
                        rate=median,
                        best=best,
                    )
            elif median >= (1 - self.drop / 2) * best:
                self.dropped[task] = False

    def reset(self, path):
        self.rates.clear()


class Stragglers(Validator):
    """A rank that waits for its data much more than the others: its share of the time waiting for batches (the
    ``timing`` events TimedIterator writes on every rank at the end of each pass over the loader) above the median
    of the ranks by `margin`, and at least `factor` times it. The others wait for it in their collectives. Needs
    the events of every rank (``setup_events`` on each)."""

    name = "straggler"

    def __init__(self, margin: float = 0.1, factor: float = 2.0):
        self.margin = margin
        self.factor = factor
        # (task, pass) -> rank -> share waiting
        self.passes: dict[tuple[str, int], dict[int, float]] = {}
        # (file, task) -> passes read
        self.count: dict[tuple[str, str], int] = {}

    def check(self, path, records):
        for record in records:
            if not isinstance(record, dict) or record.get("type") != "timing":
                continue
            data = _data(record)
            wait, elapsed = data.get("wait"), data.get("elapsed")
            if not _number(wait) or not _number(elapsed) or elapsed <= 0:
                continue
            task = str(data.get("task") or "")
            rank = rank_of(path, record)
            if rank is None:
                continue
            n = self.count[(path, task)] = self.count.get((path, task), 0) + 1
            self.passes.setdefault((task, n), {})[rank] = wait / elapsed
        return ()

    def poll(self, now):
        for (task, n), shares in self.passes.items():
            if len(shares) < 2:
                continue
            median = statistics.median(shares.values())
            for rank, share in sorted(shares.items()):
                if share - median > self.margin and share >= self.factor * median:
                    yield Issue(
                        check=self.check_name,
                        message=f"rank {rank} waits for its data {share:.0%} of the time ({task or 'loop'} pass {n}; "
                        f"median of the {len(shares)} ranks {median:.0%}): the others wait for it",
                        severity=WARNING,
                        key=f"{self.check_name}::{task}:{rank}",
                        data={"rank": rank, "task": task, "pass": n, "share": share, "median": median},
                    )

    def reset(self, path):
        self.count = {k: v for k, v in self.count.items() if k[0] != path}


class GpuImbalance(Validator):
    """GPUs that work unevenly: the mean loads over the last `window` seconds of the GPUs, one at least `gap` under
    the busiest (the idle ones are `gpu-idle`'s); once per set of GPUs."""

    name = "gpu-imbalance"

    def __init__(self, gap: float = 0.4, window: float = 300.0, idle: float = 0.05):
        self.gap = gap
        self.window = window
        self.idle = idle
        # (file, device) -> [(time, load)]
        self.samples: dict[tuple[str, Any], list[tuple[float, float]]] = {}
        self.reported: frozenset | None = None

    def check(self, path, records):
        latest = None
        for record in records:
            if not isinstance(record, dict) or record.get("type") != "gpu":
                continue
            data, when = _data(record), record.get("time")
            if _number(when) and _number(data.get("load")):
                self.samples.setdefault((path, data.get("device")), []).append((when, data["load"]))
                latest = when if latest is None else max(latest, when)
        if latest is None or len(self.samples) < 2:
            return
        means = {}
        for device, samples in self.samples.items():
            samples[:] = [s for s in samples if latest - s[0] <= self.window]
            if samples and latest - samples[0][0] >= self.window / 2:
                means[device] = statistics.fmean(load for _, load in samples)
        if len(means) < 2:
            return
        top = max(means.values())
        low = {d: m for d, m in means.items() if top - m >= self.gap and m > self.idle}
        key = frozenset(low)
        if not low:
            self.reported = None
        elif key != self.reported:
            self.reported = key
            names = ", ".join(f"{_gpu_name(p, dev)} {means[(p, dev)]:.0%}" for p, dev in sorted(low, key=str))
            yield self.issue(
                f"uneven GPUs: {names} while the busiest is at {top:.0%}",
                path,
                severity=WARNING,
                key=f"{sorted(map(str, key))}:{latest}",
                devices=[{"file": p, "device": dev, "load": means[(p, dev)]} for p, dev in sorted(low, key=str)],
            )


class GpuLimits(Validator):
    """A GPU whose memory is at least `memory` full (an out of memory error coming, or the allocator thrashing),
    or at `temperature` °C or more (it throttles); once per GPU and kind."""

    name = "gpu-limits"

    def __init__(self, memory: float = 0.98, temperature: float = 87.0):
        self.memory = memory
        self.temperature = temperature

    def check(self, path, records):
        for record in records:
            if not isinstance(record, dict) or record.get("type") != "gpu":
                continue
            data = _data(record)
            device = data.get("device")
            used, total, temperature = data.get("memory_used"), data.get("memory_total"), data.get("temperature")
            if _number(used) and _number(total) and total > 0 and used / total >= self.memory:
                yield self.issue(
                    f"{_gpu_name(path, device)} memory {used / total:.0%} full ({used:.0f} of {total:.0f} MB)",
                    path,
                    record,
                    severity=WARNING,
                    key=f"memory:{device}",
                    device=device,
                )
            if _number(temperature) and temperature >= self.temperature:
                yield self.issue(
                    f"{_gpu_name(path, device)} at {temperature:.0f} °C: it may throttle",
                    path,
                    record,
                    severity=WARNING,
                    key=f"temperature:{device}",
                    device=device,
                )


class Restarts(Validator):
    """The run starts over: its files rewritten, or the ``step`` of an event going back (a requeued job resuming
    from an older checkpoint). Reported when the step goes back to where the run began (the progress is lost: no
    checkpoint was resumed), and when the run started over `limit` times."""

    name = "restarts"

    def __init__(self, limit: int = 3):
        self.limit = limit
        self.restarts = 0
        self._rewritten = False
        # (file, type) -> (first step, last step)
        self.steps: dict[tuple[str, Any], tuple[float, float]] = {}

    def check(self, path, records):
        for record in records:
            if not _is_progress(record):
                continue
            step = _data(record).get("step")
            if not _number(step):
                continue
            key = (path, record.get("type"))
            first, last = self.steps.get(key, (step, step))
            if step < last:
                self.restarts += 1
                if step <= first and last > first:
                    yield self.issue(
                        f"{record.get('type')} step went back from {last:g} to {step:g}: the run started over "
                        "without its checkpoint",
                        path,
                        record,
                        severity=WARNING,
                        key=f"scratch:{record.get('type')}:{record.get('time')}",
                        type=record.get("type"),
                    )
                yield from self._too_many(path, record)
            self.steps[key] = (first, step)

    def _too_many(self, path, record=None):
        if self.restarts >= self.limit:
            yield self.issue(
                f"the run started over {self.restarts} times",
                path,
                record,
                severity=WARNING,
                key=f"count:{self.restarts}",
                restarts=self.restarts,
            )

    def reset(self, path):
        self._rewritten = True
        self.steps = {k: v for k, v in self.steps.items() if k[0] != path}

    def poll(self, now):
        # the files of one restart are rewritten in the same pass: one restart
        if self._rewritten:
            self._rewritten = False
            self.restarts += 1
            yield from self._too_many(None)


BUILTIN = [
    LogErrors,
    NonFinite,
    Stalled,
    GpuIdle,
    Hung,
    DataLoaderBound,
    RateDrop,
    Stragglers,
    GpuImbalance,
    GpuLimits,
    Restarts,
]

__all__ = [
    "BUILTIN",
    "INSTRUMENT_TYPES",
    "NOT_PROGRESS",
    "DataLoaderBound",
    "GpuIdle",
    "GpuImbalance",
    "GpuLimits",
    "Hung",
    "LogErrors",
    "NonFinite",
    "Progress",
    "RateDrop",
    "Restarts",
    "Stalled",
    "Stragglers",
]
