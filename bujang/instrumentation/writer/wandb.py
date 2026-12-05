"""The "wandb" event backend: ``event_writer("wandb", project="mnist")`` or ``BUJANG_EVENT_BACKEND=wandb``.

An event ``("train", {"epoch": 1, "loss": 0.42})`` is ``wandb.log({"train/epoch": 1, "train/loss": 0.42})``:
the type is the section of the wandb page, nested values are joined with "." (``gpu/memory.used``).
The `static` values (rank, host) go to the run's config, not to every step. The log records
(`attach_logging`) are not sent: wandb keeps the output of the job itself. wandb steps are left to
wandb (the events of different types do not share a step); a ``step`` value is logged as a metric.

Needs wandb in the job's environment (``pip install wandb``); bujang does not install it.
"""

from __future__ import annotations

import threading
from typing import Any

from .base import EventWriter, clean, is_log


def flatten(data: dict[str, Any], prefix: str = "", sep: str = ".") -> dict[str, Any]:
    """``{"a": {"b": 1}}`` -> ``{"a.b": 1}``"""
    out: dict[str, Any] = {}
    for key, value in data.items():
        name = f"{prefix}{sep}{key}" if prefix else str(key)
        if isinstance(value, dict):
            out.update(flatten(value, name, sep))
        else:
            out[name] = value
    return out


class WandbWriter(EventWriter):
    """Events logged to a wandb run.

    `run`: a run already started (``wandb.init()``), else the current one (``wandb.run``), else one
    started with `init` (``project``, ``name``, ``config``, ... as keywords) and finished by `close()`.
    `path`, `files`: not used (those of the jsonl backend, when both are used).
    """

    def __init__(
        self,
        *,
        static: dict[str, Any] | None = None,
        run: Any = None,
        path: Any = None,
        files: Any = None,
        **init: Any,
    ):
        super().__init__(static=None)
        import wandb

        self._own = False
        if run is None:
            run = wandb.run
        if run is None:
            run = wandb.init(**init)
            self._own = True
        self.run = run
        self._lock = threading.Lock()
        if static:
            self.run.config.update(clean(dict(static)), allow_val_change=True)

    def write(self, line: dict[str, Any]) -> None:
        if is_log(line):
            return
        values = flatten(clean(line.get("data") or {}))
        if not values:
            return
        type_ = line.get("type") or "event"
        with self._lock:
            self.run.log({f"{type_}/{key}": value for key, value in values.items()})

    def close(self) -> None:
        super().close()
        with self._lock:
            if self._own and self.run is not None:
                self.run.finish()
                self.run = None
