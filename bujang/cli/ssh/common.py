"""Helpers shared by the `bujang ssh` subcommands (no COMMANDS here: not a subcommand)."""

from __future__ import annotations

import functools
import sys

from ... import sshconfig as sc


def reports_errors(execute):
    """Print SshConfigError as `error: ...` and return 2 instead of a traceback"""

    @functools.wraps(execute)
    def wrapper(*args, **kwargs):
        try:
            return execute(*args, **kwargs)
        except sc.SshConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    return wrapper


def plugins(names: list[str] | None):
    """Installed plugins shipping an ssh config (all of them, or `names`)"""
    from ...server.sources import discover_plugins

    found = discover_plugins(names or None)
    if names:
        missing = set(names) - {p.name for p in found}
        if missing:
            raise sc.SshConfigError(f"plugin(s) not installed: {', '.join(sorted(missing))}")
    with_ssh = [p for p in found if p.ssh_config]
    if names:
        without = [p.name for p in found if not p.ssh_config]
        if without:
            raise sc.SshConfigError(f"plugin(s) without an ssh config: {', '.join(without)}")
    return with_ssh


def values(items: list[str]) -> dict[str, str]:
    """--set NAME=value pairs"""
    result = {}
    for item in items or []:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise sc.SshConfigError(f"--set {item}: expected NAME=value")
        result[key] = value
    return result


def read_text(path: str) -> str:
    with open(path, encoding="utf-8") as fp:
        return fp.read()


def ask(name: str, plugin: str, text: str, given: dict, old: str, interactive: bool) -> dict:
    """Values of every placeholder: --set, then the ones remembered in the file, then a prompt"""
    remembered = next((b.values for b in sc.installed(old) if b.name == name), {})
    merged = {**remembered, **given}
    missing = [p for p in sc.placeholders(text) if p not in merged]
    if missing and not interactive:
        raise sc.SshConfigError(
            f"{plugin}: no value for {', '.join(missing)}: pass --set " + " --set ".join(f"{m}=..." for m in missing)
        )
    for name_ in missing:
        while True:
            value = input(f"{plugin}: {name_} = ").strip()
            if value and " " not in value:
                merged[name_] = value
                break
            print("  one word, not empty", file=sys.stderr)
    return merged


def write(path: str, plan: sc.Plan, no_backup: bool, dry_run: bool, out) -> int:
    """Print the plan's messages and diff, back the file up, then write it (unless dry run)"""
    for message in plan.messages:
        print(message, file=out)
    for warning in plan.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if not plan.changed:
        print(f"{path}: up to date", file=out)
        return 0
    out.write(plan.diff(path))
    if dry_run:
        print("(dry run, nothing written)", file=out)
        return 0
    if not no_backup and (copy := sc.backup(path)):
        print(f"backup: {copy}", file=out)
    sc.write_config(path, plan.new)
    print(f"wrote {path}", file=out)
    return 0
