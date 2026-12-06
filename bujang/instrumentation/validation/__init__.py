"""Checks of a job's JSON lines files while it runs: early signs of a failure, found by scripts, not by
an LLM (errors logged, NaN losses, a job that stopped writing, idle GPUs).

A `Validator` reads the records of the files it `match()`-es as they arrive (`check(path, records)`,
called with the new records only, `bujang.instrumentation.reader.tail`), and `poll(now)` after each pass for
what depends on time; both give `Issue`-s. `Validation(folder)` runs validators over the files of a
folder, each pass reading only what was added (the folder is synced from the cluster), and returns
the issues not reported before::

    from bujang.instrumentation.validation import Validation

    validation = Validation("~/.cache/bujang/jobs/123/output")
    for issue in validation.run():               # call again after the next sync
        print(issue.severity, issue.check, issue.message)

or from a shell (``--watch 60 --exit-on error``: read again every minute, exit 1 at the first error,
the wake up condition of an agent waiting on the job)::

    python -m bujang.instrumentation.validation ~/.cache/bujang/jobs/123/output

The built-in validators are in `checks` (`BUILTIN`). A plugin adds its own with `Plugin.validators()`
(`bujang.plugin`): `Validator` subclasses, or configured objects (copied for each folder: a validator
keeps state about one job). Write one::

    class LossDiverges(Validator):
        name = "loss-diverges"

        def __init__(self, limit=1e3):
            self.limit = limit

        def check(self, path, records):
            for record in records:
                loss = (record.get("data") or {}).get("loss")
                if isinstance(loss, (int, float)) and loss > self.limit:
                    yield self.issue(f"loss {loss} > {self.limit}", path, record, key="once")

Standard library only, like the rest of `bujang.instrumentation`.
"""

from __future__ import annotations

import copy
import fnmatch
import os
import re
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

from ..reader.tail import FolderTail

ERROR = "error"
WARNING = "warning"
SEVERITIES = (WARNING, ERROR)


@dataclass
class Issue:
    """Something a validator found. `key`: the same key is reported once (per `Validation`)."""

    check: str
    message: str
    severity: str = ERROR
    file: str | None = None
    # time of the record (epoch seconds), when it comes from one
    time: float | None = None
    key: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def __str__(self) -> str:
        where = f" ({self.file})" if self.file else ""
        return f"[{self.severity}] {self.check}: {self.message}{where}"


# data.3.jsonl, log.12.ndjson: the rank `default_path` adds with several processes
_RANK_FILE = re.compile(r"\.(\d+)\.(?:jsonl|ndjson)$")


def rank_of(path: str | None, record: Any = None) -> int | None:
    """The rank of the process that wrote `record` of `path`: ``data.rank`` (``static={"rank": rank}``), else
    the rank in the file name (``data.3.jsonl``), else None (one process)"""
    data = record.get("data") if isinstance(record, dict) else None
    value = data.get("rank") if isinstance(data, dict) else None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    found = _RANK_FILE.search(os.path.basename(path or ""))
    return int(found.group(1)) if found else None


class Validator:
    """Base class of the checks (see the module). One object per job folder: it may keep state."""

    # its name in the issues (the class name when empty)
    name: str = ""
    # the files it reads, file name patterns
    patterns: tuple[str, ...] = ("*.jsonl", "*.ndjson")

    def match(self, path: str) -> bool:
        """Whether it reads `path` (relative to the folder)"""
        return any(fnmatch.fnmatch(os.path.basename(path), p) for p in self.patterns)

    def check(self, path: str, records: list[Any]) -> Iterable[Issue]:
        """The issues of the new `records` of `path`"""
        return ()

    def poll(self, now: float) -> Iterable[Issue]:
        """The issues that depend on time, after each pass (`now`: the local clock)"""
        return ()

    def reset(self, path: str) -> None:
        """`path` started over (rewritten, the job restarted): forget what was read of it"""

    @property
    def check_name(self) -> str:
        return self.name or type(self).__name__

    def issue(
        self,
        message: str,
        path: str | None = None,
        record: Any = None,
        *,
        severity: str = ERROR,
        key: str | None = None,
        **data: Any,
    ) -> Issue:
        """An Issue of this check; `key` is prefixed with the check name and the file"""
        when = record.get("time") if isinstance(record, dict) else None
        if key is None:
            key = f"{when}:{message}"
        return Issue(
            check=self.check_name,
            message=message,
            severity=severity,
            file=path,
            time=when if isinstance(when, (int, float)) else None,
            key=f"{self.check_name}:{path or ''}:{key}",
            data=data,
        )


def instantiate(validators: Iterable[Any]) -> list[Validator]:
    """Validators for one folder: the classes (and factories) called, the objects copied"""
    out = []
    for item in validators:
        if isinstance(item, Validator):
            out.append(copy.deepcopy(item))
        elif callable(item):
            obj = item()
            if not isinstance(obj, Validator):
                raise TypeError(f"{item!r} gave {obj!r}, not a Validator")
            out.append(obj)
        else:
            raise TypeError(f"{item!r} is not a Validator")
    return out


def default_validators() -> list[type[Validator]]:
    """The built-in validators"""
    from .checks import BUILTIN

    return list(BUILTIN)


class Validation:
    """Validators run over the JSON lines files of `folder`, incrementally (see the module).

    `validators`: Validator classes or objects, None for the built-in ones. `patterns`: the files read.
    """

    def __init__(
        self,
        folder: str | os.PathLike,
        validators: Iterable[Any] | None = None,
        *,
        patterns: Iterable[str] = ("*.jsonl", "*.ndjson"),
    ):
        self.folder = os.path.expanduser(os.fspath(folder))
        self.validators = instantiate(default_validators() if validators is None else validators)
        self.tail = FolderTail(self.folder, patterns)
        # every issue reported, in order; the keys seen
        self.issues: list[Issue] = []
        self._keys: set[str] = set()
        # a validator that raises is reported once, and skipped from then on
        self.broken: dict[str, str] = {}

    def run(self, now: float | None = None) -> list[Issue]:
        """Read what was added to the files, and return the issues not reported before"""
        new: list[Issue] = []
        for path, (records, restarted) in self.tail.read().items():
            for validator in self._active():
                if not validator.match(path):
                    continue
                self._call(validator, new, "reset", path) if restarted else None
                if records:
                    self._call(validator, new, "check", path, records)
        now = time.time() if now is None else now
        for validator in self._active():
            self._call(validator, new, "poll", now)
        return new

    def _active(self) -> list[Validator]:
        return [v for v in self.validators if v.check_name not in self.broken]

    def _call(self, validator: Validator, new: list[Issue], method: str, *args) -> None:
        try:
            found = getattr(validator, method)(*args)
            for issue in found or ():
                if issue.key and issue.key in self._keys:
                    continue
                self._keys.add(issue.key)
                self.issues.append(issue)
                new.append(issue)
        except Exception as exc:  # a validator never stops the others
            self.broken[validator.check_name] = f"{method}: {type(exc).__name__}: {exc}"
            issue = Issue(
                check=validator.check_name,
                message=f"the validator failed ({self.broken[validator.check_name]})",
                severity=WARNING,
                key=f"broken:{validator.check_name}",
            )
            self._keys.add(issue.key)
            self.issues.append(issue)
            new.append(issue)


def validate(folder: str | os.PathLike, validators: Iterable[Any] | None = None) -> list[Issue]:
    """The issues of the files of `folder` as they are (one pass)"""
    return Validation(folder, validators).run()


__all__ = [
    "ERROR",
    "WARNING",
    "Issue",
    "Validation",
    "Validator",
    "default_validators",
    "instantiate",
    "rank_of",
    "validate",
]
