"""Bujang: the framework-agnostic service, one method per HTTP route.

Handlers return JSON data, ``(data, status)`` or a :class:`JSONFile`; they may raise
:class:`bujang.BujangError`. The adapters (``bujang.fastapi``, ``bujang.flask``) go through
:meth:`Bujang.handle`, which selects the cluster of the request, calls the handler and logs
the agent calls.
"""

from __future__ import annotations

import contextvars
import dataclasses
import json
import logging
import os
import re
import shlex
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime

import yaml
from filelock import FileLock, Timeout

from ..config import BujangConfig
from ..errors import BujangError
from . import slurm as S
from .agent import AgentLog, read_tag
from .cache import SimpleCache
from .commands import CommandRunner
from .paths import safe_path
from .pipeline import JobNode, Pipeline, Scheduler
from .routes import ROUTES, Reply, RequestInfo, Route
from .scheduled import ScheduledJobs
from .secrets import SECRET_NAME, SecretStore, create_default_store, mask_value, resolve_secrets
from .settings import SettingsService
from .slurm import ClusterContext
from .sources import ConfigSource, MergedConfig, collect_sources, resolve_clusters
from .templates import Templates

log = logging.getLogger("bujang")

# Pipeline runs live next to the job folders, the leading dot keeps them out of the job list.
# Same layout locally and in the remote_folder of the clusters, with relative links:
#
#   .pipelines/<run id>/pipeline.json
#   .pipelines/<run id>/0.install      -> ../../<job id>
#   .pipelines/<run id>/1.runs/0.runA  -> ../../../<job id>
#
PIPELINE_RUNS = ".pipelines"

# sacct state -> step state; held jobs are PENDING with reason JobHeldUser
_FINAL_STATES = {
    "COMPLETED",
    "FAILED",
    "DEPENDENCY_FAILED",
    "CANCELLED",
    "TIMEOUT",
    "OUT_OF_MEMORY",
    "NODE_FAIL",
    "PREEMPTED",
    "BOOT_FAIL",
    "DEADLINE",
}

_SAFE_ID = re.compile(r"[A-Za-z0-9._-]+")


@dataclass
class JSONFile:
    """A JSON file sent as is (the response of a cached route)"""

    path: str


class Bujang:
    """Slurm job management: submission, monitoring, pipelines, scheduled jobs, agent activity"""

    routes: list[Route] = ROUTES

    def __init__(self, config: BujangConfig | None = None):
        config = config or BujangConfig()
        # user files can set fields left to their default: work on a copy
        self.config = config = dataclasses.replace(config, extra=dict(config.extra))

        # plugins < user files < explicit config
        sources, plugins = collect_sources(config.plugins, config.config_paths, config.user_config_dir)
        for source in sources:
            config.apply_settings(source.settings)

        self.local_cache = config.local_cache_path
        os.makedirs(self.local_cache, exist_ok=True)

        self.config_sources = MergedConfig.merge(sources + self._explicit_sources(), plugins)
        self.clusters: dict[str, ClusterContext] = S.clusters_from_dict(
            self.config_sources.clusters, None, config.workdir
        )
        self.default_cluster_name: str | None = config.default_cluster or next(iter(self.clusters), None)

        self.secret_store: SecretStore = config.secret_store or create_default_store(
            config.secrets_root,
            env=config.secrets_env,
            collection=config.bitwarden_collection,
            session=config.bitwarden_session,
        )
        self.cache = config.cache if config.cache is not None else SimpleCache()
        self.runner: CommandRunner = config.runner or CommandRunner()
        self.scripts_dir = config.scripts_dir
        self.templates = Templates(
            self.config_sources.script_roots,
            config.scripts_path,
            lambda: list(self.clusters),
            lambda: self.default_cluster_name or "default",
        )
        self.agent = AgentLog(self.local_cache)
        self.scheduled = ScheduledJobs(self)
        self.scheduler = config.scheduler

        self._cluster: ContextVar[ClusterContext | None] = ContextVar(f"bujang_cluster_{id(self)}", default=None)
        self._session_factory = None
        self._engine = None
        self._owns_scheduler = False

        # Synchronization of fetch_latest_job_acc
        self._fetch_lock = threading.Lock()
        self._last_fetch_time = 0
        self._min_interval = 2.0  # 2 seconds minimum between executions

        # Runs being submitted: submitting a pipeline takes a while (uploads, ssh steps through the
        # login node), it happens in a thread and the UI polls the run status.
        #   run id -> {"status": submitting | submitted | failed, "error", "name", "started"}
        self._pipeline_submissions: dict = {}
        self._pipeline_status_cache: dict = {}

        # Settings page: the write routes answer 403 unless writable (`bujang serve` turns it on).
        # server_info: what the app serving the routes knows (create_app fills it): standalone,
        # host, url, mcp {mounted, path, url, disabled}
        self.settings_writable: bool = bool(config.settings_writable)
        self.server_info: dict = {}
        self.settings = SettingsService(self)
        # runs the ssh commands of /settings/ssh/test (sshcheck.Runner)
        self.ssh_check_runner = None

    #
    # Setup
    #
    def _explicit_sources(self) -> list[ConfigSource]:
        """The cluster configuration given in BujangConfig, on top of plugins and user files"""
        config = self.config
        sources = []
        if config.cluster_config:
            path = os.path.abspath(os.path.expanduser(config.cluster_config))
            with open(path) as fp:
                definitions = yaml.safe_load(fp) or {}
            sources.append(
                ConfigSource(
                    kind="explicit",
                    name="cluster_config",
                    path=path,
                    clusters=resolve_clusters(definitions, os.path.dirname(path)),
                )
            )
        # the writable profiles file and script folder come last: what is saved wins
        sources.append(
            ConfigSource(
                kind="explicit",
                name="config",
                path=config.profiles_path,
                clusters=resolve_clusters(config.clusters or {}, os.getcwd()),
                profiles=dict(config.profiles or {}),
                profiles_file=config.profiles_path,
                scripts=[config.scripts_path],
            )
        )
        return sources

    def reload(self):
        """Read the cluster configuration again (plugins, user files, explicit config)"""
        sources, plugins = collect_sources(self.config.plugins, self.config.config_paths, self.config.user_config_dir)
        self.config_sources = MergedConfig.merge(sources + self._explicit_sources(), plugins)
        self.clusters = S.clusters_from_dict(self.config_sources.clusters, None, self.config.workdir)
        if self.default_cluster_name not in self.clusters:
            self.default_cluster_name = self.config.default_cluster or next(iter(self.clusters), None)

    def start(self):
        """Start the background jobs: book keeping and the scheduled-job checker"""
        if self.scheduler is None:
            from apscheduler.schedulers.background import BackgroundScheduler

            self.scheduler = BackgroundScheduler()
            self._owns_scheduler = True

        if not getattr(self.scheduler, "running", True):
            self.scheduler.start()
            self._owns_scheduler = True

        if self.config.create_tables:
            self.create_tables()

        if self.config.book_keeping_interval:
            kwargs = {}
            if self.config.book_keeping_on_start:
                kwargs["next_run_time"] = datetime.now()
            self.scheduler.add_job(
                self.book_keeping,
                "interval",
                seconds=self.config.book_keeping_interval,
                id="bujang_book_keeping",
                replace_existing=True,
                **kwargs,
            )

        if self.config.scheduled_jobs and self.has_database:
            log.info("Scheduled jobs checker starting.")
            self.scheduled.check_scheduled_jobs()
        return self

    def stop(self):
        if self._owns_scheduler and self.scheduler is not None:
            try:
                self.scheduler.shutdown(wait=False)
            except Exception:
                pass
            self._owns_scheduler = False

    #
    # Database
    #
    @property
    def has_database(self) -> bool:
        return self.config.database is not None or bool(self.config.database_url) or self.config.create_tables

    @property
    def engine(self):
        if self._engine is None:
            from sqlalchemy import create_engine
            from sqlalchemy.engine import Engine

            if isinstance(self.config.database, Engine):
                self._engine = self.config.database
            elif self.config.database is None:
                self._engine = create_engine(self.config.resolved_database_url())
        return self._engine

    def create_tables(self):
        from ..models import Base

        if self.engine is not None:
            Base.metadata.create_all(self.engine)

    def session(self):
        """Context manager yielding a SQLAlchemy Session"""
        if self._session_factory is None:
            from sqlalchemy.engine import Engine
            from sqlalchemy.orm import sessionmaker

            db = self.config.database
            if db is None or isinstance(db, Engine):
                self._session_factory = sessionmaker(bind=self.engine)
            else:
                # a sessionmaker, or a callable returning a context manager
                self._session_factory = db
        return self._session_factory()

    #
    # Clusters
    #
    @property
    def default_cluster(self) -> ClusterContext | None:
        return self.clusters.get(self.default_cluster_name) if self.default_cluster_name else None

    def current_cluster(self) -> ClusterContext:
        cluster = self._cluster.get() or self.default_cluster
        if cluster is None:
            raise BujangError(500, {"error": "No cluster configured"})
        return cluster

    @contextmanager
    def use_cluster(self, cluster: ClusterContext | str | None = None, *, jr_job_id=None, name=None):
        """Run with the cluster `cluster`, the one of the job `jr_job_id`, else the one named `name`.

        Nothing found: the current cluster (default cluster) is kept.
        """
        if isinstance(cluster, str):
            cluster = self.clusters.get(cluster)

        if cluster is None and jr_job_id:
            try:
                cluster = self.job_cluster(jr_job_id)
            except Exception:
                cluster = None

        if cluster is None and name:
            cluster = self.clusters.get(name)

        if cluster is None:
            yield self._cluster.get() or self.default_cluster
            return

        token = self._cluster.set(cluster)
        try:
            yield cluster
        finally:
            self._cluster.reset(token)

    def ssh_host(self):
        return self.current_cluster().ssh

    def remote_folder(self):
        return self.current_cluster().remote_folder

    def local_folder(self):
        cluster = self._cluster.get() or self.default_cluster
        if cluster is None:
            return self.local_cache
        return os.path.join(self.local_cache, cluster.local_folder)

    def local_roots(self):
        return {os.path.join(self.local_cache, c.local_folder) for c in self.clusters.values()}

    def safe_job_path(self, *frags):
        """Path inside the local folder of the current cluster"""
        return safe_path(self.local_folder(), *frags)

    def validate_jr_job_id(self, jr_job_id):
        if jr_job_id == "":
            return False
        self.safe_job_path(self.local_folder(), jr_job_id)
        return True

    def job_cluster(self, jr_job_id) -> ClusterContext | None:
        """Cluster a job was submitted to, saved next to its data when it was submitted"""
        for root in self.local_roots():
            try:
                path = safe_path(root, jr_job_id, "meta", "cluster.txt")
            except Exception:
                continue

            if os.path.exists(path):
                try:
                    with open(path) as fp:
                        return self.clusters.get(fp.read().strip())
                except OSError:
                    pass
        return None

    def job_dir(self, jr_job_id):
        """Local folder of a job"""
        cluster = self.job_cluster(jr_job_id) or self._cluster.get() or self.default_cluster
        root = os.path.join(self.local_cache, cluster.local_folder) if cluster else self.local_cache
        return safe_path(root, jr_job_id)

    def job_slurm_id(self, jr_job_id):
        try:
            with open(os.path.join(self.job_dir(jr_job_id), "meta", "job_id.txt")) as fp:
                return fp.read().strip() or None
        except Exception:
            return None

    def _is_job_settled(self, job_dir, jr_job_id):
        """True when the job is over according to its local copy: nothing left to poll on its cluster"""
        meta = os.path.join(job_dir, "meta")

        # ssh step of a pipeline
        if os.path.exists(os.path.join(meta, "executor.txt")):
            try:
                with open(os.path.join(meta, "state")) as fp:
                    return fp.read().strip() in S.SSH_FINAL_STATES
            except OSError:
                return False

        try:
            with open(os.path.join(meta, "acc.json")) as fp:
                acc = json.load(fp)
            # accounting of another job (copied by a rerun): it says nothing about this one
            if self.belongs_to_job(jr_job_id, acc):
                return S.is_acc_terminal(acc)
        except (OSError, ValueError):
            pass

        if os.path.exists(os.path.join(meta, "job_id.txt")):
            # submitted, accounting not fetched yet
            return False

        try:
            return time.time() - os.path.getmtime(job_dir) > S.SUBMISSION_GRACE
        except OSError:
            return True

    def clusters_in_use(self, active_only=True) -> list[ClusterContext]:
        """Clusters that have jobs, so we do not ssh into clusters that were never used.

        active_only: only the clusters with a job that is not over. The job folders are kept
        locally forever, without it a cluster used once is polled forever.

        Jobs saved before multi cluster support have no cluster file and belong to the default cluster.
        """
        default = self.default_cluster_name
        names = set()

        for root in self.local_roots():
            try:
                items = [i for i in os.listdir(root) if i[0] != "." and os.path.isdir(os.path.join(root, i))]
            except OSError:
                continue

            for item in items:
                job_dir = os.path.join(root, item)
                try:
                    with open(os.path.join(job_dir, "meta", "cluster.txt")) as fp:
                        name = fp.read().strip()
                except OSError:
                    name = default

                if name in names:
                    continue

                if active_only and self._is_job_settled(job_dir, item):
                    continue

                names.add(name)

        if not names and default is not None:
            names.add(default)

        return [self.clusters[n] for n in sorted(n for n in names if n is not None) if n in self.clusters]

    def find_cluster_of_slurm_job(self, job_id):
        """Cluster of a slurm job id (the jobs list only gives the slurm id), None if unknown or ambiguous"""
        found = set()
        for root in self.local_roots():
            try:
                items = os.listdir(root)
            except OSError:
                continue

            for item in items:
                try:
                    with open(os.path.join(root, item, "meta", "job_id.txt")) as fp:
                        if fp.read().strip() != str(job_id):
                            continue
                    with open(os.path.join(root, item, "meta", "cluster.txt")) as fp:
                        found.add(fp.read().strip())
                except OSError:
                    continue

        if len(found) == 1 and (name := next(iter(found))) in self.clusters:
            return self.clusters[name]
        return None

    def belongs_to_job(self, jr_job_id, data):
        """Slurm job ids are only unique per cluster, accounting fetched from the wrong cluster
        is the job of somebody else (or an old job) that happens to have the same id.

        Jobs are submitted with --comment=jr_job_id=..., so the comment tells whose job it is.
        """
        if not isinstance(data, dict):
            return True

        comment = data.get("comment")
        if isinstance(comment, dict):
            comment = comment.get("job")

        if isinstance(comment, str) and "jr_job_id=" in comment:
            return f"jr_job_id={jr_job_id}" in comment

        # No comment: the cluster name is all we have
        cluster = self.job_cluster(jr_job_id) or self.default_cluster
        cluster_name = cluster.name if cluster else None
        name = data.get("cluster")
        return not (isinstance(name, str) and name != "" and name != cluster_name)

    def job_acc_cache_status(self, filename: str):
        with open(filename) as fp:
            try:
                job_acc = json.load(fp)
                return S.is_acc_terminal(job_acc) and self.belongs_to_job(S.owner_of_meta_file(filename), job_acc)
            except json.decoder.JSONDecodeError:
                return False

    def job_info_cache_status(self, filename: str):
        """True if the cached info.json is still valid (terminal state)."""
        try:
            with open(filename) as fp:
                info = json.load(fp)
            state = S.get_info_state(info)
            return (
                state is not None
                and S.is_state_terminal(state)
                and self.belongs_to_job(S.owner_of_meta_file(filename), info)
            )
        except Exception:
            return False

    #
    # Commands
    #
    def remote_command(self, host, command, timeout=5):
        """Execute a command on a cluster via SSH"""
        return self.runner.remote(host, command, timeout=timeout)

    def local_command(self, *args, timeout=10):
        return self.runner.local(*args, timeout=timeout)

    def _upload_text(self, host, text, remote_path):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".sh", delete=False) as f:
            f.write(text)
            f.flush()
            local_path = f.name
        try:
            return self.local_command("scp", local_path, f"{host}:{remote_path}", timeout=60)
        finally:
            os.unlink(local_path)

    def _default_script(self, name):
        return S.default_script(name, self.scripts_dir)

    def _render_script(self, name, **values):
        return S.render_script(name, self.scripts_dir, **values)

    #
    # Local cache of the remote job folders
    #
    @contextmanager
    def system_file(self, jr_job_id, filename, defaults):
        cache_dir = self.local_folder()

        if jr_job_id is not None:
            cache_dir = self.safe_job_path(jr_job_id)

        sys_folder = os.path.join(cache_dir, ".sys")
        cache_file = os.path.join(sys_folder, filename)
        lock_file = cache_file + ".lock"

        os.makedirs(sys_folder, exist_ok=True)
        try:
            with FileLock(lock_file):
                limiter = defaults

                if os.path.exists(cache_file):
                    try:
                        with open(cache_file) as fp:
                            limiter = json.load(fp)
                    except Exception:
                        pass

                yield limiter

                with open(cache_file, "w") as fp:
                    json.dump(limiter, fp)

        except Timeout:
            yield False

    @contextmanager
    def cache_invalidator(self, jr_job_id, filename, limit=30):
        with self.system_file(jr_job_id, filename, {"last": 0}) as system:
            now = time.time()
            last = system.get("last", 0)

            if (now - last) > limit:
                system["last"] = now
                yield True
            else:
                yield False

    @contextmanager
    def job_rsync_limiter(self, jr_job_id, limit=30):
        with self.cache_invalidator(jr_job_id, "limiter.json", limit=30) as r:
            yield r

    def clean_remote(self):
        """Remove job directories older than 7 days from the remote folder."""
        try:
            folder = self.remote_folder()
            cmd = f"'find {folder} -mindepth 1 -maxdepth 1 -type d -mtime +7 -exec rm -rf {{}} +'"
            self.remote_command(self.ssh_host(), cmd, timeout=60)
        except Exception:
            traceback.print_exc()

    def remove_job_from_remote(self, jr_job_id):
        assert jr_job_id != ""

        cmd = f"'rm -rf {self.remote_folder()}/{jr_job_id}'"
        self.remote_command(self.ssh_host(), cmd, timeout=30)

    def _rsync_job_before_removal(self, jr_job_id, timeout=300):
        """Copy a finished job's folder one last time; True only if rsync fully succeeded.

        The full rsync of the bookkeeping has a short timeout and ignores rsync errors, and a job can
        finish after it ran: without this the end of the logs is lost when the folder is deleted.
        """
        rsync_cmd = ["rsync", "-az", f"{self.ssh_host()}:{self.remote_folder()}/{jr_job_id}", f"{self.local_folder()}"]
        result = self.local_command(*rsync_cmd, timeout=timeout)
        if result.get("timed_out"):
            log.info("%s timed out after %s s, keeping the remote folder", " ".join(rsync_cmd), timeout)
            return False
        if result["returncode"] != 0:
            log.info(
                "%s failed (%s), keeping the remote folder: %s",
                " ".join(rsync_cmd),
                result["returncode"],
                result["stderr"].strip(),
            )
            return False
        return True

    def rsync_jobrunner_folder(self, timeout=5, force=False):
        with self.cache_invalidator(None, f"limiter_{self.current_cluster().name}.json", limit=30) as can_run:
            if not can_run and not force:
                log.debug("RSYNC [full] skipped")
                return 0

            rsync_cmd = ["rsync", "-az", f"{self.ssh_host()}:{self.remote_folder()}/", f"{self.local_folder()}"]

            try:
                start = time.perf_counter()
                result = self.local_command(*rsync_cmd, timeout=timeout)
                elapsed = time.perf_counter() - start

                if result.get("timed_out"):
                    log.info("%s timed out after %s s", " ".join(rsync_cmd), timeout)
                    return 1

                if elapsed > 2:
                    self.clean_remote()

                log.debug("%s %s s", " ".join(rsync_cmd), elapsed)
                return 0
            except Exception:
                traceback.print_exc()
                return 1

    def rsync_jobrunner_job(self, jr_job_id, timeout=5):
        if not self.validate_jr_job_id(jr_job_id):
            return 1

        with self.job_rsync_limiter(jr_job_id) as can_run:
            if not can_run:
                log.debug("RSYNC [partial] skipped")
                return 0

            rsync_cmd = [
                "rsync",
                "-az",
                f"{self.ssh_host()}:{self.remote_folder()}/{jr_job_id}",
                f"{self.local_folder()}",
            ]

            try:
                start = time.perf_counter()
                result = self.local_command(*rsync_cmd, timeout=timeout)
                if result.get("timed_out"):
                    log.info("%s timed out after %s s", " ".join(rsync_cmd), timeout)
                    return 1
                log.debug("%s %s s", " ".join(rsync_cmd), time.perf_counter() - start)
                return 0
            except Exception:
                traceback.print_exc()
                return 1

    def get_active_jobs(self):
        result = self.remote_command(self.ssh_host(), "'squeue --json -u $USER'")

        if not result["success"]:
            return {"error": f"Failed to get jobs: {result['stderr']}"}

        return json.loads(result["stdout"])["jobs"]

    def book_keeping(self):
        """Run the bookkeeping of every cluster that has jobs.

        A cluster whose jobs are all over is visited until its remote folder is cleaned up
        (last rsync of the finished jobs, then removal), then left alone until it has a new job.
        """
        active = {c.name for c in self.clusters_in_use()}

        for cluster in self.clusters_in_use(active_only=False):
            with self.use_cluster(cluster):
                with self.system_file(None, f"bookkeeping_{cluster.name}.json", {"remaining": None}) as state:
                    if state is False:
                        continue

                    if cluster.name not in active and state.get("remaining") == 0:
                        log.info("BOOK KEEPING %s: nothing left, skipped", cluster.name)
                        continue

                    state["remaining"] = self._book_keeping()

    def _book_keeping(self):
        """Keep as few jobs as possible on the remote

        - Do a full rsync
        - List all the jobs present on remote
        - Fetch sacct data for the finished jobs, save that data locally
        - Delete finished jobs on remote

        Returns the number of job folders of this cluster left on the remote, None if unknown
        """
        log.info("BOOK KEEPING %s", self.current_cluster().name)
        try:
            if self.rsync_jobrunner_folder(force=True) == 0:
                # "<folder> <state of the ssh step>": the ssh steps of a pipeline (data mover) are not
                # slurm jobs, squeue does not know them; they are active until their state is final
                listing = (
                    f'cd {self.remote_folder()} && for d in *; do [ -e "$d" ] || continue; '
                    's=-; [ -e "$d/runner.sh" ] && s=$(cat "$d/meta/state" 2>/dev/null || echo STARTING); '
                    'echo "$d $s"; done'
                )
                results = self.remote_command(self.ssh_host(), shlex.quote(listing), timeout=30)
                if not results["success"]:
                    return None

                active_jobs = self.get_active_jobs()
                if "error" in active_jobs:
                    return None

                remaining = 0

                active_jr_job_id = [S.parse_comment(job.get("comment") or "").get("jr_job_id") for job in active_jobs]

                for line in results["stdout"].split("\n"):
                    if line.strip() == "":
                        continue
                    job, _, ssh_state = line.rpartition(" ")

                    if job in active_jr_job_id:
                        remaining += 1
                        continue

                    # Clusters can share a remote folder (same scratch, two slurm):
                    # a job of the other cluster is not in our squeue, never delete it.
                    # Legacy jobs have no cluster file and belong to the default cluster.
                    owner = self.job_cluster(job)
                    owner_name = owner.name if owner is not None else self.default_cluster_name
                    if owner_name != self.current_cluster().name:
                        continue

                    # ssh step still waiting or running (or just submitted)
                    if ssh_state not in ("-", "COMPLETED", "FAILED", "DEPENDENCY_FAILED"):
                        remaining += 1
                        continue

                    # never delete what we do not have a complete local copy of
                    if not self._rsync_job_before_removal(job):
                        remaining += 1
                        continue

                    self.remove_job_from_remote(job)
                return remaining
        except Exception:
            traceback.print_exc()
            self.clean_remote()
        return None

    def _local_cache(self, cache_key, jr_job_id, fetch, check_validation=None, write=True):
        """Cache a remote result locally (meta/<cache_key>)"""
        cache_dir = self.safe_job_path(jr_job_id, "meta")
        cache_file = os.path.join(cache_dir, cache_key)

        try:
            if os.path.exists(cache_file):
                if check_validation is None or check_validation(cache_file):
                    return JSONFile(cache_file)
        except Exception:
            traceback.print_exc()

        result = fetch()

        if type(result) is tuple:
            # request failed, send old data
            if os.path.exists(cache_file):
                return JSONFile(cache_file)

            # No cached data
            return result

        if write:
            from .jsonutil import dumps

            os.makedirs(cache_dir, exist_ok=True)
            with open(cache_file, "w") as fp:
                fp.write(dumps(result))

        return result

    def _rsync_load(self, cache_key, jr_job_id, start=None, end=None, full=False):
        """Rsync the job folder and load the file.

        This is used for big-ish files: instead of getting them from the compute cluster directly
        we rsync the jobrunner folder to only get the missing data and then send the local data over.
        """
        cache_dir = self.safe_job_path(jr_job_id)
        cache_file = os.path.join(cache_dir, cache_key)

        status = "rsynced"
        synced = self.rsync_jobrunner_folder() if full else self.rsync_jobrunner_job(jr_job_id=jr_job_id)
        if synced != 0:
            status = "stale"

        if os.path.exists(cache_file):
            with open(cache_file) as fp:
                if start is not None and end is not None:
                    fp.seek(start, os.SEEK_SET)
                    return {"data": fp.read(end - start), "size": os.path.getsize(cache_file), "status": status}

                return {"data": fp.read(), "size": os.path.getsize(cache_file), "status": status}
        return {"data": "", "size": 0, "status": "N/A"}

    #
    # Profiles
    #
    def all_profiles(self):
        """Profiles of the cluster node definitions followed by the ones of slurm.yaml"""
        profiles = S.cluster_chunk_profiles(self.clusters)
        chunk_names = {p["name"] for p in profiles}
        default = self.default_cluster_name

        configs, _ = self.config_sources.profiles()

        for profile_name, profile_data in configs.items():
            # Already defined by the node types of a cluster
            if profile_name in chunk_names:
                continue

            # Support both formats:
            #   old: profile_name: [args...]
            #   new: profile_name: { cluster: "name", args: [args...] }
            if isinstance(profile_data, dict):
                sbatch_args = profile_data.get("args", [])
                cluster = profile_data.get("cluster", default)
            else:
                sbatch_args = profile_data
                cluster = default

            profiles.append(
                {
                    "name": profile_name,
                    "cluster": cluster,
                    "sbatch_args": sbatch_args,
                    "parsed_args": S.parse_sbatch_args(sbatch_args),
                    "executor": "slurm",
                    "hosts": [],
                }
            )
        return profiles

    #
    # Submission
    #
    def submit_slurm(self, data: dict) -> dict:
        """Submit a Slurm job from a data dict.

        On success: {"success": True, "job_id": ..., "jr_job_id": ..., "message": ...}
        On failure: {"error": ...}
        """
        cluster_name = data.get("cluster", self.default_cluster_name)
        cluster_ctx = self.clusters.get(cluster_name)
        if not cluster_ctx:
            return {"error": f"Unknown cluster: {cluster_name}"}

        with self.use_cluster(cluster_ctx):
            jr_job_id = S.generate_unique_job_name(data)
            job_name = data.get("job_name", jr_job_id)
            script_content = data.get("script", "")
            remote_dir = f"{self.remote_folder()}/{jr_job_id}"
            remote_script = f"{remote_dir}/script.sbatch"

            sbatch_args = []
            if "sbatch_args" in data and data["sbatch_args"]:
                sbatch_args = list(data["sbatch_args"])
            else:
                if (partition := data.get("partition")) is not None:
                    sbatch_args.append(f"--partition={partition}")
                if (nodes := data.get("nodes")) is not None:
                    sbatch_args.append(f"--nodes={nodes}")
                if (ntasks := data.get("ntasks")) is not None:
                    sbatch_args.append(f"--ntasks={ntasks}")
                if (cpus_per_task := data.get("cpus_per_task")) is not None:
                    sbatch_args.append(f"--cpus-per-task={cpus_per_task}")
                if (mem := data.get("mem")) is not None:
                    sbatch_args.append(f"--mem={mem}")
                if (time_limit := data.get("time_limit")) is not None:
                    sbatch_args.append(f"--time={time_limit}")
                if (gpus_per_task := data.get("gpus_per_task")) is not None:
                    sbatch_args.append(f"--gpus-per-task={gpus_per_task}")
                if (ntasks_per_node := data.get("ntasks_per_node")) is not None:
                    sbatch_args.append(f"--ntasks-per-node={ntasks_per_node}")
                if data.get("exclusive"):
                    sbatch_args.append("--exclusive")
                if (export_val := data.get("export")) is not None:
                    sbatch_args.append(f"--export={export_val}")
                if (nodelist := data.get("nodelist")) is not None:
                    sbatch_args.append(f"-w {nodelist}")

            # Dependencies apply to profile arguments as well (pipelines)
            if dependencies := data.get("dependency"):
                dep = [f"{event}:{job_id}" for event, job_id in dependencies]
                sbatch_args = [a for a in sbatch_args if not a.startswith("--dependency")]
                sbatch_args.append(f"--dependency={','.join(dep)}")
            # Held until released by the step it waits on (ssh step of a pipeline)
            if data.get("hold"):
                sbatch_args.append("--hold")

            sbatch_args.extend(
                [
                    f"--job-name={job_name}",
                    f'--comment="jr_job_id={jr_job_id}"',
                    # the submit prologue cd's into the job folder, so these are relative to it
                    "--output=log.stdout",
                    "--error=log.stderr",
                ]
            )

            try:
                resolved_script = resolve_secrets(script_content, self.secret_store)
                prologue = resolve_secrets(
                    data.get("prologue") or self._default_script("prologue.sh"), self.secret_store
                )
                epilogue = resolve_secrets(
                    data.get("epilogue") or self._default_script("epilogue.sh"), self.secret_store
                )
            except ValueError as e:
                return {"error": str(e)}

            if data.get("pipeline_log"):
                epilogue += S.pipeline_epilogue(data.get("pipeline_step", ""), data["pipeline_log"])

            # `# {START}` / `# {END}` expanded, hooks at `# {START}` or after the #SBATCH header
            try:
                resolved_script = S.inject_epilogue_hook(
                    resolved_script,
                    remote_dir,
                    cluster_ctx.login_host,
                    proxy=bool(data.get("proxy", cluster_ctx.proxy)),
                    scripts_dir=self.scripts_dir,
                    jr_job_id=jr_job_id,
                )
            except S.PlaceholderError as e:
                return {"error": str(e)}

            result = self.remote_command(self.ssh_host(), f"'mkdir -p {remote_dir}'")
            if not result["success"]:
                return {"error": f"Failed to create remote dir: {result['stderr']}"}

            sbatch_cmd = f"sbatch {' '.join(sbatch_args)} -- {remote_script}"

            uploads = [
                ("script.sbatch", resolved_script),
                ("cmd.sh", sbatch_cmd),
                ("prologue.sh", S.make_prologue(jr_job_id, remote_dir, prologue, self.scripts_dir)),
                ("epilogue.sh", S.make_epilogue(jr_job_id, remote_dir, epilogue, self.scripts_dir)),
            ]
            for name, text in uploads:
                result = self._upload_text(self.ssh_host(), text, f"{remote_dir}/{name}")
                if not result["success"]:
                    return {"error": f"Failed to upload {name}: {result['stderr']}"}

            # The prologue runs on the login node, then submits the job
            log.info(sbatch_cmd)
            result = self.remote_command(self.ssh_host(), f"'bash {remote_dir}/prologue.sh'", timeout=300)

            if result["success"]:
                job_id_match = re.search(r"Submitted batch job (\d+)", result["stdout"])
                job_id = job_id_match.group(1) if job_id_match else None

                meta_dir = self.safe_job_path(jr_job_id, "meta")
                os.makedirs(meta_dir, exist_ok=True)
                if job_id:
                    with open(os.path.join(meta_dir, "job_id.txt"), "w") as mf:
                        mf.write(job_id)
                with open(os.path.join(meta_dir, "cluster.txt"), "w") as mf:
                    mf.write(cluster_name)

                return {
                    "success": True,
                    "job_id": job_id,
                    "jr_job_id": jr_job_id,
                    "message": result["stdout"],
                }
            else:
                return {"error": result["stderr"]}

    def submit_ssh(self, data: dict) -> dict:
        """Run a script on a node outside of Slurm (data mover with internet access).

        Two halves, started detached, that talk through files of the job folder (shared filesystem):
          - dm_runner.sh on `host` (an ssh alias of the server machine), started first:
            runs the script once told to (go in meta/control), writes its exit code (meta/dm.status)
          - runner.sh on the login node: waits for `slurm_deps` (slurm job ids) and `ssh_deps`
            (job folders of other ssh steps), tells the data mover to go, then releases the held
            slurm jobs listed in `release` on success or cancels them on failure.
        The data mover cannot reach the GPU cluster's Slurm and the login node cannot ssh to it
        (MFA), so the server starts both and is not needed afterwards.

        `jr_job_id` can be reserved beforehand so other steps can refer to the job folder.
        """
        cluster_name = data.get("cluster", self.default_cluster_name)
        cluster_ctx = self.clusters.get(cluster_name)
        if not cluster_ctx:
            return {"error": f"Unknown cluster: {cluster_name}"}

        host = data.get("host")
        if not host:
            return {"error": "An ssh job needs a host"}

        with self.use_cluster(cluster_ctx):
            jr_job_id = data.get("jr_job_id") or S.generate_unique_job_name(data)
            remote_dir = f"{self.remote_folder()}/{jr_job_id}"

            try:
                resolved_script = resolve_secrets(data.get("script", ""), self.secret_store)
                prologue = resolve_secrets(
                    data.get("prologue") or self._default_script("prologue.sh"), self.secret_store
                )
                epilogue = resolve_secrets(
                    data.get("epilogue") or self._default_script("epilogue.sh"), self.secret_store
                )
            except ValueError as e:
                return {"error": str(e)}

            # `# {START}` / `# {END}`: job folder, snapshot, end.txt (no slurm hooks outside of slurm).
            # Without placeholders the script is run as is.
            try:
                resolved_script = S.expand_placeholders(
                    resolved_script, jr_job_id, remote_dir, scripts_dir=self.scripts_dir, fallback=False
                )
            except S.PlaceholderError as e:
                return {"error": str(e)}

            runner = self._render_script(
                "ssh_runner.sh",
                JOB_ID=jr_job_id,
                JOB_DIR=remote_dir,
                HOST=host,
                SLURM_DEPS=" ".join(str(d) for d in data.get("slurm_deps", [])),
                SSH_DEPS=" ".join(data.get("ssh_deps", [])),
                RELEASE=" ".join(str(d) for d in data.get("release", [])),
                STEP=data.get("pipeline_step", "") or jr_job_id,
                LOG=data.get("pipeline_log", "") or "meta/pipeline.log",
            )

            result = self.remote_command(self.ssh_host(), f"'mkdir -p {remote_dir}/meta'")
            if not result["success"]:
                return {"error": f"Failed to create remote dir: {result['stderr']}"}

            # The prologue runs cmd.sh, which here starts the runner in the background
            cmd = "setsid nohup bash ./runner.sh > meta/runner.log 2>&1 < /dev/null &\n"
            dm_runner = self._render_script("dm_runner.sh", JOB_ID=jr_job_id, JOB_DIR=remote_dir)
            uploads = [
                ("script.sbatch", resolved_script),
                ("runner.sh", runner),
                ("dm_runner.sh", dm_runner),
                # created before either half starts, they only change content afterwards:
                # NFS caches "does not exist", a file created later can stay invisible on the other node
                ("meta/control", "wait\n"),
                ("meta/dm.status", "starting\n"),
                ("cmd.sh", cmd),
                ("prologue.sh", S.make_prologue(jr_job_id, remote_dir, prologue, self.scripts_dir)),
                ("epilogue.sh", S.make_epilogue(jr_job_id, remote_dir, epilogue, self.scripts_dir)),
            ]
            for name, text in uploads:
                result = self._upload_text(self.ssh_host(), text, f"{remote_dir}/{name}")
                if not result["success"]:
                    return {"error": f"Failed to upload {name}: {result['stderr']}"}

            # 1. the data mover half, it waits for go in meta/control
            # `cd || exit; cmd &` and not `cd && cmd &`: the latter backgrounds a subshell that keeps
            # the ssh session open (ssh would wait for the whole step)
            start_dm = (
                f"cd {remote_dir} || exit 1; setsid nohup bash ./dm_runner.sh > meta/dm_runner.log 2>&1 < /dev/null &"
            )
            result = self.remote_command(host, shlex.quote(start_dm), timeout=60)
            if not result["success"]:
                return {"error": f"Failed to start the step on {host}: {result['stderr']}"}

            # 2. the login node half, through the prologue
            result = self.remote_command(self.ssh_host(), f"'bash {remote_dir}/prologue.sh'", timeout=300)
            if not result["success"]:
                # the data mover half would wait forever
                self.remote_command(self.ssh_host(), f"'echo abort > {remote_dir}/meta/control'", timeout=30)
                return {"error": result["stderr"]}

            meta_dir = self.safe_job_path(jr_job_id, "meta")
            os.makedirs(meta_dir, exist_ok=True)
            with open(os.path.join(meta_dir, "cluster.txt"), "w") as mf:
                mf.write(cluster_name)
            with open(os.path.join(meta_dir, "executor.txt"), "w") as mf:
                mf.write(f"ssh {host}")

            return {
                "success": True,
                "job_id": None,
                "jr_job_id": jr_job_id,
                "remote_dir": remote_dir,
                "message": result["stdout"],
            }

    #
    # Accounting
    #
    def fetch_latest_job_acc(self, job_id):
        with self._fetch_lock:
            # at most one sacct every _min_interval seconds
            time_since_last = time.time() - self._last_fetch_time
            if time_since_last < self._min_interval:
                time.sleep(self._min_interval - time_since_last)

            self._last_fetch_time = time.time()

            log.debug("Fetching job acc for %s", job_id)
            result = self.remote_command(self.ssh_host(), f"sacct --json -j {job_id}")

            if not result["success"]:
                return {}

            jobs = json.loads(result["stdout"])["jobs"]

            if len(jobs) > 0:
                return jobs[0]

            return {}

    def fetch_latest_job_acc_cached(self, jr_job_id, job_id):
        data = self.fetch_latest_job_acc(job_id)

        if len(data) != 0:
            p = self.safe_job_path(jr_job_id, "meta", "acc.json")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fp:
                json.dump(data, fp)

        return data

    def get_cached_state(self, jr_job_id, job_id):
        # If job_id not provided, try to read from job_id.txt
        if job_id is None or job_id == 0:
            job_id_file = self.safe_job_path(jr_job_id, "meta", "job_id.txt")
            if os.path.exists(job_id_file):
                try:
                    with open(job_id_file) as f:
                        job_id = int(f.read().strip())
                except Exception:
                    pass

        with self.cache_invalidator(jr_job_id, "acc.json", limit=30) as is_old:
            if not is_old:
                sacct_info = self.safe_job_path(jr_job_id, "meta", "acc.json")
                squeue_info = self.safe_job_path(jr_job_id, "meta", "info.json")

                if os.path.exists(sacct_info):
                    try:
                        with open(sacct_info) as fp:
                            sacct = json.load(fp)
                            state = S.get_acc_state(sacct)
                            if state and S.is_state_terminal(state) and self.belongs_to_job(jr_job_id, sacct):
                                return state
                    except Exception:
                        pass

                if os.path.exists(squeue_info):
                    try:
                        with open(squeue_info) as fp:
                            squeue = json.load(fp)
                            state = S.get_info_state(squeue)
                            if state and S.is_state_terminal(state) and self.belongs_to_job(jr_job_id, squeue):
                                return state
                    except Exception:
                        pass

        # Cached state is non-terminal or missing -- query sacct for the real state
        sacct = self.fetch_latest_job_acc_cached(jr_job_id, job_id)
        return S.get_acc_state(sacct)

    def is_job_state_terminal(self, jr_job_id, job_id):
        return S.is_state_terminal(self.get_cached_state(jr_job_id, job_id))

    #
    # Dispatch
    #
    def handle(self, route: Route, request: RequestInfo, params: dict, query: dict) -> Reply:
        """Run the handler of `route`: cluster selection, errors, agent log"""
        kwargs = dict(params)
        for name in route.query:
            kwargs[name] = query.get(name)
        if route.body:
            kwargs["body"] = request.body
        if route.request:
            kwargs["request"] = request

        with self.use_cluster(jr_job_id=params.get("jr_job_id"), name=query.get("cluster")):
            try:
                result = getattr(self, route.handler)(**kwargs)
            except BujangError as err:
                result = (err.payload, err.status_code)
            except Exception as err:
                traceback.print_exc()
                result = ({"error": str(err)}, 500)

            reply = to_reply(result)
            self.agent.log_call(request, reply.status, reply.json(), reply.is_json, self.job_dir)
        return reply

    #
    # Routes: jobs
    #
    def persisted_old(self):
        """Get a list of job output still available"""
        try:
            result = self.remote_command(self.ssh_host(), f"'ls {self.remote_folder()}'")

            if not result["success"]:
                return {"error": f"Failed to get jobs: {result['stderr']}"}, 500

            jobs = list(filter(lambda x: x != "", result["stdout"].split("\n")))

            # Sort by creation time (oldest first) to preserve server send order
            def get_remote_creation_time(job_id):
                stat_result = self.remote_command(
                    self.ssh_host(), f"'stat -c %Y {self.remote_folder()}/{job_id} 2>/dev/null || echo 0'"
                )
                if stat_result["success"]:
                    try:
                        return float(stat_result["stdout"].strip())
                    except ValueError:
                        return 0
                return 0

            return sorted(jobs, key=get_remote_creation_time)

        except Exception as e:
            traceback.print_exc()
            return {"error": str(e)}, 500

    def persisted(self):
        return self.persisted_limited(100)

    def status(self):
        # this works even during maintenance
        result = self.remote_command(self.ssh_host(), "sinfo -h")

        if result["success"]:
            return {"status": "online"}

        return {"status": "offline", "reason": result["stderr"]}

    def persisted_limited(self, limit=None):
        """Get a list of job output still available"""
        cache = self.cache
        try:
            for cluster in self.clusters_in_use():
                with self.use_cluster(cluster):
                    if self.rsync_jobrunner_folder() != 0:
                        log.info("Stale %s", cluster.name)

            def load_info(dir_path, modification_time):
                # ssh steps: no info.json (written by slurm jobs), their state changes inside meta/
                # without touching the folder mtime, so it is not cached
                if (ssh_info := S.ssh_step_info(dir_path)) is not None:
                    return ssh_info

                key = f"{dir_path}:{modification_time}"

                if value := cache.get(key):
                    return value

                info_path = os.path.join(dir_path, "meta", "info.json")

                if os.path.exists(info_path):
                    with open(info_path) as fp:
                        try:
                            info = json.load(fp)
                            cache.set(key, info, timeout=3600)
                            return info
                        except Exception:
                            return {}
                return {}

            def load_acc(dir_path, jr_job_id, job_id):
                # Fallback: read job_id from job_id.txt if not in info.json
                if job_id is None:
                    job_id_file = os.path.join(dir_path, "meta", "job_id.txt")
                    if os.path.exists(job_id_file):
                        try:
                            with open(job_id_file) as f:
                                job_id = f.read().strip()
                        except Exception:
                            pass

                key = dir_path

                def queue_update():
                    if job_id is not None:

                        def update():
                            acc = self.fetch_latest_job_acc_cached(jr_job_id, job_id)
                            cache.set(key, acc, timeout=3600)

                        # a new thread does not inherit the cluster of the request
                        threading.Thread(target=contextvars.copy_context().run, args=(update,)).start()

                if (value := cache.get(key)) and self.belongs_to_job(jr_job_id, value):
                    if not S.is_acc_terminal(value):
                        log.debug("Job acc not terminal, updating")
                        queue_update()
                    return value

                acc_path = os.path.join(dir_path, "meta", "acc.json")

                # Note that the job acc info might be out dated
                # We could check the job status make sure it is a terminal state
                if os.path.exists(acc_path):
                    with open(acc_path) as fp:
                        try:
                            info = json.load(fp)

                            if not self.belongs_to_job(jr_job_id, info):
                                log.debug("Job acc of %s belongs to another job, updating", jr_job_id)
                                queue_update()
                                return {}

                            if not S.is_acc_terminal(info):
                                log.debug("Job acc not terminal, updating")
                                queue_update()
                            else:
                                cache.set(key, info, timeout=3600)
                            return info
                        except Exception:
                            traceback.print_exc()
                            queue_update()
                            return {}

                if job_id is not None:
                    log.debug("Job acc missing, loading")
                    queue_update()

                return {}

            def load_job_acc(dir_path, jr_job_id, job_id, cluster_name):
                with self.use_cluster(self.clusters.get(cluster_name) or self.default_cluster):
                    return load_acc(dir_path, jr_job_id, job_id)

            default = self.default_cluster_name
            job_dirs = []
            for item in os.listdir(self.local_folder()):
                item_path = self.safe_job_path(item)
                if os.path.isdir(item_path) and item[0] != ".":
                    stat = os.stat(item_path)
                    info = load_info(item_path, stat.st_mtime)

                    cluster = default
                    cluster_file = os.path.join(item_path, "meta", "cluster.txt")
                    if os.path.exists(cluster_file):
                        try:
                            with open(cluster_file) as f:
                                cluster = f.read().strip()
                        except Exception:
                            pass

                    job_dirs.append(
                        {
                            "name": item,
                            "cluster": cluster,
                            "creation_time": stat.st_ctime,
                            "last_modified": stat.st_mtime,
                            "last_accessed": stat.st_atime,
                            "freshness": time.time() - stat.st_mtime,
                            "info": info,
                            # submitted by an agent (MCP server): session, name, reason
                            "agent": read_tag(item_path),
                            # info.json of another job (copied by a rerun): its job id is not ours,
                            # load_acc falls back to job_id.txt
                            "acc": load_job_acc(
                                item_path,
                                item,
                                info.get("job_id") if self.belongs_to_job(item, info) else None,
                                cluster,
                            ),
                        }
                    )

            # Most recently modified first
            jobs = sorted(job_dirs, key=lambda x: x["freshness"], reverse=False)

            if limit is None:
                return jobs

            return jobs[:limit]

        except Exception as e:
            traceback.print_exc()
            return {"error": str(e)}, 500

    def all_jobs(self):
        """Get list of all slurm jobs"""
        try:
            result = self.remote_command(self.ssh_host(), "'sacct -u $USER --json'")

            if not result["success"]:
                return {"error": f"Failed to get jobs: {result['stderr']}"}, 404

            return json.loads(result["stdout"])["jobs"]

        except Exception as e:
            return {"error": str(e)}, 500

    def active_job_status(self, job_id):
        """squeue of one job"""
        job_id = S.validate_slurm_job_id(job_id)

        try:
            result = self.remote_command(self.ssh_host(), f"'squeue -u $USER -j {job_id} --json'")

            if not result["success"]:
                return {"error": f"Failed to get jobs: {result['stderr']}"}, 404

            return json.loads(result["stdout"])["jobs"][0]

        except Exception as e:
            return {"error": str(e)}, 500

    def old_job_status(self, job_id):
        """sacct of one job"""
        job_id = S.validate_slurm_job_id(job_id)

        try:
            result = self.remote_command(self.ssh_host(), f"'sacct -u $USER -j {job_id} --json'")

            if not result["success"]:
                return {"error": f"Failed to get jobs: {result['stderr']}"}, 404

            return json.loads(result["stdout"])["jobs"][0]

        except Exception as e:
            return {"error": str(e)}, 500

    def jobs(self, cluster=None):
        """Pending slurm jobs of one cluster (?cluster=) or of all the clusters in use"""

        def cluster_jobs(ctx):
            with self.use_cluster(ctx):
                result = self.remote_command(self.ssh_host(), "'squeue --json -u $USER'")

                if not result["success"]:
                    return ctx.name, None, result["stderr"]

                jobs = json.loads(result["stdout"])["jobs"]

                # Extract jr_job_id from comment field for each job
                for job in jobs:
                    job["jr_job_id"] = None
                    job["cluster"] = ctx.name

                    if (comment := job.get("comment")) is not None:
                        for kv in comment.split(";"):
                            try:
                                k, v = kv.split("=")
                                job[k] = v
                            except ValueError:
                                pass

                    job["agent"] = None
                    if job["jr_job_id"]:
                        try:
                            job["agent"] = read_tag(safe_path(self.local_folder(), job["jr_job_id"]))
                        except Exception:
                            pass
                return ctx.name, jobs, None

        try:
            if cluster:
                if cluster not in self.clusters:
                    return {"error": f"Unknown cluster: {cluster}"}, 400
                clusters = [self.clusters[cluster]]
            else:
                clusters = self.clusters_in_use()

            if not clusters:
                return []

            # Every cluster is a separate ssh, do not wait for them one after the other
            with ThreadPoolExecutor(max_workers=len(clusters)) as pool:
                results = list(pool.map(lambda c: contextvars.copy_context().run(cluster_jobs, c), clusters))

            jobs = []
            errors = []
            for cluster_name, found, error in results:
                if error is not None:
                    errors.append(f"{cluster_name}: {error}")
                else:
                    jobs.extend(found)

            # A cluster that is down should not hide the jobs of the others
            if errors and not jobs and len(errors) == len(results):
                return {"error": f"Failed to get jobs: {'; '.join(errors)}"}, 500

            return jobs

        except Exception as e:
            traceback.print_exc()
            return {"error": str(e)}, 500

    def save_job(self, jr_job_id: str, message: str):
        """Commit the job folder to the git repository of the local cache, and push"""
        try:
            if self.rsync_jobrunner_job(jr_job_id) == 0:
                cache_dir = self.safe_job_path(jr_job_id)

                cmd = f'git add {cache_dir} && git commit -m "{message}" && git push {self.config.save_push}'

                self.runner.shell(cmd, cwd=cache_dir)

            return {}
        except Exception as e:
            return {"error": str(e)}, 500

    def rerun(self, jr_job_id: str):
        """Rerun a previous job"""
        old_jr_job_id = jr_job_id
        new_jr_job_id = S.generate_unique_job_name(from_job_id=jr_job_id)

        old_local_dir = f"{self.local_folder()}/{old_jr_job_id}"
        new_local_dir = f"{self.local_folder()}/{new_jr_job_id}"
        new_remote_dir = f"{self.remote_folder()}/{new_jr_job_id}"

        old_local_script = f"{old_local_dir}/script.sbatch"
        new_local_script = f"{new_local_dir}/script.sbatch"

        old_cmd_path = f"{old_local_dir}/cmd.sh"

        result = self.local_command("mkdir", "-p", new_local_dir)

        if not result["success"]:
            return {"error": f"Failed to create job directory: {result['stderr']}"}, 500

        # Copy old_remote_script to new job
        result = self.local_command("cp", old_local_script, new_local_script)
        if not result["success"]:
            return {"error": f"Failed to copy script: {result['stderr']}"}, 500

        # Resolve secrets in the copied script before sending to cluster
        try:
            with open(new_local_script) as fp:
                script_text = fp.read()
            resolved_text = resolve_secrets(script_text, self.secret_store)
            if S.has_bujang_blocks(resolved_text):
                # bujang's blocks expanded again for the new job (replaced, not repeated),
                # with the proxy setting of the first submission
                options = S.block_options(resolved_text, "START") or S.block_options(resolved_text, "HOOKS") or []
                ctx = self.current_cluster()
                resolved_text = S.inject_epilogue_hook(
                    resolved_text,
                    new_remote_dir,
                    ctx.login_host,
                    proxy="proxy" in options,
                    scripts_dir=self.scripts_dir,
                    jr_job_id=new_jr_job_id,
                )
            else:
                # older jobs: unmarked hooks that embed the job folder, point them to the new job
                resolved_text = resolved_text.replace(old_jr_job_id, new_jr_job_id)
            with open(new_local_script, "w") as fp:
                fp.write(resolved_text)
        except ValueError as e:
            # also S.PlaceholderError
            return {"error": str(e)}, 400

        result = self.local_command("cat", old_cmd_path)
        if not result["success"]:
            return {"error": f"Failed to retrieve previous job command: {result['stderr']}"}, 500

        old_cmd = result["stdout"]

        # Remove old dependency requirements
        old_cmd = re.sub(r"--dependency=[a-z:0-9,\?]*", "", old_cmd)

        # Older jobs wrote home-relative log paths, the submit prologue now cd's into the job folder
        old_cmd = re.sub(r"--output=\S+", "--output=log.stdout", old_cmd)
        old_cmd = re.sub(r"--error=\S+", "--error=log.stderr", old_cmd)

        new_cmd = "'" + old_cmd.replace(old_jr_job_id, new_jr_job_id) + "'"

        with open(f"{new_local_dir}/cmd.sh", "w") as fp:
            fp.write(new_cmd[1:-1])
            fp.flush()

        # Carry over the login node hooks (older jobs do not have them)
        has_prologue = os.path.exists(f"{old_local_dir}/prologue.sh")
        for name in ("prologue.sh", "epilogue.sh"):
            old_hook = f"{old_local_dir}/{name}"
            if os.path.exists(old_hook):
                with open(old_hook) as fp:
                    hook_text = fp.read().replace(old_jr_job_id, new_jr_job_id)
                with open(f"{new_local_dir}/{name}", "w") as fp:
                    fp.write(hook_text)

        # rsync the job to remote
        result = self.local_command("rsync", "-az", new_local_dir + "/", f"{self.ssh_host()}:{new_remote_dir}")
        if not result["success"]:
            return {"error": f"Failed to retrieve previous job command: {result['stderr']}"}, 500

        # Submit job, through the prologue on the login node when there is one
        if has_prologue:
            result = self.remote_command(self.ssh_host(), f"'bash {new_remote_dir}/prologue.sh'", timeout=300)
        else:
            result = self.remote_command(self.ssh_host(), new_cmd)

        if result["success"]:
            job_id_match = re.search(r"Submitted batch job (\d+)", result["stdout"])
            job_id = job_id_match.group(1) if job_id_match else None

            # like a submission: the monitoring routes find the cluster and job id of the job
            meta_dir = os.path.join(new_local_dir, "meta")
            os.makedirs(meta_dir, exist_ok=True)
            with open(os.path.join(meta_dir, "cluster.txt"), "w") as mf:
                mf.write(self.current_cluster().name)
            if job_id:
                with open(os.path.join(meta_dir, "job_id.txt"), "w") as mf:
                    mf.write(job_id)

            return {"success": True, "job_id": job_id, "jr_job_id": new_jr_job_id, "message": result["stdout"]}
        else:
            return {"error": result["stderr"]}, 500

    def job_script(self, jr_job_id: str):
        """Get the script and sbatch args used for a previous job"""
        try:
            local_dir = f"{self.local_folder()}/{jr_job_id}"
            script_path = f"{local_dir}/script.sbatch"
            cmd_path = f"{local_dir}/cmd.sh"

            script_content = ""
            if os.path.exists(script_path):
                with open(script_path) as fp:
                    script_content = fp.read()

            sbatch_args = []
            job_name = ""
            if os.path.exists(cmd_path):
                with open(cmd_path) as fp:
                    cmd_content = fp.read().strip()

                # Parse sbatch args from cmd.sh: "sbatch --arg1=val1 --arg2 ... -- /path/to/script"
                parts = cmd_content.split(" -- ", 1)
                if parts:
                    args_str = re.sub(r"^sbatch\s+", "", parts[0]).strip()
                    try:
                        tokens = shlex.split(args_str)
                    except ValueError:
                        tokens = args_str.split()

                    for token in tokens:
                        if token.startswith("--job-name="):
                            job_name = token.split("=", 1)[1]
                        elif token.startswith(("--comment=", "--output=", "--error=")):
                            continue
                        else:
                            sbatch_args.append(token)

            # script: what the user wrote (placeholders, without bujang's blocks), raw_script: as submitted
            return {
                "script": S.template_form(script_content),
                "raw_script": script_content,
                "sbatch_args": sbatch_args,
                "job_name": job_name,
            }
        except Exception as e:
            return {"error": str(e)}, 500

    def early_sync(self, jr_job_id, job_id):
        """rsync the results of a running job from its compute node (BujangConfig.early_sync_*)"""
        host_template = self.config.early_sync_host
        source_template = self.config.early_sync_source

        squeue_info = self.safe_job_path(jr_job_id, "meta", "info.json")
        if host_template and source_template and os.path.exists(squeue_info):
            with open(squeue_info) as fp:
                info = json.load(fp)

            host = info.get("batch_host")
            values = {"batch_host": host, "job_id": job_id, "jr_job_id": jr_job_id}
            compute_node = host_template.format(**values)
            source = source_template.format(**values)

            result = self.local_command(
                "rsync",
                "-az",
                f"{compute_node}:{source}",
                f"{self.local_folder()}/{jr_job_id}/{self.config.early_sync_target}",
            )

            if result["success"]:
                return {"status": "ok"}

        return {"status": "notok"}

    def submit(self, body=None):
        """Submit a new Slurm job"""
        try:
            if not body:
                return {"error": "No data provided"}, 400

            try:
                S.check_placeholders(body.get("script", ""))
            except S.PlaceholderError as e:
                return {"error": str(e)}, 400

            result = self.submit_slurm(body)

            if result.get("success"):
                return result
            return result, 500
        except Exception as e:
            return {"error": str(e)}, 500

    def cancel(self, job_id, cluster=None):
        """Cancel a Slurm job"""
        try:
            job_id = S.validate_slurm_job_id(job_id)

            # ?cluster= when the caller knows it, else from the jobs we submitted
            ctx = None
            if cluster is None:
                ctx = self.find_cluster_of_slurm_job(job_id)

            with self.use_cluster(ctx):
                result = self.remote_command(self.ssh_host(), f"scancel {job_id}")

            if result["success"]:
                return {"success": True, "message": f"Job {job_id} cancelled successfully"}
            return {"error": result["stderr"]}, 500

        except Exception as e:
            return {"error": str(e)}, 500

    def job_acc(self, jr_job_id, job_id=None):
        """sacct of a job, cached in meta/acc.json once terminal"""

        def fetch():
            try:
                if job_id is None:
                    return {}
                return self.fetch_latest_job_acc(S.validate_slurm_job_id(job_id))
            except Exception as e:
                return {"error": str(e)}, 500

        # this route does not write the cache, fetch_latest_job_acc_cached does
        return self._local_cache("acc.json", jr_job_id, fetch, self.job_acc_cache_status, write=False)

    def _fetch_job_info(self, job_id):
        try:
            if job_id is None:
                return {}

            job_id = S.validate_slurm_job_id(job_id)
            result = self.remote_command(self.ssh_host(), f"scontrol show job --json {job_id}")

            if not result["success"]:
                return {"error": f"Failed to get job info: {result['stderr']}"}, 500

            jobs = json.loads(result["stdout"])["jobs"]

            if len(jobs) > 0:
                return jobs[0]

            return {}

        except Exception as e:
            return {"error": str(e)}, 500

    def job_info(self, jr_job_id, job_id=None):
        """scontrol of a job, cached in meta/info.json once terminal"""
        return self._local_cache(
            "info.json", jr_job_id, lambda: self._fetch_job_info(job_id), self.job_info_cache_status
        )

    def job_info_cached(self, jr_job_id):
        def fetch():
            result = self.job_info(jr_job_id=jr_job_id, job_id=None)
            if isinstance(result, JSONFile):
                with open(result.path) as fp:
                    return json.load(fp)
            return result

        return self._local_cache("info.json", jr_job_id, fetch, self.job_info_cache_status)

    def job_status(self, jr_job_id, job_id):
        """State of the job"""
        return {"status": self.get_cached_state(jr_job_id, job_id)}

    def ssh_job_status(self, jr_job_id):
        """Status of an ssh step (no slurm job id), read from its job folder on the cluster"""
        # it goes in a shell command
        if not _SAFE_ID.fullmatch(jr_job_id):
            return {"error": "Invalid job id"}, 400
        result = self.remote_command(
            self.ssh_host(), f"'cat {self.remote_folder()}/{jr_job_id}/meta/state'", timeout=15
        )
        if result["success"] and result["stdout"].strip():
            state = result["stdout"].strip()
        else:
            # folder removed by the bookkeeping once finished: the synced copy
            info = S.ssh_step_info(self.safe_job_path(jr_job_id)) or {}
            state = info.get("ssh_state")
            if state is None:
                return {"error": f"{jr_job_id} is not an ssh step"}, 404
        return {"status": S.ssh_state_as_slurm(state), "state": state}

    def job_cluster_info(self, jr_job_id):
        """Cluster the job was submitted to (the default cluster for jobs saved before multi cluster support)"""
        cluster = self.job_cluster(jr_job_id) or self.default_cluster
        executor = "slurm"
        try:
            with open(self.safe_job_path(jr_job_id, "meta", "executor.txt")) as fp:
                executor = fp.read().strip().split()[0] or "slurm"
        except (OSError, IndexError):
            pass
        return {
            "cluster": cluster.name if cluster else None,
            "login": cluster.login if cluster else None,
            "executor": executor,
        }

    def _log_size(self, jr_job_id, name):
        try:
            cache_file = os.path.join(self.safe_job_path(jr_job_id), name)
            size = os.path.getsize(cache_file) if os.path.exists(cache_file) else 0
            return {"size": size}
        except Exception as e:
            return {"error": str(e)}, 500

    def _log_tail(self, jr_job_id, name):
        try:
            log_path = f"{self.remote_folder()}/{jr_job_id}/{name}"
            result = self.remote_command(self.ssh_host(), f"'tail -n 100 {log_path}'")
            return result["stdout"]
        except Exception as e:
            return {"error": str(e)}, 500

    def stdout_size(self, jr_job_id):
        return self._log_size(jr_job_id, "log.stdout")

    def stderr_size(self, jr_job_id):
        return self._log_size(jr_job_id, "log.stderr")

    def stdout(self, jr_job_id, start=None, end=None):
        return self._rsync_load("log.stdout", jr_job_id, start, end)

    def stderr(self, jr_job_id, start=None, end=None):
        return self._rsync_load("log.stderr", jr_job_id, start, end)

    def stdout_tail(self, jr_job_id):
        return self._log_tail(jr_job_id, "log.stdout")

    def stderr_tail(self, jr_job_id):
        return self._log_tail(jr_job_id, "log.stderr")

    #
    # Routes: templates, clusters, profiles
    #
    def templates_list(self):
        """Scripts of the cluster folders of the script roots"""
        try:
            return self.templates.list_templates()
        except Exception as e:
            return {"error": f"Failed to load templates: {str(e)}"}, 500

    def template_content(self, template_name):
        try:
            script_file = self.templates.find_template(template_name)

            if script_file is None:
                return {"error": f"Template {template_name} not found"}, 404

            with open(script_file) as fp:
                content = fp.read()

            return {"name": template_name, "content": content}

        except Exception as e:
            return {"error": f"Failed to load template: {str(e)}"}, 500

    def save_template(self, body=None):
        """Save a script template"""
        try:
            data = body
            template_name = data.get("name")
            content = data.get("content", "")

            if not template_name:
                return {"error": "Template name is required"}, 400

            if not content:
                return {"error": "Template content is required"}, 400

            # a script taken from a submitted job: without what bujang inserted
            content = S.template_form(content)
            try:
                S.check_placeholders(content)
            except S.PlaceholderError as e:
                return {"error": str(e)}, 400

            # over the existing one, saved in <save root>/<cluster>/
            script_file = self.templates.template_save_path(template_name)

            with open(script_file, "w") as fp:
                fp.write(content)

            return {"success": True, "message": f"Template {template_name} saved successfully"}

        except Exception as e:
            return {"error": f"Failed to save template: {str(e)}"}, 500

    def clusters_list(self):
        return [
            {"name": name, "ssh": ctx.ssh, "login": ctx.login, "proxy": ctx.proxy}
            for name, ctx in self.clusters.items()
        ]

    def config_sources_info(self):
        """Which plugin / file each cluster and profile came from"""
        return self.config_sources.describe()

    def profiles(self):
        try:
            return self.all_profiles()
        except Exception as e:
            return {"error": f"Failed to load profiles: {str(e)}"}, 500

    def save_profile(self, body=None):
        """Save a custom profile to the slurm profiles yaml"""
        try:
            data = body
            profile_name = data.get("name")
            sbatch_args = data.get("sbatch_args", [])
            cluster = data.get("cluster")

            if not profile_name:
                return {"error": "Profile name is required"}, 400

            path = self.config.profiles_path

            # Filter out dependency-related arguments (safety check)
            filtered_args = [arg for arg in sbatch_args if not arg.startswith("--dependency")]

            try:
                with open(path) as f:
                    configs = yaml.safe_load(f) or {}
            except FileNotFoundError:
                os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
                configs = {}

            if cluster:
                configs[profile_name] = {"cluster": cluster, "args": filtered_args}
            else:
                configs[profile_name] = filtered_args

            with open(path, "w") as f:
                yaml.dump(configs, f, default_flow_style=False, sort_keys=False)

            return {"success": True, "message": f"Profile {profile_name} saved successfully"}

        except Exception as e:
            return {"error": f"Failed to save profile: {str(e)}"}, 500

    #
    # Routes: secrets
    #
    def secrets_list(self):
        """List available secret names (never values)."""
        return self.secret_store.list_available()

    def secrets_test(self, name):
        """Resolve a secret and return a masked preview."""
        value = self.secret_store.get(name)
        if not value:
            return {"error": f'Secret "{name}" not found'}, 404
        return {"name": name, "masked": mask_value(value)}

    def secrets_set(self, body=None):
        """Add or update a secret in the .secrets file."""
        data = body or {}
        key = data.get("key", "").strip()
        value = data.get("value", "")

        if not key:
            return {"error": "key is required"}, 400
        # one KEY=VALUE line of the .secrets file: no newline injection
        if not SECRET_NAME.match(key):
            return {"error": "key: letters, digits and _ only ({{ secrets.NAME }})"}, 400
        if not isinstance(value, str) or "\n" in value or "\r" in value:
            return {"error": "value: a single line"}, 400

        fp = self.secret_store.file_provider()
        if fp is None:
            return {"error": "File provider not configured"}, 500

        fp.set(key, value)
        self.secret_store.clear_cache()
        return {"success": True, "message": f'Secret "{key}" saved'}

    def secrets_delete(self, name):
        """Remove a secret from the .secrets file."""
        fp = self.secret_store.file_provider()
        if fp is None:
            return {"error": "File provider not configured"}, 500

        if not fp.delete(name):
            return {"error": f'Secret "{name}" not found in file'}, 404

        self.secret_store.clear_cache()
        return {"success": True, "message": f'Secret "{name}" deleted'}

    #
    # Routes: settings (bujang.server.settings)
    #
    def settings_get(self):
        """Folders, database, plugins, MCP and whether the page may write (never a secret or password)"""
        return self.settings.info()

    def settings_update(self, body=None, request: RequestInfo | None = None):
        """Write local_cache / workdir / database_url to the user file (403 when read-only)"""
        return self.settings.update(body, request)

    def settings_secrets(self):
        """Secret names, their source and whether an environment variable shadows them (no values)"""
        return self.settings.secrets()

    def settings_ssh(self, file=None):
        """The plugin blocks of the ssh config `file` (~/.ssh/config): installed, values, conflicts"""
        return self.settings.ssh(file)

    def settings_ssh_plan(self, body=None):
        """The diff of an ssh config install / remove, nothing written"""
        return self.settings.ssh_plan(body)

    def settings_ssh_install(self, body=None, request: RequestInfo | None = None):
        """Install / update the plugin blocks in the ssh config, after a backup (403 when read-only)"""
        return self.settings.ssh_install(body, request)

    def settings_ssh_remove(self, body=None, request: RequestInfo | None = None):
        """Remove the plugin blocks from the ssh config, after a backup (403 when read-only)"""
        return self.settings.ssh_remove(body, request)

    def settings_ssh_test(self, body=None):
        """`bujang ssh test`: connect to the clusters, read only, never prompts, with a deadline"""
        return self.settings.ssh_test(body, self.ssh_check_runner)

    #
    # Routes: pipelines
    #
    def pipeline_list(self):
        try:
            return self.templates.list_pipelines()
        except Exception as e:
            return {"error": f"Failed to list pipeline: {str(e)}"}, 500

    def pipeline_save(self, body=None):
        try:
            data = body
            pipeline_name = data.get("name")

            with open(self.templates.pipeline_save_path(pipeline_name), "w") as fp:
                json.dump(data, fp, indent=2)

            return {"status": "ok"}
        except Exception as e:
            traceback.print_exc()
            return {"error": f"Failed to save pipeline: {str(e)}"}, 500

    def pipeline_load(self, name: str):
        try:
            path = self.templates.find_pipeline(name)
            if path is None:
                return {"error": f"Pipeline {name} not found"}, 404
            return JSONFile(path)

        except Exception as e:
            return {"error": f"Failed to save pipeline: {str(e)}"}, 500

    def scheduler_for_pipelines(self) -> Scheduler:
        return _JobRunnerScheduler(self)

    def _persist_pipeline_run(self, pipeline):
        """Write the run file and link every step of the pipeline to its job folder (best effort)"""
        run = pipeline.__json__()
        run_dir = f"{PIPELINE_RUNS}/{pipeline.job_id}"
        steps = pipeline.step_links()

        # Locally: every cluster has its own local folder under the cache
        local_run = safe_path(self.local_cache, run_dir)
        os.makedirs(local_run, exist_ok=True)
        with open(os.path.join(local_run, "pipeline.json"), "w") as fp:
            json.dump(run, fp, indent=2)

        for path, job in steps:
            try:
                ctx = self.clusters[job.cluster]
                link = os.path.join(local_run, *path)
                target = os.path.join(self.local_cache, ctx.local_folder, job.job_id)
                os.makedirs(os.path.dirname(link), exist_ok=True)
                if os.path.lexists(link):
                    os.unlink(link)
                os.symlink(os.path.relpath(target, os.path.dirname(link)), link)
            except Exception:
                traceback.print_exc()

        # On each cluster: link the jobs it runs
        clusters = {job.cluster for _, job in steps}
        for cluster in clusters:
            ctx = self.clusters[cluster]
            commands = []
            for path, job in steps:
                if job.cluster != cluster:
                    continue
                link = "/".join((run_dir,) + path)
                target = "../" * (len(path) + 1) + job.job_id
                commands.append(f"mkdir -p {shlex.quote(os.path.dirname(link))}")
                commands.append(f"ln -sfn {shlex.quote(target)} {shlex.quote(link)}")

            script = f"cd {ctx.remote_folder} && " + " && ".join(commands)
            result = self.remote_command(ctx.ssh, shlex.quote(script), timeout=30)
            if not result["success"]:
                log.warning("Failed to link pipeline %s on %s: %s", pipeline.job_id, cluster, result["stderr"])
                continue

            result = self._upload_text(
                ctx.ssh, json.dumps(run, indent=2), f"{ctx.remote_folder}/{run_dir}/pipeline.json"
            )
            if not result["success"]:
                log.warning("Failed to upload pipeline %s on %s: %s", pipeline.job_id, cluster, result["stderr"])

        return run

    def _submit_pipeline(self, pipeline):
        entry = self._pipeline_submissions[pipeline.job_id]
        try:
            # Submit the jobs, slurm ones first, ssh steps once their held jobs are known
            pipeline.schedule(self.scheduler_for_pipelines())

            # The jobs are submitted, a failure here must not fail the run
            try:
                self._persist_pipeline_run(pipeline)
            except Exception:
                traceback.print_exc()
            entry["status"] = "submitted"
        except Exception as e:
            traceback.print_exc()
            entry["status"] = "failed"
            entry["error"] = str(e)

    def run_pipeline_definition(self, definition, context=None, wait=False):
        """Start a pipeline run in a thread; returns the response of /pipeline/run"""
        # context: reserved for values shared by the jobs of the run
        try:
            pipeline = JobNode.from_json(definition)
            if not isinstance(pipeline, Pipeline):
                pipeline = Pipeline(definition.get("name", "pipeline"), pipeline)

            pipeline.job_id = S.generate_unique_job_name({"job_name": pipeline.name})
        except Exception as e:
            traceback.print_exc()
            return {"error": f"Invalid pipeline: {str(e)}"}, 400

        # a step script with a repeated `# {START}` / `# {END}` would fail in the background
        root = definition.get("definition", definition) if definition.get("type") == "pipeline" else definition
        for step in _run_steps(root):
            try:
                text = self.templates.read_template(step.get("script"))
            except Exception:
                continue  # reported by the submission
            try:
                S.check_placeholders(text)
            except S.PlaceholderError as e:
                return {"error": f"{step.get('script')}: {e}"}, 400

        self._pipeline_submissions[pipeline.job_id] = {
            "status": "submitting",
            "error": None,
            "name": pipeline.name,
            "started": time.time(),
        }
        thread = threading.Thread(target=self._submit_pipeline, args=(pipeline,), daemon=True)
        thread.start()
        if wait:
            thread.join()

        # Returns right away, the progress is at /pipeline/runs/<run_id>
        return {"success": True, "run_id": pipeline.job_id, "name": pipeline.name}

    def _fetch_run_status(self, run_id, run):
        """State of every step and the pipeline log, one ssh call per cluster"""
        steps = [dict(job) for job in _run_steps(run["definition"])]
        log_parts = []

        for cluster in sorted({job.get("cluster") for job in steps if job.get("cluster")}):
            ctx = self.clusters.get(cluster)
            if ctx is None:
                continue
            on_cluster = [job for job in steps if job.get("cluster") == cluster]
            slurm_ids = [str(job["slurm_jobid"]) for job in on_cluster if job.get("slurm_jobid")]

            cmd = [f"cat {ctx.remote_folder}/{PIPELINE_RUNS}/{run_id}/pipeline.log 2>/dev/null", "echo @@STATES@@"]
            for job in on_cluster:
                if job.get("executor") == "ssh":
                    folder = f"{ctx.remote_folder}/{job['job_id']}"
                    # MISSING: the folder of a finished step is removed by the bookkeeping (synced locally first)
                    cmd.append(
                        f'if [ -d {folder} ]; then echo "{job["job_id"]} $(cat {folder}/meta/state 2>/dev/null '
                        f'|| echo STARTING)"; else echo "{job["job_id"]} MISSING"; fi'
                    )
            if slurm_ids:
                ids = ",".join(slurm_ids)
                cmd.append(f"sacct -X -n -P -o JobID,State,Reason -j {ids} 2>/dev/null")
                # queued jobs: squeue has the pending reason (JobHeldUser), sacct does not
                cmd.append(f"squeue -h -o '%i|%T|%r' -j {ids} 2>/dev/null")

            result = self.remote_command(ctx.ssh, shlex.quote("; ".join(cmd)), timeout=30)
            if not result["success"] and not result["stdout"]:
                for job in on_cluster:
                    job.setdefault("state", "UNKNOWN")
                log_parts.append(f"[{cluster}] could not reach the cluster: {result['stderr'].strip()}")
                continue

            log_text, _, states = result["stdout"].partition("@@STATES@@\n")
            log_parts.append(log_text)

            by_job = {}
            by_slurm = {}
            for line in states.splitlines():
                if "|" in line:
                    jid, state, reason = (line.split("|") + ["", ""])[:3]
                    state = state.split()[0] if state else "UNKNOWN"
                    if state == "PENDING" and reason == "JobHeldUser":
                        state = "HELD"
                    by_slurm[jid] = state
                elif line.strip():
                    jid, _, state = line.strip().rpartition(" ")
                    by_job[jid] = state

            for job in on_cluster:
                if job.get("executor") == "ssh":
                    state = by_job.get(job["job_id"], "UNKNOWN")
                    if state == "MISSING":
                        local_state = os.path.join(self.local_cache, ctx.local_folder, job["job_id"], "meta", "state")
                        try:
                            with open(local_state) as fp:
                                state = fp.read().strip() or "UNKNOWN"
                        except OSError:
                            state = "UNKNOWN"
                    job["state"] = state
                else:
                    job["state"] = by_slurm.get(str(job.get("slurm_jobid")), "SUBMITTED")

        states = [job.get("state", "UNKNOWN") for job in steps]
        if any(st in _FINAL_STATES and st != "COMPLETED" for st in states):
            # a failed step: the run is over once nothing is left running or waiting
            overall = "failed" if all(st in _FINAL_STATES for st in states) else "failing"
        elif states and all(st == "COMPLETED" for st in states):
            overall = "completed"
        else:
            overall = "running"

        return {"state": overall, "steps": steps, "log": "".join(log_parts)}

    def pipeline_runs(self):
        """Pipeline runs, most recent first"""
        runs = {}
        root = safe_path(self.local_cache, PIPELINE_RUNS)
        if os.path.isdir(root):
            for run_id in os.listdir(root):
                path = os.path.join(root, run_id, "pipeline.json")
                if not os.path.exists(path):
                    continue
                try:
                    with open(path) as fp:
                        name = json.load(fp).get("name", run_id)
                except Exception:
                    name = run_id
                runs[run_id] = {
                    "run_id": run_id,
                    "name": name,
                    "started": os.path.getmtime(path),
                    "status": "submitted",
                }

        for run_id, entry in self._pipeline_submissions.items():
            runs[run_id] = {
                **runs.get(run_id, {}),
                "run_id": run_id,
                "name": entry["name"],
                "started": entry["started"],
                "status": entry["status"],
                "error": entry["error"],
            }

        return sorted(runs.values(), key=lambda r: r["started"], reverse=True)

    def pipeline_run_status(self, run_id):
        """Progress of a run: submission status, state of every step, pipeline log"""
        if not _SAFE_ID.fullmatch(run_id):
            return {"error": "Invalid run id"}, 400

        entry = self._pipeline_submissions.get(run_id, {})
        status = entry.get("status", "submitted")
        response = {"run_id": run_id, "status": status, "error": entry.get("error"), "name": entry.get("name")}

        path = safe_path(self.local_cache, PIPELINE_RUNS, run_id, "pipeline.json")
        if status != "submitted" or not os.path.exists(path):
            if not entry and not os.path.exists(path):
                return {"error": f"Unknown run {run_id}"}, 404
            return response

        with open(path) as fp:
            run = json.load(fp)
        response["name"] = run.get("name")

        # a few seconds of cache: several viewers poll the same run
        cached = self._pipeline_status_cache.get(run_id)
        if cached and time.time() - cached[0] < 5:
            progress = cached[1]
        else:
            try:
                progress = self._fetch_run_status(run_id, run)
            except Exception as e:
                traceback.print_exc()
                progress = {"state": "unknown", "steps": _run_steps(run["definition"]), "log": f"error: {e}"}
            self._pipeline_status_cache[run_id] = (time.time(), progress)

        response.update(progress)
        return response

    def pipeline_run_template(self, name, body=None):
        context = (body or {}).get("context", {})

        path = self.templates.find_pipeline(name)
        if path is None:
            return {"error": f"Pipeline {name} not found"}, 404
        with open(path) as fp:
            definition = json.load(fp)

        return self.run_pipeline_definition(definition, context)

    def pipeline_run(self, body=None):
        context = body.get("context", {})
        definition = body["definition"]

        return self.run_pipeline_definition(definition, context)

    #
    # Routes: agents
    #
    def agent_note(self, body=None, request: RequestInfo | None = None):
        return self.agent.note(request.headers if request else {}, body)

    def agent_activity(self, session=None, since=None, limit=None, writes=None):
        return self.agent.activity(
            session or None, since=_to_number(since, float), limit=_to_number(limit, int, 500), writes=writes
        )

    def agent_sessions(self):
        return self.agent.sessions()

    def agent_jobs(self):
        return self.agent.jobs(self.job_slurm_id)

    #
    # Routes: scheduled jobs
    #
    def scheduled_list(self):
        return self.scheduled.list()

    def scheduled_create(self, body=None):
        return self.scheduled.create(body)

    def scheduled_update(self, job_id, body=None):
        return self.scheduled.update(job_id, body)

    def scheduled_delete(self, job_id):
        return self.scheduled.delete(job_id)

    def scheduled_toggle(self, job_id):
        return self.scheduled.toggle(job_id)

    def scheduled_run_now(self, job_id):
        return self.scheduled.run_now(job_id)

    def scheduled_runs(self, job_id):
        return self.scheduled.runs(job_id)

    def scheduled_template_diff(self, job_id):
        return self.scheduled.template_diff(job_id)

    def scheduled_sync_template(self, job_id):
        return self.scheduled.sync_template(job_id)


def _to_number(value, kind, default=None):
    """request.args.get(name, type=kind) of werkzeug: the default when missing or invalid"""
    if value is None:
        return default
    try:
        return kind(value)
    except (TypeError, ValueError):
        return default


def _run_steps(node):
    """The jobs of a run (pipeline.json definition), in order"""
    if node.get("type") == "job":
        return [node]
    return [job for child in node.get("jobs", []) for job in _run_steps(child)]


def to_reply(result) -> Reply:
    """Handler result -> Reply"""
    status = 200
    if type(result) is tuple:
        result, status = result
    if isinstance(result, JSONFile):
        return Reply(status=status, file=result.path)
    return Reply(status=status, data=result)


class _JobRunnerScheduler(Scheduler):
    """What a Pipeline needs to submit its jobs"""

    def __init__(self, bujang: Bujang):
        self.bujang = bujang
        self.profiles = bujang.all_profiles()

    def profile(self, key):
        # "<cluster>/<node>/<name>", "<cluster>/<name>" or "<name>" (first match):
        # chunk names repeat between clusters and between the node types of a cluster
        parts = key.split("/")
        name = parts[-1]
        cluster = parts[0] if len(parts) > 1 else None
        node = parts[1] if len(parts) > 2 else None
        for profile in self.profiles:
            if (
                profile["name"] == name
                and (cluster is None or profile["cluster"] == cluster)
                and (node is None or profile.get("node") == node)
            ):
                return profile
        raise KeyError(f"Unknown profile: {key}")

    def script(self, name):
        return self.bujang.templates.read_template(name)

    def reserve(self, cluster, job_name):
        jr_job_id = S.generate_unique_job_name({"job_name": job_name})
        return jr_job_id, f"{self.bujang.clusters[cluster].remote_folder}/{jr_job_id}"

    def submit_slurm(self, data):
        return self.bujang.submit_slurm(data)

    def submit_ssh(self, data):
        return self.bujang.submit_ssh(data)

    def cancel(self, cluster, slurm_ids):
        ctx = self.bujang.clusters[cluster]
        self.bujang.remote_command(ctx.ssh, f"'scancel {' '.join(str(i) for i in slurm_ids)}'", timeout=30)

    def pipeline_log(self, cluster, run_id):
        return f"{self.bujang.clusters[cluster].remote_folder}/{PIPELINE_RUNS}/{run_id}/pipeline.log"

    def on_submitted(self, pipeline):
        """Start the pipeline log with what was submitted, before the ssh steps start"""
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        steps = pipeline.step_links()

        for cluster in {job.cluster for _, job in steps}:
            lines = [f"{now} pipeline {pipeline.job_id} ({pipeline.name}) submitted on {cluster}"]
            for _, job in steps:
                if job.cluster != cluster:
                    continue
                if job.executor == "ssh":
                    what = f"ssh on {job.host}"
                else:
                    what = f"slurm {job.slurm_jobid}" + (", held" if job.held else "")
                after = f", after {' '.join(job.after)}" if job.after else ""
                lines.append(f"{now} [{job.step}] {what} ({job.profile}){after} -> {job.job_id}")

            log_path = self.pipeline_log(cluster, pipeline.job_id)
            text = "\n".join(lines) + "\n"
            cmd = f"mkdir -p {os.path.dirname(log_path)} && printf %s {shlex.quote(text)} >> {log_path}"
            result = self.bujang.remote_command(self.bujang.clusters[cluster].ssh, shlex.quote(cmd), timeout=30)
            if not result["success"]:
                log.warning("Failed to write the pipeline log on %s: %s", cluster, result["stderr"])
