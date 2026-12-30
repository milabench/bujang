"""fakeslurm.db: the jobs got ``priority`` and ``nice`` (``sbatch --priority / --nice``, ``scontrol update``).
The jobs stored before get the default ones (bujang.server.fakeslurm.DEFAULT_PRIORITY, nice 0)."""

DATABASE = "fakeslurm"

# bujang.server.fakeslurm.DEFAULT_PRIORITY when the field appeared
_DEFAULT_PRIORITY = 1000
_MISSING = "json_extract(data, '$.state') IS NOT NULL AND json_type(data, '$.priority') IS NULL"


def needed(conn) -> bool:
    return conn.exec_driver_sql(f"SELECT 1 FROM slurm_jobs WHERE {_MISSING} LIMIT 1").first() is not None


def apply(conn):
    conn.exec_driver_sql(
        f"UPDATE slurm_jobs SET data = json_set(data, '$.priority', {_DEFAULT_PRIORITY}, '$.nice', 0) WHERE {_MISSING}"
    )
