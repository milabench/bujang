Job scripts
===========

.. figure:: /_static/screenshots/submit.png
   :alt: The Submit Job page
   :width: 100%

   The Submit Job page: the cluster, the profile and the Slurm fields on the left, the script template on the right.

.. _script-arguments:

Script arguments
----------------

A job script is a function: its arguments are the ``export NAME=CONSTANT`` lines of a
``# ---- Arguments`` section, before ``# {START}``. The UI shows them as a form and writes the values
back into those lines on submit, a scheduled job keeps its own values, and the ``env`` of a pipeline
step sets them for that step (``two_step_pipeline.json`` sets ``MESSAGE`` of ``pipeline_prepare.sh``).
Every example follows this layout:

.. code-block:: bash

   #!/bin/bash
   #SBATCH ...
   # header comment: what it shows, what to change

   # ---- Arguments
   # learning rate of the optimizer
   export LEARNING_RATE=0.001
   # git repository of the code
   export REPO_URL=https://github.com/pytorch/examples.git
   # a list: space separated, split in the script
   export SETTINGS="0.1 0.01 0.001"
   # secrets too, before `set -x`
   export HF_TOKEN="{{ secrets.HF_TOKEN }}"

   # {START}
   set -euo pipefail

   # ---- Script
   RUN_DIR="$SCRATCH/runs/$SLURM_JOB_ID"   # derived values go here, after START
   read -ra SETTING_LIST <<< "$SETTINGS"
   python train.py --lr "$LEARNING_RATE"

   # {END}

How an argument is read (``parseExportVariables`` in ``ui/src/views/JobSubmit.tsx``; the example tests
port it in ``tests/unit/test_examples.py``):

- ``export NAME=VALUE`` on its own line, ending with a newline. A value with a ``$`` (a variable, ``$(...)``)
  is derived, not an argument: compute it in the script after ``# {START}``. Use a path relative
  to ``$HOME`` / ``$SCRATCH`` (or the job folder) as the argument and build the full path in the script.
- Constants only: no arrays (``SETTINGS=(a b)``); give a space separated string and split it.
- One pair of outer quotes is removed (``"a b"`` or ``'a b'``), an unquoted value is trimmed. Nothing
  else is unquoted: no escapes, and a trailing ``# comment`` would be part of the value. Put the comment
  on the line above.
- Every constant ``export`` line of the script is read, wherever it is, even in a comment: keep
  constant exports of the body as ``NAME=1`` then ``export NAME``.

On submit the UI writes the value back, in double quotes if it has spaces or shell characters; a
pipeline step's ``env`` replaces the value of an argument the same way (single quotes), and a name that is
not an argument of the script is exported before it.

Every submitted job gets ``arguments.json`` in its job folder: the arguments of the script as submitted,
read the same way (``{"LEARNING_RATE": "0.001", "SETTINGS": "0.1 0.01 0.001", ...}``, values as strings).
It is written before the job is sent to the cluster, so it is on this machine at once and the job can read
it too (``$BUJANG_JOB_DIR/arguments.json``). It is taken before the secrets are resolved: a secret argument
shows as ``{{ secrets.NAME }}``, never its value. To compare the runs of a sweep:

.. code-block:: bash

   jq -r '.LEARNING_RATE' ~/.local/share/bujang/jobs/*/arguments.json

.. _naming-a-job:

Naming a job
------------

A job id (``train_ab12cd34``) says little, least of all in a sweep where every step runs the same
script. Give the job a label: an argument ``BUJANG_JOB_LABEL`` whose ``{NAME}`` fields are the values of the
other arguments.

.. code-block:: bash

   # ---- Arguments
   export LR=0.01
   export BATCH_SIZE=64
   export BUJANG_JOB_LABEL="train lr={LR} bs={BATCH_SIZE}"

   # {START}

bujang resolves it when the job is submitted, after the form values or the step's ``env`` are written
into the script, so each step of a sweep gets its own label (``train lr=0.1 bs=32``):

- the job list shows the label in place of the Slurm name, and it is kept in ``meta/label.txt``;
- the job id and the Slurm ``--job-name`` do not change: they come from the job name (the **Job Name**
  field, ``job_name``; for a pipeline step, ``<run>.<script>``), so a label can be anything;
- the line is rewritten with the resolved value, so ``$BUJANG_JOB_LABEL`` is the label in the job too.

A ``{NAME}`` that is not a constant argument (unknown, or derived with a ``$``) is left as is. Use ``{NAME}``,
not ``$NAME``: a value with a ``$`` is not an argument and would not be read. The label is one line of at
most 200 characters. A rerun keeps the label of the job it reruns.

The label can also come from outside the script, and then wins over its ``BUJANG_JOB_LABEL`` line (the line
is added after the ``#SBATCH`` header when the script has none):

- ``label`` in ``POST /api/slurm/submit``, or the ``label`` argument of the MCP tool ``submit_job``;
- ``label`` on a node of a pipeline (see :ref:`Pipeline JSON <pipeline-json>`): on a job it names
  that job, on a ``parallel`` / ``sequential`` group every job under it, resolved with each job's own
  arguments. The nearest label wins: the job's, then its closest group's, then the script's.

Without any label, the job list shows the job under the name of its script (``train.sh`` -> ``train``,
``myrepo:mila/prepare.sh`` -> ``prepare``); ``$BUJANG_JOB_LABEL`` stays unset in the job.

.. _environment-of-a-job:

Environment of a job
--------------------

bujang exports these in the job (in the ``# {START}`` block of a Slurm job, at the top of the runner of
an ssh step), next to Slurm's own ``SLURM_*``:

.. list-table::
   :header-rows: 1

   * - Variable
     - Value
     - Use it to
   * - ``BUJANG_JOB_ID``
     - the bujang job id (``train_ab12cd34``)
     - name things after the job
   * - ``BUJANG_JOB_DIR``
     - the job folder on the cluster (``~/scratch/bujang/train_ab12cd34``, expanded)
     - find ``script.sbatch``, ``meta/``, the logs
   * - ``BUJANG_INPUT_DIR``
     - ``$BUJANG_JOB_DIR/input``
     - **read** the files attached at submission
   * - ``BUJANG_OUTPUT_DIR``
     - ``$BUJANG_JOB_DIR/output`` (created)
     - **write** the results: they come back to this machine with the job folder, and the job page serves them (reports, plots, JSONL data). Not checkpoints or models: every sync copies them, put them in ``BUJANG_WORKSPACE_DIR``
   * - ``BUJANG_TMP_DIR``
     - ``/tmp/$SLURM_JOB_ID`` on the node of the job (``/tmp/$BUJANG_JOB_ID`` for an ssh step; created)
     - write scratch files that are fast to reach and not worth keeping: nothing in it comes back, except ``$BUJANG_TMP_DIR/output`` (created) on the clusters with an early sync, copied back while the job runs
   * - ``BUJANG_WORKSPACE_DIR``
     - ``<remote folder>/../workspace/<run id>`` (``~/scratch/workspace/train_ab12cd34``, created): the run id is the pipeline id for a pipeline step, the job id otherwise
     - put what the run needs but nobody needs back: code checkouts, datasets, virtualenvs. The steps of a pipeline share it; it is outside the remote folder, so it never comes back to this machine (write the results to ``BUJANG_OUTPUT_DIR``) and bujang never cleans it (scratch purges do)
   * - ``BUJANG_PIPELINE_ID``, ``BUJANG_PIPELINE_NAME``, ``BUJANG_PIPELINE_STEP``, ``BUJANG_PIPELINE_LOG``
     - pipeline steps only
     - share a work folder between the steps of a run, write to the run's log
   * - ``BUJANG_JOB_LABEL``
     - the label of the job, resolved (jobs with a label only, see :ref:`Naming a job <naming-a-job>`)
     - tell the runs of a sweep apart in your own logs and outputs

Files attached at submission (the **Attached files** card of the submit page, or ``files`` in
``POST /api/slurm/submit``: ``[{"name": "data/train.csv", "content": "<base64>"}]``, sub folders allowed,
``attachment_max_mb`` in all, 100 MB by default; an agent passes ``paths`` to the ``submit_job`` MCP tool:
absolute paths of local files and folders, read by the bujang server) are written to ``input/`` of the local job folder and
sent to the cluster with the rest of the job folder (one rsync) before the job is submitted, so they are there when it starts. A rerun takes
them along.

.. code-block:: bash

   # {START}
   set -ex
   python train.py --data "$BUJANG_INPUT_DIR/data/train.csv" --config "$BUJANG_INPUT_DIR/config.yaml" \
                   --out "$BUJANG_OUTPUT_DIR"

Big inputs (datasets) do not belong in an attachment: they go up with every submission and stay in
the job folder. Put them on the cluster once and pass their path as a script argument.

.. _script-placeholders:

Script placeholders
-------------------

At submission bujang adds its hooks to the job script: ``$BUJANG_JOB_ID`` / ``$BUJANG_JOB_DIR``, a snapshot of
the job, the SOCKS proxy (``proxy: true``) and the EXIT trap that runs ``epilogue.sh`` on the login
node. A script chooses where with two optional lines, each at most once (a line that is exactly
``# {START}`` or ``# {END}``, surrounding spaces allowed; a repeated one, or ``# {END}`` before
``# {START}``, is a 400 error):

- ``# {START}``: exports ``BUJANG_JOB_ID``, ``BUJANG_JOB_DIR`` (written in at submission), ``BUJANG_INPUT_DIR`` and
  ``BUJANG_OUTPUT_DIR``, ``BUJANG_TMP_DIR``, ``BUJANG_WORKSPACE_DIR`` (see :ref:`Environment of a job <environment-of-a-job>`), ``mkdir -p "$BUJANG_JOB_DIR/meta" "$BUJANG_OUTPUT_DIR" "$BUJANG_TMP_DIR/output" "$BUJANG_WORKSPACE_DIR"``, snapshots ``scontrol show job --json`` into ``meta/job_info.json`` (the job
  entry, ``.jobs[0]``, with ``jq``; without ``jq`` the raw output goes to ``meta/job_info.raw.json``), then
  the proxy hook and the EXIT trap. It never fails the job, never turns on ``set -x`` and prints no
  secret. Put the arguments and ``{{ secrets.NAME }}`` lines above it and ``set -x`` below it: what
  is above ``# {START}`` stays above it.
- ``# {END}``: snapshots ``meta/job_info.json`` again and writes the time to ``meta/end.txt``. It runs
  only if the script gets there: under ``set -e`` a failing script never reaches it. The EXIT trap
  (epilogue, ``meta/epilogue.txt`` with the exit code) is what always runs, so END is an extra hook,
  not a replacement.
- Without ``# {START}`` its content goes after the shebang / ``#SBATCH`` header, as before (with only
  ``# {END}`` too). Without ``# {END}`` there is no END block. ssh steps of a pipeline (outside of
  Slurm) get START / END without the Slurm hooks, and are run as is without placeholders.

The snapshot is ``meta/job_info.json`` and not ``meta/info.json``: ``info.json`` is the local mirror's
cache of the same ``scontrol`` entry, written once the job is over, and a running-state copy from the
cluster would replace it at the next rsync.

Everything bujang inserts sits between markers, ``# >>> bujang START (inserted at submit) >>>`` ...
``# <<< bujang START <<<`` (also ``END``, ``HOOKS`` for the after-header fallback and ``PIPELINE`` for the
``BUJANG_PIPELINE_*`` of pipeline steps). Saving a submitted script as a template, editing a job to
resubmit it (``GET /api/slurm/jobs/<id>/script``: ``script`` without the blocks, ``raw_script`` as
submitted), the scheduled-job template diff and a rerun turn the blocks back into the placeholders
(and drop ``HOOKS`` / ``PIPELINE``), so templates never collect inserted code and a rerun replaces
the blocks instead of repeating them. Submitting an expanded script expands it again cleanly.

.. code-block:: bash

   # ---- Arguments
   # before `set -x`: not traced
   export FOO={{ secrets.FOO }}

   # {START}

   set -ex
   # ---- Script
   python train.py

   # {END}

is submitted (job ``train_ab12cd34``, no proxy) as:

.. code-block:: bash

   # ---- Arguments
   # before `set -x`: not traced
   export FOO=<the secret>

   # >>> bujang START (inserted at submit) >>>
   # --- job folder and bookkeeping (it does not turn on tracing, nothing secret is printed) ---
   export BUJANG_JOB_ID=train_ab12cd34
   export BUJANG_JOB_DIR="$(eval echo ~/scratch/bujang/train_ab12cd34)"
   # input/: the files attached at submission; output/: the results (synced back, served as artifacts)
   export BUJANG_INPUT_DIR="$BUJANG_JOB_DIR/input" BUJANG_OUTPUT_DIR="$BUJANG_JOB_DIR/output"
   mkdir -p "$BUJANG_JOB_DIR/meta" "$BUJANG_OUTPUT_DIR" 2>/dev/null || true
   __jr_job_info() {   # scontrol | jq '.jobs[0]' > meta/job_info.json, best effort
       ...
   }
   __jr_job_info || true
   # --- jobrunner epilogue: run bookkeeping on the login node (has internet) ---
   __jr_epilogue() { ... ssh <login> "... bash ~/scratch/bujang/train_ab12cd34/epilogue.sh" ... }
   trap __jr_epilogue EXIT
   # <<< bujang START <<<

   set -ex
   # ---- Script
   python train.py

   # >>> bujang END (inserted at submit) >>>
   # --- end of the script: only reached when it gets here (not under `set -e` after a failure,
   # the EXIT trap / epilogue is what always runs) ---
   __jr_job_info 2>/dev/null || true
   date -Is > "$BUJANG_JOB_DIR/meta/end.txt" 2>/dev/null || true
   # <<< bujang END <<<

The blocks are the templates of ``bujang/defaults/hooks``: ``hook_start.sh``, ``hook_proxy.sh``,
``hook_epilogue.sh`` (``hook_epilogue_local.sh`` on a local cluster) and ``hook_end.sh``, and
``hook_pipeline.sh`` for the PIPELINE block of a pipeline step. To change one, put a file of the same
name in the ``hooks/`` folder of a plugin or a config directory (or in a folder named by ``hooks:`` in a
user file); the later source wins, ``BujangConfig.scripts_dir`` before all of them.
