# Using bujang

## Install

As a service on this machine (Linux with systemd, or macOS with launchd), kept up to date:

```bash
curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash
curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash -s -- --extras mila
```

It runs as you (no sudo): installs uv when missing, `uv tool install bujang` (Python 3.12), runs
`bujang init` the first time (`~/bujang/jobs`, or `--job-folder`), then `bujang service serve`
and `bujang service auto-update` (below), and turns lingering on so the server outlives your
session. Re-running it upgrades bujang and rewrites the units; the config, the job folder and the
secrets are kept. `--help` lists the options (`--port`, `--host`, `--fake-slurm`, `--version`,
`--no-auto-update`, `--on-calendar`, ...), `--uninstall` removes the units and the tool.

By hand:

```bash
uv tool install bujang          # `bujang serve`: API + UI + MCP (UI built in, no Node needed)
uv add bujang                   # the FastAPI router, in your app
uv add "bujang[mila]"           # + the Mila clusters plugin (bujang-mila)
pip install "bujang[flask]"     # + the Flask adapter
```

FastAPI, uvicorn and the MCP server come with bujang: the default server works out of the box.

bujang and its plugins are on PyPI. From git, or a source checkout, see
[Development](DEVELOPMENT.md).

The wheel and the sdist ship the built UI (`bujang/cli/serve/static`). Building from a git
checkout runs `npm ci && npm run build:app` in `ui/` when it is missing (setup.py), and fails with
a clear message without npm. Editable installs (`uv sync`) skip that step. The React views are the
npm package `@milabench/bujang`, see [ui/README.md](https://github.com/milabench/bujang/blob/main/ui/README.md):

```jsonc
"@milabench/bujang": "^0.1.1"
```

or, next to a checkout, in the host's `pyproject.toml`:

```toml
[tool.uv.sources]
bujang = { path = "../bujang", editable = true }
```

Extras: `flask` (the Flask adapter), `mila` (`contrib/bujang-mila`), `instrumentation` (voir, the GPU monitoring of the job scripts), `mcp` (`requests`, for the standalone MCP process), `dev`. `fastapi` and `server` are kept as empty extras: the server is installed by default.

## Run the default server

```bash
bujang init                          # pick the job folder (asks; default: the current folder)
bujang secret add HF_TOKEN           # hidden prompt; scripts use {{ secrets.HF_TOKEN }}
bujang serve                         # http://127.0.0.1:8765: API + UI + MCP endpoint at /mcp
bujang serve --config ~/clusters.yaml --port 8080
bujang serve --no-mcp                # without the MCP endpoint
bujang cleanup --dry-run             # old job folders of the local cache without data
bujang ssh install --plugin mila --set MILA_USER=me --set ALLIANCE_USER=me2   # ~/.ssh/config entries
bujang ssh test                      # can bujang reach every cluster?
```

### Service and automatic updates (`bujang service`)

```bash
bujang service serve --port 8765         # ~/.config/systemd/user/bujang.service, enabled and started
bujang service auto-update               # bujang-update.timer: `bujang service update` once a day
bujang service auto-update --on-calendar "Sun *-*-* 04:00" --run-now
bujang service update                    # upgrade now when PyPI has a newer release, restart the units
bujang service update --check            # only say whether one is out
bujang service status                    # installed / latest version, units, next update, lingering
bujang service auto-update --uninstall
```

On macOS the same commands write launchd user agents instead of systemd units:
`~/Library/LaunchAgents/bujang.plist` (and `bujang.fakeslurm.plist`, `bujang.update.plist`), logs in
`~/Library/Logs/bujang/<name>.log`, restart with `launchctl kickstart -k gui/$(id -u)/bujang`.
`--on-calendar` takes `hourly`, `daily`, `weekly`, `HH:MM` or `Sun 04:00` (no `--delay`); a run
missed while the Mac sleeps happens at wake. The agents start at login and run while you are logged
in (there is no lingering): on a headless Mac, turn on automatic login. `--add-to-path` of
`bujang service slurm` defaults to `~/.zshenv`, the file a non interactive zsh reads.

`bujang service update` upgrades with the tool that installed bujang (as the Update button
below), then restarts the bujang units that are running (`bujang`, `bujang-fakeslurm`, or the
`--unit` given), only when the version changed, and reports a unit that did not come back
(exit code 1, see `journalctl --user -u bujang`). Jobs keep running. A source checkout is not
updated. The timer is persistent (a run missed while the machine was off happens at the next
start) and spread by a random delay (`--delay`, 1h); its logs are in
`journalctl --user -u bujang-update`. The units are user units: without lingering
(`loginctl enable-linger $USER`) they stop when you log out.

### Updates

The UI checks PyPI for a newer bujang once a day (the server caches the answer in
`<job folder>/state.db`; `GET /api/slurm/update?force=1` asks now). When one is out,
an **Update** button shows under the version in the side panel: it runs the installer that
installed bujang (`uv tool upgrade bujang`, or pip / `uv pip` in a virtual environment), restarts
`bujang serve` and reloads the page. Jobs on the clusters keep running. A source checkout is not
updated (`git pull`), nor is bujang inside another app (read-only settings). `BUJANG_UPDATE_CHECK=0`
turns the check off: nothing is sent to PyPI.

### Migrating to a new version (`bujang migrate`)

A new version can rename what job scripts and training code use (environment variables, modules,
functions). `bujang migrate code` rewrites them for the installed version:

```bash
bujang migrate code ~/my_project slurm/          # the diff, and the lines to change by hand
bujang migrate code ~/my_project slurm/ --write  # apply
bujang migrate code . --since 0.1.22 --check     # only the changes after 0.1.22; exit 1 when any (CI)
bujang migrate code --list                       # the rules of each version: automatic or by hand
bujang migrate db [--write] [--check]            # state.db and fakeslurm.db of the local cache
```

It reads the text files of the paths (`.py`, `.sh`, `.sbatch`, `.md`, `.yaml`, ..., and the files with
a `#!` line), skipping `.git`, virtualenvs and `node_modules`. An automatic rule rewrites (`JR_JOB_ID`
to `BUJANG_JOB_ID`, `bujang.logs` to `bujang.instrumentation.logs`, a bare `setup_jsonl()` to
`setup_events(attach_logging=True, instruments=["gpu"])`, ...). A change it cannot make for you
(`setup_jsonl(...)` with arguments, `read_jsonl`) is listed with its file, line and what to write
instead. Run it without `--write` first, and on code under version control.

`bujang migrate db` does the same for the SQLite files of the local cache. bujang migrates them itself
when it opens them; the command says what an older file needs and applies it with `--write`. The index
of `state.db` (filled from `jobs/`) is left to the server, which rebuilds it when it starts.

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

## SSH setup (`bujang ssh`)

The same steps, with buttons, are on the Settings page: send someone `<server>/settings#ssh` (every
card of the Settings and Janitor pages has such a link, the icon next to its title copies it).


Plugins can ship the `~/.ssh/config` entries of their clusters. `bujang ssh` manages them:

```bash
bujang ssh show    --plugin mila                    # print the block
bujang ssh install --plugin mila --set MILA_USER=me --set ALLIANCE_USER=me2
bujang ssh remove  --plugin mila                    # undo
bujang ssh test    [CLUSTER ...] [--json]           # connect to each cluster, read only
```

* `install` writes the block between `# >>> bujang:<plugin> <version> ...` / `# <<< bujang:<plugin> <<<`
  anchors, at the end of the file, and replaces it on the next install (an update). The placeholder values
  are remembered in the block (`# bujang-vars:`), else read in your own entries (the `User` of these hosts,
  when they agree), prompted for on a terminal, an error otherwise.
* Every write backs the file up first (`<file>.bujang-<YYYYmmdd-HHMMSS>.bak`, `--no-backup` to skip),
  prints the diff (`--dry-run`: only the diff), keeps the file mode, line endings and everything
  outside the anchors, and checks each alias with `ssh -G`.
* **Your own entries win** and are never edited nor removed: the block stays after them (ssh uses the first
  value it finds for each option; an update moves the block back to the end), and leaves out the options
  they set for a host, so that yours is the only `IdentityFile` offered. A host of yours with another
  alias but the same `HostName` and `Port` counts too: its options are copied in the block, before the
  plugin's (not its forwards), and refreshed by the next install. `install` and the Settings page tell,
  per host, which options are yours. A bare `Host *` still applies, but is not part of the merge;
  `Match` sections and `Include`d files are not read. `--dedupe` removes other copies of the block.
* `test` checks, for every cluster and ssh executor host (data movers): an open ControlMaster
  connection (`ssh -O check`), a connection without prompts (BatchMode; auth / MFA, host key, DNS,
  timeout and refused are told apart), the Slurm commands and the remote workdir. Exit code 0 when
  every host passes. On clusters with MFA, log in once first: **Connect** on the jobs page (or `ssh <alias>` in a terminal).

## Setup guide

The **Setup Guide** entry of the UI's side panel (`/setup`) walks a new user through the first setup,
one step per page: the folders, the ssh config of the clusters, a first login (MFA prompts answered in
the page), a first job (the built-in `hello_world.sh`, submitted and followed until it ends), secrets,
and an agent connected to the MCP endpoint. The folder, SSH and secret steps are the Settings cards
below. The step list checks what bujang sees by itself (ssh entries installed, a connection open, a job
in the job folder, an agent session); the other steps get their check once passed with **Next**
(remembered by the browser). Each step has its link: `<server>/setup#connect`.

## Settings page

The UI's Settings page (`/settings`) shows and edits what `bujang init`, `bujang ssh` and
`bujang secret` manage, through the same code:

* **Folders**: the job folder (`local_cache`, applies at the next start), the default remote workdir
  (`workdir`, applies now), whether the example scripts and pipelines are listed (`show_examples`,
  applies now), each cluster's `remote_folder` and where it comes from, the user file
  and the config sources. Saving writes `~/.config/bujang/config.yaml` like `bujang init`. A badge says
  when a `BUJANG_*` variable or the host's code sets the field, so the file has no effect.
* **Display**: whether the Jobs page shows the active and the persisted jobs in one table
  (`jobs_merged`, applies now).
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

## Janitor page

`/janitor` shows what bujang does in the background and what it costs the clusters. Each card has a
link (the icon next to its title, `/janitor#clusters`):

* **Running now**: the tasks in progress (rsync, ssh, book keeping, a cleanup) and the **sync queue**: the
  rsyncs of a cluster run one at a time, first come first served, shared by the server and the CLI
  commands (`state.db` `sync_queue`). A page that needs a fresh copy (the logs of a job) waits 10 seconds
  at most behind a long rsync, then shows the local copy.
* **Load limit**: whatever the pages ask (auto refresh, several tabs, the Refresh button), a cluster gets at
  most one full rsync, one `squeue` and one `sinfo` per `min_refresh_interval` (30 s): requests at the same
  time share one answer, a Refresh right after a sync is answered from it. Opening a job's logs rsyncs that
  job at most once per interval, and not at all when its cluster just had a full rsync.
* **Periodic jobs**: what runs on its own, its next run, how the last one went and the data it moved. One
  row per task; `full sync` and `book_keeping` run per cluster, shown as a chip per cluster colored by its
  last run (hover it for that cluster's runs). `full sync` (every `sync_interval`, 30 s) pulls the job
  folder of a cluster that has unfinished jobs and updates the index the jobs page reads; a slow one asks
  for a `book_keeping`, which also runs hourly: it copies the finished jobs one last time and removes their
  folders on the cluster. See [Sync and book keeping](SYNC.md).
* **No jobs, no sync; no connection, no sync**: both only visit the clusters that have jobs, and only the
  ones bujang can reach without a prompt: an open shared connection (ControlMaster), else a
  `ssh -o BatchMode=yes` probe, which never prompts (it also reopens the shared connection of a host that
  needs no MFA). A cluster that fails the probe shows as skipped (`ssh connection check`) and is tried again
  after `connection_recheck` (10 min), at once after a Connect login or a Refresh. When jobs run on a
  cluster bujang cannot reach, the Connect button of the jobs page turns into **Reconnect** and opens the
  login of that cluster.
* **Cluster load**: the calls to each cluster over the last 24 hours, the time they took, the time spent
  waiting in the queue and the data moved (↓ to this machine, ↑ to the cluster). rsyncs run with `--stats`,
  so their bytes are exact; scp counts the files it uploads, ssh the command and its output. The early
  syncs a user asks for on the job page (**Early sync**: the results of a running job, straight from its
  compute node) count for the job's cluster and show as `pull ← <node>` in the runs.
* **Tasks**: per task, the runs, failures, mean / p95 / max and total time and the data moved over a day or a
  week (a sync or a book keeping pass adds up the bytes of its rsyncs), filtered by kind and cluster.
  Requests slower than `slow_request_seconds` are recorded too (kind `request`), shown when that kind is
  picked in the filter; and each submission (`submit`, `rerun`,
  `submit ssh step`) with the ssh / rsync calls it made added up in it: the `rsync submit` of the job folder
  (scripts, hooks and attached files), the `sbatch`. Opening a job's logs shows as `rsync job` (at most one per job
  every 30 s).
* **Runs**: every run, most recent first, with the filters of Tasks (or only the runs of the task clicked
  there) and a status filter. Kept `task_history_days` (30) days.
* **Cleanup**: archive an experiment or a group out of `jobs/`, remove the jobs that never ran (see
  [Job folder](JOB_FOLDER.md#archiving-and-cleanup-janitor-page)).

The routes are `GET /api/slurm/janitor` (the overview), `GET /api/slurm/janitor/history?kind=rsync&cluster=mila`,
`POST /api/slurm/janitor/archive`, `/remove-stale` and `/prune`.

## MCP server

`bujang serve` and `bujang dev` serve the MCP endpoint by default, on the same port as the API
and the UI. Agents submit and monitor jobs through the same code as the UI, and what they do
shows up on the Agent Activity page. Besides submitting, an agent can save scripts, pipelines and
profiles for later (`save_template`, `save_pipeline`, `save_profile`, with a `reason`; they refuse
to replace an existing one unless `overwrite=True`, and are off with `BUJANG_MCP_READONLY`), and
set up the Overview tab of an experiment's jobs (`get_overview_layout`, `save_overview_layout`, see
[Overview layout](JOB_FOLDER.md#overview-layout)). An agent working in a repository registered on the
Projects page finds it with `list_projects` and tags its jobs with `project=<name>`: they are linked into
the repository (see [Projects](JOB_FOLDER.md#projects-jobs-linked-into-a-code-repository)):

Waiting: `wait_for_jobs(ids, until="any")` returns when one of the jobs ends, but a tool call is
capped at a few minutes (`BUJANG_MCP_WAIT_MAX`, 240 s, under the client's timeout). For longer jobs
it gives a `bujang wait <ids> --url ...` command line: an agent runs it as a background shell
task, ends its turn, and is called back when the command exits (a job finished; `--all` for all
of them). `job_logs(grep=...)` searches the whole log (up to 64 MB).

Results: `job_data(id)` lists the data files a job wrote (JSONL by default) in its artifact folders (`output/`,
and the folders of the `artifact_dirs` setting) with their events and fields, and `job_data(id, event=..., fields=...)` returns
their rows (the same rows as the job page's charts, read by the plugins' data formats and row processors). A job
that writes its results as JSONL needs no log parsing.

```bash
claude mcp add --transport http bujang http://127.0.0.1:8765/mcp --header "X-Agent-Name: my-agent"
```

`--no-mcp` (or `BUJANG_SERVE_MCP=0`) turns it off. In your own FastAPI app, mount it the same
way the default server does, and run its session manager in the app lifespan:

```python
from bujang import mcp_server

manager = mcp_server.mount(app, host="127.0.0.1", url="http://127.0.0.1:8765")
# lifespan: async with manager.run(): yield
```

It can also run on its own port, as a thread of a Flask or ASGI host
(`mcp_server.serve_in_background(app)`, port `BUJANG_MCP_PORT`, 5002), or as a separate process
talking to a bujang server over HTTP (`python -m bujang.mcp_server --url http://127.0.0.1:8765`,
stdio, or `--http`). The environment variables (`BUJANG_MCP_*`, see `bujang/mcp_server.py`) give
the defaults, `configure()` overrides them. The MCP server object is created on first use, so
`name` can be set by the host.
