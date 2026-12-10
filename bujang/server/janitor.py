"""The janitor: what bujang does in the background, how long it takes, and cleanups of the local cache.

* **Tasks.** Every rsync / scp / ssh to a cluster, every periodic job (sync, book keeping, the
  scheduled-job checker, the history pruning) and every slow request runs inside ``track()``: a row
  in ``state.db`` ``tasks`` while it runs, a row in ``task_runs`` when it is over (duration, status,
  direction of an rsync, time spent waiting for the cluster). The history is kept
  ``BujangConfig.task_history_days`` days (30), pruned once a day.
* **Sync queue.** The rsyncs of a cluster go one at a time, first come first served, through
  ``cluster_slot()``: a ticket in ``sync_queue`` (state.db, so the CLI commands and the server share
  it). A caller that cannot wait (opening a job's logs) gives up after a few seconds and uses its
  local copy.
* **Cleanups.** ``archive()`` moves the job folders of an experiment / group / project out of ``jobs/``
  into ``<organizer>/<value>/<job id>`` (the link replaced by the folder): ``jobs/`` keeps the jobs
  that are still moving. A registered project's go into its repository instead
  (``<repo>/<folder>/jobs/<job id>``, where its link was). ``remove_stale()`` removes the old job
  folders with no log and no result (jobs that failed before they started), when asked;
  ``remove_failed_submissions()`` the job folders that never got a Slurm id (a submission that failed),
  on its own every few hours (periodic task ``remove_failed``).

Archived job folders have ``meta/archived.json``; bujang finds them in the organizer folders and the
``jobs/`` folders of the projects, so deleting state.db loses nothing.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from .organize import JOBS, PIPELINE_KIND

if TYPE_CHECKING:
    from .service import Bujang

log = logging.getLogger("bujang")

ARCHIVED_FILE = "archived.json"
# kv key: the organizer folders holding archived jobs ("<organizer>/<value>")
ARCHIVE_ROOTS_KEY = "archive:roots"
# periodic task (bujang.server.periodic) of the daily pruning of the history
PRUNE_JOB_ID = "janitor_prune"
# periodic task removing the job folders of the submissions that failed, and how often it runs
FAILED_JOB_ID = "remove_failed"
FAILED_INTERVAL = 6 * 3600
# a job without a Slurm id this long after it was created never got one: its submission failed
FAILED_AFTER = 24 * 3600

# status of a task run
OK, FAILED, TIMEOUT, SKIPPED = "ok", "failed", "timeout", "skipped"


class Task:
    """A running task: what `track` yields. Set `status` / `error`, add to `detail`"""

    def __init__(self, id: str, name: str, kind: str, cluster: str | None, direction: str | None, detail: dict):
        self.id = id
        self.name = name
        self.kind = kind
        self.cluster = cluster
        self.direction = direction
        self.detail = detail
        self.status = OK
        self.error: str | None = None
        self.waited: float | None = None
        self.started = time.time()
        # bytes received from / sent to the other end (rsync --stats, scp, ssh output); a task
        # running others (a sync and its rsyncs) gets theirs added
        self.bytes_in: int | None = None
        self.bytes_out: int | None = None
        self.parent: Task | None = None
        # nothing was done (a periodic sync of a cluster with no job): not kept in the history
        self.discard = False

    def add_bytes(self, bytes_in: int | None = None, bytes_out: int | None = None):
        if bytes_in is not None:
            self.bytes_in = (self.bytes_in or 0) + int(bytes_in)
        if bytes_out is not None:
            self.bytes_out = (self.bytes_out or 0) + int(bytes_out)

    def fail(self, error: str | None = None, status: str = FAILED):
        self.status = status
        if error:
            self.error = str(error)[:2000]


# the task the current thread runs in (the parent of the tasks it starts)
_current: ContextVar[Task | None] = ContextVar("bujang_janitor_task", default=None)


def _subfolders(path: str) -> list[str]:
    try:
        return [
            c
            for c in os.listdir(path)
            if os.path.isdir(os.path.join(path, c)) and not os.path.islink(os.path.join(path, c))
        ]
    except OSError:
        return []


def has_archived(path: str) -> bool:
    return os.path.isfile(os.path.join(path, "meta", ARCHIVED_FILE))


class Janitor:
    def __init__(self, bujang: Bujang):
        self.bujang = bujang
        self.state = bujang.state

    @property
    def history_days(self) -> float:
        return float(self.bujang.config.task_history_days or 30)

    #
    # Tasks
    #
    @contextmanager
    def track(self, name: str, kind: str = "task", cluster: str | None = None, direction: str | None = None, **detail):
        """Time the block and record it (tasks while it runs, task_runs after). An exception marks it
        failed and goes on. Recording never breaks the task: a state.db error is only logged."""
        task = Task(uuid.uuid4().hex, name, kind, cluster, direction, dict(detail))
        # the task this one runs in (the sync of an rsync): recorded, so the history shows a step of a
        # task under it, not as a task of its own
        task.parent = _current.get()
        try:
            self.state.task_start(
                {"id": task.id, "name": name, "kind": kind, "cluster": cluster, "started": task.started,
                 "detail": {**task.detail, **({"direction": direction} if direction else {})},
                 "parent": task.parent.id if task.parent is not None else None}
            )  # fmt: skip
        except Exception:
            log.debug("janitor: cannot record the start of %s", name, exc_info=True)
        token = _current.set(task)
        try:
            yield task
        except BaseException as exc:
            task.fail(f"{type(exc).__name__}: {exc}")
            raise
        finally:
            _current.reset(token)
            if task.parent is not None:
                task.parent.add_bytes(task.bytes_in, task.bytes_out)
            self._end(task)

    def _end(self, task: Task):
        ended = time.time()
        try:
            self.state.task_end(
                {
                    "id": task.id,
                    "name": task.name,
                    "kind": task.kind,
                    "cluster": task.cluster,
                    "direction": task.direction,
                    "started": task.started,
                    "ended": ended,
                    "duration": ended - task.started,
                    "waited": task.waited,
                    "status": task.status,
                    "error": task.error,
                    "detail": task.detail,
                    "bytes_in": task.bytes_in,
                    "bytes_out": task.bytes_out,
                    "parent": task.parent.id if task.parent is not None else None,
                },
                keep=not task.discard,
            )
        except Exception:
            log.debug("janitor: cannot record the end of %s", task.name, exc_info=True)

    def record(self, name: str, kind: str, started: float, status: str = OK, cluster: str | None = None, **detail):
        """A task that was timed by someone else (a slow request)"""
        task = Task(uuid.uuid4().hex, name, kind, cluster, None, detail)
        task.started = started
        task.status = status
        self._end(task)

    #
    # Sync queue: one rsync per cluster at a time
    #
    @contextmanager
    def cluster_slot(self, cluster: str | None, what: str, wait: float = 600, ttl: float = 1800):
        """Wait for the turn of `cluster` (first come first served, across threads and processes);
        yields (got, waited seconds). got is False when the turn did not come within `wait`.
        A ticket whose process died, or that held the slot more than `ttl`, is dropped by the next."""
        if not cluster:
            yield True, 0.0
            return
        ticket = uuid.uuid4().hex
        queued = time.time()
        got = False
        try:
            self.state.queue_join({"id": ticket, "cluster": cluster, "what": what, "queued": queued,
                                   "expires": queued + wait + 60})  # fmt: skip
        except Exception:
            # no queue (state.db locked for long): go on rather than never syncing
            log.debug("janitor: cannot queue %s on %s", what, cluster, exc_info=True)
            yield True, 0.0
            return
        try:
            delay = 0.05
            while True:
                if self.state.queue_try_start(ticket, cluster, ttl):
                    got = True
                    break
                if time.time() - queued >= wait:
                    break
                time.sleep(delay)
                delay = min(delay * 2, 1.0)
            yield got, time.time() - queued
        finally:
            try:
                self.state.queue_leave(ticket)
            except Exception:
                log.debug("janitor: cannot leave the queue of %s", cluster, exc_info=True)

    def synced_within(self, cluster: str, seconds: float) -> bool:
        """A full rsync of `cluster` succeeded less than `seconds` ago (by anyone: sync, book keeping)"""
        last = self.state.last_task_run("rsync full", cluster=cluster, status=OK)
        return bool(last) and time.time() - float(last["ended"]) < seconds

    #
    # History
    #
    def prune(self) -> int:
        with self.track("janitor_prune", kind="periodic") as task:
            removed = self.state.prune_task_runs(time.time() - self.history_days * 86400)
            task.detail["removed"] = removed
        return removed

    def _periodic(self) -> list[dict]:
        """The periodic tasks (state.db ``periodic``), with their last recorded run"""
        out = []
        now = time.time()
        for row in self.state.periodic_rows():
            out.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "cluster": row["cluster"],
                    "interval": row["interval"],
                    "next_run": row["requested"] or row["next_run"],
                    "requested": row["requested"],
                    "running": bool(row["running_until"] and row["running_until"] > now),
                    "last": self.state.last_task_run(row["name"], cluster=row["cluster"]),
                }
            )
        return out

    def overview(self) -> dict:
        """GET /janitor: the tasks running now, the queue, the periodic jobs, the stats of the last
        day and week per task, the remote syncs per cluster"""
        now = time.time()
        day = self.state.task_stats(now - 86400)
        week = self.state.task_stats(now - 7 * 86400)
        clusters = {}
        for row in day:
            if row["cluster"] and row["kind"] in ("rsync", "scp", "ssh"):
                c = clusters.setdefault(
                    row["cluster"],
                    {"calls": 0, "seconds": 0.0, "failures": 0, "waited": 0.0, "bytes_in": 0, "bytes_out": 0,
                     "rsyncs": 0},
                )  # fmt: skip
                c["calls"] += row["runs"]
                c["seconds"] += row["total"] or 0
                c["failures"] += row["failures"] or 0
                c["waited"] += row["waited"] or 0
                c["bytes_in"] += row["bytes_in"] or 0
                c["bytes_out"] += row["bytes_out"] or 0
                if row["kind"] == "rsync":
                    c["rsyncs"] += row["runs"]
        return {
            "now": now,
            "history_days": self.history_days,
            "active": self.state.active_tasks(),
            "queue": self.state.queue(),
            "periodic": self._periodic(),
            "stats": {"day": day, "week": week},
            "clusters": clusters,
            "archive_roots": self.archive_roots(),
        }

    def timeline(self, hours=None) -> dict:
        """GET /janitor/timeline: when each periodic task ran over the last `hours` (24, at most a week),
        per cluster, for the timeline of the Janitor page; the ones running now have ``ended`` None"""
        hours = 24.0 if hours in (None, "") else min(max(float(hours), 0.25), 24 * 7)
        now = time.time()
        since = now - hours * 3600
        runs = self.state.periodic_runs(since)
        for task in self.state.active_tasks():
            if task["kind"] == "periodic" and not task.get("parent"):
                runs.append({"id": task["id"], "name": task["name"], "cluster": task["cluster"],
                             "started": task["started"], "ended": None, "status": "running", "error": None,
                             "bytes_in": None, "bytes_out": None, "waited": None})  # fmt: skip
        return {"since": since, "now": now, "hours": hours, "runs": runs}

    def history(self, name=None, kind=None, cluster=None, status=None, since=None, limit=None) -> list[dict]:
        limit = 200 if limit in (None, "") else max(1, min(int(limit), 5000))
        since = float(since) if since not in (None, "") else None
        return self.state.task_runs(
            name=name or None, kind=kind or None, cluster=cluster or None, status=status or None, since=since,
            limit=limit,
        )  # fmt: skip

    #
    # Archived job folders: <organizer>/<value>/<job id>/ with meta/archived.json
    #
    def archive_roots(self, scan: bool = False) -> list[str]:
        """The folders that hold archived jobs (absolute paths). From state.db, `scan` (or nothing
        recorded) looks at the organizer folders again"""
        roots = None if scan else self.state.get(ARCHIVE_ROOTS_KEY)
        if roots is None:
            roots = self._scan_archive_roots()
            self.state.set(ARCHIVE_ROOTS_KEY, roots)
        base = self.bujang.local_cache
        # relative to the local cache, absolute outside of it (the jobs/ folder of a project)
        return [os.path.join(base, r) for r in roots if os.path.isdir(os.path.join(base, r))]

    def _root_key(self, folder: str) -> str:
        """How a root is recorded: relative to the local cache, absolute when outside of it"""
        base = os.path.abspath(self.bujang.local_cache)
        folder = os.path.abspath(folder)
        return os.path.relpath(folder, base) if folder.startswith(base + os.sep) else folder

    def _scan_archive_roots(self) -> list[str]:
        base = self.bujang.local_cache
        folders = [os.path.join(base, organizer.name) for organizer in self.bujang.organizers]
        # a project's archived jobs are in its repository
        folders += [self.bujang.projects.jobs_dir(p) for p in self.bujang.projects.load().values()]
        roots = []
        for folder in folders:
            for dirpath, dirnames, _ in os.walk(folder):
                keep = []
                for d in dirnames:
                    path = os.path.join(dirpath, d)
                    if os.path.islink(path):
                        continue
                    if has_archived(path):
                        roots.append(self._root_key(dirpath))
                        # an archived pipeline run holds its archived steps
                        if any(has_archived(os.path.join(path, c)) for c in _subfolders(path)):
                            roots.append(self._root_key(path))
                    else:
                        keep.append(d)
                dirnames[:] = keep
        return sorted(set(roots))

    def _add_archive_root(self, folder: str):
        rel = self._root_key(folder)
        roots = set(self.state.get(ARCHIVE_ROOTS_KEY) or [])
        roots.add(rel)
        self.state.set(ARCHIVE_ROOTS_KEY, sorted(roots))

    def archived_folders(self) -> dict[str, str]:
        """jr_job_id -> folder of the archived jobs"""
        out = {}
        for root in self.archive_roots():
            try:
                names = os.listdir(root)
            except OSError:
                continue
            for name in names:
                path = os.path.join(root, name)
                if name not in out and not os.path.islink(path) and has_archived(path):
                    out[name] = path
        return out

    def archived_folder(self, jr_job_id: str) -> str | None:
        row = self.state.job(jr_job_id)
        if row and row.get("folder") and has_archived(row["folder"]) and os.path.basename(row["folder"]) == jr_job_id:
            return row["folder"]
        for root in self.archive_roots():
            path = os.path.join(root, jr_job_id)
            if not os.path.islink(path) and has_archived(path):
                return path
        return None

    #
    # Cleanups
    #
    def _on_remote(self, clusters: set[str]) -> dict[str, set[str] | None]:
        """The job folders still on each cluster (None: could not list them, so do not touch its jobs)"""
        out: dict[str, set[str] | None] = {}
        for name in sorted(c for c in clusters if c):
            ctx = self.bujang.clusters.get(name)
            if ctx is None:
                out[name] = set()  # a cluster that is gone: nothing left there we know of
                continue
            with self.bujang.use_cluster(ctx):
                result = self.bujang.remote_command(
                    self.bujang.ssh_host(), shlex.quote(f"ls -1 {self.bujang.remote_folder()} 2>/dev/null || true"),
                    timeout=30,
                )  # fmt: skip
            out[name] = set(result["stdout"].split()) if result.get("success") else None
        return out

    def _folder_rows(self, ids: list[str] | None = None) -> list[dict]:
        self.bujang.ensure_index()
        return self.bujang.state.jobs(kind=None, ids=ids)

    def archive(self, organizer: str, value: str | None = None, dry_run: bool = True) -> dict:
        """Move the settled jobs of `<organizer>/<value>` (every value when None) out of jobs/ into
        that folder. A pipeline run moves with its steps: the run to `<value>/<run id>/`, its steps
        inside it. A job (or a run with a step) still on its cluster, not over or already archived
        stays where it is. Returns {"moved" | "would_move": [...], "skipped": [...]}: one entry per
        folder moved (a run, then its steps)"""
        names = {o.name for o in self.bujang.organizers}
        if organizer not in names:
            raise ValueError(f"unknown organizer {organizer!r} (one of {', '.join(sorted(names))})")
        groups = self.state.groups(organizer)
        if value:
            groups = [g for g in groups if g["value"] == value]
            if not groups:
                raise ValueError(f"{organizer}/{value}: no such folder")
        jobs_root = os.path.join(self.bujang.local_cache, JOBS)
        index = self.bujang.organize.jobs()
        ids = {j for g in groups for j in g["jobs"]}
        steps_of = {j: [s.id for s in index[j].steps] for j in ids if j in index and index[j].kind == PIPELINE_KIND}
        rows = {r["jr_job_id"]: r for r in self._folder_rows(list(ids | {s for v in steps_of.values() for s in v}))}

        def problem(jr, step=False):
            row = rows.get(jr)
            if row is None:
                return "not in the index"
            if not row["folder"].startswith(jobs_root + os.sep):
                return "already archived"
            if not row["settled"]:
                return "not over"
            return None

        units, skipped = [], []
        for group in groups:
            target_root = self._archive_target(organizer, group["value"])
            members = list(group["jobs"])
            in_runs = {s for j in members for s in steps_of.get(j, [])}
            for head in members:
                if head in in_runs and head not in steps_of:
                    continue  # moves with its run
                steps = steps_of.get(head, [])
                reason = problem(head)
                if reason is None:
                    for step in steps:
                        why = problem(step, step=True)
                        # a step archived alone already: the run links to where it is
                        if why and why != "already archived":
                            reason = f"step {step}: {why}"
                            break
                if reason:
                    skipped.append({"jr_job_id": head, "value": group["value"], "reason": reason})
                    continue
                dst = os.path.join(self._job_archive_root(organizer, index.get(head)) or target_root, head)
                unit = [{"jr_job_id": head, "value": group["value"], "cluster": rows[head].get("cluster"),
                         "from": rows[head]["folder"], "to": dst}]  # fmt: skip
                for step in steps:
                    if problem(step) is None:
                        unit.append({"jr_job_id": step, "value": group["value"], "cluster": rows[step].get("cluster"),
                                     "from": rows[step]["folder"], "to": os.path.join(dst, step)})  # fmt: skip
                units.append(unit)

        # a job folder still on the cluster would come back into jobs/ with the next rsync
        default = self.bujang.default_cluster_name

        # what to look for on the clusters: the steps of a run (the run itself has no remote folder)
        def on_cluster(unit):
            return unit[1:] if len(unit) > 1 else unit

        remote = self._on_remote({p["cluster"] or default for unit in units for p in on_cluster(unit)})
        ready = []
        for unit in units:
            head = unit[0]
            reason = None
            for p in on_cluster(unit):
                listed = remote.get(p["cluster"] or default)
                if listed is None:
                    reason = "cluster unreachable"
                elif p["jr_job_id"] in listed:
                    reason = "still on the cluster" if p is head else f"step {p['jr_job_id']}: still on the cluster"
                if reason:
                    break
            if reason:
                skipped.append({"jr_job_id": head["jr_job_id"], "value": head["value"], "reason": reason})
            else:
                ready.append(unit)

        rel = self._root_key
        if dry_run:
            return {"would_move": [{**p, "from": rel(p["from"]), "to": rel(p["to"])} for unit in ready for p in unit],
                    "skipped": skipped}  # fmt: skip

        moved = []
        with self.track("archive", kind="cleanup", organizer=organizer, value=value) as task:
            with self.state.lease("organize", ttl=600, wait=60) as got:
                if not got:
                    raise RuntimeError("the organizer folders are being updated, try again")
                for unit in ready:
                    for p in unit:
                        try:
                            self._move(p)
                            moved.append({**p, "from": rel(p["from"]), "to": rel(p["to"])})
                        except OSError as exc:
                            skipped.append({"jr_job_id": p["jr_job_id"], "value": p["value"], "reason": str(exc)})
                            if p is unit[0]:
                                break  # the run did not move: its steps stay too
            if moved:
                self.bujang.index_jobs([m["jr_job_id"] for m in moved])
                # the runs whose step links changed: indexed again (their folder changed)
                self.bujang.index_jobs(self._relink_runs())
                self.bujang.organize_jobs()
            task.detail.update(moved=len(moved), skipped=len(skipped))
        return {"moved": moved, "skipped": skipped}

    def _archive_target(self, organizer: str, value: str) -> str:
        """Where the jobs of <organizer>/<value> are archived: that folder of the local cache; the jobs/
        folder of a registered project in its repository (the job links are replaced by the jobs)"""
        if organizer == "projects":
            project = self.bujang.projects.get(value)
            if project is not None and os.path.isdir(project["path"]):
                return self.bujang.projects.jobs_dir(project)
        return os.path.join(self.bujang.local_cache, organizer, value)

    def _job_archive_root(self, organizer: str, job) -> str | None:
        """The project comes first: a job of a registered project archived through an experiment or a
        group (`project_organizers`) goes into the project's jobs/ too, where its links lead"""
        if job is None or organizer not in self.bujang.config.project_organizers:
            return None
        project = self.bujang.project_of(job)
        return self.bujang.projects.jobs_dir(project) if project else None

    def _move(self, p: dict):
        src, dst = p["from"], p["to"]
        if os.path.islink(dst):
            os.unlink(dst)
        elif os.path.exists(dst):
            raise OSError(f"{dst} exists and is not a link")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.move(src, dst)
        meta = os.path.join(dst, "meta")
        os.makedirs(meta, exist_ok=True)
        with open(os.path.join(meta, ARCHIVED_FILE), "w") as fp:
            json.dump({"from": os.path.relpath(src, self.bujang.local_cache), "at": time.time()}, fp)
        self._add_archive_root(os.path.dirname(dst))

    def _relink_runs(self) -> set[str]:
        """The step links of the pipeline runs follow their steps (and the runs) that moved: a link
        that leads nowhere is pointed again at its job folder. Returns the runs changed"""
        changed = set()
        for run in self.state.jobs(kind=PIPELINE_KIND):
            for dirpath, dirnames, filenames in os.walk(run["folder"]):
                for name in dirnames + filenames:
                    link = os.path.join(dirpath, name)
                    if not os.path.islink(link) or os.path.exists(link):
                        continue
                    jr = os.path.basename(os.readlink(link).rstrip("/"))
                    try:
                        folder = self.bujang.job_dir(jr)
                    except Exception:
                        continue
                    if os.path.isdir(folder):
                        os.unlink(link)
                        os.symlink(os.path.relpath(folder, dirpath), link)
                        changed.add(run["jr_job_id"])
                dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
        return changed

    def _is_empty_job(self, folder: str) -> bool:
        """No log (missing or empty log.stdout / log.stderr) and no file in the artifact folders"""
        for name in ("log.stdout", "log.stderr"):
            try:
                if os.path.getsize(os.path.join(folder, name)) > 0:
                    return False
            except OSError:
                pass
        for sub in self.bujang.config.artifact_dirs:
            for _, _, files in os.walk(os.path.join(folder, sub)):
                if files:
                    return False
        return True

    def remove_stale(self, older_than_days: float = 7, dry_run: bool = True) -> dict:
        """Remove the job folders older than `older_than_days` that have no log and no result (jobs that
        never ran: a submission error, a job cancelled while pending). Important jobs, jobs in a group,
        jobs not over and jobs still on their cluster stay."""
        older_than_days = float(older_than_days)
        if older_than_days < 1:
            raise ValueError("older_than_days: at least 1")
        limit = time.time() - older_than_days * 86400
        rows = [
            row
            for row in self._folder_rows()
            if row["kind"] == "job" and (row.get("modified") or 0) <= limit and self._is_empty_job(row["folder"])
        ]
        return self._remove("remove_stale", rows, dry_run, older_than_days=older_than_days)

    def remove_failed_submissions(
        self, dry_run: bool = False, now: float | None = None, task: Task | None = None
    ) -> dict:
        """Remove the job folders of the submissions that failed: created more than FAILED_AFTER ago and
        still without a Slurm id (meta/job_id.txt, info.json, job_info.json nor acc.json has one), no log
        and no result. The ssh steps of a pipeline (no Slurm id: meta/executor.txt) are not jobs of Slurm,
        they stay; and, as remove_stale, important jobs, jobs in a group, jobs not over and jobs still on
        their cluster. `task`: the periodic run it is part of (its detail gets the counts)."""
        limit = (time.time() if now is None else now) - FAILED_AFTER
        rows = [
            row
            for row in self._folder_rows()
            if row["kind"] == "job"
            and not row.get("slurm_id")
            and (row.get("created") or 0) <= limit
            and not os.path.exists(os.path.join(row["folder"], "meta", "executor.txt"))
            and self._is_empty_job(row["folder"])
        ]
        return self._remove("remove_failed", rows, dry_run, task=task)

    def _remove(self, name: str, rows: list[dict], dry_run: bool, task: Task | None = None, **detail) -> dict:
        """Remove the folders of `rows` but the important ones, those in a group, those not over and those
        still on their cluster (or on a cluster that cannot be listed): {removed | would_remove, skipped}.
        Timed as a cleanup `name`, or in `task` when given (a periodic run)."""
        plan, skipped = [], []
        for row in rows:
            reason = None
            if row.get("important"):
                reason = "marked important"
            elif row.get("groups"):
                reason = "in a group"
            elif not row["settled"]:
                reason = "not over"
            if reason:
                skipped.append({"jr_job_id": row["jr_job_id"], "reason": reason})
                continue
            plan.append(row)

        remote = self._on_remote({r.get("cluster") or self.bujang.default_cluster_name for r in plan})
        ready = []
        for row in plan:
            listed = remote.get(row.get("cluster") or self.bujang.default_cluster_name)
            if listed is None:
                skipped.append({"jr_job_id": row["jr_job_id"], "reason": "cluster unreachable"})
            elif row["jr_job_id"] in listed:
                skipped.append({"jr_job_id": row["jr_job_id"], "reason": "still on the cluster"})
            else:
                ready.append(row)

        def describe(row):
            return {
                "jr_job_id": row["jr_job_id"],
                "cluster": row.get("cluster"),
                "folder": os.path.relpath(row["folder"], self.bujang.local_cache),
                "modified": row.get("modified"),
                "state": (row.get("info") or {}).get("job_state"),
            }

        if dry_run:
            return {"would_remove": [describe(r) for r in ready], "skipped": skipped}

        removed = []

        def delete(run: Task):
            for row in ready:
                try:
                    shutil.rmtree(row["folder"])
                    removed.append(describe(row))
                except OSError as exc:
                    skipped.append({"jr_job_id": row["jr_job_id"], "reason": str(exc)})
            if removed:
                self.state.remove_jobs([r["jr_job_id"] for r in removed])
                self.bujang.organize_jobs()
                log.info("bujang: %s removed %d job folders", name, len(removed))
            run.detail.update(removed=len(removed), skipped=len(skipped))

        if task is not None:
            delete(task)
        else:
            with self.track(name, kind="cleanup", **detail) as run:
                delete(run)
        return {"removed": removed, "skipped": skipped}

    def cleanup_preview(self) -> dict[str, Any]:
        """What the organizer folders hold (for the archive picker), without asking the clusters"""
        out = []
        for o in self.bujang.organizers:
            if o.name == "clusters":
                continue
            out.append(
                {
                    "name": o.name,
                    "values": [{"value": g["value"], "jobs": len(g["jobs"])} for g in self.state.groups(o.name)],
                }
            )
        return {"organizers": out}
