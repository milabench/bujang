# Job scripts

## Script arguments

A job script is a function: its arguments are the `export NAME=CONSTANT` lines of a
`# ---- Arguments` section, before `# {START}`. The UI shows them as a form and writes the values
back into those lines on submit, a scheduled job keeps its own values, and the `env` of a pipeline
step sets them for that step (`two_step_pipeline.json` sets `MESSAGE` of `pipeline_prepare.sh`).
Every example follows this layout:

```bash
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
```

How an argument is read (`parseExportVariables` in `ui/src/views/JobSubmit.tsx`; the example tests
port it in `tests/unit/test_examples.py`):

* `export NAME=VALUE` on its own line, ending with a newline. A value with a `$` (a variable, `$(...)`)
  is derived, not an argument: compute it in the script after `# {START}`. Use a path relative
  to `$HOME` / `$SCRATCH` (or the job folder) as the argument and build the full path in the script.
* Constants only: no arrays (`SETTINGS=(a b)`); give a space separated string and split it.
* One pair of outer quotes is removed (`"a b"` or `'a b'`), an unquoted value is trimmed. Nothing
  else is unquoted: no escapes, and a trailing `# comment` would be part of the value. Put the comment
  on the line above.
* Every constant `export` line of the script is read, wherever it is, even in a comment: keep
  constant exports of the body as `NAME=1` then `export NAME`.

On submit the UI writes the value back, in double quotes if it has spaces or shell characters; a
pipeline step's `env` replaces the value of an argument the same way (single quotes), and a name that is
not an argument of the script is exported before it.

## Script placeholders

At submission bujang adds its hooks to the job script: `$JR_JOB_ID` / `$JR_JOB_DIR`, a snapshot of
the job, the SOCKS proxy (`proxy: true`) and the EXIT trap that runs `epilogue.sh` on the login
node. A script chooses where with two optional lines, each at most once (a line that is exactly
`# {START}` or `# {END}`, surrounding spaces allowed; a repeated one, or `# {END}` before
`# {START}`, is a 400 error):

* `# {START}`: exports `JR_JOB_ID` and `JR_JOB_DIR` (written in at submission), `mkdir -p
  "$JR_JOB_DIR/meta"`, snapshots `scontrol show job --json` into `meta/job_info.json` (the job
  entry, `.jobs[0]`, with `jq`; without `jq` the raw output goes to `meta/job_info.raw.json`), then
  the proxy hook and the EXIT trap. It never fails the job, never turns on `set -x` and prints no
  secret. Put the arguments and `{{ secrets.NAME }}` lines above it and `set -x` below it: what
  is above `# {START}` stays above it.
* `# {END}`: snapshots `meta/job_info.json` again and writes the time to `meta/end.txt`. It runs
  only if the script gets there: under `set -e` a failing script never reaches it. The EXIT trap
  (epilogue, `meta/epilogue.txt` with the exit code) is what always runs, so END is an extra hook,
  not a replacement.
* Without `# {START}` its content goes after the shebang / `#SBATCH` header, as before (with only
  `# {END}` too). Without `# {END}` there is no END block. ssh steps of a pipeline (outside of
  Slurm) get START / END without the Slurm hooks, and are run as is without placeholders.

The snapshot is `meta/job_info.json` and not `meta/info.json`: `info.json` is the local mirror's
cache of the same `scontrol` entry, written once the job is over, and a running-state copy from the
cluster would replace it at the next rsync.

Everything bujang inserts sits between markers, `# >>> bujang START (inserted at submit) >>>` ...
`# <<< bujang START <<<` (also `END`, `HOOKS` for the after-header fallback and `PIPELINE` for the
`JR_PIPELINE_*` of pipeline steps). Saving a submitted script as a template, editing a job to
resubmit it (`GET /api/slurm/jobs/<id>/script`: `script` without the blocks, `raw_script` as
submitted), the scheduled-job template diff and a rerun turn the blocks back into the placeholders
(and drop `HOOKS` / `PIPELINE`), so templates never collect inserted code and a rerun replaces
the blocks instead of repeating them. Submitting an expanded script expands it again cleanly.

```bash
# ---- Arguments
# before `set -x`: not traced
export FOO={{ secrets.FOO }}

# {START}

set -ex
# ---- Script
python train.py

# {END}
```

is submitted (job `train_ab12cd34`, no proxy) as:

```bash
# ---- Arguments
# before `set -x`: not traced
export FOO=<the secret>

# >>> bujang START (inserted at submit) >>>
# --- job folder and bookkeeping (it does not turn on tracing, nothing secret is printed) ---
export JR_JOB_ID=train_ab12cd34
export JR_JOB_DIR="$(eval echo ~/scratch/bujang/train_ab12cd34)"
mkdir -p "$JR_JOB_DIR/meta" 2>/dev/null || true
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
date -Is > "$JR_JOB_DIR/meta/end.txt" 2>/dev/null || true
# <<< bujang END <<<
```

The blocks are `bujang/scripts/hook_start.sh`, `hook_proxy.sh`, `hook_epilogue.sh` and
`hook_end.sh` (`BujangConfig.scripts_dir` to use your own).
