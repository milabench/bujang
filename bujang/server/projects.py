"""Projects: local code repositories whose jobs bujang links into the repository itself.

A project is registered with a name, the path of its repository and a folder inside it
(``project_folder``, ``bujang`` by default): everything bujang keeps for the project is there. The
jobs submitted with ``project=<name>`` (or with ``export BUJANG_PROJECT=<name>`` in their script)
are linked by the ``projects`` organizer under ``<local_cache>/projects/<name>/``; bujang mirrors that
folder into ``jobs/``. The rest is the configuration of the project, read on every use::

    <repo>/bujang/README.md                    what the folder is (for people and coding agents)
    <repo>/bujang/jobs/<job id>  -> <local_cache>/jobs/<job id>
    <repo>/bujang/jobs/<run id>  -> <local_cache>/jobs/<run id>      (its steps inside)
    <repo>/bujang/experiments/<experiment>/<job id> -> ../../jobs/<job id>
    <repo>/bujang/groups/<group>/<job id>           -> ../../jobs/<job id>
    <repo>/bujang/profiles.yaml                <name>: [args] | {cluster, args}
    <repo>/bujang/clusters.yaml                <cluster>: {profiles: {...}, scripts: dir | [dirs]}
    <repo>/bujang/scripts/<cluster>/*.sh       the scripts of one cluster, pipeline/*.json its pipelines
    <repo>/bujang/scripts/common/              the ones of every cluster

The project comes first: the folders of the other organizers (``project_organizers``: experiments,
groups) of a project's jobs are made in the project folder, as links relative to its ``jobs/``, not in
the local cache. Archiving the jobs into ``jobs/`` (the link replaced by the folder) leaves them valid.

The scripts, pipelines and profiles of a project are named ``<project>:<name>`` (``myrepo:train.sh``,
``myrepo:mila/train.sh``, ``myrepo:sweep``, ``myrepo:a100``); in a project (its pipelines, a job
submitted for it) a bare name is looked up in the project first, then in the global ones. The
clusters themselves (ssh, folders) stay in the bujang config: a project adds profiles and scripts
to them. What git keeps of the folder is up to the repository (``jobs/`` links are machine specific).

The registry is ``<local_cache>/projects.yaml`` (not state.db: it is not derived from the job
folders, deleting state.db keeps it). The links in the repository are absolute (the repository and
the local cache are unrelated folders); bujang only adds and removes the ones that point into the
local cache, anything else in the folder stays.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time

import yaml

from ..organizer.base import _SEGMENT
from .organize import _walk, is_archived
from .paths import inside

# a folder of the repository: may be hidden (".jobs"), never "." or ".."
_FOLDER_SEGMENT = re.compile(r"^(?!\.\.?$)[A-Za-z0-9._][A-Za-z0-9._@+=,-]*$")

log = logging.getLogger("bujang")

PROJECTS_FILE = "projects.yaml"
DEFAULT_FOLDER = "bujang"
README = "README.md"
# inside the project folder: the job links, the scripts and pipelines
JOBS_DIR = "jobs"
SCRIPTS_DIR = "scripts"
PROFILES_FILES = ("profiles.yaml", "profiles.yml")
CLUSTERS_FILES = ("clusters.yaml", "clusters.yml")
# separates the project from the name: myrepo:train.sh
SCOPE = ":"

_lock = threading.RLock()


def readme_text(name: str) -> str:
    return f"""# bujang folder of project `{name}`

Kept by [bujang](https://github.com/milabench/bujang), registered as the project `{name}`.

* `jobs/`: every job submitted for the project, as a link to its job folder (logs, `output/`,
  `meta/`); a pipeline run links to its steps. bujang adds and removes these links, they point into
  this machine's bujang folder (you probably want `jobs/` in your `.gitignore`). An archived job
  (Projects page, Archive) is the job folder itself, moved here: deleting it deletes the job.
* `experiments/<experiment>/`, `groups/<group>/`: the project's jobs by experiment and group, links to
  `jobs/` (they keep working when a job is archived).
* `scripts/<cluster>/*.sh`, `scripts/common/*.sh`: job scripts of the project; `pipeline/*.json`
  next to them: its pipelines.
* `profiles.yaml` (`<name>: [sbatch args]` or `{{cluster, args}}`) and `clusters.yaml`
  (`<cluster>: {{profiles: {{...}}}}`): resource profiles of the project.

They are named `{name}:<name>` in bujang (`{name}:train.sh`, `{name}:mila/train.sh`, `{name}:sweep`);
in a pipeline of the project, or a job submitted for it, a bare name is looked up here first.

Coding agents working in this repository: tag the jobs you submit through the bujang MCP server with
`project="{name}"` (`submit_job`, `run_pipeline`), or put `export BUJANG_PROJECT={name}` in the job
script, so their results land in `jobs/`. Using a `{name}:` script or pipeline tags them too. Edit the
scripts, pipelines and profiles here like any file of the repository: bujang reads them on every use.
"""


# titles of the README of earlier versions (replaced by the current one)
_OLD_README_TITLES = ("# bujang jobs of project `",)


def split_scope(name: str) -> tuple[str | None, str]:
    """'myrepo:train.sh' -> ('myrepo', 'train.sh'); 'train.sh' -> (None, 'train.sh')"""
    if isinstance(name, str) and SCOPE in name:
        project, _, rest = name.partition(SCOPE)
        return project, rest
    return None, name


def check_name(name) -> str:
    if not isinstance(name, str) or not _SEGMENT.match(name.strip()) or len(name.strip()) > 100:
        raise ValueError("project name: letters, digits and . _ @ + = , - (starting with a letter or a digit)")
    return name.strip()


def check_folder(folder) -> str:
    """A relative folder inside the repository ("bujang", "results/bujang")"""
    if folder is None or folder == "":
        return DEFAULT_FOLDER
    if not isinstance(folder, str):
        raise ValueError("folder: expected a relative path")
    parts = folder.strip().strip("/").split("/")
    if folder.strip().startswith(("/", "~")) or not all(_FOLDER_SEGMENT.match(p) for p in parts):
        raise ValueError("folder: a relative path inside the repository (letters, digits, . _ - and /)")
    if parts[0] == ".git":
        raise ValueError("folder: not inside .git")
    return "/".join(parts)


class Projects:
    """The registered projects (projects.yaml) and their folders in the repositories"""

    def __init__(
        self, local_cache: str, source=None, default_folder: str = DEFAULT_FOLDER, views=None, view_names=None
    ):
        self.local_cache = os.path.abspath(local_cache)
        self.file = os.path.join(self.local_cache, PROJECTS_FILE)
        # () -> <local_cache>/projects, the folder of the projects organizer (None: it is not loaded)
        self._source = source or (lambda: None)
        self.default_folder = check_folder(default_folder)
        # name -> [(organizer, path, job id, job folder)]: the links of the other organizers for the
        # project's jobs (made in <folder>/<organizer>/<path>); () -> those organizers
        self._views = views or (lambda name: [])
        self._view_names = view_names or (lambda: [])
        # projects.yaml read again when it changes
        self._loaded: tuple | None = None

    @property
    def source(self) -> str | None:
        return self._source()

    #
    # The registry
    #
    def load(self) -> dict[str, dict]:
        """name -> project (a copy, read again when the file changed)"""
        try:
            st = os.stat(self.file)
        except OSError:
            return {}
        key = (st.st_mtime_ns, st.st_size, st.st_ino)
        if self._loaded is None or self._loaded[0] != key:
            self._loaded = (key, self._read_file())
        return {name: dict(p) for name, p in self._loaded[1].items()}

    def _read_file(self) -> dict[str, dict]:
        try:
            with open(self.file) as fp:
                data = yaml.safe_load(fp) or {}
        except FileNotFoundError:
            return {}
        except (OSError, yaml.YAMLError) as exc:
            log.warning("bujang: cannot read %s: %s", self.file, exc)
            return {}
        out = {}
        for item in data.get("projects") or []:
            if isinstance(item, dict) and isinstance(item.get("name"), str) and isinstance(item.get("path"), str):
                out[item["name"]] = {
                    "name": item["name"],
                    "path": item["path"],
                    "folder": item.get("folder") or self.default_folder,
                    "created": item.get("created"),
                }
        return out

    def _save(self, projects: dict[str, dict]):
        tmp = self.file + ".tmp"
        with open(tmp, "w") as fp:
            yaml.safe_dump({"projects": list(projects.values())}, fp, sort_keys=False)
        os.replace(tmp, self.file)

    def get(self, name: str) -> dict | None:
        return self.load().get(name)

    def names(self) -> list[str]:
        return sorted(self.load())

    @staticmethod
    def target(project: dict) -> str:
        """<repo>/<folder>"""
        return os.path.join(project["path"], *project["folder"].split("/"))

    @classmethod
    def jobs_dir(cls, project: dict) -> str:
        """<repo>/<folder>/jobs: the job links"""
        return os.path.join(cls.target(project), JOBS_DIR)

    #
    # The configuration of a project: scripts, pipelines, profiles (read on every use)
    #
    def folder_of(self, name: str) -> str | None:
        project = self.get(name) if name else None
        return self.target(project) if project else None

    def scripts_root(self, name: str) -> str | None:
        """<repo>/<folder>/scripts: <cluster>/ and common/ folders, None for an unknown project"""
        folder = self.folder_of(name)
        return os.path.join(folder, SCRIPTS_DIR) if folder else None

    def _read(self, folder: str, names) -> dict:
        for fname in names:
            path = os.path.join(folder, fname)
            if os.path.isfile(path):
                try:
                    with open(path) as fp:
                        data = yaml.safe_load(fp) or {}
                    return data if isinstance(data, dict) else {}
                except (OSError, yaml.YAMLError) as exc:
                    log.warning("bujang: cannot read %s: %s", path, exc)
                    return {}
        return {}

    def clusters_config(self, name: str) -> dict[str, dict]:
        """clusters.yaml of a project: {cluster: {profiles, scripts}} (`clusters:` at the top is accepted)"""
        folder = self.folder_of(name)
        if not folder:
            return {}
        data = self._read(folder, CLUSTERS_FILES)
        if isinstance(data.get("clusters"), dict):
            data = data["clusters"]
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, dict)}

    def profiles_config(self, name: str) -> dict:
        """profiles.yaml of a project: {name: [args] | {cluster, args, ...}}"""
        folder = self.folder_of(name)
        return self._read(folder, PROFILES_FILES) if folder else {}

    def cluster_script_dirs(self, name: str) -> list[tuple[str, str]]:
        """(cluster, folder) of the `scripts` of the clusters.yaml of a project (inside its folder)"""
        folder = self.folder_of(name)
        out = []
        for cluster, spec in self.clusters_config(name).items():
            dirs = spec.get("scripts") or []
            for rel in [dirs] if isinstance(dirs, str) else dirs:
                path = inside(folder, str(rel)) if isinstance(rel, str) else None
                if path is None:
                    log.warning("bujang project %s: scripts %r of %s is not inside %s", name, rel, cluster, folder)
                    continue
                out.append((cluster, path))
        return out

    def register(self, name, path, folder=None) -> dict:
        """Add a project (or change the folder / path of one): makes <path>/<folder> with its README
        and .gitignore, then links the jobs already tagged for it"""
        name = check_name(name)
        folder = check_folder(folder or self.default_folder)
        if not isinstance(path, str) or not path.strip():
            raise ValueError("path: the folder of the repository")
        path = os.path.abspath(os.path.expanduser(path.strip()))
        if not os.path.isdir(path):
            raise ValueError(f"path: {path!r} is not a folder on the machine of the bujang server")
        real_cache = os.path.realpath(self.local_cache)
        real_path = os.path.realpath(path)
        if real_path == real_cache or real_path.startswith(real_cache + os.sep):
            raise ValueError("path: a folder outside the bujang local cache")

        with _lock:
            projects = self.load()
            entry = {"name": name, "path": path, "folder": folder, "created": time.time()}
            for other in projects.values():
                if other["name"] != name and self.target(other) == self.target(entry):
                    raise ValueError(f"{self.target(entry)} is already the folder of project {other['name']}")
            old = projects.get(name)
            if old is not None:
                entry["created"] = old.get("created") or entry["created"]
                if self.target(old) != self.target(entry):
                    # moved: the links leave the old folder
                    self._unlink_all(old)
            projects[name] = entry
            self._prepare(entry)
            self._save(projects)
        self.mirror([name])
        return entry

    def remove(self, name: str) -> dict:
        """Forget a project: its links leave the repository (the README, the configuration and the
        files you added stay); the jobs keep their project tag"""
        with _lock:
            projects = self.load()
            project = projects.pop(name, None)
            if project is None:
                raise KeyError(name)
            removed = self._unlink_all(project)
            self._save(projects)
        return {"name": name, "removed": removed}

    def _prepare(self, project: dict):
        target = self.target(project)
        os.makedirs(target, exist_ok=True)
        path = os.path.join(target, README)
        text = readme_text(project["name"])
        try:
            with open(path) as fp:
                current = fp.read()
        except OSError:
            current = None
        # written by bujang (an older version too): kept up to date; edited by someone: left alone
        if current is None or (current != text and current.startswith(_OLD_README_TITLES)):
            with open(path, "w") as fp:
                fp.write(text)

    #
    # The links in the repositories
    #
    def _ours(self, link: str, jobs_dir: str | None = None) -> bool:
        """A link bujang made: absolute, into the local cache; or relative, into the jobs/ of the project"""
        try:
            dest = os.readlink(link)
        except OSError:
            return False
        if not os.path.isabs(dest):
            return bool(jobs_dir) and os.path.normpath(os.path.join(os.path.dirname(link), dest)).startswith(
                jobs_dir + os.sep
            )
        roots = {self.local_cache, os.path.realpath(self.local_cache)}
        return any(dest.startswith(root + os.sep) for root in roots)

    def _existing(self, target: str, jobs_dir: str | None = None) -> dict[str, str]:
        """link -> its destination, of the links of ours under target"""
        out = {}
        if os.path.isdir(target):
            for dirpath, dirnames, filenames in _walk(target):
                for fname in dirnames + filenames:
                    path = os.path.join(dirpath, fname)
                    if os.path.islink(path) and self._ours(path, jobs_dir):
                        out[path] = os.readlink(path)
        return out

    def wanted(self, project: dict) -> dict[str, str]:
        """link in the repository -> what it points to: jobs/<id> -> the job folder (absolute, from
        projects/<name>/ of the local cache); <organizer>/<path> -> ../../jobs/<id> (relative)"""
        out = self._wanted_jobs(project)
        jobs_dir = self.jobs_dir(project)
        target = self.target(project)
        for organizer, path, jr, folder in self._views(project["name"]):
            if os.path.basename(path) != jr:
                continue  # a step shown inside its run
            link = inside(os.path.join(target, organizer), path)
            if link is None:
                continue
            top = os.path.join(jobs_dir, jr)
            if top in out or (os.path.isdir(top) and not os.path.islink(top)):
                # its link in jobs/, or the job archived there: stays valid when the job moves
                out[link] = os.path.relpath(top, os.path.dirname(link))
            elif folder and os.path.isdir(folder):
                # a step of a run of the project: not in jobs/ itself
                out[link] = os.path.realpath(folder)
        return out

    def _wanted_jobs(self, project: dict) -> dict[str, str]:
        """jobs/<id> -> job folder, from projects/<name>/ of the local cache"""
        source = self.source
        if not source:
            return {}
        root = os.path.join(source, project["name"])
        target = self.jobs_dir(project)
        out = {}
        if os.path.isdir(root):
            for dirpath, dirnames, filenames in _walk(root):
                for fname in dirnames + filenames:
                    path = os.path.join(dirpath, fname)
                    if not os.path.islink(path) and not (os.path.isdir(path) and is_archived(path)):
                        continue
                    real = os.path.realpath(path)
                    link = os.path.join(target, os.path.relpath(path, root))
                    # archived into the repository: the job folder is already there, no link
                    # (the link's own path, its parent folders resolved: not the link itself)
                    here = os.path.join(os.path.realpath(os.path.dirname(link)), os.path.basename(link))
                    if os.path.isdir(real) and here != real:
                        out[link] = real
        return out

    def _unlink_all(self, project: dict) -> list[str]:
        target = self.target(project)
        removed = []
        # the whole folder: the links made at its top before jobs/ existed too
        for link in self._existing(target, self.jobs_dir(project)):
            try:
                os.unlink(link)
                removed.append(os.path.relpath(link, target))
            except OSError as exc:
                log.warning("bujang project %s: cannot remove %s: %s", project["name"], link, exc)
        self._prune_project(project)
        return removed

    def _prune_project(self, project: dict):
        """The folders bujang fills (jobs/, the organizer views) left empty"""
        target = self.target(project)
        for folder in [JOBS_DIR, *self._view_names()]:
            path = os.path.join(target, folder)
            self._prune(path)
            try:
                os.rmdir(path)  # made by bujang, gone once empty
            except OSError:
                pass

    @staticmethod
    def _prune(target: str):
        """The folders left empty under target (not target itself): only jobs/, the scripts
        folders of the project are the user's"""
        if not os.path.isdir(target):
            return
        for dirpath, _, _ in sorted(_walk(target), key=lambda w: -len(w[0])):
            if dirpath != target and not os.path.islink(dirpath):
                try:
                    os.rmdir(dirpath)
                except OSError:
                    pass

    def mirror(self, names=None, dry_run: bool = False) -> dict[str, dict]:
        """The folders of the projects (`names`, else all) in line with projects/<name>/ of the
        local cache. Returns {project: {"added": [...], "removed": [...]}} (paths relative to the
        project folder), {"error": ...} for a project whose repository is gone"""
        report: dict[str, dict] = {}
        if not self.source:
            return report
        with _lock:
            projects = self.load()
            for name in names if names is not None else list(projects):
                project = projects.get(name)
                if project is None:
                    continue
                if not os.path.isdir(project["path"]):
                    report[name] = {"error": f"{project['path']} is missing"}
                    continue
                report[name] = self._mirror_one(project, dry_run)
        return report

    def _mirror_one(self, project: dict, dry_run: bool) -> dict:
        target = self.target(project)
        wanted = self.wanted(project)
        # the links of the whole folder: the ones made at its top before jobs/ existed go
        existing = self._existing(target, self.jobs_dir(project))
        added, removed = [], []
        if not dry_run:
            self._prepare(project)
        for link, dest in sorted(existing.items()):
            if wanted.get(link) == dest:
                continue
            removed.append(os.path.relpath(link, target))
            if not dry_run:
                try:
                    os.unlink(link)
                except OSError as exc:
                    log.warning("bujang project %s: cannot remove %s: %s", project["name"], link, exc)
        for link, dest in sorted(wanted.items()):
            if existing.get(link) == dest:
                continue
            added.append(os.path.relpath(link, target))
            if dry_run:
                continue
            try:
                if os.path.lexists(link):
                    log.warning(
                        "bujang project %s: %s exists and is not a link of bujang, left alone", project["name"], link
                    )
                    added.pop()
                    continue
                os.makedirs(os.path.dirname(link), exist_ok=True)
                os.symlink(dest, link)
            except OSError as exc:
                added.pop()
                log.warning("bujang project %s: cannot link %s: %s", project["name"], link, exc)
        if not dry_run and removed:
            self._prune_project(project)
        return {"added": added, "removed": removed}

    #
    # The page
    #
    def info(self, groups: dict[str, list[str]] | None = None) -> list[dict]:
        """The projects with their state: the repository and its folder exist, the jobs linked"""
        groups = groups or {}
        out = []
        for name, project in sorted(self.load().items()):
            target = self.target(project)
            jobs = groups.get(name, [])
            out.append(
                {
                    **project,
                    "target": target,
                    "jobs_dir": self.jobs_dir(project),
                    "exists": os.path.isdir(project["path"]),
                    "git": os.path.exists(os.path.join(project["path"], ".git")),
                    "jobs": len(jobs),
                    "links": len(self._existing(self.jobs_dir(project))),
                }
            )
        return out
