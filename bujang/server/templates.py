"""Where the slurm scripts and the pipeline definitions are found.

Only in the cluster folders of the script roots (the ``scripts/`` of the config sources, highest
priority first), the first match wins:

    <root>/<cluster>/*.sh                 one folder per registered cluster
    <root>/<cluster>/pipeline/*.json
    <root>/common/*.sh                    shared by every cluster, searched after the cluster
    <root>/common/pipeline/*.json         folders of the same root (``common`` is not a cluster name)

Names are the bare file names (``run.sh``), so the pipelines keep referring to their scripts
the same way wherever they are. ``<cluster>/<name>`` picks the script of one cluster folder.
Saved scripts / pipelines go to the save root (searched first): ``<save root>/<cluster>/``,
``<save root>/<default cluster>/`` without a cluster.
Other folders of the roots and their top level scripts are not picked up.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from .paths import inside as _inside

_SCRIPT_EXT = (".sh", ".sbatch", ".bash")

# folder of the scripts / pipelines that work on any cluster (the built-in examples)
COMMON = "common"


class Templates:
    """Scripts and pipelines of <root>/<cluster>/

    roots()           script roots, highest priority first
    save_root         where saved scripts / pipelines go (searched before the others)
    cluster_names()   names of the registered clusters
    default_cluster() where a script / pipeline saved without "<cluster>/" goes
    """

    def __init__(
        self,
        roots: Callable[[], list[str]],
        save_root: str,
        cluster_names: Callable[[], list[str]],
        default_cluster: Callable[[], str],
    ):
        self._roots = roots
        self.save_root = save_root
        self._cluster_names = cluster_names
        self._default_cluster = default_cluster

    def cluster_names(self) -> list[str]:
        return sorted(self._cluster_names())

    def roots(self) -> list[str]:
        roots = [self.save_root]
        for root in self._roots():
            if root not in roots:
                roots.append(root)
        return roots

    def _cluster_dirs(self, cluster=None):
        """<root>/<cluster> folders that exist"""
        names = [cluster] if cluster else [*self.cluster_names(), COMMON]
        dirs = []
        for root in self.roots():
            for name in names:
                path = os.path.join(root, name)
                if os.path.isdir(path):
                    dirs.append((name, path))
        return dirs

    def _split(self, name):
        """'<cluster>/<file>' -> (cluster, file); '<file>' -> (None, file)"""
        if "/" in name:
            cluster, _, rest = name.partition("/")
            if (cluster in self.cluster_names() or cluster == COMMON) and "/" not in rest:
                return cluster, rest
            raise ValueError(f"Invalid script name: {name}")
        return None, name

    #
    # Scripts
    #
    def template_dirs(self) -> list[str]:
        """Folders searched for scripts, in order"""
        return [path for _, path in self._cluster_dirs()]

    def list_templates(self) -> list[str]:
        """Bare names of every script, the first folder wins on duplicates"""
        names = []
        seen = set()
        for folder in self.template_dirs():
            try:
                files = sorted(os.listdir(folder))
            except OSError:
                continue
            for f in files:
                if f in seen or f.startswith(".") or not os.path.isfile(os.path.join(folder, f)):
                    continue
                # cluster folders also hold notes, pipelines, ...: scripts only, and not the helpers
                # the other scripts source (_common.sh, ...)
                if not f.endswith(_SCRIPT_EXT) or f.startswith("_"):
                    continue
                seen.add(f)
                names.append(f)
        return names

    def find_template(self, name) -> str | None:
        """Path of a script, None if not found"""
        cluster, file = self._split(name)
        folders = [path for _, path in self._cluster_dirs(cluster)]
        for folder in folders:
            path = _inside(folder, file)
            if path is not None and os.path.isfile(path):
                return path
        return None

    def template_save_path(self, name) -> str:
        """Where a saved script goes: <save root>/<cluster or the cluster it was found in or the default>/"""
        cluster, file = self._split(name)
        if cluster is None and (found := self.find_template(name)) is not None:
            cluster = os.path.basename(os.path.dirname(found))
        folder = os.path.join(self.save_root, cluster or self._default_cluster())
        path = _inside(folder, file)
        if path is None:
            raise ValueError(f"Invalid script name: {name}")
        os.makedirs(folder, exist_ok=True)
        return path

    def read_template(self, name) -> str:
        path = self.find_template(name)
        if path is None:
            raise FileNotFoundError(f"Template {name} not found")
        with open(path) as fp:
            return fp.read()

    #
    # Pipelines
    #
    def pipeline_dirs(self) -> list[str]:
        return [os.path.join(path, "pipeline") for _, path in self._cluster_dirs()]

    def list_pipelines(self) -> list[str]:
        names = []
        seen = set()
        for folder in self.pipeline_dirs():
            try:
                files = sorted(os.listdir(folder))
            except OSError:
                continue
            for f in files:
                if not f.endswith(".json") or f.startswith("."):
                    continue
                name = f[:-5]
                if name not in seen:
                    seen.add(name)
                    names.append(name)
        return names

    def find_pipeline(self, name) -> str | None:
        """Path of <name>.json, None if not found"""
        cluster, file = self._split(name)
        folders = [os.path.join(path, "pipeline") for _, path in self._cluster_dirs(cluster)]
        for folder in folders:
            path = _inside(folder, file + ".json")
            if path is not None and os.path.isfile(path):
                return path
        return None

    def pipeline_save_path(self, name) -> str:
        cluster, file = self._split(name)
        if cluster is None and (found := self.find_pipeline(name)) is not None:
            cluster = os.path.basename(os.path.dirname(os.path.dirname(found)))
        folder = os.path.join(self.save_root, cluster or self._default_cluster(), "pipeline")
        path = _inside(folder, file + ".json")
        if path is None:
            raise ValueError(f"Invalid pipeline name: {name}")
        os.makedirs(folder, exist_ok=True)
        return path
