Agents (MCP server)
===================

.. tip::

   To connect an agent (Claude Code, Codex, Gemini CLI, Cursor, VS Code, opencode, or any stdio
   client), and to limit what it may do, see :ref:`connect-an-agent` in the Quick start.

.. figure:: /_static/screenshots/agent.png
   :alt: The Agent Activity page
   :width: 100%

   The Agent Activity page: each agent session, its notes, and the jobs it submitted with the reason it gave.

``bujang serve`` and ``bujang dev`` serve the MCP endpoint by default, on the same port as the API
and the UI. Agents submit and monitor jobs through the same code as the UI, and what they do
shows up on the Agent Activity page. Besides submitting, an agent can save scripts, pipelines and
profiles for later (``save_template``, ``save_pipeline``, ``save_profile``, with a ``reason``; they refuse
to replace an existing one unless ``overwrite=True``, and are off with ``BUJANG_MCP_READONLY``), and
set up the Overview tab of an experiment's jobs (``get_overview_layout``, ``save_overview_layout``, see
:ref:`Overview layout <overview-layout>`). An agent working in a repository registered on the
Projects page finds it with ``list_projects`` and tags its jobs with ``project=<name>``: they are linked into
the repository (see :ref:`Projects <projects>`):

Waiting: ``wait_for_jobs(ids, until="any")`` returns when one of the jobs ends, but a tool call is
capped at a few minutes (``BUJANG_MCP_WAIT_MAX``, 240 s, under the client's timeout). For longer jobs
it gives a ``bujang wait <ids> --url ...`` command line: an agent runs it as a background shell
task, ends its turn, and is called back when the command exits (a job finished; ``--all`` for all
of them). ``job_logs(grep=...)`` searches the whole log (up to 64 MB).

Results: ``job_data(id)`` lists the data files a job wrote (JSONL by default) in its artifact folders (``output/``,
and the folders of the ``artifact_dirs`` setting) with their events and fields, and ``job_data(id, event=..., fields=...)`` returns
their rows (the same rows as the job page's charts, read by the plugins' data formats and row processors). A job
that writes its results as JSONL needs no log parsing.

Serving the endpoint
--------------------

``--no-mcp`` (or ``BUJANG_SERVE_MCP=0``) turns it off. In your own FastAPI app, mount it the same
way the default server does, and run its session manager in the app lifespan:

.. code-block:: python

   from bujang import mcp_server

   manager = mcp_server.mount(app, host="127.0.0.1", url="http://127.0.0.1:8765")
   # lifespan: async with manager.run(): yield

It can also run on its own port, as a thread of a Flask or ASGI host
(``mcp_server.serve_in_background(app)``, port ``BUJANG_MCP_PORT``, 5002), or as a separate process
talking to a bujang server over HTTP (``python -m bujang.mcp_server --url http://127.0.0.1:8765``,
stdio, or ``--http``). The environment variables (``BUJANG_MCP_*``, see ``bujang/mcp_server.py``) give
the defaults, ``configure()`` overrides them. The MCP server object is created on first use, so
``name`` can be set by the host.

MCP tools
---------

The 32 tools an agent gets (``bujang/mcp_server.py``). Every tool that changes something (✎) takes a
``reason``, shown on the Agent Activity page: why, not what. With ``BUJANG_MCP_READONLY=1`` the
✎ tools refuse; ``BUJANG_MCP_CLUSTERS`` limits the clusters ``submit_job`` and ``run_pipeline`` accept.

Clusters and resources
~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :widths: 40 60

   * - ``list_clusters()``
     - the clusters bujang can submit to, whether this agent may use them, and whether their compute nodes have internet
   * - ``cluster_status(cluster)``
     - whether the Slurm controller of a cluster answers (``sinfo`` over ssh)
   * - ``list_profiles(cluster)``
     - the preconfigured Slurm requests (node type, GPUs, time), usable as ``profile`` in ``submit_job``
   * - ``list_secrets()``
     - the names of the secrets a script may use as ``{{ secrets.NAME }}`` (never their values)
   * - ``list_projects()``
     - the code repositories registered as projects: path, folders, their own scripts, pipelines and profiles

Scripts, pipelines and profiles
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :widths: 40 60

   * - ``list_templates()``
     - the job script templates, usable as ``template`` in ``submit_job``
   * - ``get_template(name)``
     - the content of a script template
   * - ``list_pipelines()``
     - the pipeline definitions: several jobs with dependencies
   * - ``get_pipeline(name)``
     - the definition of a pipeline
   * - ``save_template(name, content, reason, overwrite, project)`` ✎
     - save a script template, for ``submit_job`` and pipelines
   * - ``save_pipeline(name, definition, reason, description, overwrite, project)`` ✎
     - save a pipeline, runnable with ``run_pipeline(name=...)``
   * - ``save_profile(name, sbatch_args, reason, cluster, overwrite, project)`` ✎
     - save a profile: sbatch arguments for ``submit_job`` and pipelines
   * - ``instrumentation_guide()``
     - how to instrument a training script with ``bujang.instrumentation`` before submitting it (events, logging, GPU sampling, timings, progress)

Submitting and controlling jobs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :widths: 40 60

   * - ``submit_job(cluster, reason, template, script, profile, sbatch_args, job_name, env, experiment, label, paths, project)`` ✎
     - submit one sbatch job: a template or a script, a profile or sbatch arguments, script arguments in ``env``, local files in ``paths``
   * - ``run_pipeline(reason, name, definition, experiment, project)`` ✎
     - start a pipeline: a saved one (``name``) or a ``definition``
   * - ``rerun_job(jr_job_id, reason)`` ✎
     - submit a previous job again: same script and sbatch arguments, same cluster
   * - ``cancel_job(job_id, reason, cluster)`` ✎
     - ``scancel`` a job; only the jobs an agent submitted, unless ``BUJANG_MCP_CANCEL_ANY``
   * - ``release_job(job_id, reason, cluster)`` ✎
     - ``scontrol release`` a held job, e.g. a pipeline step submitted with ``--hold``
   * - ``set_job_priority(job_id, reason, priority, nice, cluster)`` ✎
     - ``scontrol update Priority= / Nice=`` of a pending job: pending jobs start highest priority first

Following jobs
~~~~~~~~~~~~~~

.. list-table::
   :widths: 40 60

   * - ``list_queue(cluster)``
     - the pending and running jobs in ``squeue``, of one cluster or of every cluster in use
   * - ``list_recent_jobs(limit, agent_only)``
     - the jobs bujang has, most recent first
   * - ``job_status(jr_job_id)``
     - the state of a job (PENDING, RUNNING, COMPLETED, FAILED, ...)
   * - ``wait_for_jobs(jr_job_ids, until, timeout_s, poll_s)``
     - wait until any (or all) of the jobs end, at most ``BUJANG_MCP_WAIT_MAX`` per call; then gives a ``bujang wait`` command to run in the background
   * - ``wait_for_job(jr_job_id, timeout_s, poll_s)``
     - the same for one job
   * - ``pipeline_runs(limit)``
     - the pipeline runs, most recent first, with the agent that started each
   * - ``pipeline_status(run_id, log_lines)``
     - the state of a pipeline run and of each of its steps, with the end of its log

Results
~~~~~~~

.. list-table::
   :widths: 40 60

   * - ``job_logs(jr_job_id, stream, tail_lines, offset, max_bytes, grep, from_start)``
     - the output of a job, synced from the cluster; ``grep`` searches the whole log (up to 64 MB)
   * - ``job_data(jr_job_id, event, fields, files, require, role, limit, order)``
     - the data files a job wrote in its artifact folders, their events and fields; with ``event``: their rows
   * - ``get_overview_layout(jr_job_id)``
     - the layout of a job's Overview tab (log view, charts) and where it comes from
   * - ``get_collection_overview_layout(organizer, value)``
     - the Overview of an experiment, a group or a project: its jobs compared, and their data files
   * - ``save_overview_layout(scope, key, layout, reason)`` ✎
     - save the Overview layout of an experiment, a script, a group or a project (a project's goes in its repository)

Working with the person
~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :widths: 40 60

   * - ``log_note(message, level, jobs)``
     - write to the activity log the person watches: the plan, progress, findings, a question
   * - ``my_session()``
     - this agent session: its id, its settings, the jobs and pipelines it started
