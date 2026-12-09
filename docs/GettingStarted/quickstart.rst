Quick start
===========

.. tip::

   The only requirement on the cluster side: ``ssh <cluster>`` works from this machine without a
   prompt (keys, an agent, or a ControlMaster for clusters with MFA). Nothing is installed on the
   cluster.

Install
-------

.. tab-set::

   .. tab-item:: Service (Linux, macOS)

      A user service that starts with your session and updates itself (systemd on Linux, launchd
      on macOS; no sudo, installs uv when missing):

      .. code-block:: bash

         curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash
         # with the Mila clusters plugin
         curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash -s -- --extras mila

   .. tab-item:: uv tool

      .. code-block:: bash

         uv tool install bujang             # API + UI + MCP
         uv tool install "bujang[mila]"     # + the Mila clusters plugin
         bujang init                        # pick the job folder

   .. tab-item:: From Source

      .. code-block:: bash

         git clone https://github.com/milabench/bujang.git
         cd bujang
         uv sync --all-extras
         uv run bujang init

Set up the clusters
-------------------

.. tab-set::

   .. tab-item:: From a plugin

      A plugin ships the ``~/.ssh/config`` entries, profiles and scripts of its clusters:

      .. code-block:: bash

         bujang ssh install --plugin mila --set MILA_USER=me --set ALLIANCE_USER=me2
         bujang ssh test

   .. tab-item:: Your own cluster

      Any host of your ``~/.ssh/config`` with Slurm:

      .. code-block:: bash

         bujang cluster add mycluster --remote-folder '~/scratch/bujang' --profile short='--gpus=1 --time=1:00:00'
         bujang ssh test mycluster

   .. tab-item:: This machine (fake Slurm)

      No cluster at hand: run the jobs here, on bujang's fake Slurm.

      .. code-block:: bash

         bujang serve --fake-slurm

      and add ``here: {ssh: local}`` to the ``clusters`` of ``~/.config/bujang/config.yaml``
      (see :doc:`/UserGuide/fakeslurm`).

Secrets used by the job scripts as ``{{ secrets.NAME }}``:

.. code-block:: bash

   bujang secret add HF_TOKEN

Run
---

.. code-block:: bash

   bujang serve      # http://127.0.0.1:8765: UI + API + MCP endpoint at /mcp

.. tip::

   Open ``http://127.0.0.1:8765/setup``: the Setup Guide walks through the folders, the ssh
   config, a first login (MFA prompts answered in the page), a first job and an agent.

Submit a job
------------

Open **Submit Job** (``http://127.0.0.1:8765/jobs/submit``), pick a cluster and a profile, choose a
script template (``hello_world.sh`` to start) and press **Submit Job**. The arguments of the script
show as a form; see :doc:`/UserGuide/scripts`.

The job then appears on the **Jobs** page, refreshed every 30 s: its status, cluster, partition and
time limit, with the steps of a pipeline marked and a rerun button once it has ended. Click a job for
its logs and plots.

.. figure:: /_static/screenshots/jobs.png
   :alt: The Jobs page
   :width: 100%

   The Jobs page: every job of every cluster, filtered by cluster, experiment or project.

.. _connect-an-agent:

Connect an agent
----------------

``bujang serve`` has an MCP endpoint at ``http://127.0.0.1:8765/mcp`` (streamable HTTP). Every
connection is an agent session, shown on the Agent Activity page; the ``X-Agent-Name`` header names
the agent there (else the name the client gives, else ``BUJANG_AGENT_NAME``).

.. tab-set::

   .. tab-item:: Claude Code

      .. code-block:: bash

         claude mcp add --transport http bujang http://127.0.0.1:8765/mcp --header "X-Agent-Name: claude"

      ``--scope project`` writes it to the ``.mcp.json`` of the repository instead, to share it.

   .. tab-item:: Codex

      ``~/.codex/config.toml``:

      .. code-block:: toml

         [mcp_servers.bujang]
         url = "http://127.0.0.1:8765/mcp"
         http_headers = { "X-Agent-Name" = "codex" }

   .. tab-item:: Gemini CLI

      ``~/.gemini/settings.json`` (or ``.gemini/settings.json`` in the repository):

      .. code-block:: json

         {
           "mcpServers": {
             "bujang": {
               "httpUrl": "http://127.0.0.1:8765/mcp",
               "headers": {"X-Agent-Name": "gemini"}
             }
           }
         }

   .. tab-item:: Cursor

      ``~/.cursor/mcp.json`` (or ``.cursor/mcp.json`` in the repository):

      .. code-block:: json

         {
           "mcpServers": {
             "bujang": {
               "url": "http://127.0.0.1:8765/mcp",
               "headers": {"X-Agent-Name": "cursor"}
             }
           }
         }

   .. tab-item:: VS Code

      ``.vscode/mcp.json`` of the repository (GitHub Copilot agent mode):

      .. code-block:: json

         {
           "servers": {
             "bujang": {
               "type": "http",
               "url": "http://127.0.0.1:8765/mcp",
               "headers": {"X-Agent-Name": "copilot"}
             }
           }
         }

   .. tab-item:: Copilot CLI

      .. code-block:: bash

         copilot mcp add --transport http --header "X-Agent-Name: copilot-cli" bujang http://127.0.0.1:8765/mcp

      or ``~/.copilot/mcp-config.json`` (``.mcp.json`` or ``.github/mcp.json`` in the repository):

      .. code-block:: json

         {
           "mcpServers": {
             "bujang": {
               "type": "http",
               "url": "http://127.0.0.1:8765/mcp",
               "headers": {"X-Agent-Name": "copilot-cli"},
               "tools": ["*"]
             }
           }
         }

   .. tab-item:: Antigravity

      ``~/.gemini/config/mcp_config.json`` (or ``.agents/mcp_config.json`` in the repository; in the
      IDE: agent panel, ``...``, MCP Servers, Manage MCP Servers, View raw config):

      .. code-block:: json

         {
           "mcpServers": {
             "bujang": {
               "serverUrl": "http://127.0.0.1:8765/mcp",
               "headers": {"X-Agent-Name": "antigravity"}
             }
           }
         }

      The Antigravity CLI: ``agy mcp add --type http -H "X-Agent-Name: antigravity" bujang http://127.0.0.1:8765/mcp``.

   .. tab-item:: opencode

      ``opencode.json`` of the repository (or ``~/.config/opencode/opencode.json``):

      .. code-block:: json

         {
           "mcp": {
             "bujang": {
               "type": "remote",
               "url": "http://127.0.0.1:8765/mcp",
               "headers": {"X-Agent-Name": "opencode"}
             }
           }
         }

   .. tab-item:: stdio (any client)

      For a client that only starts MCP servers as commands: a separate process that talks to the
      bujang server over HTTP, one session per process.

      .. code-block:: json

         {
           "mcpServers": {
             "bujang": {
               "command": "uvx",
               "args": ["--from", "bujang[mcp]", "python", "-m", "bujang.mcp_server",
                        "--url", "http://127.0.0.1:8765"],
               "env": {"BUJANG_AGENT_NAME": "my-agent"}
             }
           }
         }

.. note::

   The file formats above are the clients' own and change with their versions: when one does not
   load, check the client's MCP documentation for a streamable HTTP server with headers.

Where the server runs
~~~~~~~~~~~~~~~~~~~~~

.. tab-set::

   .. tab-item:: This machine

      The default: ``bujang serve`` listens on ``127.0.0.1``, the agent connects to
      ``http://127.0.0.1:8765/mcp``.

   .. tab-item:: Another machine

      bujang runs on a workstation, the agent on a laptop. Keep the server on ``127.0.0.1`` (anyone
      who reaches the endpoint can submit jobs) and forward the port over ssh:

      .. code-block:: bash

         ssh -N -L 8765:127.0.0.1:8765 workstation

      then use ``http://127.0.0.1:8765/mcp`` as above.

   .. tab-item:: Embedded / own port

      A host app mounts the endpoint itself (``mcp_server.mount(app, ...)``), or runs it on its own
      port (``mcp_server.serve_in_background(app)``, ``BUJANG_MCP_PORT``, 5002 by default), or as a
      standalone HTTP process:

      .. code-block:: bash

         python -m bujang.mcp_server --http --url http://127.0.0.1:8765 --port 5002

      See :doc:`/GettingStarted/agents`.

What the agent may do
~~~~~~~~~~~~~~~~~~~~~

Environment variables of the process that serves the endpoint (``bujang serve``, or the
``bujang.mcp_server`` process):

.. list-table::
   :header-rows: 1

   * - Variable
     - Effect
   * - ``BUJANG_MCP_READONLY=1``
     - monitoring only: no submit, cancel, rerun, nor saved templates, pipelines and profiles
   * - ``BUJANG_MCP_CLUSTERS=mila,fir``
     - the clusters the agent may submit to (all by default)
   * - ``BUJANG_MCP_CANCEL_ANY=1``
     - the agent may cancel jobs it did not submit
   * - ``BUJANG_MCP_WAIT_MAX=240``
     - longest ``wait_for_jobs`` call, in seconds (under the client's tool timeout)
   * - ``BUJANG_MCP_INSTRUCTIONS``
     - what the agents are told when they connect (also the ``mcp_instructions`` setting, Settings
       page, Agents card)
   * - ``BUJANG_SERVE_MCP=0``
     - no MCP endpoint at all (``bujang serve --no-mcp``)

.. tip::

   Jobs take longer than a tool call. ``wait_for_jobs`` waits a few minutes, then gives a
   ``bujang wait <ids> --url ...`` command: an agent that can run background shell tasks (Claude
   Code, for example) runs it, ends its turn, and is called back when a job ends.

See :doc:`/GettingStarted/agents` for the tools and what agents can do.
