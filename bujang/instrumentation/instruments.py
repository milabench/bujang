"""The voir instruments, their samples written as events: `setup_jsonl()` starts them (the GPU one by default).

One line per sample (per device for the GPUs), in the file of `event()`. ``sampled`` is the time of the
sample, the same for all its devices::

    {"time": ..., "type": "gpu", "data": {"sampled": ..., "device": 0, "load": 0.93, "memory_used": 4096.0,
     "memory_total": 81920.0, "temperature": 41.0, "power": 312.5}}

voir is optional (``pip install "bujang[instrumentation]"``): without it nothing is sampled.
"""

from __future__ import annotations

import atexit
import logging
import os
import socket
import threading
import time
from collections.abc import Callable, Iterable

log = logging.getLogger("bujang.instrumentation")

DEFAULT = ("gpu",)


def _gpu() -> Callable[[], list[dict]]:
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


def _cpu() -> Callable[[], list[dict]]:
    from voir.instruments.cpu import cpu_monitor

    sample = cpu_monitor()

    def rows():
        values = sample()
        used, total = values["memory"]
        return [{"load": values["load"] / 100, "memory_used": used, "memory_total": total}]

    return rows


def _io() -> Callable[[], list[dict]]:
    from voir.instruments.io import io_monitor

    sample = io_monitor()
    return lambda: [sample()]


def _network() -> Callable[[], list[dict]]:
    from voir.instruments.network import network_monitor

    sample = network_monitor()
    return lambda: [sample()]


# the event of each instrument, and what makes its sampling function
INSTRUMENTS: dict[str, Callable[[], Callable[[], list[dict]]]] = {
    "gpu": _gpu,
    "cpu": _cpu,
    "io": _io,
    "network": _network,
}


class Sampler(threading.Thread):
    """Writes a sample of each instrument every `interval` seconds"""

    def __init__(self, samples: dict[str, Callable[[], list[dict]]], interval: float, push: Callable):
        super().__init__(daemon=True, name="bujang-instruments")
        self.samples = dict(samples)
        self.interval = interval
        self.push = push
        self.host = socket.gethostname().split(".")[0]
        self._stopped = threading.Event()

    def run(self):
        while True:
            for name, sample in list(self.samples.items()):
                now = round(time.time(), 6)
                try:
                    for row in sample():
                        self.push(name, {"sampled": now, "host": self.host, **row})
                except Exception as exc:  # never the training's problem
                    log.warning("the %s instrument stops: %s", name, exc)
                    del self.samples[name]
            if not self.samples or self._stopped.wait(self.interval):
                return

    def stop(self):
        self._stopped.set()
        if self.is_alive():
            self.join(timeout=5)


_sampler: Sampler | None = None


def start(names: Iterable[str] = DEFAULT, interval: float = 1.0) -> Sampler | None:
    """Sample the instruments `names` every `interval` seconds, until `stop()` or the end of the process.

    They replace the ones running. None when there is nothing to sample: no voir, no GPU, or not the
    first process of the node (they describe the whole node).
    """
    global _sampler
    names = list(names)
    unknown = sorted(set(names) - set(INSTRUMENTS))
    if unknown:
        raise ValueError(f"unknown instruments {unknown}: one of {', '.join(INSTRUMENTS)}")
    stop()
    if not names or os.environ.get("LOCAL_RANK", os.environ.get("SLURM_LOCALID", "0")) != "0":
        return None
    samples = {}
    for name in names:
        try:
            samples[name] = INSTRUMENTS[name]()
        except ImportError as exc:
            log.info('no %s instrument: %s (pip install "bujang[instrumentation]")', name, exc)
        except Exception as exc:
            log.info("no %s instrument: %s", name, exc or type(exc).__name__)
    if samples:
        from .logs import event

        _sampler = Sampler(samples, interval, event)
        _sampler.start()
    return _sampler


def stop() -> None:
    """Stop the running instruments"""
    global _sampler
    if _sampler is not None:
        _sampler.stop()
        _sampler = None


atexit.register(stop)
