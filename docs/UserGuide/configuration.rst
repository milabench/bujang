Configuration
=============

bujang reads its configuration from three places. Most setups only touch the first one.

.. code-block:: text

   ~/.config/bujang/                 YOUR FILES: every *.yaml here is read, in name order
     config.yaml                     settings (job folder, workdir, ...): written by `bujang init` and the Settings page
     cluster-<name>.yaml             a cluster: written by `bujang cluster add` (any file name works)

   <plugin>/config/                  A PLUGIN (pip install bujang[mila]), read-only
     clusters.yaml                   {name: cluster}
     profiles/<cluster>.yaml         the profiles of a cluster, named by its `profiles:` key
     scripts/<cluster>/              its scripts (*.sh) and pipelines (pipeline/*.json), named by its `scripts:` key
     ssh_config                      ~/.ssh/config entries, installed by `bujang ssh install`

   <job folder>/                     DATA: `local_cache`, chosen by `bujang init` (~/.local/share/bujang by default)
     profiles.yaml                   profiles saved from the UI
     scripts/<cluster>/              scripts and pipelines saved from the UI (searched first)
     secrets.toml  or  .secrets      secrets for {{ secrets.NAME }}
     jobs/  clusters/  experiments/  the jobs, see Job folder
     state.db  bujang.db  fakeslurm.db

Everything about a cluster lives under its name: how to reach it, its profiles, its scripts.

.. code-block:: bash

   bujang init                                    # the job folder -> config.yaml
   bujang cluster add mycluster --remote-folder '~/scratch/bujang' --profile short='--gpus=1 --time=1:00:00'
   bujang cluster list                            # every cluster and the file it comes from

``GET /api/slurm/config/sources`` (and the Settings page) shows each file that was read and where
each cluster and profile came from.

A cluster file
--------------

.. code-block:: yaml

   # ~/.config/bujang/cluster-mycluster.yaml
   clusters:
     mycluster:
       ssh: mycluster                    # host alias in ~/.ssh/config (default: the cluster name); `local`: this machine
       remote_folder: ~/scratch/bujang   # job folders on the cluster (default: the `workdir` setting)
       proxy: true                       # compute nodes reach the internet through an ssh SOCKS proxy to the login node
       internet: false                   # whether the compute nodes reach the internet (agents structure their jobs on it)
       datamover: mycluster/datamover/datamover  # ssh-step profile for downloads / installs when `internet: false`
       login_host: login-1               # hostname the compute nodes ssh back to (default: $SLURM_SUBMIT_HOST); `local`: none
       login: mycluster.example.org      # public login hostname, shown only
       early_sync_source: "/tmp/{job_id}/output/"   # this cluster's early_sync_source / early_sync_host (see Settings)
       local_folder: .                   # under the job folder (default .)
       profiles: profiles/mycluster.yaml # its profiles, inline or a file relative to this one
       scripts: scripts/mycluster        # its scripts and pipelines, a folder or a list, relative to this file
   global_scripts: scripts/common        # scripts and pipelines of every cluster
   default_cluster: mycluster            # any other top-level key is a setting (see Settings)

Every ``*.yaml`` in ``~/.config/bujang/`` and every file given to ``--config`` (or ``BUJANG_CONFIG``) is
read this way, whatever its name. A plugin, or a folder given to ``--config``, is a folder with a
``clusters.yaml`` holding ``{name: cluster}`` without the ``clusters:`` key; its other ``*.yaml`` files are
read like the file above.

Profiles
--------

A profile is a named set of sbatch arguments, picked at submission. They are listed under the
cluster, and can be grouped (by node type, partition, ...); a group adds a level to the name.

.. code-block:: yaml

   # profiles/mycluster.yaml
   short-gpu: [--gpus=1, --time=1:00:00]          # mycluster/short-gpu

   login:                                         # mycluster/login: a step run over ssh, outside of slurm
     executor: ssh
     hosts: [login-1]                             # ssh aliases, one is picked

   h100:                                          # a group: mycluster/h100/1-gpu, mycluster/h100/full-node
     description: 4x H100 80GB                    # shown in the UI
     profiles:
       1-gpu: [--gpus-per-node=h100:1, --cpus-per-task=12, --time=3:00:00]
       full-node:
         args: [--gpus-per-node=h100:4, --exclusive]
         description: the whole node

A profile is a list of arguments, or ``{args, executor, hosts, description}``; a group is
``{description, profiles}``. Pipelines and the UI name a profile ``<cluster>/<group>/<name>`` (or
``<cluster>/<name>``, or just ``<name>``: the first match). Profiles saved from the UI go to
``<job folder>/profiles.yaml`` and win.

Scripts and pipelines
---------------------

A scripts folder holds scripts (``*.sh``, ``*.sbatch``, ``*.bash``) and pipelines (``pipeline/*.json``).
They are searched in this order, and the first file with a name wins:

1. the scripts saved from the UI: ``<job folder>/scripts/<cluster>/``
2. the cluster's ``scripts`` folders, your files before the plugins
3. the shared folders: ``global_scripts``, and bujang's built-in examples

A pipeline names its scripts by file name (``run.sh``); ``<cluster>/run.sh`` picks one cluster's copy.
Files starting with ``_`` are helpers the scripts source, not listed.

Names (bujang.names) are checked when saved, from the UI or by an agent: a name is a letter or a digit,
then letters, digits and ``. _ @ + = , -`` (100 characters at most). A script is ``[<project>:][<cluster>/]<name>.sh``,
a profile ``[<project>:][<cluster>/[<group>/]]<name>``, and a pipeline a file name, ``[<project>:]<name>``
(no ``/``, no ``.json``: its steps say where they run). A job name (``job_name``) is letters, digits and
``. _ -``. Job ids and pipeline run ids name folders, here and on the clusters: whatever a name holds,
they are made of ``[A-Za-z0-9._-]`` only.

The examples (bujang's built-in scripts and pipelines, and the files named ``*_example*``, such as
the Mila plugin's) can be left out of the lists: ``show_examples: false`` (Settings page, Folders card).
They are still found by name, so the pipelines and jobs using them keep working. The scripts saved
from the UI are always listed.

See :doc:`Job scripts </UserGuide/scripts>` for the ``# {START}`` / ``# {END}`` placeholders and the script
arguments, and :doc:`Examples </UserGuide/examples>` for the scripts and pipelines that come with bujang and the
Mila plugin.

Merge order
-----------

Later wins:

.. code-block:: text

   built-in defaults  <  plugins (by name)  <  ~/.config/bujang/*.yaml (by name)  <  BUJANG_CONFIG / --config  <  explicit fields
   (bujang/defaults)     (bujang.plugins        your files                            extra files or dirs          (BujangConfig(...)
                          entry points)                                                                             in code)

A cluster defined twice is merged key by key, its ``profiles`` profile by profile, and its ``scripts``
add up (the later folder first). So a small file can change a plugin cluster without copying it:

.. code-block:: yaml

   # ~/.config/bujang/mila.yaml
   clusters:
     mila:
       remote_folder: ~/scratch/me/bujang
       profiles:
         quick: [--time=0:10:00]         # added to the plugin's profiles
       scripts: ~/research/mila-scripts  # searched before the plugin's

Settings (``local_cache``, ``default_cluster``, ...) work the other way round: a ``BUJANG_<FIELD>``
environment variable or an explicit field wins over the files.

.. note:: The former layout

   Still read, for older files: a cluster's ``nodes`` (node types and their ``chunks``, each chunk a
   profile in the group of its node type), top-level ``profiles`` (``{name: args | {cluster, args}}``,
   on the default cluster without ``cluster``), top-level ``scripts`` / a config folder's ``scripts/``
   (``<dir>/<cluster>/`` and ``<dir>/common/``), and a config folder's ``profiles.yaml``.

Settings
--------

Any ``BujangConfig`` field (``bujang/config.py``) can go in a user file, or in a ``BUJANG_<FIELD>``
environment variable. The common ones:

.. list-table::
   :header-rows: 1

   * - Setting
     - Default
     - What it is
   * - ``local_cache``
     - ``~/.local/share/bujang``
     - the job folder on this machine (``bujang init``)
   * - ``workdir``
     - ``~/scratch/bujang``
     - job folders on the clusters that do not set ``remote_folder``
   * - ``show_examples``
     - ``true``
     - list the example scripts and pipelines (built-in, ``*_example*``); ``false``: hidden from the lists, still found by name
   * - ``jobs_merged``
     - ``true``
     - Jobs page: the active and the persisted jobs in one table; ``false``: one table for each (Settings page, Display card)
   * - ``mcp_instructions``
     - built-in text
     - what the MCP server tells an agent when it connects (Settings page, Agents card; at most 4000 characters); empty: the built-in instructions
   * - ``overview_layout``
     - built-in
     - the default layout of the Overview tab of the jobs (``{panels: [...]}``, see :ref:`Overview layout <overview-layout>`); a layout saved for an experiment or a script, or given by a plugin, wins over it
   * - ``default_cluster``
     - the first one
     - cluster used when a request does not name one
   * - ``plugins``
     - all installed
     - plugins to load, ``BUJANG_PLUGINS=mila``; empty: none
   * - ``sync_interval``
     - ``30``
     - seconds between two syncs of a cluster with unfinished jobs (see :doc:`Sync and book keeping </Contributing/sync>`)
   * - ``status_interval``
     - ``60``
     - seconds between two status checks of a cluster with unfinished jobs: their accounting, the state of the ssh steps
   * - ``book_keeping_interval``
     - ``3600``
     - seconds between two clean-ups of the remote job folders of a cluster
   * - ``book_keeping_slow_rsync``
     - ``2.5``
     - a full rsync of a cluster slower than this (seconds) asks for its book keeping; ``0``: never
   * - ``book_keeping_min_interval``
     - ``300``
     - ... at most once per this many seconds per cluster
   * - ``min_refresh_interval``
     - ``30``
     - the clusters are asked the same thing at most once per this many seconds, whoever asks: a full rsync (full sync, Refresh, book keeping), ``squeue``, ``sinfo``, the rsync of one job; ``0``: no limit
   * - ``connection_recheck``
     - ``600``
     - no connection, no sync: the full sync and the book keeping skip a cluster that cannot be reached without a prompt (no open ControlMaster and ``ssh -o BatchMode=yes`` fails); it is tried again after this many seconds, at once after a Connect login or a Refresh (a cluster that refused the login, MFA, is not: it waits for a login)
   * - ``task_history_days``
     - ``30``
     - days of history of the background tasks kept in ``state.db`` (Janitor page)
   * - ``slow_request_seconds``
     - ``1``
     - requests slower than this go in that history too, ``0``: none
   * - ``early_sync_source``
     - ``/tmp/{job_id}/output/``
     - folder of the compute node the **Early Sync** button of a running job copies to its ``output/`` (**Auto**, next to it: again and again while the job runs and the page is open, every twice the time the last sync took); the default is ``output/`` of ``$BUJANG_TMP_DIR``, where the examples write their results (``{batch_host}``, ``{job_id}``, ``{jr_job_id}`` are replaced); ``null`` / empty: no early sync
   * - ``early_sync_host``
     - none
     - ssh host of the compute node, e.g. ``{batch_host}.example.org``; none: through the login node, with ``srun --overlap`` in the job
   * - ``early_sync_timeout``
     - ``300``
     - seconds the early sync (compute node → this machine) may take
   * - ``attachment_max_mb``
     - ``100``
     - files attached to a submission, in all, ``0``: no limit
   * - ``experiment_argument``
     - ``EXPERIMENT``
     - script argument that names the experiment of a job
   * - ``project_argument``
     - ``BUJANG_PROJECT``
     - script argument that names the project of a job, see :ref:`Projects <projects>`
   * - ``project_organizers``
     - ``experiments``, ``groups``
     - organizers whose folders of a project's jobs are made in the project folder (relative links to its ``jobs/``), not in the local cache
   * - ``project_folder``
     - ``bujang``
     - folder made inside a registered repository for the links to its jobs (the default of the Projects page)
   * - ``organizers``
     - ``clusters``, ``experiments``, ``groups``, ``projects``, then the plugins'
     - views of ``jobs/``, see :doc:`Job folder </UserGuide/job_folder>`
   * - ``artifact_dirs``
     - ``output``
     - job sub-folders the UI may serve
   * - ``data_rows_latest``
     - ``true``
     - the plots get at most ``limit`` rows of the data files (50000 by default): the latest ones, so a running job's plots follow it; ``false``: the first ones. A request chooses with ``?order=latest`` or ``?order=first``
   * - ``dashboard_cache``
     - ``true``
     - keep the rows of the charts of a collection (an experiment, a group, a project, a dashboard) in ``<local_cache>/.cache/dashboard/``: a page gets them at once; after a sync changed the data files it gets the previous rows while they are rebuilt in the background, then the new ones. ``false``: each request reads the data files of every job again
   * - ``dashboard_cache_interval``
     - ``120``
     - seconds between two runs of the ``dashboard cache`` task, which rebuilds the stale entries used in the last day before a page asks for them; ``0``: only when a page asks
   * - ``dashboard_cache_days``
     - ``7``
     - an entry of the dashboard cache not used for this many days is removed
   * - ``data_tail_reader``
     - ``false``
     - keep the JSON lines data files parsed in memory and read only what each sync added (the schema of a 60 MB file: 8 ms after a sync instead of 4 s); ``false``: each request reads the files again. Turned on and off without a restart
   * - ``data_tail_max_rows``
     - ``500000``
     - rows the tail reader keeps in memory, about 1.7 KB each (the files read least recently are dropped); each file keeps its last 100000, a request for more reads the file
   * - ``secrets_dir``
     - the job folder
     - where ``secrets.toml`` / ``.secrets`` live

Other environment variables: ``BUJANG_CONFIG`` (extra files or directories, ``:`` separated, same as
``--config``) and ``BUJANG_USER_CONFIG_DIR`` (another folder instead of ``~/.config/bujang``, empty: none).

In code, ``BujangConfig.from_env()`` reads all of the above;
``BujangConfig.from_env(extra_config_paths=["config/clusters.yaml"])`` adds a host's own files after
the ``BUJANG_CONFIG`` ones instead of replacing them.

.. _secrets:

Secrets
-------

``{{ secrets.NAME }}`` in a script is replaced at submission. The first source that has the name wins:

1. the environment (``NAME``)
2. Bitwarden (``bw``), when it is unlocked: ``BW_SESSION``, scoped by ``BUJANG_BW_COLLECTION``
3. ``<job folder>/secrets.toml`` (its ``[dev]`` section, after ``[common]``), or else ``<job folder>/.secrets`` (``NAME=value`` lines)
4. the command in ``BUJANG_SECRET_CMD``

``bujang secret add NAME`` adds one to ``.secrets`` (add it to ``secrets.toml`` by hand if you use that file). In code: ``BujangConfig(bitwarden_collection=..., bitwarden_session=...)``,
or ``create_default_store(root, collection=..., session=...)`` for the same chain.
