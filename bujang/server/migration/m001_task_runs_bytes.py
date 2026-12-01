"""state.db: task_runs got the bytes moved by each task (bytes_in, bytes_out)"""

from ._util import has_column

DATABASE = "state"


def needed(conn) -> bool:
    return not (has_column(conn, "task_runs", "bytes_in") and has_column(conn, "task_runs", "bytes_out"))


def apply(conn):
    for column in ("bytes_in", "bytes_out"):
        if not has_column(conn, "task_runs", column):
            conn.exec_driver_sql(f'ALTER TABLE "task_runs" ADD COLUMN {column} INTEGER')
