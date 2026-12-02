"""Managed blocks of ~/.ssh/config: the ssh entries shipped by plugins, installed by `bujang ssh`.

A plugin block sits between two anchors and remembers the values of its placeholders::

    # >>> bujang:mila 0.1.0 (managed by `bujang ssh`, do not edit inside) >>>
    # bujang-vars: ALLIANCE_USER=me2 MILA_USER=me
    Host mila
        User me
    ...
    # <<< bujang:mila <<<

Everything outside the anchors is kept byte for byte, and wins: the block is always the last thing in
the file (ssh uses the first value it finds for each option), and leaves out the options the user's own
entries set for a host (`merge`): the same alias, or another one for the same HostName and Port, whose
options are then copied in the block, before the plugin's. ``Include`` and ``Match`` are not read.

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


def make_block(
    name: str, version: str | None, text: str, values: dict[str, str], newline: str = "\n", user: list[str] = ()
) -> str:
    """The anchored block of a plugin, every placeholder resolved, merged with the lines of the user"""
    missing = [p for p in placeholders(text) if p not in values]
    if missing:
        raise SshConfigError(f"{name}: no value for {', '.join(missing)} (--set NAME=value)")
    used = {k: v for k, v in sorted(values.items()) if k in placeholders(text)}
    for key, value in used.items():
        _check_value(key, value)

    body, _ = merge(render(text, used), user)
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


def outside(lines: list[str]) -> list[str]:
    """The lines of the user: those outside the bujang blocks"""
    blocks = find_blocks(lines)
    return [line for i, line in enumerate(lines) if not _inside(blocks, i)]


#
# Merging with the entries of the user
#
_OPTION = re.compile(r"^[ \t]*(?P<key>[A-Za-z][A-Za-z0-9]*)(?:[ \t]*=[ \t]*|[ \t]+)(?P<value>.*?)[ \t]*$")
# options that exclude one another
_EXCLUSIVE = {"proxyjump": "proxycommand", "proxycommand": "proxyjump"}
# what a session does, not how to reach the host: not copied to another alias
_NOT_COPIED = {"hostname", "localforward", "remoteforward", "dynamicforward", "remotecommand", "requesttty"}


@dataclass
class Stanza:
    """A Host section; `patterns` None: what comes before the first one, or a Match section"""

    patterns: list[str] | None
    lines: list[str] = field(default_factory=list)  # the Host line included

    def options(self) -> list[tuple[str, str, str]]:
        """(key in lower case, key, value) of its options"""
        found = []
        for line in self.lines[0 if self.patterns is None else 1 :]:
            if not _is_comment(line) and (m := _OPTION.match(line.rstrip("\r\n"))):
                found.append((m.group("key").lower(), m.group("key"), m.group("value")))
        return found


def parse_stanzas(lines: list[str]) -> list[Stanza]:
    stanzas = [Stanza(None)]
    for line in lines:
        if not _is_comment(line) and _SECTION.match(line):
            m = _HOST.match(line.rstrip("\r\n"))
            stanzas.append(Stanza([p.strip('"') for p in m.group("patterns").split()] if m else None))
        stanzas[-1].lines.append(line)
    return stanzas


def _pattern_matches(pattern: str, alias: str) -> bool:
    regex = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(regex, alias, re.IGNORECASE) is not None


def _applies(stanza: Stanza, alias: str) -> bool:
    """Whether a user's section is about `alias`: not through a bare `*`, which is about every host"""
    if stanza.patterns is None:
        return False
    if _WILDCARD.search(alias):  # a pattern of the plugin: the same one
        return alias in stanza.patterns
    if any(p.startswith("!") and _pattern_matches(p[1:], alias) for p in stanza.patterns):
        return False
    return any(p != "*" and not p.startswith("!") and _pattern_matches(p, alias) for p in stanza.patterns)


def _set_by(stanzas: list[Stanza], alias: str) -> dict[str, list[tuple[str, str]]]:
    """key in lower case -> [(key, value)] of the options `stanzas` set for `alias`, in order"""
    found: dict[str, list[tuple[str, str]]] = {}
    for stanza in stanzas:
        if _applies(stanza, alias):
            for low, key, value in stanza.options():
                found.setdefault(low, []).append((key, value))
    return found


def _address(options: dict) -> tuple[str, str] | None:
    """(HostName, Port) of a host"""
    if "hostname" not in options:
        return None
    name = options["hostname"][0][1].strip('"')
    port = options["port"][0][1].strip('"') if "port" in options else "22"
    return None if "%" in name else (name.lower().rstrip("."), port)


@dataclass
class HostMerge:
    """Where the options of an alias of a plugin come from"""

    alias: str
    # the alias of the user it was merged with (`alias` or another one of the same machine), None: new
    source: str | None
    yours: dict[str, str]
    plugin: dict[str, str]


def _user_options(user: list[Stanza], plugin: list[Stanza], alias: str) -> tuple[str | None, dict]:
    """(alias of the user, its options) for an alias of a plugin: the same one, else one for the same machine"""
    found = _set_by(user, alias)
    if found:
        return alias, found
    if _WILDCARD.search(alias) or (address := _address(_set_by(plugin, alias))) is None:
        return None, {}
    for stanza in user:
        for name in stanza.patterns or ():
            if not _WILDCARD.search(name):
                options = _set_by(user, name)
                if _address(options) == address:
                    return name, options
    return None, {}


def merge(text: str, user_lines: list[str]) -> tuple[str, list[HostMerge]]:
    """The entries `text` of a plugin without what the user's entries set, and where each option comes from"""
    user = parse_stanzas(list(user_lines))
    plugin = parse_stanzas(split_lines(text if text.endswith("\n") or not text else text + "\n"))
    merged = {}  # alias -> (alias of the user, its options)
    out: list[str] = []
    for stanza in plugin:
        if stanza.patterns is None:
            out.extend(stanza.lines)
            continue
        negated = [p for p in stanza.patterns if p.startswith("!")]
        positive = [p for p in stanza.patterns if not p.startswith("!")]
        own = {low for low, _, _ in stanza.options()}
        # the options to leave out, the patterns with the same ones together
        groups: dict[frozenset, list[str]] = {}
        for pattern in positive:
            if pattern not in merged:
                merged[pattern] = _user_options(user, plugin, pattern)
                source, options = merged[pattern]
                if source not in (None, pattern):
                    out.append(f"# from your `Host {source}`\n")
                    out.append(f"Host {pattern}\n")
                    for low, values in options.items():
                        if low not in _NOT_COPIED:
                            out.extend(f"    {key} {value}\n" for key, value in values)
                    out.append("\n")
            source, options = merged[pattern]
            taken = {low for low in options if low not in _NOT_COPIED or source == pattern}
            taken |= {_EXCLUSIVE[low] for low in taken if low in _EXCLUSIVE}
            groups.setdefault(frozenset(taken & own), []).append(pattern)
        if not positive or set(groups) == {frozenset()}:
            out.extend(stanza.lines)
            continue

        # comments and blank lines after the last option belong to the next section
        end = len(stanza.lines)
        while end > 1 and _is_comment(stanza.lines[end - 1]):
            end -= 1
        first = True
        for taken, patterns in groups.items():
            if own <= taken:
                continue  # nothing left
            indent = _HOST.match(stanza.lines[0].rstrip("\r\n")).group("indent")
            out.append(f"{indent}Host {' '.join(patterns + negated)}\n")
            for line in stanza.lines[1:end]:
                option = None if _is_comment(line) else _OPTION.match(line.rstrip("\r\n"))
                if option is None and not first:
                    continue
                if option is None or option.group("key").lower() not in taken:
                    out.append(line)
            first = False
        out.extend(stanza.lines[end:])

    hosts = []
    for alias in host_aliases(text):
        source, options = merged[alias]
        ours = {}
        taken = set(options) | {_EXCLUSIVE[low] for low in options if low in _EXCLUSIVE}
        for low, values in _set_by(plugin, alias).items():
            if low not in taken:
                ours[values[0][0]] = values[0][1]
        yours = {
            values[0][0]: values[0][1] for low, values in options.items() if source == alias or low not in _NOT_COPIED
        }
        hosts.append(HostMerge(alias, source, yours, ours))
    return "".join(out), hosts


def infer_values(text: str, user_lines: list[str]) -> dict[str, str]:
    """The placeholders of `User` lines whose hosts all have the same User in the user's entries"""
    user = parse_stanzas(list(user_lines))
    plugin = parse_stanzas(split_lines(text))
    found: dict[str, set] = {}
    for stanza in plugin:
        for low, _, value in stanza.options() if stanza.patterns else ():
            if low != "user" or not PLACEHOLDER.fullmatch(value):
                continue
            for pattern in stanza.patterns:
                _, options = _user_options(user, plugin, pattern)
                if "user" in options:
                    found.setdefault(value, set()).add(options["user"][0][1].strip('"'))
    return {
        name: next(iter(users))
        for name, users in found.items()
        if len(users) == 1 and re.fullmatch(r"[A-Za-z0-9._@+-]+", next(iter(users)))
    }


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
    hosts: list[HostMerge] = field(default_factory=list)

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


def values_of(old: str, name: str, text: str, given: dict[str, str] | None = None) -> dict[str, str]:
    """The placeholder values known: given, else remembered in the block, else read in the user's entries"""
    lines = split_lines(old)
    remembered = next((b.values for b in find_blocks(lines) if b.name == name), {})
    return {**infer_values(text, outside(lines)), **remembered, **(given or {})}


def _is_last(lines: list[str], block: Block, blocks: list[Block]) -> bool:
    """Whether only bujang blocks (and blank lines) follow the block"""
    return all(_inside(blocks, i) or not lines[i].strip() for i in range(block.end + 1, len(lines)))


def plan_install(
    old: str,
    name: str,
    version: str | None,
    text: str,
    values: dict[str, str],
    dedupe: bool = False,
) -> Plan:
    """Install / update the block of plugin `name` in the config text `old`, after everything the user wrote.

    `values` are the placeholder values given now; the others come from `values_of`. A missing value raises
    SshConfigError. `dedupe`: remove the other blocks of the plugin.
    """
    newline = detect_newline(old) if old else "\n"
    lines = split_lines(old)
    every = find_blocks(lines)
    blocks = [b for b in every if b.name == name]
    user = outside(lines)

    known = values_of(old, name, text, values)
    block = split_lines(make_block(name, version, text, known, newline, user))
    plan = Plan(old=old, new=old, aliases=host_aliases(render(text, known)))
    _, plan.hosts = merge(render(text, known), user)

    if blocks and dedupe:
        for b in reversed(blocks[1:]):
            del lines[b.start : b.end + 1]
        if len(blocks) > 1:
            plan.messages.append(f"removed {len(blocks) - 1} duplicate bujang:{name} block(s)")
        every = find_blocks(lines)
        blocks = blocks[:1]
    plan.warnings.extend(f"line {b.start + 1}: another bujang:{name} block (--dedupe removes it)" for b in blocks[1:])

    if blocks and _is_last(lines, blocks[0], every):
        lines = lines[: blocks[0].start] + block + lines[blocks[0].end + 1 :]
    else:
        if blocks:
            del lines[blocks[0].start : blocks[0].end + 1]
            plan.messages.append(f"moved bujang:{name} after your own entries (they win)")
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += newline
        lines = lines + block
    for host in plan.hosts:
        if host.source is not None and host.yours:
            same = "" if host.source == host.alias else f" (your `Host {host.source}`)"
            plan.messages.append(
                f"{host.alias}{same}: yours {' '.join(host.yours)}; from {name} {' '.join(host.plugin) or 'nothing'}"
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
