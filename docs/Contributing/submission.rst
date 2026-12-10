Submitting a job
================

What happens between the **Submit Job** button (or ``POST /api/slurm/submit``, the MCP ``submit_job`` tool, a
scheduled job, a pipeline step) and a job running on the cluster, and how its results come back. The
code is ``Bujang._submit_slurm`` (``bujang/server/service.py``); ssh steps of a pipeline go through
``_submit_ssh``, described at the end.

.. code-block:: text

    submit page / API / MCP / scheduler / pipeline
           │  POST /submit {cluster, script, sbatch_args | profile fields, files, label, experiment, project}
           ▼
    1. check        placeholders, experiment name, registered project   400 on error
    2. name         job id <job name>_<8 random>; the label, if any, resolved
    3. sbatch args  profile fields or sbatch_args, + dependency, --job-name, --comment, --output/--error
    4. resolve      {{ secrets.NAME }} → values;  # {START} / # {END} → bujang's blocks
    5. prepare      jobs/<id>/  script.sbatch  arguments.json  cmd.sh  prologue.sh  epilogue.sh  input/
           │
           │  6. rsync submit  (one rsync, creates <remote_folder>/<id>/ on the cluster)
           ▼
    login node      7. bash prologue.sh  → your prologue → bash cmd.sh → sbatch
           │                                                     │
           │  "Submitted batch job 4242"                         ▼
           ▼                                              compute node
    8. record       meta/job_id.txt, cluster.txt,          START block: BUJANG_* env, meta/, job_info.json
                    script.sh, label.txt, experiment.txt   your script
                    index + organizer folders              END block (if reached)
                                                           EXIT trap ──ssh──▶ login node: epilogue.sh
           ▲
           │  9. sync: rsync <remote_folder>/ → jobs/ every 30 s (see Sync and book keeping)

The whole submission is one task on the Janitor page (``submit``, kind ``submit``), with the rsync and the
ssh calls it made added up in it.

1. Check
--------

The script may hold ``# {START}`` and ``# {END}`` at most once each, ``# {START}`` first (see
:ref:`Script placeholders <script-placeholders>`); the experiment name, when given, is one line of
200 characters at most (it becomes a folder name). Otherwise the answer is a 400 and nothing is
created.

2. Name the job
---------------

The **job id** is the job name (the **Job Name** field, ``job_name``; ``<run>.<script>`` for a pipeline step)
and 8 random characters: ``bujang_job_ab12cd34``. It names the job folder on both sides (``jobs/<id>/`` on
this machine, ``<remote_folder>/<id>/`` on the cluster), and the job name is also the Slurm job name.

The **label** is what the job list shows. It comes from the request (``label``, a pipeline node, a group),
else from the script's ``export BUJANG_JOB_LABEL="train lr={LR}"``; ``{NAME}`` is replaced by the value of
the script argument ``NAME`` (see :ref:`Naming a job <naming-a-job>`). It does not change the job id.

3. Slurm arguments
------------------

From the request: ``sbatch_args`` as given (a profile), else the form fields (``partition``, ``nodes``,
``ntasks``, ``cpus_per_task``, ``mem``, ``time_limit``, ``gpus_per_task``, ...). bujang adds:

- ``--dependency=afterok:4242,...`` for ``dependency`` (pipelines, the Dependency field), and ``--hold`` for
  a step held until another one releases it;
- ``--job-name=<job name>``;
- ``--comment="jr_job_id=<id>"``: how ``squeue`` / ``sacct`` rows are matched to their job folder;
- ``--output=log.stdout --error=log.stderr``, relative to the job folder (the prologue ``cd``\ s into it).

The full ``sbatch ... -- <remote_folder>/<id>/script.sbatch`` line is written to ``cmd.sh``.

4. Resolve the script
---------------------

- **Secrets**: every ``{{ secrets.NAME }}`` of the script, the prologue and the epilogue is replaced by
  its value (secret store: ``.secrets``, ``secrets.toml``, Bitwarden, ...). A missing secret fails the
  submission. The resolved script only exists in ``script.sbatch`` (mode 600); everything else bujang
  keeps (``meta/script.sh``, ``arguments.json``) is taken before the secrets are resolved.
- **Blocks**: ``# {START}`` becomes bujang's START block. It exports the :ref:`environment of the
  job <environment-of-a-job>` (``BUJANG_JOB_ID``, ``BUJANG_JOB_DIR``, ``BUJANG_INPUT_DIR``,
  ``BUJANG_OUTPUT_DIR``, ``BUJANG_TMP_DIR``, ``BUJANG_WORKSPACE_DIR``), creates ``meta/``, ``output/``, the tmp
  folder and the workspace, snapshots
  ``scontrol show job`` into ``meta/job_info.json``, starts the SOCKS proxy when the cluster has
  ``proxy: true``, and sets the EXIT trap. ``# {END}`` becomes the END block. Without ``# {START}``, the
  block goes after the ``#SBATCH`` header. Each block sits between markers, so a rerun or a saved
  template can find and replace it.

5. Prepare the job folder
-------------------------

The job folder is written **on this machine first**, in ``jobs/<id>/``:

.. list-table::
   :header-rows: 1

   * - File
     - What
   * - ``script.sbatch``
     - the resolved script (secrets, blocks), mode 600
   * - ``arguments.json``
     - the script's arguments (``export NAME=value`` lines), secrets unresolved
   * - ``cmd.sh``
     - the ``sbatch`` command
   * - ``prologue.sh``
     - runs on the login node before ``sbatch``: ``cd`` into the job folder, your prologue, ``bash cmd.sh``
   * - ``epilogue.sh``
     - runs on the login node when the job ends: your epilogue, with ``BUJANG_EXIT_CODE`` and ``BUJANG_SLURM_JOB_ID``
   * - ``input/``
     - the attached files (``files``, at most ``attachment_max_mb`` in all)

The prologue and epilogue are the request's (``prologue``, ``epilogue``) or the defaults of the scripts
folder (``prologue.sh`` / ``epilogue.sh``); a pipeline step's epilogue also logs the end of the step to
the run's log.

6. Send it: ``rsync submit``
----------------------------

One ``rsync -a jobs/<id>/ <host>:<remote_folder>/<id>/`` sends the folder. It creates the remote folder
when it does not exist yet (the first job of a cluster), waits for its turn in the cluster's rsync
queue (2 minutes at most), and shows as ``rsync submit`` on the Janitor page with the bytes sent. If it
fails, the local folder it created is removed and the submission answers the error: nothing reached
Slurm.

7. Submit on the login node
---------------------------

``ssh <host> 'bash <remote_folder>/<id>/prologue.sh'`` (5 minutes at most). The prologue runs with
``set -e``: a failing step of your prologue stops the submission before ``sbatch``. Then ``cmd.sh`` runs
``sbatch``, whose ``Submitted batch job 4242`` gives the Slurm job id.

8. Record it
------------

On success, the local job folder gets ``meta/job_id.txt`` (Slurm id), ``meta/cluster.txt``,
``meta/script.sh`` (the script as given, secrets unresolved), ``meta/label.txt`` and
``meta/experiment.txt``. The job is indexed and linked in the organizer folders (``clusters/``,
``experiments/``, ...), so it is on the jobs page at once. The answer is
``{"success": true, "job_id": "4242", "jr_job_id": "<id>"}``.

On failure (``sbatch`` refused the arguments, the prologue failed, ssh failed) the answer is the error
(500). The folder on the cluster stays: the next sync brings it back, with its ``meta/prologue.txt``.

9. While it runs, and after
---------------------------

- On the compute node the START block sets the environment and the snapshot; your script runs; the
  END block runs if the script gets there.
- When the script exits, whatever its exit code, the EXIT trap runs ``epilogue.sh`` on the login node
  over ssh (2 minutes at most, never changes the job's exit code); the default epilogue writes
  ``meta/epilogue.txt``.
- The background sync copies the job folder back every ``sync_interval`` while the job is not over, and
  the book keeping copies it one last time and removes it from the cluster once it is over. See
  :doc:`Sync and book keeping </Contributing/sync>`; the states of the job and what updates them are in
  :doc:`Lifetime of a job </Contributing/lifecycle>`.

Other ways in
-------------

- **Rerun** (``GET /rerun/<id>``): a new job id from the old one. The old ``script.sbatch`` gets its secrets
  and blocks again for the new folder, ``cmd.sh`` keeps its arguments without the dependency,
  ``prologue.sh``, ``epilogue.sh``, ``arguments.json`` and ``input/`` are copied; then the same steps 6 to 8
  (``rsync rerun``, task ``rerun``). The folder exists locally from the first submission, so a job can be
  rerun right away.
- **Scheduled jobs**: the checker (a :ref:`periodic task <the-background-tasks>`) submits the jobs
  that are due through the same ``submit_slurm``, with the stored script and ``sbatch_args``.
- **Pipelines**: each Slurm step is a submission like the one above, with ``dependency`` on the steps it
  waits for and a PIPELINE block (``BUJANG_PIPELINE_*``).
- **ssh steps** of a pipeline (a data mover with internet access, outside of Slurm): the folder gets
  ``runner.sh`` (login node: waits for its dependencies, then tells the data mover to go, then releases
  or cancels the held Slurm steps) and ``dm_runner.sh`` (the data mover host), plus ``meta/control`` and
  ``meta/dm.status``, created before either half starts. The same ``rsync submit`` sends it; bujang then
  starts ``dm_runner.sh`` on the data mover host, and ``prologue.sh`` starts ``runner.sh`` on the login node
  in the background (task ``submit ssh step``).
