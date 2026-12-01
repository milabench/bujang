"""bujang: Slurm job management over SSH (jobs, pipelines, scheduled jobs, secrets, agent activity)."""

from .config import BujangConfig
from .errors import BujangError
from .server.service import Bujang, JSONFile
from .server.sources import BujangPlugin

__all__ = ["Bujang", "BujangConfig", "BujangError", "BujangPlugin", "JSONFile"]
__version__ = "0.1.12"
