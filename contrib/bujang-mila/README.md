# bujang-mila

[bujang](../../README.md) plugin with the Mila cluster configuration: the clusters
(`bujang_mila/config/clusters.yaml`), their slurm profiles by node type
(`bujang_mila/config/profiles/<cluster>.yaml`) and an example script (`bujang_mila/config/scripts/`).

```bash
uv add "bujang[mila]"          # or: pip install "bujang[mila]", or bujang-mila on its own
```

Installed, the clusters show up in `bujang serve` with no other setup
(`GET /api/slurm/config/sources` shows them coming from `mila`). Override a field in a
user file, e.g. `~/.config/bujang/mila.yaml`:

```yaml
clusters:
  mila:
    remote_folder: ~/scratch/bujang
```

## SSH config

bujang reaches each cluster with `ssh <alias>`. `bujang_mila/config/ssh_config` holds the
matching `~/.ssh/config` entries for every cluster above, the data movers (Trillium's
`tri-dm1`, and `rorqual-dm`, `tamia-dm`, `lynx-dm`: the login node under a separate alias, for the
clusters without a data mover node) and the compute nodes of each cluster (ProxyJump through its
login node). Install them with your usernames (`MILA_USER` is also used for Lynx,
`ALLIANCE_USER` is your CCDB username):

```bash
bujang ssh install --plugin mila --set MILA_USER=... --set ALLIANCE_USER=...
bujang ssh test --plugin mila      # connect to every cluster, read only
```

The block goes between `# >>> bujang:mila ...` anchors (a backup of the file is made first);
running `install` again after an upgrade updates it in place, `bujang ssh remove --plugin mila`
removes it. On clusters with MFA, run `ssh <alias>` once in a terminal. bujang then reuses that
connection (ControlMaster) until `ControlPersist` expires.

## Examples

`bujang_mila/config/scripts/common/mnist_example.sh` is the one example script, for every cluster: it trains
MNIST (`mnist/train.py` of [bujang_example](https://github.com/milabench/bujang_example)) on the resources of
the profile it is submitted with, and writes its training data with `bujang.instrumentation` (`output/data.jsonl`,
plotted by the Overview tab of the job page). Every cluster has a `<cluster>_mnist_example`
pipeline (`scripts/<cluster>/pipeline/`) that runs it first with `PREPARE=1` (code, MNIST, virtualenv), never on
a login node: a CPU job (through the SOCKS proxy on rorqual, tamia, lynx) or the data mover (trillium,
trillium-gpu), then the training: see
[Examples](https://bujang.readthedocs.io/en/latest/UserGuide/examples.html).

## Overview layout

`bujang_mila/config/layouts/mnist_example.yaml` is an example of customization: the
[Overview layout](https://bujang.readthedocs.io/en/latest/UserGuide/reports.html#layout-files) of the jobs of the `mnist_*` scripts, the built-in one with
the images the job saves in `output/samples/` (validation images the model gets right and wrong). The other jobs
keep theirs. A layout saved from the page, or the same file in `~/.config/bujang/layouts/`, wins over it.
