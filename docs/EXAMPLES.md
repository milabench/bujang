# Examples

bujang ships example scripts and pipelines. They show up in the UI's script and pipeline lists
with the other templates, and through the API
(`GET /api/slurm/templates`, `GET /api/slurm/pipeline/template/list`). Every script starts with a
header comment saying what it shows and what to change. Open one, edit it, and save it: the copy
goes to your own scripts folder (`<local cache>/scripts/`), which wins over the shipped one.

Every example has a `# {START}` line before `set -euo pipefail` and a `# {END}` line at the end:
bujang puts its bookkeeping there at submission (`$JR_JOB_ID` / `$JR_JOB_DIR`, `meta/job_info.json`,
the proxy and exit hooks; `meta/end.txt` at the end). See [Script placeholders](../README.md#script-placeholders)
for what is inserted.

Every setting of an example is an argument: an `export NAME=CONSTANT` line, with a comment above it,
in the `# ---- Arguments` section before `# {START}` (with the `{{ secrets.NAME }}` lines, before any
`set -x`). The UI shows them as a form, and the `env` of a pipeline step overrides them for that
step. A script with none still has the section, saying so. See
[Script arguments](../README.md#script-arguments) for the rules (constants only, no `$`, no arrays).

## Built-in, any cluster (`bujang/defaults/scripts/common/`)

`common/` is searched for every cluster, after the cluster's own folder.

| File | Shows |
|---|---|
| `hello_world.sh` | the job folder (`output/` comes back to your machine), `#SBATCH` defaults vs. the profile, `{{ secrets.NAME }}` |
| `job_array.sh` | `--array`, one setting per task, `--open-mode=append` for the shared log |
| `pipeline/two_step_pipeline.json` | two Slurm jobs, the second waits for the first (`afterok`) |
| `pipeline_prepare.sh`, `pipeline_use.sh` | its steps: a work folder shared through `$JR_PIPELINE_ID`, `env` of a step |

The built-in profile `example-cpu` (`bujang/defaults/profiles.yaml`: 1 core, 1G, 10 min) runs
the pipeline on the default cluster. Redefine it in a user file if your cluster needs an account
or a partition, or pick one of your profiles in the pipeline.

## Mila clusters (`contrib/bujang-mila/bujang_mila/config/scripts/<cluster>/`)

Installed with `bujang[mila]`.

```
scripts/
  mila/          mila_gpu_example.sh
  fir/           fir_gpu_example.sh
  nibi/          nibi_gpu_example.sh
  trillium/      trillium_cpu_example.sh                 (CPU sub-cluster, 2 nodes)
  rorqual/       rorqual_gpu_example.sh
                 rorqual_prepare_example.sh  rorqual_offline_run_example.sh  rorqual_collect_example.sh
                 pipeline/rorqual_offline_example.json  pipeline/rorqual_proxy_example.json
  tamia/         (same set, tamia_*)
  trillium-gpu/  (same set, trillium-gpu_*; the offline pipeline runs steps 1 and 3 on the data mover tri-dm1)
  lynx/          (same set, lynx_*)
```

### `<cluster>_gpu_example.sh`

A PyTorch DistributedDataParallel job on one or several nodes (one `torchrun` per node, the
rendezvous on the first one), with the cluster's own conventions in its `#SBATCH` lines and
header: partitions and GPU requests, the environment (uv from PyPI on Mila, the Alliance
wheelhouse with `pip --no-index` on the Alliance clusters, a virtualenv prepared on the login node
on Lynx), scratch and `$SLURM_TMPDIR`. `--account` is per user: uncomment it.

### Pipelines for compute nodes without internet

Rorqual, tamIA, Trillium GPU and Lynx compute nodes have no internet. Both pipelines have the same three
steps and the same scripts:

1. `<cluster>_prepare_example.sh`: clone the code (`REPO_URL`, `REPO_REF`), download the data and
   install the environment (`PACKAGES`), on scratch. The environment is cached in
   `$WORK_ROOT/envs/<key>` (from `PACKAGES`) and reused by the next runs.
2. `<cluster>_offline_run_example.sh`: the GPU job. It runs offline from what step 1 prepared
   (`HF_HUB_OFFLINE`, `PIP_NO_INDEX`, ...).
3. `<cluster>_collect_example.sh`: copies the results into its job folder, so they come back to
   your machine (`KEEP_WORK=0` also removes the work folder).

The `env` of each step sets arguments of its script (`REPO_URL`, `REPO_REF`, `PACKAGES`, `EPOCHS`,
`KEEP_WORK`); `WORK_ROOT` is an argument of all three scripts and has to be the same in each.

They differ in where step 1 gets internet:

| Pipeline | Step 1 and 3 | How |
|---|---|---|
| `<cluster>_offline_example` | ssh step on the login node (`<cluster>/login/login`) or the Trillium data mover (`trillium-gpu/datamover/datamover`, host `tri-dm1`) | outside of Slurm, then the GPU job is submitted `--hold` and released when step 1 succeeds |
| `<cluster>_proxy_example` | small Slurm jobs | step 1 has `"proxy": true`: an ssh SOCKS tunnel from the compute node to the login node. git, curl and uv use it, pip needs PySocks |

A step's `"proxy"` (true / false) overrides the cluster's `proxy` setting for that job. The GPU
steps set `"proxy": false`: they need no internet.

## Pipeline JSON

```jsonc
{
  "name": "my_pipeline",            // = the file name, pipeline/my_pipeline.json
  "type": "pipeline",
  "description": "what it does, what to change",
  "definition": {
    "type": "sequential",           // or "parallel": the next node waits for every branch
    "name": "main",
    "jobs": [
      {"type": "job", "script": "prepare.sh", "profile": "<cluster>/<node>/<profile>",
       "env": {"KEY": "value"},      // sets the argument KEY of the script, or exports it before
       "proxy": true},               // slurm steps: SOCKS proxy to the login node
      {"type": "job", "script": "run.sh", "profile": "<cluster>/<node>/<profile>"}
    ]
  }
}
```

The steps of a run share `$JR_PIPELINE_ID` (and `$JR_PIPELINE_NAME`, `$JR_PIPELINE_STEP`).
