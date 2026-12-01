"""The periodic tasks of bujang: what runs on its own, driven by rows of state.db.

Each task is a row of ``periodic`` (``state.py``): its interval, when it runs next, a request for a run
now, and the run going on. One thread (``bujang-periodic``) sleeps until the soonest row is due,
claims the due rows (a ``BEGIN IMMEDIATE`` test-and-set, so two processes sharing the local cache never
run the same task twice) and runs them in a small pool: the sync of one cluster does not wait for the
book keeping of another.

* A run is timed by the janitor (``track(name, kind="periodic")``): the Janitor page shows it.
* ``request(ids)`` asks for a run now, from any process (the Refresh button, a slow rsync of the CLI):
  the loop looks at the rows every ``POLL`` seconds at most, and at once when asked in this process.
* A task with an ``interval`` runs again ``interval`` seconds after it started (at least ``MIN_GAP``
  after it ended). Without one it runs when its ``next_run`` is set (the scheduled-job checker sets it to
  the next scheduled job), then waits for the next ``set_next``.
* A run that a process died in is claimed again once its ``ttl`` is over.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .janitor import Task
    from .service import Bujang

log = logging.getLogger("bujang")

# seconds between two looks at the rows (the requests of other processes)
POLL = 5.0
# seconds between the end of a run and the next one, whatever the interval
MIN_GAP = 5.0

# the periodic task the current thread runs (None outside of them)
current: ContextVar[str | None] = ContextVar("bujang_periodic", default=None)


@dataclass
class PeriodicTask:
    id: str
    # the task name of its runs (janitor history)
    name: str
    # fn(task, forced): `task` the janitor Task of the run (fail(), detail, `discard` when there was nothing
    # to do), `forced` a request asked for it. What it returns (JSON) is kept in the row (`result`)
    fn: Callable[[Task, bool], object]
    interval: float | None
    cluster: str | None = None
    # seconds a run may take before another process may claim it again
    ttl: float = 600


class Periodic:
    def __init__(self, bujang: Bujang, workers: int = 4):
        self.bujang = bujang
        self.state = bujang.state
        self.tasks: dict[str, PeriodicTask] = {}
        self.workers = workers
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pool: ThreadPoolExecutor | None = None
        # ids running in this process (not claimed again while they run)
        self._running: set[str] = set()
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    #
    # Tasks
    #
    def register(self, task: PeriodicTask, first: float | None = None):
        """Run `task` from now on; `first`: its first run (now: time.time()), None: after an interval
        (or when set_next says, without one)"""
        self.tasks[task.id] = task
        if first is None and task.interval:
            first = time.time() + task.interval
        self.state.periodic_register(task.id, task.name, task.cluster, task.interval, first)
        self._wake.set()

    def retain(self, prefix: str, ids: Iterable[str]):
        """Forget the tasks starting with `prefix` that are not in `ids` (a cluster removed)"""
        ids = set(ids)
        for id in [i for i in self.tasks if i.startswith(prefix) and i not in ids]:
            del self.tasks[id]
        self.state.periodic_retain(ids, prefix)

    def request(self, ids: Iterable[str], force: bool = False, min_gap: float = 0) -> list[str]:
        """Ask for a run of `ids` now (from any process: works without the loop of this one); the
        ids asked for"""
        asked = self.state.periodic_request(list(ids), force=force, min_gap=min_gap)
        self._wake.set()
        return asked

    def set_next(self, id: str, when: float | None):
        """When `id` runs next (None: not until set again)"""
        self.state.periodic_set_next(id, when)
        self._wake.set()

    def run_now(self, ids: Iterable[str], force: bool = True, wait: float = 120) -> dict[str, dict]:
        """Ask for a run of `ids` and wait for them to end (at most `wait` seconds): their rows. A task
        already running ends that run, then runs once more"""
        ids = list(ids)
        asked_at = time.time()
        self.request(ids, force=force)
        end = asked_at + wait
        while True:
            rows = {r["id"]: r for r in self.state.periodic_rows(ids)}
            if all((r.get("last_ended") or 0) >= asked_at and (r.get("last_started") or 0) >= asked_at
                   for r in rows.values()):  # fmt: skip
                return rows
            if time.time() >= end:
                return rows
            if not self.running:
                # no loop here (a CLI command): run them in this thread
                if not self._tick():
                    return rows
                continue
            time.sleep(0.2)

    def rows(self) -> list[dict]:
        return self.state.periodic_rows()

    #
    # The loop
    #
    def start(self):
        if self.running:
            return
        self._stop.clear()
        self._pool = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="bujang-periodic-run")
        self._thread = threading.Thread(target=self._loop, name="bujang-periodic", daemon=True)
        self._thread.start()

    def stop(self):
        """The loop ends; runs going on finish in their thread"""
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self._thread = None
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def _loop(self):
        while not self._stop.is_set():
            try:
                self._tick(pool=self._pool)
            except Exception:
                log.exception("bujang: the periodic loop failed a round")
            self._wake.clear()
            self._wake.wait(self._sleep())

    def _sleep(self) -> float:
        """Seconds until the soonest task is due, at most POLL"""
        try:
            due = self.state.periodic_next_due(self._idle_ids())
        except Exception:
            log.debug("bujang: cannot read the periodic rows", exc_info=True)
            return POLL
        if due is None:
            return POLL
        return min(POLL, max(0.05, due - time.time()))

    def _idle_ids(self) -> list[str]:
        with self._lock:
            return [i for i in self.tasks if i not in self._running]

    def _tick(self, pool: ThreadPoolExecutor | None = None) -> int:
        """Claim the due tasks and run them (in `pool`, else here): how many"""
        now = time.time()
        ids = self._idle_ids()
        if not ids:
            return 0
        claimed = self.state.periodic_claim(ids, now, {i: self.tasks[i].ttl for i in ids}, os.getpid())
        for row in claimed:
            with self._lock:
                self._running.add(row["id"])
            if pool is not None:
                pool.submit(self._run, row)
            else:
                self._run(row)
        return len(claimed)

    def _run(self, row: dict):
        task = self.tasks.get(row["id"])
        status, error, result = "failed", None, None
        token = current.set(row["id"])
        try:
            if task is None:
                status, error = "skipped", "not registered in this process"
                return
            forced = bool(row.get("forced"))
            with self.bujang.janitor.track(task.name, kind="periodic", cluster=task.cluster, forced=forced) as jt:
                try:
                    result = task.fn(jt, forced)
                except Exception as exc:
                    log.exception("bujang: periodic task %s failed", task.id)
                    jt.fail(f"{type(exc).__name__}: {exc}")
            status, error = jt.status, jt.error
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        finally:
            current.reset(token)
            next_run = None
            if task is not None and task.interval:
                next_run = max(row["last_started"] + task.interval, time.time() + MIN_GAP)
            try:
                self.state.periodic_finish(row, status, error, next_run, result)
            except Exception:
                log.exception("bujang: cannot record the end of %s", row["id"])
            with self._lock:
                self._running.discard(row["id"])
            self._wake.set()
