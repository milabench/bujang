Usage
=====

Run the default server
----------------------

.. code-block:: bash

   bujang init                          # pick the job folder (asks; default: the current folder)
   bujang secret add HF_TOKEN           # hidden prompt; scripts use {{ secrets.HF_TOKEN }}
   bujang serve                         # http://127.0.0.1:8765: API + UI + MCP endpoint at /mcp
   bujang serve --config ~/clusters.yaml --port 8080
   bujang serve --no-mcp                # without the MCP endpoint
   bujang cleanup --dry-run             # old job folders of the local cache without data
   bujang ssh install --plugin mila --set MILA_USER=me --set ALLIANCE_USER=me2   # ~/.ssh/config entries
   bujang ssh test                      # can bujang reach every cluster?

Job folder and secrets (``bujang init``, ``bujang secret``)
-----------------------------------------------------------

``bujang init`` picks the job folder, the folder of this machine where bujang mirrors every job
(logs, outputs, metadata) and keeps its database and secrets. It writes ``local_cache`` to
``~/.config/bujang/config.yaml``, the user file every command and server reads, and creates the
folder. ``--job-folder PATH`` skips the question, ``--workdir`` sets the remote folder of the
clusters that do not give their own ``remote_folder``. ``BUJANG_LOCAL_CACHE`` still wins over the
file. Jobs already in the old folder are not moved.

``bujang secret add NAME`` stores a secret in ``<job folder>/.secrets`` (mode 0600), where the
server reads it; job scripts use it as ``{{ secrets.NAME }}``. The value comes from a hidden
prompt (asked twice), or from stdin with ``--stdin`` (``pass show hf | bujang secret add HF_TOKEN --stdin``), never from the command line. An existing secret is kept unless ``--force``. An
environment variable of the same name wins over the file: the command warns about it.

SSH setup (``bujang ssh``)
--------------------------

The same steps, with buttons, are on the Settings page: send someone ``<server>/settings#ssh`` (every
card of the Settings and Janitor pages has such a link, the icon next to its title copies it).

Plugins can ship the ``~/.ssh/config`` entries of their clusters. ``bujang ssh`` manages them:

.. code-block:: bash

   bujang ssh show    --plugin mila                    # print the block
   bujang ssh install --plugin mila --set MILA_USER=me --set ALLIANCE_USER=me2
   bujang ssh remove  --plugin mila                    # undo
   bujang ssh test    [CLUSTER ...] [--json]           # connect to each cluster, read only

- ``install`` writes the block between ``# >>> bujang:<plugin> <version> ...`` / ``# <<< bujang:<plugin> <<<``
  anchors, at the end of the file, and replaces it on the next install (an update). The placeholder values
  are remembered in the block (``# bujang-vars:``), else read in your own entries (the ``User`` of these hosts,
  when they agree), prompted for on a terminal, an error otherwise.
- Every write backs the file up first (``<file>.bujang-<YYYYmmdd-HHMMSS>.bak``, ``--no-backup`` to skip),
  prints the diff (``--dry-run``: only the diff), keeps the file mode, line endings and everything
  outside the anchors, and checks each alias with ``ssh -G``.
- **Your own entries win** and are never edited nor removed: the block stays after them (ssh uses the first
  value it finds for each option; an update moves the block back to the end), and leaves out the options
  they set for a host, so that yours is the only ``IdentityFile`` offered. A host of yours with another
  alias but the same ``HostName`` and ``Port`` counts too: its options are copied in the block, before the
  plugin's (not its forwards), and refreshed by the next install. ``install`` and the Settings page tell,
  per host, which options are yours. A bare ``Host *`` still applies, but is not part of the merge;
  ``Match`` sections and ``Include``\ d files are not read. ``--dedupe`` removes other copies of the block.
- ``test`` checks, for every cluster and ssh executor host (data movers): an open ControlMaster
  connection (``ssh -O check``), a connection without prompts (BatchMode; auth / MFA, host key, DNS,
  timeout and refused are told apart), the Slurm commands and the remote workdir. Exit code 0 when
  every host passes. On clusters with MFA, log in once first: **Connect** on the jobs page (or ``ssh <alias>`` in a terminal).

Setup guide
-----------

The **Setup Guide** entry of the UI's side panel (``/setup``) walks a new user through the first setup,
one step per page: the folders, the ssh config of the clusters, a first login (MFA prompts answered in
the page), a first job (the built-in ``hello_world.sh``, submitted and followed until it ends), secrets,
and an agent connected to the MCP endpoint. The folder, SSH and secret steps are the Settings cards
below. The step list checks what bujang sees by itself (ssh entries installed, a connection open, a job
in the job folder, an agent session); the other steps get their check once passed with **Next**
(remembered by the browser). Each step has its link: ``<server>/setup#connect``.
