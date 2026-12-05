"""The modules of bujang.instrumentation; one writer for the events, the logs and the instruments
(setup_jsonl, read_jsonl and JsonlFormatter removed)."""

from __future__ import annotations

from ..python import manual, rename_module, replace_call, swap_import_name

SINCE = "0.1.22"

RULES = [
    *rename_module("bujang.logs", "bujang.instrumentation.logs", SINCE),
    # the submodule first: bujang.data.reader is not bujang.instrumentation.reader.reader
    *rename_module("bujang.data.reader", "bujang.instrumentation.reader.files", SINCE),
    *rename_module("bujang.data", "bujang.instrumentation.reader", SINCE),
    *rename_module("bujang.instrumentation.instruments", "bujang.instrumentation.instrument", SINCE),
    replace_call(
        "setup_jsonl() is setup_events(attach_logging=True, instruments=['gpu'])",
        SINCE,
        r"\bsetup_jsonl\(\s*\)",
        'setup_events(attach_logging=True, instruments=["gpu"])',
    ),
    # not while a setup_jsonl(...) call is left to change by hand: it still needs the import
    swap_import_name(
        "setup_jsonl",
        "setup_events",
        SINCE,
        modules=r"bujang\.instrumentation(?:\.logs)?",
        unless=r"\bsetup_jsonl\((?!\s*\))",
    ),
    manual(
        "setup_jsonl(...) with arguments",
        SINCE,
        r"\bsetup_jsonl\((?!\s*\))",
        "setup_events(attach_logging=True, instruments=[...], interval=...); a log file of your own: "
        "event_writer(path=..., files={}, attach_logging=<logger>); level=, propagate= go to writer.attach_logging",
    ),
    manual(
        "read_jsonl",
        SINCE,
        r"\bread_jsonl\b",
        "list(JSONL.records(path)) (from bujang.instrumentation.reader.jsonl import JSONL), or "
        "JsonlTail(path).read() for what was added since the last read",
    ),
    manual(
        "JsonlFormatter",
        SINCE,
        r"\bJsonlFormatter\b",
        "a writer with attach_logging (event_writer(path=..., files={}, attach_logging=<logger>)); "
        "the line of a record: bujang.instrumentation.writer.record_line(record)",
    ),
]
