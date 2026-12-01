"""Where the slurm scripts and the pipeline definitions are found.

In these folders, in this order, the first match wins:

    <save root>/<cluster>/                the scripts / pipelines saved from the UI
    <folder>/                             the `scripts` folders of the cluster (bujang.server.sources)
    <root>/<cluster>/, <root>/common/     former layout: the scripts roots of the config sources
    <folder>/                             the `global_scripts` folders, shared by every cluster

Each folder holds scripts (*.sh) and pipelines (pipeline/*.json). ``common`` is not a cluster name:
it is where the shared folders are listed.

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


def _under(path: str, root: str) -> bool:
    path, root = os.path.abspath(path), os.path.abspath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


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
        cluster_dirs: Callable[[], list[tuple[str, str]]] | None = None,
        show_examples: Callable[[], bool] | None = None,
        builtin_root: str | None = None,
    ):
        self._roots = roots
        # (cluster or "common", folder) given by the config, highest priority first
        self._explicit = cluster_dirs or (lambda: [])
        self.save_root = save_root
        self._cluster_names = cluster_names
        self._default_cluster = default_cluster
        # off: the lists leave out the examples (see is_example)
        self._show_examples = show_examples or (lambda: True)
        # the scripts under it are all examples (bujang's built-in ones)
        self.builtin_root = builtin_root

    def is_example(self, folder: str, filename: str) -> bool:
        """An example: built-in, or named *_example*. The saved ones (save root) never are"""
        if _under(folder, self.save_root):
            return False
        if self.builtin_root and _under(folder, self.builtin_root):
            return True
        return "_example" in os.path.splitext(filename)[0]

    def _listed(self, folder: str, filename: str) -> bool:
        return self._show_examples() or not self.is_example(folder, filename)

    def cluster_names(self) -> list[str]:
        return sorted(self._cluster_names())

    def roots(self) -> list[str]:
        roots = [self.save_root]
        for root in self._roots():
            if root not in roots:
                roots.append(root)
        return roots

    def _cluster_dirs(self, cluster=None):
        """(cluster, folder) of the folders that exist, in search order"""
        names = [cluster] if cluster else [*self.cluster_names(), COMMON]
        explicit = [(name, path) for name, path in self._explicit() if name in names]
        candidates = [(name, os.path.join(self.save_root, name)) for name in names]
        candidates += [(name, path) for name, path in explicit if name != COMMON]
        for root in self.roots()[1:]:
            candidates += [(name, os.path.join(root, name)) for name in names]
        candidates += [(name, path) for name, path in explicit if name == COMMON]

        dirs, seen = [], set()
        for name, path in candidates:
            if path not in seen and os.path.isdir(path):
                seen.add(path)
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
                # a hidden example still shadows the same name further down (find_template picks it)
                seen.add(f)
                if self._listed(folder, f):
                    names.append(f)
        return names

    def _find(self, name, sub="", ext="") -> tuple[str | None, str | None]:
        """(cluster, path) of the first match, (None, None) if not found"""
        cluster, file = self._split(name)
        for owner, folder in self._cluster_dirs(cluster):
            path = _inside(os.path.join(folder, sub) if sub else folder, file + ext)
            if path is not None and os.path.isfile(path):
                return owner, path
        return None, None

    def find_template(self, name) -> str | None:
        """Path of a script, None if not found"""
        return self._find(name)[1]

    def template_save_path(self, name) -> str:
        """Where a saved script goes: <save root>/<cluster or the cluster it was found in or the default>/"""
        cluster, file = self._split(name)
        if cluster is None:
            cluster = self._find(name)[0]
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
                    if self._listed(folder, f):
                        names.append(name)
        return names

    def find_pipeline(self, name) -> str | None:
        """Path of <name>.json, None if not found"""
        return self._find(name, "pipeline", ".json")[1]

    def pipeline_save_path(self, name) -> str:
        cluster, file = self._split(name)
        if cluster is None:
            cluster = self._find(name, "pipeline", ".json")[0]
        folder = os.path.join(self.save_root, cluster or self._default_cluster(), "pipeline")
        path = _inside(folder, file + ".json")
        if path is None:
            raise ValueError(f"Invalid pipeline name: {name}")
        os.makedirs(folder, exist_ok=True)
        return path
