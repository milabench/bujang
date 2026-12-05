"""The "io" instrument: the disk reads and writes of the node since the start (counts, bytes, times in ms).

voir is optional (``pip install "bujang[instrumentation]"``): an ImportError leaves the instrument out.
"""

from __future__ import annotations

from collections.abc import Callable


def instrument() -> Callable[[], list[dict]]:
    """The function giving a sample (its rows); raises when it cannot sample here"""
    from voir.instruments.io import io_monitor

    sample = io_monitor()
    return lambda: [sample()]
