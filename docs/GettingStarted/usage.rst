Usage
=====

Cheatsheet: what you might want to do, and how. Most of it is also in the UI: the **Setup Guide**
(``/setup``) and the **Settings** page (``/settings``) run the same code with buttons.


Walk through the first setup
----------------------------

Open ``http://127.0.0.1:8765/setup``. One step per page: the folders, the ssh config of the
clusters, a first login (MFA prompts answered in the page), a first job (``hello_world.sh``,
followed until it ends), secrets, and an agent. Each step has its link: ``<server>/setup#connect``.


Start the server
----------------

.. code-block:: bash

   bujang serve                                     # http://127.0.0.1:8765: API + UI + MCP endpoint at /mcp
   bujang serve --port 8080 --config ~/clusters.yaml
   bujang serve --no-mcp                            # without the MCP endpoint
   bujang serve --fake-slurm                        # + the fake Slurm of a local cluster


Pick, or change, the job folder
-------------------------------

.. code-block:: bash

   bujang init                                      # asks; default: the current folder
   bujang init --job-folder ~/bujang/jobs --workdir '~/scratch/bujang' --yes

The job folder is where bujang mirrors every job (logs, outputs, metadata), next to its database and
secrets. It is written to ``~/.config/bujang/config.yaml`` (``local_cache``);
``BUJANG_LOCAL_CACHE`` wins over it. Jobs already in the old folder are not moved. ``--workdir`` is
the folder of the jobs on the clusters that do not set their own ``remote_folder``.


Give my job scripts a secret (an API token)
-------------------------------------------

.. code-block:: bash

   bujang secret add HF_TOKEN                       # hidden prompt, asked twice
   pass show hf | bujang secret add HF_TOKEN --stdin
   bujang secret add HF_TOKEN --force               # replace it

Scripts use it as ``{{ secrets.HF_TOKEN }}``, replaced when the job is submitted. It is stored in
``<job folder>/.secrets`` (mode 0600). An environment variable of the same name wins; Bitwarden and
your own command work too, see :ref:`secrets`.


Set up ssh for a plugin's clusters
----------------------------------

.. code-block:: bash

   bujang ssh show    --plugin mila                 # print the block it would add
   bujang ssh install --plugin mila --set MILA_USER=me --set ALLIANCE_USER=me2 --dry-run
   bujang ssh install --plugin mila --set MILA_USER=me --set ALLIANCE_USER=me2
   bujang ssh remove  --plugin mila                 # undo

* The block goes at the end of ``~/.ssh/config`` between ``# >>> bujang:<plugin> ...`` /
  ``# <<< bujang:<plugin> <<<`` anchors; installing again updates it.
* The file is backed up first (``<file>.bujang-<YYYYmmdd-HHMMSS>.bak``, ``--no-backup`` to skip) and
  the diff is printed.
* **Your own entries win** and are never edited: the block leaves out the options you set for a host
  (so yours is the only ``IdentityFile``), and copies the options of a host of yours with another
  alias but the same ``HostName`` and ``Port``. ``Match`` sections and ``Include``\ d files are not
  read. ``--dedupe`` removes other copies of the block.
* The placeholder values (``MILA_USER``) are remembered in the block, else read from your entries,
  else asked for.

Same on the Settings page: ``<server>/settings#ssh``.


Add my own cluster
------------------

.. code-block:: bash

   bujang cluster add mycluster --remote-folder '~/scratch/bujang' --profile short='--gpus=1 --time=1:00:00'
   bujang cluster list                              # every cluster, its profiles, the file it comes from
   bujang cluster remove mycluster

``mycluster`` is a host of your ``~/.ssh/config``. It writes ``~/.config/bujang/cluster-mycluster.yaml``
and tests the connection. See :doc:`/UserGuide/configuration`.


Check that bujang reaches my clusters
-------------------------------------

.. code-block:: bash

   bujang ssh test                                  # every cluster and data mover
   bujang ssh test mila --json

Read only. For each host: an open ControlMaster (``ssh -O check``), a connection without prompts
(auth / MFA, host key, DNS, timeout and refused told apart), the Slurm commands and the remote
folder. Exit code 0 when every host passes.


Log in to a cluster with MFA
----------------------------

**Connect** on the jobs page (or ``ssh <alias>`` in a terminal) opens the shared connection; the MFA
prompts are answered in the page. bujang only syncs a cluster it can reach without a prompt: when
jobs run on one it cannot, the button turns into **Reconnect**.

Every ssh, rsync and scp of bujang runs with ``BatchMode=yes``: none of them ever answers an MFA prompt (an
unanswered prompt counts as a failed passcode, and enough of them lock the token). A cluster that refuses
the login waits: nothing goes to it until you log in again (Connect, or ``ssh <alias>`` in a terminal),
and the jobs page keeps listing the jobs of the local copy.


Try bujang without a cluster
----------------------------

.. code-block:: bash

   bujang serve --fake-slurm

with ``clusters: {here: {ssh: local}}`` in ``~/.config/bujang/config.yaml``: the jobs run on this
machine, on bujang's fake Slurm. See :doc:`/UserGuide/fakeslurm`.


Wait for jobs from a shell
--------------------------

.. code-block:: bash

   bujang wait train_ab12cd34                       # until the job ends
   bujang wait train_ab12cd34 eval_ef56ab78 --all --timeout 3600


Check a running job's output for problems
-----------------------------------------

.. code-block:: bash

   python -m bujang.instrumentation.validation ~/bujang/jobs/train_ab12cd34/output --watch 60 --exit-on error

NaN losses, stalls, hung collectives, idle or overheated GPUs, a slow data loader, ... See
:ref:`validation`.


Rebuild the views of the job folder
-----------------------------------

.. code-block:: bash

   bujang organize --dry-run                        # what would change
   bujang organize                                  # clusters/, experiments/, groups/, projects/ links

See :doc:`/UserGuide/job_folder`.


Clean up the job folder
-----------------------

.. code-block:: bash

   bujang cleanup --dry-run                         # job folders older than 7 days without data
   bujang cleanup --min-age-days 30 --yes

Archiving an experiment and removing the jobs that never ran are on the Janitor page
(``/janitor#cleanup``), see :ref:`archiving`.


Connect a coding agent
----------------------

See :ref:`connect-an-agent`.
