"""Rules for Python code (and the code blocks of Markdown / reST): renamed modules, calls, imported names.

Each helper returns the rules of one change; a version module (`bujang.migrate.versions`) lists them.
"""

from __future__ import annotations

import re

from .base import Rule

SUFFIXES = frozenset({".py", ".md", ".rst", ".ipynb"})


def rename_module(old: str, new: str, since: str) -> list[Rule]:
    """The module `old` is `new`: ``import old``, ``old.name``, ``from old import x``, ``from parent import
    leaf`` (``as leaf`` added when the leaf changes, the user's ``as`` kept). A submodule renamed apart
    goes before its package in the version's list."""
    old_parent, _, old_leaf = old.rpartition(".")
    new_parent, _, new_leaf = new.rpartition(".")
    rules = [
        Rule(
            f"{old} is {new}",
            since,
            re.compile(rf"(?<![\w.]){re.escape(old)}\b"),
            new,
            suffixes=SUFFIXES,
        )
    ]
    if old_parent:
        alias = "" if new_leaf == old_leaf else f" as {old_leaf}"
        head = rf"\bfrom[ \t]+{re.escape(old_parent)}[ \t]+import[ \t]+{re.escape(old_leaf)}\b"
        rules += [
            Rule(
                f"from {old_parent} import {old_leaf}",
                since,
                re.compile(rf"{head}(?![ \t]+as\b)"),
                f"from {new_parent} import {new_leaf}{alias}",
                suffixes=SUFFIXES,
            ),
            Rule(
                f"from {old_parent} import {old_leaf} as X",
                since,
                re.compile(rf"{head}([ \t]+as\b)"),
                rf"from {new_parent} import {new_leaf}\1",
                suffixes=SUFFIXES,
            ),
        ]
    return rules


def replace_call(name: str, since: str, call: str, replacement: str) -> Rule:
    """A call written exactly as the regex `call` (``setup_jsonl\\(\\s*\\)``) is `replacement`"""
    return Rule(name, since, re.compile(call), replacement, suffixes=SUFFIXES)


def swap_import_name(old: str, new: str, since: str, modules: str, unless: str | None = None) -> Rule:
    """``from <modules> import a, old`` imports `new` instead (once); `modules` is a regex of the module
    names. `unless`: a regex of the whole file that keeps the import (a use of `old` left by hand)."""

    def swap(m: re.Match) -> str:
        head, names = m.group(1), m.group(2)
        if not re.search(rf"\b{re.escape(old)}\b", names) or (unless and re.search(unless, m.string)):
            return m.group(0)
        parens = names.strip().startswith("(")
        out: list[str] = []
        for item in (n.strip() for n in names.strip().strip("()").split(",")):
            item = new if item == old else item
            if item and item not in out:
                out.append(item)
        joined = ", ".join(out)
        return f"{head}({joined})" if parens else f"{head}{joined}"

    return Rule(
        f"import {new} instead of {old}",
        since,
        re.compile(rf"^([ \t]*from[ \t]+(?:{modules})[ \t]+import[ \t]+)(.+)$", re.MULTILINE),
        swap,
        suffixes=SUFFIXES,
    )


def manual(name: str, since: str, pattern: str, hint: str) -> Rule:
    """A change made by hand: the lines matching `pattern`, and what to write instead"""
    return Rule(name, since, re.compile(pattern), hint=hint, suffixes=SUFFIXES)


__all__ = ["SUFFIXES", "manual", "rename_module", "replace_call", "swap_import_name"]
