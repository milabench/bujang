bujang.cli
==========

The ``cli`` package provides the command-line entry points of bujang.
The main entry point is ``bujang <subcommand>``; ``bujang <subcommand> --help`` lists every option.

See :doc:`/GettingStarted/install` and :doc:`/GettingStarted/usage` for what to use them for.

Setup
-----

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Command
     - Description
   * - ``bujang init``
     - Pick the job folder: where bujang keeps the jobs (logs, outputs, metadata) on this machine. ``--job-folder``, ``--workdir``, ``--yes``.
   * - ``bujang cluster add <name>``
     - Add a cluster (``~/.config/bujang/cluster-<name>.yaml``), then test the connection. ``--remote-folder``, ``--profile NAME='--sbatch --args'``, ``--scripts``, ``--fake-slurm``, ``--setup``.
   * - ``bujang cluster list``
     - The clusters, their profiles and the file they come from.
   * - ``bujang cluster remove <name>``
     - Remove a cluster added by ``bujang cluster add``.
   * - ``bujang secret add <NAME>``
     - Add or update a secret, used by scripts as ``{{ secrets.NAME }}``. ``--stdin``, ``--force``.
   * - ``bujang ssh show``
     - Print the ``~/.ssh/config`` block of each plugin (what ``install`` would write). ``--plugin``, ``--set``.
   * - ``bujang ssh install``
     - Add or update the plugin blocks in the ssh config. ``--plugin``, ``--set KEY=VALUE``, ``--dry-run``, ``--no-backup``, ``--dedupe``.
   * - ``bujang ssh remove``
     - Remove the plugin blocks from the ssh config. ``--plugin``.
   * - ``bujang ssh test [CLUSTER ...]``
     - Connect to every cluster, read only, never prompts. ``--plugin``, ``--json``.

Server
------

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Command
     - Description
   * - ``bujang serve``
     - The API, the UI and the MCP endpoint on ``127.0.0.1:8765``. ``--host``, ``--port``, ``--config``, ``--no-mcp``, ``--fake-slurm``.
   * - ``bujang dev``
     - Development: the API with auto-reload and the UI dev server with hot reload. ``--port``, ``--ui-port``, ``--config``, ``--plugins``, ``--no-mcp``.
   * - ``bujang service serve``
     - ``bujang serve`` as a user service (systemd on Linux, launchd on macOS). ``--port``, ``--env``, ``--config``, ``--print``, ``--uninstall``.
   * - ``bujang service slurm``
     - The fake Slurm server as a user service, and its shims (``sbatch``, ``squeue``, ...). ``--add-to-path``, ``--env``, ``--uninstall``.
   * - ``bujang service status``
     - The installed bujang, the latest release and the state of its user services.
   * - ``bujang service update``
     - Upgrade bujang from PyPI and restart its running services. ``--check``, ``--unit``.
   * - ``bujang service rebuild``
     - A source checkout (editable install): build its UI (``npm run build:app``) and restart its running services. ``--pull``, ``--sync``, ``--no-build``, ``--unit``.
   * - ``bujang service auto-update``
     - Update bujang periodically (a user timer running ``bujang service update``). ``--on-calendar``, ``--delay``, ``--run-now``, ``--uninstall``.

Jobs and the job folder
-----------------------

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Command
     - Description
   * - ``bujang wait <id> [<id> ...]``
     - Wait until one (or all, ``--all``) of the jobs ends. ``--timeout``, ``--poll``, ``--url``, ``--agent``.
   * - ``bujang organize``
     - Rebuild the organizer folders (``clusters/``, ``experiments/``, ...: symlinks into ``jobs/``). ``--dry-run``, ``--verbose``.
   * - ``bujang cleanup``
     - Remove old job folders without data from the local cache. ``--min-age-days``, ``--marker``, ``--dry-run``, ``--yes``.
   * - ``bujang slurm <command> ...``
     - The fake Slurm by hand: ``sbatch``, ``squeue``, ``sacct``, ``scontrol``, ``scancel``, ``sinfo``, ``shims`` or ``serve``.

Upgrades
--------

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Command
     - Description
   * - ``bujang migrate code <paths>``
     - Rewrite code and job scripts written for an older bujang (a diff without ``--write``). ``--since``, ``--check``, ``--list``.
   * - ``bujang migrate db``
     - Bring the SQLite files of the local cache (``state.db``, ``fakeslurm.db``) to the installed bujang. ``--write``, ``--check``.
