# Examples

bujang ships example scripts and pipelines. They show up in the UI's script and pipeline lists
with the other templates, and through the API
(`GET /api/slurm/templates`, `GET /api/slurm/pipeline/template/list`). Every script starts with a
header comment saying what it shows and what to change. Open one, edit it, and save it: the copy
goes to your own scripts folder (`<local cache>/scripts/`), which wins over the shipped one.

Every example has a `# {START}` line before `set -euo pipefail` and a `# {END}` line at the end:
bujang puts its bookkeeping there at submission (`$BUJANG_JOB_ID` / `$BUJANG_JOB_DIR`, `meta/job_info.json`,
the proxy and exit hooks; `meta/end.txt` at the end). See [Script placeholders](SCRIPTS.md#script-placeholders)
for what is inserted.

Every setting of an example is an argument: an `export NAME=CONSTANT` line, with a comment above it,
in the `# ---- Arguments` section before `# {START}` (with the `{{ secrets.NAME }}` lines, before any
`set -x`). The UI shows them as a form, and the `env` of a pipeline step overrides them for that
step. A script with none still has the section, saying so. See
[Script arguments](SCRIPTS.md#script-arguments) for the rules (constants only, no `$`, no arrays).

## Built-in, any cluster (`bujang/defaults/scripts/common/`)

`common/` is searched for every cluster, after the cluster's own folder.

| File | Shows |
|---|---|
| `hello_world.sh` | the job folder (`output/` comes back to your machine), `#SBATCH` defaults vs. the profile, `{{ secrets.NAME }}` |
| `job_array.sh` | `--array`, one setting per task, `--open-mode=append` for the shared log |
| `pipeline/two_step_pipeline.json` | two Slurm jobs, the second waits for the first (`afterok`) |
| `pipeline/sweep_pipeline.json` | fan-out / fan-in: prepare, three parallel training branches (`LR` and `BATCH_SIZE` set by `env`, one followed by its evaluation), a report that waits on every branch; `LR=0` on a branch shows what a failure does |
| `pipeline_prepare.sh`, `pipeline_use.sh` | its steps: a work folder shared through `$BUJANG_PIPELINE_ID`, `env` of a step |
| `sweep_prepare.sh`, `sweep_train.sh`, `sweep_eval.sh`, `sweep_report.sh` | the steps of `sweep_pipeline.json`: one script used by several steps, results collected into `output/` |

The built-in profile `example-cpu` (`bujang/defaults/profiles.yaml`: 1 core, 1G, 10 min) runs
the pipeline on the default cluster. Redefine it in a user file if your cluster needs an account
or a partition, or pick one of your profiles in the pipeline.

## Mila clusters (`contrib/bujang-mila/bujang_mila/config/scripts/<cluster>/`)

Installed with `bujang[mila]`.

Every cluster example trains the MNIST example of [pytorch/examples](https://github.com/pytorch/examples)
(`mnist/main.py`, one GPU, or the CPU on Trillium; Mila trains the one of
[bujang_example](https://github.com/milabench/bujang_example), see below). The scripts carry no Python code: they check out
the repository at `REPO_REF` (pinned to commit `acc295dc7b90714f1bf47f06004fc19a7fe235c4`: the
flags used, `--epochs --batch-size --lr --save-model --dry-run --no-accel`, may change on `main`) and
run it with their arguments (`EPOCHS`, `BATCH_SIZE`, `LEARNING_RATE`, `DRY_RUN`). `mnist/main.py`
reads MNIST in `../data`: the job runs it in `output/` with `./data` a link to `DATA_DIR`, so the
model (`mnist_cnn.pt`), `train.log`, `metrics.txt` and `commit.txt` land in `output/` and come
back to your machine with the job folder. The code (`CODE_DIR`) and the data (`DATA_DIR`) are on
scratch, shared by the next jobs. The Mila examples have no folder arguments: they keep the code,
the data and the virtualenv in `$BUJANG_WORKSPACE_DIR` (`~/scratch/workspace/<run>`, shared by the
steps of a pipeline, never synced back), and only the training settings are arguments.

```
scripts/
  mila/          mila_gpu_example.sh                                  (internet: sets up the workspace itself)
                 pipeline/mila_split_example.json                     (PREPARE=1 on CPU, then trains on GPU)
  fir/           fir_gpu_example.sh                                   (internet)
  nibi/          nibi_gpu_example.sh                                  (internet)
  rorqual/       rorqual_gpu_example.sh  rorqual_download_example.sh  (no internet)
                 pipeline/rorqual_gpu_example.json  pipeline/rorqual_proxy_example.json
  tamia/         (same set, tamia_*)
  trillium-gpu/  (same set, trillium-gpu_*; the download runs on the data mover tri-dm1)
  lynx/          (same set, lynx_*; the download step also makes the virtualenv)
  trillium/      trillium_cpu_example.sh  trillium_download_example.sh  (CPU sub-cluster, no internet)
                 pipeline/trillium_cpu_example.json
```

| Cluster | Compute nodes | Environment | Job example | Download step first |
|---|---|---|---|---|
| mila | internet | uv, from PyPI (virtualenv in `$BUJANG_WORKSPACE_DIR`) | `mila_gpu_example.sh` | no: the job sets up the code, MNIST and the virtualenv in its workspace; optional in `mila_split_example`, a CPU job |
| fir, nibi | internet | Alliance wheelhouse (`pip --no-index`) | `<cluster>_gpu_example.sh` | no (same) |
| rorqual, tamia | no internet | Alliance wheelhouse (CVMFS, offline) | `<cluster>_gpu_example.sh` | yes, on the login node (`<cluster>/login/login`) |
| trillium-gpu | no internet | Alliance wheelhouse | `trillium-gpu_gpu_example.sh` | yes, on the data mover (`trillium-gpu/datamover/datamover`, host `tri-dm1`) |
| trillium (CPU) | no internet | Alliance wheelhouse | `trillium_cpu_example.sh` (`--no-accel`) | yes, on the data mover (`trillium/datamover/datamover`) |
| lynx | no internet | virtualenv made by the download step (uv, python on scratch) | `lynx_gpu_example.sh` | yes, on the login node (`lynx/login/login`) |

### `<cluster>_gpu_example.sh` (`trillium_cpu_example.sh`)

One job, with the cluster's own conventions in its `#SBATCH` lines and header: partitions and GPU
requests, the environment, scratch and `$SLURM_TMPDIR`. `--account` is per user: uncomment it.

* With internet (fir, nibi): the job fetches `REPO_URL` at `REPO_REF` into `CODE_DIR` (on
  scratch; empty: `code/` in the job folder), sets up the environment (`PACKAGES="torch torchvision"`)
  and `mnist/main.py` downloads MNIST into `DATA_DIR` the first time.
* Mila: trains `mnist/train.py` of [bujang_example](https://github.com/milabench/bujang_example)
  (its `main` branch) instead, which writes its training data with [`bujang.logs`](JOB_FOLDER.md#writing-jsonl-data):
  `output/data.jsonl` (`train`: loss per step, `test`: accuracy per epoch, `epoch`: samples/s) is
  plotted by the **Overview** tab of the job page, `output/log.jsonl` holds its messages; the model
  goes to `$BUJANG_WORKSPACE_DIR/checkpoints`, not `output/`. The code,
  MNIST and the virtualenv (torch, torchvision, and bujang installed with `--no-deps`) are in
  `$BUJANG_WORKSPACE_DIR` (`bujang_example/`, `data/`, `venv-mnist/`), set up under a lock so steps
  starting together set up once; the packages come from the uv cache on `$SCRATCH`. `REPO_REF`,
  `PACKAGES` and the MNIST mirror are constants of the setup block; the arguments are the training
  settings and `PREPARE` (1: the setup only, no training).
* Without internet (rorqual, tamia, trillium-gpu, trillium, lynx): the job runs offline from what the
  download step put on scratch. It stops early, with "run the `<cluster>_gpu_example` pipeline, or
  its download step, first", when `CODE_DIR` has no checkout at `REPO_REF` or `DATA_DIR` has no
  MNIST (or, on Lynx, `VENV` has no virtualenv). Submit the pipeline once; afterwards the job
  script alone runs as long as the scratch files are there (scratch is purged after a while).

### `<cluster>_download_example.sh`: the download step

Runs where there is internet and needs no Python: a shallow `git fetch` of `REPO_REF` into
`CODE_DIR` (recorded in `.git/bujang_ref`, which the job checks), and `curl` of the four MNIST
files from the mirror torchvision downloads from
(`https://ossci-datasets.s3.amazonaws.com/mnist/<file>.gz`, `torchvision.datasets.MNIST.mirrors`),
uncompressed to `DATA_DIR/MNIST/raw/<file>` (`train-images-idx3-ubyte`, `train-labels-idx1-ubyte`,
`t10k-images-idx3-ubyte`, `t10k-labels-idx1-ubyte`): `datasets.MNIST(DATA_DIR, download=True)`
finds them there and downloads nothing. On Lynx it also makes the virtualenv `VENV` (uv, python
downloaded on scratch). Running it again keeps what is there.

### Pipelines for compute nodes without internet

Two steps, the same scripts in both pipelines:

1. `<cluster>_download_example.sh`: the code and MNIST (and the Lynx virtualenv) on scratch.
2. `<cluster>_gpu_example.sh` (`trillium_cpu_example.sh`): the job, offline (`"proxy": false`).

`REPO_REF`, `CODE_DIR` and `DATA_DIR` (and `VENV` on Lynx) are arguments of both scripts, and the
`env` of both steps sets them to the same values: change them in both. `EPOCHS` (and the other
training settings) are arguments of step 2.

They differ in where step 1 gets internet:

| Pipeline | Step 1 | How |
|---|---|---|
| `<cluster>_gpu_example` (`trillium_cpu_example`) | ssh step on the login node (`<cluster>/login/login`) or the Trillium data mover (`<cluster>/datamover/datamover`, host `tri-dm1`) | outside of Slurm, then the job is submitted `--hold` and released when step 1 succeeds |
| `<cluster>_proxy_example` (rorqual, tamia, trillium-gpu, lynx) | a small Slurm job | step 1 has `"proxy": true`: an ssh SOCKS tunnel from the compute node to the login node. git, curl and uv use it |

A step's `"proxy"` (true / false) overrides the cluster's `proxy` setting for that job. The job
steps set `"proxy": false`: they need no internet.

### Mila: partition profiles and the split pipeline

The `mila/partitions/<partition>` profiles ask for the most a job of each partition may use
([partition details](https://docs.mila.quebec/technical_reference/clusters/mila/partitions/#partition-details)),
time included: `unkillable-gpu` (1 GPU, 6 CPUs, 32G, 2 days), `unkillable-cpu` (2 CPUs, 16G),
`short-unkillable` (4 GPUs, 1000G, 3 hours), `main` (2 GPUs, 8 CPUs, 48G, 5 days), `main-cpu`
(8 CPUs, 64G), `long` and `long-cpu` (no limit, 7 days; one GPU, 8 CPUs, 48G / 64G here).

The compute nodes have internet, so `mila_gpu_example.sh` alone does everything; `mila_split_example`
moves what needs no GPU to a CPU job:

1. `mila_gpu_example.sh` with `PREPARE=1` (`mila/partitions/unkillable-cpu`): the code, MNIST and
   the virtualenv (torch, torchvision from PyPI) in the workspace of the run, no training. The
   `-cpu` profiles pass `--gres=none`, which drops the GPU of the script's `#SBATCH` lines.
2. `mila_gpu_example.sh` (`mila/partitions/unkillable-gpu`), `afterok` step 1: finds the checkout, the
   data and the packages in the same workspace (`~/scratch/workspace/<pipeline id>`), and only trains.

Run alone, `mila_gpu_example.sh` sets up its own workspace; the packages come from the uv cache on
`$SCRATCH`, so a second run downloads nothing.

## Pipeline JSON

```jsonc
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
```

The steps of a run share `$BUJANG_PIPELINE_ID` (and `$BUJANG_PIPELINE_NAME`, `$BUJANG_PIPELINE_STEP`).

`label` names a job (see [Naming a job](SCRIPTS.md#naming-a-job)): `{KEY}` is the value of the
argument or `env` KEY of each job, so a label on a `parallel` sweep group gives every branch its own
(`train lr={LR}` -> `train lr=0.1`, `train lr=0.01`). The job's own label wins over its group's, which
wins over the script's `BUJANG_JOB_LABEL`.
