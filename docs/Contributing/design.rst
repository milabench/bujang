Design
======

bujang is a Slurm job-management library: job submission and monitoring over SSH,
pipelines, scheduled jobs, secrets, agent activity, plus the matching React views.

No deployment: it runs on the researcher's machine
--------------------------------------------------

bujang is not a service someone has to host. A researcher runs it **on their own laptop
or workstation** (``bujang serve``, or embedded in their project's app), and it drives
the clusters the way they already do by hand: **over SSH, using their own account and
``~/.ssh/config``**. There is nothing to install on the cluster, no daemon, no
database server and no admin rights. The only requirement is that the machine can
``ssh <cluster>`` non-interactively, for example with keys, an agent or a ControlMaster
for MFA clusters.

|bujang architecture|

.. code-block:: text

    researcher laptop                          cluster login node            compute nodes
    ┌──────────────────────┐   ssh: sbatch,    ┌──────────────────────┐      ┌───────────────┐
    │ bujang serve + UI    │── squeue, sacct ─▶│ <workdir>/<job id>/  │◀────▶│ job runs in   │
    │ local cache (mirror) │◀── rsync ─────────│   (shared FS)        │      │ its job folder│
    └──────────────────────┘                   └──────────────────────┘      └───────────────┘

- **Uniform job layout.** Every job, on every cluster and of every kind (plain sbatch,
  pipeline step, ssh step), gets the same folder under the configured remote workdir
  (default ``~/scratch/bujang``, per cluster ``remote_folder`` in the YAML):

  ::

     <workdir>/<job id>/
       script.sbatch  cmd.sh           # what was submitted, reproducible as-is
       prologue.sh  epilogue.sh        # login-node hooks (run with internet access)
       runner.sh  dm_runner.sh         # ssh steps only: the two halves of the step
       log.stdout  log.stderr
       meta/                           # bookkeeping
         prologue.txt  epilogue.txt    #   written on the cluster by the hooks
         job_info.json  end.txt        #   written on the cluster by the START / END blocks
         state  control  dm.status ... #   written on the cluster: ssh step state
         job_id.txt  cluster.txt       #   written in the local mirror at submission
         executor.txt                  #   local mirror, ssh steps only ("ssh <host>")
         info.json  acc.json           #   local mirror: cached scontrol / sacct output
         agent.json                    #   local mirror: job submitted by an agent
       output/...                      # the job's results (whatever the script writes)

  The local mirror is ``<local_cache>/jobs/<job id>/`` (default local cache
  ``~/.local/share/bujang``, default workdir ``~/scratch/bujang``), next to ``state.db`` (SQLite: the
  index of the job folders the pages read, rate limits and other small state, the agent
  activity, the fake Slurm of local clusters). A pipeline run is a job folder too (``jobs/<run id>/``:
  pipeline.json, a link per step); on the clusters it stays in ``.pipelines/<run id>/``, out of the
  book keeping, which would remove it while its steps still write its log.
  Organizers keep views of ``jobs/`` made of relative symlinks (``clusters/<cluster>/<job id>``,
  ``experiments/<experiment>/<job id>``, pluggable): see :doc:`/UserGuide/job_folder`.

  The filesystem is the source of truth: a job is fully described by its folder, so
  nothing depends on a central database. The optional SQLAlchemy tables only hold
  scheduled-job definitions and run history (see "Two database layers" below).

- **Results come back to the laptop.** bujang rsyncs the workdir into a local cache
  periodically (book-keeping), on demand when a job is opened (with rate limiting), and
  before a remote folder is cleaned up. The researcher keeps logs, accounting and
  outputs locally after the cluster scratch is purged, and the UI reads from the
  local mirror instead of hitting the cluster on every request.

- **Job hooks at known places.** bujang adds its bookkeeping to the job script at submission:
  at the ``# {START}`` / ``# {END}`` lines of the script when it has them, after the ``#SBATCH``
  header otherwise, always between ``# >>> bujang <NAME> ... >>>`` / ``# <<< bujang <NAME> <<<``
  markers. Every path that reads a submitted script back (rerun, save as template, job script
  route, scheduled-job template diff) turns the blocks back into the placeholders
  (``slurm.template_form``), so expansion is idempotent. See :ref:`script-placeholders`.

- **Cluster quirks are handled with SSH, not with infrastructure.** Compute nodes
  without internet get a SOCKS proxy back to the login node, epilogues run on the login
  node over ssh when the job exits, and data-mover steps coordinate with Slurm jobs
  through files in the shared job folder.

- **Multi-cluster by configuration.** Each cluster is an SSH host plus a remote
  workdir and its profiles (YAML, see below). Switching cluster is a field in the
  submission, not a new deployment.

- Hosting bujang inside a shared web app is possible (it is a FastAPI router / Flask
  adapter), but the default and the design target is one researcher, one machine,
  their own SSH credentials.

Packages
--------

It ships as two installable packages from this one repository:

.. list-table::
   :header-rows: 1

   * - Package
     - Path
     - Install from another repo
   * - Python ``bujang``
     - ``bujang/`` (package dir), ``pyproject.toml`` at repo root
     - ``uv add bujang`` (PyPI) or ``[tool.uv.sources] bujang = { path = "../bujang", editable = true }``
   * - npm ``@milabench/bujang``
     - ``ui/``
     - ``"@milabench/bujang": "^0.1.1"`` (release tarball, ``dist/`` built) or ``"file:../bujang/ui"`` for development (``npm install`` in ``bujang/ui`` first)

Releases: a tag ``v<version>`` runs ``.github/workflows/release.yml``, which attaches
``bujang-ui-<version>.tgz`` and the sdists and wheels of ``bujang`` and ``bujang-mila`` to the GitHub
release. The wheel and the sdist include the built standalone UI (``bujang/cli/serve/static``, built
by ``setup.py`` with npm when missing), so ``pip install bujang`` serves the UI without Node.

Python layout
-------------

.. code-block:: text

   bujang/
     __init__.py        # exports Bujang, BujangConfig, BujangError
     config.py          # BujangConfig dataclass (+ BujangConfig.from_env())
     constant.py        # dependency constants (AFTER, AFTER_OK, OR, AND, ...) — no paths
     server/            # framework-agnostic service layer (no flask, no fastapi imports)
       service.py       # class Bujang: one method per HTTP route
       slurm.py, pipeline.py, templates.py, secrets.py, agent.py, scheduled.py, paths.py ...
       state.py         # state.db (SQLAlchemy Core): job index, links, kv, agent activity, tasks + history, sync queue
       janitor.py       # background task tracking, per-cluster sync queue, archive / stale cleanups
       sources.py       # YAML discovery and merge: plugins, user files, explicit config
       settings.py      # the user file (`bujang init`) and the /settings routes (SettingsService)
       sshsetup.py      # plugin ssh blocks, install plans and test targets, shared by `bujang ssh`
       routes.py        # the route table shared by both adapters
     models.py          # SQLAlchemy models on bujang's own `Base`
                        # (tables: scheduled_jobs, scheduled_job_runs, ...)
     fastapi.py         # create_router(bujang, *, prefix="/api/slurm", dependencies=()) -> APIRouter
     flask.py           # register_flask(bp_or_app, bujang, *, prefix="/api/slurm")
     cli/
       serve/           # `bujang serve`: the optional default standalone server —
                        # create_app() FastAPI app serving the router + bundled UI
         static/        # built from ui/app
       dev.py           # `bujang dev`: API with --reload + the UI Vite dev server
       cleanup.py       # `bujang cleanup`
       ssh.py           # `bujang ssh show|install|remove|test`
     sshconfig.py       # managed plugin blocks in ~/.ssh/config
     sshcheck.py        # connectivity checks of `bujang ssh test`
     mcp_server.py      # MCP tools over the HTTP API; mounted at /mcp by `bujang serve` (installed by default)
     scripts/           # prologue/epilogue/runner shell scripts shipped as package data
     defaults/          # built-in config source: profiles.yaml, scripts/common/ (examples, docs/UserGuide/examples.rst)

Two database layers, on purpose
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

- ``bujang/models.py``, **SQLAlchemy** (``scheduled_jobs``, ``scheduled_job_runs``): user data a host may
  want in *its* database. ``BujangConfig.database`` takes the host's Engine / sessionmaker, the host's
  alembic owns the migrations (``Base.metadata``), and the backend can be Postgres on a shared server.
  Nothing else depends on it: no database, no scheduled jobs.
- ``bujang/server/state.py``, **SQLAlchemy Core on its own ``MetaData``** (``<local_cache>/state.db``: ``jobs``,
  ``links``, ``kv``, ``activity``, ``tasks``, ``task_runs``, ``sync_queue``): the state of *one local cache*, always SQLite, next to
  the folders it describes, shared by the server and the CLI processes (WAL, ``BEGIN IMMEDIATE``, leases,
  the sync queue). Most of it is derived from ``jobs/`` and rebuilt when the schema changes
  (``INDEX_VERSION``) or the file is deleted, so it needs no alembic; the tables that are not derived
  (``activity``, the task history) are created when missing, and a column added later is in
  ``_ADDED_COLUMNS`` (an ``ALTER TABLE`` when the file is opened). It never depends on the host's database.
  The fake Slurm's ``fakeslurm.db`` (``server/fakeslurm.py``) works the same way.

The split is the point: ``state.db`` cannot live in a host's Postgres (it belongs to one folder, is shared
by the local processes and is thrown away and rebuilt), and the scheduled jobs belong where the host
keeps its data. The cross-process leases and the sync queue rely on SQLite itself: ``state.sqlite_engine()`` gives every
connection WAL and a busy timeout and starts every write transaction with ``BEGIN IMMEDIATE`` (one writer at
a time across processes); reads use ``StateDB.read()``, outside of a transaction. Both layers are SQLAlchemy,
on different ``MetaData`` and engines: ``state.db``'s tables never reach ``Base.metadata``, so a host's alembic
never sees them.
New tables go to ``state.py`` when they describe the local cache or its background work, to ``models.py``
only when they are user data a host would want to own.

Rules
~~~~~

- ``bujang.server`` must import neither flask nor fastapi. Both adapters are thin:
  parse path/query/body -> call ``Bujang`` method -> return JSON / file.
- Errors: the service raises ``BujangError(status_code, payload)``; adapters turn it into a response.
- Per-request cluster selection is ``with bujang.use_cluster(jr_job_id=..., name=...):``,
  called by each adapter.
- **The ``/api/slurm/*`` HTTP paths, methods and JSON shapes are a stable contract**
  shared by the Python adapters, the UI and the MCP server.
- No hard-coded paths: every location (config dirs, remote workdir, local cache,
  secrets file, ...) is a ``BujangConfig`` field.
- Database: ``BujangConfig`` takes a SQLAlchemy engine or sessionmaker. Hosts add
  ``bujang.models.Base.metadata`` to their alembic ``target_metadata``; the standalone
  server can ``create_all``.
- Background work (sync, book keeping, scheduled-job checker, history pruning) is a periodic task:
  a row of ``state.db`` ``periodic``, claimed and run by the thread ``Bujang.start()`` starts
  (``bujang.server.periodic``, see :doc:`Sync and book keeping </Contributing/sync>`). No scheduler to pass in.
- Auth is the host's job: FastAPI ``dependencies=``, Flask: register on a protected blueprint.
- Code, docstrings, comments and docs describe bujang on its own terms: they do not
  refer to any project the code came from.

.. _plugins:

Cluster config: YAML files, plugins, user files
-----------------------------------------------

Every piece of cluster configuration (the clusters, the slurm profiles, the per-cluster
scripts/pipelines) is a **YAML file**. Python code only discovers and merges them.

- **Plugins** are separate distributions that register one entry point in the group
  ``bujang.plugins``: ``[project.entry-points."bujang.plugins"] mila = "bujang_mila:plugin"``. The
  entry point is a ``bujang.plugin.Plugin`` (subclass, object, or a function returning one) and
  brings everything the package adds, each part optional: ``config_dir`` (a directory with
  ``clusters.yaml``, ``profiles.yaml``, ``scripts/<cluster>/...``), ``ssh_config`` (the ``~/.ssh/config``
  entries of its clusters, installed by ``bujang ssh install``), and hooks: ``organizers()``
  (organizer classes or objects, picked by name in the ``organizers`` setting),
  ``data_processors()`` (read the data files of the jobs, any format: which files, their rows, the role
  of each event: metric, log, other; tried in plugin order before the JSONL one, see ``bujang.instrumentation.reader``),
  ``overview_layout(job, data)`` (the Overview tab of a job, None to pass; see
  ``bujang.server.overview``) and ``mcp_instructions()`` (a paragraph added to the default MCP instructions; the
  ``mcp_instructions`` setting replaces them all), ``overview_blocks()`` (Overview block kinds the layouts may
  use) and ``ui_extension`` (a built JS module the UI imports at start up, served from
  ``/ui/extensions/<name>/``; see :doc:`Extending the UI </Contributing/extending>`). A configuration-only plugin can still be a dict
  ``{name, config_dir, ssh_config}``, a folder path or a ``BujangPlugin(name, config_dir, ...)``.
  Hooks are called with ``bujang.plugin.call_hook``: one that raises is skipped with a warning.
  Plugins run on the serving side only (API, MCP server), never in a job.
  Users get them through extras: ``uv pip install 'bujang[mila]'``, where
  ``mila = ["bujang-mila"]``. In-repo plugins live in ``plugins/bujang-<name>/``, each a
  standalone pyproject: ``plugins/bujang-mila`` (Mila clusters) and ``plugins/bujang-example-ui`` (a UI
  extension of each kind, not published). They are
  published to PyPI with bujang by the release workflow, so the extras are plain
  requirements (``mila = ["bujang-mila>=0.1.1"]``); a source checkout installs them from
  ``plugins/`` (``[tool.uv.sources]``).
- **User YAML**: any number of extra files or dirs, given through
  ``BujangConfig(config_paths=[...])``, the env var ``BUJANG_CONFIG`` (os.pathsep-separated),
  ``bujang serve --config path.yaml`` (repeatable), and ``~/.config/bujang/*.yaml`` if present.
- **Merge order** (later wins, merged per cluster/profile key): built-in defaults <
  installed plugins (sorted by name; ``BujangConfig.plugins=[...]`` / ``BUJANG_PLUGINS`` can
  restrict the set, and an empty list disables all of them) < user config dirs/files <
  explicit config passed in code.
- Settings routes (``/api/slurm/settings*``): ``GET /settings``, ``PUT /settings`` (user file fields),
  ``GET /settings/secrets``, ``GET /settings/ssh?file=``, ``POST /settings/ssh/plan`` (diff only),
  ``POST /settings/ssh/install``, ``POST /settings/ssh/remove``, ``POST /settings/ssh/test``. The writes
  answer 403 unless ``BujangConfig(settings_writable=True)`` (``bujang serve`` turns it on); no route
  returns a secret value or a database password.
- ssh login routes (``bujang.sshlogin``): ``GET /ssh/connections?cluster=`` (the ssh hosts of the
  clusters and their ControlMaster state, ``ssh -O check``, local), ``POST /ssh/login {host|cluster}``,
  ``GET /ssh/login/{id}``, ``POST /ssh/login/{id}/answer {answer}``, ``POST /ssh/login/{id}/cancel``.
  A login runs ``ssh -o BatchMode=no <host> true`` with ``SSH_ASKPASS`` = ``bujang/askpass.py``
  (``SSH_ASKPASS_REQUIRE=force``): each prompt (MFA, password, host key, ProxyJump hops) reaches the
  server over a private unix socket and the UI answers it; the master stays up (ControlPersist).
  Only the initial connection changes: every other ssh / rsync / scp is untouched. The answers are
  never stored or logged; the writes answer 403 unless ``settings_writable``.
- ``GET /api/slurm/clusters`` lists the merged clusters;
  ``GET /api/slurm/config/sources`` lists which plugin/file each cluster came from.
- Scripts: ``<root>/<cluster>/*.sh`` and ``<root>/common/*.sh`` (every cluster, searched after the
  cluster's folder; ``common`` is reserved, not a cluster name), pipelines in ``pipeline/*.json`` next
  to them.

UI package (``ui/``, npm name ``@milabench/bujang``)
----------------------------------------------------

- Vite library mode: ESM ``dist/index.js`` + ``.d.ts``, and ``src/index.ts`` under the ``development``
  export condition (HMR in the host's dev server). Peer deps (broad ranges, React 18 +
  router 6 and React 19 + router 7 are both supported):
  ``react >=18``, ``react-dom >=18``, ``@chakra-ui/react ^3``, ``@tanstack/react-query ^5``,
  ``react-router-dom >=6.22``, ``react-icons ^5``, ``@monaco-editor/react ^4``, ``axios >=1.6``.
  Only use router APIs common to v6 and v7.
- Exports: views (``JobsView``, ``JobSubmitView``, ``JobDetailsView``, ``JobLogsView``,
  ``PipelinesView``, ``ScheduledJobsView``, ``AgentActivityView``, ``SettingsView``), the API client and types,
  ``BujangProvider`` (props: ``apiBase`` default ``"/api/slurm"``, optional axios instance,
  ``paths`` = URL builders the views use to link to each other, optional ``toast`` handler),
  and ``bujangRoutes(options)`` returning ``<Route>``\ s/route objects with the default URL layout
  (``/jobs``, ``/jobs/submit``, ``/jobrunner/:slurmJobId/:jrJobId``, ``/joblogs/:slurmJobId/:jrJobId``,
  ``/pipelines``, ``/scheduled``, ``/agent``, ``/settings``) so a host can mount them under any prefix.
- Shared bits the views need (Tooltip, MonacoEditor, LogDisplay, toaster, constants)
  live inside the package. The host provides ChakraProvider + QueryClientProvider + Router.
- ``ui/app/`` is a minimal standalone app using the package; ``npm run build:app`` outputs to
  ``bujang/cli/serve/static`` for the default server.

.. |bujang architecture| image:: ../bujang.png
