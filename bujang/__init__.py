"""bujang: Slurm job management over SSH (jobs, pipelines, scheduled jobs, secrets, agent activity).

The names below are imported on first use: `bujang.instrumentation` (standard library only) imports without the
server and its dependencies, e.g. in a job that installed bujang with ``pip install --no-deps bujang``.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .config import BujangConfig
    from .errors import BujangError
    from .plugin import Plugin
    from .server.service import Bujang, JSONFile
    from .server.sources import BujangPlugin

_LAZY = {
    "BujangConfig": ".config",
    "BujangError": ".errors",
    "Bujang": ".server.service",
    "JSONFile": ".server.service",
    "BujangPlugin": ".server.sources",
    "Plugin": ".plugin",
}


def __getattr__(name):
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module 'bujang' has no attribute {name!r}")
    value = getattr(importlib.import_module(module, __name__), name)
    globals()[name] = value
    return value


__all__ = ["Bujang", "BujangConfig", "BujangError", "BujangPlugin", "JSONFile", "Plugin"]
__version__ = "0.1.30"
