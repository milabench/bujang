"""Every call bujang makes to a cluster to learn about its jobs, in one place.

Reads are local: the routes read the index (``state.db``) and the job folders. The cluster is only
asked by a :class:`Command` (sacct, scontrol, squeue, sinfo, the state of the ssh steps, the rsync of a
job; see :mod:`bujang.remote.commands`), through :func:`refresh`, which

1. skips the keys asked less than ``min_refresh_interval`` ago, or being asked by another thread (one
   throttle for every command: what the cluster said last is given back instead);
2. skips a cluster that cannot be reached without a login (``Bujang.cluster_connection``);
3. runs the command, ``Command.batch`` keys per call, one cluster at a time;
4. stores what it said where the reads find it (``meta/acc.json``, ``info.json``, ``state``) and
   reindexes the jobs whose files changed, once;
5. counts it: calls, keys asked, throttled, changed, time, errors (:func:`stats`).

A read that needs fresher data than the index has asks for a refresh, then reads the index again::

    from bujang.remote import refresh
    from bujang.remote.commands import SACCT, SQUEUE

    refresh(SACCT, bujang, ["train_ab12cd34"])                 # now: sacct, acc.json, the index row
    refresh(SACCT, bujang, ids, wait=False)                    # in a thread: the next poll sees it
    queue = refresh(SQUEUE, bujang, ["mila"]).values.get("mila")  # a command that stores nothing

Each ssh still goes through ``Bujang.remote_command`` (an rsync through ``local_command``), so it is also
timed on the Janitor page.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from collections.abc import Hashable, Iterable
from dataclasses import dataclass, field, fields
from typing import Any

log = logging.getLogger(__name__)


class Unavailable(Exception):
    """The cluster cannot be asked now (it needs a login, another rsync holds it): not a failure"""


@dataclass
class Result:
    """What a refresh did.

    values: key -> what the cluster said (its last answer for a throttled key; missing when it said
    nothing about the key). changed: the keys whose stored data changed (reindexed). throttled: the keys
    not asked, asked too recently or being asked. skipped / errors: cluster name -> why it was not asked,
    why its call failed.
    """

    command: str
    values: dict = field(default_factory=dict)
    changed: list = field(default_factory=list)
    throttled: list = field(default_factory=list)
    skipped: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)
    calls: int = 0
    seconds: float = 0.0


class Command:
    """A call to a cluster that answers for one or many keys (job ids, cluster names).

    A subclass gives `cluster_of` (where to ask about a key), `run` (the call, for keys of one cluster)
    and, when the answer is kept, `store`. `args` turns the keys into what the call needs (their Slurm
    ids) and leaves out those it cannot ask about.
    """

    name = "command"
    # keys per call; 1: one call per key
    batch = 1
    # reindex the jobs whose stored data changed (False: `run` did it already, or keys are not jobs)
    reindex = True
    # seconds before a key is asked again; None: min_refresh_interval
    gap: float | None = None

    def cluster_of(self, bujang, key):
        raise NotImplementedError

    def args(self, bujang, keys: list) -> dict:
        """key -> what `run` needs for it; the keys left out are not asked about"""
        return {key: key for key in keys}

    def run(self, bujang, cluster, args: dict) -> dict:
        """Ask `cluster` (the current cluster while it runs) about `args`: key -> answer. Raises
        Unavailable when the cluster cannot be asked, anything else when the call failed."""
        raise NotImplementedError

    def store(self, bujang, key, value) -> bool:
        """Keep `value` where the reads find it: True when that changed something"""
        return False

    def stored(self, bujang, key) -> tuple[float, Any] | None:
        """(when, value) of what `store` kept for `key`, None when nothing: a key stored less than `gap`
        ago is not asked again, across restarts (the commands polled by the pages rely on memory only)"""
        return None


#
# One throttle for every command
#
class _Recent:
    """When each (command, key) was last asked, what the cluster said, and the ones being asked now"""

    def __init__(self):
        self._lock = threading.Lock()
        self._last: dict[tuple, tuple[float, Any]] = {}
        self._running: set[tuple] = set()

    def claim(self, command: str, keys: list, gap: float, force: bool) -> tuple[list, dict]:
        """The keys to ask about now (marked running), and the others with their last answer"""
        now = time.time()
        todo, recent = [], {}
        with self._lock:
            for key in keys:
                k = (command, key)
                last = self._last.get(k)
                if k in self._running or (not force and last is not None and now - last[0] < gap):
                    recent[key] = last[1] if last is not None else None
                else:
                    self._running.add(k)
                    todo.append(key)
        return todo, recent

    def done(self, command: str, key, value):
        # a failure too (value None): a cluster that does not answer is not asked again right away
        with self._lock:
            self._last[(command, key)] = (time.time(), value)
            self._running.discard((command, key))

    def release(self, command: str, keys: Iterable):
        """Not asked after all (cluster skipped): asked again next time"""
        with self._lock:
            for key in keys:
                self._running.discard((command, key))

    def forget(self):
        with self._lock:
            self._last.clear()


#
# Counters
#
@dataclass
class _Counter:
    refreshes: int = 0
    calls: int = 0
    asked: int = 0
    throttled: int = 0
    answered: int = 0
    changed: int = 0
    skipped: int = 0
    failed: int = 0
    seconds: float = 0.0
    last_error: str | None = None


class _Book:
    """The last answers and the counters of one Bujang instance (two servers in a process, the tests,
    do not share them)"""

    def __init__(self):
        self.recent = _Recent()
        self.stats: dict[str, _Counter] = defaultdict(_Counter)
        self.lock = threading.Lock()


_books_lock = threading.Lock()


def _book(bujang) -> _Book:
    book = bujang.__dict__.get("_remote_book")
    if book is None:
        with _books_lock:
            book = bujang.__dict__.get("_remote_book")
            if book is None:
                book = bujang.__dict__["_remote_book"] = _Book()
    return book


def stats(bujang) -> list[dict]:
    """One row per command since the start: how often it ran, for how many keys, how many were not asked
    again (throttled), how many it changed: whether the calls were worth making"""
    book = _book(bujang)
    with book.lock:
        rows = []
        for name, c in sorted(book.stats.items()):
            row = {"command": name, **{f.name: getattr(c, f.name) for f in fields(c)}}
            row["seconds"] = round(c.seconds, 6)
            row["mean_seconds"] = round(c.seconds / c.calls, 6) if c.calls else None
            rows.append(row)
        return rows


def reset(bujang):
    """Forget the counters and the last answers"""
    book = _book(bujang)
    with book.lock:
        book.stats.clear()
    book.recent.forget()


def _count(bujang, result: Result, asked: int, answered: int):
    book = _book(bujang)
    with book.lock:
        c = book.stats[result.command]
        c.refreshes += 1
        c.calls += result.calls
        c.asked += asked
        c.throttled += len(result.throttled)
        c.answered += answered
        c.changed += len(result.changed)
        c.skipped += len(result.skipped)
        c.failed += len(result.errors)
        c.seconds += result.seconds
        if result.errors:
            c.last_error = next(iter(result.errors.values()))


#
# refresh
#
def refresh(command: Command, bujang, keys: Iterable[Hashable], *, force: bool = False, wait: bool = True):
    """Ask the clusters about `keys` with `command`, store and reindex what changed: a :class:`Result`.

    force: also the keys asked less than min_refresh_interval ago (not those being asked right now).
    wait=False: in a thread, returns None; the reads see the answer once it is stored.
    """
    keys = list(dict.fromkeys(keys))
    if not wait:
        threading.Thread(
            target=_refresh_logged, args=(command, bujang, keys, force), daemon=True, name=f"remote:{command.name}"
        ).start()
        return None
    return _refresh(command, bujang, keys, force)


def _refresh_logged(command, bujang, keys, force):
    try:
        _refresh(command, bujang, keys, force)
    except Exception:
        log.warning("remote: %s failed", command.name, exc_info=True)


def _refresh(command: Command, bujang, keys: list, force: bool) -> Result:
    result = Result(command.name)
    gap = float(command.gap if command.gap is not None else bujang.config.min_refresh_interval or 0)
    kept = {}
    if not force and gap > 0:
        now = time.time()
        for key in keys:
            found = command.stored(bujang, key)
            if found is not None and now - found[0] < gap:
                kept[key] = found[1]
    _recent = _book(bujang).recent
    todo, recent = _recent.claim(command.name, [k for k in keys if k not in kept], gap, force)
    recent = {**kept, **recent}
    result.throttled = list(recent)
    result.values.update({k: v for k, v in recent.items() if v is not None})

    pending = set(todo)
    answered = 0
    start = time.perf_counter()
    try:
        # by cluster name (a ClusterContext is not hashable)
        by_cluster: dict = defaultdict(list)
        clusters = {}
        for key in todo:
            cluster = command.cluster_of(bujang, key)
            name = getattr(cluster, "name", None)
            clusters[name] = cluster
            by_cluster[name].append(key)

        changed = []
        for name, cluster_keys in by_cluster.items():
            cluster = clusters[name]
            if cluster is None:
                result.skipped[name] = "no cluster"
                continue
            args = command.args(bujang, cluster_keys)
            for key in set(cluster_keys) - set(args):
                # nothing to ask about it (no Slurm id, not an ssh step)
                _recent.done(command.name, key, None)
                pending.discard(key)
            if not args:
                continue
            connection = bujang.cluster_connection(cluster)
            if not connection.get("ok"):
                result.skipped[name] = connection.get("reason") or "not connected"
                continue

            items = list(args.items())
            size = max(1, command.batch)
            for i in range(0, len(items), size):
                chunk = dict(items[i : i + size])
                result.calls += 1
                try:
                    with bujang.use_cluster(cluster):
                        answers = command.run(bujang, cluster, chunk) or {}
                except Unavailable as err:
                    result.skipped[name] = str(err) or "unavailable"
                    break
                except Exception as err:
                    log.debug("remote: %s on %s failed", command.name, name, exc_info=True)
                    result.errors[name] = str(err) or type(err).__name__
                    for key in chunk:
                        _recent.done(command.name, key, None)
                        pending.discard(key)
                    break
                for key in chunk:
                    value = answers.get(key)
                    if value is not None:
                        answered += 1
                        result.values[key] = value
                        if command.store(bujang, key, value):
                            changed.append(key)
                    _recent.done(command.name, key, value)
                    pending.discard(key)

        if changed and command.reindex:
            bujang.index_jobs(changed)
        result.changed = changed
    finally:
        _recent.release(command.name, pending)
        result.seconds = time.perf_counter() - start
        _count(bujang, result, len(keys), answered)
    return result


def check_result(result: dict) -> dict:
    """A result of Bujang.remote_command / local_command; Unavailable when it did not run (login needed,
    another rsync of the cluster running), an error when it failed"""
    if result.get("not_connected") or result.get("busy"):
        raise Unavailable(result.get("stderr") or "not connected")
    if not result.get("success"):
        if result.get("timed_out"):
            raise TimeoutError("timed out")
        raise RuntimeError((result.get("stderr") or "").strip()[-300:] or f"exit {result.get('returncode')}")
    return result


__all__ = ["Command", "Result", "Unavailable", "check_result", "refresh", "reset", "stats"]
