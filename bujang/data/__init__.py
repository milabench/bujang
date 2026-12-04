"""Data files of the jobs, for the job pages' plots and log view.

* `bujang.data.base`: `DataProcessor` (which files it reads, their rows, the role of each event) and
  `RecordProcessor` (a file of records, made rows by the generic rules).
* `bujang.data.jsonl`: `JsonlProcessor`, the default one and the template of a new one.
* `bujang.data.csv`: `CsvProcessor`, off by default.
* `bujang.data.reader`: listing the data files of a job, their schema and their rows.

Plugins give processors (`Plugin.data_processors()`), tried before the JSONL one. Standard library only.
"""

from .base import (
    LOG,
    METRIC,
    NO_EVENT,
    OTHER,
    OTHER_EVENTS,
    ROLES,
    DataProcessor,
    RecordProcessor,
    generic_role,
    unwrap,
)
from .csv import CsvProcessor
from .jsonl import JSONL, JsonlProcessor
from .reader import SchemaCache, is_data_file, list_files, processor_for, project, rows, scan, select

__all__ = [
    "JSONL",
    "LOG",
    "METRIC",
    "NO_EVENT",
    "OTHER",
    "OTHER_EVENTS",
    "ROLES",
    "CsvProcessor",
    "DataProcessor",
    "JsonlProcessor",
    "RecordProcessor",
    "SchemaCache",
    "generic_role",
    "is_data_file",
    "list_files",
    "processor_for",
    "project",
    "rows",
    "scan",
    "select",
    "unwrap",
]
