"""What a job script imports: JSON lines logging, GPU monitoring, timing of the training loop.

Standard library only (``pip install --no-deps bujang``). The GPU monitoring needs voir
(``pip install "bujang[instrumentation]"``), the device timings torch; without them it does without.
"""

from .logs import JsonlWriter, event, read_jsonl, setup_events, setup_jsonl
from .timing import TimedDataset, TimedIterator

__all__ = [
    "JsonlWriter",
    "TimedDataset",
    "TimedIterator",
    "event",
    "read_jsonl",
    "setup_events",
    "setup_jsonl",
]
