"""The scheduled jobs (host database, ``bujang.models``) got ``pipeline``: a schedule can start a saved
pipeline instead of submitting a script.

Hosts that manage the database with alembic add the column with their own revision; this one brings the
database of a standalone bujang (``Bujang.create_tables``) to the same format."""

from ._util import has_column

DATABASE = "scheduled"


def needed(conn) -> bool:
    return not has_column(conn, "scheduled_jobs", "pipeline")


def apply(conn):
    conn.exec_driver_sql('ALTER TABLE "scheduled_jobs" ADD COLUMN pipeline VARCHAR(256)')
