# Configuration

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
run offline, ...) come with bujang and the Mila plugin: see [docs/EXAMPLES.md](EXAMPLES.md).

Job scripts can say where bujang puts its bookkeeping with `# {START}` / `# {END}` lines, see
[Script placeholders](SCRIPTS.md#script-placeholders), and take arguments, see [Script arguments](SCRIPTS.md#script-arguments).

Secrets in scripts (`{{ secrets.NAME }}`) come from the environment, Bitwarden (`bw`),
`secrets.toml` / `.secrets` in the local cache, or `BUJANG_SECRET_CMD`. Bitwarden takes
`BujangConfig(bitwarden_collection=..., bitwarden_session=...)` (or `BUJANG_BW_COLLECTION` /
`BW_SESSION`); `create_default_store(root, collection=..., session=...)` builds the same chain.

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

To keep them running, `bujang service` installs them as systemd user services (enabled and started;
`--print` shows the unit, `--uninstall` removes it). The unit gets the PATH and the non-secret
`BUJANG_*` variables of the shell it was installed from; `loginctl enable-linger $USER` keeps it
running after logout.

```bash
bujang service serve --fake-slurm              # bujang.service: `bujang serve` with the given options
bujang service slurm --add-to-path             # bujang-fakeslurm.service on :8001, its shims, and PATH in ~/.bashrc
journalctl --user -u bujang-fakeslurm -f
```
