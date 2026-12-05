"""The "gpu" instrument: one row per device (load 0 to 1, memory in MB, temperature, power in W).

voir is optional (``pip install "bujang[instrumentation]"``): an ImportError leaves the instrument out.
"""

from __future__ import annotations

from collections.abc import Callable


def instrument() -> Callable[[], list[dict]]:
    """The function giving a sample (its rows); raises when it cannot sample here"""
    from voir.instruments.gpu import gpu_monitor, select_backend

    backend = select_backend(None, force=True)
    if backend.arch == "cpu":
        raise RuntimeError("no GPU")
    sample = gpu_monitor()

    def rows():
        return [
            {
                "device": device,
                "load": gpu["load"],
                "memory_used": gpu["memory"][0],
                "memory_total": gpu["memory"][1],
                "temperature": gpu["temperature"],
                "power": gpu["power"],
            }
            for device, gpu in sample().items()
        ]

    return rows
