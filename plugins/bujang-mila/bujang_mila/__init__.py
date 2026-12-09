"""bujang plugin with the Mila cluster configuration (clusters, node types and their slurm profiles)."""

from pathlib import Path

CONFIG_DIR = Path(__file__).parent / "config"
# ~/.ssh/config entries for the ssh aliases of the clusters, installed by `bujang ssh install`
SSH_CONFIG = CONFIG_DIR / "ssh_config"


def plugin():
    """Entry point of the `bujang.plugins` group"""
    return {"name": "mila", "config_dir": str(CONFIG_DIR), "ssh_config": str(SSH_CONFIG)}
