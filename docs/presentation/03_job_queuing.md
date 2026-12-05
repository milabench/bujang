# 3 · Job queuing

From a first job to a pipeline across clusters. Target: 3:15.
Use short `EPOCHS` and a warm uv cache so the jobs end on camera, or cut the waits.

### 3.1 · Chapter card
- **View:** Title card "3 · Jobs"
- **Duration:** 0:03
- **On screen:** chapter title only.

## 3a · First job

### 3.2 · A script is a form
- **View:** Browser, Submit page with `hello_world.sh`; the script on the left, the form on the right
- **Duration:** 0:22
- **On screen:** highlight an `export NAME=VALUE` line and its form field together.

> Let's submit a first job: hello world, which comes with bujang. A job script is an ordinary sbatch script. The export lines of its Arguments section become this form.

### 3.3 · Values go back into the script
- **View:** Browser, same page; edit a field, the script preview updates
- **Duration:** 0:14
- **On screen:** the changed value in the script.

> Change a value here and it's written into the script on submit. The arguments are also saved with the job, to compare runs later.

### 3.4 · Profiles
- **View:** Browser, the profile dropdown open
- **Duration:** 0:18
- **On screen:** pick `mila/partitions/unkillable-cpu`, then switch to a fir profile.

> The profile picks the cluster and the sbatch arguments: partition, GPUs, time. Same script, another profile, another cluster. Nothing to copy, nothing to reinstall.

### 3.5 · Submit and follow
- **View:** Browser, job page; states change, the log streams
- **Duration:** 0:18
- **On screen:** PENDING → RUNNING → COMPLETED, live log.

> Submit. bujang sends the job folder to the cluster, runs sbatch on the login node, and follows the job. The log streams while it runs.

## 3b · A real training job

### 3.6 · MNIST
- **View:** Browser, Submit page with `mnist_example.sh` on a GPU profile
- **Duration:** 0:22
- **On screen:** set `EPOCHS`, `LEARNING_RATE`, and the experiment field to `lr-sweep`.

> Now real training: MNIST, from the bujang example repository. Set the epochs and the learning rate, and give it an experiment name. Every run of the sweep is grouped under it, whatever cluster it runs on.

### 3.7 · Rerun with one change
- **View:** Browser, **Rerun** twice with another `LEARNING_RATE`, then the job list
- **Duration:** 0:12
- **On screen:** three `lr-sweep` jobs in the list.

> For the next values, rerun the job and change one argument. Three runs in a few seconds.

## 3c · Pipelines: no internet on compute nodes

### 3.8 · The problem
- **View:** Diagram: login node (internet) | compute nodes (no internet), a red cross on `pip install`
- **Duration:** 0:12
- **On screen:** the cross on `pip install` and `huggingface download`.

> A classic problem: on many clusters, compute nodes have no internet. The job can't pip install, or download a dataset.

### 3.9 · A setup step, then the training
- **View:** Browser, pipeline page of `lynx_mnist_example`, its graph
- **Duration:** 0:25
- **On screen:** step 1 "mnist prepare" (CPU, proxy) → step 2 "mnist train" (GPU, held).

> A pipeline solves it. The first step does the setup where there is internet: here on lynx, a CPU job going through a SOCKS proxy to the login node. The training job waits in the GPU queue, held, and starts only if the setup succeeded.

### 3.10 · Another cluster, other rules
- **View:** Browser, `trillium_mnist_example` graph
- **Duration:** 0:10
- **On screen:** the setup is an ssh step on `tri-dm1`.

> On trillium, the setup runs over ssh on the data mover node instead.

### 3.11 · Fan out, fan in
- **View:** Browser, `sweep_pipeline` run with `LR=0` on one branch
- **Duration:** 0:22
- **On screen:** prepare → three training branches → report; one branch red, what depends on it skipped.

> Pipelines also fan out and back in: one preparation, three training branches, one report. With a learning rate of zero, one branch fails, and you see exactly what that does to the rest.

## 3d · The rest

### 3.12 · Montage
- **View:** Quick cuts, 3 s each
- **Duration:** 0:14
- **On screen:** a scheduled job (cron), a job array, Cancel, Release on a held job.

> And everything else you'd expect: jobs on a schedule, job arrays, cancel, rerun, release a held job.
