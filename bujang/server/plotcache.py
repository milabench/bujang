"""The rows of the charts of a collection (an experiment, a group, a project, a dashboard), kept on disk.

A collection's chart reads the data files of up to MAX_COLLECTION_JOBS jobs at each request: on a big
dashboard that takes seconds per panel, and a page of panels keeps the server busy while the UI waits.
Each answer of GET /collections/<organizer>/<value>/data/rows is kept in
``<local_cache>/.cache/dashboard/``:

* ``<key>.json``: the rows, a JSON array, sent as is (no parsing, no serialization);
* ``<key>.meta.json``: the query (organizer, value and the arguments), the `fingerprint` of the inputs
  it was built from and when. Its modification time is when it was last used.

`key` hashes the collection and the query. The fingerprint hashes the jobs (their id, label and
arguments) and the size and modification time of every data file: a sync that changes a file changes it.
A request whose cache is fresh gets the file; one whose cache is stale gets the old rows at once
(``X-Bujang-Cache: stale``, the UI asks again a little later) while a single background worker builds
the new ones; one without a cache builds it (a second request for the same key waits for that build).
The `dashboard cache` periodic task rebuilds the stale entries used recently and removes those not
used for `dashboard_cache_days`.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor

log = logging.getLogger("bujang")

FOLDER = os.path.join(".cache", "dashboard")
# bumped when the rows of the same files change (the reader, the fields added per job)
VERSION = 1
ROWS_SUFFIX = ".json"
META_SUFFIX = ".meta.json"
# the response header telling the UI what it got: hit, stale (rebuilding), miss (just built)
HEADER = "X-Bujang-Cache"


def make_key(organizer: str, value: str, query: dict) -> str:
    text = json.dumps([VERSION, organizer, value, query], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def fingerprint(jobs: dict[str, tuple], files: Iterable[tuple[str, str]]) -> str:
    """Of the inputs of the rows: `jobs` {id: (label, arguments)} and the (relative path, path) of the data files"""
    digest = hashlib.sha256(str(VERSION).encode())
    digest.update(json.dumps(sorted((jr, list(v)) for jr, v in jobs.items()), sort_keys=True, default=str).encode())
    for rel, path in files:
        try:
            stat = os.stat(path)
            digest.update(f"\0{rel}\0{stat.st_size}\0{stat.st_mtime_ns}".encode())
        except OSError:
            digest.update(f"\0{rel}\0-".encode())
    return digest.hexdigest()


class PlotCache:
    def __init__(self, root: str):
        self.folder = os.path.join(root, FOLDER)
        self._lock = threading.Lock()
        # one background worker: rebuilding never takes more than one thread from the requests
        self._pool: ThreadPoolExecutor | None = None
        # the builds running or queued, per key (a request for the same key waits on it)
        self._building: dict[str, Future] = {}

    def rows_path(self, key: str) -> str:
        return os.path.join(self.folder, key + ROWS_SUFFIX)

    def meta_path(self, key: str) -> str:
        return os.path.join(self.folder, key + META_SUFFIX)

    def meta(self, key: str) -> dict | None:
        try:
            with open(self.meta_path(key)) as fp:
                meta = json.load(fp)
            return meta if isinstance(meta, dict) else None
        except (OSError, ValueError):
            return None

    def lookup(self, key: str, current: str) -> tuple[str | None, bool]:
        """(the rows file, whether it was built from the inputs of fingerprint `current`); (None, False):
        none. Marks the entry used."""
        meta, rows = self.meta(key), self.rows_path(key)
        if meta is None or not os.path.isfile(rows):
            return None, False
        try:
            os.utime(self.meta_path(key))
        except OSError:
            pass
        return rows, meta.get("fingerprint") == current

    def store(self, key: str, meta: dict, rows: list) -> str:
        """Write the rows then their meta (each replaced at once: a reader sees the old file or the new one)"""
        os.makedirs(self.folder, exist_ok=True)
        path = self.rows_path(key)
        self._write(path, rows)
        self._write(self.meta_path(key), {**meta, "rows": len(rows), "built": time.time()})
        return path

    def _write(self, path: str, data) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.folder, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w") as fp:
                json.dump(data, fp, separators=(",", ":"), default=str)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    #
    # Builds
    #
    def build(self, key: str, fn: Callable[[], str]) -> str:
        """Run `fn` (it builds and stores the rows of `key`, returns their path) now, in this thread; when
        a build of `key` is already running or queued, wait for that one instead"""
        while True:
            with self._lock:
                running = self._building.get(key)
                if running is None:
                    mine = Future()
                    self._building[key] = mine
                    break
            try:
                path = running.result()
            except Exception:
                # it failed for that caller, it may again for this one: build it here, its error raised here
                path = None
            if path:
                return path
            # a failed background build left nothing: build it here
            with self._lock:
                if self._building.get(key) is running:
                    del self._building[key]
        try:
            path = fn()
            mine.set_result(path)
            return path
        except BaseException as exc:
            mine.set_exception(exc)
            raise
        finally:
            with self._lock:
                if self._building.get(key) is mine:
                    del self._building[key]

    def refresh_later(self, key: str, fn: Callable[[], str]) -> bool:
        """Queue `fn` on the background worker unless a build of `key` is running or queued; True: queued"""
        with self._lock:
            if key in self._building:
                return False
            if self._pool is None:
                self._pool = ThreadPoolExecutor(1, thread_name_prefix="bujang-plot-cache")
            context = contextvars.copy_context()
            future = self._pool.submit(context.run, self._background, key, fn)
            self._building[key] = future
            return True

    def _background(self, key: str, fn: Callable[[], str]) -> str | None:
        try:
            return fn()
        except Exception:
            log.warning("bujang: rebuilding the cached rows %s failed", key, exc_info=True)
            return None
        finally:
            with self._lock:
                self._building.pop(key, None)

    def busy(self, key: str) -> bool:
        with self._lock:
            return key in self._building

    #
    # Book keeping
    #
    def entries(self) -> list[tuple[str, dict, float]]:
        """(key, meta, last used) of every entry"""
        out = []
        try:
            names = os.listdir(self.folder)
        except OSError:
            return out
        for name in names:
            if not name.endswith(META_SUFFIX):
                continue
            key = name[: -len(META_SUFFIX)]
            meta = self.meta(key)
            try:
                used = os.path.getmtime(self.meta_path(key))
            except OSError:
                continue
            if meta is not None:
                out.append((key, meta, used))
        return out

    def remove(self, key: str) -> None:
        for path in (self.meta_path(key), self.rows_path(key)):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass

    def prune(self, max_age: float, now: float | None = None) -> int:
        """Remove the entries not used for `max_age` seconds, the files of no entry and the temporary files
        left by a crash; how many entries went"""
        now = time.time() if now is None else now
        removed = 0
        kept = set()
        for key, _meta, used in self.entries():
            if now - used > max_age:
                self.remove(key)
                removed += 1
            else:
                kept.add(key)
        try:
            names = os.listdir(self.folder)
        except OSError:
            return removed
        for name in names:
            path = os.path.join(self.folder, name)
            stale_tmp = name.startswith(".tmp-") and now - _mtime(path) > 3600
            orphan = name.endswith(ROWS_SUFFIX) and not name.endswith(META_SUFFIX)
            orphan = orphan and name[: -len(ROWS_SUFFIX)] not in kept and not self.busy(name[: -len(ROWS_SUFFIX)])
            if stale_tmp or orphan:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        return removed

    def clear(self) -> int:
        entries = self.entries()
        for key, _meta, _used in entries:
            self.remove(key)
        return len(entries)

    def stop(self) -> None:
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)


def _mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return time.time()
