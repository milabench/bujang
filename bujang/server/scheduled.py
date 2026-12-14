"""Scheduled Slurm jobs: CRUD routes and the periodic checker that submits them when due.

A schedule submits its script, or starts a run of a saved pipeline when it names one (`pipeline`)."""

from __future__ import annotations

import hashlib
import logging
import traceback
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import ScheduledJob, ScheduledJobRun
from .slurm import PlaceholderError, check_placeholders, template_form

if TYPE_CHECKING:
    from .service import Bujang

log = logging.getLogger("bujang.scheduled_jobs")

CHECKER_JOB_ID = "check_scheduled_jobs"


def _utcnow() -> datetime:
    # naive UTC, as stored in the database
    return datetime.now(UTC).replace(tzinfo=None)


def compute_next_run(cron_expr: str, base_time: datetime | None = None) -> datetime | None:
    from croniter import croniter

    if not croniter.is_valid(cron_expr):
        return None
    base = base_time or _utcnow()
    return croniter(cron_expr, base).get_next(datetime)


class ScheduledJobs:
    """Scheduled jobs of a Bujang instance (database + checker + submit)"""

    def __init__(self, bujang: Bujang):
        self.bujang = bujang

    def session(self):
        return self.bujang.session()

    def submit(self, data: dict) -> dict:
        return self.bujang.submit_slurm(data)

    def run_pipeline(self, name: str) -> dict:
        """Start a run of the saved pipeline `name`, as {"success", "run_id"} or {"error"}"""
        result = self.bujang.pipeline_run_template(name, {})
        if isinstance(result, tuple):
            result = result[0]
        return result

    def pipeline_exists(self, name: str) -> bool:
        try:
            return self.bujang.templates.find_pipeline(name) is not None
        except Exception:
            return False

    #
    # Source template tracking
    #
    def template_content(self, name: str) -> str | None:
        """Current content of a script template, or None if it's gone."""
        try:
            path = self.bujang.templates.find_template(name)
        except Exception:
            return None
        if path is None:
            return None
        with open(path) as fp:
            return fp.read()

    def template_hash(self, name: str) -> str | None:
        content = self.template_content(name)
        if content is None:
            return None
        # bujang's inserted blocks do not make a template outdated
        return hashlib.sha256(template_form(content).encode("utf-8")).hexdigest()

    def job_outdated(self, job: ScheduledJob) -> tuple[bool, bool]:
        """(outdated, template_missing) for a job's tracked source template."""
        if not job.source_template or not job.source_template_hash:
            return False, False
        current = self.template_hash(job.source_template)
        if current is None:
            return False, True
        return current != job.source_template_hash, False

    def with_outdated(self, job: ScheduledJob) -> dict:
        outdated, template_missing = self.job_outdated(job)
        result = job.as_dict()
        result["outdated"] = outdated
        result["template_missing"] = template_missing
        return result

    #
    # Checker
    #
    def reschedule_checker(self):
        """Wake the checker (periodic task CHECKER_JOB_ID) when the next job is due"""
        periodic = getattr(self.bujang, "periodic", None)
        if periodic is None or CHECKER_JOB_ID not in periodic.tasks:
            return
        try:
            with self.session() as sess:
                earliest = sess.execute(
                    select(func.min(ScheduledJob.next_run_time)).where(
                        ScheduledJob.enabled == True,  # noqa: E712
                        ScheduledJob.next_run_time != None,  # noqa: E711
                    )
                ).scalar()

            if earliest is None:
                log.info("No enabled jobs with a next_run_time; checker idle")
                periodic.set_next(CHECKER_JOB_ID, None)
                return

            # naive UTC in the database
            if earliest.tzinfo is not None:
                earliest = earliest.astimezone(UTC).replace(tzinfo=None)
            wake_at = max(earliest, _utcnow() + timedelta(seconds=1))
            log.info("Next job due at %s; checker scheduled for %s", earliest.isoformat(), wake_at.isoformat())
            periodic.set_next(CHECKER_JOB_ID, wake_at.replace(tzinfo=UTC).timestamp())
        except Exception as exc:
            log.error("Reschedule error: %s", exc, exc_info=True)

    def submit_scheduled_job(self, sess: Session, job: ScheduledJob) -> dict:
        """Submit a scheduled job through Bujang.submit_slurm, or start its pipeline"""
        now = _utcnow()
        run = ScheduledJobRun(scheduled_job_id=job._id, submitted_at=now)
        success = False

        try:
            if job.pipeline:
                # jr_job_id: the run id of the pipeline (its page: /pipeline/runs/<run_id>)
                result = self.run_pipeline(job.pipeline)
                result = {**result, "jr_job_id": result.get("run_id"), "job_id": None}
            else:
                result = self.submit(
                    {
                        "script": job.script,
                        "job_name": job.job_name_prefix or job.name,
                        "cluster": job.cluster,
                        "sbatch_args": list(job.sbatch_args or []),
                    }
                )

            if result.get("success"):
                run.jr_job_id = result.get("jr_job_id")
                run.slurm_job_id = result.get("job_id")
                run.status = "submitted"
                success = True
                log.info("Submitted '%s' -> slurm_id=%s, jr_id=%s", job.name, run.slurm_job_id, run.jr_job_id)
            else:
                run.status = "failed"
                run.error = result.get("error", "unknown error")
                log.warning("Submit failed for '%s': %s", job.name, run.error)

        except Exception as exc:
            run.status = "failed"
            run.error = traceback.format_exc()
            log.error("Submit exception for '%s': %s", job.name, exc, exc_info=True)

        if success:
            job.last_run_time = now
            job.last_job_id = run.jr_job_id
            job.next_run_time = compute_next_run(job.cron_expression)
        else:
            log.info("Keeping next_run_time=%s for '%s' (will retry)", job.next_run_time, job.name)

        job.modified_time = now
        sess.add(run)
        sess.commit()

        return run.as_dict()

    def check_scheduled_jobs(self):
        """Wake-up handler: submit due jobs, then sleep until the next one (timed: Janitor page)"""
        with self.bujang.janitor.track("scheduled_check", kind="periodic"):
            return self._check_scheduled_jobs()

    def _check_scheduled_jobs(self):
        log.info("Checker wake-up")
        try:
            now = _utcnow()
            with self.session() as sess:
                null_jobs = (
                    sess.execute(
                        select(ScheduledJob).where(
                            ScheduledJob.enabled == True,  # noqa: E712
                            ScheduledJob.next_run_time == None,  # noqa: E711
                        )
                    )
                    .scalars()
                    .all()
                )

                for job in null_jobs:
                    nrt = compute_next_run(job.cron_expression)
                    if nrt:
                        log.info("Fixed NULL next_run_time for '%s' -> %s", job.name, nrt)
                        job.next_run_time = nrt
                if null_jobs:
                    sess.commit()

                due_jobs = (
                    sess.execute(
                        select(ScheduledJob).where(
                            ScheduledJob.enabled == True,  # noqa: E712
                            ScheduledJob.next_run_time <= now,
                        )
                    )
                    .scalars()
                    .all()
                )

                log.info("Checked: %d due job(s) at %s", len(due_jobs), now.isoformat())

                for job in due_jobs:
                    log.info("Submitting: '%s' (next_run_time=%s)", job.name, job.next_run_time)
                    try:
                        self.submit_scheduled_job(sess, job)
                        log.info("Done: '%s' -> next=%s", job.name, job.next_run_time)
                    except Exception as exc:
                        log.error("Error submitting %s: %s", job.name, exc, exc_info=True)
        except Exception as exc:
            log.error("Checker error: %s", exc, exc_info=True)

        self.reschedule_checker()

    #
    # Routes
    #
    def list(self):
        with self.session() as sess:
            rows = sess.execute(select(ScheduledJob).order_by(ScheduledJob._id.desc())).scalars().all()
            return [self.with_outdated(r) for r in rows]

    def create(self, data):
        if not data:
            return {"error": "No data provided"}, 400

        name = data.get("name", "").strip()
        cron_expression = data.get("cron_expression", "").strip()
        script = (data.get("script") or "").strip()
        pipeline = (data.get("pipeline") or "").strip() or None

        if not name:
            return {"error": "name is required"}, 400
        if not cron_expression:
            return {"error": "cron_expression is required"}, 400
        if pipeline:
            if not self.pipeline_exists(pipeline):
                return {"error": f"Pipeline {pipeline} not found"}, 400
        elif not script:
            return {"error": "script or pipeline is required"}, 400
        if script:
            # stored as the user wrote it: bujang's blocks are inserted at each submission
            script = template_form(script)
            try:
                check_placeholders(script)
            except PlaceholderError as e:
                return {"error": str(e)}, 400

        next_run = compute_next_run(cron_expression)
        if next_run is None:
            return {"error": "Invalid cron expression"}, 400

        source_template = (data.get("source_template") or "").strip() or None

        job = ScheduledJob(
            name=name,
            enabled=data.get("enabled", True),
            cron_expression=cron_expression,
            cluster=data.get("cluster", self.bujang.default_cluster_name),
            script=script,
            sbatch_args=data.get("sbatch_args", []),
            job_name_prefix=data.get("job_name_prefix"),
            pipeline=pipeline,
            next_run_time=next_run,
            source_template=source_template,
            source_template_hash=self.template_hash(source_template) if source_template else None,
        )

        with self.session() as sess:
            sess.add(job)
            sess.commit()
            result = self.with_outdated(job)

        self.reschedule_checker()
        return result, 201

    def update(self, job_id, data):
        if not data:
            return {"error": "No data provided"}, 400

        with self.session() as sess:
            job = sess.get(ScheduledJob, job_id)
            if not job:
                return {"error": "Not found"}, 404

            if "name" in data:
                job.name = data["name"].strip()
            if "cron_expression" in data:
                cron = data["cron_expression"].strip()
                next_run = compute_next_run(cron)
                if next_run is None:
                    return {"error": "Invalid cron expression"}, 400
                job.cron_expression = cron
                job.next_run_time = next_run
            if "cluster" in data:
                job.cluster = data["cluster"]
            if "script" in data:
                script = template_form(data["script"])
                try:
                    check_placeholders(script)
                except PlaceholderError as e:
                    return {"error": str(e)}, 400
                job.script = script
            if "sbatch_args" in data:
                job.sbatch_args = data["sbatch_args"]
            if "pipeline" in data:
                pipeline = (data.get("pipeline") or "").strip() or None
                if pipeline and not self.pipeline_exists(pipeline):
                    return {"error": f"Pipeline {pipeline} not found"}, 400
                if not pipeline and not (job.script or "").strip():
                    return {"error": "script or pipeline is required"}, 400
                job.pipeline = pipeline
            if "job_name_prefix" in data:
                job.job_name_prefix = data["job_name_prefix"]
            if "enabled" in data:
                job.enabled = data["enabled"]
            if "source_template" in data:
                source_template = (data.get("source_template") or "").strip() or None
                job.source_template = source_template
                job.source_template_hash = self.template_hash(source_template) if source_template else None

            job.modified_time = _utcnow()
            sess.commit()
            result = self.with_outdated(job)

        self.reschedule_checker()
        return result

    def delete(self, job_id):
        with self.session() as sess:
            job = sess.get(ScheduledJob, job_id)
            if not job:
                return {"error": "Not found"}, 404
            sess.delete(job)
            sess.commit()
        self.reschedule_checker()
        return {"status": "deleted"}

    def toggle(self, job_id):
        with self.session() as sess:
            job = sess.get(ScheduledJob, job_id)
            if not job:
                return {"error": "Not found"}, 404
            job.enabled = not job.enabled
            if job.enabled and not job.next_run_time:
                job.next_run_time = compute_next_run(job.cron_expression)
            job.modified_time = _utcnow()
            sess.commit()
            result = job.as_dict()
        self.reschedule_checker()
        return result

    def run_now(self, job_id):
        with self.session() as sess:
            job = sess.get(ScheduledJob, job_id)
            if not job:
                return {"error": "Not found"}, 404
            result = self.submit_scheduled_job(sess, job)
        self.reschedule_checker()
        return result

    def runs(self, job_id):
        with self.session() as sess:
            rows = (
                sess.execute(
                    select(ScheduledJobRun)
                    .where(ScheduledJobRun.scheduled_job_id == job_id)
                    .order_by(ScheduledJobRun.submitted_at.desc())
                    .limit(50)
                )
                .scalars()
                .all()
            )
            return [r.as_dict() for r in rows]

    def template_diff(self, job_id):
        """Compare a job's stored script against its source template's current content."""
        with self.session() as sess:
            job = sess.get(ScheduledJob, job_id)
            if not job:
                return {"error": "Not found"}, 404
            if not job.source_template:
                return {"error": "This job has no source template"}, 400

            latest_script = self.template_content(job.source_template)
            if latest_script is None:
                return {"error": f"Template '{job.source_template}' no longer exists"}, 404

            # compared without what bujang inserts at submission (marked blocks)
            return {
                "source_template": job.source_template,
                "current_script": template_form(job.script),
                "latest_script": template_form(latest_script),
                "outdated": self.job_outdated(job)[0],
            }

    def sync_template(self, job_id):
        """Overwrite a job's script with its source template's current content."""
        with self.session() as sess:
            job = sess.get(ScheduledJob, job_id)
            if not job:
                return {"error": "Not found"}, 404
            if not job.source_template:
                return {"error": "This job has no source template"}, 400

            latest_script = self.template_content(job.source_template)
            if latest_script is None:
                return {"error": f"Template '{job.source_template}' no longer exists"}, 404

            job.script = template_form(latest_script)
            job.source_template_hash = self.template_hash(job.source_template)
            job.modified_time = _utcnow()
            sess.commit()
            result = self.with_outdated(job)

        return result
