"""The engine of `bujang migrate`: a `Rule` rewrites (or points at) what code written for an older bujang
has, `migrate_text` applies rules to one file, `migrate` to files and folders.

The rules are made with the helpers of `bujang.migrate.python` and `bujang.migrate.bash`, and kept per
version in `bujang.migrate.versions`. Standard library only.
"""

from __future__ import annotations

import difflib
import os
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

TEXT_SUFFIXES = frozenset(
    {".py", ".sh", ".bash", ".sbatch", ".slurm", ".md", ".rst", ".txt", ".yaml", ".yml", ".json", ".toml", ".cfg"}
)
SKIP_DIRS = frozenset({".git", ".hg", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".ruff_cache"})
# the version of the rules not released yet (`bujang.migrate.versions.unreleased`): after every released one
UNRELEASED = "unreleased"


def version_key(version: str) -> tuple[float, ...]:
    if version == UNRELEASED:
        return (float("inf"),)
    return tuple(float(p) for p in re.findall(r"\d+", version))


@dataclass(frozen=True)
class Rule:
    """A change of bujang: `since` the version that made it, `pattern` what the older code has.

    Automatic when `replacement` is given (a string with ``\\1`` groups, or a function of the match);
    manual otherwise (`hint` says what to write instead). `suffixes`: the files it applies to (every text
    file when empty)."""

    name: str
    since: str
    pattern: re.Pattern
    replacement: str | Callable[[re.Match], str] | None = None
    hint: str = ""
    suffixes: frozenset[str] = field(default_factory=frozenset)

    @property
    def automatic(self) -> bool:
        return self.replacement is not None

    def applies(self, path: str) -> bool:
        return not self.suffixes or os.path.splitext(path)[1] in self.suffixes


@dataclass
class Finding:
    rule: Rule
    line: int
    text: str


@dataclass
class FileResult:
    path: str
    old: str
    new: str
    applied: list[Finding] = field(default_factory=list)
    manual: list[Finding] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.new != self.old

    def diff(self) -> str:
        return "".join(
            difflib.unified_diff(
                self.old.splitlines(keepends=True), self.new.splitlines(keepends=True), self.path, self.path
            )
        )


def _line_of(text: str, offset: int) -> tuple[int, str]:
    start = text.rfind("\n", 0, offset) + 1
    end = text.find("\n", offset)
    return text.count("\n", 0, offset) + 1, text[start : end if end >= 0 else len(text)].strip()


def select(rules: Iterable[Rule], since: str | None = None) -> list[Rule]:
    """The rules of the versions after `since` (the version the code was written for), all when None"""
    if since is None:
        return list(rules)
    return [r for r in rules if version_key(r.since) > version_key(since)]


def migrate_text(text: str, path: str, rules: Iterable[Rule]) -> FileResult:
    """`text` with the automatic rules applied, in order, and the lines the manual ones point at (in `text`:
    the file as it is). `applied`: one Finding per change, its line in the text the rule was applied to."""
    result = FileResult(path, text, text)
    for rule in rules:
        if not rule.applies(path):
            continue
        if not rule.automatic:
            for m in rule.pattern.finditer(text):
                result.manual.append(Finding(rule, *_line_of(text, m.start())))
            continue
        before = result.new

        def replace(m: re.Match, rule=rule, before=before) -> str:
            out = rule.replacement(m) if callable(rule.replacement) else m.expand(rule.replacement)
            if out != m.group(0):
                result.applied.append(Finding(rule, *_line_of(before, m.start())))
            return out

        result.new = rule.pattern.sub(replace, before)
    return result


def is_text_file(path: str) -> bool:
    if os.path.splitext(path)[1] in TEXT_SUFFIXES:
        return True
    try:
        with open(path, "rb") as fp:
            return fp.read(2) == b"#!"
    except OSError:
        return False


def files(paths: Iterable[str]) -> Iterator[str]:
    """The text files of `paths` (files, or folders walked; `SKIP_DIRS` and hidden folders left out)"""
    for path in paths:
        path = os.path.expanduser(path)
        if os.path.isfile(path):
            yield path
            continue
        for root, dirs, names in os.walk(path):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
            for name in sorted(names):
                full = os.path.join(root, name)
                if not os.path.islink(full) and is_text_file(full):
                    yield full


def migrate(paths: Iterable[str], rules: Iterable[Rule], *, write: bool = False) -> list[FileResult]:
    """The files of `paths` that a rule touches; rewritten when `write`"""
    rules = list(rules)
    out = []
    for path in files(paths):
        try:
            with open(path, encoding="utf-8") as fp:
                text = fp.read()
        except (OSError, UnicodeDecodeError):
            continue
        result = migrate_text(text, path, rules)
        if not result.changed and not result.manual:
            continue
        if write and result.changed:
            with open(path, "w", encoding="utf-8") as fp:
                fp.write(result.new)
        out.append(result)
    return out
