"""bujang.server.migration: files of an older format are brought to the current one when opened"""

import pkgutil
import sqlite3

import bujang.server.migration as M
from bujang.server import fakeslurm as F
from bujang.server.state import StateDB


def _columns(path, table):
    db = sqlite3.connect(path)
    try:
        return {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
    finally:
        db.close()


def _sql(path, *statements):
    db = sqlite3.connect(path)
    for statement in statements:
        db.execute(statement)
    db.commit()
    db.close()


def test_every_migration_is_listed():
    names = {m.name for m in pkgutil.iter_modules(M.__path__) if not m.name.startswith("_")}
    listed = {m.__name__.rsplit(".", 1)[-1] for m in M.MIGRATIONS}
    # m005 moves rows between two files: run by move_fake_slurm_jobs, not by migrate
    assert names - listed == {"m005_fakeslurm_jobs_out_of_state"}
    for m in M.MIGRATIONS:
        assert m.DATABASE in ("state", "fakeslurm") and callable(m.needed) and callable(m.apply)


def test_a_new_state_file_needs_nothing_but_its_index(tmp_path):
    path = str(tmp_path / "state.db")
    db = StateDB(path)
    assert db.rebuilt
    db.close_all()
    with StateDB(path).engine.begin() as conn:
        assert [m for m in M.MIGRATIONS if m.DATABASE == "state" and m.needed(conn)] == []


def test_old_state_file(tmp_path):
    path = str(tmp_path / "state.db")
    StateDB(path).close_all()
    # the format of an older bujang: no bytes columns, no periodic result, the old task names
    _sql(
        path,
        "ALTER TABLE task_runs DROP COLUMN bytes_in",
        "ALTER TABLE task_runs DROP COLUMN bytes_out",
        "ALTER TABLE periodic DROP COLUMN result",
        "ALTER TABLE task_runs DROP COLUMN parent",
        "ALTER TABLE tasks DROP COLUMN parent",
        "INSERT INTO task_runs (id, name, kind, started, ended, duration, status)"
        " VALUES ('r1', 'sync', 'periodic', 1, 2, 1, 'ok'), ('r2', 'job sync', 'periodic', 3, 4, 1, 'ok')",
        # a full sync and the full rsync it ran, recorded before the parent column; a page's rsync at the
        # same time is not the sync's
        "INSERT INTO task_runs (id, name, kind, cluster, started, ended, duration, status) VALUES"
        " ('s1', 'full sync', 'periodic', 'alpha', 10, 20, 10, 'ok'),"
        " ('f1', 'rsync full', 'rsync', 'alpha', 11, 19, 8, 'ok'),"
        " ('f2', 'rsync full', 'rsync', 'beta', 11, 19, 8, 'ok'),"
        " ('j1', 'rsync job', 'rsync', 'alpha', 12, 13, 1, 'ok')",
    )
    assert "bytes_in" not in _columns(path, "task_runs") and "result" not in _columns(path, "periodic")

    db = StateDB(path)
    assert {"bytes_in", "bytes_out"} <= _columns(path, "task_runs")
    assert "result" in _columns(path, "periodic")
    assert "parent" in _columns(path, "task_runs") and "parent" in _columns(path, "tasks")
    runs = {r["id"]: r for r in db.task_runs(limit=10)}
    assert runs["f1"]["parent"] == "s1" and runs["f1"]["parent_name"] == "full sync"
    assert runs["f2"]["parent"] is None and runs["j1"]["parent"] is None
    assert {r["name"] for r in runs.values() if r["kind"] == "periodic"} == {"full sync"}
    # the index version did not change: the index is kept
    assert not db.rebuilt
    # and it works in the current format
    db.periodic_register("t", "test", None, 60, 1.0)
    (row,) = db.periodic_claim(["t"], 2.0, {}, 1)
    db.periodic_finish(row, "ok", None, None, {"n": 1})
    assert db.periodic_rows(["t"])[0]["result"] == {"n": 1}


def test_old_fakeslurm_file(tmp_path):
    path = str(tmp_path / "fakeslurm.db")
    _sql(path, "CREATE TABLE slurm_jobs (job_id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)")
    fake = F.FakeSlurm(path)
    try:
        fake.engine  # noqa: B018 (opens the file)
        assert "active" in _columns(path, "slurm_jobs")
    finally:
        fake.close()
