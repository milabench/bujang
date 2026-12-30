Changelog
=========

2026-12-30 (0.1.37)
-------------------

* **0.1.37**: job priority: the fake slurm starts the pending jobs highest priority first (``priority - nice``,
  1000 by default; reasons Resources then Priority), ``sbatch --priority / --nice``, ``scontrol update
  JobId=.. Priority=.. Nice=..``, ``scontrol top``, squeue ``%Q`` / ``%y``; ``POST /priority/<slurm id>``,
  a Priority button on the job page of a pending job and the ``set_job_priority`` MCP tool (any cluster:
  ``scontrol update``); Markdown notes pages of collections (``get / save_collection_notes`` MCP tools);
  the chart rows of dashboards cached on disk (``<local_cache>/.cache/dashboard/``);
  ``bujang service update`` fast-forwards and rebuilds a source checkout

2026-12-17 (0.1.36)
-------------------

* **0.1.36**: Dashboards page (saved sets of runs, by glob pattern and/or a list of jobs, compared side by
  side: ``GET / POST / DELETE /dashboards``); a new built-in Overview layout in sections (Run Health,
  Visuals, Convergence & Metrics, Hardware & Utilization, Speed & Bottlenecks, Logs & Artifacts), with
  model previews, LR schedule against the loss, loss breakdown and timing charts (Gantt, avg ms per call);
  ``bujang.instrumentation.timing`` (``TimedDataset``, ``TimedIterator``: where each batch spends its time);
  custom tailers (a ``DataProcessor`` with ``open_tail(path)`` is read incrementally); chart ``skip`` counts
  x values; a local cluster that writes into the jobs folder is not rsynced; job filtering and Windows fixes

2026-12-17 (0.1.35)
-------------------

* **0.1.35**: the fake slurm runs ``max_running`` jobs at a time (1 by default,
  ``$BUJANG_FAKE_SLURM_MAX_RUNNING`` / ``bujang slurm serve --max-running``, 0: no limit), the others
  stay PENDING (reason Resources) and start in the order of their ids; an idle command
  (``$BUJANG_FAKE_SLURM_IDLE_COMMAND``) runs while no job does; scheduled jobs can be pipelines;
  ``bujang service rebuild`` (UI build + restart of a source checkout); the fake slurm runs on Windows (``bujang.server.fakeslurm_exec``: one
  executor per OS, ``.cmd`` shims), a job killed at its time limit before writing its exit code is
  TIMEOUT (was NODE_FAIL); jobs table status ordering

2026-12-10 (0.1.34)
-------------------

* **0.1.34**: every call that asks a cluster about jobs (sacct, scontrol, squeue, sinfo, ssh step states,
  the rsync of one job) goes through ``bujang.remote``: one throttle per command and job, no connection
  no call, the answer stored then reindexed; Clusters page (sinfo per cluster, Refresh asks it now);
  ``remove_failed`` periodic task (local folders of failed submissions, a day old, no Slurm id, no log);
  job page: Refresh rsyncs the job folder and asks the cluster for its state now
  (``POST /jobs/<id>/refresh``, past the throttle), Delete for a job without a Slurm job
  (``DELETE /jobs/<id>``, here and on its cluster, with a confirmation), [Refresh | Early Sync | Auto]
  next to [Overview | Logs], the Overview's layout bar on the line of the job info, a Rerun icon of its own

2026-12-10 (0.1.33)
-------------------

* **0.1.33**: job status task (``status_interval``: sacct / ssh step state of the jobs not over); hook
  templates in ``defaults/hooks``, overridable from a plugin or config ``hooks/`` folder; Janitor timeline
  and parent task of each rsync / ssh; Lifetime of a job page

2026-12-09 (0.1.31 to 0.1.32)
-----------------------------

* **0.1.32**: in-repo plugins in ``plugins/`` (was ``contrib/``); ``overview.layout_file`` for the Overview layout of a plugin
* **0.1.31**: never answers an MFA prompt (BatchMode for every ssh, a cluster that refused the login waits
  for one); the jobs page lists the local jobs when a cluster is out of reach; the app mounts again (loading
  spinner inside ChakraProvider); Slurm id found after the submission; job logs opened on submit

2026-12-05 (0.1.22 to 0.1.30)
-----------------------------

* **0.1.30**: rank-aware job checks; tail reader for the plots; latest rows by default; instrumentation guide
* **0.1.29**: check for updates from the settings; one-cluster connection test that logs in (MFA)
* **0.1.28**: compact job list and job page; status colors; clipped pipeline steps; script name as label
* **0.1.27**: names checked on save and submit; flat job ids; clipped id / name columns
* **0.1.26**: macOS service (launchd); bujang migrate code / db; video tutorial script
* **0.1.25**: bujang migrate; no ``JR_`` aliases; no milabench formats; plain span lanes
* **0.1.24**: a Gantt lane per data loader worker; whatever the version of the span names
* **0.1.23**: span names without the task nor the worker; stats rows combinable
* **0.1.22**: event writer backends; job file validation; instrumentation layout

2026-12-04 (0.1.19 to 0.1.21)
-----------------------------

* **0.1.21**: agent secrets; report an issue; debug profiles
* **0.1.20**: project configuration; collection overviews; data processors
* **0.1.19**: projects; self-updating service; mnist pipeline on every cluster

2026-12-02 (0.1.16 to 0.1.18)
-----------------------------

* **0.1.18**: epochs in the Gantt chart; skip the first values of a chart
* **0.1.17**: early sync through the job; rank filter and Gantt stats in the Overview
* **0.1.16**: Overview layouts with columns and YAML files; job instrumentation; ssh config merge

2026-12-01 (0.1.11 to 0.1.15)
-----------------------------

* **0.1.15**: one jobs table with column sort and filters; agent tags on pipeline jobs
* **0.1.14**: pipeline run states from the local index; tree view of a run; compact tables
* **0.1.13**: one Plugin object; JSONL processors; Overview layouts and log view
* **0.1.12**: Mila partition profiles; MNIST split in a CPU and a GPU job
* **0.1.11**: Setup Guide; SSH connection pool; job display names

2026-11-30 (0.1.8 to 0.1.10)
----------------------------

* **0.1.10**: "full sync" periodic task; scheduler job names; Connect button
* **0.1.9**: MFA ssh login from the UI; throttled cluster calls; nested pipeline steps
* **0.1.8**: Janitor page; job attachments; linkable settings; SQLAlchemy Core state

2026-11-29 (0.1.0 to 0.1.7)
---------------------------

* **0.1.7**: Pin setup-uv to v10.4.0 (no floating major tag)
* **0.1.6**: cluster CLI; service CLI entry point; per-cluster profiles
* **0.1.5**: shorter README; architecture overview; Read the Docs
* **0.1.4**: job overview plots; job marks; compute node ssh
* **0.1.3**: fake slurm server; pipeline sweeps
* **0.1.2**: bujang init; bujang secret add; npm package @milabench/bujang
* **0.1.1**: release: publish bujang-mila from its own environment (pypi-mila)
* **0.1.0**: Slurm job management library

Before bujang
-------------

bujang started as the job runner of milabench's web server, then moved with that server to the
milabench dashboard, and was split out of it into a library of its own. Its API still says where
it comes from: the routes are under ``/api/slurm``, a job folder is a ``jr_job_id`` (job runner).

.. list-table::
   :header-rows: 1
   :widths: 15 15 70

   * - Date
     - Where
     - What
   * - 2025-03-13
     - milabench
     - Configurable ``sbatch`` profiles for ``milabench schedule``.
   * - 2025-04-14
     - milabench
     - A push server and a view server (``milabench/web``): the web app the job runner grows in.
   * - 2025-08-21
     - milabench
     - ``milabench/web/slurm.py``, the first job runner: submit and cancel over ssh, ``squeue`` /
       ``sacct``, logs, templates and profiles, a local cache of the job folders kept with rsync.
   * - 2025-08-26
     - milabench
     - Pipelines of Slurm jobs.
   * - 2025-09-10
     - milabench
     - Push a job's results to the dashboard; skip the rsync when the local cache is up to date.
   * - 2025-10-31
     - dashboard
     - The server code, the job runner with it, moves to its own repository (milabench removes it on
       2025-11-04).
   * - 2026-06-08
     - dashboard
     - New job submission view, secrets for the job scripts, a first step towards several clusters.
   * - 2026-06-15
     - dashboard
     - Scheduled jobs.
   * - 2026-09-15
     - dashboard
     - Better secrets management.
   * - 2026-10-27
     - dashboard
     - Several clusters; compute nodes without internet reach it through the login node.
   * - 2026-11-26
     - dashboard
     - An MCP interface for the job runner, and the agent activity.
   * - 2026-11-29
     - bujang
     - 0.1.0: the job runner becomes bujang, a library of its own. The dashboard removes its Slurm
       plugin and uses bujang instead.
