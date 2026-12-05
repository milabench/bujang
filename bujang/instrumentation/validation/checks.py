"""The built-in validators: errors logged, values that are not numbers, a job that stopped writing,
GPUs that do nothing."""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from . import WARNING, Issue, Validator

NON_FINITE = {"nan", "inf", "-inf", "infinity", "-infinity"}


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


class LogErrors(Validator):
    """A log record of level error or critical, or with an exception (``attach_logging=True``, log.jsonl); the first
    `limit` of each file are reported"""

    name = "log-errors"

    def __init__(self, levels: Iterable[str] = ("error", "critical", "fatal"), limit: int = 20):
        self.levels = {level.lower() for level in levels}
        self.limit = limit
        self.count: dict[str, int] = {}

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
            yield self.issue(
                f"{record.get('logger') or 'log'} {level or 'exception'}: {first[:300]}",
                path,
                record,
                key=f"{record.get('time')}:{first[:100]}",
                logger=record.get("logger"),
                exception=(record.get("exception") or "")[-2000:] or None,
            )

    def reset(self, path):
        self.count.pop(path, None)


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
    """No new event in any file for `after` seconds (local clock: the time since a pass last found new
    records; keep it above the period of the sync). Reported again after the job writes again."""

    name = "stalled"

    def __init__(self, after: float = 1200.0):
        self.after = after
        self._new = False
        self.last: float | None = None

    def check(self, path, records):
        self._new = True
        return ()

    def poll(self, now):
        if self._new:
            self._new = False
            self.last = now
        elif self.last is not None and now - self.last > self.after:
            minutes = (now - self.last) / 60
            yield Issue(
                check=self.check_name,
                message=f"no new event for {minutes:.0f} min",
                severity=WARNING,
                key=f"{self.check_name}::{self.last}",
                data={"since": self.last},
            )


class GpuIdle(Validator):
    """Every GPU under `load` for `after` seconds, from the "gpu" events (``instruments=["gpu"]``), their times:
    a job stuck (a deadlock, waiting on the other nodes). Not before a GPU was busy once: the start
    of a job (data preparation) is not a hang."""

    name = "gpu-idle"

    def __init__(self, load: float = 0.05, after: float = 600.0):
        self.load = load
        self.after = after
        # (file, device) -> time it was last busy
        self.busy: dict[tuple[str, Any], float] = {}
        self.latest: float | None = None
        self.reported: float | None = None

    def check(self, path, records):
        for record in records:
            if not isinstance(record, dict) or record.get("type") != "gpu":
                continue
            data, when = record.get("data") or {}, record.get("time")
            load = data.get("load")
            if not isinstance(when, (int, float)) or not isinstance(load, (int, float)):
                continue
            self.latest = max(self.latest or when, when)
            device = (path, data.get("device"))
            if load > self.load:
                self.busy[device] = when
        if not self.busy or self.latest is None:
            return
        last_busy = max(self.busy.values())
        if self.latest - last_busy > self.after and self.reported != last_busy:
            self.reported = last_busy
            yield self.issue(
                f"the GPUs are idle (load <= {self.load:g}) for {(self.latest - last_busy) / 60:.0f} min",
                path,
                severity=WARNING,
                key=str(last_busy),
                since=last_busy,
            )

    def reset(self, path):
        self.busy = {k: v for k, v in self.busy.items() if k[0] != path}


BUILTIN = [LogErrors, NonFinite, Stalled, GpuIdle]

__all__ = ["BUILTIN", "GpuIdle", "LogErrors", "NonFinite", "Stalled"]
