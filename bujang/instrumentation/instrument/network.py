"""The "network" instrument: the bytes and packets sent and received by the node, errors and drops (totals since boot).

voir is optional (``pip install "bujang[instrumentation]"``): an ImportError leaves the instrument out.
"""

from __future__ import annotations

from collections.abc import Callable


def instrument() -> Callable[[], list[dict]]:
    """The function giving a sample (its rows); raises when it cannot sample here"""
    from voir.instruments.network import network_monitor

    sample = network_monitor()
    return lambda: [sample()]
