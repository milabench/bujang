Features
========

.. figure:: /_static/screenshots/overview.png
   :alt: The Overview tab of a job
   :width: 100%

   The Overview tab of a finished job: progress, train and validation loss, throughput, GPU load, power and memory, and where the time goes (Gantt chart).

Why use it
----------

* **No more ad hoc ssh + bash scripts.** Submit, monitor, cancel and rerun jobs from one UI,
  on every cluster you can reach.
* **Your results stay with you.** Each job gets one folder on the cluster (script, logs,
  accounting, outputs), and bujang copies it to your machine with rsync. Results survive
  scratch purges, and you have every run of every cluster in one place.
* **The job script knows the cluster's limits.** Install and prepare on the login node
  (internet), then run on compute nodes (no internet). bujang can also give compute nodes a
  SOCKS proxy through the login node.
* **Agents get a real tool.** The built-in MCP server lets coding agents submit and monitor
  jobs with the same code as the UI. The agent knows the cluster's limits before it starts,
  so it makes fewer mistakes and uses fewer turns and tokens. You follow what it does on
  the Agent Activity page.
* **One setup for all your clusters.** Clusters, profiles, scripts and secrets are
  configured once, on your machine. Moving a job to another cluster means picking another
  profile, not rebuilding an environment, copying scripts or re-exporting tokens there.
* **One workspace for all your experiments.** Scripts, configs and results live in a local
  folder instead of being spread across home and scratch directories on each cluster. The
  ``experiments/`` view groups the runs of an experiment, whichever cluster they ran on.

Features
--------

* **Jobs**: templates with arguments shown as a form, profiles (cluster + ``sbatch``
  arguments), logs, and an epilogue that does the bookkeeping on the login node.
  See :doc:`/UserGuide/scripts`.
* **Pipelines**: Slurm and ssh steps with dependencies (e.g. download on the login
  node, then train offline on the compute node). See :ref:`pipeline-json`.
* **Scheduled jobs**: run a job on a cron schedule.
* **Secrets**: ``{{ secrets.NAME }}`` in scripts, from the environment, a local file,
  Bitwarden or your own command. They are filled in when the job is submitted.
  See :ref:`secrets`.
* **Reports**: HTML reports, plots and JSONL metrics from a job's ``output/`` folder,
  shown in the UI. See :doc:`/UserGuide/reports`.
* **Organized results**: ``clusters/``, ``experiments/`` and your own views of the job folder,
  made of symlinks. See :doc:`/UserGuide/job_folder`.
* **SSH setup**: ``bujang ssh install`` adds a plugin's ``~/.ssh/config`` entries, and
  ``bujang ssh test`` checks every cluster.
* **Plugins**: ready-made cluster configs and scripts (e.g. ``bujang[mila]``).
* **Embeddable**: the same HTTP API as a FastAPI router or a Flask adapter, and the React
  views as the npm package ``@milabench/bujang``. See :doc:`/Contributing/embedding`.

Architecture
------------

.. image:: ../bujang.png
   :alt: bujang architecture

.. code-block:: text

    researcher laptop                          cluster login node            compute nodes
    ┌──────────────────────┐   ssh: sbatch,    ┌──────────────────────┐      ┌───────────────┐
    │ bujang serve + UI    │── squeue, sacct ─▶│ <workdir>/<job id>/  │◀────▶│ job runs in   │
    │ local cache (mirror) │◀── rsync ─────────│   (shared FS)        │      │ its job folder│
    └──────────────────────┘                   └──────────────────────┘      └───────────────┘

The only requirement: ``ssh <cluster>`` works without a prompt (keys, an agent, or a
ControlMaster for clusters with MFA).
