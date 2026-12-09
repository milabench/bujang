Agents (MCP server)
===================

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

.. code-block:: bash

   claude mcp add --transport http bujang http://127.0.0.1:8765/mcp --header "X-Agent-Name: my-agent"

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
