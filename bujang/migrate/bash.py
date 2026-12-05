"""Rules for job scripts (and any text that names the job environment: Python reading os.environ, YAML,
docs): renamed environment variables, lines to delete.

Each helper returns the rules of one change; a version module (`bujang.migrate.versions`) lists them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from .base import Rule


def rename_env(names: Iterable[str], old_prefix: str, new_prefix: str, since: str) -> Rule:
    """``$OLD_PREFIX<name>`` is ``$NEW_PREFIX<name>``, for each of `names` (whole words: ``JR_JOB_IDS`` is
    not ``JR_JOB_ID``), in every text file"""
    alternatives = "|".join(re.escape(n) for n in names)
    return Rule(
        f"{old_prefix}* names are {new_prefix}* names",
        since,
        re.compile(rf"\b{re.escape(old_prefix)}({alternatives})\b"),
        rf"{new_prefix}\1",
    )


def drop_line(name: str, since: str, line: str) -> Rule:
    """Delete the lines matching `line` (a regex of the line, without its end)"""
    return Rule(name, since, re.compile(rf"^[ \t]*{line}[ \t]*\r?\n", re.MULTILINE), "")


__all__ = ["drop_line", "rename_env"]
