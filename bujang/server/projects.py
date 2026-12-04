"""Projects: local code repositories whose jobs bujang links into the repository itself.

A project is registered with a name, the path of its repository and a folder inside it
(``project_folder``, ``bujang`` by default). The jobs submitted with ``project=<name>`` (or with
``export BUJANG_PROJECT=<name>`` in their script) are linked by the ``projects`` organizer under
``<local_cache>/projects/<name>/``; bujang mirrors that folder into the repository::

    <repo>/bujang/README.md                   what the folder is (for people and coding agents)
    <repo>/bujang/.gitignore                  everything: the links are machine specific
    <repo>/bujang/<job id>        -> <local_cache>/jobs/<job id>
    <repo>/bujang/<run id>        -> <local_cache>/jobs/<run id>      (its steps inside)

The registry is ``<local_cache>/projects.yaml`` (not state.db: it is not derived from the job
folders, deleting state.db keeps it). The links in the repository are absolute (the repository and
the local cache are unrelated folders); bujang only adds and removes the ones that point into the
local cache, anything else in the folder stays.
"""

from __future__ import annotations

import logging
import os
import threading
import time

import yaml

from ..organizer.base import _SEGMENT
from .organize import _walk, is_archived

log = logging.getLogger("bujang")

PROJECTS_FILE = "projects.yaml"
DEFAULT_FOLDER = "bujang"
README = "README.md"
GITIGNORE = ".gitignore"

_lock = threading.RLock()


def readme_text(name: str) -> str:
    return f"""# bujang jobs of project `{name}`

This folder is kept by [bujang](https://github.com/milabench/bujang): every job submitted for the
project `{name}` shows here as a link to its job folder (logs, `output/`, `meta/`). A pipeline run
links to its steps.

Coding agents working in this repository: tag the jobs you submit through the bujang MCP server with
`project="{name}"` (`submit_job`, `run_pipeline`), or put `export BUJANG_PROJECT={name}` in the job
script, so their results land here. `list_projects` lists the registered projects.

bujang adds and removes the links; other files you put here are left alone. Everything is ignored by
git (`.gitignore`): the links point into this machine's bujang folder.
"""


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
    if folder.strip().startswith(("/", "~")) or not all(_SEGMENT.match(p) for p in parts):
        raise ValueError("folder: a relative path inside the repository (letters, digits, . _ - and /)")
    if parts[0] == ".git":
        raise ValueError("folder: not inside .git")
    return "/".join(parts)


class Projects:
    """The registered projects (projects.yaml) and their folders in the repositories"""

    def __init__(self, local_cache: str, source=None, default_folder: str = DEFAULT_FOLDER):
        self.local_cache = os.path.abspath(local_cache)
        self.file = os.path.join(self.local_cache, PROJECTS_FILE)
        # () -> <local_cache>/projects, the folder of the projects organizer (None: it is not loaded)
        self._source = source or (lambda: None)
        self.default_folder = check_folder(default_folder)

    @property
    def source(self) -> str | None:
        return self._source()

    #
    # The registry
    #
    def load(self) -> dict[str, dict]:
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

    def register(self, name, path, folder=None) -> dict:
        """Add a project (or change the folder / path of one): makes <path>/<folder> with its README
        and .gitignore, then links the jobs already tagged for it"""
        name = check_name(name)
        folder = check_folder(folder or self.default_folder)
        if not isinstance(path, str) or not path.strip():
            raise ValueError("path: the folder of the repository")
        path = os.path.abspath(os.path.expanduser(path.strip()))
        if not os.path.isdir(path):
            raise ValueError(f"path: {path} is not a folder")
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
        """Forget a project: its links leave the repository (the README, .gitignore and the files
        you added stay); the jobs keep their project tag"""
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
        for fname, text in ((README, readme_text(project["name"])), (GITIGNORE, "*\n")):
            path = os.path.join(target, fname)
            if not os.path.exists(path):
                with open(path, "w") as fp:
                    fp.write(text)

    #
    # The links in the repositories
    #
    def _ours(self, link: str) -> bool:
        """A link bujang made: absolute, into the local cache"""
        try:
            dest = os.readlink(link)
        except OSError:
            return False
        if not os.path.isabs(dest):
            return False
        roots = {self.local_cache, os.path.realpath(self.local_cache)}
        return any(dest.startswith(root + os.sep) for root in roots)

    def _existing(self, target: str) -> dict[str, str]:
        """link -> its destination, of the links of ours under target"""
        out = {}
        if os.path.isdir(target):
            for dirpath, dirnames, filenames in _walk(target):
                for fname in dirnames + filenames:
                    path = os.path.join(dirpath, fname)
                    if os.path.islink(path) and self._ours(path):
                        out[path] = os.readlink(path)
        return out

    def wanted(self, project: dict) -> dict[str, str]:
        """link in the repository -> job folder, from projects/<name>/ of the local cache"""
        source = self.source
        if not source:
            return {}
        root = os.path.join(source, project["name"])
        target = self.target(project)
        out = {}
        if os.path.isdir(root):
            for dirpath, dirnames, filenames in _walk(root):
                for fname in dirnames + filenames:
                    path = os.path.join(dirpath, fname)
                    if not os.path.islink(path) and not (os.path.isdir(path) and is_archived(path)):
                        continue
                    real = os.path.realpath(path)
                    if os.path.isdir(real):
                        out[os.path.join(target, os.path.relpath(path, root))] = real
        return out

    def _unlink_all(self, project: dict) -> list[str]:
        target = self.target(project)
        removed = []
        for link in self._existing(target):
            try:
                os.unlink(link)
                removed.append(os.path.relpath(link, target))
            except OSError as exc:
                log.warning("bujang project %s: cannot remove %s: %s", project["name"], link, exc)
        self._prune(target)
        return removed

    @staticmethod
    def _prune(target: str):
        """The folders left empty under target (not target itself)"""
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
        existing = self._existing(target)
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
            self._prune(target)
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
                    "exists": os.path.isdir(project["path"]),
                    "git": os.path.exists(os.path.join(project["path"], ".git")),
                    "jobs": len(jobs),
                    "links": len(self._existing(target)) if os.path.isdir(target) else 0,
                }
            )
        return out
