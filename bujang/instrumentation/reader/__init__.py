"""Reading the data files of the jobs, the mirror of `bujang.instrumentation.writer`: one module per format.

* `base`: `DataProcessor` (which files it reads, their rows, the role of each event) and
  `RecordProcessor` (a file of records, made rows by the generic rules).
* `jsonl`: `JsonlProcessor`, the default one and the template of a new one.
* `csv`: `CsvProcessor`, off by default.
* `files`: listing the data files of a job, their schema and their rows (the job pages' plots and log view).
* `tail`: `JsonlTail` / `FolderTail`, the records added since the last read (a job's synced files,
  read as they grow, by `bujang.instrumentation.validation`).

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
from .files import SchemaCache, is_data_file, list_files, processor_for, project, rows, scan, select
from .jsonl import JSONL, JsonlProcessor
from .tail import FolderTail, JsonlTail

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
    "FolderTail",
    "JsonlProcessor",
    "JsonlTail",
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
