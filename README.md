# bujang

Slurm job management that runs **on your own machine**. bujang drives your clusters the
way you already do by hand: over SSH, with your own account and `~/.ssh/config`. Nothing
to deploy, nothing installed on the cluster, no database server, no admin rights. Every
job gets the same folder on the cluster (`~/scratch/bujang/<job id>/` by default:
script, logs, accounting, outputs), and bujang rsyncs those folders back into a local
cache (`~/.local/share/bujang`), so results stay with you after the scratch is purged.

It provides job submission and monitoring, pipelines (Slurm and ssh steps with
dependencies), cron-scheduled jobs, secrets in scripts, an agent activity log (MCP
server), a React UI (`ui/`, npm `@bujang/ui`), and the same HTTP API (`/api/slurm/*`) as a
FastAPI router or a Flask adapter. The only requirement: `ssh <cluster>` works without a
prompt (keys, an agent, or a ControlMaster for MFA clusters).

## Install

```bash
# standalone server, from a release (wheel with the built UI, no Node needed)
uv tool install "bujang[server] @ https://github.com/milabench/bujang/releases/download/v0.1.0/bujang-0.1.0-py3-none-any.whl"

uv add "bujang[server] @ git+https://github.com/milabench/bujang"     # from git (builds the UI: needs npm)
uv add "bujang[fastapi,mila] @ git+https://github.com/milabench/bujang"   # + the Mila clusters plugin
```

The wheel and the sdist ship the built UI (`bujang/cli/serve/static`). Building from a git
checkout runs `npm ci && npm run build:app` in `ui/` when it is missing (setup.py), and fails with
a clear message without npm. Editable installs (`uv sync`) skip that step. The React views are the
npm package `@bujang/ui`, see [ui/README.md](ui/README.md):

```jsonc
"@bujang/ui": "https://github.com/milabench/bujang/releases/download/v0.1.0/bujang-ui-0.1.0.tgz"
```

or, next to a checkout, in the host's `pyproject.toml`:

```toml
[tool.uv.sources]
bujang = { path = "../bujang", editable = true }
```

Extras: `fastapi`, `flask`, `server` (FastAPI + uvicorn), `mcp`, `mila` (`contrib/bujang-mila`), `dev`.

## Run the default server

```bash
bujang serve                         # http://127.0.0.1:8000 (API + UI)
bujang serve --config ~/clusters.yaml --port 8080
bujang cleanup --dry-run             # old job folders of the local cache without data
python -m bujang.mcp_server --url http://127.0.0.1:8000   # MCP server (extra: mcp)
bujang ssh install --plugin mila --set MILA_USER=me --set ALLIANCE_USER=me2   # ~/.ssh/config entries
bujang ssh test                      # can bujang reach every cluster?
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

Secrets in scripts (`{{ secrets.NAME }}`) come from the environment, Bitwarden (`bw`),
`secrets.toml` / `.secrets` in the local cache, or `BUJANG_SECRET_CMD`. Bitwarden takes
`BujangConfig(bitwarden_collection=..., bitwarden_session=...)` (or `BUJANG_BW_COLLECTION` /
`BW_SESSION`); `create_default_store(root, collection=..., session=...)` builds the same chain.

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

## MCP server inside a host

```python
from bujang import mcp_server

mcp_server.configure(name="myapp-slurm", port=5003, url="http://127.0.0.1:8000")  # before first use
mcp_server.serve_in_background(app)
```

The environment variables (`BUJANG_MCP_*`, see `bujang/mcp_server.py`) give the defaults,
`configure()` overrides them. The MCP server object is created on first use, so `name` can be set
by the host.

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

## Release

Bump the version in `pyproject.toml`, `bujang/__init__.py`, `contrib/bujang-mila/pyproject.toml`
and `ui/package.json` (+ `npm install` for the lock file), check with
`python .github/scripts/check_version.py`, then push a tag `v<version>`.
`.github/workflows/release.yml` builds `bujang-ui-<version>.tgz` (`npm pack`), the standalone UI,
the sdist and wheel of `bujang` and `bujang-mila`, and attaches them to a GitHub release of the tag.
It fails if a version differs from the tag.

`bujang dev` needs a source checkout (it runs `npm run dev` in `ui/`, `npm install` first
if needed). Ctrl-C stops both; if one of them exits, the other is stopped too.
