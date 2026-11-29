"""Managed blocks of ~/.ssh/config: the ssh entries shipped by plugins, installed by `bujang ssh`.

A plugin block sits between two anchors and remembers the values of its placeholders::

    # >>> bujang:mila 0.1.0 (managed by `bujang ssh`, do not edit inside) >>>
    # bujang-vars: ALLIANCE_USER=me2 MILA_USER=me
    Host mila
        User me
    ...
    # <<< bujang:mila <<<

Everything outside the anchors is kept byte for byte (``dedupe`` excepted, which removes the
``Host`` patterns outside the blocks that shadow an alias of a block: ssh uses the first value
it finds for each option).

Placeholders are ALL_CAPS tokens with an underscore (``MILA_USER``) on the non comment lines of
the plugin file.
"""

from __future__ import annotations

import difflib
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field

PLACEHOLDER = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
_BEGIN = re.compile(r"^# >>> bujang:(?P<name>[A-Za-z0-9_.-]+)(?: (?P<version>[^ (]+))?.*>>>[ \t]*$")
_END = re.compile(r"^# <<< bujang:(?P<name>[A-Za-z0-9_.-]+) <<<[ \t]*$")
_VARS = re.compile(r"^# bujang-vars:(?P<vars>.*)$")
_HOST = re.compile(r"^(?P<indent>[ \t]*)host(?:[ \t]*=[ \t]*|[ \t]+)(?P<patterns>.*?)[ \t]*$", re.IGNORECASE)
_SECTION = re.compile(r"^[ \t]*(host|match)\b", re.IGNORECASE)
_INCLUDE = re.compile(r"^[ \t]*include\b", re.IGNORECASE)
_WILDCARD = re.compile(r"[*?!]")


class SshConfigError(Exception):
    pass


#
# Rendering
#
def _is_comment(line: str) -> bool:
    stripped = line.strip()
    return not stripped or stripped.startswith("#")


def placeholders(text: str) -> list[str]:
    """Placeholders of the non comment lines, in order of appearance"""
    found = []
    for line in text.splitlines():
        if _is_comment(line):
            continue
        for name in PLACEHOLDER.findall(line):
            if name not in found:
                found.append(name)
    return found


def render(text: str, values: dict[str, str]) -> str:
    """Fill the placeholders of the non comment lines; the ones without a value are left as they are"""
    lines = []
    for line in text.splitlines(keepends=True):
        if not _is_comment(line):
            line = PLACEHOLDER.sub(lambda m: values.get(m.group(0), m.group(0)), line)
        lines.append(line)
    return "".join(lines)


def host_aliases(text: str) -> list[str]:
    """Patterns of the Host lines without wildcards / negation"""
    aliases = []
    for line in text.splitlines():
        if (m := _HOST.match(line)) and not _is_comment(line):
            for pattern in m.group("patterns").split():
                if not _WILDCARD.search(pattern) and pattern not in aliases:
                    aliases.append(pattern)
    return aliases


def _check_value(name: str, value: str):
    if not value or re.search(r"\s", value):
        raise SshConfigError(f"{name}: the value must be one word, got {value!r}")


def make_block(name: str, version: str | None, text: str, values: dict[str, str], newline: str = "\n") -> str:
    """The anchored block of a plugin, every placeholder resolved"""
    missing = [p for p in placeholders(text) if p not in values]
    if missing:
        raise SshConfigError(f"{name}: no value for {', '.join(missing)} (--set NAME=value)")
    used = {k: v for k, v in sorted(values.items()) if k in placeholders(text)}
    for key, value in used.items():
        _check_value(key, value)

    body = render(text, used)
    head = f"# >>> bujang:{name}{' ' + version if version else ''} (managed by `bujang ssh`, do not edit inside) >>>"
    lines = [head]
    if used:
        lines.append("# bujang-vars: " + " ".join(f"{k}={v}" for k, v in used.items()))
    lines.extend(body.splitlines())
    lines.append(f"# <<< bujang:{name} <<<")
    return newline.join(lines) + newline


#
# Parsing a config file
#
@dataclass
class Block:
    name: str
    version: str | None
    start: int  # index of the begin anchor line
    end: int  # index of the end anchor line (inclusive)
    values: dict = field(default_factory=dict)


def split_lines(text: str) -> list[str]:
    return text.splitlines(keepends=True)


def find_blocks(lines: list[str]) -> list[Block]:
    blocks = []
    i = 0
    while i < len(lines):
        m = _BEGIN.match(lines[i].rstrip("\r\n"))
        if not m:
            i += 1
            continue
        name = m.group("name")
        end = None
        for j in range(i + 1, len(lines)):
            e = _END.match(lines[j].rstrip("\r\n"))
            if e and e.group("name") == name:
                end = j
                break
        if end is None:
            raise SshConfigError(f"line {i + 1}: bujang:{name} block without its end anchor")
        values = {}
        for line in lines[i + 1 : end]:
            if v := _VARS.match(line.rstrip("\r\n")):
                for item in v.group("vars").split():
                    key, _, value = item.partition("=")
                    values[key] = value
        blocks.append(Block(name, m.group("version"), i, end, values))
        i = end + 1
    return blocks


def _inside(blocks: list[Block], index: int) -> bool:
    return any(b.start <= index <= b.end for b in blocks)


@dataclass
class Conflict:
    alias: str
    line: int  # 1-based, in the file before the change
    text: str


def find_conflicts(lines: list[str], aliases: list[str]) -> list[Conflict]:
    """Host patterns outside the bujang blocks equal to one of `aliases`"""
    blocks = find_blocks(lines)
    conflicts = []
    for i, line in enumerate(lines):
        if _inside(blocks, i):
            continue
        m = _HOST.match(line.rstrip("\r\n"))
        if not m or line.lstrip().startswith("#"):
            continue
        for pattern in m.group("patterns").split():
            if pattern in aliases and not _WILDCARD.search(pattern):
                conflicts.append(Conflict(pattern, i + 1, line.rstrip("\r\n")))
    return conflicts


def _dedupe(lines: list[str], aliases: list[str]) -> tuple[list[str], list[str]]:
    """Remove the patterns outside the blocks that are aliases of a block. (new lines, messages)"""
    blocks = find_blocks(lines)
    out: list[str] = []
    messages = []
    i = 0
    while i < len(lines):
        line = lines[i]
        m = None if _inside(blocks, i) or line.lstrip().startswith("#") else _HOST.match(line.rstrip("\r\n"))
        if not m:
            out.append(line)
            i += 1
            continue

        patterns = m.group("patterns").split()
        keep = [p for p in patterns if p not in aliases or _WILDCARD.search(p)]
        removed = [p for p in patterns if p not in keep]
        if not removed:
            out.append(line)
            i += 1
            continue

        ending = line[len(line.rstrip("\r\n")) :]
        if keep:
            out.append(f"{m.group('indent')}Host {' '.join(keep)}{ending}")
            messages.append(f"line {i + 1}: removed {' '.join(removed)} from `{line.strip()}`")
            i += 1
            continue

        # no pattern left: the whole stanza goes, up to the next Host / Match / anchor
        j = i + 1
        while j < len(lines) and not _SECTION.match(lines[j]) and not _inside(blocks, j):
            j += 1
        # comments and blank lines right before the next section belong to it
        while j > i + 1 and _is_comment(lines[j - 1]) and j < len(lines):
            j -= 1
        if any(_INCLUDE.match(x) for x in lines[i + 1 : j]):
            messages.append(f"line {i + 1}: kept `{line.strip()}`, its stanza has an Include line")
            out.append(line)
            i += 1
            continue
        messages.append(f"lines {i + 1}-{j}: removed the stanza `{line.strip()}`")
        i = j
    return out, messages


#
# Editing
#
def detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


@dataclass
class Plan:
    """The result of an edit, before it is written"""

    old: str
    new: str
    messages: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.old != self.new

    def diff(self, path: str) -> str:
        return "".join(
            difflib.unified_diff(
                self.old.splitlines(keepends=True),
                self.new.splitlines(keepends=True),
                fromfile=path,
                tofile=f"{path} (new)",
            )
        )


def plan_install(
    old: str,
    name: str,
    version: str | None,
    text: str,
    values: dict[str, str],
    dedupe: bool = False,
) -> Plan:
    """Install / update the block of plugin `name` in the config text `old`.

    `values` are the placeholder values given now; the ones remembered in the existing block fill
    the others. A missing value raises SshConfigError.
    """
    newline = detect_newline(old) if old else "\n"
    lines = split_lines(old)
    blocks = [b for b in find_blocks(lines) if b.name == name]

    merged = {**(blocks[0].values if blocks else {}), **values}
    block = make_block(name, version, text, merged, newline)
    aliases = host_aliases(render(text, merged))
    plan = Plan(old=old, new=old, aliases=aliases)

    if blocks:
        first, others = blocks[0], blocks[1:]
        new_lines = lines[: first.start] + split_lines(block) + lines[first.end + 1 :]
        if others:
            if dedupe:
                # later copies of the same block: dropped (indices shift by the size change)
                shift = len(split_lines(block)) - (first.end - first.start + 1)
                for b in reversed(others):
                    del new_lines[b.start + shift : b.end + shift + 1]
                plan.messages.append(f"removed {len(others)} duplicate bujang:{name} block(s)")
            else:
                plan.warnings.extend(
                    f"line {b.start + 1}: another bujang:{name} block (--dedupe removes it)" for b in others
                )
        lines = new_lines
    else:
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += newline
        lines = lines + split_lines(block)

    if dedupe:
        lines, messages = _dedupe(lines, aliases)
        plan.messages.extend(messages)
    else:
        for c in find_conflicts(lines, aliases):
            plan.warnings.append(
                f"line {c.line}: `{c.text.strip()}` also defines {c.alias}: ssh uses the first value it finds "
                "for each option (--dedupe removes it)"
            )
    plan.new = "".join(lines)
    return plan


def plan_remove(old: str, names: list[str] | None = None) -> Plan:
    """Remove the blocks of the plugins `names` (all the bujang blocks: None)"""
    lines = split_lines(old)
    blocks = [b for b in find_blocks(lines) if names is None or b.name in names]
    for b in reversed(blocks):
        del lines[b.start : b.end + 1]
    plan = Plan(old=old, new="".join(lines))
    plan.messages.extend(f"removed bujang:{b.name}" for b in blocks)
    return plan


def installed(old: str) -> list[Block]:
    return find_blocks(split_lines(old))


#
# Files
#
def resolve_path(path: str) -> str:
    """The file to edit: ~ expanded, symlinks followed to their target"""
    return os.path.realpath(os.path.expanduser(path))


def read_config(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as fp:
            return fp.read()
    except FileNotFoundError:
        return ""


def backup(path: str) -> str | None:
    """Copy of `path` next to it: <path>.bujang-<YYYYmmdd-HHMMSS>.bak (None if it does not exist)"""
    if not os.path.exists(path):
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = f"{path}.bujang-{stamp}.bak"
    n = 1
    while os.path.exists(target):
        target = f"{path}.bujang-{stamp}-{n}.bak"
        n += 1
    shutil.copy2(path, target)
    return target


def write_config(path: str, text: str):
    """Atomic write (temp file + rename in the same folder), keeping the mode (0600 for a new file)"""
    folder = os.path.dirname(path)
    if not os.path.isdir(folder):
        os.makedirs(folder, mode=0o700, exist_ok=True)
    try:
        mode = os.stat(path).st_mode & 0o7777
    except FileNotFoundError:
        mode = 0o600

    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".bujang-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as fp:
            fp.write(text)
            fp.flush()
            os.fsync(fp.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def check_aliases(path: str, aliases: list[str], timeout: float = 10) -> list[str]:
    """`ssh -G -F <path> <alias>` for each alias (parses the config, does not connect): the failures"""
    if shutil.which("ssh") is None:
        return []
    failures = []
    for alias in aliases:
        try:
            r = subprocess.run(["ssh", "-G", "-F", path, alias], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            failures.append(f"{alias}: ssh -G timed out")
            continue
        if r.returncode != 0:
            failures.append(f"{alias}: {(r.stderr.strip().splitlines() or ['ssh -G failed'])[-1]}")
    return failures
