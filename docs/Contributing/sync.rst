Sync and book keeping
=====================

A job writes its folder on the cluster (``<remote_folder>/<job id>/``: logs, ``meta/``, ``output/``). bujang
keeps a copy of every job folder on this machine (``<local_cache>/jobs/``) and an index of them in
``state.db``. The jobs page, the job page and the MCP server read that copy and that index, not the
cluster. This page explains how the copy stays fresh, and how the cluster folder stays small. The states
a job goes through, and which file each step updates, are in :doc:`Lifetime of a job </Contributing/lifecycle>`.

.. code-block:: text

                submit: one rsync up                       sync: rsync down, every 30 s
    this machine ───────────────────────────▶  cluster  ───────────────────────────────▶  this machine
    jobs/<id>/  script.sbatch, cmd.sh,          <remote_folder>/<id>/                       jobs/<id>/
                prologue.sh, epilogue.sh,       log.stdout, meta/, output/                  + index (state.db)
                input/ (attached files)
                                                        ▲
                                                        │ book keeping: last rsync of a finished job,
                                                        │ then removal of its folder on the cluster

.. _the-background-tasks:

The background tasks
--------------------

Everything bujang does on its own is a **periodic task**: a row of ``state.db``'s ``periodic`` table.

.. list-table::
   :header-rows: 1

   * - Task
     - Runs
     - Does
   * - ``sync:<cluster>`` (``full sync``)
     - every ``sync_interval`` (30 s)
     - rsyncs the remote folder of the cluster into ``jobs/``, indexes what changed
   * - ``status:<cluster>`` (``job status``)
     - every ``status_interval`` (60 s)
     - asks the cluster about its jobs that are not over (sacct, the ssh steps' state): a job seen over
       stops the sync of its cluster (see :doc:`Lifetime of a job </Contributing/lifecycle>`)
   * - ``book_keeping:<cluster>``
     - every ``book_keeping_interval`` (1 h), and when a sync of the cluster is slow
     - removes the folders of the finished jobs from the cluster (see below)
   * - ``reindex``
     - every ``book_keeping_interval``
     - checks every job folder against the index (including changes made by hand), then the organizer folders
   * - ``janitor_prune``
     - daily
     - drops the task history older than ``task_history_days``
   * - ``remove_failed`` (``remove failed submissions``)
     - every 6 hours
     - removes the local folders of the jobs created more than a day ago that still have no Slurm id (no
       ``job_id.txt``, ``info.json``, ``job_info.json`` nor ``acc.json`` gives one), no log and no result:
       submissions that failed. Not the ssh steps of a pipeline, nor the jobs marked important, in a group,
       not over or still on their cluster
   * - ``check_scheduled_jobs``
     - when the next scheduled job is due
     - submits the scheduled jobs that are due

Each row holds the interval, the next run, a request for a run now, the run in progress, and how the
last run ended. One thread of the server (``bujang-periodic``) sleeps until the soonest row is due. It
then **claims** the due rows (a ``BEGIN IMMEDIATE`` transaction marks each one as running by this
process) and runs them in a small pool. The sync of one cluster does not wait for the book keeping of
another.

- **One runner per task, across processes.** Two servers sharing a local cache, or a server and the
  CLI, never run the same task twice at once: the claim is a test-and-set in ``state.db``. If a process
  dies during a run, the row is claimed again once its time limit (``ttl``) is over.
- **Asking for a run.** Any process can set ``requested`` on a row. The Refresh button of the jobs page
  does this, and so does a slow rsync of the CLI. The server looks at the rows at least every 5 seconds,
  and at once when the request comes from its own process.
- **Next run.** A task runs again ``interval`` seconds after it started, and at least 5 seconds after it
  ended. A task without an interval (the scheduled-job checker) runs when its ``next_run`` is set.
- **History.** Each run goes through the janitor (``kind = periodic``), so it shows on the Janitor page
  with its duration, status and the data its rsyncs moved. Each rsync, scp or ssh a task runs records
  that task as its ``parent``: the Runs card shows it under its task (``rsync full`` under ``full sync``,
  or under ``book_keeping``), and the Tasks card says which tasks a step ran in. A step without a parent
  was asked for directly (a job page, the CLI).
- **Timeline.** The Timeline card of the Janitor page (``GET /janitor/timeline?hours=24``) draws every run of
  the periodic tasks of the last 24 hours, one lane per cluster and task: when it ran, how long, how it
  ended (ok, failed, skipped when the cluster was not connected). A gap in a lane is a cluster with nothing
  to sync (no unfinished job) or a server that was not running. The Periodic jobs card shows one row per
  task, with a chip per cluster colored by that cluster's last run.

The rows are created when the server starts, one sync and one book keeping per cluster. They follow
the cluster list when it changes (Settings page), and rows of tasks that no longer exist are
removed at start. Without a running server (CLI commands, tests), ``sync_jobs()`` and ``book_keeping()``
run the same code in the calling thread.

A sync round
------------

For one cluster (``Bujang.sync_cluster``):

1. **No jobs, no sync.** If no job of the cluster is unfinished, the round ends at once and is not
   recorded.
2. **No connection, no sync.** The cluster must be reachable without a prompt: an open ControlMaster,
   else an ``ssh -o BatchMode=yes`` probe, cached ``connection_recheck`` (10 min). If it is not, the round
   is recorded as ``skipped``. A Refresh (a forced run) probes again at once. A cluster that refused
   authentication (MFA) is not probed again on its own: it waits for an open ControlMaster (Connect, or
   ``ssh <alias>`` in a terminal), and until then every ssh / rsync / scp to it is skipped without
   running (``Bujang._needs_login``). The first command refused that way marks the cluster too.
3. **At most one full rsync per ``min_refresh_interval``** (30 s) per cluster, whoever asks: the sync,
   a Refresh, the book keeping. A request that comes too soon returns ``recent`` and uses the copy that
   is there.
4. ``rsync -az --itemize-changes <host>:<remote_folder>/ jobs/`` (excluding the pipeline runs). The rsyncs
   of a cluster wait for each other in the ``sync_queue``. The changed job folders are indexed, then the
   jobs page shows them at its next refresh.
5. **A slow rsync asks for a book keeping.** If the rsync took longer than ``book_keeping_slow_rsync``
   (2.5 s), the remote folder probably holds finished jobs that are copied again every round. The sync
   requests ``book_keeping:<cluster>``, at most once per ``book_keeping_min_interval`` (5 min). The book
   keeping's own rsync never asks for another one.

The result of the round (``true``, ``false``, ``"recent"``, ``"not connected"``) is kept in the row. ``POST /sync``
(the Refresh button) asks for a run of every cluster with jobs and waits for them (110 s at most),
then answers with these results.

Book keeping
------------

The book keeping keeps the remote folder of a cluster small (``Bujang.book_keeping_cluster``):

1. A full rsync (or the one that just ran: ``recent`` is good enough).
2. List the job folders on the cluster, and the jobs that ``squeue`` still knows.
3. For each folder of this cluster (clusters can share a remote folder) whose job is over, and whose
   ssh step, if any, is over:

   - rsync that folder one last time (``rsync before removal``, long timeout). If that rsync does not fully
     succeed, the folder stays;
   - remove it from the cluster.

4. Keep the count of the folders left. Once a cluster with no unfinished job has nothing left, its book
   keeping does nothing until it has a new job.

Submitting a job
----------------

The job folder is prepared on this machine and sent in one rsync (``rsync submit``) before the job is
submitted, so it is in ``jobs/`` from the start and the first sync only brings back what the job wrote.
The whole flow is in :doc:`Submitting a job </Contributing/submission>`.

The pages
---------

- The **jobs page** refreshes every ``sync_interval`` (auto refresh, on by default, can be turned off per
  browser) and shows when the clusters were last synced, when the next sync is, and which clusters are
  being synced now. **Refresh** asks for a sync now (see above).
- ``GET /api/slurm/sync``: ``last`` (last round), ``clusters`` (last successful rsync per cluster), ``interval``,
  ``next`` (the soonest next round), ``running`` (the clusters being synced now).
- The **Janitor page** (``/janitor#periodic``) lists the tasks; its Runs card has every run.

Settings
--------

.. list-table::
   :header-rows: 1

   * - Setting
     - Default
     -
   * - ``sync_interval``
     - ``30``
     - seconds between two syncs of a cluster; ``0``: no background sync
   * - ``min_refresh_interval``
     - ``30``
     - at most one full rsync (and one ``squeue``, one ``sinfo``) per cluster per this many seconds
   * - ``status_interval``
     - ``60``
     - seconds between two status checks of a cluster with jobs that are not over; ``0``: none
   * - ``book_keeping_interval``
     - ``3600``
     - seconds between two book keepings of a cluster; ``0``: none
   * - ``book_keeping_on_start``
     - ``true``
     - a book keeping of every cluster when the server starts
   * - ``book_keeping_slow_rsync``
     - ``2.5``
     - a full rsync slower than this (seconds) asks for a book keeping; ``0``: never
   * - ``book_keeping_min_interval``
     - ``300``
     - ... at most once per this many seconds per cluster
   * - ``connection_recheck``
     - ``600``
     - seconds before a cluster found unreachable is probed again
