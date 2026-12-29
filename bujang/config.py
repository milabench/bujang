"""BujangConfig: every path, service and setting of a Bujang instance."""

from __future__ import annotations

import dataclasses
import json
import os
from dataclasses import dataclass, field
from typing import Any


def default_local_cache() -> str:
    """Per-user data folder: $XDG_DATA_HOME/bujang, else ~/.local/share/bujang"""
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "bujang")


def default_user_config_dir() -> str:
    """$XDG_CONFIG_HOME/bujang, else ~/.config/bujang"""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "bujang")


# The MCP server's default instructions (the `mcp_instructions` setting replaces them)
DEFAULT_MCP_INSTRUCTIONS_FILE = os.path.join(os.path.dirname(__file__), "defaults", "instructions.md")
with open(DEFAULT_MCP_INSTRUCTIONS_FILE, encoding="utf-8") as _f:
    DEFAULT_MCP_INSTRUCTIONS = _f.read().strip()


@dataclass
class BujangConfig:
    """Configuration of a :class:`bujang.Bujang` instance.

    Cluster configuration (clusters, profiles, scripts) is YAML, merged from (later wins):
    built-in defaults < plugins < ``user_config_dir``/*.yaml < ``config_paths`` < the explicit
    fields below (``clusters``, ``cluster_config``, ``profiles``, ``slurm_profiles``, ``cluster_scripts``).
    See :mod:`bujang.server.sources`.
    """

    # Local data folder: jobs/<job id>/ (the rsync target of every cluster, a pipeline run is a job too),
    # the organizer folders (clusters/, experiments/, ...: symlinks into jobs/), state.db (the job index,
    # small state, agent activity, the fake slurm of local clusters), scripts/
    local_cache: str = field(default_factory=default_local_cache)
    # Remote workdir of the clusters that do not set `remote_folder` (job folders: <workdir>/<job id>)
    workdir: str = "~/scratch/bujang"

    # Plugins to load (entry point group `bujang.plugins`): None all of them, [] none
    plugins: list[str] | None = None
    # Extra YAML files or config directories (see bujang.server.sources)
    config_paths: list[str] = field(default_factory=list)
    # Folder of the user's YAML files (*.yaml), None to ignore it
    user_config_dir: str | None = field(default_factory=default_user_config_dir)

    # Explicit cluster configuration, wins over plugins and user files
    # clusters: {name: {ssh, remote_folder, local_folder, login, login_host, proxy, internet, datamover, nodes}}
    clusters: dict | None = None
    # a clusters.yaml file ({name: spec}), `nodes` files relative to it
    cluster_config: str | None = None
    # profiles: {name: [sbatch args] | {cluster, args}}
    profiles: dict | None = None
    # profiles file, read on every use and written by /save-profile.
    # None: <local_cache>/profiles.yaml
    slurm_profiles: str | None = None
    # script folder (<dir>/<cluster>/*.sh, <dir>/<cluster>/pipeline/*.json), searched first and
    # written by /save-template and /pipeline/template/save. None: <local_cache>/scripts
    cluster_scripts: str | None = None
    # List the example scripts / pipelines (the built-in ones, and the files named *_example* of the
    # other folders) in the template and pipeline lists. Off: hidden from the lists, still found by
    # name. The saved ones (cluster_scripts) are always listed
    show_examples: bool = True
    # Jobs page: one table for the active and the persisted jobs; False: one table for each
    jobs_merged: bool = True
    # Organizers keeping <local_cache>/<name>/ views of jobs/ (bujang.organizer, bujang.server.organize). None: the
    # built-in ones (clusters, experiments) and the installed ones (entry points `bujang.organizers`);
    # else a list of names, "module:Class", "file.py[:Class]" (relative to user_config_dir) or
    # {use: <one of those>, <option>: <value>}; [] none
    organizers: list | None = None
    # Script argument naming the experiment of a job (experiments/<value>/<job id>)
    experiment_argument: str = "EXPERIMENT"
    # Script argument naming the project of a job (projects/<value>/<job id>, mirrored into the repository)
    project_argument: str = "BUJANG_PROJECT"
    # Folder made inside a registered project repository for its job links (the default of the Projects page)
    project_folder: str = "bujang"
    # Organizers whose folders of a project's jobs are made in the project folder (<folder>/<organizer>/...,
    # relative links to its jobs/), not in the local cache: the project comes first
    project_organizers: list[str] = field(default_factory=lambda: ["experiments", "groups"])
    # Cluster used when a request does not say (job folders without meta/cluster.txt belong to it).
    # None: the first cluster
    default_cluster: str | None = None

    # Secrets: .secrets (KEY=VALUE) or secrets.toml in secrets_dir (default: local_cache)
    secrets_dir: str | None = None
    secrets_env: str = "dev"
    # A ready made SecretStore, replaces the default provider chain
    secret_store: Any = None
    # Bitwarden provider of the default chain: collection id to scope the lookups to, and the
    # session key (`bw unlock --raw`). None: BUJANG_BW_COLLECTION / BW_SESSION (or BUJANG_BW_SESSION)
    bitwarden_collection: str | None = None
    bitwarden_session: str | None = None

    # Database of the scheduled jobs: an Engine, a sessionmaker, or a callable returning a
    # context manager that yields a Session
    database: Any = None
    # Used when `database` is None. None: sqlite in local_cache
    database_url: str | None = None
    # create bujang's tables on start (standalone server); hosts use alembic
    create_tables: bool = False

    # cache with get(key) / set(key, value, timeout=) (flask_caching compatible). None: in memory
    cache: Any = None
    # Runs the ssh / rsync / scp commands (bujang.server.commands.CommandRunner). None: subprocess
    runner: Any = None
    # Folder of the prologue/epilogue/runner script templates. None: the ones shipped with bujang
    scripts_dir: str | None = None

    # Seconds between two book keeping passes (rsync + cleanup of the remote job folders), 0: never
    book_keeping_interval: float = 3600
    # Run one book keeping pass when started (in the background)
    book_keeping_on_start: bool = True
    # A full rsync of a cluster slower than this (seconds) asks for a book keeping of it: the remote folder
    # holds finished jobs to copy one last time and remove. 0: never
    book_keeping_slow_rsync: float = 2.5
    # ... at most once per this many seconds per cluster (the rsync can be slow for other reasons)
    book_keeping_min_interval: float = 300
    # Seconds between two background syncs of a cluster (rsync of its remote folder when it has jobs that are
    # not over, index of what changed: the jobs page reads the index), 0: none, the requests look at the
    # folders themselves
    sync_interval: float = 30
    # Seconds between two status checks of a cluster with jobs that are not over: the accounting of its
    # Slurm jobs (sacct), the state of its ssh steps (a step whose runner died is LOST), so a job that
    # ended is seen as over without a page open and its cluster stops being synced. 0: none
    status_interval: float = 60
    # The clusters are asked the same thing at most once per this many seconds, whoever asks (the
    # background full sync, the Refresh button, the book keeping, every open page): a full rsync of a
    # cluster, its squeue and sinfo, the rsync of one job. 0: no limit
    min_refresh_interval: float = 30
    # No connection, no sync: the full sync and the book keeping skip a cluster bujang cannot reach
    # without a prompt (no open ControlMaster, and `ssh -o BatchMode=yes` fails). A cluster found
    # unreachable is tried again after this many seconds; a Connect login or a Refresh tries at once. A
    # cluster that refused the login (MFA) is not tried again: it waits for a login
    connection_recheck: float = 600
    # Run the scheduled-job checker (needs a database)
    scheduled_jobs: bool = True
    # Days of history of the background tasks (rsync, ssh, book keeping, ...) kept in state.db (Janitor page)
    task_history_days: float = 30
    # A request slower than this (seconds) is recorded in that history, 0: none
    slow_request_seconds: float = 1.0
    # Files attached to a submission (POST /submit `files`, <job folder>/input/): MB in all, 0: no limit
    attachment_max_mb: float = 100

    # /jobs/<jr>/earlysync/<job_id>: rsync from the compute node while the job runs.
    # {batch_host}, {job_id} and {jr_job_id} are substituted. The source is by default output/ of the
    # $BUJANG_TMP_DIR of the job (/tmp/$SLURM_JOB_ID), where the scripts write their results before moving
    # them to $BUJANG_OUTPUT_DIR at the end; None / "": disabled.
    #   early_sync_host   = "{batch_host}.cluster.example.org"  (None: srun in the job, from the login node)
    # A cluster can have its own (early_sync_host, early_sync_source of its spec).
    early_sync_host: str | None = None
    early_sync_source: str | None = "/tmp/{job_id}/output/"
    # Sub folder of the job folder receiving the early sync (output/: the results of a job)
    early_sync_target: str = "output"
    # Seconds the early sync may take (one rsync from the compute node, the page waits for it)
    early_sync_timeout: float = 300

    # Folders of a job folder whose files the server delivers (GET /jobs/<jr>/artifacts/<path>): HTML
    # reports, plots, data files (GET /jobs/<jr>/data) ... The rest of the job folder (its script holds
    # the resolved secrets) is not served. output/ is where a job writes its results; a plugin or a
    # setting adds the folders other tools write to
    artifact_dirs: list[str] = field(default_factory=lambda: ["output"])
    # Deliver the artifacts with a sandbox Content-Security-Policy: the scripts of an HTML report run, in
    # an origin of their own, with no access to the bujang API. False: reports are trusted
    artifact_sandbox: bool = True
    # Data files of the jobs (GET /jobs/<jr>/data and /data/rows, the plots): the JSON lines files kept parsed in
    # memory and read as they grow, each sync costs only the lines it added (bujang.instrumentation.reader.live).
    # False: each request reads the files again (their schema cached until a file changes)
    data_tail_reader: bool = False
    # Rows the tail reader keeps in memory, in all, about 1.7 KB each (the files read least recently are dropped,
    # read again when asked); each file keeps its last 100000
    data_tail_max_rows: int = 500_000
    # GET .../data/rows gives at most `limit` rows (50000 by default): the latest ones (True: a running job's plots
    # follow it) or the first ones (False); a request chooses with ?order=latest or ?order=first
    data_rows_latest: bool = True
    # The rows of the charts of a collection (an experiment, a group, a project, a dashboard) kept in
    # <local_cache>/.cache/dashboard/ (bujang.server.plotcache): a request gets them at once, the stale ones while
    # they are rebuilt in the background. False: each request reads the data files of every job again
    dashboard_cache: bool = True
    # Seconds between two runs of the `dashboard cache` task: it rebuilds the stale entries used in the last day
    # (after a sync changed their files) before a page asks for them. 0: only when a page asks
    dashboard_cache_interval: float = 120
    # An entry not used for this many days is removed
    dashboard_cache_days: float = 7

    # /job/save/<jr>/<message>: `git push <save_push>` after committing the job folder
    save_push: str = "origin main"

    # The settings page may write: PUT /settings (user file), /settings/ssh/install and /remove.
    # Off for hosts embedding bujang (the routes answer 403), on in `bujang serve` / `bujang dev`
    settings_writable: bool = False
    # URL of the MCP endpoint shown in the UI when this app does not mount it itself (e.g. the
    # host runs it on its own port), None: unknown (`mcp_server.serve_in_background` reports it)
    mcp_url: str | None = None
    # What the agents are told when they connect to the MCP server (how to use the tools, what to log,
    # house rules). None or blank: DEFAULT_MCP_INSTRUCTIONS. Settings page, MCP card
    mcp_instructions: str | None = None
    # The default layout of the Overview tab of the jobs ({"panels": [...]}, see bujang.server.overview),
    # used when no saved layout (experiment, script) nor plugin gives one. None: the built-in one
    overview_layout: dict | None = None

    # Anything else a host wants to keep with the config
    extra: dict = field(default_factory=dict)

    @property
    def secrets_root(self) -> str:
        return os.path.abspath(os.path.expanduser(self.secrets_dir or self.local_cache))

    @property
    def secrets_file(self) -> str:
        return os.path.join(self.secrets_root, ".secrets")

    @property
    def local_cache_path(self) -> str:
        return os.path.abspath(os.path.expanduser(self.local_cache))

    @property
    def profiles_path(self) -> str:
        return os.path.expanduser(self.slurm_profiles or os.path.join(self.local_cache_path, "profiles.yaml"))

    @property
    def scripts_path(self) -> str:
        return os.path.expanduser(self.cluster_scripts or os.path.join(self.local_cache_path, "scripts"))

    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{os.path.join(self.local_cache_path, 'bujang.db')}"

    def apply_settings(self, settings: dict):
        """Fields of a user file: applied when the field still has its default value"""
        defaults = BujangConfig()
        names = {f.name for f in dataclasses.fields(self)}
        for key, value in settings.items():
            if key not in names:
                self.extra.setdefault(key, value)
                continue
            if getattr(self, key) == getattr(defaults, key):
                setattr(self, key, value)

    @classmethod
    def from_file(cls, path: str, **overrides) -> BujangConfig:
        """Config reading the YAML file `path` (clusters, profiles, scripts and settings)"""
        return cls(config_paths=[path], **overrides)

    @classmethod
    def from_env(
        cls, prefix: str = "BUJANG_", extra_config_paths: list[str] | None = None, **overrides
    ) -> BujangConfig:
        """Config from ``BUJANG_<FIELD>`` environment variables.

        ``BUJANG_CONFIG``: config paths, os.pathsep separated; ``BUJANG_PLUGINS``: comma separated
        plugin names (empty: none).

        ``extra_config_paths`` are added after the ``BUJANG_CONFIG`` ones (they win on conflicts);
        ``config_paths=`` in ``overrides`` replaces them all instead.
        """
        config = cls()

        if paths := os.environ.get(f"{prefix}CONFIG"):
            config.config_paths = [p for p in paths.split(os.pathsep) if p]
        config.config_paths = [*config.config_paths, *[str(p) for p in extra_config_paths or []]]

        if (plugins := os.environ.get(f"{prefix}PLUGINS")) is not None:
            config.plugins = [p.strip() for p in plugins.split(",") if p.strip()]
        if (organizers := os.environ.get(f"{prefix}ORGANIZERS")) is not None:
            config.organizers = [o.strip() for o in organizers.split(",") if o.strip()]
        if (dirs := os.environ.get(f"{prefix}ARTIFACT_DIRS")) is not None:
            config.artifact_dirs = [d.strip() for d in dirs.split(",") if d.strip()]
        if (names := os.environ.get(f"{prefix}PROJECT_ORGANIZERS")) is not None:
            config.project_organizers = [n.strip() for n in names.split(",") if n.strip()]

        for f in dataclasses.fields(cls):
            if f.name in ("config_paths", "plugins", "organizers", "artifact_dirs", "project_organizers"):
                continue
            value = os.environ.get(f"{prefix}{f.name.upper()}")
            if value is None:
                continue
            setattr(config, f.name, _parse(value, getattr(config, f.name), f.type))

        for key, value in overrides.items():
            setattr(config, key, value)
        return config


def _parse(value: str, current, annotation):
    annotation = str(annotation)
    if isinstance(current, bool) or annotation.startswith("bool"):
        return value.lower() not in ("", "0", "false", "no", "off")
    if isinstance(current, float) or annotation.startswith("float"):
        return float(value)
    if isinstance(current, int) or annotation.startswith("int"):
        return int(value)
    if annotation.startswith("dict"):
        return json.loads(value) if value.strip() else None
    return value
