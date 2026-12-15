# bujang

**Slurm job management that runs on your laptop.** bujang drives your clusters over SSH
with your own account and `~/.ssh/config`. Nothing to deploy on the cluster, no database
server, no admin rights.

The only requirement: `ssh <cluster>` works without a prompt (keys, an agent, or a
ControlMaster for clusters with MFA).

## Install

As a user service that updates itself (systemd on Linux, launchd on macOS; installs uv
when missing, no sudo):

```bash
curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash
```

With plugins and options:

```bash
curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash -s -- --extras mila --port 8765
```

Re-running the script upgrades bujang and keeps your config, jobs and secrets.
`--help` lists the options, `--uninstall` removes everything.

Or by hand:

```bash
uv tool install "bujang[mila]"
bujang init && bujang serve      # http://127.0.0.1:8765: UI + API + MCP endpoint
```

Then open `http://127.0.0.1:8765/settings#ssh`, add your clusters, check that SSH works
and add your secrets (e.g. a Hugging Face token).

## Connect an agent

The MCP endpoint is `http://127.0.0.1:8765/mcp` (streamable HTTP). The optional
`X-Agent-Name` header names the agent on the Agent Activity page; without it, bujang uses
the client's own name.

**Claude Code**

```bash
claude mcp add --transport http bujang http://127.0.0.1:8765/mcp --header "X-Agent-Name: claude"
```

**GitHub Copilot (VS Code)**: `.vscode/mcp.json` in a workspace, or `MCP: Open User Configuration`

```json
{
  "servers": {
    "bujang": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "X-Agent-Name": "copilot" }
    }
  }
}
```

**Codex CLI**: `~/.codex/config.toml`

```toml
[mcp_servers.bujang]
url = "http://127.0.0.1:8765/mcp"
http_headers = { "X-Agent-Name" = "codex" }
```

**Gemini CLI**: `~/.gemini/settings.json`

```json
{
  "mcpServers": {
    "bujang": {
      "httpUrl": "http://127.0.0.1:8765/mcp",
      "headers": { "X-Agent-Name": "gemini" }
    }
  }
}
```

**Cursor, Windsurf and most other clients**: `mcpServers` in the client's `mcp.json`
(`~/.cursor/mcp.json` for Cursor)

```json
{
  "mcpServers": {
    "bujang": {
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "X-Agent-Name": "cursor" }
    }
  }
}
```

Windsurf names the URL field `serverUrl` instead of `url`.

## Why use it

* **One UI for every cluster**: submit, monitor, cancel and rerun jobs instead of ad hoc
  ssh and bash scripts.
* **Your results stay with you**: each job's folder (script, logs, outputs) is copied to
  your machine with rsync, so it survives scratch purges.
* **Cluster-aware jobs**: prepare on the login node (internet), run on compute nodes
  (offline), with an optional SOCKS proxy through the login node.
* **Agents get a real tool**: the built-in MCP server uses the same code as the UI, and
  you follow what agents do on the Agent Activity page.
* **Configure once**: clusters, profiles, scripts and secrets live on your machine;
  moving a job to another cluster means picking another profile.

## Features

* **Jobs**: templates with form arguments, profiles (cluster + `sbatch` arguments), logs.
* **Pipelines**: Slurm and ssh steps with dependencies.
* **Scheduled jobs**: run a job on a cron schedule.
* **Secrets**: `{{ secrets.NAME }}` in scripts, from the environment, a file, Bitwarden
  or your own command.
* **Reports**: HTML reports, plots and JSONL metrics shown in the UI.
* **Plugins**: ready-made cluster configs and scripts (e.g. `bujang[mila]`).
* **Embeddable**: FastAPI router, Flask adapter, and React views (`@milabench/bujang`).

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
