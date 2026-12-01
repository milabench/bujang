"""state.db -> fakeslurm.db: the fake slurm kept its jobs in a slurm_jobs table of state.db before it had a
file of its own. They move to fakeslurm.db with their ids (new jobs go on from the last one), and the
table of state.db is dropped. Two files: run by ``migration.move_fake_slurm_jobs``, not ``migrate``"""

from __future__ import annotations

import json
import os

from sqlalchemy import MetaData, Table, create_engine, inspect, select

DATABASE = "state"


def needed(conn) -> bool:
    return inspect(conn).has_table("slurm_jobs")


def move(state_path: str, slurm) -> int:
    from ..fakeslurm import _active, slurm_jobs_table

    if not os.path.exists(state_path) or os.path.abspath(state_path) == slurm.database:
        return 0
    src = create_engine(f"sqlite:///{state_path}", connect_args={"timeout": 30})
    try:
        with src.begin() as old:
            if not needed(old):
                return 0
            legacy = Table("slurm_jobs", MetaData(), autoload_with=old)
            rows = old.execute(select(legacy.c.job_id, legacy.c.data)).all()
            if rows:
                with slurm._locked() as conn:
                    conn.execute(
                        slurm_jobs_table.insert().prefix_with("OR IGNORE"),
                        [
                            {"job_id": job_id, "data": data, "active": int(bool(job.get("state")) and _active(job))}
                            for job_id, data in rows
                            for job in [json.loads(data)]
                        ],
                    )
            legacy.drop(old)
        return len(rows)
    finally:
        src.dispose()
