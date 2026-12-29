"""Bujang: the framework-agnostic service, one method per HTTP route.

Handlers return JSON data, ``(data, status)`` or a :class:`JSONFile`; they may raise
:class:`bujang.BujangError`. The adapters (``bujang.fastapi``, ``bujang.flask``) go through
:meth:`Bujang.handle`, which selects the cluster of the request, calls the handler and logs
the agent calls.
"""

from __future__ import annotations

import base64
import contextvars
import dataclasses
import fnmatch
import functools
import json
import logging
import mimetypes
import os
import re
import shlex
import shutil
import subprocess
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

from .. import names as N
from .. import sshcheck
from ..config import BujangConfig
from ..errors import BujangError
from ..instrumentation import reader as D
from ..instrumentation.reader import live as live_data
from ..organizer import JobInfo, safe_segment
from ..organizer.groups import GROUPS_FILE, IMPORTANT_FILE, read_groups
from ..organizer.projects import PROJECT_FILE, ProjectsOrganizer
from ..plugin import data_processors, overview_blocks, ui_extensions
from ..remote import refresh
from ..remote.commands import (
    NODES,
    PING,
    RSYNC_JOB,
    SACCT,
    SCONTROL,
    SINFO,
    SQUEUE,
    cluster_info,
    refresh_states,
)
from ..sshlogin import LoginManager
from . import janitor as J
from . import migration, notes as notes_md, overview
from . import periodic as P
from . import plotcache as PC
from . import slurm as S
from .agent import AGENT_FORBIDDEN_PREFIXES, AgentLog, read_tag, write_json
from .cache import SimpleCache
from .commands import LOCAL, CommandRunner
from .fakeslurm_api import FakeSlurmServer
from .janitor import Janitor
from .organize import JOBS, PIPELINE_KIND, Organize, load_organizers, migrate, write_run_meta
from .paths import safe_path
from .periodic import Periodic, PeriodicTask
from .pipeline import JobNode, Pipeline, Scheduler, resolve_label, script_arguments, script_label
from .projects import Projects, split_scope
from .routes import ROUTES, Reply, RequestInfo, Route
from .scheduled import CHECKER_JOB_ID, ScheduledJobs
from .secrets import (
    SECRET_NAME,
    Redactor,
    SecretStore,
    agent_scope,
    create_default_store,
    mask_value,
    resolve_secrets,
)
from .settings import SettingsService
from .slurm import ClusterContext
from .sources import DEFAULTS_DIR, ConfigSource, MergedConfig, collect_sources, resolve_clusters
from .state import FILENAME as STATE_FILE
from .state import StateDB
from .templates import Templates
from .update import UpdateService

log = logging.getLogger("bujang")

# <local_cache>/fakeslurm.db: the jobs of the fake slurm of the `local` clusters
FAKE_SLURM_FILE = "fakeslurm.db"

# A pipeline run is a job folder of the local cache (meta/kind.txt: pipeline), placed by the
# organizers like any job, with a relative link to each step:
#
#   jobs/<run id>/pipeline.json
#   jobs/<run id>/pipeline.log         copy of the remote one, refreshed with the run status
#   jobs/<run id>/0.install           -> ../<job id>
#   jobs/<run id>/1.runs/0.runA       -> ../../<job id>
#
# On the clusters it stays in .pipelines/<run id>/ (pipeline.json, pipeline.log, the same links):
# the leading dot keeps it out of the book keeping, which removes finished job folders while the
# steps of a run still write its log.
PIPELINE_RUNS = ".pipelines"
# rsync_jobrunner_folder: not run, the cluster had a full rsync less than min_refresh_interval ago
RSYNC_RECENT = 2
# GET /jobs/persited (the Jobs page): the most recent jobs of each cluster
PERSISTED_PER_CLUSTER = 100
# the timers of the background sync fire every sync_interval: a full rsync that comes a little early
# (the previous one started late) is not turned away
_TIMER_SLACK = 2.0

# <job folder>/input/: the files attached at submission ($BUJANG_INPUT_DIR in the job)
INPUT_DIR = "input"
# meta/label.txt: the label of a job (BUJANG_JOB_LABEL of its script, or the label given at submission)
LABEL_FILE = "label.txt"

# sacct state -> step state; held jobs are PENDING with reason JobHeldUser
_FINAL_STATES = {
    "COMPLETED",
    "FAILED",
    "DEPENDENCY_FAILED",
    # an ssh step whose runner died (check_cluster_status)
    "LOST",
    "CANCELLED",
    "TIMEOUT",
    "OUT_OF_MEMORY",
    "NODE_FAIL",
    "PREEMPTED",
    "BOOT_FAIL",
    "DEADLINE",
}

_SAFE_ID = re.compile(r"[A-Za-z0-9._-]+")
# a Slurm job id as job_id.txt has it (123, 123_4 for an array task)
_SLURM_ID = re.compile(r"\d+(_\d+)?")


@dataclass
class StaticFile:
    """A file sent as is with its media type (an artifact of a job)"""

    path: str
    media_type: str = "application/octet-stream"
    headers: dict | None = None


# the scripts of a delivered report run in an origin of their own: no access to the bujang API
ARTIFACT_CSP = (
    "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox allow-forms allow-modals allow-downloads"
)
# an artifact folder holds reports, not whole datasets: the listing stops there
MAX_ARTIFACTS = 2000


def _overall_state(states):
    """State of a run from the states of its steps"""
    if any(st in _FINAL_STATES and st != "COMPLETED" for st in states):
        # a failed step: the run is over once nothing is left running or waiting
        return "failed" if all(st in _FINAL_STATES for st in states) else "failing"
    if states and all(st == "COMPLETED" for st in states):
        return "completed"
    return "running"


def _run_clusters(node):
    """The clusters the steps of a pipeline definition run on, in order of appearance"""
    out = []

    def walk(n):
        if not isinstance(n, dict):
            return
        if n.get("type") == "job":
            # set once submitted, else the cluster of its "<cluster>/<profile>"
            cluster = n.get("cluster") or (n.get("profile") or "").split("/", 1)[0]
            if cluster and cluster not in out:
                out.append(cluster)
        for child in n.get("jobs") or []:
            walk(child)

    walk(node)
    return out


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
        # state.db: the job index, small state, agent activity (bujang.server.state)
        self.state = StateDB(os.path.join(self.local_cache, STATE_FILE))
        # the rows of the charts of the collections (<local_cache>/.cache/dashboard/, bujang.server.plotcache)
        self.plot_cache = PC.PlotCache(self.local_cache)
        # the jobs and data files of a collection with their fingerprint, for a few seconds: the panels of a
        # page ask together, one walk of the job folders answers them all
        self._collection_inputs_memo = SimpleCache(default_timeout=COLLECTION_INPUTS_TTL, max_entries=256)

        self.config_sources = MergedConfig.merge(sources + self._explicit_sources(), plugins)
        self.clusters: dict[str, ClusterContext] = S.clusters_from_dict(
            self.config_sources.clusters, None, config.workdir
        )
        self.default_cluster_name: str | None = config.default_cluster or next(iter(self.clusters), None)

        # jobs/<job id>/ is the only copy of a job; organizers keep views of it (clusters/, ...)
        self.organizers = load_organizers(
            config.organizers,
            base_dir=os.path.expanduser(config.user_config_dir) if config.user_config_dir else None,
            defaults={
                "experiments": {"argument": config.experiment_argument},
                "projects": {"argument": config.project_argument},
            },
            plugins=plugins,
        )
        local_folders = {c.local_folder for c in self.clusters.values()} | {"."}
        try:
            migrate(self.local_cache, local_folders, keep=[o.name for o in self.organizers], state=self.state)
        except Exception:
            log.exception("bujang: could not move the job folders into %s", os.path.join(self.local_cache, JOBS))
        os.makedirs(os.path.join(self.local_cache, JOBS), exist_ok=True)
        # the background tasks and their history, the sync queue, the cleanups (Janitor page)
        self.janitor = Janitor(self)
        self.organize = Organize(
            self.local_cache,
            self.organizers,
            lambda: sorted(self.local_roots()),
            self.state,
            archive_roots=lambda: self.janitor.archive_roots(),
            claim=self._project_claim,
        )
        # registered code repositories: projects/<name>/ mirrored into <repo>/<project_folder>/
        self.projects = Projects(
            self.local_cache,
            self._projects_source,
            config.project_folder,
            views=self._project_views,
            view_names=lambda: list(self.config.project_organizers),
        )
        # the background sync (start()) keeps the index fresh, without it the requests scan jobs/
        self._syncing = False

        self.secret_store: SecretStore = config.secret_store or create_default_store(
            config.secrets_root,
            env=config.secrets_env,
            collection=config.bitwarden_collection,
            session=config.bitwarden_session,
        )
        self.cache = config.cache if config.cache is not None else SimpleCache()
        self.runner: CommandRunner = config.runner or CommandRunner()
        # the fake slurm of the `local` clusters: its jobs in fakeslurm.db, its API served next to
        # the bujang API (create_app); the shims of the local shell forward to it
        self.fake_slurm = FakeSlurmServer(os.path.join(self.local_cache, FAKE_SLURM_FILE))
        self.fake_slurm_url: str | None = os.environ.get("BUJANG_FAKE_SLURM_URL") or None
        self._setup_local_clusters()
        self.templates = Templates(
            self.config_sources.script_roots,
            config.scripts_path,
            lambda: list(self.clusters),
            lambda: self.default_cluster_name or "default",
            lambda: self.config_sources.cluster_script_dirs(),
            show_examples=lambda: self.config.show_examples,
            builtin_root=DEFAULTS_DIR,
            project_names=self.projects.names,
            project_root=self.projects.scripts_root,
            project_dirs=self.projects.cluster_script_dirs,
        )
        self.agent = AgentLog(self.local_cache, self.state)
        # the local cache is in a git repository (POST /job/save), found on first use
        self._in_git: bool | None = None
        # schema of the data files of the artifact folders (GET /jobs/<jr>/data)
        self.data_schemas = D.SchemaCache()
        # the JSON lines files kept parsed in memory, read as they grow (the data_tail_reader setting)
        self._live_data: live_data.LiveData | None = None
        # the data processors of the plugins, tried before the JSONL one (Plugin.data_processors)
        self.data_processors = data_processors(self.config_sources.plugins)
        # the Overview block kinds of the plugins, accepted in the layouts (drawn by their UI extensions)
        overview.register_block_kinds(overview_blocks(self.config_sources.plugins))
        self.scheduled = ScheduledJobs(self)
        # the background tasks (sync, book keeping, ...): rows of state.db, run by start()
        self.periodic = Periodic(self)

        self._cluster: ContextVar[ClusterContext | None] = ContextVar(f"bujang_cluster_{id(self)}", default=None)
        self._session_factory = None
        self._engine = None

        # Runs being submitted: submitting a pipeline takes a while (uploads, ssh steps through the
        # login node), it happens in a thread and the UI polls the run status.
        #   run id -> {"status": submitting | submitted | failed, "error", "name", "started"}
        self._pipeline_submissions: dict = {}
        # run id -> ((folder, signature), {run_id, name}, step ids): what _step_runs read
        self._step_runs_cache: dict = {}
        self._pipeline_status_cache: dict = {}

        # Settings page: the write routes answer 403 unless writable (`bujang serve` turns it on).
        # server_info: what the app serving the routes knows (create_app fills it): standalone,
        # host, url, mcp {mounted, path, url, disabled}
        self.settings_writable: bool = bool(config.settings_writable)
        self.server_info: dict = {}
        self.settings = SettingsService(self)
        # GET / POST /update; `bujang serve` sets self.updates.restart_handler
        self.updates = UpdateService(self)
        # runs the ssh commands of /settings/ssh/test (sshcheck.Runner)
        self.ssh_check_runner = None
        # /ssh/login: open the shared ssh connection of a host from the UI (MFA prompts included)
        self.ssh_logins = LoginManager(on_connected=self.forget_connection)
        # cluster name -> the last BatchMode probe of cluster_connection {ok, reason, master, checked}
        self._connections: dict[str, dict] = {}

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
        self.data_processors = data_processors(plugins)
        self.clusters = S.clusters_from_dict(self.config_sources.clusters, None, self.config.workdir)
        self._setup_local_clusters()
        if self.default_cluster_name not in self.clusters:
            self.default_cluster_name = self.config.default_cluster or next(iter(self.clusters), None)
        if self.periodic.running:
            # a cluster added or removed (settings page): its sync and book keeping follow
            self._register_cluster_tasks(first=time.time())

    def start(self):
        """Start the background tasks (bujang.server.periodic): the sync and the book keeping of each
        cluster, the index, the history pruning, the scheduled-job checker"""
        if self.config.create_tables:
            self.create_tables()

        now = time.time()
        self._register_cluster_tasks(first=now)
        if self.config.book_keeping_interval:
            self.periodic.register(
                PeriodicTask("reindex", "reindex", self._periodic_index, self.config.book_keeping_interval, ttl=3600),
                first=now if self.config.book_keeping_on_start else None,
            )
        self.periodic.register(PeriodicTask(J.PRUNE_JOB_ID, "janitor_prune", self._periodic_prune, 86400), first=now)
        # the job folders of the submissions that failed (no Slurm id a day later): removed on their own
        self.periodic.register(
            PeriodicTask(J.FAILED_JOB_ID, "remove failed submissions", self._periodic_remove_failed, J.FAILED_INTERVAL)
        )
        if self.config.scheduled_jobs and self.has_database:
            log.info("Scheduled jobs checker starting.")
            self.periodic.register(PeriodicTask(CHECKER_JOB_ID, "scheduled_check", self._periodic_scheduled, None))
            self.scheduled.reschedule_checker()
            # jobs due while the server was down
            self.periodic.request([CHECKER_JOB_ID])
        if self.config.dashboard_cache:
            self.periodic.register(
                PeriodicTask(PLOT_CACHE_JOB_ID, "dashboard cache", self._periodic_plot_cache,
                             float(self.config.dashboard_cache_interval or 3600), ttl=1800)
            )  # fmt: skip
        # rows of tasks this version no longer has (renamed, turned off)
        self.periodic.retain("", list(self.periodic.tasks))
        self.periodic.start()
        return self

    def _register_cluster_tasks(self, first: float | None = None):
        """sync:<cluster> and book_keeping:<cluster> for every cluster (start, a reload)"""
        names = list(self.clusters)
        if self.config.sync_interval:
            for name in names:
                self.periodic.register(
                    PeriodicTask(f"sync:{name}", "full sync", self._periodic_sync(name), self.config.sync_interval,
                                 cluster=name, ttl=600),
                    first=first,
                )  # fmt: skip
            self._syncing = True
        self.periodic.retain("sync:", [f"sync:{n}" for n in names] if self.config.sync_interval else [])
        if self.config.book_keeping_interval:
            for name in names:
                self.periodic.register(
                    PeriodicTask(f"book_keeping:{name}", "book_keeping", self._periodic_book_keeping(name),
                                 self.config.book_keeping_interval, cluster=name, ttl=3600),
                    first=first if self.config.book_keeping_on_start else None,
                )  # fmt: skip
        self.periodic.retain(
            "book_keeping:", [f"book_keeping:{n}" for n in names] if self.config.book_keeping_interval else []
        )
        if self.config.status_interval:
            for name in names:
                self.periodic.register(
                    PeriodicTask(f"status:{name}", "job status", self._periodic_status(name),
                                 self.config.status_interval, cluster=name, ttl=600),
                    first=first,
                )  # fmt: skip
        self.periodic.retain("status:", [f"status:{n}" for n in names] if self.config.status_interval else [])

    def _periodic_sync(self, name):
        def run(task, forced):
            cluster = self.clusters.get(name)
            if cluster is None:
                task.discard = True
                return None
            return self.sync_cluster(cluster, task, force=forced)

        return run

    def _periodic_book_keeping(self, name):
        def run(task, forced):
            cluster = self.clusters.get(name)
            if cluster is None:
                task.discard = True
                return None
            return self.book_keeping_cluster(cluster, task)

        return run

    def _periodic_status(self, name):
        def run(task, forced):
            cluster = self.clusters.get(name)
            if cluster is None:
                task.discard = True
                return None
            return self.check_cluster_status(cluster, task)

        return run

    def _periodic_index(self, task, forced):
        self.reindex()

    def _periodic_prune(self, task, forced):
        removed = self.state.prune_task_runs(time.time() - self.janitor.history_days * 86400)
        task.detail["removed"] = removed
        return removed

    def _periodic_remove_failed(self, task, forced):
        out = self.janitor.remove_failed_submissions(task=task)
        if not out["removed"] and not out["skipped"]:
            task.discard = True
        return {"removed": len(out["removed"]), "skipped": len(out["skipped"])}

    def _periodic_scheduled(self, task, forced):
        self.scheduled._check_scheduled_jobs()

    def stop(self):
        # the jobs of the fake slurm go on: the next server watches them
        self.fake_slurm.stop()
        # the runs going on finish in their thread, nothing new starts
        self.periodic.stop()
        self.plot_cache.stop()
        # the ssh logins waiting for an MFA answer give up (the open connections stay)
        self.ssh_logins.shutdown()
        # closed connections: SQLite folds state.db-wal back into state.db and removes it
        self.state.close_all()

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
            from .migration import migrate

            with self.engine.begin() as conn:
                Base.metadata.create_all(conn)
                migrate(conn, "scheduled")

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

    def _setup_local_clusters(self):
        """`ssh: local` clusters run on the fake slurm: its jobs in fakeslurm.db, and by default
        their "remote" job folders in <local_cache>/.cluster (rsynced to jobs/ like any cluster)"""
        local = [c for c in self.clusters.values() if c.is_local]
        if not local:
            return
        for cluster in local:
            if not (self.config_sources.clusters.get(cluster.name) or {}).get("remote_folder"):
                cluster.remote_folder = os.path.join(self.local_cache, ".cluster")
        if not self._fake_slurm_ready:
            self._fake_slurm_ready = True
            # the fake slurm kept its jobs in state.db before: moved, their ids go on
            try:
                migration.move_fake_slurm_jobs(self.state.path, self.fake_slurm.slurm)
            except Exception:
                log.exception("bujang: could not move the fake slurm jobs of state.db to fakeslurm.db")
        if hasattr(self.runner, "configure_local"):
            self.runner.configure_local(self.fake_slurm_url)

    _fake_slurm_ready = False

    def serve_fake_slurm(self, url: str):
        """The fake slurm API is served at `url` (create_app mounts it): where the shims send the
        commands of the local clusters"""
        self.fake_slurm_url = url.rstrip("/")
        self._setup_local_clusters()

    #
    # The index of jobs/ (state.db `jobs`): what the listings read instead of the folders
    #
    @staticmethod
    def _signature(folder):
        """What changes when a job folder changes in a way the index shows"""
        parts = []
        for name in (
            "",
            "meta",
            "meta/info.json",
            "meta/acc.json",
            "meta/job_id.txt",
            "meta/job_info.json",
            "meta/state",
            "meta/agent.json",
            f"meta/{LABEL_FILE}",
            f"meta/{GROUPS_FILE}",
            f"meta/{IMPORTANT_FILE}",
        ):
            try:
                parts.append(str(os.stat(os.path.join(folder, name)).st_mtime_ns))
            except OSError:
                parts.append("-")
        return ":".join(parts)

    def _job_record(self, jr_job_id, folder):
        """The index row of a job folder, read from its files"""
        meta = os.path.join(folder, "meta")

        def text(name):
            try:
                with open(os.path.join(meta, name), encoding="utf-8", errors="replace") as fp:
                    return fp.read().strip() or None
            except OSError:
                return None

        def data(name):
            try:
                with open(os.path.join(meta, name), encoding="utf-8", errors="replace") as fp:
                    return json.load(fp)
            except (OSError, ValueError):
                return None

        stat = os.stat(folder)
        kind = PIPELINE_KIND if _is_run_folder(folder) else "job"
        # ssh steps have no info.json: their state is in meta/state
        info = S.ssh_step_info(folder) if kind == "job" else None
        if info is None:
            info = data("info.json") or {}
        acc = data("acc.json")
        if acc is not None and not self.belongs_to_job(jr_job_id, acc):
            # accounting of another job (copied by a rerun)
            acc = None
        # the legacy .sys folders of the old layout: the state is in state.db now
        legacy = os.path.join(folder, ".sys")
        if os.path.isdir(legacy):
            shutil.rmtree(legacy, ignore_errors=True)
        return {
            "jr_job_id": jr_job_id,
            "folder": folder,
            "kind": kind,
            "cluster": text("cluster.txt") or (None if kind != "job" else self.default_cluster_name),
            "slurm_id": S.meta_slurm_id(meta, jr_job_id),
            "experiment": text("experiment.txt"),
            "label": text(LABEL_FILE),
            "settled": kind != "job" or self._is_job_settled(folder, jr_job_id),
            "created": stat.st_ctime,
            "modified": stat.st_mtime,
            "signature": self._signature(folder),
            "info": info,
            "acc": acc,
            "agent": read_tag(folder),
            "important": os.path.exists(os.path.join(meta, IMPORTANT_FILE)),
            "groups": read_groups(JobInfo(jr_job_id, folder)) or None,
        }

    def _job_folders(self) -> dict[str, str]:
        """jr_job_id -> folder, of every job folder of jobs/"""
        out = {}
        for root in sorted(self.local_roots()):
            try:
                names = os.listdir(root)
            except OSError:
                continue
            for name in names:
                path = os.path.join(root, name)
                if name[0] != "." and name not in out and os.path.isdir(path) and not os.path.islink(path):
                    out[name] = path
        # the jobs archived into an organizer folder (Janitor page)
        for name, path in self.janitor.archived_folders().items():
            out.setdefault(name, path)
        return out

    def index_jobs(self, ids=None, deep=False) -> set[str]:
        """Bring the index up to date; returns the jobs that changed.

        ids: these jobs only (after an rsync or a write). None: compare jobs/ with the index, new and
        removed folders (`deep`: also the folders that changed, by the mtimes of their files).
        """
        if ids is not None:
            ids = {i for i in ids if i and _SAFE_ID.fullmatch(i)}
            if not ids:
                return set()
            folders = {}
            for jr in ids:
                try:
                    folder = self.job_dir(jr)
                except Exception:
                    continue
                if os.path.isdir(folder):
                    folders[jr] = folder
            removed = ids - set(folders)
            changed = folders
        else:
            folders = self._job_folders()
            known = self.state.signatures()
            removed = set(known) - set(folders)
            if deep:
                changed = {jr: f for jr, f in folders.items() if known.get(jr) != self._signature(f)}
            else:
                changed = {jr: f for jr, f in folders.items() if jr not in known}

        rows = []
        for jr, folder in changed.items():
            try:
                rows.append(self._job_record(jr, folder))
            except OSError:
                removed.add(jr)
        self.state.upsert_jobs(rows)
        self.state.remove_jobs(removed)
        if ids is None:
            self.state.set("index:scanned", time.time())

        new = {r["jr_job_id"] for r in rows}
        if new:
            self._organize_changed(new)
        return new | removed

    def index_job(self, jr_job_id):
        """A job folder changed (a write, an rsync): its index row follows"""
        try:
            self.index_jobs([jr_job_id])
        except Exception:
            log.exception("bujang: indexing %s failed", jr_job_id)

    def ensure_index(self):
        """Without the background sync, the requests notice the new and removed job folders"""
        if self.state.get("index:scanned") is None:
            # first use (or a rebuilt index): every folder
            self.index_jobs(deep=True)
        elif not self._syncing:
            self.index_jobs()

    def _organize_changed(self, ids):
        try:
            if len(ids) > 20:
                self.organize.sync()
            else:
                for jr in ids:
                    self.organize.add(jr)
        except Exception:
            log.exception("bujang: organizing the changed jobs failed")
        self._mirror_projects()

    def _projects_source(self) -> str | None:
        """<local_cache>/projects: the folder of the projects organizer, None when it is not loaded"""
        for organizer in self.organizers:
            if isinstance(organizer, ProjectsOrganizer):
                return self.organize.folder(organizer)
        return None

    def _projects_organizer(self) -> ProjectsOrganizer | None:
        return next((o for o in self.organizers if isinstance(o, ProjectsOrganizer)), None)

    def project_of(self, job: JobInfo) -> dict | None:
        """The registered project a job belongs to (its repository there), None when none"""
        organizer = self._projects_organizer()
        if organizer is None:
            return None
        registered = self.projects.load()
        for path in organizer.paths(job):
            project = registered.get(path.split("/")[0])
            if project is not None and os.path.isdir(project["path"]):
                return project
        return None

    def _project_claim(self, organizer, job) -> bool:
        """The project comes first: the experiments / groups (`project_organizers`) of a project's jobs
        are made in the project folder, not in the local cache"""
        if organizer.name not in self.config.project_organizers or isinstance(organizer, ProjectsOrganizer):
            return False
        return self.project_of(job) is not None

    def _project_views(self, name: str) -> list[tuple[str, str, str, str]]:
        """(organizer, path, job id, job folder) of the `project_organizers` links of the jobs of a project"""
        ids = next((g["jobs"] for g in self.state.groups("projects") if g["value"] == name), [])
        if not ids:
            return []
        folders = {r["jr_job_id"]: r["folder"] for r in self.state.jobs(kind=None, ids=ids)}
        loaded = {o.name for o in self.organizers}
        out = []
        for organizer in self.config.project_organizers:
            if organizer not in loaded:
                continue
            for _, jr, path in self.state.links(organizer, ids):
                out.append((organizer, path, jr, folders.get(jr)))
        return out

    def _mirror_projects(self, names=None):
        """The project folders of the repositories in line with projects/ (best effort)"""
        try:
            return self.projects.mirror(names)
        except Exception:
            log.exception("bujang: linking the jobs into the project repositories failed")
            return {}

    #
    # Background sync: rsync the clusters with active jobs, index what changed
    #
    def sync_cluster(self, cluster, task, force=False):
        """One round of the sync of `cluster` (periodic task sync:<cluster>): rsync its remote folder
        into jobs/ and index what changed. True synced, False failed, "recent" a full rsync ran less
        than min_refresh_interval ago, "not connected"; a cluster without jobs that are not over is left
        alone (nothing recorded)"""
        if cluster.name not in {c.name for c in self.clusters_in_use(fallback=False)}:
            task.discard = True
            return None
        # no connection, no sync (a Refresh asks again)
        connection = self.cluster_connection(cluster, force=bool(force))
        if not connection["ok"]:
            task.fail(connection["reason"], status=J.SKIPPED)
            return "not connected"
        self.ensure_index()
        # at most one full rsync per cluster per min_refresh_interval, forced or not
        with self.use_cluster(cluster):
            rc = self.rsync_jobrunner_folder(wait=60)
        if rc == 0:
            self.state.set(f"sync:{cluster.name}", time.time())
        changed = self.index_jobs()
        self.state.set("sync:last", time.time())
        result = "recent" if rc == RSYNC_RECENT else rc == 0
        task.detail.update(synced=result, changed=len(changed))
        if result is False:
            task.fail("rsync failed")
        return result

    def sync_jobs(self, force=True):
        """Sync every cluster with jobs that are not over, one after the other, in this thread (the
        CLI, the tests; the server runs sync_cluster per cluster, see start())"""
        with self.state.lease("sync", ttl=600) as got:
            if not got:
                return {"skipped": "another sync is running"}
            synced, changed = {}, 0
            for cluster in self.clusters_in_use(fallback=False):
                with self.janitor.track("full sync", kind="periodic", cluster=cluster.name, forced=bool(force)) as task:
                    synced[cluster.name] = self.sync_cluster(cluster, task, force=force)
                    changed += task.detail.get("changed", 0)
            return {"synced": synced, "changed": changed}

    def sync_status(self):
        """When the index was last synced with the clusters (GET /sync)"""
        self.ensure_index()
        last = self.state.get("sync:last")
        now = time.time()
        rows = [r for r in self.state.periodic_rows() if r["id"].startswith("sync:")]
        return {
            "last": last,
            "scanned": self.state.get("index:scanned"),
            "clusters": {name: self.state.get(f"sync:{name}") for name in self.clusters},
            "interval": self.config.sync_interval if self._syncing else None,
            "jobs": self.state.count_jobs(),
            # the soonest next round of the background sync, and the clusters being synced now
            "next": min(
                (r["requested"] or r["next_run"] for r in rows if r["requested"] or r["next_run"]), default=None
            ),
            "running": [r["cluster"] for r in rows if r["running_until"] and r["running_until"] > now],
        }

    def sync_now(self, request: RequestInfo | None = None):
        """POST /sync: rsync the clusters with active jobs now (the Refresh button). The server asks
        its periodic tasks (sync:<cluster>) for a run and waits for them"""
        if not (self._syncing and self.periodic.running):
            return {**self.sync_jobs(force=True), **self.sync_status()}
        ids = [f"sync:{c.name}" for c in self.clusters_in_use(fallback=False)]
        rows = self.periodic.run_now(ids, force=True, wait=110)
        synced = {r["cluster"]: r["result"] for r in rows.values() if r["result"] is not None}
        return {"synced": synced, **self.sync_status()}

    @property
    def jobs_folder(self):
        """<local_cache>/jobs: the job folders (and pipeline runs) of every cluster"""
        return os.path.join(self.local_cache, JOBS)

    def _cluster_jobs_folder(self, cluster):
        if cluster is None:
            return self.jobs_folder
        return os.path.normpath(os.path.join(self.jobs_folder, cluster.local_folder))

    def local_folder(self):
        """Folder of the job folders of the current cluster (the rsync target)"""
        return self._cluster_jobs_folder(self._cluster.get() or self.default_cluster)

    def local_roots(self):
        return {self._cluster_jobs_folder(c) for c in self.clusters.values()} | {self.jobs_folder}

    def safe_job_path(self, *frags):
        """Path inside the local folder of the current cluster (or inside the folder the job
        `frags[0]` was archived to, when it is not in jobs/ any more)"""
        if frags and not os.path.exists(os.path.join(self.local_folder(), str(frags[0]))):
            archived = self._archived_dir(frags[0])
            if archived is not None:
                return safe_path(archived, *frags[1:])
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
        archived = self._archived_dir(jr_job_id)
        if archived is not None:
            try:
                with open(os.path.join(archived, "meta", "cluster.txt")) as fp:
                    return self.clusters.get(fp.read().strip())
            except OSError:
                pass
        return None

    def _archived_dir(self, jr_job_id):
        if not jr_job_id or not _SAFE_ID.fullmatch(str(jr_job_id)):
            return None
        return self.janitor.archived_folder(jr_job_id)

    def job_dir(self, jr_job_id):
        """Local folder of a job: jobs/<local_folder of its cluster>/<id>, or where it was archived"""
        cluster = self.job_cluster(jr_job_id) or self._cluster.get() or self.default_cluster
        path = safe_path(self._cluster_jobs_folder(cluster), jr_job_id)
        if not os.path.isdir(path):
            archived = self._archived_dir(jr_job_id)
            if archived is not None:
                return archived
        return path

    def job_slurm_id(self, jr_job_id):
        """The Slurm id of a job, from its meta folder (S.meta_slurm_id)"""
        return S.meta_slurm_id(os.path.join(self.job_dir(jr_job_id), "meta"), jr_job_id)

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

        if S.meta_slurm_id(meta, jr_job_id):
            # submitted, accounting not fetched yet
            return False

        try:
            return time.time() - os.path.getmtime(job_dir) > S.SUBMISSION_GRACE
        except OSError:
            return True

    def clusters_in_use(self, active_only=True, fallback=True) -> list[ClusterContext]:
        """Clusters that have jobs, so we do not ssh into clusters that were never used.

        active_only: only the clusters with a job that is not over. The job folders are kept
        locally forever, without it a cluster used once is polled forever.
        fallback: no such cluster, the default one (the jobs page lists its squeue); the syncs pass
        False: no jobs, no sync.

        Jobs saved before multi cluster support have no cluster file and belong to the default cluster.
        """
        self.ensure_index()
        default = self.default_cluster_name
        names = {name or default for name in self.state.clusters(active_only)}
        if not names and default is not None and fallback:
            names.add(default)
        return [self.clusters[n] for n in sorted(n for n in names if n is not None) if n in self.clusters]

    #
    # Connections: no connection, no sync
    #
    def _master_state(self, host: str) -> str:
        """``ssh -O check <host>``: open | none (no ControlPath for the host) | no. Local, fast"""
        result = self.local_command("ssh", "-O", "check", host, timeout=5)
        if result.get("returncode") == 0:
            return "open"
        if "no controlpath" in (result.get("stderr") or "").lower():
            return "none"
        return "no"

    def cluster_connection(self, cluster: ClusterContext, force: bool = False) -> dict:
        """Can bujang reach `cluster` without a prompt? {ok, reason, master, checked}

        An open ControlMaster connection: yes, nothing goes over the network. Else a probe that
        never prompts, ``ssh -o BatchMode=yes <host> true``: with ``ControlMaster auto`` it also
        opens the shared connection of a host that needs no MFA. The answer of a probe is kept
        `connection_recheck` seconds (a host without ControlPath: either answer, else only a
        failure); `force` (Refresh) and a Connect login ask again at once.
        """
        if cluster.is_local:
            return {"ok": True, "reason": "local", "master": None, "checked": time.time()}
        host = cluster.ssh
        master = self._master_state(host)
        if master == "open":
            return {"ok": True, "reason": "connected", "master": master, "checked": time.time()}

        cached = self._connections.get(cluster.name)
        recheck = float(self.config.connection_recheck or 0)
        if cached is not None and not force:
            # refused authentication (MFA, keys): only the user can fix it, nothing is tried again
            # until the master is open (Connect, or `ssh <host>` in a terminal) or a Refresh
            if cached.get("kind") == "auth":
                return {**cached, "master": master}
            if time.time() - cached["checked"] < recheck and (not cached["ok"] or master == "none"):
                return {**cached, "master": master}

        with self.janitor.track("ssh connection check", kind="ssh", cluster=cluster.name) as task:
            result = self.local_command(
                "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, "true", timeout=25
            )  # fmt: skip
            ok = result.get("returncode") == 0
            kind = None
            if ok:
                reason = "reachable"
            else:
                kind, last = sshcheck.classify(result.get("stderr") or "")
                if result.get("timed_out"):
                    kind, last = "timeout", "no answer"
                reason = NEEDS_LOGIN if kind == "auth" else f"unreachable: {last}"
                task.fail(reason, status=J.SKIPPED)
        answer = {"ok": ok, "reason": reason, "kind": kind, "master": master, "checked": time.time()}
        self._connections[cluster.name] = answer
        return answer

    def _cluster_named_by_host(self, host) -> str | None:
        """The cluster whose ssh alias is `host` (exactly), None for any other host"""
        for ctx in self.clusters.values():
            if ctx.ssh == host and not ctx.is_local:
                return ctx.name
        return None

    def _needs_login(self, host) -> str | None:
        """Why nothing may go to `host` now (its cluster refused authentication and the user has not
        logged in again), else None. Local (`ssh -O check`), only for a cluster marked so"""
        name = self._cluster_named_by_host(host)
        cached = self._connections.get(name) if name else None
        if not cached or cached.get("kind") != "auth":
            return None
        if self._master_state(host) == "open":
            # the user logged in from a terminal: the shared connection is back
            self._connections.pop(name, None)
            return None
        return cached["reason"]

    def _note_auth_failure(self, host, result: dict):
        """A command refused authentication: its cluster waits for a login (see _needs_login)"""
        if result.get("success") or result.get("timed_out"):
            return
        name = self._cluster_named_by_host(host)
        if name is None or sshcheck.classify(result.get("stderr") or "")[0] != "auth":
            return
        log.warning("bujang: %s refused authentication, nothing goes to it until a login (Connect)", host)
        self._connections[name] = {
            "ok": False, "reason": NEEDS_LOGIN, "kind": "auth", "master": "no", "checked": time.time(),
        }  # fmt: skip

    def forget_connection(self, host: str | None = None):
        """Ask again at the next sync (a Connect login to `host` succeeded; None: every cluster)"""
        for name, ctx in self.clusters.items():
            if host is None or ctx.ssh == host:
                self._connections.pop(name, None)

    def known_connection(self, cluster: str) -> dict | None:
        """The last probe of `cluster` (no new one)"""
        return self._connections.get(cluster)

    def find_cluster_of_slurm_job(self, job_id):
        """Cluster of a slurm job id (the jobs list only gives the slurm id), None if unknown or ambiguous"""
        self.ensure_index()
        found = {name for name in self.state.find_slurm_job(str(job_id)) if name}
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
    def _cluster_of_host(self, host):
        current = self._cluster.get() or self.default_cluster
        if current is not None and current.ssh == host:
            return current.name
        for ctx in self.clusters.values():
            if ctx.ssh == host:
                return ctx.name
        return current.name if current is not None else None

    def remote_command(self, host, command, timeout=5, name=None):
        """Execute a command on a cluster via SSH (timed: Janitor page)"""
        if name is None:
            words = str(command).strip().strip("'\"").split()
            name = f"ssh {os.path.basename(words[0])}" if words else "ssh"
        with self.janitor.track(
            name, kind="ssh", cluster=self._cluster_of_host(host), command=str(command)[:200]
        ) as task:
            blocked = self._needs_login(host)
            if blocked:
                task.fail(blocked, status=J.SKIPPED)
                return _not_connected(blocked)
            result = self.runner.remote(host, command, timeout=timeout)
            self._note_auth_failure(host, result)
            _task_result(task, result)
            # what went over the connection, roughly: the command, its output
            out = len((result.get("stdout") or "").encode()) + len((result.get("stderr") or "").encode())
            task.add_bytes(out, len(str(command).encode()))
            return result

    def local_command(self, *args, timeout=10, name=None, wait=None, detail=None):
        """A local command. rsync / scp to or from a cluster are timed (Janitor page), and the
        rsyncs of a cluster wait for their turn (one at a time, `wait` seconds at most, then they
        give up: returncode -1, `busy`)"""
        program = os.path.basename(args[0]) if args else ""
        if program not in ("rsync", "scp"):
            return self.runner.local(*args, timeout=timeout)
        remote = [a for a in args[1:] if isinstance(a, str) and _REMOTE_ARG.match(a)]
        if not remote:
            return self.runner.local(*args, timeout=timeout)
        host = remote[0].split(":", 1)[0]
        cluster = self._cluster_of_host(host)
        # the destination is remote: push; else pull
        direction = "push" if _REMOTE_ARG.match(str(args[-1])) else "pull"
        name = name or f"{program} {direction}"
        if program == "rsync" and "--stats" not in args:
            # the bytes moved, in the output (the itemized lines stay as they were)
            args = (args[0], "--stats", *args[1:])
        with self.janitor.track(name, kind=program, cluster=cluster, direction=direction,
                                command=" ".join(map(str, args))[:300], **(detail or {})) as task:  # fmt: skip
            blocked = self._needs_login(host)
            if blocked:
                task.fail(blocked, status=J.SKIPPED)
                return _not_connected(blocked)
            if program == "rsync":
                with self.janitor.cluster_slot(cluster, name, wait=600 if wait is None else wait) as (got, waited):
                    task.waited = waited
                    if not got:
                        task.fail(f"cluster busy for {waited:.0f} s", status=J.SKIPPED)
                        busy = "busy: another rsync of the cluster is running"
                        return {"success": False, "stdout": "", "stderr": busy,
                                "returncode": -1, "timed_out": False, "busy": True}  # fmt: skip
                    result = self.runner.local(*args, timeout=timeout)
            else:
                result = self.runner.local(*args, timeout=timeout)
            self._note_auth_failure(host, result)
            _task_result(task, result)
            if program == "rsync":
                stats = _rsync_stats(result.get("stdout", ""))
                task.add_bytes(stats.pop("bytes_received", None), stats.pop("bytes_sent", None))
                task.detail.update(stats)
            elif direction == "push" and result.get("success"):
                task.add_bytes(
                    0, sum(os.path.getsize(a) for a in args[1:-1] if isinstance(a, str) and os.path.isfile(a))
                )
            return result

    def _upload_text(self, host, text, remote_path):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".sh", delete=False) as f:
            f.write(text)
            f.flush()
            local_path = f.name
        try:
            return self.local_command("scp", local_path, f"{host}:{remote_path}", timeout=60, name="scp upload")
        finally:
            os.unlink(local_path)

    @property
    def scripts_dir(self) -> list[str]:
        """Folders searched first for a script template (prologue, hooks, ...): BujangConfig.scripts_dir,
        then the hooks/ folders of the config sources (bujang.server.slurm.template_dirs)"""
        own = [self.config.scripts_dir] if self.config.scripts_dir else []
        return [*own, *self.config_sources.hook_dirs()]

    def _default_script(self, name):
        return S.default_script(name, self.scripts_dir)

    def _render_script(self, name, **values):
        return S.render_script(name, self.scripts_dir, **values)

    #
    # Local cache of the remote job folders
    #
    @contextmanager
    def system_file(self, jr_job_id, filename, defaults):
        """Small state kept in state.db (`kv`), per job or for the whole cache: read, changed, written"""
        with self.state.edit(f"sys:{jr_job_id or ''}:{filename}", defaults) as value:
            yield value

    @contextmanager
    def cache_invalidator(self, jr_job_id, filename, limit=30):
        """True at most once every `limit` seconds (across threads and processes)"""
        yield self.state.claim(f"limit:{jr_job_id or ''}:{filename}", limit)

    @contextmanager
    def job_rsync_limiter(self, jr_job_id, limit=30):
        with self.cache_invalidator(jr_job_id, "limiter.json", limit=limit) as r:
            yield r

    def _is_in_place_local(self) -> bool:
        """True when the current cluster is local and writes directly into the local jobs/ folder."""
        if not self.current_cluster().is_local:
            return False
        try:
            return os.path.abspath(self.remote_folder()) == os.path.abspath(self.local_folder())
        except OSError:
            return False

    def clean_remote(self):
        """Remove job directories older than 7 days from the remote folder."""
        if self._is_in_place_local():
            return
        try:
            folder = self.remote_folder()
            cmd = f"'find {folder} -mindepth 1 -maxdepth 1 -type d -mtime +7 -exec rm -rf {{}} +'"
            self.remote_command(self.ssh_host(), cmd, timeout=60)
        except Exception:
            traceback.print_exc()

    def remove_job_from_remote(self, jr_job_id):
        assert jr_job_id != ""
        if self._is_in_place_local():
            return

        cmd = f"'rm -rf {self.remote_folder()}/{jr_job_id}'"
        self.remote_command(self.ssh_host(), cmd, timeout=30)

    def _rsync_job_before_removal(self, jr_job_id, timeout=300):
        """Copy a finished job's folder one last time; True only if rsync fully succeeded.

        The full rsync of the bookkeeping has a short timeout and ignores rsync errors, and a job can
        finish after it ran: without this the end of the logs is lost when the folder is deleted.
        """
        rsync_cmd = ["rsync", "-az", f"{self.ssh_host()}:{self.remote_folder()}/{jr_job_id}", f"{self.local_folder()}"]
        result = self.local_command(
            *rsync_cmd, timeout=timeout, name="rsync before removal", detail={"jr_job_id": jr_job_id}
        )
        self.index_job(jr_job_id)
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

    def _full_rsync_claim(self, cluster: str) -> bool:
        """True (and the time taken) when nobody started a full rsync of `cluster` in the last
        min_refresh_interval seconds: across threads and processes, `force` or not"""
        gap = float(self.config.min_refresh_interval or 0)
        if gap <= 0:
            return True
        return self.state.claim(f"limit:full:{cluster}", max(0.0, gap - _TIMER_SLACK))

    def _sync_disabled(self) -> bool:
        """Disable rsync when `rsync` is not installed on this host or remote == local folder."""
        if shutil.which("rsync") is None:
            if not getattr(self, "_rsync_missing_logged", False):
                self._rsync_missing_logged = True
                log.info("bujang: `rsync` not found on PATH; remote sync disabled on this host")
            return True
        if self.current_cluster().is_local:
            try:
                if os.path.abspath(self.remote_folder()) == os.path.abspath(self.local_folder()):
                    return True
            except OSError:
                pass
        return False

    def rsync_jobrunner_folder(self, timeout=5, force=False, wait=600):
        """rsync the remote folder of the current cluster into jobs/: 0 done, RSYNC_RECENT not run
        (one ran less than min_refresh_interval ago, whoever asked; `force` does not change that),
        1 failed"""
        if self._sync_disabled():
            return 0
        if not self._full_rsync_claim(self.current_cluster().name):
            log.debug("RSYNC [full] %s: synced less than %s s ago", self.current_cluster().name,
                      self.config.min_refresh_interval)  # fmt: skip
            return RSYNC_RECENT

        rsync_cmd = [
            "rsync",
            "-az",
            # one line per changed file: the job folders to index again
            "--itemize-changes",
            f"--exclude=/{PIPELINE_RUNS}/",
            f"{self.ssh_host()}:{self.remote_folder()}/",
            f"{self.local_folder()}",
        ]
        os.makedirs(self.local_folder(), exist_ok=True)

        try:
            start = time.perf_counter()
            result = self.local_command(*rsync_cmd, timeout=timeout, name="rsync full", wait=wait)
            elapsed = time.perf_counter() - start
            # what came before a timeout is there too
            self.index_jobs(_rsync_changed(result.get("stdout", "")))

            if result.get("busy"):
                return 1
            if result.get("timed_out"):
                log.info("%s timed out after %s s", " ".join(rsync_cmd), timeout)
                return 1
            # 23 / 24: some files could not be copied or vanished (jobs write while we copy): the rest is
            # there. Anything else (255: ssh failed) copied nothing
            if result.get("returncode") not in (0, 23, 24):
                log.info("%s failed (%s): %s", " ".join(rsync_cmd), result.get("returncode"),
                         (result.get("stderr") or "").strip()[-300:])  # fmt: skip
                return 1

            self._book_keeping_after(elapsed)

            log.debug("%s %s s", " ".join(rsync_cmd), elapsed)
            return 0
        except Exception:
            traceback.print_exc()
            return 1

    def _book_keeping_after(self, elapsed: float):
        """A slow full rsync: the remote folder holds too much, ask for a book keeping of the cluster
        (at most once per book_keeping_min_interval; not from the book keeping itself)"""
        slow = float(self.config.book_keeping_slow_rsync or 0)
        if not slow or elapsed <= slow or (P.current.get() or "").startswith("book_keeping:"):
            return
        name = self.current_cluster().name
        asked = self.periodic.request(
            [f"book_keeping:{name}"], min_gap=float(self.config.book_keeping_min_interval or 0)
        )
        if asked:
            log.info("RSYNC [full] %s took %.1f s: book keeping asked", name, elapsed)

    def _rsync_job(self, jr_job_id) -> bool:
        """The job folder copied back through bujang.remote (throttled, counted): False when it could
        not be (no connection, rsync failed): the local copy is what there is"""
        if self._sync_disabled():
            return True
        result = refresh(RSYNC_JOB, self, [jr_job_id])
        return not (result.errors or result.skipped)

    def rsync_jobrunner_job(self, jr_job_id, timeout=5, force=False):
        """rsync one job folder: 0 done (or not needed), 1 failed. force: also right after a full sync
        of its cluster or another rsync of the job (the Refresh button)"""
        if not self.validate_jr_job_id(jr_job_id):
            return 1

        gap = float(self.config.min_refresh_interval or 0)
        cluster = self.current_cluster().name
        if not force and gap > 0 and self.janitor.synced_within(cluster, gap):
            # the full rsync of its cluster just copied it
            return 0

        with self.job_rsync_limiter(jr_job_id, limit=gap or 30) as can_run:
            if not can_run and not force:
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
                # asked by a page: it does not wait long behind the book keeping, the local copy does
                result = self.local_command(
                    *rsync_cmd, timeout=timeout, name="rsync job", wait=10, detail={"jr_job_id": jr_job_id}
                )
                self.index_job(jr_job_id)
                if result.get("busy"):
                    return 1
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
        """Run the book keeping of every cluster that has jobs, then index jobs/ and organize it (the
        CLI, the tests; the server runs book_keeping_cluster per cluster and reindex, see start())"""
        for cluster in self.clusters_in_use(active_only=False, fallback=False):
            with self.janitor.track("book_keeping", kind="periodic", cluster=cluster.name) as task:
                self.book_keeping_cluster(cluster, task)
        self.reindex()

    def book_keeping_cluster(self, cluster, task):
        """Keep the remote folder of `cluster` small (see _book_keeping). A cluster whose jobs are all
        over is visited until its remote folder is cleaned up (last rsync of the finished jobs, then
        removal), then left alone until it has a new job. The number of job folders left, None unknown"""
        if cluster.name not in {c.name for c in self.clusters_in_use(active_only=False, fallback=False)}:
            task.discard = True
            return None
        active = {c.name for c in self.clusters_in_use(fallback=False)}
        with self.use_cluster(cluster):
            if self._is_in_place_local():
                # Local cluster writes directly into local jobs/: never prune it as a remote scratch folder
                task.discard = True
                return 0
            with self.system_file(None, f"bookkeeping_{cluster.name}.json", {"remaining": None}) as state:
                if state is False:
                    task.discard = True
                    return None

                if cluster.name not in active and state.get("remaining") == 0:
                    log.info("BOOK KEEPING %s: nothing left, skipped", cluster.name)
                    task.discard = True
                    return 0

                # no connection, no book keeping
                connection = self.cluster_connection(cluster)
                if not connection["ok"]:
                    log.info("BOOK KEEPING %s: skipped, %s", cluster.name, connection["reason"])
                    task.fail(connection["reason"], status=J.SKIPPED)
                    return None

                state["remaining"] = self._book_keeping()
                task.detail["remaining"] = state["remaining"]
                if state["remaining"] is None:
                    task.fail("could not list or clean the remote folder")
                return state["remaining"]

    def reindex(self):
        """Every folder against the index (changes made by hand too), then the organizer views"""
        with self.janitor.track("index", kind="periodic"):
            try:
                self.janitor.archive_roots(scan=True)
                self.index_jobs(deep=True)
            except Exception:
                log.exception("bujang: indexing the job folders failed")
        with self.janitor.track("organize", kind="periodic"):
            self.organize_jobs()

    def organize_jobs(self, dry_run=False):
        """Keep the organizer folders in line with jobs/ (`bujang organize`)"""
        try:
            report = self.organize.sync(dry_run=dry_run)
        except Exception:
            log.exception("bujang: organizing the job folders failed")
            return {}
        if not dry_run:
            self._mirror_projects()
        return report

    @staticmethod
    def _save_submitted_script(meta_dir, script):
        """meta/script.sh: the script as given (secrets unresolved), what the organizers read until the
        rsync brings script.sbatch"""
        if not script:
            return
        try:
            with open(os.path.join(meta_dir, "script.sh"), "w") as fp:
                fp.write(script)
        except OSError:
            log.warning("bujang: cannot save %s/script.sh", meta_dir)

    @staticmethod
    def _save_label(meta_dir, label):
        """meta/label.txt: the resolved BUJANG_JOB_LABEL of the script"""
        if not label:
            return
        try:
            with open(os.path.join(meta_dir, LABEL_FILE), "w") as fp:
                fp.write(label + "\n")
        except OSError:
            log.warning("bujang: cannot save %s/%s", meta_dir, LABEL_FILE)

    @staticmethod
    def _save_experiment(meta_dir, experiment):
        """meta/experiment.txt: the experiment given at submission (experiments/<experiment>/)"""
        if not experiment:
            return
        try:
            with open(os.path.join(meta_dir, "experiment.txt"), "w") as fp:
                fp.write(str(experiment).strip())
        except OSError:
            log.warning("bujang: cannot save %s/experiment.txt", meta_dir)

    @staticmethod
    def _save_project(meta_dir, project):
        """meta/project.txt: the project given at submission (projects/<project>/, its repository)"""
        if not project:
            return
        try:
            with open(os.path.join(meta_dir, PROJECT_FILE), "w") as fp:
                fp.write(str(project).strip())
        except OSError:
            log.warning("bujang: cannot save %s/%s", meta_dir, PROJECT_FILE)

    def _check_project(self, project):
        """A project of a submission: optional, one of the registered ones"""
        if project is None or project == "":
            return
        if not isinstance(project, str):
            raise ValueError("project: expected the name of a registered project")
        known = self.projects.names()
        if project not in known:
            listed = ", ".join(known) or "none"
            raise ValueError(
                f"project {project!r} is not registered (registered: {listed}); add it on the Projects page"
            )

    def _organize_job(self, jr_job_id):
        """A new job folder: indexed and linked by the organizers (best effort, the book keeping
        redoes them all)"""
        if jr_job_id:
            self.index_job(jr_job_id)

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
            # a full rsync that just ran (RSYNC_RECENT) is as good; each job is copied again before removal
            if self.rsync_jobrunner_folder() in (0, RSYNC_RECENT):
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
                    if ssh_state != "-" and ssh_state not in S.SSH_FINAL_STATES:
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

        # A fetch that came back with nothing must not replace what is already cached. While a job
        # runs, check_validation above deliberately rejects the cache file so it gets refreshed --
        # so an empty fetch reached the write below and overwrote a good meta/info.json with {} on
        # every page load, which is both a loss of data and a worse answer than the stale copy.
        if result == {} and os.path.exists(cache_file):
            return JSONFile(cache_file)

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
            self.index_job(jr_job_id)

        return result

    def _rsync_load(self, cache_key, jr_job_id, start=None, end=None, full=False):
        """Rsync the job folder and load the file.

        This is used for big-ish files: instead of getting them from the compute cluster directly
        we rsync the jobrunner folder to only get the missing data and then send the local data over.
        """
        cache_dir = self.safe_job_path(jr_job_id)
        cache_file = os.path.join(cache_dir, cache_key)

        status = "rsynced"
        synced = self.rsync_jobrunner_folder() in (0, RSYNC_RECENT) if full else self._rsync_job(jr_job_id)
        if not synced:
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
        return profiles + self.project_profiles()

    def project_profiles(self, names=None) -> list[dict]:
        """The profiles of the projects (`names`, else all), named <project>:<name>: the profiles of
        the clusters of their clusters.yaml, then their profiles.yaml (`cluster` or the default cluster)"""
        out = []
        for project in names if names is not None else self.projects.names():
            found = []
            for cluster, spec in self.projects.clusters_config(project).items():
                if cluster not in self.clusters:
                    log.warning("bujang project %s: clusters.yaml names an unknown cluster %s", project, cluster)
                    continue
                profiles = spec.get("profiles")
                found += S.profiles_from_spec(cluster, profiles if isinstance(profiles, dict) else {})
            for name, value in self.projects.profiles_config(project).items():
                options = value if isinstance(value, dict) else {}
                cluster = options.get("cluster") or self.default_cluster_name
                if cluster not in self.clusters:
                    log.warning("bujang project %s: profile %s names an unknown cluster %s", project, name, cluster)
                    continue
                spec = {k: v for k, v in options.items() if k != "cluster"} or value
                found += S.profiles_from_spec(cluster, {name: spec})
            for profile in found:
                profile["name"] = f"{project}:{profile['name']}"
                profile["project"] = project
            out += found
        return out

    #
    # Submission
    #
    def _tracked_submit(self, name, cluster, submit, *args):
        """A submission as one task (Janitor page): its ssh / scp / rsync calls roll up into it (time, bytes)"""
        with self.janitor.track(name, kind="submit", cluster=cluster) as task:
            result = submit(*args)
            data = result[0] if isinstance(result, tuple) else result
            if isinstance(data, dict):
                if data.get("jr_job_id"):
                    task.detail["jr_job_id"] = data["jr_job_id"]
                if data.get("error"):
                    task.fail(str(data["error"]))
            return result

    def submit_slurm(self, data: dict) -> dict:
        """Submit a Slurm job (timed, see `_submit_slurm`)"""
        cluster = data.get("cluster", self.default_cluster_name) if isinstance(data, dict) else None
        return self._tracked_submit("submit", cluster, self._submit_slurm, data)

    def _submit_slurm(self, data: dict) -> dict:
        """Submit a Slurm job from a data dict.

        On success: {"success": True, "job_id": ..., "jr_job_id": ..., "message": ...}
        On failure: {"error": ...}
        """
        cluster_name = data.get("cluster", self.default_cluster_name)
        cluster_ctx = self.clusters.get(cluster_name)
        if not cluster_ctx:
            return {"error": f"Unknown cluster: {cluster_name}"}

        with self.use_cluster(cluster_ctx):
            # BUJANG_JOB_LABEL: the label of the job (shown in the job list); the job name is the prefix of
            # its id and its Slurm name
            script_content, label = resolve_label(data.get("script", ""), data.get("label"))
            jr_job_id = S.generate_unique_job_name(data)
            job_name = N.id_part(data["job_name"]) if data.get("job_name") else jr_job_id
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
                    run_id=data.get("pipeline_id"),
                )
            except S.PlaceholderError as e:
                return {"error": str(e)}

            try:
                attachments = self._attachments(data.get("files"))
            except ValueError as e:
                return {"error": str(e)}

            sbatch_cmd = f"sbatch {' '.join(sbatch_args)} -- {remote_script}"

            uploads = [
                ("script.sbatch", resolved_script),
                (ARGUMENTS_FILE, _arguments_json(script_content)),
                ("cmd.sh", sbatch_cmd),
                ("prologue.sh", S.make_prologue(jr_job_id, remote_dir, prologue, self.scripts_dir)),
                ("epilogue.sh", S.make_epilogue(jr_job_id, remote_dir, epilogue, self.scripts_dir)),
            ]
            error = self._push_job_folder(jr_job_id, remote_dir, uploads, attachments)
            if error:
                return {"error": error}

            # The prologue runs on the login node, then submits the job
            log.info(sbatch_cmd)
            result = self.remote_command(self.ssh_host(), f"'bash {remote_dir}/prologue.sh'", timeout=300)

            if result["success"]:
                job_id = S.sbatch_job_id(result["stdout"])

                meta_dir = self.safe_job_path(jr_job_id, "meta")
                os.makedirs(meta_dir, exist_ok=True)
                if job_id:
                    with open(os.path.join(meta_dir, "job_id.txt"), "w") as mf:
                        mf.write(job_id)
                with open(os.path.join(meta_dir, "cluster.txt"), "w") as mf:
                    mf.write(cluster_name)
                self._save_submitted_script(meta_dir, script_content)
                self._save_experiment(meta_dir, data.get("experiment"))
                self._save_project(meta_dir, data.get("project"))
                overview.save_template_name(meta_dir, data.get("template"))
                # no label: the job shows under the name of its script
                self._save_label(meta_dir, label or script_label(data.get("template")))
                self._organize_job(jr_job_id)

                return {
                    "success": True,
                    "job_id": job_id,
                    "jr_job_id": jr_job_id,
                    "message": result["stdout"],
                }
            else:
                return {"error": result["stderr"]}

    def _attachments(self, files) -> list[tuple[str, bytes]]:
        """The `files` of a submission: [{"name": "data/train.csv", "content": <base64>}], checked
        (relative paths without .., at most `attachment_max_mb` in all)"""
        if not files:
            return []
        if not isinstance(files, list):
            raise ValueError("files: a list of {name, content (base64)}")
        limit = float(self.config.attachment_max_mb or 0) * 1024 * 1024
        out, total, names = [], 0, set()
        for item in files:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                raise ValueError("files: each one is {name, content (base64)}")
            name = item["name"].replace("\\", "/")
            parts = name.split("/")
            if not name or any(p in ("", ".", "..") for p in parts) or name in names:
                raise ValueError(f"files: {item['name']!r} is not a relative file path, or is given twice")
            try:
                content = base64.b64decode(item.get("content") or "", validate=True)
            except (ValueError, TypeError):
                raise ValueError(f"files: the content of {name} is not base64") from None
            total += len(content)
            if limit and total > limit:
                raise ValueError(f"files: more than {self.config.attachment_max_mb:g} MB in all (attachment_max_mb)")
            names.add(name)
            out.append((name, content))
        return out

    def _push_job_folder(self, jr_job_id, remote_dir, files, attachments=()) -> str | None:
        """Prepare the job folder locally (jobs/<jr_job_id>/: the scripts `files` [(path, text)] and the
        attached files in input/) and send it to the cluster in one rsync ("rsync submit"), before the
        job is submitted; the error, None when it went well (on an error, a folder it created is removed)"""
        job_dir = self.safe_job_path(jr_job_id)
        existed = os.path.isdir(job_dir)
        try:
            for name, text in files:
                path = safe_path(job_dir, *name.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                # the script holds the resolved secrets: the user only
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as fp:
                    fp.write(text)
            input_dir = os.path.join(job_dir, INPUT_DIR)
            for name, content in attachments:
                path = safe_path(input_dir, *name.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as fp:
                    fp.write(content)
        except (OSError, ValueError) as e:
            if not existed:
                shutil.rmtree(job_dir, ignore_errors=True)
            return f"Failed to prepare the job folder: {e}"

        host = self.ssh_host()
        options = []
        if host == LOCAL:
            os.makedirs(os.path.dirname(os.path.expanduser(remote_dir.rstrip("/"))), exist_ok=True)
        else:
            # the remote folder may not exist yet (first job on the cluster)
            options.append(f"--rsync-path=mkdir -p {remote_dir} && rsync")
        result = self.local_command(
            "rsync", "-a", *options, job_dir + "/", f"{host}:{remote_dir}/",
            timeout=600, name="rsync submit", wait=120, detail={"jr_job_id": jr_job_id},
        )  # fmt: skip
        if not result["success"]:
            if not existed:
                shutil.rmtree(job_dir, ignore_errors=True)
            return f"Failed to send the job folder: {(result.get('stderr') or '').strip()}"
        return None

    def submit_ssh(self, data: dict) -> dict:
        """Start an ssh step (timed, see `_submit_ssh`)"""
        cluster = data.get("cluster", self.default_cluster_name) if isinstance(data, dict) else None
        return self._tracked_submit("submit ssh step", cluster, self._submit_ssh, data)

    def _submit_ssh(self, data: dict) -> dict:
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
            script_content, label = resolve_label(data.get("script", ""), data.get("label"))
            jr_job_id = data.get("jr_job_id") or S.generate_unique_job_name(data)
            remote_dir = f"{self.remote_folder()}/{jr_job_id}"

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

            # `# {START}` / `# {END}`: job folder, snapshot, end.txt (no slurm hooks outside of slurm).
            # Without placeholders the script is run as is.
            try:
                resolved_script = S.expand_placeholders(
                    resolved_script,
                    jr_job_id,
                    remote_dir,
                    scripts_dir=self.scripts_dir,
                    fallback=False,
                    run_id=data.get("pipeline_id"),
                )
            except S.PlaceholderError as e:
                return {"error": str(e)}

            runner = self._render_script(
                "ssh_runner.sh",
                JOB_ID=jr_job_id,
                JOB_DIR=remote_dir,
                WORKSPACE_DIR=S.workspace_dir(remote_dir, data.get("pipeline_id") or jr_job_id),
                HOST=host,
                SLURM_DEPS=" ".join(str(d) for d in data.get("slurm_deps", [])),
                SSH_DEPS=" ".join(data.get("ssh_deps", [])),
                RELEASE=" ".join(str(d) for d in data.get("release", [])),
                STEP=data.get("pipeline_step", "") or jr_job_id,
                LOG=data.get("pipeline_log", "") or "meta/pipeline.log",
            )

            # The prologue runs cmd.sh, which here starts the runner in the background
            cmd = "setsid nohup bash ./runner.sh > meta/runner.log 2>&1 < /dev/null &\n"
            dm_runner = self._render_script(
                "dm_runner.sh",
                JOB_ID=jr_job_id,
                JOB_DIR=remote_dir,
                WORKSPACE_DIR=S.workspace_dir(remote_dir, data.get("pipeline_id") or jr_job_id),
            )
            uploads = [
                ("script.sbatch", resolved_script),
                (ARGUMENTS_FILE, _arguments_json(script_content)),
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
            error = self._push_job_folder(jr_job_id, remote_dir, uploads)
            if error:
                return {"error": error}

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
            self._save_submitted_script(meta_dir, script_content)
            self._save_experiment(meta_dir, data.get("experiment"))
            self._save_project(meta_dir, data.get("project"))
            overview.save_template_name(meta_dir, data.get("template"))
            # no label: the job shows under the name of its script
            self._save_label(meta_dir, label or script_label(data.get("template")))
            self._organize_job(jr_job_id)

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
    def _live_job_state(self, jr_job_id):
        """The Slurm state of a job from the index; asked of its cluster first while it is not over
        (bujang.remote: sacct, or meta/state for an ssh step; throttled, stored, reindexed)"""
        row = self.state.job(jr_job_id)
        if row is None:
            self.index_job(jr_job_id)
            row = self.state.job(jr_job_id)
        if row is not None and not row["settled"]:
            refresh_states(self, [jr_job_id])
            row = self.state.job(jr_job_id) or row
        if row is None:
            return None
        info = row["info"] or {}
        if info.get("executor") == "ssh":
            return S.ssh_state_as_slurm(info.get("ssh_state"))
        return S.get_acc_state(row["acc"] or {}) or S.get_info_state(info)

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

        is_agent = self.agent.is_agent_request(request.headers)
        with self.use_cluster(jr_job_id=params.get("jr_job_id"), name=query.get("cluster")), agent_scope(is_agent):
            if is_agent and route.path.startswith(AGENT_FORBIDDEN_PREFIXES):
                result = ({"error": "agents may list the secret names (/secrets/list), nothing else"}, 403)
            else:
                try:
                    result = getattr(self, route.handler)(**kwargs)
                except BujangError as err:
                    result = (err.payload, err.status_code)
                except Exception as err:
                    traceback.print_exc()
                    result = ({"error": str(err)}, 500)

            reply = to_reply(result)
            if is_agent:
                reply = self._redact_for_agent(reply)
            slow = float(self.config.slow_request_seconds or 0)
            if slow > 0 and time.time() - request.started >= slow:
                cluster = self._cluster.get() or self.default_cluster
                self.janitor.record(
                    f"{route.method} {route.path}", "request", request.started,
                    status=J.OK if reply.status < 400 else J.FAILED,
                    cluster=cluster.name if cluster else None,
                    http_status=reply.status,
                )  # fmt: skip
            data = reply.json()
            self.agent.log_call(request, reply.status, data, reply.is_json, self.job_dir)
            # meta/agent.json of what it submitted
            if isinstance(data, dict) and (tagged := data.get("jr_job_id") or data.get("run_id")):
                self.index_job(tagged)
                if data.get("run_id"):
                    # steps already submitted (wait=True); else _persist_pipeline_run tags them
                    self._tag_run_steps(data["run_id"])
        return reply

    def _redact_for_agent(self, reply: Reply) -> Reply:
        """The reply without any secret value (nor its usual encodings): an agent knows the secret names,
        never their values. JSON and text are rewritten; a binary file holding a secret is refused."""
        redactor = Redactor.of(self.secret_store)
        if not redactor:
            return reply
        if reply.file is None:
            return dataclasses.replace(reply, data=redactor.data(reply.data))
        try:
            with open(reply.file, "rb") as fp:
                content = fp.read()
        except OSError:
            return reply
        media = reply.media_type
        textual = reply.is_json or media.startswith("text/") or media.endswith(("xml", "/javascript", "/csv"))
        if textual:
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError:
                textual = False
        if textual:
            return dataclasses.replace(reply, file=None, content=redactor.text(text).encode("utf-8"))
        if name := redactor.found_in_bytes(content):
            return Reply(status=403, data={"error": f"this file holds the value of the secret {name}"})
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
        # the most recent jobs of each cluster: a cluster submitting many jobs does not hide the others
        return self.persisted_limited(per_cluster=PERSISTED_PER_CLUSTER)

    def status(self):
        # sinfo -h through bujang.remote (throttled, shared answer): this works even during maintenance
        name = self.current_cluster().name
        result = refresh(PING, self, [name])
        if name in result.values:
            return result.values[name]
        reason = result.skipped.get(name) or result.errors.get(name) or "no answer"
        return {"status": "offline", "reason": reason}

    def persisted_limited(self, limit=None, per_cluster=None):
        """The jobs of the local cache, most recently modified first (from the index: no folder is
        read, the background sync keeps it fresh); `limit` in all, `per_cluster` of each cluster"""
        try:
            self.ensure_index()
            now = time.time()
            jobs = []
            runs_of = self._step_runs()
            pending: dict[str, list[str]] = {}
            for row in self.state.jobs(kind="job", limit=limit, per_cluster=per_cluster):
                info = row["info"] or {}
                acc = row["acc"] or {}
                if row["slurm_id"] and not S.is_acc_terminal(acc):
                    cluster = row["cluster"] or self.default_cluster_name
                    pending.setdefault(cluster, []).append(row["jr_job_id"])
                jobs.append(
                    {
                        "name": row["jr_job_id"],
                        # BUJANG_JOB_LABEL of the script, resolved at submission (meta/label.txt)
                        "label": row["label"],
                        "cluster": row["cluster"],
                        "creation_time": row["created"],
                        "last_modified": row["modified"],
                        "last_accessed": row["modified"],
                        "freshness": now - (row["modified"] or now),
                        "info": info,
                        # submitted by an agent (MCP server): session, name, reason
                        "agent": row["agent"],
                        "acc": acc,
                        # marked by the user: important, its manual groups (groups/<group>/)
                        "important": bool(row["important"]),
                        "groups": row["groups"] or [],
                        # a step of a pipeline run: {run_id, name} (name: the saved pipeline, else the run's)
                        "pipeline": runs_of.get(row["jr_job_id"]),
                    }
                )
            # their accounting, asked in the background (one thread and one sacct per cluster, throttled per
            # job): the jobs whose state changed are reindexed, the next listing shows it
            for ids in pending.values():
                refresh(SACCT, self, ids, wait=False)
            return jobs
        except Exception as e:
            traceback.print_exc()
            return {"error": str(e)}, 500

    def _step_runs(self) -> dict[str, dict]:
        """step jr_job_id -> {run_id, name} of its pipeline run, from the pipeline.json of the indexed runs.

        A run's definition does not change once persisted: each one is read once (again if its
        folder changed).
        """
        cache = self._step_runs_cache
        out, seen = {}, set()
        for row in self.state.jobs(kind=PIPELINE_KIND):
            run_id, folder = row["jr_job_id"], row["folder"]
            seen.add(run_id)
            key = (folder, row["signature"])
            cached = cache.get(run_id)
            if cached is None or cached[0] != key:
                steps = []
                try:
                    with open(os.path.join(folder, "pipeline.json")) as fp:
                        run = json.load(fp)
                    name = run.get("template") or run.get("name") or run_id
                    steps = [s["job_id"] for s in _run_steps(run.get("definition") or {}) if s.get("job_id")]
                except (OSError, ValueError, TypeError):
                    name = run_id
                cached = cache[run_id] = (key, {"run_id": run_id, "name": name}, steps)
            for step in cached[2]:
                out.setdefault(step, cached[1])
        for run_id in set(cache) - seen:
            del cache[run_id]
        return out

    def check_cluster_status(self, cluster, task=None) -> dict | None:
        """The state of every job of `cluster` that is not over (periodic task job status:<cluster>), so a
        job that ended is seen as over without a page open:

        - Slurm jobs: their accounting (sacct, batched) into meta/acc.json;
        - ssh steps: their meta/state on the cluster; a step whose runner died before a final state
          (its process gone from the login node) is LOST: a final state, its data mover is told to abort;
        - all of them indexed again: a job without a Slurm id settles once old enough.

        None when the cluster has no such job or cannot be reached."""
        jobs = self.state.unsettled_jobs(cluster.name, default=cluster.name == self.default_cluster_name)
        if not jobs:
            if task is not None:
                task.discard = True
            return None
        connection = self.cluster_connection(cluster)
        if not connection["ok"]:
            if task is not None:
                task.fail(connection["reason"], status=J.SKIPPED)
            return None
        ids = [row["jr_job_id"] for row in jobs]
        ssh_steps = [
            jr for jr, row in zip(ids, jobs) if os.path.exists(os.path.join(row["folder"], "meta", "executor.txt"))
        ]
        slurm = [row["jr_job_id"] for row in jobs if row["slurm_id"]]
        # sacct through bujang.remote: the jobs page does not ask again right away (one throttle)
        accounted = refresh(SACCT, self, slurm).changed if slurm else []
        with self.use_cluster(cluster):
            lost = self._check_ssh_steps(ssh_steps) if ssh_steps else []
        self.index_jobs(ids)
        settled = len(ids) - len(self.state.unsettled_jobs(cluster.name, cluster.name == self.default_cluster_name))
        out = {"checked": len(ids), "accounting": len(accounted), "lost": len(lost), "settled": settled}
        if task is not None:
            task.detail.update(out)
        return out

    def _check_ssh_steps(self, ids) -> list[str]:
        """The state of the ssh steps `ids` on the current cluster (meta/state into their local copy); the
        steps whose runner died before a final state are marked LOST there and here. Returns those.

        A runner is known dead only on the login node it was started on (prologue.txt submit_host) when
        the login node we reach is that one: elsewhere its pid says nothing, the step is left alone."""
        ids = [jr for jr in ids if _SAFE_ID.fullmatch(jr)]
        final = "|".join(S.SSH_FINAL_STATES)
        # the process first, then the state: a runner that just finished wrote its final state before exiting
        script = (
            f'cd {self.remote_folder()} || exit 0; for d in {" ".join(ids)}; do [ -d "$d" ] || continue; '
            'p=$(cat "$d/meta/runner.pid" 2>/dev/null); '
            'h=$(sed -n "s/^submit_host=//p" "$d/meta/prologue.txt" 2>/dev/null); '
            "a=unknown; "
            'if [ -n "$p" ] && [ "${h%%.*}" = "$(hostname -s)" ]; then '
            'if ps -o args= -p "$p" 2>/dev/null | grep -q runner.sh; then a=alive; else a=dead; fi; fi; '
            's=$(cat "$d/meta/state" 2>/dev/null || echo STARTING); '
            f'if [ "$a" = dead ]; then case "$s" in {final}) ;; *) '
            'echo LOST > "$d/meta/state"; echo abort > "$d/meta/control"; '
            'echo "[bujang] $(date -Is) LOST - the runner (pid $p) is gone, state was $s" >> "$d/meta/runner.log"; '
            "s=LOST ;; esac; fi; "
            'echo "$d $s $a"; done'
        )
        result = self.remote_command(self.ssh_host(), shlex.quote(script), timeout=60, name="ssh step states")
        if not result["success"]:
            return []
        lost = []
        for line in result["stdout"].splitlines():
            parts = line.split()
            if len(parts) != 3 or parts[0] not in ids:
                continue
            jr, state, _ = parts
            path = self.safe_job_path(jr, "meta", "state")
            try:
                with open(path) as fp:
                    known = fp.read().strip()
            except OSError:
                known = None
            if state != known:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as fp:
                    fp.write(state + "\n")
            if state == "LOST":
                lost.append(jr)
                log.info("bujang: ssh step %s is LOST (its runner is gone)", jr)
        return lost

    def _write_acc(self, jr_job_id, data) -> bool:
        """meta/acc.json of a job, when it changed"""
        path = self.safe_job_path(jr_job_id, "meta", "acc.json")
        try:
            with open(path) as fp:
                if json.load(fp) == data:
                    return False
        except (OSError, ValueError):
            pass
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fp:
            json.dump(data, fp)
        return True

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
            # squeue through bujang.remote: throttled, shared answer, no connection no call (the probe is
            # cached: a page poll does not ssh every time)
            result = refresh(SQUEUE, self, [ctx.name])
            if ctx.name in result.skipped:
                return ctx.name, None, Offline(result.skipped[ctx.name])
            if ctx.name in result.errors:
                return ctx.name, None, result.errors[ctx.name]
            return ctx.name, list(result.values.get(ctx.name) or []), None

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
                # a cluster out of reach, in the listing of every cluster: no squeue, not an error
                # (the page still lists the jobs of the local cache); asked by name, it says why
                if isinstance(error, Offline) and not cluster:
                    continue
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
        """Commit the job folder to the git repository of the local cache, and push (400 when the
        local cache is not in a git repository: mark the job important or group it instead)"""
        if not self._local_cache_in_git():
            return {"error": "The local cache is not in a git repository"}, 400
        try:
            if self._rsync_job(jr_job_id):
                cache_dir = self.safe_job_path(jr_job_id)

                cmd = (
                    f"git add {shlex.quote(cache_dir)} && git commit -m {shlex.quote(message)}"
                    f" && git push {self.config.save_push}"
                )

                self.runner.shell(cmd, cwd=cache_dir)

            return {}
        except Exception as e:
            return {"error": str(e)}, 500

    def rerun(self, jr_job_id: str):
        """Rerun a previous job (timed, see `_rerun`)"""
        cluster = self._cluster.get() or self.default_cluster
        return self._tracked_submit("rerun", cluster.name if cluster else None, self._rerun, jr_job_id)

    def _rerun(self, jr_job_id: str):
        """Rerun a previous job"""
        old_jr_job_id = jr_job_id
        new_jr_job_id = S.generate_unique_job_name(from_job_id=jr_job_id)

        old_local_dir = self.job_dir(old_jr_job_id)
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

        # Remove old dependency requirements, and the hold of a pipeline step: the ssh step that
        # released it is not run again, the job would stay held forever
        old_cmd = re.sub(r"--dependency=[a-z:0-9,\?]*", "", old_cmd)
        old_cmd = S.strip_hold(old_cmd)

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

        # same script, same arguments
        if os.path.exists(os.path.join(old_local_dir, ARGUMENTS_FILE)):
            shutil.copyfile(os.path.join(old_local_dir, ARGUMENTS_FILE), os.path.join(new_local_dir, ARGUMENTS_FILE))
        # the files attached to the first submission go with it
        if os.path.isdir(os.path.join(old_local_dir, INPUT_DIR)):
            shutil.copytree(os.path.join(old_local_dir, INPUT_DIR), os.path.join(new_local_dir, INPUT_DIR))

        # rsync the job to remote
        result = self.local_command(
            "rsync", "-az", new_local_dir + "/", f"{self.ssh_host()}:{new_remote_dir}", name="rsync rerun", wait=120
        )
        if not result["success"]:
            return {"error": f"Failed to retrieve previous job command: {result['stderr']}"}, 500

        # Submit job, through the prologue on the login node when there is one
        if has_prologue:
            result = self.remote_command(self.ssh_host(), f"'bash {new_remote_dir}/prologue.sh'", timeout=300)
        else:
            result = self.remote_command(self.ssh_host(), new_cmd)

        if result["success"]:
            job_id = S.sbatch_job_id(result["stdout"])

            # like a submission: the monitoring routes find the cluster and job id of the job
            meta_dir = os.path.join(new_local_dir, "meta")
            os.makedirs(meta_dir, exist_ok=True)
            with open(os.path.join(meta_dir, "cluster.txt"), "w") as mf:
                mf.write(self.current_cluster().name)
            # the same label and project
            for name in (LABEL_FILE, PROJECT_FILE):
                old_file = os.path.join(old_local_dir, "meta", name)
                if os.path.exists(old_file):
                    shutil.copyfile(old_file, os.path.join(meta_dir, name))
            if job_id:
                with open(os.path.join(meta_dir, "job_id.txt"), "w") as mf:
                    mf.write(job_id)
            self._organize_job(new_jr_job_id)

            return {"success": True, "job_id": job_id, "jr_job_id": new_jr_job_id, "message": result["stdout"]}
        else:
            return {"error": result["stderr"]}, 500

    def job_script(self, jr_job_id: str):
        """Get the script and sbatch args used for a previous job"""
        try:
            local_dir = self.job_dir(jr_job_id)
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
                        # set by a pipeline (the step it waited on): not for a resubmission
                        elif token in ("--hold", "-H") or token.startswith("--dependency"):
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
        """rsync the results of a running job from its compute node (early_sync_source, of its cluster or
        BujangConfig): over ssh to early_sync_host, else through the login node, with srun in the job"""
        cluster = self.current_cluster()
        host_template = cluster.early_sync_host or self.config.early_sync_host
        source_template = cluster.early_sync_source or self.config.early_sync_source
        if cluster.is_local:
            return {"status": "notok", "error": f"{cluster.name} runs on this machine: the results are already here"}
        if not source_template:
            return {
                "status": "notok",
                "error": f"Early sync is not set up for {cluster.name}: set early_sync_source (and early_sync_host to "
                "rsync straight from the compute node) in its cluster config",
            }

        # these end up in a command line on the cluster
        if not re.fullmatch(r"\d+(_\d+)?", str(job_id)):
            return {"status": "notok", "error": f"Not a slurm job id: {job_id}"}

        host = None
        info_path = self.safe_job_path(jr_job_id, "meta", "info.json")
        if os.path.exists(info_path):
            with open(info_path) as fp:
                host = json.load(fp).get("batch_host")
        if not host:
            return {"status": "notok", "error": "The compute node of the job is not known yet: is it running?"}

        values = {"batch_host": host, "job_id": job_id, "jr_job_id": jr_job_id}
        source = source_template.format(**values)
        if host_template:
            # straight from the compute node (its local disk), past the login node: results can be big
            node = host_template.format(**values)
            options, remote = [], node
        else:
            # no ssh to the compute nodes: rsync runs in the job, its output goes through the login node
            node, remote = host, cluster.ssh
            # (--unbuffered: srun holds back the output by line, rsync would wait for it forever)
            srun = f"srun --jobid={job_id} --overlap --unbuffered --nodes=1 --ntasks=1 --nodelist={shlex.quote(host)}"
            options = [f"--rsync-path={srun} rsync"]

        result = self.local_command(
            "rsync",
            "-az",
            *options,
            f"{remote}:{source}",
            os.path.join(self.job_dir(jr_job_id), self.config.early_sync_target),
            timeout=self.config.early_sync_timeout,
            name="rsync early sync",
            wait=30,
            detail={"node": node, "jr_job_id": jr_job_id},
        )

        if result["success"]:
            return {"status": "ok"}
        stderr = (result.get("stderr") or "").strip()
        if "change_dir" in stderr and "No such file or directory" in stderr:
            return {
                "status": "notok",
                "error": f"{source} does not exist on {node}: does the job write its results there?",
            }
        if "pam_slurm_adopt" in stderr:
            return {"status": "notok", "error": f"The job is no longer running on {node}: {stderr[-300:]}"}
        how = f"rsync from {remote}:{source}" + (f" (srun in job {job_id} on {node})" if not host_template else "")
        if result.get("busy"):
            return {"status": "notok", "error": f"{how}: {stderr}"}
        if result.get("timed_out"):
            return {
                "status": "notok",
                "error": f"{how} timed out after {self.config.early_sync_timeout}s: is {node} reachable "
                f"(ssh {remote}), are the results big? {stderr[-300:]}".strip(),
            }
        return {
            "status": "notok",
            "error": f"{how} failed (exit code {result.get('returncode')}): {stderr[-500:] or 'no error output'}",
        }

    def submit(self, body=None):
        """Submit a new Slurm job"""
        try:
            if not body:
                return {"error": "No data provided"}, 400

            try:
                S.check_placeholders(body.get("script", ""))
                _check_experiment(body.get("experiment"))
                N.check_job_name(body.get("job_name"))
                N.check_line(body.get("label"), "label")
                N.check_sbatch_args(body.get("sbatch_args"))
                if body.get("cluster") is not None:
                    N.check_name(body.get("cluster"), "cluster")
                # a script of a project (<project>:<name>) tags the job with it
                if not body.get("project") and split_scope(body.get("template") or "")[0]:
                    body = {**body, "project": split_scope(body["template"])[0]}
                self._check_project(body.get("project"))
            except (S.PlaceholderError, ValueError) as e:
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

    def release(self, job_id, cluster=None):
        """Release a held Slurm job (scontrol release): a pipeline step submitted with --hold"""
        try:
            job_id = S.validate_slurm_job_id(job_id)

            ctx = None
            if cluster is None:
                ctx = self.find_cluster_of_slurm_job(job_id)

            with self.use_cluster(ctx):
                result = self.remote_command(self.ssh_host(), f"scontrol release {job_id}")

            if result["success"]:
                return {"success": True, "message": f"Job {job_id} released"}
            return {"error": result["stderr"]}, 500

        except Exception as e:
            return {"error": str(e)}, 500

    def job_acc(self, jr_job_id, job_id=None):
        """sacct of a job, cached in meta/acc.json once terminal"""

        def fetch():
            # sacct, stored into meta/acc.json and the index (bujang.remote)
            result = refresh(SACCT, self, [jr_job_id])
            if jr_job_id in result.values:
                return result.values[jr_job_id]
            if result.errors:
                return {"error": "; ".join(result.errors.values())}, 500
            return {}

        return self._local_cache("acc.json", jr_job_id, fetch, self.job_acc_cache_status, write=False)

    def job_info(self, jr_job_id, job_id=None):
        """scontrol of a job, cached in meta/info.json once terminal"""

        def fetch():
            if job_id is None:
                return {}
            # scontrol, stored into meta/info.json and the index (bujang.remote)
            result = refresh(SCONTROL, self, [jr_job_id])
            if jr_job_id in result.values:
                return result.values[jr_job_id]
            if result.errors:
                return {"error": f"Failed to get job info: {'; '.join(result.errors.values())}"}, 500
            return {}

        return self._local_cache("info.json", jr_job_id, fetch, self.job_info_cache_status, write=False)

    def job_info_cached(self, jr_job_id):
        def fetch():
            # GET /jobs/<jr>/info carries no Slurm id, and job_info() answers {} without asking
            # scontrol anything when job_id is None. The id is on disk either way (meta/job_id.txt,
            # written at submit), so resolve it here and take the same refresh path as
            # /jobs/<jr>/info/<id>.
            #
            # This matters for LOCAL (fakeslurm) jobs in particular: the page reaches a cluster job
            # with its id in the URL and so calls the /info/<id> route, while a local job is reached
            # without one. Its reply then had no start_time, and the page read a RUNNING job as
            # "Job Duration: Not started".
            job_id = S.meta_slurm_id(self.safe_job_path(jr_job_id, "meta"), jr_job_id)
            result = self.job_info(jr_job_id=jr_job_id, job_id=job_id)
            if isinstance(result, JSONFile):
                with open(result.path) as fp:
                    return json.load(fp)
            return result

        return self._local_cache("info.json", jr_job_id, fetch, self.job_info_cache_status)

    def job_status(self, jr_job_id, job_id):
        """State of the job; a pending job also has its squeue reason and whether it is held"""
        state = self._live_job_state(jr_job_id)
        reply = {"status": state}
        if job_id and isinstance(state, str) and state.upper() == "PENDING":
            result = self.remote_command(
                self.ssh_host(), f"'squeue -h -o %r -j {S.validate_slurm_job_id(job_id)}'", timeout=15
            )
            reason = result["stdout"].strip() if result["success"] else ""
            if reason:
                reply["reason"] = reason
                reply["held"] = reason in S.HELD_REASONS
        return reply

    def job_refresh(self, jr_job_id):
        """POST /jobs/<id>/refresh: the Refresh button of a job. Copies its folder back from the login
        node now and asks its cluster for its state (sacct, or meta/state for an ssh step), past the
        min_refresh_interval throttle. {status, reason?, held?, synced, error?}: synced false (and
        why in error) when the local copy is what there is"""
        if not _SAFE_ID.fullmatch(jr_job_id or "") or not self.validate_jr_job_id(jr_job_id):
            return {"error": "Invalid job id"}, 400
        reply = {"synced": False}
        connection = self.cluster_connection(self.current_cluster())
        if not connection.get("ok"):
            reply["error"] = f"cluster not reachable ({connection.get('reason') or 'not connected'}): local copy"
        else:
            if self.rsync_jobrunner_job(jr_job_id, timeout=60, force=True) == 0:
                reply["synced"] = True
            else:
                reply["error"] = "rsync of the job folder failed or timed out: local copy"
            refresh_states(self, [jr_job_id], force=True)
        slurm_id = self.job_slurm_id(jr_job_id)
        status = self.job_status(jr_job_id, slurm_id)
        if isinstance(status, dict):
            reply.update(status)
        reply["job_id"] = slurm_id
        return reply

    def job_delete(self, jr_job_id):
        """DELETE /jobs/<id>: remove the folder of a job that has no Slurm job (a submission sbatch
        refused, a folder that never became a job), in the local cache and on its cluster. Refused for
        a job with a Slurm id (cancel it), a pipeline run, an ssh step not over, a job squeue lists,
        or when its cluster cannot be reached (its folder would come back with the next rsync). Like
        cancel, not behind settings_writable; a DELETE is never sent cross-site without a CORS preflight"""
        if not _SAFE_ID.fullmatch(jr_job_id or ""):
            return {"error": "Invalid job id"}, 400
        folder = self.job_dir(jr_job_id)
        if not os.path.isdir(folder):
            return {"error": f"no job folder {jr_job_id}"}, 404
        slurm_id = self.job_slurm_id(jr_job_id)
        if slurm_id:
            return {"error": f"{jr_job_id} has a Slurm job ({slurm_id}): only a job without one is deleted"}, 409
        row = self.state.job(jr_job_id) or {}
        if row.get("kind") == PIPELINE_KIND:
            return {"error": f"{jr_job_id} is a pipeline run"}, 409

        cluster = self.current_cluster()
        connection = self.cluster_connection(cluster)
        if not connection.get("ok"):
            reason = connection.get("reason") or "not connected"
            return {"error": f"{cluster.name} not reachable ({reason}): nothing deleted"}, 503
        remote = f"{self.remote_folder()}/{jr_job_id}"

        if S.ssh_step_info(folder) is not None:
            result = self.remote_command(self.ssh_host(), f"'cat {remote}/meta/state 2>/dev/null || true'", timeout=15)
            if not result["success"]:
                return {"error": f"cannot read the state of the ssh step: {result['stderr'].strip()}"}, 503
            state = result["stdout"].strip()
            if state and state not in S.SSH_FINAL_STATES:
                return {"error": f"{jr_job_id} is an ssh step still {state}"}, 409

        active = self.get_active_jobs()
        if isinstance(active, dict) and "error" in active:
            return {"error": f"squeue failed, nothing deleted: {active['error']}"}, 503
        for job in active:
            if S.parse_comment(job.get("comment") or "").get("jr_job_id") == jr_job_id:
                return {"error": f"{jr_job_id} is in squeue as job {job.get('job_id')}"}, 409

        result = self.remote_command(self.ssh_host(), f"'rm -rf {remote}'", timeout=30)
        if not result["success"]:
            return {"error": f"cannot remove {remote}: {result['stderr'].strip()}"}, 500
        shutil.rmtree(folder)
        self.state.remove_jobs([jr_job_id])
        self.organize_jobs()
        log.info("bujang: deleted job folder %s (%s and %s)", jr_job_id, folder, remote)
        return {"deleted": jr_job_id, "local": folder, "remote": remote}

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
            # the job page finds it there when its link has none (/joblogs/-/<id>)
            "slurm_id": self.job_slurm_id(jr_job_id) if executor == "slurm" else None,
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
            try:
                N.check_ref(template_name, "template name", (".sh", ".sbatch", ".bash"))
            except ValueError as e:
                return {"error": str(e)}, 400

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

    def cluster_sinfo(self, name):
        """GET /clusters/<name>/sinfo: the partitions of a cluster and their limits (sinfo --json, asked
        again in the background once a day old) with what is allocated (scontrol show nodes --json, once
        5 minutes old): CPUs, memory, GPUs (bujang.remote.commands.cluster_info)"""
        if name not in self.clusters:
            return {"error": f"Unknown cluster: {name}"}, 404
        return cluster_info(self, name, refresh_if_old=True)

    def cluster_sinfo_refresh(self, name):
        """POST /clusters/<name>/sinfo/refresh: sinfo and scontrol show nodes now (the Refresh of the cluster
        page); `error` says why the cluster was not asked or did not answer, the last answers are kept"""
        if name not in self.clusters:
            return {"error": f"Unknown cluster: {name}"}, 404
        problems = []
        for command in (SINFO, NODES):
            result = refresh(command, self, [name], force=True)
            problem = result.skipped.get(name) or result.errors.get(name)
            if problem and problem not in problems:
                problems.append(problem)
        out = cluster_info(self, name)
        if problems:
            out["error"] = "; ".join(problems)
        return out

    def clusters_list(self):
        return [
            {
                "name": name,
                "ssh": ctx.ssh,
                "login": ctx.login,
                "proxy": ctx.proxy,
                "internet": ctx.internet,
                "datamover": ctx.datamover,
            }
            for name, ctx in self.clusters.items()
        ]

    def job_environment(self, cluster=None, name=None):
        """GET /job/environment: the variables bujang sets in a job of `cluster`, with what they resolve
        to for a job named `name` (its job name: the prefix of the job id), and the layout of the job
        folder. The job id is an example (its suffix is drawn at submission); a value only known
        when the job runs (the Slurm job id) is left as a variable"""
        ctx = self.clusters.get(cluster or self.default_cluster_name)
        if ctx is None:
            return {"error": f"Unknown cluster: {cluster}"}, 404
        jr = S.generate_unique_job_name({"job_name": name} if name else None)
        jr = jr[:-8] + "xxxxxxxx"
        folder = ctx.remote_folder.rstrip("/")
        job_dir = f"{folder}/{jr}"
        variables = [
            {"name": "BUJANG_JOB_ID", "value": jr, "known": "submission",
             "description": "the bujang job id: <job name>_<8 random characters>"},
            {"name": "BUJANG_JOB_DIR", "value": job_dir, "known": "submission",
             "description": "the job folder on the cluster (script.sbatch, meta/, logs), synced back here"},
            {"name": "BUJANG_INPUT_DIR", "value": f"{job_dir}/input", "known": "submission",
             "description": "read: the files attached at submission"},
            {"name": "BUJANG_OUTPUT_DIR", "value": f"{job_dir}/output", "known": "submission",
             "description": "write the results: synced back, served on the job page (reports, plots, JSONL)"},
            {"name": "BUJANG_TMP_DIR", "value": "/tmp/$SLURM_JOB_ID", "known": "run",
             "description": "scratch space on the node of the job: fast, not synced back, gone when the job ends"},
            {"name": "BUJANG_WORKSPACE_DIR", "value": S.workspace_dir(job_dir, jr), "known": "submission",
             "description": "the files the run keeps on the cluster (code, data, virtualenvs), not synced back."
                            " A pipeline step gets <workspace>/<pipeline id>: its steps share it"},
            {"name": "BUJANG_JOB_LABEL", "value": None, "known": "submission",
             "description": "the label of the job, resolved from the script's arguments (jobs with a label only)"},
            {"name": "BUJANG_PIPELINE_ID", "value": None, "known": "pipeline",
             "description": "pipeline steps only: the run id, shared by its steps (with _NAME, _STEP, _LOG)"},
        ]  # fmt: skip
        tree = [
            f"{folder}/",
            f"└── {jr}/                 $BUJANG_JOB_DIR",
            "    ├── script.sbatch        the script, as submitted",
            "    ├── arguments.json       the arguments of the script (export NAME=value)",
            "    ├── cmd.sh / prologue.sh / epilogue.sh",
            "    ├── log.stdout / log.stderr",
            "    ├── input/               $BUJANG_INPUT_DIR   (attached files)",
            "    ├── output/              $BUJANG_OUTPUT_DIR  (results, synced back)",
            "    └── meta/                state, job_info.json, end.txt",
            f"{S.workspace_dir(job_dir, jr)}/   $BUJANG_WORKSPACE_DIR  (kept on the cluster, not synced)",
            "/tmp/$SLURM_JOB_ID/          $BUJANG_TMP_DIR     (node of the job, not synced)",
        ]
        return {"cluster": ctx.name, "job_id": jr, "remote_folder": folder, "variables": variables, "tree": tree}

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
            try:
                if not isinstance(profile_name, str) or profile_name.count(":") > 1:
                    raise ValueError(f"profile name {profile_name!r}: expected <name> or <project>:<name>")
                N.check_name(split_scope(profile_name)[1], "profile name")
                N.check_sbatch_args(sbatch_args)
                if cluster is not None:
                    N.check_name(cluster, "cluster")
                    if cluster not in self.clusters:
                        raise ValueError(f"cluster {cluster!r}: unknown ({', '.join(sorted(self.clusters))})")
            except ValueError as e:
                return {"error": str(e)}, 400

            # <project>:<name>: the profiles.yaml of the project
            project, bare = split_scope(profile_name)
            if project is not None:
                folder = self.projects.folder_of(project)
                if folder is None:
                    return {"error": f"Unknown project {project!r}"}, 400
                if not bare:
                    return {"error": "Profile name is required"}, 400
                profile_name = bare
                path = os.path.join(folder, "profiles.yaml")
            else:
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
    # Routes: ssh logins (bujang.sshlogin): open the shared connection of a host, MFA included
    #
    def ssh_connections(self, cluster=None):
        """The ssh hosts of the clusters, whether their shared connection is open, the logins in progress"""
        return self.settings.ssh_connections(cluster)

    def ssh_login_start(self, body=None, request: RequestInfo | None = None):
        """Open the shared connection of a host; the prompts (MFA) come back on GET (403 when read-only)"""
        return self.settings.ssh_login_start(body, request)

    def ssh_login_get(self, login_id):
        """A login: its state and the prompt waiting for an answer (never an answer)"""
        return self.settings.ssh_login_get(login_id)

    def ssh_login_answer(self, login_id, body=None, request: RequestInfo | None = None):
        """Hand the answer of the waiting prompt to ssh (403 when read-only)"""
        return self.settings.ssh_login_answer(login_id, body, request)

    def ssh_login_cancel(self, login_id, request: RequestInfo | None = None):
        """Stop a login in progress (403 when read-only)"""
        return self.settings.ssh_login_cancel(login_id, request)

    #
    # Routes: artifacts (output/ of a job folder, the artifact_dirs setting: HTML reports, plots, ...)
    #
    def _artifact_roots(self, jr_job_id):
        job_dir = self.job_dir(jr_job_id)
        roots = []
        for name in self.config.artifact_dirs or []:
            try:
                roots.append((name, safe_path(job_dir, name)))
            except Exception:
                log.warning("bujang: artifact_dirs: %r is not a folder of the job folder", name)
        return job_dir, roots

    def _refresh_artifacts(self, jr_job_id):
        """A job still on its cluster: bring its latest files (rate limited)"""
        cluster = self.job_cluster(jr_job_id)
        if cluster is not None and not _is_run_folder(self.job_dir(jr_job_id)):
            try:
                self._rsync_job(jr_job_id)
            except Exception:
                log.debug("artifacts of %s: rsync failed", jr_job_id, exc_info=True)

    def artifacts_list(self, jr_job_id):
        """The files of the artifact folders of a job (output/, the artifact_dirs setting), reports (HTML) first"""
        if not _SAFE_ID.fullmatch(jr_job_id or ""):
            return {"error": "Invalid job id"}, 400
        self._refresh_artifacts(jr_job_id)
        job_dir, roots = self._artifact_roots(jr_job_id)
        files = []
        for _, root in roots:
            if not os.path.isdir(root):
                continue
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                dirnames.sort()
                for name in sorted(filenames):
                    path = os.path.join(dirpath, name)
                    if os.path.islink(path) or name.startswith("."):
                        continue
                    stat = os.stat(path)
                    media_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
                    files.append(
                        {
                            "path": os.path.relpath(path, job_dir).replace(os.sep, "/"),
                            "size": stat.st_size,
                            "mtime": stat.st_mtime,
                            "media_type": media_type,
                            "report": media_type == "text/html",
                        }
                    )
                    if len(files) >= MAX_ARTIFACTS:
                        break
                if len(files) >= MAX_ARTIFACTS:
                    break
        files.sort(key=lambda f: (not f["report"], f["path"]))
        return {
            "jr_job_id": jr_job_id,
            "folders": [name for name, _ in roots],
            "files": files,
            "truncated": len(files) >= MAX_ARTIFACTS,
            "sandboxed": bool(self.config.artifact_sandbox),
        }

    def artifact_file(self, jr_job_id, path):
        """A file of an artifact folder of a job, with its media type; HTML runs sandboxed (see ARTIFACT_CSP)"""
        if not _SAFE_ID.fullmatch(jr_job_id or ""):
            return {"error": "Invalid job id"}, 400
        _, roots = self._artifact_roots(jr_job_id)
        first, _, rest = (path or "").partition("/")
        for name, root in roots:
            if name.strip("/") != first or not rest:
                continue
            try:
                target = safe_path(root, *rest.split("/"))
            except Exception:
                return {"error": "Invalid path"}, 400
            # no link out of the folder (a report linking the job's script.sbatch)
            if not os.path.realpath(target).startswith(os.path.realpath(root) + os.sep):
                return {"error": "Invalid path"}, 400
            if not os.path.isfile(target):
                break
            media_type = mimetypes.guess_type(target)[0] or "application/octet-stream"
            if media_type.startswith("text/") or media_type in ("image/svg+xml", "application/javascript"):
                media_type += "; charset=utf-8"
            headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"}
            if self.config.artifact_sandbox:
                headers["Content-Security-Policy"] = ARTIFACT_CSP
            return StaticFile(target, media_type, headers)
        return {"error": f"No artifact {path} for {jr_job_id}"}, 404

    def ui_extensions_list(self):
        """The UI extensions of the plugins (`Plugin.ui_extension`): {"extensions": [{name, version, url}]},
        `url` relative to the API prefix; the UI imports them at start up"""
        out = []
        for plugin, entry in ui_extensions(self.config_sources.plugins):
            version = f"?v={plugin.version}" if plugin.version else ""
            out.append(
                {
                    "name": plugin.name,
                    "version": plugin.version,
                    "url": f"/ui/extensions/{plugin.name}/{entry.name}{version}",
                    "block_kinds": sorted(overview_blocks([plugin])),
                }
            )
        return {"extensions": out}

    def ui_extension_file(self, name, path):
        """A file of the folder of a plugin's UI extension (its entry module, chunks, CSS)"""
        for plugin, entry in ui_extensions(self.config_sources.plugins):
            if plugin.name != name:
                continue
            root = str(entry.parent)
            try:
                target = safe_path(root, *(path or "").split("/"))
            except Exception:
                return {"error": "Invalid path"}, 400
            if not os.path.realpath(target).startswith(os.path.realpath(root) + os.sep) or not os.path.isfile(target):
                break
            media_type = mimetypes.guess_type(target)[0] or "application/octet-stream"
            if target.endswith((".js", ".mjs")):
                media_type = "text/javascript"
            if media_type.startswith("text/") or media_type in ("image/svg+xml", "application/json"):
                media_type += "; charset=utf-8"
            return StaticFile(target, media_type, {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})
        return {"error": f"No file {path} in the UI extension {name}"}, 404

    #
    # Routes: marks of a job (important, manual groups: groups/<group>/), kept in its meta folder
    #
    def _local_cache_in_git(self) -> bool:
        """The local cache is inside a git repository (the Commit of a job makes sense), cached"""
        if self._in_git is None:
            # in a work tree, and not ignored by it (a local cache inside a repo's ignored data/)
            cache = os.path.abspath(self.local_cache)
            try:
                inside = subprocess.run(
                    ["git", "-C", cache, "rev-parse", "--is-inside-work-tree"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                ignored = subprocess.run(
                    ["git", "-C", cache, "check-ignore", "-q", os.path.join(cache, JOBS)],
                    capture_output=True,
                    timeout=10,
                )
                self._in_git = inside.returncode == 0 and inside.stdout.strip() == "true" and ignored.returncode != 0
            except (OSError, subprocess.SubprocessError):
                self._in_git = False
        return self._in_git

    def _marks(self, jr_job_id):
        job = JobInfo(jr_job_id, self.job_dir(jr_job_id))
        return {
            "jr_job_id": jr_job_id,
            "important": os.path.exists(os.path.join(job.path, "meta", IMPORTANT_FILE)),
            "groups": read_groups(job),
            "all_groups": self.state.job_groups(),
            "git": self._local_cache_in_git(),
        }

    def job_marks(self, jr_job_id):
        """Whether a job is important, its groups, every group known, and whether it can be committed"""
        if not _SAFE_ID.fullmatch(jr_job_id or "") or not os.path.isdir(self.job_dir(jr_job_id)):
            return {"error": f"No job {jr_job_id}"}, 404
        return self._marks(jr_job_id)

    def job_set_marks(self, jr_job_id, body=None):
        """Mark a job important or not (`important`), set its groups (`groups`: existing or new
        names, groups/<group>/<job id>); a field left out is kept"""
        if not _SAFE_ID.fullmatch(jr_job_id or "") or not os.path.isdir(self.job_dir(jr_job_id)):
            return {"error": f"No job {jr_job_id}"}, 404
        body = body or {}
        meta = os.path.join(self.job_dir(jr_job_id), "meta")
        groups = body.get("groups")
        if groups is not None:
            if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
                return {"error": "groups: a list of names"}, 400
            names = []
            for raw in groups:
                name = safe_segment(raw)
                if not name or len(name) > 100:
                    return {"error": f"Invalid group name: {raw!r}"}, 400
                if name not in names:
                    names.append(name)
        try:
            os.makedirs(meta, exist_ok=True)
            if "important" in body:
                flag = os.path.join(meta, IMPORTANT_FILE)
                if body["important"]:
                    with open(flag, "w") as fp:
                        fp.write(f"{time.time()}\n")
                elif os.path.exists(flag):
                    os.unlink(flag)
            if groups is not None:
                path = os.path.join(meta, GROUPS_FILE)
                if names:
                    with open(path, "w") as fp:
                        fp.write("".join(f"{n}\n" for n in names))
                elif os.path.exists(path):
                    os.unlink(path)
        except OSError as e:
            return {"error": f"Cannot write the marks of {jr_job_id}: {e}"}, 500
        # the index row and the groups/ links follow
        self.index_job(jr_job_id)
        return self._marks(jr_job_id)

    def job_groups_list(self):
        """The manual groups and their number of jobs"""
        self.ensure_index()
        return [{"name": name, "jobs": count} for name, count in self.state.job_groups().items()]

    #
    # Routes: data files of the artifact folders, for plots (see bujang.instrumentation.reader)
    #
    def _data_files(self, jr_job_id):
        job_dir, roots = self._artifact_roots(jr_job_id)
        return D.list_files(job_dir, roots, MAX_ARTIFACTS, self.data_processors)

    def live_data(self) -> live_data.LiveData | None:
        """The tail reader of the data files when the data_tail_reader setting is on (followed at each call: the
        settings page turns it on and off without a restart), else None"""
        if not self.config.data_tail_reader:
            self._live_data = None
            return None
        max_rows = int(self.config.data_tail_max_rows or live_data.MAX_ROWS)
        if self._live_data is None or self._live_data.max_rows != max_rows:
            self._live_data = live_data.LiveData(max_rows=max_rows)
        return self._live_data

    def _file_schema(self, path: str) -> dict:
        processor = D.processor_for(path, self.data_processors)
        live = self.live_data()
        if live is not None and processor is not None and live_data.tails(processor):
            return live.schema(path, processor)
        return self.data_schemas.get(path, processor)

    def _rows_options(self, order, limit=None) -> dict | None:
        """The `latest` and `read` arguments of D.rows for `order` (latest, first, None: the data_rows_latest
        setting); None when `order` is not one of them"""
        if order in (None, ""):
            latest = bool(self.config.data_rows_latest)
        elif order in ("latest", "first"):
            latest = order == "latest"
        else:
            return None
        live = self.live_data()
        read = None
        if live is not None:
            # the rows in memory are the last ones of each file: the first ones, or more of them, read the file
            enough = latest and int(limit or D.files.DEFAULT_ROWS) <= live.max_file_rows
            read = functools.partial(live.read, complete=not enough)
        return {"latest": latest, "read": read}

    def data_list(self, jr_job_id):
        """The data files of the artifact folders of a job, with their schema: events, fields (cached)"""
        if not _SAFE_ID.fullmatch(jr_job_id or ""):
            return {"error": "Invalid job id"}, 400
        self._refresh_artifacts(jr_job_id)
        return self._data_schema(jr_job_id)

    def _data_schema(self, jr_job_id) -> dict:
        files = []
        for rel, path in self._data_files(jr_job_id):
            try:
                stat = os.stat(path)
                schema = self._file_schema(path)
            except Exception as err:
                log.debug("data schema of %s failed", path, exc_info=True)
                files.append({"path": rel, "error": str(err)})
                continue
            files.append({"path": rel, "size": stat.st_size, "mtime": stat.st_mtime, **schema})
        return {
            "jr_job_id": jr_job_id,
            "folders": [name for name, _ in self._artifact_roots(jr_job_id)[1]],
            "files": files,
            "truncated": len(files) >= MAX_ARTIFACTS,
        }

    def data_rows(
        self, jr_job_id, files=None, event=None, fields=None, limit=None, require=None, role=None, order=None
    ):
        """The rows of the data files of a job as a JSON array (a Vega-Lite / Altair data url).

        `files`: comma separated paths or glob patterns (relative to the job folder, all files when
        absent); `event`: comma separated events to keep; `role`: comma separated roles to keep
        (metric, log, other: `log` for the log view); `fields`: comma separated dotted fields to
        keep; `require`: comma separated dotted fields a row must have; `limit`: the number of rows
        (default 50000); `order`: "latest" (the last `limit` rows) or "first", the data_rows_latest setting when
        absent. Each row has `_file` and `_name`.
        """
        if not _SAFE_ID.fullmatch(jr_job_id or ""):
            return {"error": "Invalid job id"}, 400
        try:
            limit = int(limit) if limit else None
        except ValueError:
            return {"error": "Invalid limit"}, 400
        options = self._rows_options(order, limit)
        if options is None:
            return {"error": "Invalid order (latest or first)"}, 400
        selected = D.select(self._data_files(jr_job_id), files)
        return D.rows(
            selected,
            events=event,
            fields=fields,
            limit=limit,
            require=require,
            roles=role,
            processors=self.data_processors,
            **options,
        )

    #
    # Routes: layout of the Overview tab (see overview)
    #
    def overview_layout(self, jr_job_id):
        """The layout of a job's Overview tab: {"layout", "source": {"kind", "name"}, "keys"}. `source`:
        where it comes from (experiment, script, file, plugin, setting, default); `layouts`: the
        others it can be shown with; `blocks`: the charts of the built-in layout; `keys`: the experiment
        and script a layout can be saved for (POST /overview/layouts)"""
        if not _SAFE_ID.fullmatch(jr_job_id or ""):
            return {"error": "Invalid job id"}, 400
        folder = self.job_dir(jr_job_id)
        if not os.path.isdir(folder):
            return {"error": f"Job {jr_job_id} not found"}, 404
        data = self._data_schema(jr_job_id)
        found = overview.resolve(
            JobInfo(jr_job_id, folder),
            data,
            self.state.overview_layout,
            plugins=self.config_sources.plugins,
            setting=self.config.overview_layout,
            folders=self._user_config_folders(),
        )
        # the charts a layout can be given
        return {**found, "blocks": overview.default_blocks(data)}

    def _user_config_folders(self) -> list[str]:
        """The user's config folders, highest priority first"""
        folders = [s.path for s in self.config_sources.sources if s.kind == "user" and s.path]
        folders = [f for f in reversed(folders) if os.path.isdir(f)]
        if self.config.user_config_dir:
            folders.append(os.path.expanduser(self.config.user_config_dir))
        return folders

    def overview_layouts(self):
        """The layouts saved for an experiment or a script"""
        return self.state.overview_layouts()

    def overview_layouts_save(self, body):
        """Save the layout of an experiment or a script: {"scope", "key", "layout"}; `layout` null
        removes it (the next source of the job's layout is used)"""
        if not isinstance(body, dict):
            return {"error": 'expected {"scope", "key", "layout"}'}, 400
        try:
            scope, key = overview.validate_key(body.get("scope"), body.get("key"))
            layout = (None if body.get("layout") is None else
                      overview.validate(body["layout"], collection=scope in overview.COLLECTIONS))
        except ValueError as exc:
            return {"error": str(exc)}, 400
        if scope == "projects":
            # a project's: in its repository, versioned with its code
            path = self._project_layout_file(key)
            if path is None:
                return {"error": f"Unknown project {key!r}"}, 404
            if layout is None:
                if os.path.exists(path):
                    os.unlink(path)
            else:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as fp:
                    yaml.safe_dump(layout, fp, sort_keys=False)
        else:
            self.state.save_overview_layout(scope, key, layout)
        return {"success": True, "scope": scope, "key": key, "removed": layout is None}

    #
    # Overview of a collection: the jobs of an experiment, a group, a project compared
    #
    def _project_layout_file(self, name) -> str | None:
        folder = self.projects.folder_of(name)
        return os.path.join(folder, overview.LAYOUTS, "overview.yaml") if folder else None

    def _dashboards_file(self) -> str:
        return os.path.join(self.local_folder(), "dashboards.json")

    def _load_dashboards(self) -> dict[str, dict]:
        path = self._dashboards_file()
        if not os.path.isfile(path):
            return {}
        try:
            with open(path, encoding="utf-8") as fp:
                raw = json.load(fp)
            if isinstance(raw, dict):
                return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict)}
        except (OSError, ValueError) as exc:
            log.warning("bujang: cannot read %s: %s", path, exc)
        return {}

    def _save_dashboards(self, items: dict[str, dict]) -> None:
        path = self._dashboards_file()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(items, fp, indent=2, sort_keys=True)
        os.replace(tmp, path)

    def _match_dashboard_rows(self, dash: dict) -> list[dict]:
        """Return non-pipeline job index rows matched by a dashboard's manual `jobs` list and/or `glob` pattern."""
        self.ensure_index()
        all_rows = [r for r in self.state.jobs(kind=None) if r["kind"] != PIPELINE_KIND]
        manual = {str(j).strip() for j in (dash.get("jobs") or []) if str(j).strip()}
        raw_glob = str(dash.get("glob") or "").strip()
        parts = [p.strip() for p in raw_glob.split(",") if p.strip()]
        positive = [p.lower() for p in parts if not p.startswith("!")]
        negative = [p[1:].lower() for p in parts if p.startswith("!") and len(p) > 1]

        matched: list[dict] = []
        for r in all_rows:
            jr = r["jr_job_id"]
            if jr in manual:
                matched.append(r)
                continue
            if not positive and not negative:
                continue
            info = r.get("info") or {}
            candidates = [
                jr.lower(),
                str(r.get("label") or "").lower(),
                str(info.get("name") or "").lower(),
                *[str(g).lower() for g in (r.get("groups") or [])],
            ]
            pos_ok = not positive or any(fnmatch.fnmatchcase(c, pat) for pat in positive for c in candidates if c)
            neg_ok = all(not fnmatch.fnmatchcase(c, pat) for pat in negative for c in candidates if c)
            if pos_ok and neg_ok:
                matched.append(r)

        matched.sort(key=lambda r: r.get("created") or 0, reverse=True)
        return matched[:MAX_COLLECTION_JOBS]

    def _dashboard_summary(self, dash: dict) -> dict:
        rows = self._match_dashboard_rows(dash)
        return {
            "id": dash["id"],
            "name": dash.get("name") or dash["id"],
            "description": dash.get("description") or "",
            "glob": dash.get("glob") or "",
            "jobs": list(dash.get("jobs") or []),
            "created": dash.get("created"),
            "updated": dash.get("updated"),
            "matched_count": len(rows),
            "matched_jobs": [
                {
                    "jr_job_id": r["jr_job_id"],
                    "slurm_id": r.get("slurm_id") or "-",
                    "name": (r.get("info") or {}).get("name") or r["jr_job_id"],
                    "label": r.get("label") or "",
                    "state": self._job_state(r),
                    "created": r.get("created"),
                }
                for r in rows
            ],
        }

    def dashboards_list(self):
        """GET /dashboards: list all saved custom dashboards with their matched job counts."""
        items = self._load_dashboards()
        out = [self._dashboard_summary(d) for d in items.values()]
        out.sort(key=lambda d: d.get("updated") or d.get("created") or 0, reverse=True)
        return {"dashboards": out}

    def dashboard_get(self, dashboard_id: str):
        """GET /dashboards/<id>: return one custom dashboard and its matched jobs."""
        items = self._load_dashboards()
        dash = items.get(dashboard_id)
        if dash is None:
            raise BujangError(404, {"error": f"no dashboard {dashboard_id}"})
        return self._dashboard_summary(dash)

    def dashboard_save(self, body: dict):
        """POST /dashboards: create or update a custom dashboard ({id?, name, description?, glob?, jobs?})."""
        if not isinstance(body, dict):
            raise BujangError(400, {"error": "expected a JSON object"})
        name = str(body.get("name") or "").strip()
        raw_id = str(body.get("id") or "").strip()
        if not name and not raw_id:
            raise BujangError(400, {"error": "dashboard name is required"})
        slug_src = raw_id or name
        dash_id = re.sub(r"[^a-zA-Z0-9._-]+", "-", slug_src).strip("-._").lower()[:80]
        if not dash_id:
            raise BujangError(400, {"error": "invalid dashboard id"})

        items = self._load_dashboards()
        existing = items.get(dash_id)
        now = time.time()
        jobs_list = body.get("jobs")
        if jobs_list is None:
            jobs_clean = list(existing.get("jobs") or []) if existing else []
        elif isinstance(jobs_list, list):
            jobs_clean = list(dict.fromkeys(str(j).strip() for j in jobs_list if str(j).strip()))
        else:
            raise BujangError(400, {"error": "jobs must be a list of job IDs"})

        dash = {
            "id": dash_id,
            "name": name or (existing.get("name") if existing else dash_id),
            "description": str(body.get("description") or "").strip(),
            "glob": str(body.get("glob") or "").strip(),
            "jobs": jobs_clean,
            "created": existing.get("created", now) if existing else now,
            "updated": now,
        }
        items[dash_id] = dash
        self._save_dashboards(items)
        return self._dashboard_summary(dash)

    def dashboard_delete(self, dashboard_id: str):
        """DELETE /dashboards/<id>: delete a custom dashboard and any saved layout for it."""
        items = self._load_dashboards()
        if dashboard_id not in items:
            raise BujangError(404, {"error": f"no dashboard {dashboard_id}"})
        del items[dashboard_id]
        self._save_dashboards(items)
        try:
            self.state.delete_overview_layout("dashboards", dashboard_id)
        except Exception:
            pass
        return {"deleted": dashboard_id}

    def _collection_jobs(self, organizer, value) -> list[dict]:
        """The index rows of the jobs of <organizer>/<value> (not the pipeline runs: their steps), the most
        recent MAX_COLLECTION_JOBS"""
        if organizer == "dashboards":
            items = self._load_dashboards()
            dash = items.get(value)
            if dash is None:
                raise BujangError(404, {"error": f"no dashboard {value}"})
            return self._match_dashboard_rows(dash)
        if organizer not in overview.COLLECTIONS or organizer not in {o.name for o in self.organizers}:
            raise BujangError(404, {"error": f"no collection {organizer}"})
        self.ensure_index()
        ids = next((g["jobs"] for g in self.state.groups(organizer) if g["value"] == value), None)
        if ids is None:
            raise BujangError(404, {"error": f"no {organizer} {value}"})
        rows = [r for r in self.state.jobs(kind=None, ids=ids) if r["kind"] != PIPELINE_KIND]
        rows.sort(key=lambda r: r.get("created") or 0, reverse=True)
        return rows[:MAX_COLLECTION_JOBS]

    @staticmethod
    def _job_state(row) -> str:
        acc = row.get("acc") or {}
        info = row.get("info") or {}
        for state in ((acc.get("state") or {}).get("current"), info.get("job_state")):
            if isinstance(state, list) and state:
                return str(state[0])
            if isinstance(state, str) and state:
                return state
        return "UNKNOWN"

    @staticmethod
    def _job_arguments(folder) -> dict:
        try:
            with open(os.path.join(folder, ARGUMENTS_FILE)) as fp:
                args = json.load(fp)
            return {str(k): v for k, v in args.items()} if isinstance(args, dict) else {}
        except (OSError, ValueError):
            return {}

    def collection_data(self, organizer, value):
        """GET /collections/<organizer>/<value>/data: the data files of its jobs (as GET /jobs/<jr>/data,
        each under "<job id>/"), and `jobs`: their id, label, state and script arguments"""
        rows = self._collection_jobs(organizer, value)
        files, jobs, folders = [], [], set()
        for row in rows:
            jr = row["jr_job_id"]
            args = self._job_arguments(row["folder"])
            jobs.append({"jr_job_id": jr, "label": row.get("label"), "state": self._job_state(row),
                         "settled": bool(row.get("settled")), "cluster": row.get("cluster"),
                         "created": row.get("created"), "args": args})  # fmt: skip
            schema = self._data_schema(jr)
            folders.update(schema["folders"])
            # the fields every row gets: the job, its label, its arguments (to compare the jobs)
            extra = [{"name": "_job", "type": "string", "count": 0}, {"name": "_label", "type": "string", "count": 0}]
            extra += [{"name": f"args.{k}", "type": "string", "count": 0} for k in sorted(args)]
            for f in schema["files"]:
                events = [{**e, "fields": [*e.get("fields", []), *extra]} for e in f.get("events") or []]
                files.append({**f, "path": f"{jr}/{f['path']}", "events": events})
        return {
            "jr_job_id": f"@{organizer}/{value}",
            "folders": sorted(folders),
            "files": files,
            "jobs": jobs,
            "truncated": len(rows) >= MAX_COLLECTION_JOBS,
        }

    def collection_rows(
        self, organizer, value, files=None, event=None, fields=None, limit=None, require=None, role=None, order=None
    ):
        """GET /collections/<organizer>/<value>/data/rows: the rows of the data files of its jobs (as GET
        /jobs/<jr>/data/rows, `files` as "<job id>/<path>"), each with `_job`, `_label` and `args`.

        Kept in <local_cache>/.cache/dashboard/ (bujang.server.plotcache, the dashboard_cache setting): a
        stale answer comes at once, with the header X-Bujang-Cache: stale, while the new one is built."""
        try:
            limit = int(limit) if limit else None
        except ValueError:
            return {"error": "Invalid limit"}, 400
        options = self._rows_options(order, limit)
        if options is None:
            return {"error": "Invalid order (latest or first)"}, 400
        query = {"files": files, "event": event, "fields": fields, "limit": limit, "require": require,
                 "role": role, "latest": options["latest"]}  # fmt: skip
        if not self.config.dashboard_cache:
            info, every, _ = self._collection_inputs(organizer, value)
            return self._collection_rows_of(info, every, query)
        key = PC.make_key(organizer, value, query)
        _, _, current = self._collection_inputs(organizer, value)
        path, fresh = self.plot_cache.lookup(key, current)

        def build():
            return self._plot_cache_build(key, organizer, value, query)

        if path is not None and fresh:
            state = "hit"
        elif path is not None:
            self.plot_cache.refresh_later(key, build)
            state = "stale"
        else:
            path, state = self.plot_cache.build(key, build), "miss"
        return StaticFile(path, "application/json", {PC.HEADER: state})

    def _collection_inputs(self, organizer, value, fresh: bool = False):
        """({job id: (label, arguments)}, [(<job id>/<path>, path)] of its data files, their fingerprint) of a
        collection; kept COLLECTION_INPUTS_TTL seconds unless `fresh`"""
        memo = (organizer, value)
        found = None if fresh else self._collection_inputs_memo.get(memo)
        if found is None:
            rows = self._collection_jobs(organizer, value)
            info = {r["jr_job_id"]: (r.get("label"), self._job_arguments(r["folder"])) for r in rows}
            every = [(f"{jr}/{rel}", path) for jr in info for rel, path in self._data_files(jr)]
            found = (info, every, PC.fingerprint(info, every))
            self._collection_inputs_memo.set(memo, found)
        return found

    def _collection_rows_of(self, info, every, query) -> list[dict]:
        """The rows of a collection's data files `every` for `query` (collection_rows' arguments)"""
        options = self._rows_options("latest" if query["latest"] else "first", query["limit"])

        # the fields added here are not in the files
        def of_files(names):
            kept = [n for n in (names or "").split(",") if n.strip() and not n.startswith(("_job", "_label", "args."))]
            return ",".join(kept) or None

        out = D.rows(
            D.select(every, query["files"]),
            events=query["event"],
            fields=of_files(query["fields"]) if query["fields"] else None,
            limit=query["limit"],
            require=of_files(query["require"]),
            roles=query["role"],
            processors=self.data_processors,
            **options,
        )
        for row in out:
            jr = str(row.get("_file") or "").split("/", 1)[0]
            label, args = info.get(jr, (None, {}))
            row["_job"], row["_label"], row["args"] = jr, label or jr, args
        return out

    def _plot_cache_build(self, key, organizer, value, query) -> str:
        """Read the rows of `query` and keep them under `key`; their path. The fingerprint is taken before
        the files are read: a file that changes meanwhile makes the entry stale, never wrongly fresh."""
        info, every, current = self._collection_inputs(organizer, value, fresh=True)
        rows = self._collection_rows_of(info, every, query)
        meta = {"organizer": organizer, "value": value, "query": query, "fingerprint": current}
        return self.plot_cache.store(key, meta, rows)

    def _periodic_plot_cache(self, task, forced):
        """The `dashboard cache` task: rebuild the stale entries used in the last day, remove those not used
        for dashboard_cache_days"""
        removed = self.plot_cache.prune(float(self.config.dashboard_cache_days or 7) * 86400)
        rebuilt, now = 0, time.time()
        # 0: the pages rebuild what they ask for, this task only removes
        warm = self.plot_cache.entries() if self.config.dashboard_cache_interval else []
        for key, meta, used in warm:
            organizer, value, query = meta.get("organizer"), meta.get("value"), meta.get("query")
            if now - used > PLOT_CACHE_WARM or not isinstance(query, dict) or self.plot_cache.busy(key):
                continue
            try:
                _, _, current = self._collection_inputs(organizer, value, fresh=True)
                if current == meta.get("fingerprint"):
                    continue
                self.plot_cache.build(key, functools.partial(self._plot_cache_build, key, organizer, value, query))
                rebuilt += 1
            except BujangError:
                # the collection is gone (a dashboard deleted, an experiment emptied)
                self.plot_cache.remove(key)
                removed += 1
            except Exception as exc:
                log.warning("bujang: rebuilding the cached rows of %s/%s failed: %s", organizer, value, exc)
        task.discard = not (rebuilt or removed)
        return {"rebuilt": rebuilt, "removed": removed}

    def collection_overview_layout(self, organizer, value):
        """GET /collections/<organizer>/<value>/overview/layout: the layout saved for it (a project's: in its
        repository), else the built-in comparison; the shape of GET /jobs/<jr>/overview/layout"""
        data = self.collection_data(organizer, value)
        if organizer == "projects":
            path = self._project_layout_file(value)
            saved = None
            if path and os.path.isfile(path):
                try:
                    with open(path) as fp:
                        saved = yaml.safe_load(fp)
                except (OSError, yaml.YAMLError) as exc:
                    log.warning("bujang: cannot read %s: %s", path, exc)
        else:
            saved = self.state.overview_layout(organizer, value)
        return overview.resolve_collection(organizer, value, data, saved)

    def _collection_note_file(self, organizer, value) -> str | None:
        """Where the Markdown note of (organizer, value) lives, None for an unknown project.

        A project's goes in its own repository, versioned with the code it describes, which is
        the rule its Overview layout already follows. Every other scope's goes in the local
        cache next to dashboards.json.
        """
        if organizer == "projects":
            folder = self.projects.folder_of(value)
            return os.path.join(folder, notes_md.PROJECT_NOTE) if folder else None
        return notes_md.path_for(self.local_folder(), organizer, value)

    def collection_notes(self, organizer, value):
        """GET /collections/<organizer>/<value>/notes: the Markdown note written for it, if any"""
        try:
            organizer, value = overview.validate_key(organizer, value)
        except ValueError as exc:
            return {"error": str(exc)}, 400
        if organizer not in overview.COLLECTIONS:
            return {"error": f"scope: one of {', '.join(overview.COLLECTIONS)}"}, 400
        path = self._collection_note_file(organizer, value)
        if path is None:
            return {"error": f"Unknown project {value!r}"}, 404
        text = notes_md.read(path)
        return {
            "organizer": organizer,
            "value": value,
            "markdown": text,
            "path": path if text is not None else None,
            "updated": os.path.getmtime(path) if text is not None else None,
        }

    def collection_notes_save(self, organizer, value, body):
        """POST /collections/<organizer>/<value>/notes: {"markdown"}; blank or null removes it"""
        if not isinstance(body, dict):
            return {"error": 'expected {"markdown"}'}, 400
        try:
            organizer, value = overview.validate_key(organizer, value)
            if organizer not in overview.COLLECTIONS:
                raise ValueError(f"scope: one of {', '.join(overview.COLLECTIONS)}")
            text = notes_md.validate(body.get("markdown"))
        except ValueError as exc:
            return {"error": str(exc)}, 400
        path = self._collection_note_file(organizer, value)
        if path is None:
            return {"error": f"Unknown project {value!r}"}, 404
        try:
            kept = notes_md.write(path, text)
        except OSError as exc:
            return {"error": f"cannot write {path}: {exc}"}, 500
        return {"success": True, "organizer": organizer, "value": value,
                "path": path, "removed": not kept}

    #
    # Routes: organizers
    #
    #
    # Routes: janitor
    #
    def janitor_overview(self):
        return self.janitor.overview()

    def janitor_history(self, name=None, kind=None, cluster=None, status=None, since=None, limit=None):
        try:
            return {"runs": self.janitor.history(name, kind, cluster, status, since, limit)}
        except ValueError as e:
            raise BujangError(400, {"error": str(e)}) from None

    def janitor_timeline(self, hours=None):
        try:
            return self.janitor.timeline(hours)
        except ValueError as e:
            raise BujangError(400, {"error": str(e)}) from None

    def janitor_cleanup(self):
        return self.janitor.cleanup_preview()

    def janitor_archive(self, body=None):
        """POST /janitor/archive {organizer, value?, dry_run (default true)}"""
        body = body or {}
        try:
            return self.janitor.archive(
                str(body.get("organizer") or ""),
                body.get("value") or None,
                dry_run=body.get("dry_run", True) is not False,
            )
        except (ValueError, RuntimeError) as e:
            raise BujangError(400, {"error": str(e)}) from None

    def janitor_remove_stale(self, body=None):
        """POST /janitor/remove-stale {older_than_days (7), dry_run (default true)}"""
        body = body or {}
        try:
            return self.janitor.remove_stale(
                body.get("older_than_days", 7), dry_run=body.get("dry_run", True) is not False
            )
        except (ValueError, TypeError) as e:
            raise BujangError(400, {"error": str(e)}) from None

    def janitor_prune(self):
        return {"removed": self.janitor.prune()}

    #
    # Projects: registered code repositories, their jobs linked into them
    #
    def projects_list(self):
        """GET /projects: the registered projects, their folder in the repository, their jobs"""
        self.ensure_index()
        groups = {g["value"]: g["jobs"] for g in self.state.groups("projects")}
        projects = self.projects.info(groups)
        templates, pipelines = self.templates.list_templates(), self.templates.list_pipelines()
        profiles = self.project_profiles([p["name"] for p in projects])
        for project in projects:
            prefix = project["name"] + ":"
            project["templates"] = [t for t in templates if t.startswith(prefix)]
            project["pipelines"] = [p for p in pipelines if p.startswith(prefix)]
            project["profiles"] = [p["name"] for p in profiles if p.get("project") == project["name"]]
        return {
            "projects": projects,
            "default_folder": self.projects.default_folder,
            "enabled": self._projects_source() is not None,
            "writable": self.settings_writable,
            "argument": self.config.project_argument,
        }

    def projects_register(self, body=None, request=None):
        """POST /projects {name, path, folder?}: register a repository (or change its path / folder)"""
        self.settings.require_writable(request)
        body = body or {}
        try:
            project = self.projects.register(body.get("name"), body.get("path"), body.get("folder"))
        except ValueError as e:
            raise BujangError(400, {"error": str(e)}) from None
        # its jobs' experiments and groups move into the project folder
        self.organize_jobs()
        return {"project": project, "sync": self.projects.mirror([project["name"]]).get(project["name"])}

    def projects_remove(self, name):
        """DELETE /projects/<name>: forget a project, its links leave the repository (a DELETE is never
        sent cross-site without a CORS preflight: no content type check)"""
        self.settings.require_writable()
        try:
            out = self.projects.remove(name)
        except KeyError:
            raise BujangError(404, {"error": f"no project {name}"}) from None
        # its jobs' experiments and groups come back into the local cache
        self.organize_jobs()
        return out

    def projects_sync(self, body=None):
        """POST /projects/sync {name?}: relink the jobs into the repositories now"""
        name = (body or {}).get("name")
        return self.projects.mirror([name] if name else None)

    def organizer_values(self, name, search=None, sort=None, offset=None, limit=None):
        """GET /organizers/<name>/values?search=&sort=last|name|jobs&offset=&limit=: a page of the values
        of an organizer (experiments, groups) with their job count and last activity"""
        if name not in {o.name for o in self.organizers}:
            raise BujangError(404, {"error": f"no organizer {name}"})
        try:
            offset, limit = int(offset or 0), int(limit or 25)
        except ValueError:
            raise BujangError(400, {"error": "offset and limit: integers"}) from None
        self.ensure_index()
        out = self.state.organizer_values(name, search or None, sort or "last", offset, limit)
        return {"organizer": name, "offset": offset, "limit": limit, **out}

    def organizers_list(self):
        """Per organizer, its values (cluster, experiment, ...) and the job ids under each: to filter jobs"""
        try:
            # a new index links its jobs first
            self.ensure_index()
            return self.organize.groups()
        except Exception as e:
            log.exception("bujang: reading the organizer folders failed")
            return {"error": f"Failed to read the organizer folders: {e}"}, 500

    #
    # Routes: update (bujang.server.update)
    #
    def update_check(self, force=None):
        """Running and latest version on PyPI (cached a day), and whether this server can update itself"""
        return self.updates.check(force)

    def update_install(self, request: RequestInfo | None = None):
        """Upgrade bujang with the installer that installed it, then restart `bujang serve` (403 when read-only)"""
        return self.updates.upgrade(request)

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
            try:
                N.check_pipeline_name(pipeline_name)
                description = data.get("description")
                if description is not None and (not isinstance(description, str) or len(description) > 5000):
                    raise ValueError("description: text, 5000 characters at most")
                N.check_pipeline(data.get("definition"))
            except ValueError as e:
                return {"error": str(e)}, 400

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

    def scheduler_for_pipelines(self, scope=None) -> Scheduler:
        """`scope`: the project whose scripts and profiles a bare name of the pipeline finds first"""
        return _JobRunnerScheduler(self, scope)

    def _persist_pipeline_run(self, pipeline):
        """Write the run file and link every step of the pipeline to its job folder (best effort)"""
        run = pipeline.__json__()
        # the saved pipeline it was started from (/pipeline/run/<name>), to list the runs of a pipeline
        if getattr(pipeline, "template", None):
            run["template"] = pipeline.template
        run_dir = f"{PIPELINE_RUNS}/{pipeline.job_id}"
        steps = pipeline.step_links()

        # Locally: the run is a job folder, its steps link to theirs
        local_run = self.run_folder(pipeline.job_id)
        os.makedirs(local_run, exist_ok=True)
        with open(os.path.join(local_run, "pipeline.json"), "w") as fp:
            json.dump(run, fp, indent=2)
        write_run_meta(local_run, steps[0][1].cluster if steps else None)

        for path, job in steps:
            try:
                ctx = self.clusters[job.cluster]
                link = os.path.join(local_run, *path)
                target = os.path.join(self._cluster_jobs_folder(ctx), job.job_id)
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

        self._organize_job(pipeline.job_id)
        self._tag_run_steps(pipeline.job_id)
        return run

    def _tag_run_steps(self, run_id):
        """The steps of a run started by an agent are tagged like the jobs it submits (best effort).

        The run is tagged once /pipeline/run replied, its steps are submitted in a thread: whichever of
        the two ends last tags them.
        """
        try:
            run_dir = self.run_folder(run_id)
            tag = read_tag(run_dir)
            if not tag:
                return
            with open(os.path.join(run_dir, "pipeline.json")) as fp:
                run = json.load(fp)
        except (OSError, ValueError):
            return
        for step in _run_steps(run.get("definition") or {}):
            jr_job_id, cluster = step.get("job_id"), self.clusters.get(step.get("cluster"))
            if not jr_job_id or cluster is None:
                continue
            try:
                job_dir = safe_path(self._cluster_jobs_folder(cluster), jr_job_id)
                path = os.path.join(job_dir, "meta", "agent.json")
                if os.path.exists(path):
                    continue
                write_json(path, {**tag, "job_id": step.get("slurm_jobid"), "run_id": run_id})
                self.index_job(jr_job_id)
            except Exception:
                traceback.print_exc()

    def run_folder(self, run_id):
        """jobs/<run id>: the local folder of a pipeline run"""
        return safe_path(self.jobs_folder, run_id)

    def _submit_pipeline(self, pipeline):
        entry = self._pipeline_submissions[pipeline.job_id]
        try:
            # Submit the jobs, slurm ones first, ssh steps once their held jobs are known
            pipeline.schedule(self.scheduler_for_pipelines(getattr(pipeline, "scope", None) or pipeline.project))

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
            # nothing runs: no run folder (the failure stays in the list until a restart)
            shutil.rmtree(self.run_folder(pipeline.job_id), ignore_errors=True)

    def run_pipeline_definition(
        self, definition, context=None, wait=False, template=None, experiment=None, project=None, scope=None
    ):
        """Start a pipeline run in a thread; returns the response of /pipeline/run

        `template`: the name of the saved pipeline it comes from (kept with the run)
        `experiment`: the experiment of the run and of its jobs (experiments/<experiment>/)
        `project`: the registered project of the run and of its jobs (projects/<project>/, its repository)
        `scope`: the project whose scripts and profiles a bare name finds first (default: `project`)
        """
        try:
            _check_experiment(experiment)
            self._check_project(project)
            N.check_pipeline(definition)
        except ValueError as e:
            return {"error": str(e)}, 400
        # context: reserved for values shared by the jobs of the run
        try:
            pipeline = JobNode.from_json(definition)
            if not isinstance(pipeline, Pipeline):
                pipeline = Pipeline(definition.get("name", "pipeline"), pipeline)

            # the run id names its folders: [A-Za-z0-9._-] whatever the pipeline is called
            pipeline.job_id = S.generate_unique_job_name({"job_name": N.id_part(pipeline.name, "pipeline")})
            pipeline.template = template
            pipeline.experiment = experiment or None
            pipeline.project = project or None
            pipeline.scope = scope or pipeline.project
        except Exception as e:
            traceback.print_exc()
            return {"error": f"Invalid pipeline: {str(e)}"}, 400

        # a step script with a repeated `# {START}` / `# {END}` would fail in the background
        root = definition.get("definition", definition) if definition.get("type") == "pipeline" else definition
        for step in _run_steps(root):
            try:
                text = self.templates.read_template(step.get("script"), scope=pipeline.scope)
            except Exception:
                continue  # reported by the submission
            try:
                S.check_placeholders(text)
            except S.PlaceholderError as e:
                return {"error": f"{step.get('script')}: {e}"}, 400

        # the run folder exists from the start (an agent tags it while it is being submitted)
        write_run_meta(self.run_folder(pipeline.job_id))
        self._save_experiment(os.path.join(self.run_folder(pipeline.job_id), "meta"), pipeline.experiment)
        self._save_project(os.path.join(self.run_folder(pipeline.job_id), "meta"), pipeline.project)
        self._pipeline_submissions[pipeline.job_id] = {
            "status": "submitting",
            "error": None,
            "name": pipeline.name,
            "template": template,
            "started": time.time(),
        }
        # the agent scope of the request goes with it (an agent's steps use the listed secrets only)
        thread = threading.Thread(
            target=contextvars.copy_context().run, args=(self._submit_pipeline, pipeline), daemon=True
        )
        thread.start()
        if wait:
            thread.join()

        # Returns right away, the progress is at /pipeline/runs/<run_id>
        return {
            "success": True,
            "run_id": pipeline.job_id,
            "name": pipeline.name,
            "template": template,
            "experiment": pipeline.experiment,
            "project": pipeline.project,
        }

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
                        local_state = os.path.join(self._cluster_jobs_folder(ctx), job["job_id"], "meta", "state")
                        try:
                            with open(local_state) as fp:
                                state = fp.read().strip() or "UNKNOWN"
                        except OSError:
                            state = "UNKNOWN"
                    job["state"] = state
                else:
                    job["state"] = by_slurm.get(str(job.get("slurm_jobid")), "SUBMITTED")

        overall = _overall_state([job.get("state", "UNKNOWN") for job in steps])
        return {"state": overall, "steps": steps, "log": "".join(log_parts)}

    def _local_run_states(self, runs):
        """{run_id: state} of runs from the local job index (what the background sync saw): no ssh.

        `runs` maps run_id -> definition. A run none of whose steps is in the index is left out.
        """
        steps = {run_id: _run_steps(definition) for run_id, definition in runs.items() if definition}
        ids = {job["job_id"] for jobs in steps.values() for job in jobs if job.get("job_id")}
        if not ids:
            return {}
        self.ensure_index()
        rows = {row["jr_job_id"]: row for row in self.state.jobs(kind="job", ids=ids)}
        out = {}
        for run_id, jobs in steps.items():
            states, known = [], False
            for job in jobs:
                row = rows.get(job.get("job_id"))
                state = None
                if row is not None:
                    acc, info = row["acc"] or {}, row["info"] or {}
                    state = (S.get_acc_state(acc) if isinstance(acc, dict) else None) or S.get_info_state(info)
                known = known or state is not None
                states.append(state or "UNKNOWN")
            if known:
                out[run_id] = _overall_state(states)
        return out

    def pipeline_runs(self):
        """Pipeline runs, most recent first"""
        runs = {}
        definitions = {}
        root = self.jobs_folder
        if os.path.isdir(root):
            for run_id in os.listdir(root):
                path = os.path.join(root, run_id, "pipeline.json")
                if not os.path.exists(path):
                    continue
                try:
                    with open(path) as fp:
                        data = json.load(fp)
                    name, template, experiment = data.get("name", run_id), data.get("template"), data.get("experiment")
                    clusters = _run_clusters(data.get("definition"))
                    definitions[run_id] = data.get("definition")
                except Exception:
                    name, template, experiment, clusters = run_id, None, None, []
                runs[run_id] = {
                    "run_id": run_id,
                    "name": name,
                    "template": template,
                    "experiment": experiment,
                    # the clusters its steps ran on
                    "clusters": clusters,
                    "started": os.path.getmtime(path),
                    "status": "submitted",
                    # last known state of its jobs (saved by pipeline_run_status), None when never checked
                    **self._read_run_state(run_id),
                    # started by an agent (MCP server): session, name, reason
                    "agent": read_tag(os.path.join(root, run_id)),
                }

        for run_id, entry in self._pipeline_submissions.items():
            runs[run_id] = {
                **runs.get(run_id, {}),
                "run_id": run_id,
                "name": entry["name"],
                "template": entry.get("template"),
                "started": entry["started"],
                "status": entry["status"],
                "error": entry["error"],
                "agent": read_tag(self.run_folder(run_id)),
            }

        # the state saved by the last look at a run (its page) is stale or missing for most runs: the local
        # job index has the states the background sync saw, for every run not known to be over
        unsettled = {
            run_id: definitions.get(run_id)
            for run_id, run in runs.items()
            if run.get("status") == "submitted" and run.get("state") not in ("completed", "failed")
        }
        try:
            local = self._local_run_states(unsettled)
        except Exception:
            traceback.print_exc()
            local = {}
        for run_id, state in local.items():
            runs[run_id]["state"] = state
            if state in ("completed", "failed"):
                # over: kept in the run folder, not computed again
                self._write_run_state(run_id, {"state": state})

        return sorted(runs.values(), key=lambda r: r["started"], reverse=True)

    def pipeline_run_status(self, run_id):
        """Progress of a run: submission status, state of every step, pipeline log"""
        if not _SAFE_ID.fullmatch(run_id):
            return {"error": "Invalid run id"}, 400

        entry = self._pipeline_submissions.get(run_id, {})
        status = entry.get("status", "submitted")
        response = {
            "run_id": run_id,
            "status": status,
            "error": entry.get("error"),
            "name": entry.get("name"),
            "agent": read_tag(self.run_folder(run_id)),
        }

        path = os.path.join(self.run_folder(run_id), "pipeline.json")
        if status != "submitted" or not os.path.exists(path):
            if not entry and not os.path.exists(path):
                return {"error": f"Unknown run {run_id}"}, 404
            return response

        with open(path) as fp:
            run = json.load(fp)
        response["name"] = run.get("name")
        # the definition the run was started with: the saved pipeline may have changed since
        response["definition"] = run.get("definition")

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
            progress["steps"] = [self._with_job_label(step) for step in progress["steps"]]
            self._pipeline_status_cache[run_id] = (time.time(), progress)
            self._write_run_state(run_id, progress)
            # the run folder keeps a copy of the log of the clusters
            if progress.get("log") and not progress["log"].startswith("error: "):
                try:
                    with open(os.path.join(self.run_folder(run_id), "pipeline.log"), "w") as fp:
                        fp.write(progress["log"])
                except OSError:
                    pass

        response.update(progress)
        return response

    def _with_job_label(self, step):
        """A step of a run with the resolved label of its job, `job_label` (`label` is the template of the node)"""
        try:
            with open(os.path.join(self.job_dir(step["job_id"]), "meta", LABEL_FILE)) as fp:
                label = fp.read().strip()
        except Exception:  # not submitted, no label, or no job folder here
            label = ""
        return {**step, "job_label": label} if label else step

    def _read_run_state(self, run_id):
        """{"state", "checked"} of run_state.json in the run folder: what the runs list shows"""
        try:
            with open(os.path.join(self.run_folder(run_id), "run_state.json")) as fp:
                data = json.load(fp)
            return {"state": data.get("state"), "checked": data.get("checked")}
        except (OSError, ValueError, AttributeError):
            return {"state": None, "checked": None}

    def _write_run_state(self, run_id, progress):
        """Keep the state of a run in its folder: the runs list shows it without asking the clusters"""
        state = progress.get("state")
        if not state or state == "unknown":
            return
        try:
            with open(os.path.join(self.run_folder(run_id), "run_state.json"), "w") as fp:
                json.dump({"state": state, "checked": time.time()}, fp)
        except OSError:
            pass

    def pipeline_run_template(self, name, body=None):
        context = (body or {}).get("context", {})

        path = self.templates.find_pipeline(name)
        if path is None:
            return {"error": f"Pipeline {name} not found"}, 404
        with open(path) as fp:
            definition = json.load(fp)

        experiment = (body or {}).get("experiment")
        # a pipeline of a project (<project>:<name>): its steps find the project's scripts and profiles
        # first, its jobs are tagged with the project unless another one is given
        owner = split_scope(name)[0]
        project = (body or {}).get("project") or owner
        return self.run_pipeline_definition(
            definition, context, template=name, experiment=experiment, project=project, scope=owner or project
        )

    def pipeline_run(self, body=None):
        context = body.get("context", {})
        definition = body["definition"]

        return self.run_pipeline_definition(
            definition, context, experiment=body.get("experiment"), project=body.get("project")
        )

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


# an scp / rsync argument on another host: `host:path` (not a local path with a colon in it)
# <job folder>/arguments.json: the arguments of the script (its `export NAME=value` lines), at submission
ARGUMENTS_FILE = "arguments.json"
# the jobs a collection overview (experiment, group, project) reads, the most recent first
MAX_COLLECTION_JOBS = 200
# seconds the jobs and data files of a collection are kept in memory (the panels of a page ask together)
COLLECTION_INPUTS_TTL = 5
# the periodic task of the dashboard cache (bujang.server.plotcache)
PLOT_CACHE_JOB_ID = "dashboard_cache"
# the dashboard cache task rebuilds the stale entries used this recently (seconds)
PLOT_CACHE_WARM = 86400


def _arguments_json(script: str) -> str:
    """arguments.json of a job: the arguments of its script as submitted, before the secrets are resolved
    (a secret stays `{{ secrets.NAME }}`)"""
    return json.dumps(script_arguments(script), indent=2, sort_keys=True) + "\n"


_REMOTE_ARG = re.compile(r"^[A-Za-z0-9_.@-]+:(?!//)")


class Offline(str):
    """Why a cluster was not asked (no connection): not a failure of the command"""


# a cluster that refused authentication (MFA): it waits for the user to log in again
NEEDS_LOGIN = "not connected: log in with Connect"


def _not_connected(reason: str) -> dict:
    """The result of a command that did not run: its cluster needs a login"""
    return {"success": False, "stdout": "", "stderr": reason, "returncode": -1, "timed_out": False,
            "not_connected": True}  # fmt: skip


def _task_result(task, result: dict):
    """The status of a tracked command from its result"""
    if result.get("timed_out"):
        task.fail(result.get("stderr") or "timed out", status=J.TIMEOUT)
    elif not result.get("success", result.get("returncode") == 0):
        task.fail((result.get("stderr") or "").strip()[-500:] or f"exit {result.get('returncode')}")
    task.detail["returncode"] = result.get("returncode")


_RSYNC_STATS = {
    "Total bytes sent": "bytes_sent",
    "Total bytes received": "bytes_received",
    "Number of regular files transferred": "files",
    "Total transferred file size": "transferred_size",
    "Total file size": "total_size",
}


def _rsync_stats(output: str) -> dict:
    """The numbers of `rsync --stats` ("Total bytes sent: 300,193"); {} when there are none"""
    out = {}
    for line in (output or "").splitlines():
        label, sep, value = line.partition(":")
        key = _RSYNC_STATS.get(label.strip())
        if not sep or key is None:
            continue
        number = re.match(r"\s*([\d,]+)", value)
        if number:
            out[key] = int(number.group(1).replace(",", ""))
    return out


def _rsync_changed(itemized: str) -> set[str]:
    """Job folders with changes in the output of `rsync --itemize-changes` ("<f+++++++ job/meta/x")"""
    changed = set()
    for line in (itemized or "").splitlines():
        flags, _, path = line.partition(" ")
        if len(flags) < 9 or not path or flags.startswith("*"):
            continue
        top = path.strip().split("/", 1)[0]
        if top and top not in (".", "..") and not top.startswith("."):
            changed.add(top)
    return changed


def _check_experiment(experiment):
    """An experiment name: optional, one line of text (it becomes a folder name, unsafe characters as _)"""
    if experiment is None or experiment == "":
        return
    if not isinstance(experiment, str) or not experiment.strip():
        raise ValueError("experiment: expected a non empty string")
    if len(experiment) > 200 or re.search(r"[\x00-\x1f]", experiment):
        raise ValueError("experiment: one line, 200 characters at most")


def _is_run_folder(path):
    """A pipeline run (jobs/<run id>/), not a job of a cluster"""
    try:
        with open(os.path.join(path, "meta", "kind.txt")) as fp:
            if fp.read().strip() == PIPELINE_KIND:
                return True
    except OSError:
        pass
    return os.path.exists(os.path.join(path, "pipeline.json"))


def _guess_sweep(group):
    """The sweep of a parallel group without one: the env variable every job of the group sets, each
    to another value (the first one in the order of the first job), None when there is none"""
    jobs = [job for job in group.get("jobs", []) if job.get("type") == "job"]
    if len(jobs) < 2 or len(jobs) != len(group.get("jobs", [])):
        return None
    envs = [job.get("env") or {} for job in jobs]
    for key in envs[0]:
        values = [env.get(key) for env in envs]
        if all(values) and len(set(values)) == len(values):
            return key
    return None


def _run_steps(node, sweep=None):
    """The jobs of a run (pipeline.json definition), in order.

    Under a parallel group with a `sweep` key (the nearest one wins), a job gets `sweep`: the value of
    that env variable, what tells it apart from the other jobs of the group.
    """
    if node.get("type") == "job":
        value = (node.get("env") or {}).get(sweep) if sweep else None
        return [{**node, "sweep": value, "sweep_key": sweep}] if value else [node]
    if node.get("type") == "parallel":
        sweep = node.get("sweep") or _guess_sweep(node) or sweep
    return [job for child in node.get("jobs", []) for job in _run_steps(child, sweep)]


def to_reply(result) -> Reply:
    """Handler result -> Reply"""
    status = 200
    if type(result) is tuple:
        result, status = result
    if isinstance(result, JSONFile):
        return Reply(status=status, file=result.path)
    if isinstance(result, StaticFile):
        return Reply(status=status, file=result.path, media_type=result.media_type, headers=result.headers)
    return Reply(status=status, data=result)


class _JobRunnerScheduler(Scheduler):
    """What a Pipeline needs to submit its jobs"""

    def __init__(self, bujang: Bujang, scope: str | None = None):
        self.bujang = bujang
        self.profiles = bujang.all_profiles()
        # the project of the pipeline: its scripts and profiles first for a bare name
        self.scope = scope

    def profile(self, key):
        # "<cluster>/<node>/<name>", "<cluster>/<name>" or "<name>" (first match):
        # chunk names repeat between clusters and between the node types of a cluster.
        # A project's: "<project>:<cluster>/<name>" ("<cluster>/<project>:<name>" too); in the scope of a
        # project a bare key is looked up there first
        keys = [key]
        if self.scope and ":" not in key:
            keys.insert(0, f"{self.scope}:{key}")
        for candidate in keys:
            found = self._profile(candidate)
            if found is not None:
                return found
        raise KeyError(f"Unknown profile: {key}")

    def _profile(self, key):
        project = None
        if ":" in key and "/" not in key.partition(":")[0]:
            project, _, key = key.partition(":")
        parts = key.split("/")
        name = f"{project}:{parts[-1]}" if project else parts[-1]
        cluster = parts[0] if len(parts) > 1 else None
        node = parts[1] if len(parts) > 2 else None
        for profile in self.profiles:
            if (
                profile["name"] == name
                and (cluster is None or profile["cluster"] == cluster)
                and (node is None or profile.get("node") == node)
            ):
                return profile
        return None

    def script(self, name):
        return self.bujang.templates.read_template(name, scope=self.scope)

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
