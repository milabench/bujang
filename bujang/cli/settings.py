"""The config the CLI commands act on: what `bujang serve` would use (no COMMANDS: not a command).

Environment (BUJANG_*), then the settings of the YAML sources (plugins, ~/.config/bujang/*.yaml,
--config files) for the fields still at their default.
"""

from __future__ import annotations

import os

from ..config import BujangConfig

# file written by `bujang init` in the user config dir
USER_FILE = "config.yaml"


def resolve_config(config_paths=()) -> BujangConfig:
    from ..server.sources import collect_sources

    config = BujangConfig.from_env(extra_config_paths=list(config_paths))
    sources, _ = collect_sources(config.plugins, config.config_paths, config.user_config_dir)
    for source in sources:
        config.apply_settings(source.settings)
    return config


def user_file(config: BujangConfig | None = None) -> str | None:
    """~/.config/bujang/config.yaml (None when the user config dir is turned off)"""
    folder = (config or BujangConfig.from_env()).user_config_dir
    if not folder:
        return None
    return os.path.join(os.path.expanduser(folder), USER_FILE)
