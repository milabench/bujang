"""JSON lines: the default processor, and the template of a new one.

A file of records is a `RecordProcessor` subclass with a `name`, the `suffixes` of its files and
`records(path)`; copy this module (`bujang/instrumentation/reader/csv.py` is another example) and give the class from
`Plugin.data_processors()`. Override `match(path)` when the file name is not enough (a folder layout,
the first record: `self.first(path)`), `unwrap(record)` when the records are not in the generic shape,
`role(event, row)` to plot or log other events. A file that is not made of records (a database, a
binary format) subclasses `DataProcessor` and gives `read(path)`, the (event, row) pairs, itself.

`records` yields one Python value per record, in order; the generic `unwrap` takes the dicts and skips
the rest, so a processor that yields dicts works with the job pages as is. Keep it lazy (a file can be
large) and skip what cannot be read rather than raise: a job may still be writing the file, its last
record cut in half. An OSError is reported as the file's error, any other exception skips the file
with a warning.
"""

from __future__ import annotations

import json

from .base import RecordProcessor


class JsonlProcessor(RecordProcessor):
    """One JSON value per line; the lines that are not JSON are skipped"""

    # shown with each file (GET /jobs/<id>/data "processor"); part of the schema cache key
    name = "jsonl"
    # the files it takes: RecordProcessor.match() compares the file name with these
    suffixes = (".jsonl", ".ndjson", ".data")

    def records(self, path):
        with open(path, encoding="utf-8", errors="replace") as fp:
            for line in fp:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except ValueError:  # not JSON, or a line the job has not finished writing
                    continue


JSONL = JsonlProcessor()
