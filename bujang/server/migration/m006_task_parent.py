"""state.db: tasks and task_runs got the task that ran them (parent: the id of the sync or book keeping
an rsync ran in), so the Janitor page shows a step under its task instead of as a task of its own.

The history recorded before has no parent: a full rsync gets the periodic run of its cluster that it
ran within (its sync, its book keeping). Only the full rsyncs: they are only run by those (and the CLI),
where an ssh or another rsync may come from a page at the same time."""

from ._util import has_column

DATABASE = "state"
TABLES = ("tasks", "task_runs")

BACKFILL = """
UPDATE task_runs SET parent = (
    SELECT p.id FROM task_runs AS p
    WHERE p.kind = 'periodic' AND p.cluster = task_runs.cluster
      AND p.started <= task_runs.started AND p.ended >= task_runs.ended
    ORDER BY p.started DESC LIMIT 1
)
WHERE parent IS NULL AND name = 'rsync full' AND cluster IS NOT NULL
"""


def needed(conn) -> bool:
    return not all(has_column(conn, table, "parent") for table in TABLES)


def apply(conn):
    for table in TABLES:
        if not has_column(conn, table, "parent"):
            conn.exec_driver_sql(f'ALTER TABLE "{table}" ADD COLUMN parent TEXT')
    backfill(conn)


def backfill(conn) -> int:
    """The parent of the full rsyncs recorded without one; the number of runs looked at"""
    return conn.exec_driver_sql(BACKFILL).rowcount
