"""CSV / TSV files with a header line: a processor bujang ships, off by default (a plugin gives it:
``def data_processors(self): return [CsvProcessor]``). See `bujang.instrumentation.reader.jsonl` for how
one is written."""

from __future__ import annotations

import csv

from .base import RecordProcessor


def _number(text: str):
    """A CSV cell as an int / float when it is one, else the text"""
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


class CsvProcessor(RecordProcessor):
    """A CSV file with a header line, a record (dict) per row, the numbers parsed, the empty cells
    left out. The generic `unwrap` puts every row in the event "" (a column ``type`` or ``event`` names
    it)."""

    name = "csv"
    suffixes = (".csv", ".tsv")

    def records(self, path):
        with open(path, encoding="utf-8", errors="replace", newline="") as fp:
            dialect = "excel-tab" if path.endswith(".tsv") else "excel"
            for row in csv.DictReader(fp, dialect=dialect):
                # an empty cell is no value, as a key missing from a JSON line
                yield {k: _number(v) for k, v in row.items() if k is not None and v not in (None, "")}
