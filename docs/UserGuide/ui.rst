Settings and Janitor pages
==========================

Settings page
-------------

.. figure:: /_static/screenshots/settings.png
   :alt: The Settings page
   :width: 100%

   The Settings page.

The UI's Settings page (``/settings``) shows and edits what ``bujang init``, ``bujang ssh`` and
``bujang secret`` manage, through the same code:

- **Folders**: the job folder (``local_cache``, applies at the next start), the default remote workdir
  (``workdir``, applies now), whether the example scripts and pipelines are listed (``show_examples``,
  applies now), each cluster's ``remote_folder`` and where it comes from, the user file
  and the config sources. Saving writes ``~/.config/bujang/config.yaml`` like ``bujang init``. A badge says
  when a ``BUJANG_*`` variable or the host's code sets the field, so the file has no effect.
- **Display**: whether the Jobs page shows the active and the persisted jobs in one table
  (``jobs_merged``, applies now).
- **Database**: the URL with its password masked, the backend, the row counts of bujang's tables.
  ``database_url`` is editable (restart needed) unless the host passes ``database=`` in code.
- **SSH**: per plugin, whether its block is in the ssh config (version, remembered values,
  placeholders, conflicting ``Host`` entries); install / update (Preview shows the diff, Apply backs
  the file up and writes it), remove, and the connection test of ``bujang ssh test`` (read only,
  BatchMode, a deadline). The ssh config file can be changed (default ``~/.ssh/config``).
- **Secrets**: the names (never the values), their source and whether an environment variable
  shadows them; add / replace (password input) and delete.
- **General**: version, plugins, default cluster, the MCP endpoint and the listening host.

Editing is on for ``bujang serve`` / ``bujang dev`` (``create_app(settings_writable=True)``, the default)
and **off for hosts** that embed bujang with ``create_router`` / ``register_flask``: the page is
read-only and ``PUT /settings``, ``POST /settings/ssh/install`` and ``POST /settings/ssh/remove`` answer
403. A host turns it on with ``BujangConfig(settings_writable=True)`` (or ``BUJANG_SETTINGS_WRITABLE=1``
with ``from_env()``). Those routes also need an ``application/json`` body, so a cross-site form cannot
call them. The secret routes (``/secrets/set``, ``/secrets/delete/<name>``) keep their contract and do
not look at the flag. A host that serves MCP somewhere else sets ``BujangConfig(mcp_url=...)`` (or the
UI's ``<BujangProvider mcpUrl=...>``) so the Agent Activity page shows where agents connect.

Janitor page
------------

.. figure:: /_static/screenshots/janitor.png
   :alt: The Janitor page
   :width: 100%

   The Janitor page: what runs in the background, per cluster, and what it costs.

``/janitor`` shows what bujang does in the background and what it costs the clusters. Each card has a
link (the icon next to its title, ``/janitor#clusters``):

- **Running now**: the tasks in progress (rsync, ssh, book keeping, a cleanup) and the **sync queue**: the
  rsyncs of a cluster run one at a time, first come first served, shared by the server and the CLI
  commands (``state.db`` ``sync_queue``). A page that needs a fresh copy (the logs of a job) waits 10 seconds
  at most behind a long rsync, then shows the local copy.
- **Load limit**: whatever the pages ask (auto refresh, several tabs, the Refresh button), a cluster gets at
  most one full rsync, one ``squeue`` and one ``sinfo`` per ``min_refresh_interval`` (30 s): requests at the same
  time share one answer, a Refresh right after a sync is answered from it. Opening a job's logs rsyncs that
  job at most once per interval, and not at all when its cluster just had a full rsync.
- **Periodic jobs**: what runs on its own, its next run, how the last one went and the data it moved. One
  row per task; ``full sync`` and ``book_keeping`` run per cluster, shown as a chip per cluster colored by its
  last run (hover it for that cluster's runs). ``full sync`` (every ``sync_interval``, 30 s) pulls the job
  folder of a cluster that has unfinished jobs and updates the index the jobs page reads; a slow one asks
  for a ``book_keeping``, which also runs hourly: it copies the finished jobs one last time and removes their
  folders on the cluster. See :doc:`Sync and book keeping </Contributing/sync>`.
- **No jobs, no sync; no connection, no sync**: both only visit the clusters that have jobs, and only the
  ones bujang can reach without a prompt: an open shared connection (ControlMaster), else a
  ``ssh -o BatchMode=yes`` probe, which never prompts (it also reopens the shared connection of a host that
  needs no MFA). A cluster that fails the probe shows as skipped (``ssh connection check``) and is tried again
  after ``connection_recheck`` (10 min), at once after a Connect login or a Refresh. A cluster that refused
  the login (MFA) is not tried again until you log in: every call to it, from the pages too, is skipped. When jobs run on a
  cluster bujang cannot reach, the Connect button of the jobs page turns into **Reconnect** and opens the
  login of that cluster.
- **Cluster load**: the calls to each cluster over the last 24 hours, the time they took, the time spent
  waiting in the queue and the data moved (↓ to this machine, ↑ to the cluster). rsyncs run with ``--stats``,
  so their bytes are exact; scp counts the files it uploads, ssh the command and its output. The early
  syncs a user asks for on the job page (**Early sync**: the results of a running job, straight from its
  compute node) count for the job's cluster and show as ``pull ← <node>`` in the runs.
- **Tasks**: per task, the runs, failures, mean / p95 / max and total time and the data moved over a day or a
  week (a sync or a book keeping pass adds up the bytes of its rsyncs), filtered by kind and cluster.
  Requests slower than ``slow_request_seconds`` are recorded too (kind ``request``), shown when that kind is
  picked in the filter; and each submission (``submit``, ``rerun``,
  ``submit ssh step``) with the ssh / rsync calls it made added up in it: the ``rsync submit`` of the job folder
  (scripts, hooks and attached files), the ``sbatch``. Opening a job's logs shows as ``rsync job`` (at most one per job
  every 30 s).
- **Runs**: every run, most recent first, with the filters of Tasks (or only the runs of the task clicked
  there) and a status filter. Kept ``task_history_days`` (30) days.
- **Cleanup**: archive an experiment or a group out of ``jobs/``, remove the jobs that never ran (see
  :ref:`Job folder <archiving>`).

The routes are ``GET /api/slurm/janitor`` (the overview), ``GET /api/slurm/janitor/history?kind=rsync&cluster=mila``,
``POST /api/slurm/janitor/archive``, ``/remove-stale`` and ``/prune``.
