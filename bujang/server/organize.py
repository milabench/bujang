"""Keeping the organizer folders of the local cache: loading the organizers, syncing their symlinks
with jobs/, and moving the old layout into jobs/.

The organizers themselves (the base class, the job model, the built-in ones) are in
:mod:`bujang.organizer`.
"""

from __future__ import annotations

import errno
import importlib
import importlib.util
import logging
import os
import posixpath
import re
import shutil
import threading
from collections.abc import Iterable
from contextlib import contextmanager
from importlib.metadata import entry_points

from ..organizer import BUILTIN, PIPELINE_KIND, JobInfo, Organizer, safe_segment  # noqa: F401
from ..organizer.base import _SEGMENT
from ..plugin import call_hook

log = logging.getLogger("bujang")

_thread_lock = threading.Lock()


@contextmanager
def _held():
    with _thread_lock:
        yield True


JOBS = "jobs"
# organizers of installed packages that are not plugins (a plugin gives them with Plugin.organizers())
ENTRY_POINT_GROUP = "bujang.organizers"

# folders of the local cache that are not organizers
RESERVED = {JOBS, "scripts"}
# meta/<ARCHIVED_FILE>: a job folder moved out of jobs/ into an organizer folder (bujang.server.janitor)
ARCHIVED_FILE = "archived.json"


def is_archived(path: str) -> bool:
    return os.path.isfile(os.path.join(path, "meta", ARCHIVED_FILE))


def _walk(root: str):
    """os.walk of an organizer folder: not into the linked job folders, nor into the archived ones"""
    for dirpath, dirnames, filenames in os.walk(root):
        yield dirpath, dirnames, filenames
        dirnames[:] = [
            d
            for d in dirnames
            if not os.path.islink(os.path.join(dirpath, d)) and not is_archived(os.path.join(dirpath, d))
        ]


#
# Loading
#
def _instantiate(obj, options: dict, label: str) -> list[Organizer]:
    if isinstance(obj, Organizer):
        return [obj]
    if isinstance(obj, type) and issubclass(obj, Organizer):
        return [obj(**options)]
    raise TypeError(f"{label} is not an Organizer subclass or instance")


def _load_file(path: str) -> object:
    module_name = "bujang_organizer_" + re.sub(r"\W", "_", os.path.splitext(os.path.basename(path))[0])
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def plugin_organizers(plugins) -> dict[str, object]:
    """name -> Organizer class or object given by the plugins (`Plugin.organizers()`), the first plugin
    wins a name"""
    found: dict[str, object] = {}
    for plugin, items in call_hook(plugins, "organizers"):
        for item in items or ():
            name = getattr(item, "name", None)
            if not (isinstance(item, Organizer) or (isinstance(item, type) and issubclass(item, Organizer))):
                log.warning("bujang plugin %s: %r is not an Organizer", plugin.name, item)
            elif not isinstance(name, str) or not name:
                log.warning("bujang plugin %s: organizer %r has no name", plugin.name, item)
            elif name not in found and name not in BUILTIN:
                found[name] = item
    return found


def _resolve(spec: str, options: dict, base_dir: str | None, defaults: dict, from_plugins: dict) -> list[Organizer]:
    if spec in BUILTIN:
        return [BUILTIN[spec](**{**defaults.get(spec, {}), **options})]

    if spec in from_plugins:
        return _instantiate(from_plugins[spec], options, f"plugin organizer {spec}")

    for ep in entry_points(group=ENTRY_POINT_GROUP):
        if ep.name == spec:
            return _instantiate(ep.load(), options, f"entry point {spec}")

    target, _, attr = spec.partition(":") if not re.match(r"^[A-Za-z]:\\", spec) else (spec, "", "")
    if target.endswith(".py"):
        path = os.path.expanduser(target)
        if not os.path.isabs(path) and base_dir:
            path = os.path.join(base_dir, path)
        module = _load_file(path)
        if not attr:
            found = [
                obj
                for obj in vars(module).values()
                if isinstance(obj, type)
                and issubclass(obj, Organizer)
                and obj is not Organizer
                and obj.__module__ == module.__name__
            ]
            if not found:
                raise ValueError(f"{path} defines no Organizer subclass")
            return [o for obj in found for o in _instantiate(obj, options, spec)]
    else:
        module = importlib.import_module(target)
        if not attr:
            raise ValueError(f"{spec}: use module:Class")
    return _instantiate(getattr(module, attr), options, spec)


def load_organizers(
    specs: list | None, *, base_dir: str | None = None, defaults: dict | None = None, plugins=None
) -> list[Organizer]:
    """The organizers of the `organizers` setting.

    specs: None, the built-in ones, the ones of the plugins and every installed one (entry points);
    else a list of names (built-in, plugin, entry point), ``module:Class``, ``file.py[:Class]``
    (relative to `base_dir`), or ``{use: <one of those>, <option>: <value>}`` (options given to the
    class). [] turns them off.
    defaults: options of the built-in organizers, by name.
    plugins: the loaded plugins (`Plugin.organizers()`)
    """
    defaults = defaults or {}
    from_plugins = plugin_organizers(plugins)
    if specs is None:
        specs = list(BUILTIN) + list(from_plugins)
        specs += sorted(ep.name for ep in entry_points(group=ENTRY_POINT_GROUP) if ep.name not in specs)

    organizers, names = [], set()
    for entry in specs:
        if isinstance(entry, Organizer) or (isinstance(entry, type) and issubclass(entry, Organizer)):
            # a host passing its own organizers in BujangConfig(organizers=[...])
            loaded = _instantiate(entry, {}, repr(entry))
            options, spec = {}, None
        elif isinstance(entry, dict):
            options = {k: v for k, v in entry.items() if k != "use"}
            spec = entry.get("use")
        else:
            options, spec = {}, entry
        if spec is not None or not isinstance(entry, (Organizer, type)):
            try:
                if not isinstance(spec, str) or not spec:
                    raise ValueError(f"not an organizer: {entry!r}")
                loaded = _resolve(spec, options, base_dir, defaults, from_plugins)
            except Exception as exc:
                log.warning("bujang organizer %s failed to load: %s", spec, exc)
                continue
        for organizer in loaded:
            name = organizer.name
            if not name or not _SEGMENT.match(name) or name in RESERVED:
                log.warning("bujang organizer %r: invalid folder name %r", organizer, name)
                continue
            if name in names:
                log.warning("bujang organizer %r: the folder %s is already used", organizer, name)
                continue
            names.add(name)
            organizers.append(organizer)
    return organizers


#
# Keeping the folders
#
def _inside(root: str, rel: str) -> str | None:
    """root/rel when it stays inside root and has no empty / dot segment"""
    parts = rel.strip("/").split("/")
    if not parts or any(p in ("", ".", "..") for p in parts):
        return None
    path = os.path.normpath(os.path.join(root, *parts))
    return path if path.startswith(root + os.sep) else None


class Organize:
    """Keeps the organizer folders of a local cache in line with its job folders"""

    def __init__(
        self,
        local_cache: str,
        organizers: list[Organizer],
        job_roots=None,
        state=None,
        archive_roots=None,
        claim=None,
    ):
        self.local_cache = os.path.abspath(local_cache)
        self.jobs_root = os.path.join(self.local_cache, JOBS)
        self.organizers = organizers
        # folders that hold job folders (jobs/ and the local_folder of the clusters under it)
        self._job_roots = job_roots or (lambda: [self.jobs_root])
        # state.db: the links (for the filters, no walk of the folders) and the lease of a sync
        self.state = state
        # organizer folders holding archived job folders (<organizer>/<value>/<job id>/, the job itself)
        self._archive_roots = archive_roots or (lambda: [])
        # (organizer, job) -> True: an organizer that comes before took the job (a project), this one's
        # paths for it are recorded (the filters) but not linked here (the project folder has them)
        self._claim = claim or (lambda organizer, job: False)

    def folder(self, organizer: Organizer) -> str:
        return os.path.join(self.local_cache, organizer.name)

    def jobs(self) -> dict[str, JobInfo]:
        index: dict[str, JobInfo] = {}
        for root in self._job_roots():
            try:
                names = os.listdir(root)
            except OSError:
                continue
            for name in names:
                path = os.path.join(root, name)
                if name.startswith(".") or name in index or os.path.islink(path) or not os.path.isdir(path):
                    continue
                index[name] = JobInfo(name, path, index)
        for root in self._archive_roots():
            try:
                names = os.listdir(root)
            except OSError:
                continue
            for name in names:
                path = os.path.join(root, name)
                if name in index or os.path.islink(path) or not is_archived(path):
                    continue
                index[name] = JobInfo(name, path, index)
        return index

    @staticmethod
    def _runs_of(index: dict[str, JobInfo]) -> dict[str, list[JobInfo]]:
        """step job id -> the pipeline runs it is a step of"""
        out: dict[str, list[JobInfo]] = {}
        for job in index.values():
            if job.kind == PIPELINE_KIND:
                for step in job.steps:
                    out.setdefault(step.id, []).append(job)
        return out

    @staticmethod
    def _step_link(run: JobInfo, step_id: str) -> str:
        """Where the step shows inside its run folder: its link ("0-prepare"), or the step folder
        itself (archived with the run)"""
        links = run.__dict__.get("_step_links")
        if links is None:
            links = {}
            for dirpath, dirnames, filenames in os.walk(run.path):
                for name in dirnames + filenames:
                    path = os.path.join(dirpath, name)
                    if os.path.islink(path):
                        target = os.path.basename(os.readlink(path).rstrip("/"))
                        links.setdefault(target, os.path.relpath(path, run.path).replace(os.sep, "/"))
                dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
            run.__dict__["_step_links"] = links
        return links.get(step_id, step_id)

    def _paths(self, organizer: Organizer, job: JobInfo) -> list[str] | None:
        try:
            return [str(p).strip("/") for p in organizer.paths(job) or []]
        except Exception as exc:
            log.warning("organizer %s failed on %s: %s", organizer.name, job.id, exc)
            return None

    def _wanted(
        self, organizer: Organizer, jobs: Iterable[JobInfo], index: dict[str, JobInfo] | None = None
    ) -> tuple[dict[str, str], dict[str, str]]:
        """(link path -> job folder, nested): `nested` are the steps left out because their run is in
        the same folder (`nest_steps`): path inside the run -> step job id"""
        root = self.folder(organizer)
        wanted: dict[str, str] = {}
        nested: dict[str, str] = {}
        runs_of = self._runs_of(index) if getattr(organizer, "nest_steps", False) and index else {}
        run_paths: dict[str, list[str]] = {}
        for job in jobs:
            paths = self._paths(organizer, job)
            if paths is None:
                continue
            for run in runs_of.get(job.id, ()):
                if run.id not in run_paths:
                    run_paths[run.id] = self._paths(organizer, run) or []
                for run_path in run_paths[run.id]:
                    parent = posixpath.dirname(run_path)
                    for rel in [p for p in paths if posixpath.dirname(p) == parent]:
                        paths.remove(rel)
                        nested[f"{run_path}/{self._step_link(run, job.id)}"] = job.id
            if paths and self._claim(organizer, job):
                for rel in paths:
                    nested[rel] = job.id
                continue
            for rel in paths:
                link = _inside(root, str(rel))
                if link is None:
                    log.warning("organizer %s: %r is not a path inside %s", organizer.name, rel, root)
                    continue
                # link == job.path: the archived job folder itself (recorded, nothing to make)
                wanted[link] = job.path
        return wanted, nested

    def _ours(self, link: str) -> bool:
        """A symlink bujang manages: it points into jobs/, to an archived job folder, or nowhere (a
        removed job)"""
        target = os.path.normpath(os.path.join(os.path.dirname(link), os.readlink(link)))
        return target.startswith(self.jobs_root + os.sep) or not os.path.exists(link) or is_archived(target)

    @staticmethod
    def _link(link: str, target: str) -> bool:
        if link == target:
            return False
        relative = os.path.relpath(target, os.path.dirname(link))
        if os.path.islink(link):
            if os.readlink(link) == relative:
                return False
            os.unlink(link)
        elif os.path.exists(link):
            log.warning("organizer: %s exists and is not a link, left alone", link)
            return False
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink(relative, link)
        return True

    @staticmethod
    def _is_symlink_unsupported(exc: OSError) -> bool:
        if getattr(exc, "winerror", None) in (1, 1314):
            return True
        return exc.errno in (errno.EOPNOTSUPP, getattr(errno, "ENOTSUP", errno.EOPNOTSUPP), errno.EPERM)

    def _try_link(self, organizer, link: str, target: str) -> bool:
        if getattr(self, "_symlinks_supported", True) is False:
            return False
        try:
            return self._link(link, target)
        except OSError as exc:
            if self._is_symlink_unsupported(exc):
                self._symlinks_supported = False
                log.info(
                    "organize: filesystem at %s does not support symlinks (%s); "
                    "organizer groups remain indexed in state.db",
                    self.local_cache,
                    exc,
                )
                return False
            log.warning("organizer %s: cannot link %s: %s", organizer.name, link, exc)
            return False

    def _record(self, organizer, wanted: dict[str, str], nested: dict[str, str] | None = None, job_ids=None):
        """The links of `organizer` in state.db (all of them, or the ones of `job_ids`); the nested steps
        too, at their path inside their run: the filters of the UI list them under the run's value"""
        if self.state is None:
            return
        root = self.folder(organizer)
        links = []
        for link, target in wanted.items():
            rel = os.path.relpath(link, root).split(os.sep)
            links.append((rel[0] if len(rel) > 1 else "", os.path.basename(target), "/".join(rel)))
        for rel, job_id in (nested or {}).items():
            parts = rel.split("/")
            links.append((parts[0] if len(parts) > 1 else "", job_id, rel))
        self.state.set_links(organizer.name, links, job_ids)

    @staticmethod
    def _under_link(root: str, path: str) -> bool:
        """`path` is inside a job folder below `root`: reached through a linked run or job folder, or
        inside an archived one (the step links of a run are the run's, never the organizer's)"""
        folder = os.path.dirname(path)
        while folder != root and folder.startswith(root + os.sep):
            if os.path.islink(folder) or is_archived(folder):
                return True
            folder = os.path.dirname(folder)
        return False

    def groups(self) -> list[dict]:
        """What the organizer folders hold: per organizer, its values (the first folder of a link
        path: the cluster, the experiment) and the job ids linked under each (from state.db when
        there is one, else from the links on disk)"""
        if self.state is not None:
            return [{"name": o.name, "groups": self.state.groups(o.name)} for o in self.organizers]
        out = []
        for organizer in self.organizers:
            root = self.folder(organizer)
            values: dict[str, set[str]] = {}
            if os.path.isdir(root):
                for dirpath, dirnames, filenames in _walk(root):
                    for name in dirnames + filenames:
                        link = os.path.join(dirpath, name)
                        if not os.path.islink(link) and is_archived(link):
                            # an archived job: the folder is the job
                            rel = os.path.relpath(link, root).split(os.sep)
                            values.setdefault(rel[0] if len(rel) > 1 else "", set()).add(name)
                            continue
                        if not os.path.islink(link) or not self._ours(link) or not os.path.exists(link):
                            continue
                        rel = os.path.relpath(link, root).split(os.sep)
                        value = rel[0] if len(rel) > 1 else ""
                        target = os.path.normpath(os.path.join(dirpath, os.readlink(link)))
                        values.setdefault(value, set()).add(os.path.basename(target))
            out.append(
                {
                    "name": organizer.name,
                    "groups": [{"value": v, "jobs": sorted(ids)} for v, ids in sorted(values.items()) if v],
                }
            )
        return out

    def add(self, job_id: str) -> int:
        """Links of one job (a new submission, a change of its groups): the missing ones made, the
        ones it no longer has removed (known from state.db); returns the links made"""
        jobs = self.jobs()
        job = jobs.get(job_id)
        if job is None:
            return 0
        # a run: its steps too (they leave the folders the run is in)
        targets = [job] + (list(job.steps) if job.kind == PIPELINE_KIND else [])
        ids = [t.id for t in targets]
        made = 0
        for organizer in self.organizers:
            wanted, nested = self._wanted(organizer, targets, jobs)
            if self.state is not None:
                root = self.folder(organizer)
                for target_id in ids:
                    for rel in self.state.job_links(organizer.name, target_id):
                        link = _inside(root, rel)
                        if (
                            link is None
                            or link in wanted
                            or self._under_link(root, link)
                            or not os.path.islink(link)
                            or not self._ours(link)
                        ):
                            continue
                        try:
                            os.unlink(link)
                            self._prune(root, os.path.dirname(link))
                        except OSError as exc:
                            log.warning("organizer %s: cannot remove %s: %s", organizer.name, link, exc)
            for link, target in wanted.items():
                made += self._try_link(organizer, link, target)
            self._record(organizer, wanted, nested, ids)
        return made

    @staticmethod
    def _prune(root: str, folder: str):
        """The folders left empty under root, from `folder` up"""
        while folder != root and folder.startswith(root + os.sep):
            try:
                os.rmdir(folder)
            except OSError:
                return
            folder = os.path.dirname(folder)

    def sync(self, dry_run: bool = False) -> dict[str, dict[str, list[str]]]:
        """Every organizer folder in line with the jobs: missing links made, stale ones removed.

        Returns {organizer: {"added": [...], "removed": [...]}} (paths relative to the local cache).
        """
        report: dict[str, dict[str, list[str]]] = {}
        with self._lease() as got:
            if not got:
                log.info("organize: another sync is running, skipped")
                return report
            index = self.jobs()
            jobs = list(index.values())
            for organizer in self.organizers:
                report[organizer.name] = self._sync_one(organizer, jobs, dry_run, index)
        return report

    @contextmanager
    def _lease(self):
        if self.state is None:
            with _thread_lock:
                yield True
        else:
            with self.state.lease("organize", ttl=600, wait=30) as got:
                yield got

    def _sync_one(self, organizer, jobs, dry_run, index=None):
        root = self.folder(organizer)
        wanted, nested = self._wanted(organizer, jobs, index)
        added, removed = [], []

        existing = set()
        if os.path.isdir(root):
            # not into the linked job folders nor the archived ones
            for dirpath, dirnames, filenames in _walk(root):
                for name in dirnames + filenames:
                    path = os.path.join(dirpath, name)
                    if os.path.islink(path):
                        existing.add(path)

        for link in sorted(existing):
            target = wanted.get(link)
            if target is not None and os.readlink(link) == os.path.relpath(target, os.path.dirname(link)):
                continue
            if target is None and not self._ours(link):
                continue
            if target is None:
                removed.append(os.path.relpath(link, self.local_cache))
                if not dry_run:
                    os.unlink(link)

        for link, target in sorted(wanted.items()):
            if link == target:
                continue
            if os.path.islink(link) and os.readlink(link) == os.path.relpath(target, os.path.dirname(link)):
                continue
            added.append(os.path.relpath(link, self.local_cache))
            if not dry_run:
                self._try_link(organizer, link, target)

        if not dry_run:
            self._record(organizer, wanted, nested)
        if not dry_run and os.path.isdir(root):
            # folders left empty by the removed links
            for dirpath, _, _ in sorted(_walk(root), key=lambda w: -len(w[0])):
                if dirpath != root and not os.path.islink(dirpath):
                    try:
                        os.rmdir(dirpath)
                    except OSError:
                        pass
        return {"added": added, "removed": removed}


#
# Layout migration: job folders at the root of the local cache -> jobs/
#
_JOB_MARKERS = ("meta", "log.stdout", "log.stderr", "script.sbatch", "cmd.sh")


def _is_job_folder(path: str) -> bool:
    return (
        os.path.isdir(path)
        and not os.path.islink(path)
        and any(os.path.exists(os.path.join(path, m)) for m in _JOB_MARKERS)
    )


def migrate(local_cache: str, local_folders: Iterable[str] = (".",), keep: Iterable[str] = (), state=None) -> list[str]:
    """Move the job folders of the old layout into jobs/; returns what moved (relative paths).

    Old layout: <local_cache>/<local_folder>/<job id>/ and <local_cache>/.pipelines/<run id>/.
    New layout: <local_cache>/jobs/<local_folder>/<job id>/, a run is jobs/<run id>/.
    `keep`: names at the root that are never job folders (organizer folders).
    """
    local_cache = os.path.abspath(local_cache)
    jobs_root = os.path.join(local_cache, JOBS)
    skip = RESERVED | set(keep)
    moved = []

    lease = state.lease("migrate", ttl=600, wait=120) if state is not None else _held()
    with lease:
        # the state files and locks of older versions: state.db holds them now
        legacy = os.path.join(local_cache, ".sys")
        if state is not None and os.path.isdir(legacy):
            shutil.rmtree(legacy, ignore_errors=True)
            moved.append(".sys")
        for folder in sorted(set(local_folders or ["."])):
            old_root = os.path.normpath(os.path.join(local_cache, folder))
            new_root = os.path.normpath(os.path.join(jobs_root, folder))
            if not old_root.startswith(local_cache) or not os.path.isdir(old_root):
                continue
            for name in sorted(os.listdir(old_root)):
                if name.startswith(".") or (old_root == local_cache and name in skip):
                    continue
                src = os.path.join(old_root, name)
                dst = os.path.join(new_root, name)
                if not _is_job_folder(src) or os.path.exists(dst):
                    continue
                os.makedirs(new_root, exist_ok=True)
                shutil.move(src, dst)
                moved.append(os.path.relpath(src, local_cache))

        runs = os.path.join(local_cache, ".pipelines")
        if os.path.isdir(runs):
            index = Organize(local_cache, []).jobs()
            for run_id in sorted(os.listdir(runs)):
                src = os.path.join(runs, run_id)
                dst = os.path.join(jobs_root, run_id)
                if not os.path.isdir(src) or os.path.exists(dst):
                    continue
                os.makedirs(jobs_root, exist_ok=True)
                shutil.move(src, dst)
                _adopt_run(dst, index)
                moved.append(os.path.relpath(src, local_cache))
            try:
                os.rmdir(runs)
            except OSError:
                pass

    if moved:
        log.info("bujang: moved %d job folders into %s", len(moved), jobs_root)
    return moved


def _adopt_run(run_dir: str, index: dict[str, JobInfo]):
    """A run moved from .pipelines/: its step links point at jobs/, meta/ says what it is"""
    for dirpath, dirnames, filenames in os.walk(run_dir):
        for name in dirnames + filenames:
            link = os.path.join(dirpath, name)
            if not os.path.islink(link):
                continue
            job = index.get(os.path.basename(os.readlink(link).rstrip("/")))
            if job is not None:
                os.unlink(link)
                os.symlink(os.path.relpath(job.path, dirpath), link)
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]

    write_run_meta(run_dir)
    tag = os.path.join(run_dir, "agent.json")
    if os.path.exists(tag):
        shutil.move(tag, os.path.join(run_dir, "meta", "agent.json"))


def write_run_meta(run_dir: str, cluster: str | None = None):
    """meta/kind.txt (pipeline) and meta/cluster.txt (its first step's cluster) of a run folder"""
    meta = os.path.join(run_dir, "meta")
    os.makedirs(meta, exist_ok=True)
    with open(os.path.join(meta, "kind.txt"), "w") as fp:
        fp.write(PIPELINE_KIND)
    if cluster is None:
        run = JobInfo(os.path.basename(run_dir), run_dir).pipeline or {}

        def first(node):
            if node.get("type") == "job":
                return node.get("cluster")
            for child in node.get("jobs", []) or []:
                if found := first(child):
                    return found
            return None

        cluster = first(run.get("definition") or {})
    if cluster:
        with open(os.path.join(meta, "cluster.txt"), "w") as fp:
            fp.write(cluster)
