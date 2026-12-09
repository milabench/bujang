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

Connect an agent
----------------

.. code-block:: bash

   claude mcp add --transport http bujang http://127.0.0.1:8765/mcp --header "X-Agent-Name: my-agent"

See :doc:`/GettingStarted/agents` for what agents can do.
