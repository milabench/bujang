"""<local_cache>/state.db: what bujang keeps about the local cache, in SQLite.

* ``jobs``: the index of jobs/ (cluster, slurm id, state, the info / acc JSON, ...), read by the
  jobs page instead of every job folder. Derived from the folders: a schema change rebuilds it
  (``INDEX_VERSION``), deleting state.db rebuilds it too.
* ``links``: what the organizer folders hold (organizer, value, job), for the filters of the UI.
* ``kv``: small state: rate limits of the rsyncs, book keeping, the update check; ``leases`` in it
  replace the lock files (organize, migrate).
* ``activity``: the agent activity log (MCP calls and notes). Not derived from anything: kept
  across index rebuilds.

The fake slurm of the local clusters has a database of its own (<local_cache>/fakeslurm.db).
One connection per thread, WAL: the server and the CLI commands share the file.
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

FILENAME = "state.db"
# bump when the jobs / links tables change: they are dropped and rebuilt from the folders
INDEX_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated REAL
);
CREATE TABLE IF NOT EXISTS activity (
    id TEXT PRIMARY KEY,
    ts REAL NOT NULL,
    session TEXT,
    kind TEXT,
    write INTEGER,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS activity_ts ON activity (ts);
CREATE INDEX IF NOT EXISTS activity_session ON activity (session, ts);
"""

_INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    jr_job_id TEXT PRIMARY KEY,
    folder TEXT NOT NULL,
    kind TEXT NOT NULL,
    cluster TEXT,
    slurm_id TEXT,
    experiment TEXT,
    settled INTEGER NOT NULL DEFAULT 0,
    created REAL,
    modified REAL,
    signature TEXT,
    indexed REAL,
    info TEXT,
    acc TEXT,
    agent TEXT,
    important INTEGER NOT NULL DEFAULT 0,
    groups TEXT
);
CREATE INDEX IF NOT EXISTS jobs_modified ON jobs (modified);
CREATE INDEX IF NOT EXISTS jobs_cluster ON jobs (cluster, settled);
CREATE TABLE IF NOT EXISTS links (
    organizer TEXT NOT NULL,
    value TEXT NOT NULL,
    jr_job_id TEXT NOT NULL,
    path TEXT NOT NULL,
    PRIMARY KEY (organizer, path)
);
CREATE INDEX IF NOT EXISTS links_job ON links (jr_job_id);
"""

_JSON_COLUMNS = ("info", "acc", "agent", "groups")


def _loads(text):
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


class StateDB:
    """The SQLite file of a local cache (see the module docstring)"""

    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._all_lock = threading.Lock()
        self.rebuilt = False
        # executescript commits on its own: the schema is set up outside of a transaction
        db = self.connect()
        db.executescript(_SCHEMA)
        row = db.execute("SELECT value FROM kv WHERE key = 'index_version'").fetchone()
        if row is None or _loads(row[0]) != INDEX_VERSION:
            db.executescript("DROP TABLE IF EXISTS jobs; DROP TABLE IF EXISTS links;")
            db.execute("DELETE FROM kv WHERE key LIKE 'index:%'")
            self.rebuilt = True
        db.executescript(_INDEX_SCHEMA)
        self.set("index_version", INDEX_VERSION)

    #
    # Connections
    #
    def connect(self) -> sqlite3.Connection:
        db = getattr(self._local, "db", None)
        if db is None:
            db = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("PRAGMA busy_timeout=30000")
            self._local.db = db
            with self._all_lock:
                self._all.append(db)
        return db

    @contextmanager
    def transaction(self, immediate: bool = True):
        """A write transaction (BEGIN IMMEDIATE: one writer at a time, readers go on)"""
        db = self.connect()
        if db.in_transaction:
            yield db
            return
        db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield db
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")

    def close(self):
        db = getattr(self._local, "db", None)
        if db is not None:
            db.close()
            self._local.db = None

    def close_all(self):
        """Every connection (bujang stops): the last one to close removes the -wal and -shm files"""
        with self._all_lock:
            connections, self._all = self._all, []
        for db in connections:
            try:
                db.close()
            except sqlite3.Error:
                pass
        self._local = threading.local()

    #
    # kv: small state
    #
    @staticmethod
    def _set(db, key, value):
        db.execute(
            "INSERT INTO kv (key, value, updated) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated = excluded.updated",
            (key, json.dumps(value), time.time()),
        )

    def get(self, key: str, default: Any = None) -> Any:
        row = self.connect().execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return default if row is None else _loads(row[0])

    def set(self, key: str, value: Any):
        with self.transaction() as db:
            self._set(db, key, value)

    def delete(self, key: str):
        with self.transaction() as db:
            db.execute("DELETE FROM kv WHERE key = ?", (key,))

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
        with self.transaction() as db:
            row = db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
            last = (_loads(row[0]) or {}).get("last", 0) if row else 0
            if now - float(last or 0) <= interval:
                return False
            self._set(db, key, {"last": now})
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
            with self.transaction() as db:
                row = db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
                current = _loads(row[0]) if row else None
                if not current or current.get("until", 0) < now:
                    self._set(db, key, {"token": token, "until": now + ttl, "pid": os.getpid()})
                    got = True
            if got or time.time() >= end:
                break
            time.sleep(0.2)
        try:
            yield got
        finally:
            if got:
                with self.transaction() as db:
                    row = db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
                    if row and (_loads(row[0]) or {}).get("token") == token:
                        db.execute("DELETE FROM kv WHERE key = ?", (key,))

    #
    # jobs: the index of jobs/
    #
    def upsert_jobs(self, rows: Iterable[dict]):
        rows = list(rows)
        if not rows:
            return
        columns = (
            "jr_job_id", "folder", "kind", "cluster", "slurm_id", "experiment", "settled", "created",
            "modified", "signature", "indexed", "info", "acc", "agent", "important", "groups",
        )  # fmt: skip
        values = []
        for row in rows:
            row = {**row, "indexed": time.time()}
            for name in _JSON_COLUMNS:
                if row.get(name) is not None and not isinstance(row[name], str):
                    row[name] = json.dumps(row[name])
            row["settled"] = int(bool(row.get("settled")))
            row["important"] = int(bool(row.get("important")))
            values.append(tuple(row.get(c) for c in columns))
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{c} = excluded.{c}" for c in columns[1:])
        with self.transaction() as db:
            db.executemany(
                f"INSERT INTO jobs ({', '.join(columns)}) VALUES ({placeholders}) "
                f"ON CONFLICT(jr_job_id) DO UPDATE SET {updates}",
                values,
            )

    def remove_jobs(self, ids: Iterable[str]):
        ids = list(ids)
        if ids:
            with self.transaction() as db:
                db.executemany("DELETE FROM jobs WHERE jr_job_id = ?", [(i,) for i in ids])
                db.executemany("DELETE FROM links WHERE jr_job_id = ?", [(i,) for i in ids])

    def signatures(self) -> dict[str, str]:
        """jr_job_id -> signature of the folder when it was indexed"""
        return dict(self.connect().execute("SELECT jr_job_id, signature FROM jobs").fetchall())

    @staticmethod
    def _row(cursor, row) -> dict:
        out = {d[0]: v for d, v in zip(cursor.description, row)}
        for name in _JSON_COLUMNS:
            if name in out:
                out[name] = _loads(out[name])
        if "settled" in out:
            out["settled"] = bool(out["settled"])
        return out

    def job(self, jr_job_id: str) -> dict | None:
        cursor = self.connect().execute("SELECT * FROM jobs WHERE jr_job_id = ?", (jr_job_id,))
        row = cursor.fetchone()
        return None if row is None else self._row(cursor, row)

    def jobs(self, *, kind: str | None = "job", limit: int | None = None, ids: Iterable[str] | None = None) -> list:
        """Most recently modified first"""
        sql, args = "SELECT * FROM jobs WHERE 1 = 1", []
        if kind is not None:
            sql += " AND kind = ?"
            args.append(kind)
        if ids is not None:
            ids = list(ids)
            sql += f" AND jr_job_id IN ({', '.join('?' for _ in ids)})"
            args.extend(ids)
        sql += " ORDER BY modified DESC"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        cursor = self.connect().execute(sql, args)
        return [self._row(cursor, row) for row in cursor.fetchall()]

    def clusters(self, active_only: bool = True) -> set[str | None]:
        sql = "SELECT DISTINCT cluster FROM jobs WHERE kind = 'job'"
        if active_only:
            sql += " AND settled = 0"
        return {row[0] for row in self.connect().execute(sql).fetchall()}

    def find_slurm_job(self, slurm_id: str) -> set[str | None]:
        rows = self.connect().execute("SELECT cluster FROM jobs WHERE slurm_id = ?", (str(slurm_id),)).fetchall()
        return {row[0] for row in rows}

    def count_jobs(self) -> int:
        return self.connect().execute("SELECT COUNT(*) FROM jobs").fetchone()[0]

    #
    # links: the organizer folders
    #
    def set_links(self, organizer: str, links: Iterable[tuple[str, str, str]], job_ids: Iterable[str] | None = None):
        """Links (value, jr_job_id, path) of an organizer: all of them (job_ids None), or the ones of `job_ids`"""
        links = list(links)
        with self.transaction() as db:
            if job_ids is None:
                db.execute("DELETE FROM links WHERE organizer = ?", (organizer,))
            else:
                db.executemany(
                    "DELETE FROM links WHERE organizer = ? AND jr_job_id = ?", [(organizer, j) for j in job_ids]
                )
            db.executemany(
                "INSERT OR REPLACE INTO links (organizer, value, jr_job_id, path) VALUES (?, ?, ?, ?)",
                [(organizer, value, job, path) for value, job, path in links],
            )

    def job_links(self, organizer: str, jr_job_id: str) -> list[str]:
        """The link paths of a job in an organizer folder"""
        rows = (
            self.connect()
            .execute("SELECT path FROM links WHERE organizer = ? AND jr_job_id = ?", (organizer, jr_job_id))
            .fetchall()
        )
        return [r[0] for r in rows]

    def job_groups(self) -> dict[str, int]:
        """The manual groups of the jobs (meta/groups.txt) and their number of jobs"""
        out: dict[str, int] = {}
        for (text,) in self.connect().execute("SELECT groups FROM jobs WHERE groups IS NOT NULL").fetchall():
            for name in _loads(text) or []:
                out[name] = out.get(name, 0) + 1
        return dict(sorted(out.items()))

    def groups(self, organizer: str) -> list[dict]:
        rows = (
            self.connect()
            .execute("SELECT value, jr_job_id FROM links WHERE organizer = ? ORDER BY value, jr_job_id", (organizer,))
            .fetchall()
        )
        out: dict[str, set[str]] = {}
        for value, job in rows:
            out.setdefault(value, set()).add(job)
        return [{"value": v, "jobs": sorted(jobs)} for v, jobs in out.items() if v]

    #
    # activity: the agent log
    #
    def add_activity(self, event: dict):
        with self.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO activity (id, ts, session, kind, write, data) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    event["id"],
                    float(event["ts"]),
                    event.get("session"),
                    event.get("kind"),
                    int(bool(event.get("write"))),
                    json.dumps(event, default=str),
                ),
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
        sql, args = "SELECT data FROM activity WHERE 1 = 1", []
        if session:
            sql += " AND session = ?"
            args.append(session)
        if since is not None:
            sql += " AND ts > ?"
            args.append(float(since))
        if kinds:
            kinds = list(kinds)
            sql += f" AND kind IN ({', '.join('?' for _ in kinds)})"
            args.extend(kinds)
        if writes:
            # what changed something, and the notes
            sql += " AND (write = 1 OR kind = 'note')"
        sql += " ORDER BY ts DESC, id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        rows = self.connect().execute(sql, args).fetchall()
        return [json.loads(r[0]) for r in reversed(rows)]

    def activity_sessions(self) -> list[tuple[str, int, float, float]]:
        """(session, events, first ts, last ts)"""
        return (
            self.connect()
            .execute(
                "SELECT session, COUNT(*), MIN(ts), MAX(ts) FROM activity WHERE session IS NOT NULL GROUP BY session"
            )
            .fetchall()
        )
