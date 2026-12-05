# 5 · Integrating with an existing research repository

The chapter that makes bujang part of the research workflow rather than a nicer squeue.
Keep it even if other chapters get shortened. Target: 2:35.
Start from a clean clone of `bujang_example` with no `bujang/` folder in it.

### 5.1 · Chapter card
- **View:** Title card "5 · Your repository"
- **Duration:** 0:03
- **On screen:** chapter title only.

### 5.2 · A repo like yours
- **View:** VS Code, the repository tree
- **Duration:** 0:10
- **On screen:** `train.py`, `model.py`, `pyproject.toml`; no bujang anywhere.

> Most of us already have a research repository. Here's one: a training script, a model, and no bujang anywhere.

### 5.3 · Register it
- **View:** Browser, Projects page, add `myrepo` with the repository path
- **Duration:** 0:15
- **On screen:** the project card appears.

> Register it as a project: a name and the path. bujang makes one folder in the repo, called bujang, and keeps everything for the project there.

### 5.4 · What appears in the repo
- **View:** VS Code, the new `bujang/` folder expanded
- **Duration:** 0:18
- **On screen:** `README.md`, `jobs/`, `experiments/`, `profiles.yaml`, `clusters.yaml`, `scripts/common/`

> Links to the jobs, the experiments, and the configuration: profiles, clusters, scripts. The links only make sense on this machine. The configuration is meant to be committed with the code.

### 5.5 · The launch script lives with the code
- **View:** VS Code, create `bujang/scripts/common/train.sh`; then the browser Submit page
- **Duration:** 0:22
- **On screen:** the Arguments section; then `myrepo:train.sh` in the script list.

> Let's move the launch script into the repo. Same layout: an Arguments section, then the script. It shows up in the UI right away, as myrepo colon train dot sh. No reload.

### 5.6 · Instrument the training loop
- **View:** VS Code, `git diff train.py`
- **Duration:** 0:18
- **On screen:** a three line diff.

> Then the instrumentation, in the existing training loop. The diff is three lines. In the job, pip install bujang with no dependencies: it doesn't touch your environment.

### 5.7 · Profiles in the repo
- **View:** VS Code, `bujang/profiles.yaml`
- **Duration:** 0:12
- **On screen:** `a100` and `cpu-prep` profiles.

> Profiles can live in the repo too. A collaborator who clones it gets the same resource choices.

### 5.8 · Results next to the code
- **View:** Browser, submit with the project picker on `myrepo`; then VS Code, `bujang/experiments/lr-sweep/`
- **Duration:** 0:20
- **On screen:** the runs appear in the editor's file tree; open one `output/data.jsonl`.

> Submit with the project selected. The runs show up inside the repository, grouped by experiment, and you open the results right from your editor.

### 5.9 · Which code made this result
- **View:** VS Code, `output/commit.txt` of a run
- **Duration:** 0:10
- **On screen:** a commit hash, then `git show` of it.

> Each run records the commit it used. A result always points back to the code that produced it.

### 5.10 · What to commit
- **View:** VS Code, `.gitignore`, add `bujang/jobs/`
- **Duration:** 0:10
- **On screen:** `git status`: only the configuration is staged.

> Add bujang slash jobs to your gitignore, and commit the rest.

### 5.11 · (Optional) A colleague
- **View:** Second user account, clone the repo, register it, submit `myrepo:train.sh`
- **Duration:** 0:15
- **On screen:** the same script running under another account, on another cluster.

> A colleague clones the repo, registers it on their own bujang, and runs the same script on their own cluster account.
