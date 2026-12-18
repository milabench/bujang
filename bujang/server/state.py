"""<local_cache>/state.db: what bujang keeps about the local cache, in SQLite (SQLAlchemy Core).

* ``jobs``: the index of jobs/ (cluster, slurm id, state, the info / acc JSON, ...), read by the
  jobs page instead of every job folder. Derived from the folders: a schema change rebuilds it
  (``INDEX_VERSION``), deleting state.db rebuilds it too.
* ``links``: what the organizer folders hold (organizer, value, job), for the filters of the UI.
* ``kv``: small state: rate limits of the rsyncs, book keeping, the update check; ``leases`` in it
  replace the lock files (organize, migrate).
* ``activity``: the agent activity log (MCP calls and notes). Not derived from anything: kept
  across index rebuilds.
* ``tasks``: the background tasks running now (rsync, ssh, book keeping, ...), one row per task,
  removed when it ends. ``task_runs``: their history (how long, how it ended, what it moved), kept
  ``task_history_days`` days. ``sync_queue``: the tickets of the rsyncs waiting for their cluster
  (one rsync per cluster at a time, first come first served). See :mod:`bujang.server.janitor`.
* ``overview_layouts``: the layouts of the Overview tab saved for an experiment or a script
  (:mod:`bujang.server.overview`). Kept across index rebuilds.

The tables are on a ``MetaData`` of their own (``STATE_METADATA``), not on ``bujang.models.Base``: they
belong to the local cache, never to a host's database or its migrations. The file is always SQLite: WAL,
and every write is a ``BEGIN IMMEDIATE`` transaction (one writer at a time across the server and the CLI
processes, the readers go on), which the leases and the sync queue rely on.

The fake slurm of the local clusters has a database of its own (<local_cache>/fakeslurm.db).
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterable
from contextlib import contextmanager
from typing import Any

from sqlalchemy import (
    Column,
    Float,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    case,
    create_engine,
    delete,
    event,
    func,
    inspect,
    literal_column,
    or_,
    select,
    update,
)
from sqlalchemy import table as table_clause
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Connection, Engine

from . import migration

FILENAME = "state.db"
# bump when the jobs / links tables change, or what they derive from the folders (4: the slurm id
# from meta/job_info.json, 5: and from meta/acc.json): they are dropped and rebuilt from the folders
INDEX_VERSION = 5

STATE_METADATA = MetaData()

kv_table = Table(
    "kv",
    STATE_METADATA,
    Column("key", Text, primary_key=True),
    Column("value", Text),
    Column("updated", Float),
)

activity_table = Table(
    "activity",
    STATE_METADATA,
    Column("id", Text, primary_key=True),
    Column("ts", Float, nullable=False),
    Column("session", Text),
    Column("kind", Text),
    Column("write", Integer),
    Column("data", Text, nullable=False),
    Index("activity_ts", "ts"),
    Index("activity_session", "session", "ts"),
)

tasks_table = Table(
    "tasks",
    STATE_METADATA,
    Column("id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("cluster", Text),
    Column("started", Float, nullable=False),
    Column("pid", Integer),
    Column("detail", Text),
    # the task this one runs in (an rsync of a sync), None for a task of its own
    Column("parent", Text),
)

task_runs_table = Table(
    "task_runs",
    STATE_METADATA,
    Column("id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("cluster", Text),
    Column("direction", Text),
    Column("started", Float, nullable=False),
    Column("ended", Float, nullable=False),
    Column("duration", Float, nullable=False),
    Column("waited", Float),
    Column("status", Text, nullable=False),
    Column("error", Text),
    Column("detail", Text),
    Column("bytes_in", Integer),
    Column("bytes_out", Integer),
    # the task this one ran in (an rsync of a sync), None for a task of its own
    Column("parent", Text),
    Index("task_runs_started", "started"),
    Index("task_runs_name", "name", "started"),
    Index("task_runs_cluster", "cluster", "kind", "started"),
)

sync_queue_table = Table(
    "sync_queue",
    STATE_METADATA,
    Column("id", Text, primary_key=True),
    Column("cluster", Text, nullable=False),
    Column("what", Text),
    Column("queued", Float, nullable=False),
    Column("pid", Integer),
    Column("started", Float),
    Column("expires", Float, nullable=False),
    Index("sync_queue_cluster", "cluster", "queued"),
)

# the periodic tasks (bujang.server.periodic): when each runs next, who runs it now, how its last run went.
# One row per task ("sync:<cluster>", "book_keeping:<cluster>", ...); `requested` asks for a run now
# (the Refresh button, a slow rsync), from any process using the file
periodic_table = Table(
    "periodic",
    STATE_METADATA,
    Column("id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("cluster", Text),
    # seconds between two runs; None: runs when `next_run` is set (the scheduled-job checker)
    Column("interval", Float),
    Column("next_run", Float),
    Column("requested", Float),
    Column("forced", Integer, nullable=False, server_default="0"),
    # the run going on: its token, process, and when its claim expires (a process that died)
    Column("running", Text),
    Column("running_pid", Integer),
    Column("running_until", Float),
    Column("last_started", Float),
    Column("last_ended", Float),
    Column("last_status", Text),
    Column("last_error", Text),
    # what the last run returned (JSON)
    Column("result", Text),
)

# the Overview layout saved for an experiment or a script (bujang.server.overview)
overview_layouts_table = Table(
    "overview_layouts",
    STATE_METADATA,
    Column("scope", Text, primary_key=True),
    Column("key", Text, primary_key=True),
    Column("layout", Text, nullable=False),
    Column("updated", Float),
)

# derived from jobs/: dropped and rebuilt when INDEX_VERSION changes
jobs_table = Table(
    "jobs",
    STATE_METADATA,
    Column("jr_job_id", Text, primary_key=True),
    Column("folder", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("cluster", Text),
    Column("slurm_id", Text),
    Column("experiment", Text),
    Column("label", Text),
    Column("settled", Integer, nullable=False, server_default="0"),
    Column("created", Float),
    Column("modified", Float),
    Column("signature", Text),
    Column("indexed", Float),
    Column("info", Text),
    Column("acc", Text),
    Column("agent", Text),
    Column("important", Integer, nullable=False, server_default="0"),
    Column("groups", Text),
    Index("jobs_modified", "modified"),
    Index("jobs_cluster", "cluster", "settled"),
)

links_table = Table(
    "links",
    STATE_METADATA,
    Column("organizer", Text, primary_key=True),
    Column("value", Text, nullable=False),
    Column("jr_job_id", Text, nullable=False),
    Column("path", Text, primary_key=True),
    Index("links_job", "jr_job_id"),
)

_KEPT_TABLES = (
    kv_table,
    activity_table,
    tasks_table,
    task_runs_table,
    sync_queue_table,
    periodic_table,
    overview_layouts_table,
)
_INDEX_TABLES = (jobs_table, links_table)

_JSON_COLUMNS = ("info", "acc", "agent", "groups")
_JOB_COLUMNS = tuple(c.name for c in jobs_table.columns)

# execution option of the read-only connections: no BEGIN IMMEDIATE for them
_READ = "bujang_read"


def _loads(text):
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def sqlite_engine(path: str) -> Engine:
    """The engine of a SQLite file bujang shares between threads and processes (state.db,
    fakeslurm.db): WAL, a busy timeout, writes in BEGIN IMMEDIATE (one writer at a time), reads on
    connections with the `bujang_read` option outside of a transaction (`read_options`)"""
    engine = create_engine(
        f"sqlite:///{path}",
        connect_args={"timeout": 30, "check_same_thread": False},
        # a connection per thread at a time; the request threads of a server are many
        pool_size=8,
        max_overflow=-1,
    )

    @event.listens_for(engine, "connect")
    def _connect(dbapi_connection, _record):
        # pysqlite's own transaction handling off: the "begin" event below says how they start
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA synchronous=NORMAL")
        # changing the journal mode does not wait on the busy timeout: another process may hold the file
        for _ in range(100):
            try:
                cursor.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError:
                time.sleep(0.05)
        cursor.close()

    @event.listens_for(engine, "begin")
    def _begin(conn):
        if not conn.get_execution_options().get(_READ):
            conn.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


# execution options of a connection that only reads: see sqlite_engine
read_options = {_READ: True}


class StateDB:
    """The SQLite file of a local cache (see the module docstring)"""

    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.engine = sqlite_engine(self.path)
        # the write transaction the thread is in: a write inside it joins it
        self._tx = threading.local()
        with self.write() as conn:
            STATE_METADATA.create_all(conn, tables=list(_KEPT_TABLES))
            # an older format (or a new file) brought to the current one: bujang.server.migration
            applied = migration.migrate(conn, "state")
            # the index tables were dropped: filled again from jobs/
            self.rebuilt = migration.INDEX_REBUILT in applied
            STATE_METADATA.create_all(conn, tables=list(_INDEX_TABLES))

    #
    # Connections
    #
    @contextmanager
    def write(self):
        """A write transaction (BEGIN IMMEDIATE: one writer at a time, readers go on); commits at the
        end, rolls back on an exception. Re-entrant: a write inside it, on the same thread, joins it"""
        conn = getattr(self._tx, "conn", None)
        if conn is not None:
            yield conn
            return
        with self.engine.begin() as conn:
            self._tx.conn = conn
            try:
                yield conn
            finally:
                self._tx.conn = None

    @contextmanager
    def read(self):
        """A connection for reads, outside of a transaction"""
        with self.engine.connect().execution_options(**read_options) as conn:
            yield conn

    def _all(self, statement) -> list[dict]:
        with self.read() as conn:
            return [dict(r._mapping) for r in conn.execute(statement)]

    def _all_tuples(self, statement) -> list[tuple]:
        with self.read() as conn:
            return [tuple(r) for r in conn.execute(statement)]

    def _first(self, statement):
        with self.read() as conn:
            return conn.execute(statement).first()

    def close_all(self):
        """Every connection (bujang stops): the last one to close removes the -wal and -shm files"""
        self.engine.dispose()

    #
    # kv: small state
    #
    @staticmethod
    def _set(conn: Connection, key, value):
        stmt = sqlite_insert(kv_table).values(key=key, value=json.dumps(value), updated=time.time())
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=[kv_table.c.key], set_={"value": stmt.excluded.value, "updated": stmt.excluded.updated}
            )
        )

    @staticmethod
    def _get(conn: Connection, key):
        row = conn.execute(select(kv_table.c.value).where(kv_table.c.key == key)).first()
        return None if row is None else _loads(row[0])

    def get(self, key: str, default: Any = None) -> Any:
        row = self._first(select(kv_table.c.value).where(kv_table.c.key == key))
        return default if row is None else _loads(row[0])

    def set(self, key: str, value: Any):
        with self.write() as conn:
            self._set(conn, key, value)

    def delete(self, key: str):
        with self.write() as conn:
            conn.execute(delete(kv_table).where(kv_table.c.key == key))

    @contextmanager
    def edit(self, key: str, default: Any):
        """Read `key` (a dict), let the caller change it, write it back. No lock is held while the
        caller runs: last writer wins, use `claim` for a test-and-set"""
        value = self.get(key, None)
        value = dict(default) if value is None else value
        yield value
        self.set(key, value)

    def claim(self, key: str, interval: float) -> bool:
        """True (and the time recorded) when `key` was last claimed more than `interval` seconds
        ago: a rate limit shared by the threads and processes using the file"""
        now = time.time()
        with self.write() as conn:
            last = (self._get(conn, key) or {}).get("last", 0)
            if now - float(last or 0) <= interval:
                return False
            self._set(conn, key, {"last": now})
            return True

    @contextmanager
    def lease(self, name: str, ttl: float = 600, wait: float = 0):
        """Exclusive work across threads and processes (what lock files did); yields False when
        another holder has it after `wait` seconds. A holder that died frees it after `ttl`."""
        key = f"lease:{name}"
        token = uuid.uuid4().hex
        end = time.time() + wait
        got = False
        while True:
            now = time.time()
            with self.write() as conn:
                current = self._get(conn, key)
                if not current or current.get("until", 0) < now:
                    self._set(conn, key, {"token": token, "until": now + ttl, "pid": os.getpid()})
                    got = True
            if got or time.time() >= end:
                break
            time.sleep(0.2)
        try:
            yield got
        finally:
            if got:
                with self.write() as conn:
                    if (self._get(conn, key) or {}).get("token") == token:
                        conn.execute(delete(kv_table).where(kv_table.c.key == key))

    #
    # jobs: the index of jobs/
    #
    def upsert_jobs(self, rows: Iterable[dict]):
        rows = list(rows)
        if not rows:
            return
        values = []
        for row in rows:
            row = {**row, "indexed": time.time()}
            for name in _JSON_COLUMNS:
                if row.get(name) is not None and not isinstance(row[name], str):
                    row[name] = json.dumps(row[name])
            row["settled"] = int(bool(row.get("settled")))
            row["important"] = int(bool(row.get("important")))
            values.append({c: row.get(c) for c in _JOB_COLUMNS})
        stmt = sqlite_insert(jobs_table)
        stmt = stmt.on_conflict_do_update(
            index_elements=[jobs_table.c.jr_job_id],
            set_={c: getattr(stmt.excluded, c) for c in _JOB_COLUMNS if c != "jr_job_id"},
        )
        with self.write() as conn:
            conn.execute(stmt, values)

    def remove_jobs(self, ids: Iterable[str]):
        ids = list(ids)
        if ids:
            with self.write() as conn:
                conn.execute(delete(jobs_table).where(jobs_table.c.jr_job_id.in_(ids)))
                conn.execute(delete(links_table).where(links_table.c.jr_job_id.in_(ids)))

    def signatures(self) -> dict[str, str]:
        """jr_job_id -> signature of the folder when it was indexed"""
        with self.read() as conn:
            return dict(conn.execute(select(jobs_table.c.jr_job_id, jobs_table.c.signature)).all())

    @staticmethod
    def _job_row(row: dict) -> dict:
        for name in _JSON_COLUMNS:
            if name in row:
                row[name] = _loads(row[name])
        if "settled" in row:
            row["settled"] = bool(row["settled"])
        return row

    def job(self, jr_job_id: str) -> dict | None:
        rows = self._all(select(jobs_table).where(jobs_table.c.jr_job_id == jr_job_id))
        return self._job_row(rows[0]) if rows else None

    def jobs(
        self,
        *,
        kind: str | None = "job",
        limit: int | None = None,
        ids: Iterable[str] | None = None,
        per_cluster: int | None = None,
    ) -> list:
        """Most recently modified first; `per_cluster`: at most that many of each cluster (the most recent
        ones), so a cluster with many jobs does not push the others out of the list, plus every job of it
        that is not over (a long queue: its pending jobs keep their folder's label and groups)"""
        j = jobs_table.c
        where = []
        if kind is not None:
            where.append(j.kind == kind)
        if ids is not None:
            where.append(j.jr_job_id.in_(list(ids)))
        if per_cluster is not None:
            rank = (
                func.row_number()
                .over(partition_by=func.coalesce(j.cluster, ""), order_by=j.modified.desc())
                .label("_rank")
            )
            ranked = select(jobs_table, rank).where(*where).subquery()
            stmt = select(*[ranked.c[c.name] for c in jobs_table.columns]).where(
                or_(ranked.c._rank <= int(per_cluster), ranked.c.settled == 0)
            )
            stmt = stmt.order_by(ranked.c.modified.desc())
        else:
            stmt = select(jobs_table).where(*where).order_by(j.modified.desc())
        if limit is not None:
            stmt = stmt.limit(int(limit))
        return [self._job_row(r) for r in self._all(stmt)]

    def clusters(self, active_only: bool = True) -> set[str | None]:
        stmt = select(jobs_table.c.cluster).distinct().where(jobs_table.c.kind == "job")
        if active_only:
            stmt = stmt.where(jobs_table.c.settled == 0)
        with self.read() as conn:
            return {row[0] for row in conn.execute(stmt)}

    def unsettled_jobs(self, cluster: str, default: bool = False) -> list[dict]:
        """The jobs of `cluster` that are not over (jr_job_id, slurm_id, folder); `default`: the cluster is
        the default one, the jobs without a cluster are its too"""
        j = jobs_table.c
        where = j.cluster == cluster
        if default:
            where = or_(where, j.cluster.is_(None))
        return self._all(select(j.jr_job_id, j.slurm_id, j.folder).where(j.kind == "job", j.settled == 0, where))

    def find_slurm_job(self, slurm_id: str) -> set[str | None]:
        with self.read() as conn:
            rows = conn.execute(select(jobs_table.c.cluster).where(jobs_table.c.slurm_id == str(slurm_id)))
            return {row[0] for row in rows}

    def count_jobs(self) -> int:
        return self._first(select(func.count()).select_from(jobs_table))[0]

    #
    # links: the organizer folders
    #
    def set_links(self, organizer: str, links: Iterable[tuple[str, str, str]], job_ids: Iterable[str] | None = None):
        """Links (value, jr_job_id, path) of an organizer: all of them (job_ids None), or the ones of `job_ids`"""
        links = list(links)
        with self.write() as conn:
            stmt = delete(links_table).where(links_table.c.organizer == organizer)
            if job_ids is not None:
                stmt = stmt.where(links_table.c.jr_job_id.in_(list(job_ids)))
            conn.execute(stmt)
            if links:
                conn.execute(
                    links_table.insert().prefix_with("OR REPLACE"),
                    [{"organizer": organizer, "value": v, "jr_job_id": j, "path": p} for v, j, p in links],
                )

    def links(self, organizer: str, job_ids: Iterable[str] | None = None) -> list[tuple[str, str, str]]:
        """(value, jr_job_id, path) of the links of an organizer (of `job_ids` only)"""
        stmt = select(links_table.c.value, links_table.c.jr_job_id, links_table.c.path).where(
            links_table.c.organizer == organizer
        )
        if job_ids is not None:
            stmt = stmt.where(links_table.c.jr_job_id.in_(list(job_ids)))
        with self.read() as conn:
            return [tuple(r) for r in conn.execute(stmt.order_by(links_table.c.path))]

    def organizer_values(
        self, organizer: str, search: str | None = None, sort: str = "last", offset: int = 0, limit: int = 25
    ) -> dict:
        """The values of an organizer (experiments, groups, ...), a page of them: {"total", "values": [{value,
        jobs (how many), first (created), last (modified)}]}. `search`: in the value, any case. `sort`: last
        (most recent first), name, jobs (most first)"""
        last = func.max(jobs_table.c.modified)
        count = func.count(func.distinct(links_table.c.jr_job_id))
        where = [links_table.c.organizer == organizer, links_table.c.value != ""]
        if search:
            where.append(func.lower(links_table.c.value).contains(search.lower(), autoescape=True))
        order = {
            "name": [links_table.c.value],
            "jobs": [count.desc(), links_table.c.value],
        }.get(sort, [last.desc(), links_table.c.value])
        stmt = (
            select(links_table.c.value, count, func.min(jobs_table.c.created), last)
            .select_from(links_table.outerjoin(jobs_table, links_table.c.jr_job_id == jobs_table.c.jr_job_id))
            .where(*where)
            .group_by(links_table.c.value)
            .order_by(*order)
            .offset(max(0, int(offset)))
            .limit(max(1, min(int(limit), 500)))
        )
        total = select(func.count(func.distinct(links_table.c.value))).where(*where)
        with self.read() as conn:
            rows = conn.execute(stmt).all()
            n = conn.execute(total).scalar() or 0
        return {
            "total": n,
            "values": [{"value": v, "jobs": j, "first": first, "last": last} for v, j, first, last in rows],
        }

    def job_links(self, organizer: str, jr_job_id: str) -> list[str]:
        """The link paths of a job in an organizer folder"""
        stmt = select(links_table.c.path).where(
            links_table.c.organizer == organizer, links_table.c.jr_job_id == jr_job_id
        )
        with self.read() as conn:
            return [r[0] for r in conn.execute(stmt)]

    #
    # Overview layouts saved for an experiment or a script
    #
    def overview_layout(self, scope: str, key: str) -> dict | None:
        row = self._first(
            select(overview_layouts_table.c.layout).where(
                overview_layouts_table.c.scope == scope, overview_layouts_table.c.key == key
            )
        )
        return None if row is None else _loads(row[0])

    def overview_layouts(self) -> list[dict]:
        stmt = select(overview_layouts_table).order_by(overview_layouts_table.c.scope, overview_layouts_table.c.key)
        with self.read() as conn:
            return [
                {"scope": r.scope, "key": r.key, "layout": _loads(r.layout), "updated": r.updated}
                for r in conn.execute(stmt)
            ]

    def save_overview_layout(self, scope: str, key: str, layout: dict | None):
        """Save the layout of (scope, key); None removes it"""
        where = (overview_layouts_table.c.scope == scope, overview_layouts_table.c.key == key)
        with self.write() as conn:
            if layout is None:
                conn.execute(delete(overview_layouts_table).where(*where))
                return
            stmt = sqlite_insert(overview_layouts_table).values(
                scope=scope, key=key, layout=json.dumps(layout), updated=time.time()
            )
            conn.execute(
                stmt.on_conflict_do_update(
                    index_elements=["scope", "key"],
                    set_={"layout": stmt.excluded.layout, "updated": stmt.excluded.updated},
                )
            )

    def job_groups(self) -> dict[str, int]:
        """The manual groups of the jobs (meta/groups.txt) and their number of jobs"""
        out: dict[str, int] = {}
        with self.read() as conn:
            for (text,) in conn.execute(select(jobs_table.c.groups).where(jobs_table.c.groups.is_not(None))):
                for name in _loads(text) or []:
                    out[name] = out.get(name, 0) + 1
        return dict(sorted(out.items()))

    def groups(self, organizer: str) -> list[dict]:
        stmt = (
            select(links_table.c.value, links_table.c.jr_job_id)
            .where(links_table.c.organizer == organizer)
            .order_by(links_table.c.value, links_table.c.jr_job_id)
        )
        out: dict[str, set[str]] = {}
        with self.read() as conn:
            for value, job in conn.execute(stmt):
                out.setdefault(value, set()).add(job)
        return [{"value": v, "jobs": sorted(jobs)} for v, jobs in out.items() if v]

    #
    # activity: the agent log
    #
    def add_activity(self, event: dict):
        with self.write() as conn:
            conn.execute(
                activity_table.insert().prefix_with("OR REPLACE"),
                {
                    "id": event["id"],
                    "ts": float(event["ts"]),
                    "session": event.get("session"),
                    "kind": event.get("kind"),
                    "write": int(bool(event.get("write"))),
                    "data": json.dumps(event, default=str),
                },
            )

    def activity(
        self,
        session: str | None = None,
        since: float | None = None,
        limit: int | None = 500,
        kinds: Iterable[str] | None = None,
        writes: bool = False,
    ) -> list[dict]:
        """Events, oldest first: the most recent `limit` ones"""
        a = activity_table.c
        stmt = select(a.data)
        if session:
            stmt = stmt.where(a.session == session)
        if since is not None:
            stmt = stmt.where(a.ts > float(since))
        if kinds:
            stmt = stmt.where(a.kind.in_(list(kinds)))
        if writes:
            # what changed something, and the notes
            stmt = stmt.where((a.write == 1) | (a.kind == "note"))
        stmt = stmt.order_by(a.ts.desc(), a.id.desc())
        if limit is not None:
            stmt = stmt.limit(int(limit))
        with self.read() as conn:
            rows = conn.execute(stmt).all()
        return [json.loads(r[0]) for r in reversed(rows)]

    def activity_sessions(self) -> list[tuple[str, int, float, float]]:
        """(session, events, first ts, last ts)"""
        a = activity_table.c
        stmt = (
            select(a.session, func.count(), func.min(a.ts), func.max(a.ts))
            .where(a.session.is_not(None))
            .group_by(a.session)
        )
        with self.read() as conn:
            return [tuple(r) for r in conn.execute(stmt)]

    #
    # tasks / task_runs: the background tasks and their history (bujang.server.janitor)
    #
    def task_start(self, task: dict):
        with self.write() as conn:
            conn.execute(
                tasks_table.insert().prefix_with("OR REPLACE"),
                {
                    "id": task["id"],
                    "name": task["name"],
                    "kind": task["kind"],
                    "cluster": task.get("cluster"),
                    "started": float(task["started"]),
                    "pid": os.getpid(),
                    "detail": json.dumps(task.get("detail") or {}, default=str),
                    "parent": task.get("parent"),
                },
            )

    def task_end(self, run: dict, keep: bool = True):
        """The task is over: out of `tasks`, into `task_runs` (unless not `keep`)"""
        with self.write() as conn:
            conn.execute(delete(tasks_table).where(tasks_table.c.id == run["id"]))
            if not keep:
                return
            conn.execute(
                task_runs_table.insert().prefix_with("OR REPLACE"),
                {
                    "id": run["id"],
                    "name": run["name"],
                    "kind": run["kind"],
                    "cluster": run.get("cluster"),
                    "direction": run.get("direction"),
                    "started": float(run["started"]),
                    "ended": float(run["ended"]),
                    "duration": float(run["duration"]),
                    "waited": run.get("waited"),
                    "status": run["status"],
                    "error": run.get("error"),
                    "detail": json.dumps(run.get("detail") or {}, default=str),
                    "bytes_in": run.get("bytes_in"),
                    "bytes_out": run.get("bytes_out"),
                    "parent": run.get("parent"),
                },
            )

    @staticmethod
    def _task_row(row: dict) -> dict:
        if "detail" in row:
            row["detail"] = _loads(row["detail"]) or {}
        return row

    def active_tasks(self) -> list[dict]:
        """The tasks running now, oldest first; the ones of a process that is gone are dropped"""
        parent = tasks_table.alias("parent_task")
        stmt = (
            select(tasks_table, parent.c.name.label("parent_name"))
            .outerjoin(parent, parent.c.id == tasks_table.c.parent)
            .order_by(tasks_table.c.started)
        )
        rows = [self._task_row(r) for r in self._all(stmt)]
        dead = [r["id"] for r in rows if r.get("pid") and not _alive(r["pid"])]
        if dead:
            with self.write() as conn:
                conn.execute(delete(tasks_table).where(tasks_table.c.id.in_(dead)))
        return [r for r in rows if r["id"] not in dead]

    def task_runs(
        self,
        *,
        name: str | None = None,
        kind: str | None = None,
        cluster: str | None = None,
        status: str | None = None,
        since: float | None = None,
        limit: int | None = 200,
    ) -> list[dict]:
        """History, most recent first; `parent_name`: the task a step ran in (an rsync of a sync)"""
        t = task_runs_table.c
        # the parent is in task_runs once over, in tasks while it runs (its rsync ended before it)
        parent = task_runs_table.alias("parent_run")
        running = tasks_table.alias("parent_task")
        stmt = (
            select(task_runs_table, func.coalesce(parent.c.name, running.c.name).label("parent_name"))
            .outerjoin(parent, parent.c.id == t.parent)
            .outerjoin(running, running.c.id == t.parent)
        )
        for column, value in ((t.name, name), (t.kind, kind), (t.cluster, cluster), (t.status, status)):
            if value:
                stmt = stmt.where(column == value)
        if since is not None:
            stmt = stmt.where(t.started >= float(since))
        stmt = stmt.order_by(t.started.desc())
        if limit is not None:
            stmt = stmt.limit(int(limit))
        return [self._task_row(r) for r in self._all(stmt)]

    def task_stats(self, since: float) -> list[dict]:
        """Per (name, kind, cluster) since `since`: runs, failures, total / mean / p95 / max duration,
        time spent waiting for the cluster, bytes moved, the end and the status of the last run"""
        t = task_runs_table.c
        total = func.sum(t.duration).label("total")
        stmt = (
            select(
                t.name,
                t.kind,
                t.cluster,
                func.count().label("runs"),
                func.sum(case((t.status.in_(["ok", "skipped"]), 0), else_=1)).label("failures"),
                total,
                func.avg(t.duration).label("mean"),
                func.max(t.duration).label("max"),
                func.sum(func.coalesce(t.waited, 0)).label("waited"),
                func.max(t.ended).label("last"),
                func.sum(t.bytes_in).label("bytes_in"),
                func.sum(t.bytes_out).label("bytes_out"),
            )
            .where(t.started >= float(since))
            .group_by(t.name, t.kind, t.cluster)
            .order_by(total.desc())
        )
        with self.read() as conn:
            rows = [dict(r._mapping) for r in conn.execute(stmt)]
            for row in rows:
                same = (
                    t.started >= float(since),
                    t.name == row["name"],
                    t.kind == row["kind"],
                    func.coalesce(t.cluster, "") == (row["cluster"] or ""),
                )
                # SQLite has no percentile: the p95 is the duration at that rank
                n = row["runs"]
                p95 = conn.execute(
                    select(t.duration).where(*same).order_by(t.duration).limit(1).offset(min(n - 1, int(0.95 * n)))
                ).first()
                row["p95"] = p95[0] if p95 else None
                last = conn.execute(select(t.status).where(*same).order_by(t.started.desc()).limit(1)).first()
                row["last_status"] = last[0] if last else None
                # the tasks its runs ran in (an rsync: its sync, its book keeping), most runs first;
                # name None: the runs on their own
                parent = task_runs_table.alias("parent_run")
                row["parents"] = [
                    {"name": name, "runs": count}
                    for name, count in conn.execute(
                        select(parent.c.name, func.count())
                        .select_from(task_runs_table.outerjoin(parent, parent.c.id == t.parent))
                        .where(*same)
                        .group_by(parent.c.name)
                        .order_by(func.count().desc())
                    )
                ]
        return rows

    def periodic_runs(self, since: float) -> list[dict]:
        """The runs of the periodic tasks that ended after `since` (not their steps), oldest first, each
        with the time its steps waited for their cluster's queue (``waited``)"""
        t = task_runs_table.c
        runs = self._all(
            select(t.id, t.name, t.cluster, t.started, t.ended, t.status, t.error, t.bytes_in, t.bytes_out)
            # a step of a periodic task (the index of the reindex) is in its task's bar
            .where(t.kind == "periodic", t.parent.is_(None), t.ended >= float(since))
            .order_by(t.started)
        )
        waited = dict(
            self._all_tuples(
                select(t.parent, func.sum(t.waited))
                .where(t.parent.is_not(None), t.waited.is_not(None), t.started >= float(since) - 3600)
                .group_by(t.parent)
            )
        )
        for run in runs:
            run["waited"] = waited.get(run["id"])
        return runs

    def last_task_run(self, name: str, cluster: str | None = None, status: str | None = None) -> dict | None:
        rows = self.task_runs(name=name, cluster=cluster, status=status, limit=1)
        return rows[0] if rows else None

    def prune_task_runs(self, older_than: float) -> int:
        with self.write() as conn:
            return conn.execute(delete(task_runs_table).where(task_runs_table.c.started < float(older_than))).rowcount

    #
    # periodic: the rows of bujang.server.periodic
    #
    def periodic_register(self, id: str, name: str, cluster: str | None, interval: float | None, first: float | None):
        """Add or update a task; an existing row keeps its next run unless `first` is sooner"""
        t = periodic_table
        with self.write() as conn:
            row = conn.execute(select(t.c.next_run).where(t.c.id == id)).first()
            if row is None:
                conn.execute(t.insert(), {"id": id, "name": name, "cluster": cluster, "interval": interval,
                                          "next_run": first})  # fmt: skip
                return
            values = {"name": name, "cluster": cluster, "interval": interval}
            if first is not None and (row[0] is None or first < row[0]):
                values["next_run"] = first
            elif row[0] is None and interval:
                values["next_run"] = time.time()
            conn.execute(update(t).where(t.c.id == id).values(**values))

    def periodic_retain(self, ids: Iterable[str], prefix: str):
        """Remove the rows starting with `prefix` that are not in `ids` (a cluster removed)"""
        t = periodic_table
        ids = list(ids)
        with self.write() as conn:
            conn.execute(delete(t).where(t.c.id.startswith(prefix, autoescape=True), t.c.id.not_in(ids)))

    def periodic_claim(self, ids: Iterable[str], now: float, ttl: dict[str, float], pid: int) -> list[dict]:
        """The rows of `ids` that are due (next_run or requested passed) and not running: marked
        running by this caller (a token each)"""
        t = periodic_table
        ids = list(ids)
        due = or_(t.c.next_run <= now, t.c.requested <= now)
        free = or_(t.c.running_until.is_(None), t.c.running_until < now)
        claimed = []
        with self.write() as conn:
            rows = conn.execute(select(t).where(t.c.id.in_(ids), due, free)).all()
            for row in rows:
                row = dict(row._mapping)
                token = uuid.uuid4().hex
                conn.execute(
                    update(t).where(t.c.id == row["id"]).values(
                        running=token, running_pid=pid, running_until=now + ttl.get(row["id"], 600),
                        last_started=now,
                    )
                )  # fmt: skip
                row.update(running=token, last_started=now)
                claimed.append(row)
        return claimed

    def periodic_finish(self, row: dict, status: str, error: str | None, next_run: float | None, result=None):
        """The end of a run claimed by `periodic_claim`. A request made while it ran stays (another
        run follows); a `next_run` changed while it ran (the task rescheduled itself) is kept"""
        t = periodic_table
        now = time.time()
        with self.write() as conn:
            cur = conn.execute(select(t).where(t.c.id == row["id"])).first()
            if cur is None:
                return
            cur = dict(cur._mapping)
            values = {"last_ended": now, "last_status": status, "last_error": error,
                      "result": json.dumps(result, default=str)}  # fmt: skip
            if cur["running"] == row["running"]:
                values.update(running=None, running_pid=None, running_until=None)
            if cur["requested"] is not None and cur["requested"] <= row["last_started"]:
                values.update(requested=None, forced=0)
            if cur["next_run"] == row["next_run"]:
                values["next_run"] = next_run
            conn.execute(update(t).where(t.c.id == row["id"]).values(**values))

    def periodic_request(self, ids: Iterable[str], force: bool = False, min_gap: float = 0) -> list[str]:
        """Ask for a run of `ids` now; with `min_gap`, not when one started less than that ago. The
        ids asked for"""
        t = periodic_table
        now = time.time()
        asked = []
        with self.write() as conn:
            for row in conn.execute(select(t.c.id, t.c.last_started, t.c.requested).where(t.c.id.in_(list(ids)))):
                if min_gap and row.last_started and now - row.last_started < min_gap:
                    continue
                values = {"requested": row.requested or now}
                if force:
                    values["forced"] = 1
                conn.execute(update(t).where(t.c.id == row.id).values(**values))
                asked.append(row.id)
        return asked

    def periodic_set_next(self, id: str, next_run: float | None):
        with self.write() as conn:
            conn.execute(update(periodic_table).where(periodic_table.c.id == id).values(next_run=next_run))

    def periodic_rows(self, ids: Iterable[str] | None = None) -> list[dict]:
        t = periodic_table
        query = select(t).order_by(t.c.id)
        if ids is not None:
            query = query.where(t.c.id.in_(list(ids)))
        rows = self._all(query)
        for row in rows:
            row["result"] = _loads(row["result"]) if row.get("result") else None
        return rows

    def periodic_next_due(self, ids: Iterable[str]) -> float | None:
        """The soonest next_run / requested of `ids` that are not running"""
        t = periodic_table
        now = time.time()
        free = or_(t.c.running_until.is_(None), t.c.running_until < now)
        with self.read() as conn:
            row = conn.execute(
                select(func.min(t.c.next_run), func.min(t.c.requested)).where(t.c.id.in_(list(ids)), free)
            ).first()
        values = [v for v in (row or ()) if v is not None]
        return min(values) if values else None

    #
    # sync_queue: one rsync per cluster at a time, in the order they asked
    #
    def queue_join(self, ticket: dict):
        with self.write() as conn:
            conn.execute(
                sync_queue_table.insert(),
                {
                    "id": ticket["id"],
                    "cluster": ticket["cluster"],
                    "what": ticket.get("what"),
                    "queued": float(ticket["queued"]),
                    "pid": os.getpid(),
                    "started": None,
                    "expires": float(ticket["expires"]),
                },
            )

    def queue_try_start(self, ticket_id: str, cluster: str, ttl: float) -> bool:
        """True (and the ticket marked started) when it is the first live ticket of its cluster"""
        q = sync_queue_table.c
        now = time.time()
        with self.write() as conn:
            # rowid: the order the tickets were inserted in (their `queued` time is taken before)
            rows = conn.execute(
                select(q.id, q.pid, q.expires, q.started).where(q.cluster == cluster).order_by(literal_column("rowid"))
            ).all()
            live = []
            for other, pid, expires, started in rows:
                if other != ticket_id and (expires < now or (pid and not _alive(pid))):
                    # a holder or a waiter that died or overstayed: out of the way
                    conn.execute(delete(sync_queue_table).where(q.id == other))
                    continue
                live.append((other, started))
            # nobody holds the cluster, and this ticket is the first of the ones waiting
            if any(started is not None for other, started in live if other != ticket_id):
                return False
            if not live or live[0][0] != ticket_id:
                return False
            conn.execute(update(sync_queue_table).where(q.id == ticket_id).values(started=now, expires=now + ttl))
            return True

    def queue_touch(self, ticket_id: str, expires: float):
        """A waiter is still there: its ticket lives on"""
        with self.write() as conn:
            conn.execute(
                update(sync_queue_table).where(sync_queue_table.c.id == ticket_id).values(expires=float(expires))
            )

    def queue_leave(self, ticket_id: str):
        with self.write() as conn:
            conn.execute(delete(sync_queue_table).where(sync_queue_table.c.id == ticket_id))

    def queue(self) -> list[dict]:
        q = sync_queue_table.c
        return self._all(select(sync_queue_table).order_by(q.cluster, q.queued))

    #
    # The tables, for the settings page
    #
    def table_stats(self) -> list[dict]:
        with self.read() as conn:
            return _table_stats(conn)


def _table_stats(conn: Connection) -> list[dict]:
    """The tables of a database and their rows"""
    names = sorted(inspect(conn).get_table_names())
    return [
        {"name": n, "rows": conn.execute(select(func.count()).select_from(table_clause(n))).scalar()} for n in names
    ]


def _alive(pid: int) -> bool:
    """The process `pid` runs (on this machine: the processes sharing state.db are local)"""
    if pid == os.getpid():
        return True
    if os.name == "nt":
        # os.kill(pid, 0) terminates the process on Windows
        from .fakeslurm_exec.windows import process_running

        return process_running(pid)
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (OSError, ValueError):
        # PermissionError: it exists
        return True
    return True


def sqlite_tables(path: str) -> list[dict]:
    """The tables of a SQLite file and their rows, read only (the settings page); [] without the file"""
    if not os.path.exists(path):
        return []
    # read only: never creates or changes the file
    engine = create_engine(
        "sqlite://",
        creator=lambda: sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5, check_same_thread=False),
    )
    try:
        with engine.connect() as conn:
            return _table_stats(conn)
    finally:
        engine.dispose()
