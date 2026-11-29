"""The config the CLI commands act on: what `bujang serve` would use (no COMMANDS: not a command).

Environment (BUJANG_*), then the settings of the YAML sources (plugins, ~/.config/bujang/*.yaml,
--config files) for the fields still at their default. The functions live in the service layer
(bujang.server.settings), shared with the /settings routes.
"""

from __future__ import annotations

from ..server.settings import USER_FILE, resolve_config, user_file

__all__ = ["USER_FILE", "resolve_config", "user_file"]
