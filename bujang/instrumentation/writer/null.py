"""The "null" event backend: the events go nowhere (a process that writes nothing, a dry run)."""

from __future__ import annotations

from typing import Any

from .base import EventWriter


class NullWriter(EventWriter):
    """Drops the events; the log records and the instruments attached to it are not written either"""

    def write(self, line: dict[str, Any]) -> None:
        pass


__all__ = ["NullWriter"]
