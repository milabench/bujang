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

Projects (bujang.server.projects) have their own folders, ``<project folder>/scripts/<cluster>/`` and
``common/``: their scripts and pipelines are named ``<project>:<name>`` (``myrepo:train.sh``,
``myrepo:mila/train.sh``) and saved there. ``scope`` (the project of a pipeline or a job) looks a bare
name up in that project first, then in the global folders.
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
        project_names: Callable[[], list[str]] | None = None,
        project_root: Callable[[str], str | None] | None = None,
        project_dirs: Callable[[str], list[tuple[str, str]]] | None = None,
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
        # projects: their names, <project folder>/scripts, the `scripts` of their clusters.yaml
        self._project_names = project_names or (lambda: [])
        self._project_root = project_root or (lambda name: None)
        self._project_dirs = project_dirs or (lambda name: [])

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

    def _scope(self, name) -> tuple[str | None, str]:
        """'<project>:<rest>' -> (project, rest), the project must be registered; '<rest>' -> (None, rest)"""
        if ":" not in name:
            return None, name
        project, _, rest = name.partition(":")
        if project not in self._project_names():
            raise ValueError(f"Unknown project {project!r} in {name!r}")
        return project, rest

    def _project_cluster_dirs(self, project, cluster=None):
        root = self._project_root(project)
        if root is None:
            return []
        names = [cluster] if cluster else [*self.cluster_names(), COMMON]
        candidates = [(name, os.path.join(root, name)) for name in names if name != COMMON]
        candidates += [(name, path) for name, path in self._project_dirs(project) if name in names]
        if COMMON in names:
            candidates.append((COMMON, os.path.join(root, COMMON)))
        dirs, seen = [], set()
        for name, path in candidates:
            if path not in seen and os.path.isdir(path):
                seen.add(path)
                dirs.append((name, path))
        return dirs

    def _cluster_dirs(self, cluster=None, project=None):
        """(cluster, folder) of the folders that exist, in search order"""
        if project:
            return self._project_cluster_dirs(project, cluster)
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
        """Bare names of every script, the first folder wins on duplicates; then the scripts of the
        projects, <project>:<name>"""
        names = self._list_templates([path for _, path in self._cluster_dirs()])
        for project in sorted(self._project_names()):
            dirs = [path for _, path in self._cluster_dirs(project=project)]
            names += [f"{project}:{n}" for n in self._list_templates(dirs)]
        return names

    def _list_templates(self, dirs) -> list[str]:
        names = []
        seen = set()
        for folder in dirs:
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
        try:
            project, rest = self._scope(name)
        except ValueError:
            # not a registered project: nothing to find
            return None, None
        cluster, file = self._split(rest)
        for owner, folder in self._cluster_dirs(cluster, project):
            path = _inside(os.path.join(folder, sub) if sub else folder, file + ext)
            if path is not None and os.path.isfile(path):
                return owner, path
        return None, None

    def _scoped(self, name, scope, sub="", ext=""):
        """_find in the project `scope` first for a bare name, then as given"""
        if scope and ":" not in name:
            try:
                found = self._find(f"{scope}:{name}", sub, ext)
            except ValueError:
                # "<cluster>/<name>" of a cluster the project has no folder for
                found = (None, None)
            if found[1] is not None:
                return found
        return self._find(name, sub, ext)

    def find_template(self, name, scope=None) -> str | None:
        """Path of a script, None if not found; `scope`: a project searched first"""
        return self._scoped(name, scope)[1]

    def _save_folder(self, name, sub, ext) -> tuple[str, str]:
        """(folder, file name) a script / pipeline is saved to: <save root or project scripts>/<cluster>/"""
        project, rest = self._scope(name)
        cluster, file = self._split(rest)
        if cluster is None:
            cluster = self._find(name, sub, ext)[0]
        root = self._project_root(project) if project else self.save_root
        return os.path.join(root, cluster or self._default_cluster(), sub), file

    def template_save_path(self, name) -> str:
        """Where a saved script goes: <save root>/<cluster or the cluster it was found in or the default>/
        (a project's: <project folder>/scripts/<cluster>/)"""
        folder, file = self._save_folder(name, "", "")
        path = _inside(folder, file)
        if path is None:
            raise ValueError(f"Invalid script name: {name}")
        os.makedirs(folder, exist_ok=True)
        return path

    def read_template(self, name, scope=None) -> str:
        path = self.find_template(name, scope)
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
        """Names of every pipeline, then the ones of the projects (<project>:<name>)"""
        names = self._list_pipelines(self.pipeline_dirs())
        for project in sorted(self._project_names()):
            dirs = [os.path.join(path, "pipeline") for _, path in self._cluster_dirs(project=project)]
            names += [f"{project}:{n}" for n in self._list_pipelines(dirs)]
        return names

    def _list_pipelines(self, dirs) -> list[str]:
        names = []
        seen = set()
        for folder in dirs:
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

    def find_pipeline(self, name, scope=None) -> str | None:
        """Path of <name>.json, None if not found"""
        return self._scoped(name, scope, "pipeline", ".json")[1]

    def pipeline_save_path(self, name) -> str:
        folder, file = self._save_folder(name, "pipeline", ".json")
        path = _inside(folder, file + ".json")
        if path is None:
            raise ValueError(f"Invalid pipeline name: {name}")
        os.makedirs(folder, exist_ok=True)
        return path
