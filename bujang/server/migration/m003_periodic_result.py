"""state.db: the periodic table got the result of the last run (result: JSON)"""

from ._util import has_column

DATABASE = "state"


def needed(conn) -> bool:
    return not has_column(conn, "periodic", "result")


def apply(conn):
    conn.exec_driver_sql('ALTER TABLE "periodic" ADD COLUMN result TEXT')
