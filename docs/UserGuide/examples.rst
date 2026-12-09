Examples
========

bujang ships example scripts and pipelines. They show up in the UI's script and pipeline lists
with the other templates, and through the API
(``GET /api/slurm/templates``, ``GET /api/slurm/pipeline/template/list``). Every script starts with a
header comment saying what it shows and what to change. Open one, edit it, and save it: the copy
goes to your own scripts folder (``<local cache>/scripts/``), which wins over the shipped one.

Every example has a ``# {START}`` line before ``set -euo pipefail`` and a ``# {END}`` line at the end:
bujang puts its bookkeeping there at submission (``$BUJANG_JOB_ID`` / ``$BUJANG_JOB_DIR``, ``meta/job_info.json``,
the proxy and exit hooks; ``meta/end.txt`` at the end). See :ref:`Script placeholders <script-placeholders>`
for what is inserted.

Every setting of an example is an argument: an ``export NAME=CONSTANT`` line, with a comment above it,
in the ``# ---- Arguments`` section before ``# {START}`` (with the ``{{ secrets.NAME }}`` lines, before any
``set -x``). The UI shows them as a form, and the ``env`` of a pipeline step overrides them for that
step. A script with none still has the section, saying so. See
:ref:`Script arguments <script-arguments>` for the rules (constants only, no ``$``, no arrays).

Built-in, any cluster (``bujang/defaults/scripts/common/``)
-----------------------------------------------------------

``common/`` is searched for every cluster, after the cluster's own folder.

.. list-table::
   :header-rows: 1

   * - File
     - Shows
   * - ``hello_world.sh``
     - the job folder (``output/`` comes back to your machine), ``#SBATCH`` defaults vs. the profile, ``{{ secrets.NAME }}``
   * - ``job_array.sh``
     - ``--array``, one setting per task, ``--open-mode=append`` for the shared log
   * - ``pipeline/two_step_pipeline.json``
     - two Slurm jobs, the second waits for the first (``afterok``)
   * - ``pipeline/sweep_pipeline.json``
     - fan-out / fan-in: prepare, three parallel training branches (``LR`` and ``BATCH_SIZE`` set by ``env``, one followed by its evaluation), a report that waits on every branch; ``LR=0`` on a branch shows what a failure does
   * - ``pipeline_prepare.sh``, ``pipeline_use.sh``
     - its steps: a work folder shared through ``$BUJANG_PIPELINE_ID``, ``env`` of a step
   * - ``sweep_prepare.sh``, ``sweep_train.sh``, ``sweep_eval.sh``, ``sweep_report.sh``
     - the steps of ``sweep_pipeline.json``: one script used by several steps, results collected into ``output/``

The built-in profile ``example-cpu`` (``bujang/defaults/profiles.yaml``: 1 core, 1G, 10 min) runs
the pipeline on the default cluster. Redefine it in a user file if your cluster needs an account
or a partition, or pick one of your profiles in the pipeline.

Mila clusters (``plugins/bujang-mila/bujang_mila/config/scripts/``)
-------------------------------------------------------------------

Installed with ``bujang[mila]``.

One script for every cluster, ``common/mnist_example.sh``: it trains MNIST (``mnist/train.py`` of
`bujang_example <https://github.com/milabench/bujang_example>`__) on every GPU of the job (one node, one process per GPU,
``BATCH_SIZE`` is per GPU), or on the CPU when there is none.
The resources come from the profile picked at submission; the script has no partition or GPU request of its own.

1. Setup, skipped when the workspace of the run has it already: the code, MNIST and a uv virtualenv
   (torch, torchvision, bujang, from PyPI) in ``$BUJANG_WORKSPACE_DIR``, which stays on the cluster. uv's
   python and its cache are next to the workspaces (``.uv/``), so the next runs download nothing.
2. Training (not with ``PREPARE=1``): ``output/data.jsonl`` (loss, accuracy, samples/s, written with
   :ref:`bujang.instrumentation <writing-jsonl-data>`) is plotted by the **Overview** tab of the job page,
   ``output/log.jsonl`` holds the messages, ``output/commit.txt`` the commit. They are written on the local disk
   of the node (``$BUJANG_TMP_DIR``) and moved to ``output/`` at the very end, also when the training fails: the
   **Overview** tab fills in when the job ends, and a job killed by Slurm (time limit, ``scancel``) loses them.
   The model goes to ``$BUJANG_WORKSPACE_DIR/checkpoints``, not ``output/``.

Arguments: ``EPOCHS``, ``BATCH_SIZE``, ``LEARNING_RATE``, ``DRY_RUN``, ``PREPARE`` (1: the setup only).

Alone, the script works where the job has internet (mila, fir, nibi). Every cluster has a
``<cluster>_mnist_example`` pipeline: the same script with ``PREPARE=1`` where there is internet, then again for
the training, in the same workspace (``"proxy": false``: it needs no internet). The setup never runs on a login
node: it is a CPU job where the compute nodes have internet, a CPU job through the SOCKS proxy where they
have not, or an ssh step on a data mover node where the cluster has one.

.. list-table::
   :header-rows: 1

   * - Pipeline
     - Setup step (``mnist prepare``)
     - Training step (``mnist train epochs={EPOCHS} bs={BATCH_SIZE}``)
   * - ``mila_mnist_example``
     - a CPU job (``mila/partitions/unkillable-cpu``), to keep the GPU time for the training
     - a GPU
   * - ``fir_mnist_example``, ``nibi_mnist_example``
     - a CPU job (``<cluster>/cpu/ccd``)
     - a GPU
   * - ``lynx_mnist_example``, ``rorqual_mnist_example``, ``tamia_mnist_example``
     - a CPU job with ``"proxy": true``: an ssh SOCKS tunnel to the login node gives it internet
     - a GPU
   * - ``trillium-gpu_mnist_example``
     - ssh step on the data mover (``trillium-gpu/datamover/datamover``, host ``tri-dm1``)
     - a GPU
   * - ``trillium_mnist_example``
     - ssh step on the data mover (``trillium/datamover/datamover``, host ``tri-dm1``)
     - the CPU

The ``label`` of each step names its job in the job list (resolved with the arguments of the step: change
``EPOCHS`` and the label follows).
An ssh step runs outside of Slurm: the training job is submitted ``--hold`` and released when it succeeds.
The profiles of the pipelines are defaults: change them for another node type
(``lynx/rtx/1x1xRTXPRO6000`` for an RTX PRO 6000).

The ``mila/partitions/<partition>`` profiles ask for the most a job of each partition may use
(`partition details <https://docs.mila.quebec/technical_reference/clusters/mila/partitions/#partition-details>`__),
time included: ``unkillable-gpu`` (1 GPU, 6 CPUs, 32G, 2 days), ``unkillable-cpu`` (2 CPUs, 16G),
``short-unkillable`` (4 GPUs, 1000G, 3 hours), ``main`` (2 GPUs, 8 CPUs, 48G, 5 days), ``main-cpu``
(8 CPUs, 64G), ``long`` and ``long-cpu`` (no limit, 7 days; one GPU, 8 CPUs, 48G / 64G here).

.. _pipeline-json:

Pipeline JSON
-------------

.. figure:: /_static/screenshots/pipelines.png
   :alt: The Pipelines page
   :width: 100%

   The Pipelines page: the built-in and plugin pipelines, their runs and their last status.

.. code-block:: javascript

   {
     "name": "my_pipeline",            // = the file name, pipeline/my_pipeline.json
     "type": "pipeline",
     "description": "what it does, what to change",
     "definition": {
       "type": "sequential",           // or "parallel": the next node waits for every branch
       "name": "main",
       "label": "main {KEY}",          // optional, on any node: names the jobs under it (see below)
       "jobs": [
         {"type": "job", "script": "prepare.sh", "profile": "<cluster>/<node>/<profile>",
          "env": {"KEY": "value"},      // sets the argument KEY of the script, or exports it before
          "label": "prepare {KEY}",    // the label of this job, wins over its group's
          "proxy": true},               // slurm steps: SOCKS proxy to the login node
         {"type": "job", "script": "run.sh", "profile": "<cluster>/<node>/<profile>"}
       ]
     }
   }

The steps of a run share ``$BUJANG_PIPELINE_ID`` (and ``$BUJANG_PIPELINE_NAME``, ``$BUJANG_PIPELINE_STEP``).

``label`` names a job (see :ref:`Naming a job <naming-a-job>`): ``{KEY}`` is the value of the
argument or ``env`` KEY of each job, so a label on a ``parallel`` sweep group gives every branch its own
(``train lr={LR}`` -> ``train lr=0.1``, ``train lr=0.01``). The job's own label wins over its group's, which
wins over the script's ``BUJANG_JOB_LABEL``.
