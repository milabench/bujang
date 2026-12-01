"""state.db: the periodic sync was recorded as "sync", then "job sync", before "full sync". The history
gets the current name, so the Janitor page shows one task"""

from sqlalchemy import exists, or_, select, update

DATABASE = "state"
OLD_NAMES = ("sync", "job sync")
NEW_NAME = "full sync"


def _tables():
    from ..state import task_runs_table, tasks_table

    return (task_runs_table, tasks_table)


def needed(conn) -> bool:
    return any(
        conn.execute(select(exists().where(t.c.name.in_(OLD_NAMES), t.c.kind == "periodic"))).scalar()
        for t in _tables()
    )


def apply(conn):
    for t in _tables():
        conn.execute(
            update(t).where(or_(*(t.c.name == n for n in OLD_NAMES)), t.c.kind == "periodic").values(name=NEW_NAME)
        )
