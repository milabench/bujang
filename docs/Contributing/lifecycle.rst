Lifetime of a job
=================

A bujang job has two lives at once: the **Slurm job** (pending, running, over) and its **job folder**
(written here, sent to the cluster, written by the job, copied back, removed from the cluster). bujang
never asks Slurm on its own whether a job is over: it reads files of the job folder, and a few Slurm
commands that the pages trigger. This page shows the states a job goes through, what moves it from
one to the next, and which file or index column each step updates.

The submission itself is detailed in :doc:`Submitting a job </Contributing/submission>`, the copies in
:doc:`Sync and book keeping </Contributing/sync>`.

The states
----------

.. mermaid::

    stateDiagram-v2
        direction TB

        state "Submit failed" as SubmitFailed

        [*] --> Preparing: submit / rerun / scheduler / pipeline step
        Preparing --> Sending: jobs/ID/ written
        Sending --> [*]: rsync submit failed, local folder removed
        Sending --> Submitting: rsync submit ok
        Submitting --> SubmitFailed: prologue or sbatch failed
        Submitting --> Queued: Submitted batch job N
        SubmitFailed --> Settled: 24 h without a Slurm id

        state Queued {
            direction LR
            [*] --> Pending
            Pending --> Running: scheduled, START hook writes meta/job_info.json
            Pending --> Held: sbatch with hold
            Held --> Pending: scontrol release
            Running --> Completing
            Running --> Pending: preempted / requeued
        }

        Queued --> Over: COMPLETED, FAILED, CANCELLED (scancel), TIMEOUT, OUT_OF_MEMORY, NODE_FAIL

        Over --> Settled: sacct written to meta/acc.json
        Settled --> Collected: book keeping, last rsync then rm on the cluster
        Collected --> [*]

.. list-table::
   :header-rows: 1
   :widths: 15 40 45

   * - State
     - What it is
     - What bujang has
   * - Preparing
     - the job folder is written on this machine (``Bujang._submit_slurm``)
     - ``jobs/<id>/``: ``script.sbatch``, ``cmd.sh``, ``prologue.sh``, ``epilogue.sh``, ``arguments.json``, ``input/``
   * - Sending
     - ``rsync submit`` creates ``<remote_folder>/<id>/`` on the cluster
     - on failure the local folder is removed: the job never existed
   * - Submitting
     - ``ssh <host> bash prologue.sh``: your prologue, then ``sbatch``
     - nothing new yet
   * - Submit failed
     - the prologue or ``sbatch`` failed (or its output had no job id)
     - the folder on both sides, no ``meta/job_id.txt``; the next sync brings back ``meta/prologue.txt``
   * - Queued
     - Slurm has the job: PENDING, HELD (a PENDING job on hold), RUNNING, COMPLETING
     - ``meta/job_id.txt``, ``cluster.txt``, ``script.sh``, ``label.txt``, ``experiment.txt``; the index row, *not settled*
   * - Over
     - Slurm says it ended (a terminal state), bujang has not seen it yet
     - the job's last files on the cluster: ``log.stdout``, ``meta/end.txt`` (END reached), ``meta/epilogue.txt``
   * - Settled
     - bujang knows it is over: nothing left to ask the cluster
     - a terminal ``meta/acc.json``; the index row *settled*
   * - Collected
     - the book keeping copied the folder one last time and removed it from the cluster
     - the local copy, forever (until you delete it)

A job is **settled** (column ``settled`` of the index, ``Bujang._is_job_settled``) when one of these holds:

- its ``meta/acc.json`` has a terminal state (``COMPLETED``, ``FAILED``, ``CANCELLED``, ``TIMEOUT``,
  ``NODE_FAIL``, ``OUT_OF_MEMORY``) and is about this job (its comment says ``jr_job_id=<id>``: a rerun
  copies the meta folder of the job it reruns);
- it is an ssh step whose ``meta/state`` is final (``COMPLETED``, ``FAILED``, ``DEPENDENCY_FAILED``, ``LOST``);
- it has no Slurm id and its folder has not changed for 24 hours (``SUBMISSION_GRACE``): a failed
  submission.

A cluster with at least one job that is not settled is **in use**: its sync runs every
``sync_interval`` and its book keeping every ``book_keeping_interval``. Once all its jobs are settled
and its remote folder is empty, bujang stops connecting to it until it has a new job.

What moves a job to *settled* is the **status check** of its cluster (periodic task
``status:<cluster>``, ``job status`` on the Janitor page, every ``status_interval``, 60 s), which runs
while the cluster has jobs that are not settled and can be reached:

- one batched ``sacct`` for its Slurm jobs, into their ``meta/acc.json``;
- one ssh for its ssh steps: their ``meta/state``, and whether their runner still runs (see
  `ssh steps`_);
- every one of them indexed again, so a job without a Slurm id settles once its 24 hours are over
  (its folder does not change: nothing else would look at it again).

So a job that ended is seen as over within a minute, whether a page is open or not, and its cluster stops
being synced.

Where the state comes from
--------------------------

The state a page shows is read from the first of these that knows it:

.. mermaid::

    flowchart LR
        squeue["squeue row<br/>(live, while in the queue)"] -->|else| acc["meta/acc.json<br/>(sacct)"]
        acc -->|else| info["meta/info.json<br/>(scontrol)"]
        info -->|else| pending["PENDING"]

- **The jobs page** (``mergeRows`` in ``ui/src/views/JobsTable.tsx``) lists the ``squeue`` rows of the
  clusters in use (``GET /jobs``, at most once per ``min_refresh_interval`` per cluster) and the jobs of
  the index (``GET /jobs/persited``). A ``squeue`` row and a job folder with the same ``jr_job_id`` are one
  row, and the ``squeue`` state wins. Without a ``squeue`` row the state is the accounting's
  (``acc.state.current``), else ``info.job_state``, else ``PENDING``.
- **The job page** (``JobLogs.tsx``) polls ``GET /jobs/<id>/status/<slurm id>`` every 30 seconds until
  the state is terminal. The server (``_live_job_state``) answers from the index once the job is settled,
  else refreshes it first (``bujang.remote``: ``sacct`` into ``acc.json``, or ``meta/state`` of an ssh
  step, then the index). A job opened without its Slurm id
  (``/joblogs/-/<id>``) asks ``GET /jobs/<id>/cluster`` every 5 seconds until the server knows it.

``PENDING`` is only the last fallback: a job folder that neither ``squeue`` nor the accounting knows
(a failed submission, a job whose accounting was never fetched) shows as ``PENDING``.

The Slurm id
~~~~~~~~~~~~

Every Slurm command (``sacct``, ``scancel``, ``scontrol release``, early sync) needs the Slurm id.
``slurm.meta_slurm_id`` reads it from the meta folder, first found:

1. ``meta/job_id.txt``: written at submission, from the output of ``sbatch``. Only the bujang that
   submitted the job has it.
2. ``meta/info.json``: the ``scontrol`` row the job page saved.
3. ``meta/job_info.json``: the snapshot the job takes of itself when it starts (START hook). It comes
   back with the sync, so it also gives the id of a job submitted by another bujang (same remote folder,
   another machine) once the job has started. A snapshot whose comment names another job is skipped.

A job without a Slurm id is never asked about: its accounting is never fetched, and it shows
``PENDING`` until it settles by age.

What updates what
-----------------

.. list-table::
   :header-rows: 1
   :widths: 22 22 28 28

   * - Event
     - Who
     - Files
     - Index (``state.db``)
   * - submission recorded
     - ``_submit_slurm``
     - ``meta/job_id.txt``, ``cluster.txt``, ``script.sh``, ``label.txt``, ``experiment.txt``
     - new row: ``slurm_id``, ``cluster``, not settled
   * - job starts
     - START hook, on the compute node
     - ``meta/job_info.json`` (on the cluster)
     - none until the next sync
   * - script reaches its end
     - END hook
     - ``meta/job_info.json`` again, ``meta/end.txt``
     - none until the next sync
   * - script exits (any exit code)
     - EXIT trap → ``epilogue.sh`` on the login node
     - ``meta/epilogue.txt``
     - none until the next sync
   * - sync round
     - ``sync:<cluster>``, every ``sync_interval``
     - everything the job wrote on the cluster, into ``jobs/<id>/``
     - the job folders the rsync changed are indexed again
   * - status check
     - ``status:<cluster>``, every ``status_interval``: batched ``sacct``, the ssh steps' states
     - ``meta/acc.json`` (when it changed), ``meta/state`` of the ssh steps (``LOST`` when their runner died)
     - every job not settled: ``acc``, and ``settled`` once over
   * - jobs page lists a job that is not settled
     - ``refresh(SACCT, ..., wait=False)``, the same ``sacct``, in a thread per cluster (not again for a
       job asked less than ``min_refresh_interval`` ago, by the status check or a page)
     - ``meta/acc.json`` (when it changed)
     - ``acc``, and ``settled`` once terminal
   * - job page asks for the state
     - ``_live_job_state`` → ``refresh_states`` (``sacct``, ``meta/state`` of an ssh step)
     - ``meta/acc.json`` / ``meta/state`` until terminal
     - ``acc``, and ``settled`` once terminal
   * - job page asks for the details
     - ``job_info`` → ``refresh(SCONTROL)`` (``scontrol show job``)
     - ``meta/info.json``, kept once terminal
     - ``info``
   * - early sync
     - ``early_sync``, rsync from the compute node
     - ``early_sync_target`` of the job folder
     - none
   * - book keeping
     - ``book_keeping:<cluster>``
     - last ``rsync before removal``, then the folder is removed on the cluster
     - indexed by the rsync
   * - reindex
     - ``reindex``, every ``book_keeping_interval``
     - none
     - every folder whose signature changed (edits by hand too)

The index row of a job is recomputed from its folder (``Bujang._job_record``) when its **signature**
changes: the modification times of the folder, ``meta/``, ``info.json``, ``acc.json``, ``job_id.txt``,
``job_info.json``, ``state`` and the mark files. A change to what the row derives from the folders
bumps ``INDEX_VERSION`` (``bujang/server/state.py``), which rebuilds the index at the next start.

ssh steps
---------

The ssh steps of a pipeline (a data mover, outside of Slurm) have no Slurm id. Their state is the
``meta/state`` file their ``runner.sh`` writes, shown as a Slurm state:

.. mermaid::

    stateDiagram-v2
        direction LR
        [*] --> STARTING: folder sent, no meta/state yet
        STARTING --> PENDING: runner.sh waits for its dependencies
        PENDING --> RUNNING: dependencies done, the data mover goes
        PENDING --> DEPENDENCY_FAILED: a dependency failed
        RUNNING --> COMPLETED
        RUNNING --> FAILED
        PENDING --> LOST: runner died (status check)
        RUNNING --> LOST: runner died (status check)
        COMPLETED --> [*]
        FAILED --> [*]
        DEPENDENCY_FAILED --> [*]
        LOST --> [*]

``STARTING`` and ``PENDING`` show as ``PENDING``, ``DEPENDENCY_FAILED`` as ``CANCELLED``, ``LOST`` as
``FAILED`` (``SSH_STATE_AS_SLURM``).

``runner.sh`` runs on the login node, in the background. If it dies before it writes a final state (the
login node rebooted, its session was killed), nothing would ever change ``meta/state``: the step would
wait forever, and its cluster be synced forever. The status check looks for its process
(``meta/runner.pid``) on the login node it was started on (``submit_host`` of ``meta/prologue.txt``):
when the process is gone and the state is not final, it writes ``LOST`` to ``meta/state``, ``abort`` to
``meta/control`` (the data mover half exits) and a line to ``meta/runner.log``. A step whose login node is
not the one the check reaches is left alone: its pid says nothing there. The steps that wait on a ``LOST``
step end as ``DEPENDENCY_FAILED``. The job page reads ``meta/state`` on the cluster (``GET /jobs/<id>/ssh/status``),
else the synced copy once the book keeping removed it. The book keeping keeps the folder of an ssh step
until its state is final.

Rerun
-----

A rerun is a new job (new id, new folder) made from the old one: it starts again at *Preparing*. Its
folder is a copy of the old one (``script.sbatch``, ``cmd.sh``, ``prologue.sh``, ``epilogue.sh``,
``arguments.json``, ``input/``), so every file that says which job it is about (``acc.json``,
``info.json``, ``job_info.json``) is checked against the comment ``jr_job_id=<id>`` before it is used.
