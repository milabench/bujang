# bujang

**Slurm job management that runs on your laptop.** bujang drives your clusters over SSH,
the way you already do by hand: your account, your `~/.ssh/config`. You don't deploy
anything, install anything on the cluster, run a database server or need admin rights.

```bash
uv tool install bujang
bujang init && bujang serve      # http://127.0.0.1:8765: UI + API + MCP endpoint
```

Or as a systemd user service that updates itself:

```bash
curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash
# or with wget
wget -qO- https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash
```

The only requirement: `ssh <cluster>` works without a prompt (keys, an agent, or a
ControlMaster for clusters with MFA).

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
* **One setup for all your clusters.** Clusters, profiles, scripts and secrets are
  configured once, on your machine. Moving a job to another cluster means picking another
  profile, not rebuilding an environment, copying scripts or re-exporting tokens there.
* **One workspace for all your experiments.** Scripts, configs and results live in a local
  folder instead of being spread across home and scratch directories on each cluster. The
  `experiments/` view groups the runs of an experiment, whichever cluster they ran on.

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

As a user service that updates itself, systemd on Linux or launchd on macOS (installs uv when missing, no sudo):

```bash
curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash
wget -qO- https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash   # same, with wget
```

With extras (plugins shipped with bujang, comma separated) and other options:

```bash
curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash -s -- --extras mila
wget -qO- https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash -s -- --extras mila --port 8765
```

Re-running the script upgrades bujang and keeps the config, the job folder and the secrets;
`bash -s -- --help` lists the options, `--uninstall` removes the service and the tool.

By hand:

```bash
uv tool install bujang                     # the standalone server: API + UI + MCP
uv tool install "bujang[mila]"             # + the Mila clusters plugin
uv tool install "bujang[mila]" --with my-bujang-plugin   # + a third-party plugin
uv add "bujang[mila]"                      # as a dependency of your project
```

A plugin must be installed in bujang's environment: with `uv tool install`, list every extra
and `--with` package each time (the command replaces the previous list), then restart the
service (`systemctl --user restart bujang`). `bujang service update` keeps them.

* Browse to `http://127.0.0.1:8765/settings#ssh`
* Add SSH entries
* Make sure ssh works
* Add Huggingface token/secrets

Connect an agent:

```bash
claude mcp add --transport http bujang http://127.0.0.1:8765/mcp --header "X-Agent-Name: my-agent"
```

## Documentation

Full documentation: https://bujang.readthedocs.io

* [Install](https://bujang.readthedocs.io/en/latest/GettingStarted/install.html) and
  [usage](https://bujang.readthedocs.io/en/latest/GettingStarted/usage.html): `bujang serve`, the job
  folder and secrets, SSH setup, [agents (MCP)](https://bujang.readthedocs.io/en/latest/GettingStarted/agents.html)
* [Configuration](https://bujang.readthedocs.io/en/latest/UserGuide/configuration.html): clusters, profiles, plugins
* [Job scripts](https://bujang.readthedocs.io/en/latest/UserGuide/scripts.html): script arguments and the `# {START}` / `# {END}` placeholders
* [Job folder](https://bujang.readthedocs.io/en/latest/UserGuide/job_folder.html),
  [reports](https://bujang.readthedocs.io/en/latest/UserGuide/reports.html) and
  [instrumentation](https://bujang.readthedocs.io/en/latest/UserGuide/instrumentation.html)
* [Examples](https://bujang.readthedocs.io/en/latest/UserGuide/examples.html): example scripts and pipelines
* [Contributing](https://bujang.readthedocs.io/en/latest/Contributing/design.html): design, embedding, extending the UI, development
* [UI package](https://github.com/milabench/bujang/blob/main/ui/README.md)
