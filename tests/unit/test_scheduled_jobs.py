"""Scheduled jobs: models, cron computation, template drift and the checker cycle."""

import hashlib
import time
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest
from conftest import make_bujang
from sqlalchemy import select
from sqlalchemy.orm import Session

from bujang.models import ScheduledJob, ScheduledJobRun
from bujang.server.scheduled import _utcnow, compute_next_run


@pytest.fixture
def bujang(tmp_path):
    b = make_bujang(tmp_path)
    b.submit_slurm = MagicMock(
        return_value={
            "success": True,
            "job_id": "12345",
            "jr_job_id": "test_abc",
            "message": "Submitted batch job 12345",
        }
    )
    return b


def _add(bujang, **kwargs):
    values = dict(
        name="job", enabled=True, cron_expression="0 0 * * *", cluster="alpha", script="echo test", sbatch_args=[]
    )
    values.update(kwargs)
    with Session(bujang.engine) as sess:
        sess.add(ScheduledJob(**values))
        sess.commit()


def _jobs(bujang):
    with Session(bujang.engine) as sess:
        return sess.execute(select(ScheduledJob)).scalars().all()


def _runs(bujang):
    with Session(bujang.engine) as sess:
        return sess.execute(select(ScheduledJobRun)).scalars().all()


class TestModels:
    def test_as_dict_all_fields(self):
        job = ScheduledJob(
            _id=1,
            name="test",
            enabled=True,
            cron_expression="0 0 * * *",
            cluster="alpha",
            script="#!/bin/bash\necho hi",
            sbatch_args=["--partition=long"],
            job_name_prefix="pfx",
            created_time=datetime(2026, 6, 11),
            modified_time=datetime(2026, 6, 11),
            next_run_time=datetime(2026, 6, 12),
            source_template="shared_run.sh",
            source_template_hash="abc123",
        )
        d = job.as_dict()
        assert d["name"] == "test"
        assert d["enabled"] is True
        assert d["sbatch_args"] == ["--partition=long"]
        assert d["next_run_time"] == "2026-06-12T00:00:00"
        assert d["last_run_time"] is None
        assert d["source_template"] == "shared_run.sh"
        assert d["source_template_hash"] == "abc123"

    def test_as_dict_null_dates(self):
        d = ScheduledJob(_id=2, name="x", cron_expression="0 0 * * *", cluster="alpha", script="echo").as_dict()
        for key in ("created_time", "modified_time", "last_run_time", "next_run_time"):
            assert d[key] is None
        assert d["source_template"] is None

    def test_run_as_dict(self):
        r = ScheduledJobRun(_id=1, scheduled_job_id=1, jr_job_id="jr1", slurm_job_id="999", status="submitted")
        assert r.as_dict()["status"] == "submitted" and r.as_dict()["error"] is None
        assert ScheduledJobRun(_id=2, scheduled_job_id=1, status="failed", error="boom").as_dict()["error"] == "boom"


class TestComputeNextRun:
    def test_daily(self):
        assert compute_next_run("0 0 * * *", datetime(2026, 6, 15, 10)) == datetime(2026, 6, 16)

    def test_weekly_sunday(self):
        nxt = compute_next_run("0 2 * * 0", datetime(2026, 6, 15, 10))
        assert nxt == datetime(2026, 6, 21, 2, 0) and nxt.weekday() == 6

    def test_monthly(self):
        assert compute_next_run("0 0 1 * *", datetime(2026, 6, 15)) == datetime(2026, 7, 1)

    def test_weekdays(self):
        assert compute_next_run("0 0 * * 1-5", datetime(2026, 6, 13, 12)) == datetime(2026, 6, 15)

    def test_invalid(self):
        assert compute_next_run("not valid") is None
        assert compute_next_run("") is None

    def test_future(self):
        now = _utcnow()
        assert compute_next_run("* * * * *", now) > now

    def test_advances_past_base(self):
        assert compute_next_run("0 0 * * *", datetime(2026, 6, 13)) == datetime(2026, 6, 14)


class TestTemplateTracking:
    def test_hash_matches_content(self, bujang, tmp_path):
        (tmp_path / "scripts" / "alpha" / "foo.sh").write_text("#!/bin/bash\necho hi\n")
        digest = bujang.scheduled.template_hash("foo.sh")
        assert digest == hashlib.sha256(b"#!/bin/bash\necho hi\n").hexdigest()

    def test_hash_none_for_missing(self, bujang):
        assert bujang.scheduled.template_hash("nope.sh") is None

    def test_not_outdated_without_template(self, bujang):
        assert bujang.scheduled.job_outdated(ScheduledJob()) == (False, False)

    def test_outdated_after_edit(self, bujang, tmp_path):
        path = tmp_path / "scripts" / "alpha" / "foo.sh"
        path.write_text("v1")
        job = ScheduledJob(source_template="foo.sh", source_template_hash=bujang.scheduled.template_hash("foo.sh"))
        assert bujang.scheduled.job_outdated(job) == (False, False)
        path.write_text("v2 -- something changed")
        assert bujang.scheduled.job_outdated(job) == (True, False)

    def test_missing_template(self, bujang):
        job = ScheduledJob(source_template="gone.sh", source_template_hash="deadbeef")
        assert bujang.scheduled.job_outdated(job) == (False, True)


class TestChecker:
    def test_due_job_submitted(self, bujang):
        _add(bujang, name="due-job", next_run_time=_utcnow() - timedelta(hours=1))
        bujang.scheduled.check_scheduled_jobs()

        bujang.submit_slurm.assert_called_once()
        data = bujang.submit_slurm.call_args[0][0]
        assert data == {"script": "echo test", "job_name": "due-job", "cluster": "alpha", "sbatch_args": []}

        [job] = _jobs(bujang)
        assert job.last_run_time is not None and job.next_run_time > _utcnow() and job.last_job_id == "test_abc"
        [run] = _runs(bujang)
        assert run.status == "submitted" and run.slurm_job_id == "12345"

    def test_future_job_not_submitted(self, bujang):
        _add(bujang, next_run_time=_utcnow() + timedelta(hours=24))
        bujang.scheduled.check_scheduled_jobs()
        bujang.submit_slurm.assert_not_called()
        assert _runs(bujang) == []

    def test_disabled_job_not_submitted(self, bujang):
        _add(bujang, enabled=False, next_run_time=_utcnow() - timedelta(hours=1))
        bujang.scheduled.check_scheduled_jobs()
        bujang.submit_slurm.assert_not_called()

    def test_null_next_run_time_fixed(self, bujang):
        _add(bujang, next_run_time=None)
        bujang.scheduled.check_scheduled_jobs()
        assert _jobs(bujang)[0].next_run_time > _utcnow()

    def test_submit_failure_recorded_and_retried(self, bujang):
        bujang.submit_slurm.return_value = {"error": "Unknown cluster: bad"}
        due = _utcnow() - timedelta(hours=1)
        _add(bujang, cluster="bad", next_run_time=due)
        bujang.scheduled.check_scheduled_jobs()

        [run] = _runs(bujang)
        assert run.status == "failed" and "Unknown cluster" in run.error
        # kept due: the next wake-up retries it
        assert _jobs(bujang)[0].next_run_time == due

    def test_submit_exception_recorded(self, bujang):
        bujang.submit_slurm.side_effect = ConnectionError("SSH failed")
        _add(bujang, next_run_time=_utcnow() - timedelta(hours=1))
        bujang.scheduled.check_scheduled_jobs()
        [run] = _runs(bujang)
        assert run.status == "failed" and "SSH failed" in run.error

    def test_multiple_due_jobs(self, bujang):
        for i in range(3):
            _add(bujang, name=f"job-{i}", next_run_time=_utcnow() - timedelta(hours=1))
        bujang.scheduled.check_scheduled_jobs()
        assert bujang.submit_slurm.call_count == 3
        assert [r.status for r in _runs(bujang)] == ["submitted"] * 3

    def test_next_run_time_advances(self, bujang):
        _add(bujang, next_run_time=_utcnow() - timedelta(hours=2))
        bujang.scheduled.check_scheduled_jobs()
        job = _jobs(bujang)[0]
        assert job.next_run_time > _utcnow() and (job.next_run_time.hour, job.next_run_time.minute) == (0, 0)

        bujang.submit_slurm.reset_mock()
        bujang.scheduled.check_scheduled_jobs()
        bujang.submit_slurm.assert_not_called()

    def test_job_name_prefix(self, bujang):
        _add(bujang, job_name_prefix="my_prefix", sbatch_args=["--gres=gpu:1"], next_run_time=_utcnow())
        bujang.scheduled.check_scheduled_jobs()
        data = bujang.submit_slurm.call_args[0][0]
        assert data["job_name"] == "my_prefix" and data["sbatch_args"] == ["--gres=gpu:1"]

    def test_checker_reschedules(self, bujang):
        from bujang.server.periodic import PeriodicTask
        from bujang.server.scheduled import CHECKER_JOB_ID

        bujang.periodic.register(PeriodicTask(CHECKER_JOB_ID, "scheduled_check", lambda t, f: None, None))
        _add(bujang, next_run_time=_utcnow() + timedelta(hours=1))
        bujang.scheduled.check_scheduled_jobs()
        (row,) = bujang.state.periodic_rows([CHECKER_JOB_ID])
        assert 3500 < row["next_run"] - time.time() < 3700

    def test_start_runs_checker(self, tmp_path):
        b = make_bujang(tmp_path, scheduled_jobs=True)
        b.submit_slurm = MagicMock(return_value={"success": True, "job_id": "1", "jr_job_id": "jr_1"})
        _add(b, next_run_time=_utcnow() - timedelta(minutes=1))
        b.start()
        try:
            end = time.time() + 10
            while not b.submit_slurm.called and time.time() < end:
                time.sleep(0.05)
        finally:
            b.stop()
        b.submit_slurm.assert_called_once()


class TestPipelineSchedules:
    """A schedule that names a saved pipeline starts a run of it instead of submitting a script"""

    def test_create_with_pipeline_only(self, bujang):
        created, status = bujang.scheduled.create(
            {"name": "weekly", "cron_expression": "0 0 * * 0", "pipeline": "simple"}
        )
        assert status == 201 and created["pipeline"] == "simple" and created["script"] == ""

    def test_create_unknown_pipeline(self, bujang):
        error, status = bujang.scheduled.create({"name": "x", "cron_expression": "0 0 * * 0", "pipeline": "nope"})
        assert status == 400 and "nope" in error["error"]

    def test_create_needs_script_or_pipeline(self, bujang):
        error, status = bujang.scheduled.create({"name": "x", "cron_expression": "0 0 * * 0"})
        assert status == 400 and "pipeline" in error["error"]

    def test_due_pipeline_started(self, bujang):
        bujang.pipeline_run_template = MagicMock(return_value={"success": True, "run_id": "simple_run1"})
        _add(bujang, name="weekly", script="", pipeline="simple", next_run_time=_utcnow() - timedelta(hours=1))
        bujang.scheduled.check_scheduled_jobs()

        bujang.submit_slurm.assert_not_called()
        bujang.pipeline_run_template.assert_called_once_with("simple", {})
        [job] = _jobs(bujang)
        assert job.last_job_id == "simple_run1" and job.next_run_time > _utcnow()
        [run] = _runs(bujang)
        assert run.status == "submitted" and run.jr_job_id == "simple_run1" and run.slurm_job_id is None

    def test_pipeline_failure_retried(self, bujang):
        bujang.pipeline_run_template = MagicMock(return_value=({"error": "Pipeline simple not found"}, 404))
        due = _utcnow() - timedelta(hours=1)
        _add(bujang, name="weekly", script="", pipeline="simple", next_run_time=due)
        bujang.scheduled.check_scheduled_jobs()

        [run] = _runs(bujang)
        assert run.status == "failed" and "not found" in run.error
        [job] = _jobs(bujang)
        assert job.next_run_time == due

    def test_update_switches_to_pipeline(self, bujang):
        _add(bujang, name="weekly")
        [job] = _jobs(bujang)
        updated = bujang.scheduled.update(job._id, {"pipeline": "simple"})
        assert updated["pipeline"] == "simple"
        error, status = bujang.scheduled.update(job._id, {"pipeline": "nope"})
        assert status == 400
