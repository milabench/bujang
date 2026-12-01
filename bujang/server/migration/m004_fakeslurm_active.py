"""fakeslurm.db: slurm_jobs got `active` (the jobs that are not over, what the scheduler looks at)"""

from ._util import has_column

DATABASE = "fakeslurm"


def needed(conn) -> bool:
    return not has_column(conn, "slurm_jobs", "active")


def apply(conn):
    conn.exec_driver_sql("ALTER TABLE slurm_jobs ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
    conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS slurm_jobs_active ON slurm_jobs (active)")
