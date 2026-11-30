# bujang

**Slurm job management that runs on your laptop.** bujang drives your clusters over SSH,
the way you already do by hand: your account, your `~/.ssh/config`. You don't deploy
anything, install anything on the cluster, run a database server or need admin rights.

```bash
uv tool install bujang
bujang init && bujang serve      # http://127.0.0.1:8000: UI + API + MCP endpoint
```

The only requirement: `ssh <cluster>` works without a prompt (keys, an agent, or a
ControlMaster for clusters with MFA).

![bujang architecture: the laptop runs bujang (MCP server, local job folder, dashboard) and drives the cluster's login and compute nodes over ssh](https://raw.githubusercontent.com/milabench/bujang/main/docs/bujang.png)

## Why use it

* **No more ad hoc ssh + bash scripts.** Submit, monitor, cancel and rerun jobs from one UI,
  on every cluster you can reach.
* **Your results stay with you.** Each job gets one folder on the cluster (script, logs,
  accounting, outputs), and bujang copies it to your machine with rsync. Results survive
  scratch purges, and you have every run of every cluster in one place.
* **The job script knows the cluster's limits.** Install and prepare on the login node
  (internet), then run on compute nodes (no internet). bujang can also give compute nodes a
  SOCKS proxy through the login node.
* **Agents get a real tool.** The built-in MCP server lets coding agents submit and monitor
  jobs with the same code as the UI. The agent knows the cluster's limits before it starts,
  so it makes fewer mistakes and uses fewer turns and tokens. You follow what it does on
  the Agent Activity page.

## Features

* **Jobs**: templates with arguments shown as a form, profiles (cluster + `sbatch`
  arguments), logs, and an epilogue that does the bookkeeping on the login node.
* **Pipelines**: Slurm and ssh steps with dependencies (e.g. download on the login
  node, then train offline on the compute node).
* **Scheduled jobs**: run a job on a cron schedule.
* **Secrets**: `{{ secrets.NAME }}` in scripts, from the environment, a local file,
  Bitwarden or your own command. They are filled in when the job is submitted.
* **Reports**: HTML reports, plots and JSONL metrics from a job's `output/` folder,
  shown in the UI.
* **Organized results**: `clusters/`, `experiments/` and your own views of the job folder,
  made of symlinks.
* **SSH setup**: `bujang ssh install` adds a plugin's `~/.ssh/config` entries, and
  `bujang ssh test` checks every cluster.
* **Plugins**: ready-made cluster configs and scripts (e.g. `bujang[mila]`).
* **Embeddable**: the same HTTP API as a FastAPI router or a Flask adapter, and the React
  views as the npm package `@milabench/bujang`.

## Install

```bash
uv tool install bujang          # the standalone server: API + UI + MCP
uv add "bujang[mila]"           # + the Mila clusters plugin
pip install "bujang[flask]"     # + the Flask adapter
```

Connect an agent:

```bash
claude mcp add --transport http bujang http://127.0.0.1:8000/mcp --header "X-Agent-Name: my-agent"
```

## Documentation

Full documentation: https://bujang.readthedocs.io

* [Usage](docs/USAGE.md): install, `bujang serve`, the job folder and secrets, SSH setup,
  the settings page, the MCP server
* [Configuration](docs/CONFIGURATION.md): clusters, profiles, plugins, the local cluster and fake Slurm
* [Job scripts](docs/SCRIPTS.md): script arguments and the `# {START}` / `# {END}` placeholders
* [Job folder](docs/JOB_FOLDER.md): local layout, organizers, reports and artifacts
* [Examples](docs/EXAMPLES.md): example scripts and pipelines
* [Embedding](docs/EMBEDDING.md): FastAPI, Flask, database, logging
* [Design](docs/DESIGN.md): how bujang is built
* [Development](docs/DEVELOPMENT.md): working on bujang, releases
* [UI package](https://github.com/milabench/bujang/blob/main/ui/README.md)
