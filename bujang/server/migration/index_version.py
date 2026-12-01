"""state.db: the index tables (jobs, links) are derived from jobs/. When their schema changes
(``state.INDEX_VERSION`` bumped), or in a new file, they are dropped, to be created again and filled from
the job folders. The other tables are kept."""

from sqlalchemy import delete, select

DATABASE = "state"


def _version(conn):
    from ..state import _loads, kv_table

    row = conn.execute(select(kv_table.c.value).where(kv_table.c.key == "index_version")).first()
    return None if row is None else _loads(row[0])


def needed(conn) -> bool:
    from ..state import INDEX_VERSION

    return _version(conn) != INDEX_VERSION


def apply(conn):
    from ..state import _INDEX_TABLES, INDEX_VERSION, StateDB, kv_table

    for table in _INDEX_TABLES:
        table.drop(conn, checkfirst=True)
    conn.execute(delete(kv_table).where(kv_table.c.key.like("index:%")))
    StateDB._set(conn, "index_version", INDEX_VERSION)
