"""Reading the JSON lines files of a job as they grow: only the events added since the last read.

The output folder of a job is synced from the cluster every few minutes (rsync: the file is replaced,
not appended to, and its last line can be cut in half). `JsonlTail` keeps where it stopped (the
offset after the last complete line, and a fingerprint of the head of the file) and reads from there
on the next `read()`::

    tail = JsonlTail("output/data.jsonl")
    tail.read()       # the events of the file
    tail.read()       # []: the file has not changed (one stat)
    ...               # the next sync
    tail.read()       # the events it added

A file that is not the same anymore (shorter than what was read, or another head: the job was
restarted, the file rewritten) is read again from the start, and `restarted` is True for that read.
A last line without its newline is left for the next read. `FolderTail` does the same for every file
of a folder, the new ones too. Their `state()` is JSON: a reader made with it continues where the
other stopped (``JsonlTail(path, state=old.state())``).

Standard library only, like the rest of `bujang.instrumentation`.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
from collections.abc import Iterable, Iterator
from typing import Any

# bytes of the head of a file compared to know it is the same file
HEAD = 4096
# a read stops after this many bytes; the next read continues
MAX_READ = 64 * 1024 * 1024


def _fingerprint(fp, size: int) -> str:
    fp.seek(0)
    return hashlib.sha1(fp.read(min(size, HEAD))).hexdigest()


class JsonlTail:
    """The new records of a JSON lines file at each `read()` (see the module)"""

    def __init__(self, path: str | os.PathLike, *, state: dict[str, Any] | None = None):
        self.path = os.path.expanduser(os.fspath(path))
        state = state or {}
        # offset after the last complete line read
        self.offset: int = int(state.get("offset", 0))
        # sha1 of the first min(offset, HEAD) bytes
        self.head: str | None = state.get("head")
        # (size, mtime_ns, inode) at the last read: unchanged means nothing to read
        self._stat: tuple | None = tuple(state["stat"]) if state.get("stat") else None
        # lines read so far (since the last restart)
        self.lines: int = int(state.get("lines", 0))
        # whether the last read started the file over; how many times it did
        self.restarted = False
        self.restarts: int = int(state.get("restarts", 0))

    def state(self) -> dict[str, Any]:
        return {
            "offset": self.offset,
            "head": self.head,
            "stat": list(self._stat) if self._stat else None,
            "lines": self.lines,
            "restarts": self.restarts,
        }

    def changed(self) -> bool:
        """Whether the file changed since the last read (a stat, the file is not opened)"""
        try:
            st = os.stat(self.path)
        except OSError:
            return False
        return (st.st_size, st.st_mtime_ns, st.st_ino) != self._stat

    def read(self, limit: int = MAX_READ) -> list[Any]:
        """The records added since the last read (the lines that are not JSON are skipped)"""
        return list(self.records(limit))

    def records(self, limit: int = MAX_READ) -> Iterator[Any]:
        for line in self.read_lines(limit):
            try:
                yield json.loads(line)
            except ValueError:
                continue

    def read_lines(self, limit: int = MAX_READ) -> list[str]:
        """The complete lines added since the last read, not empty, stripped"""
        self.restarted = False
        try:
            st = os.stat(self.path)
        except OSError:
            return []
        stat = (st.st_size, st.st_mtime_ns, st.st_ino)
        if stat == self._stat:
            return []
        with open(self.path, "rb") as fp:
            size = st.st_size
            if self.offset and (size < self.offset or _fingerprint(fp, self.offset) != self.head):
                self._restart()
            fp.seek(self.offset)
            chunk = fp.read(min(size - self.offset, limit))
            end = chunk.rfind(b"\n")
            if end < 0:
                # no complete line yet; read again when it changes
                self._stat = stat if len(chunk) >= size - self.offset else None
                return []
            chunk = chunk[: end + 1]
            self.offset += len(chunk)
            # the head covers HEAD bytes once the file is that long
            if self.head is None or self.offset - len(chunk) < HEAD:
                self.head = _fingerprint(fp, self.offset)
        # all read: the next read with the same stat has nothing to do
        self._stat = stat if self.offset == size else None
        lines = [line.strip() for line in chunk.decode("utf-8", errors="replace").split("\n")]
        lines = [line for line in lines if line]
        self.lines += len(lines)
        return lines

    def _restart(self) -> None:
        self.offset = 0
        self.head = None
        self.lines = 0
        self.restarted = True
        self.restarts += 1


class FolderTail:
    """`JsonlTail` for each file of `folder` matching `patterns` (in sub folders too with ``**/``
    patterns), the files that appear included; `read()` gives {path: (records, restarted)} of the
    files that have new records or started over"""

    def __init__(
        self,
        folder: str | os.PathLike,
        patterns: Iterable[str] = ("*.jsonl", "*.ndjson"),
        *,
        recursive: bool = True,
        state: dict[str, Any] | None = None,
    ):
        self.folder = os.path.expanduser(os.fspath(folder))
        self.patterns = tuple(patterns)
        self.recursive = recursive
        self.tails: dict[str, JsonlTail] = {
            path: JsonlTail(os.path.join(self.folder, path), state=s) for path, s in (state or {}).items()
        }

    def state(self) -> dict[str, Any]:
        """{relative path: JsonlTail.state()}"""
        return {path: tail.state() for path, tail in self.tails.items()}

    def files(self) -> list[str]:
        """The matching files, relative to the folder, sorted"""
        found = []
        for root, dirs, names in os.walk(self.folder):
            dirs.sort()
            if not self.recursive:
                dirs.clear()
            for name in names:
                if any(fnmatch.fnmatch(name, p) for p in self.patterns):
                    found.append(os.path.relpath(os.path.join(root, name), self.folder))
        return sorted(found)

    def read(self, limit: int = MAX_READ) -> dict[str, tuple[list[Any], bool]]:
        out = {}
        for path in self.files():
            tail = self.tails.get(path)
            if tail is None:
                tail = self.tails[path] = JsonlTail(os.path.join(self.folder, path))
            records = tail.read(limit)
            if records or tail.restarted:
                out[path] = (records, tail.restarted)
        return out


__all__ = ["FolderTail", "JsonlTail"]
