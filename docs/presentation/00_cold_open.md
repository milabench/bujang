# 0 · Cold open

Show the end result before explaining anything. Target: 0:45.

### 0.1 · Live job list
- **View:** Browser, Jobs page, full screen
- **Duration:** 0:10
- **On screen:** a dozen jobs on mila, fir and lynx. States change live (PENDING → RUNNING).

> This is every job I ran this week. Three clusters, one page, updating live.

### 0.2 · One job, plotted
- **View:** Browser, job page, Overview tab
- **Duration:** 0:08
- **On screen:** click a finished MNIST job; loss and samples/s charts draw in.

> Each job comes with its logs and its metrics, already plotted. And all of it is on my laptop.

### 0.3 · The usual way
- **View:** Terminal montage, quick cuts, slightly desaturated
- **Duration:** 0:12
- **On screen:** `ssh mila`, `sbatch train.sh`, `watch squeue -u $USER`, `scp mila:~/scratch/run/*.log .`, then the same on `fir`.

> Here is how most of us do it. ssh to a login node, sbatch, squeue in a loop, scp the logs back. Then again on the next cluster.

### 0.4 · Title card
- **View:** Title card: logo + three promises
- **Duration:** 0:15
- **On screen:** *No server to deploy* · *Results on your machine* · *Every cluster in one place*

> bujang does the same thing, from your laptop. It uses your own ssh. You don't deploy a server, and nothing gets installed on the cluster. Let's set it up from scratch.
