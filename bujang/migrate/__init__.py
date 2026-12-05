"""Rewrite code and job scripts written for an older bujang: ``bujang migrate code <paths>``.

* `base`: the engine (`Rule`, `migrate_text` for one file, `migrate` for files and folders)
* `python`: the helpers of the rules for Python code (renamed modules, calls, imported names)
* `bash`: the helpers of the rules for job scripts (renamed environment variables, lines to delete)
* `versions`: the rules of each version (``v0_1_25.py``), and `versions.unreleased` for the version in development

Standard library only.
"""

from __future__ import annotations

from collections.abc import Iterable

from . import base
from .base import UNRELEASED, FileResult, Finding, Rule, files, select, version_key
from .versions import VERSIONS, all_rules

RULES: list[Rule] = all_rules()


def migrate_text(text: str, path: str = "", rules: Iterable[Rule] | None = None) -> FileResult:
    """`text` (of the file `path`, its suffix picks the rules) migrated by `rules` (all of them)"""
    return base.migrate_text(text, path, RULES if rules is None else rules)


def migrate(paths: Iterable[str], *, since: str | None = None, write: bool = False) -> list[FileResult]:
    """The files of `paths` the rules of the versions after `since` touch; rewritten when `write`"""
    return base.migrate(paths, select(RULES, since), write=write)


__all__ = [
    "UNRELEASED",
    "RULES",
    "VERSIONS",
    "FileResult",
    "Finding",
    "Rule",
    "files",
    "migrate",
    "migrate_text",
    "select",
    "version_key",
]
