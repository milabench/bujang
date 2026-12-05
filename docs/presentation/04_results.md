# 4 · Results inspection

The results are on your machine, organized, and readable without a plotting script. Target: 2:20.
Have the `lr-sweep` runs finished before recording.

### 4.1 · Chapter card
- **View:** Title card "4 · Results"
- **Duration:** 0:03
- **On screen:** chapter title only.

### 4.2 · Overview tab
- **View:** Browser, MNIST job page, Overview tab
- **Duration:** 0:18
- **On screen:** loss, accuracy, samples/s, GPU load and memory.

> Back to the MNIST run. The Overview tab already plots the loss, the accuracy, the throughput, and the GPU load and memory. I didn't write any plotting code.

### 4.3 · Where the data comes from
- **View:** Editor, `train.py`, the instrumentation lines highlighted
- **Duration:** 0:22
- **On screen:**
  ```python
  from bujang.instrumentation import event, setup_events

  setup_events(attach_logging=True, instruments=["gpu"])
  event("train", epoch=epoch, step=step, loss=loss.item())
  ```

> This is all it takes in the training script: setup_events, then one event call per step. It writes JSON lines to the job's output folder, using the standard library only. The GPU sampling comes with it.

### 4.4 · Logs
- **View:** Browser, Logs tab, type `Error` in the search
- **Duration:** 0:12
- **On screen:** the matching lines highlighted.

> Logs are searchable. When something crashes, search for the error instead of scrolling a ten thousand line file.

### 4.5 · The job folder
- **View:** Terminal, `tree -L 2 <job folder>/jobs/<id>`
- **Duration:** 0:20
- **On screen:** the job script, `arguments.json`, logs, accounting, `output/`.

> Everything is a folder on my laptop: the script as it was submitted, its arguments, the logs, the Slurm accounting and the outputs. Scratch gets purged. This copy doesn't.

### 4.6 · Views of it
- **View:** Terminal, `tree -L 2 clusters experiments`
- **Duration:** 0:15
- **On screen:** symlinks by cluster and by experiment.

> Next to it, views made of symlinks: by cluster, by experiment, by group. Plain folders that any tool can open.

### 4.7 · The experiment page
- **View:** Browser, `/experiments/lr-sweep`, Overview
- **Duration:** 0:18
- **On screen:** the three runs on the same charts, one colour each.

> The experiment page puts the runs of the sweep side by side, from every cluster at once.

### 4.8 · Your own layout
- **View:** Browser, edit the overview layout, add one chart
- **Duration:** 0:12
- **On screen:** the new chart appears.

> You choose the charts. The layout is saved for the next sweep.

### 4.9 · Reports
- **View:** Browser, a job with an HTML report in its artifacts
- **Duration:** 0:10
- **On screen:** the report rendered in the page.

> Any HTML report or image the job writes to its output shows up here too.

### 4.10 · Janitor
- **View:** Browser, Janitor page, **Archive** on an experiment
- **Duration:** 0:12
- **On screen:** the archive confirmation.

> And when an experiment is over, the janitor archives it and cleans up the cluster side.
