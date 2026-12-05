"""The "cpu" instrument: the load of the node (0 to 1) and its memory.

voir is optional (``pip install "bujang[instrumentation]"``): an ImportError leaves the instrument out.
"""

from __future__ import annotations

from collections.abc import Callable


def instrument() -> Callable[[], list[dict]]:
    """The function giving a sample (its rows); raises when it cannot sample here"""
    from voir.instruments.cpu import cpu_monitor

    sample = cpu_monitor()

    def rows():
        values = sample()
        used, total = values["memory"]
        return [{"load": values["load"] / 100, "memory_used": used, "memory_total": total}]

    return rows
