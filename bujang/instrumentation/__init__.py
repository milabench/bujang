"""What a job script imports: JSON lines logging, GPU monitoring, timing of the training loop.

Standard library only (``pip install --no-deps bujang``). The GPU monitoring needs voir
(``pip install "bujang[instrumentation]"``), the device timings torch; without them it does without.
"""

from .logs import EventWriter, JsonlWriter, event, event_writer, setup_events
from .reader.tail import FolderTail, JsonlTail
from .timing import TimedDataset, TimedIterator, Timer, progress

__all__ = [
    "EventWriter",
    "FolderTail",
    "JsonlTail",
    "JsonlWriter",
    "TimedDataset",
    "TimedIterator",
    "Timer",
    "event",
    "event_writer",
    "progress",
    "setup_events",
]
