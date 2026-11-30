# bujang

Slurm job management that runs **on your own machine**. bujang drives your clusters the
way you already do by hand: over SSH, with your own account and `~/.ssh/config`. Nothing
to deploy, nothing installed on the cluster, no database server, no admin rights. Every
job gets the same folder on the cluster (`~/scratch/bujang/<job id>/` by default:
script, logs, accounting, outputs), and bujang rsyncs those folders back into a local
cache (`~/.local/share/bujang`), so results stay with you after the scratch is purged.

It provides job submission and monitoring, pipelines (Slurm and ssh steps with
dependencies), cron-scheduled jobs, secrets in scripts, an agent activity log (MCP
server), a React UI (`ui/`, npm `@milabench/bujang`), and the same HTTP API (`/api/slurm/*`) as a
FastAPI router or a Flask adapter. The only requirement: `ssh <cluster>` works without a
prompt (keys, an agent, or a ControlMaster for MFA clusters).

## Goal

* Reduce friction between researcher and compute infrastrcture
  * Encode infrastructure constraint into the job definition ((Install -> Prepare): Internet -> Run: Compute)
* Simplify complex job scheduling
  * Automated scheduled jobs
  * Simple dependency graph
  * Job bookkeeping & result downloads
  * Centralization of the data
* reduce the amount of tokens needed to do routine tasks
  * No more custom ssh + bash scripts needed to submit & monitor jobs
  * Fewer mistakes/turns to submit & monitor jobs
    * Cluster limitation disclosed to agent before hand

## Install

```bash
uv tool install bujang          # `bujang serve`: API + UI + MCP (UI built in, no Node needed)
uv add bujang                   # the FastAPI router, in your app
uv add "bujang[mila]"           # + the Mila clusters plugin (bujang-mila)
pip install "bujang[flask]"     # + the Flask adapter
```

FastAPI, uvicorn and the MCP server come with bujang: the default server works out of the box.

bujang and its plugins are on PyPI. From git, or a source checkout, see
[Development](#development).

The wheel and the sdist ship the built UI (`bujang/cli/serve/static`). Building from a git
checkout runs `npm ci && npm run build:app` in `ui/` when it is missing (setup.py), and fails with
a clear message without npm. Editable installs (`uv sync`) skip that step. The React views are the
npm package `@milabench/bujang`, see [ui/README.md](ui/README.md):

```jsonc
"@milabench/bujang": "^0.1.1"
```

or, next to a checkout, in the host's `pyproject.toml`:

```toml
[tool.uv.sources]
bujang = { path = "../bujang", editable = true }
```

Extras: `flask` (the Flask adapter), `mila` (`contrib/bujang-mila`), `mcp` (`requests`, for the standalone MCP process), `dev`. `fastapi` and `server` are kept as empty extras: the server is installed by default.

## Run the default server

```bash
bujang init                          # pick the job folder (asks; default: the current folder)
bujang secret add HF_TOKEN           # hidden prompt; scripts use {{ secrets.HF_TOKEN }}
bujang serve                         # http://127.0.0.1:8000: API + UI + MCP endpoint at /mcp
bujang serve --config ~/clusters.yaml --port 8080
bujang serve --no-mcp                # without the MCP endpoint
bujang cleanup --dry-run             # old job folders of the local cache without data
bujang ssh install --plugin mila --set MILA_USER=me --set ALLIANCE_USER=me2   # ~/.ssh/config entries
bujang ssh test                      # can bujang reach every cluster?
```

### Updates

The UI checks PyPI for a newer bujang once a day (the server caches the answer in
`<job folder>/state.db`; `GET /api/slurm/update?force=1` asks now). When one is out,
an **Update** button shows under the version in the side panel: it runs the installer that
installed bujang (`uv tool upgrade bujang`, or pip / `uv pip` in a virtual environment), restarts
`bujang serve` and reloads the page. Jobs on the clusters keep running. A source checkout is not
updated (`git pull`), nor is bujang inside another app (read-only settings). `BUJANG_UPDATE_CHECK=0`
turns the check off: nothing is sent to PyPI.

## Job folder and secrets (`bujang init`, `bujang secret`)

`bujang init` picks the job folder, the folder of this machine where bujang mirrors every job
(logs, outputs, metadata) and keeps its database and secrets. It writes `local_cache` to
`~/.config/bujang/config.yaml`, the user file every command and server reads, and creates the
folder. `--job-folder PATH` skips the question, `--workdir` sets the remote folder of the
clusters that do not give their own `remote_folder`. `BUJANG_LOCAL_CACHE` still wins over the
file. Jobs already in the old folder are not moved.

`bujang secret add NAME` stores a secret in `<job folder>/.secrets` (mode 0600), where the
server reads it; job scripts use it as `{{ secrets.NAME }}`. The value comes from a hidden
prompt (asked twice), or from stdin with `--stdin` (`pass show hf | bujang secret add HF_TOKEN
--stdin`), never from the command line. An existing secret is kept unless `--force`. An
environment variable of the same name wins over the file: the command warns about it.

## Local layout and organizers (`bujang organize`)

```
<job folder>/
  jobs/<job id>/                        every job of every cluster: the rsync target, the only copy
  jobs/<run id>/                        a pipeline run: pipeline.json, pipeline.log, a link per step
  clusters/<cluster>/<job id>        -> ../../jobs/<job id>
  experiments/<experiment>/<job id>  -> ../../jobs/<job id>
  state.db                              the index of jobs/, small state, agent activity (SQLite)
  scripts/  profiles.yaml  bujang.db
```

The pages read `state.db`, not the job folders: the jobs list, the filters and the cluster lookups
are SQL queries. A background task (every `sync_interval` seconds, 30 by default) rsyncs the
clusters with jobs that are not over and indexes the job folders that changed (from rsync's
`--itemize-changes`); submissions and bujang's own writes update their job right away, and the
hourly book keeping compares every folder with the index (changes made by hand). The Refresh
button of the jobs page syncs now (`POST /api/slurm/sync`; `GET` says when it last ran). The job
folders stay the source of truth: delete `state.db` and the index is rebuilt from `jobs/` (the
agent activity and the local Slurm jobs, which are not derived from the folders, go with it).

`jobs/` is the source of truth. The other folders are views of it kept by **organizers**: each
one maps a job to paths inside its folder, and bujang keeps those paths relative symlinks to the
job (made at submission, refreshed after each book keeping, `bujang organize` rebuilds them all,
`--dry-run` to preview). A pipeline run is a job folder too, placed like any job. bujang only
touches the symlinks that point into `jobs/`: anything else you put in an organizer folder stays.

Built-in organizers:

* `clusters`: `clusters/<cluster>/<job id>`; a run under every cluster it ran on.
* `experiments`: `experiments/<experiment>/<job id>`. The experiment is the optional `experiment`
  of the submission (`POST /submit`, `/pipeline/run`, the MCP `submit_job` / `run_pipeline`
  tools, kept in `meta/experiment.txt`; a run gives it to all its steps), else the `EXPERIMENT`
  argument of the script (the `experiment_argument` setting names another one).

Your own: subclass `Organizer`, give it a folder `name` and a `paths(job)` method.

```python
# ~/.config/bujang/months.py
import time
from bujang.organizer import Organizer


class ByMonth(Organizer):
    name = "months"

    def paths(self, job):  # job: JobInfo (id, path, kind, cluster, meta(), argument(), steps)
        return [f"{time.strftime('%Y-%m', time.localtime(job.created))}/{job.id}"]
```

```yaml
# ~/.config/bujang/config.yaml
organizers:                        # unset: the built-in ones and the installed ones
  - clusters
  - experiments
  - months.py:ByMonth              # a file (relative to ~/.config/bujang) or module:Class
  - {use: experiments, argument: RUN_GROUP}   # options go to the class
```

An installed package registers its organizers with the entry point group `bujang.organizers`.
A host embedding bujang can pass `Organizer` objects: `BujangConfig(organizers=[ByMonth()])`.
Folders of the old layout (job folders at the root, `.pipelines/`) move into `jobs/` the first time
bujang starts.

## Reports and artifacts

A job writes its results in `output/` of its job folder (the early sync lands there too). The server
delivers the files of `output/`, and of `runs/` and `results/` for older job folders (the
`artifact_dirs` setting): HTML reports, plots, metrics. The job page lists them, reports first; a
report opens in a new tab at `/api/slurm/jobs/<job id>/artifacts/output/report.html`, so its
relative links (`img/loss.png`, `plot.js`) load next to it. Nothing else of the job folder is
delivered (its `script.sbatch` holds the resolved secrets), nor links out of these folders.

Reports run sandboxed (`Content-Security-Policy: sandbox allow-scripts ...`): their scripts run in
an origin of their own and cannot call the bujang API, so a report cannot submit or cancel jobs.
They also cannot `fetch()` files next to them: embed the data (most plotting libraries do), or
set `artifact_sandbox: false` for reports you trust.

### JSONL data and plots

The JSONL files of these folders (`*.jsonl`, `*.ndjson`, `*.data`) feed the
**Overview** tab of the job logs page, which plots them with Vega-Lite (what Altair produces):

* `GET /api/slurm/jobs/<job id>/data`: the files, each with its events and fields (type, count,
  min / max or the distinct values), cached until the file changes.
* `GET /api/slurm/jobs/<job id>/data/rows?files=output/*.data&event=data&fields=rate,test&limit=50000`:
  the rows as a JSON array, each with `_file` and `_name` (the file name without its suffix).
  `files` takes comma separated paths or glob patterns, all files when absent; `require=rate` keeps
  only the rows that have these fields (the others do not count in `limit`).

An event record `{"event": "data", "data": {...}}` becomes the row `{"event": "data", ...}`;
nested values keep their nesting, so a field reads `gpudata.0.power`. The rows URL is a data source
for Altair as is:

```python
alt.Chart(alt.Data(url=".../api/slurm/jobs/<job id>/data/rows?event=data", format=alt.DataFormat(type="json")))
```

## Local cluster and fake Slurm (`bujang slurm`)

A cluster with `ssh: local` is this machine: bujang runs its commands in a local shell instead of
over ssh, and its jobs on a fake Slurm that runs them here. Everything else works as on a real
cluster (job folders, prologue / epilogue, pipelines and their dependencies, book keeping, the UI):
handy to try bujang, to run small jobs, and in tests.

```yaml
# ~/.config/bujang/config.yaml
clusters:
  here: {ssh: local}               # job folders in <job folder>/.cluster/, unless remote_folder is set
profiles:
  local-cpu: {cluster: here, args: ["--time=1:00:00"]}
```

The fake Slurm (`bujang/server/fakeslurm.py`) has `sbatch`, `squeue`, `sacct`,
`scontrol` (show job, hold, release), `scancel` and `sinfo`, with the options bujang and most
scripts use: `#SBATCH` lines, `--dependency` (afterok, afterany, afternotok, after), `--hold`,
`--time` (TIMEOUT), `--wrap`, `--parsable`, `--wait`, output patterns, and the `--json`, `-o` and
`-P` outputs. Resources are recorded, not enforced: a job starts as soon as its dependencies allow.
No job arrays, no srun / salloc. The job runs with the folder and environment of its `sbatch`.

The server does all the work: it keeps the jobs in a database of their own (`<job folder>/fakeslurm.db`
for a local cluster, `$BUJANG_FAKE_SLURM_DB` for `bujang slurm serve`), and a scheduler thread starts
them when their dependencies allow, runs them with `bash`, enforces their time limit and records how
they ended. The jobs run in sessions of their own: they survive a restart of the server, which then
finds them again (pid, and the exit code each job writes in the spool folder next to the database).

The fake Slurm is a server: `bujang serve --fake-slurm` (or `BUJANG_SERVE_FAKE_SLURM=1`) serves it
next to the bujang API, at `/api/fakeslurm/<command>` (off by default), and `bujang slurm serve`
serves it alone. `bujang/server/fakeslurm_api.py` has a FastAPI router and a Flask blueprint for other hosts. The
`sbatch`, `squeue`, ... of the local cluster are shims (`bujang/fakeslurm_shim.py`, standard library
only) that only send their command line to it and print the answer, so a local cluster needs the
server running. It is not part of the bujang API: the UI and the MCP tools use
the regular routes, which reach the fake Slurm through the shims like they reach a real cluster.
`sbatch --wrap` runs any command as the server's user: keep the server on 127.0.0.1.

```bash
bujang slurm sbatch --wrap 'echo hi'      # the commands by hand, sent to $BUJANG_FAKE_SLURM_URL
bujang slurm squeue
bujang slurm shims ~/bin/fakeslurm --url http://127.0.0.1:8000/api/fakeslurm   # forward to a server
bujang slurm serve --port 8001 --shims ~/bin/fakeslurm   # the fake Slurm server alone, and its shims
```

## SSH setup (`bujang ssh`)

Plugins can ship the `~/.ssh/config` entries of their clusters. `bujang ssh` manages them:

```bash
bujang ssh show    --plugin mila                    # print the block
bujang ssh install --plugin mila --set MILA_USER=me --set ALLIANCE_USER=me2
bujang ssh install --plugin mila --dedupe           # also drop older Host entries for the same aliases
bujang ssh remove  --plugin mila                    # undo
bujang ssh test    [CLUSTER ...] [--json]           # connect to each cluster, read only
```

* `install` writes the block between `# >>> bujang:<plugin> <version> ...` / `# <<< bujang:<plugin> <<<`
  anchors, and replaces it in place on the next install (an update). The placeholder values are
  remembered in the block (`# bujang-vars:`), prompted for on a terminal, an error otherwise.
* Every write backs the file up first (`<file>.bujang-<YYYYmmdd-HHMMSS>.bak`, `--no-backup` to skip),
  prints the diff (`--dry-run`: only the diff), keeps the file mode, line endings and everything
  outside the anchors, and checks each alias with `ssh -G`.
* ssh uses the first value it finds: a `Host` entry above the block with the same alias wins over
  bujang's. `install` warns about each one; `--dedupe` removes those aliases (never wildcards,
  `Match` or `Include` lines).
* `test` checks, for every cluster and ssh executor host (data movers): an open ControlMaster
  connection (`ssh -O check`), a connection without prompts (BatchMode; auth / MFA, host key, DNS,
  timeout and refused are told apart), the Slurm commands and the remote workdir. Exit code 0 when
  every host passes. On clusters with MFA, run `ssh <alias>` once in a terminal first.

## Settings page

The UI's Settings page (`/settings`) shows and edits what `bujang init`, `bujang ssh` and
`bujang secret` manage, through the same code:

* **Folders**: the job folder (`local_cache`, applies at the next start), the default remote workdir
  (`workdir`, applies now), each cluster's `remote_folder` and where it comes from, the user file
  and the config sources. Saving writes `~/.config/bujang/config.yaml` like `bujang init`. A badge says
  when a `BUJANG_*` variable or the host's code sets the field, so the file has no effect.
* **Database**: the URL with its password masked, the backend, the row counts of bujang's tables.
  `database_url` is editable (restart needed) unless the host passes `database=` in code.
* **SSH**: per plugin, whether its block is in the ssh config (version, remembered values,
  placeholders, conflicting `Host` entries); install / update (Preview shows the diff, Apply backs
  the file up and writes it), remove, and the connection test of `bujang ssh test` (read only,
  BatchMode, a deadline). The ssh config file can be changed (default `~/.ssh/config`).
* **Secrets**: the names (never the values), their source and whether an environment variable
  shadows them; add / replace (password input) and delete.
* **General**: version, plugins, default cluster, the MCP endpoint and the listening host.

Editing is on for `bujang serve` / `bujang dev` (`create_app(settings_writable=True)`, the default)
and **off for hosts** that embed bujang with `create_router` / `register_flask`: the page is
read-only and `PUT /settings`, `POST /settings/ssh/install` and `POST /settings/ssh/remove` answer
403. A host turns it on with `BujangConfig(settings_writable=True)` (or `BUJANG_SETTINGS_WRITABLE=1`
with `from_env()`). Those routes also need an `application/json` body, so a cross-site form cannot
call them. The secret routes (`/secrets/set`, `/secrets/delete/<name>`) keep their contract and do
not look at the flag. A host that serves MCP somewhere else sets `BujangConfig(mcp_url=...)` (or the
UI's `<BujangProvider mcpUrl=...>`) so the Agent Activity page shows where agents connect.

## Configuration

Clusters, profiles and scripts are YAML, merged in this order (later wins, per key):
plugins (entry point group `bujang.plugins`, e.g. `bujang[mila]`) <
`~/.config/bujang/*.yaml` < `BUJANG_CONFIG` / `--config` / `config_paths` < explicit fields.

```yaml
# ~/.config/bujang/clusters.yaml
clusters:
  mycluster:
    ssh: mycluster              # ~/.ssh/config alias
    remote_folder: ~/scratch/bujang
    proxy: true                 # compute nodes get internet through the login node
    nodes: nodes/mycluster.yaml # node types and their slurm "chunks" (one profile each)
profiles:
  short-gpu: {cluster: mycluster, args: ["--gpus=1", "--time=1:00:00"]}
scripts: scripts                # scripts/<cluster>/*.sh, scripts/<cluster>/pipeline/*.json
default_cluster: mycluster      # any BujangConfig field can be set here
```

`GET /api/slurm/config/sources` shows which plugin or file each cluster came from.
In code, everything is a `BujangConfig` field (`bujang/config.py`); `BujangConfig.from_env()`
reads `BUJANG_<FIELD>` variables (`BUJANG_LOCAL_CACHE`, `BUJANG_PLUGINS=mila`, ...).
`BujangConfig.from_env(extra_config_paths=["config/clusters.yaml"])` adds the host's files after
the `BUJANG_CONFIG` ones instead of replacing them.

Example scripts and pipelines (hello world, job array, pipelines that prepare on the login node and
run offline, ...) come with bujang and the Mila plugin: see [docs/EXAMPLES.md](docs/EXAMPLES.md).

Job scripts can say where bujang puts its bookkeeping with `# {START}` / `# {END}` lines, see
[Script placeholders](#script-placeholders), and take arguments, see [Script arguments](#script-arguments).

Secrets in scripts (`{{ secrets.NAME }}`) come from the environment, Bitwarden (`bw`),
`secrets.toml` / `.secrets` in the local cache, or `BUJANG_SECRET_CMD`. Bitwarden takes
`BujangConfig(bitwarden_collection=..., bitwarden_session=...)` (or `BUJANG_BW_COLLECTION` /
`BW_SESSION`); `create_default_store(root, collection=..., session=...)` builds the same chain.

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

## Include it in a FastAPI app

```python
from fastapi import Depends, FastAPI
from bujang import Bujang, BujangConfig
from bujang.fastapi import create_router

bujang = Bujang(BujangConfig(config_paths=["config/clusters.yaml"], database=engine))
app = FastAPI(lifespan=...)  # call bujang.start() / bujang.stop() in the lifespan
app.include_router(create_router(bujang, prefix="/api/slurm", dependencies=[Depends(auth)]))
```

## Flask

```python
from bujang.flask import register_flask

bujang = Bujang(BujangConfig(database=session_factory, scheduler=app_scheduler, cache=flask_cache))
register_flask(protected_blueprint, bujang)  # routes under /api/slurm, auth is the blueprint's
bujang.start()  # book keeping + scheduled-job checker
```

Both adapters answer with the same status codes and the same JSON bytes.

## Logging

bujang logs to the `bujang` logger and adds no handler to it: the host decides where it goes,
e.g. `logging.getLogger("bujang").addHandler(...)` or `logging.basicConfig(level=logging.INFO)`.
`bujang serve` uses uvicorn's logging.

`bujang.logs` sets up JSON lines with the standard library: one JSON object per record (ts, level,
logger, message, module, func, line, the `extra=` fields, the traceback in `exc`).

```python
from bujang.logs import setup_jsonl, read_jsonl

setup_jsonl("~/logs/bujang.jsonl")  # the `bujang` logger, INFO and above
setup_jsonl(logger="", level="DEBUG")  # any logger (here the root one), to stderr
logging.getLogger("bujang").info("submitted", extra={"job_id": 4242})
records = read_jsonl("~/logs/bujang.jsonl")  # list of dicts
```

## MCP server

`bujang serve` and `bujang dev` serve the MCP endpoint by default, on the same port as the API
and the UI. Agents submit and monitor jobs through the same code as the UI, and what they do
shows up on the Agent Activity page:

```bash
claude mcp add --transport http bujang http://127.0.0.1:8000/mcp --header "X-Agent-Name: my-agent"
```

`--no-mcp` (or `BUJANG_SERVE_MCP=0`) turns it off. In your own FastAPI app, mount it the same
way the default server does, and run its session manager in the app lifespan:

```python
from bujang import mcp_server

manager = mcp_server.mount(app, host="127.0.0.1", url="http://127.0.0.1:8000")
# lifespan: async with manager.run(): yield
```

It can also run on its own port, as a thread of a Flask or ASGI host
(`mcp_server.serve_in_background(app)`, port `BUJANG_MCP_PORT`, 5002), or as a separate process
talking to a bujang server over HTTP (`python -m bujang.mcp_server --url http://127.0.0.1:8000`,
stdio, or `--http`). The environment variables (`BUJANG_MCP_*`, see `bujang/mcp_server.py`) give
the defaults, `configure()` overrides them. The MCP server object is created on first use, so
`name` can be set by the host.

## Database (scheduled jobs)

`database` is an Engine, a sessionmaker, or a callable returning a session context manager.
The standalone server uses sqlite in the local cache (`create_tables=True`). A host with
alembic adds bujang's metadata and autogenerates the migration:

```python
# alembic/env.py
import bujang.models

target_metadata = [Base.metadata, bujang.models.Base.metadata]
```

## Development

```bash
uv sync --all-extras
bujang dev                 # API with auto-reload on 127.0.0.1:8000 + UI dev server (HMR)
                           # open http://127.0.0.1:5173; --port, --ui-port, --config, --plugins
uv run pytest
uv run ruff check . && uv run ruff format --check .
cd ui && npm run build:app # bundle the UI into bujang/cli/serve/static for `bujang serve`
```

With `bujang dev`, open the UI port (5173): in dev mode the API port (8000) redirects its UI paths
there instead of serving the bundled build (`.vscode/settings.json` makes VS Code open 5173).

## Release

Bump the version in `pyproject.toml`, `bujang/__init__.py`, `contrib/bujang-mila/pyproject.toml`
and `ui/package.json` (+ `npm install` for the lock file), check with
`python .github/scripts/check_version.py`, then push a tag `v<version>`.
`.github/workflows/release.yml` builds `bujang-ui-<version>.tgz` (`npm pack`), the standalone UI,
the sdist and wheel of `bujang` and `bujang-mila`, and attaches them to a GitHub release of the tag.
It fails if a version differs from the tag.

`bujang dev` needs a source checkout (it runs `npm run dev` in `ui/`, `npm install` first
if needed). Ctrl-C stops both; if one of them exits, the other is stopped too.
