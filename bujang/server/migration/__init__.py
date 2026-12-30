"""Database format migrations: bring the SQLite files of an older bujang to the current format, at start up.

bujang's modules declare the current schema only (``state.py``: state.db, ``fakeslurm.py``: fakeslurm.db).
Telling an older format apart and changing it is done here, and only here, one module per migration:

* ``DATABASE``: the file it applies to, ``"state"`` or ``"fakeslurm"``, or ``"scheduled"`` for the
  scheduled jobs of a standalone bujang (``Bujang.create_tables``);
* ``needed(conn) -> bool``: the file is in the older format (a missing column, an old name, ...);
* ``apply(conn)``: change it. It runs in the transaction that opens the file, after the tables that are
  missing were created in the current format, so a new file needs nothing.

``MIGRATIONS`` lists them in the order they run. A new one gets the next number, and a test that opens
a file in the older format (tests/unit/test_migration.py). A migration stays as long as a file that
needs it may be around: it is cheap when not needed.

``bujang migrate db`` lists (and applies, --write) what the files of a local cache need.

The scheduled jobs (``bujang.models``) live in the host's database: alembic migrates that one.
"""

from __future__ import annotations

import logging
from types import ModuleType

from sqlalchemy.engine import Connection

from . import (
    index_version,
    m001_task_runs_bytes,
    m002_full_sync_task_name,
    m003_periodic_result,
    m004_fakeslurm_active,
    m005_fakeslurm_jobs_out_of_state,
    m006_task_parent,
    m007_scheduled_pipeline,
    m008_fakeslurm_priority,
)

log = logging.getLogger("bujang")

MIGRATIONS: tuple[ModuleType, ...] = (
    index_version,
    m001_task_runs_bytes,
    m002_full_sync_task_name,
    m003_periodic_result,
    m004_fakeslurm_active,
    m006_task_parent,
    m007_scheduled_pipeline,
    m008_fakeslurm_priority,
)

# the name `migrate` returns when the index tables were dropped (to be rebuilt from jobs/)
INDEX_REBUILT = index_version.__name__.rsplit(".", 1)[-1]


def migrate(conn: Connection, database: str) -> list[str]:
    """Apply the migrations of `database` ("state", "fakeslurm" or "scheduled") that the file opened by `conn` needs;
    the names of the ones applied"""
    applied = []
    for migration in MIGRATIONS:
        if migration.DATABASE != database or not migration.needed(conn):
            continue
        name = migration.__name__.rsplit(".", 1)[-1]
        migration.apply(conn)
        applied.append(name)
        if name != INDEX_REBUILT:
            log.info("bujang: %s.db migrated (%s)", database, name)
    return applied


def move_fake_slurm_jobs(state_path: str, slurm) -> int:
    """The fake slurm kept its jobs in state.db before it had fakeslurm.db: move them (their ids go on).
    `slurm` is the FakeSlurm of fakeslurm.db; the number of jobs moved"""
    return m005_fakeslurm_jobs_out_of_state.move(state_path, slurm)
