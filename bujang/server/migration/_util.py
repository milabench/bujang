"""Helpers of the migrations"""

from sqlalchemy import inspect
from sqlalchemy.engine import Connection


def has_column(conn: Connection, table: str, column: str) -> bool:
    inspector = inspect(conn)
    return not inspector.has_table(table) or column in {c["name"] for c in inspector.get_columns(table)}
